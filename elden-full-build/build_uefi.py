"""Build Elden SILICIUM_UEFI FD (EldenPayloadDxe + UniXNU + patched DarwinBoot) on macOS runner."""
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

t = Path(sys.argv[1])
sb = t / 'stage-board'
core = t / 'core'
mu = t / 'mu_wide_platforms'
edk2 = t / 'edk2-base'
out = t / 'uefi-out'
out.mkdir(parents=True, exist_ok=True)


def run(cmd, cwd=None, env=None):
    print('+', ' '.join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, check=True)


def apply_if_needed(repo, patch):
    rev = subprocess.run(['git', '-C', str(repo), 'apply', '--reverse', '--check', str(patch)], capture_output=True)
    if rev.returncode == 0:
        return
    run(['git', 'apply', '--whitespace=nowarn', str(patch)], cwd=repo)


# 1. Fetch mu_wide_platforms (with submodules) and mu_basecore @ pinned commits
if not (mu / '.git').exists():
    run(['git', 'clone', 'https://github.com/sunflower2333/mu_wide_platforms.git', str(mu)])
    run(['git', 'checkout', '3e1d052064beb6e59cda3cfba87d50e6cc088174'], cwd=mu)
    run(['git', 'submodule', 'update', '--init', '--recursive', '--depth', '1'], cwd=mu)

if not (edk2 / '.git').exists():
    run(['git', 'clone', 'https://github.com/microsoft/mu_basecore.git', str(edk2)])
    run(['git', 'checkout', 'cfb93724a06ff86ff5ba971413368a7809ee42a5'], cwd=edk2)
    run(['git', 'submodule', 'update', '--init', '--depth', '1', '--',
         'MdePkg/Library/BaseFdtLib/libfdt', 'BaseTools/Source/C/BrotliCompress/brotli',
         'MdeModulePkg/Library/BrotliCustomDecompressLib/brotli'], cwd=edk2)

# 2. Apply overlays from board-source uefi/overlays onto mu
ov_root = sb / 'uefi/overlays/mu_wide_platforms'
for src in ov_root.rglob('*'):
    if src.is_file():
        dst = mu / src.relative_to(ov_root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

# Place UEFI drivers into mu Platforms packages (DXE.dsc.inc overlay references EldenPhase2Pkg/EldenPayloadDxe.inf)
for drv, pkg in (('EldenPayloadDxe', 'EldenPhase2Pkg'), ('EldenRamDiskDxe', 'EldenPhase1Pkg')):
    sdir = sb / 'uefi/drivers' / drv
    ddir = mu / 'Platforms' / pkg
    ddir.mkdir(parents=True, exist_ok=True)
    for f in sdir.iterdir():
        if f.is_file():
            shutil.copy2(f, ddir / f.name)
# Also place non-pkg drivers used by overlays if needed (EldenPayloadLoader etc.)
for drv in ('EldenPayloadLoader', 'EldenUfsStage2'):
    sdir = sb / 'uefi/drivers' / drv
    ddir = mu / 'Platforms' / f'{drv}Pkg'
    ddir.mkdir(parents=True, exist_ok=True)
    for f in sdir.iterdir():
        if f.is_file():
            shutil.copy2(f, ddir / f.name)

# UniXNU package overlays & patches on a copy of core/package + DarwinBoot driver
unx_pkg = t / 'uefi-unixnu'
if unx_pkg.exists():
    shutil.rmtree(unx_pkg)
shutil.copytree(core, unx_pkg, ignore=shutil.ignore_patterns('.git', 'out', '.cache'))

ov_unx = sb / 'uefi/overlays/UniXNU'
for src in ov_unx.rglob('*'):
    if src.is_file():
        dst = unx_pkg / src.relative_to(ov_unx)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

for p in (sb / 'uefi/patches/uefi').glob('*.patch'):
    try:
        apply_if_needed(unx_pkg, p)
    except Exception as e:
        print('WARN: UEFI patch skipped:', p.name, e, flush=True)

# DarwinBoot: checkout pinned 5243c68 into unx_pkg/drivers/DarwinBoot and apply elden-ledger-and-appos.patch
db_dir = unx_pkg / 'drivers/DarwinBoot'
if db_dir.exists():
    shutil.rmtree(db_dir)
db_dir.mkdir(parents=True)
run(['git', 'init', '-q', '-b', 'main'], cwd=db_dir)
run(['git', 'remote', 'add', 'origin', 'https://github.com/UniXNU/DarwinBoot.git'], cwd=db_dir)
run(['git', 'fetch', '-q', '--depth=1', 'origin', '5243c68ec332a227fe3680cd5da6d5a0e127035c'], cwd=db_dir)
run(['git', 'checkout', '-q', '--detach', 'FETCH_HEAD'], cwd=db_dir)
apply_if_needed(db_dir, sb / 'uefi/patches/darwinboot/elden-ledger-and-appos.patch')

# 2.4 Remove Surface/WoA-only TrustZone SCM modules (absent from stock Lenovo uefi_a/b partitions) and
# hoist SimpleFbDxe (GOP) to the very front of APRIORI so screen + EldenPayloadDxe indicator work from DXE start.
dev_inc_dir = mu / 'Platforms/PakalaPkg/Device/lenovo-y700g4'
drop_names = {'scmdxecompat.inf', 'tzdxela.inf', 'shmbbridgedxela.inf', 'shmbbridgedxe.inf', 'shmb' }
import re as _re
for fname in ('DXE.inc', 'APRIORI.inc'):
    fpath = dev_inc_dir / fname
    lines = fpath.read_text(encoding='utf-8').splitlines()
    out_lines = []
    skipping_block = 0
    for ln in lines:
        low = ln.lower()
        if any(k in low for k in ('scmdxecompat', 'tzdxela', 'shmbridgedxela')) and not ln.lstrip().startswith('#'):
            # skip this line; if it opens a FILE block, skip until closing brace
            if '{' in ln:
                skipping_block += ln.count('{') - ln.count('}')
            print(f'Removed from {fname}: {ln.strip()}')
            continue
        if skipping_block > 0:
            skipping_block += ln.count('{') - ln.count('}')
            continue
        out_lines.append(ln)
    if fname == 'APRIORI.inc':
        # move SimpleFbDxe entry to right after Pcd.inf line
        sfb_lines = [l for l in out_lines if 'simplefb' in l.lower() and not l.lstrip().startswith('#')]
        out_lines = [l for l in out_lines if not ('simplefb' in l.lower() and not l.lstrip().startswith('#'))]
        if sfb_lines:
            for idx, l in enumerate(out_lines):
                if 'Pcd.inf' in l or 'pcd.inf' in l.lower():
                    out_lines[idx+1:idx+1] = sfb_lines
                    print('Hoisted SimpleFbDxe to APRIORI index right after Pcd.inf')
                    break
    fpath.write_text('\n'.join(out_lines) + '\n', encoding='utf-8')
# 2.5 DEBUG firmware + guaranteed auto-reset timer on EldenPayloadDxe so hangs never brick the session.
# Patch EldenPayloadDxe.c: arm a 60-second one-shot timer at driver entry that calls ResetSystem (cold).
# When DarwinBoot later calls ExitBootServices, UEFI timers are destroyed along with boot services.
ep_c = mu / 'Platforms/EldenPhase2Pkg/EldenPayloadDxe.c'
ep_txt = ep_c.read_text(encoding='utf-8')
if 'EldenGuaranteedReset60' not in ep_txt:
    ep_txt = "#include <Library/UefiRuntimeServicesTableLib.h>\n" + ep_txt
    cb = r"""
STATIC
EFIAPI
VOID
EldenGuaranteedReset60 (
  IN EFI_EVENT  Event,
  IN VOID       *Context
  )
{
  gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
  for (;;) { __asm__ volatile ("wfi"); }
}
"""
    # insert callback before EldenPayloadDxeEntry definition
    marker = 'EFI_STATUS\nEFIAPI\nEldenPayloadDxeEntry'
    if marker not in ep_txt:
        raise RuntimeError('EldenPayloadDxeEntry marker not found')
    ep_txt = ep_txt.replace(marker, cb + '\n' + marker, 1)
    # arm timer right after EldenStartIndicator (); in entry
    arm_anchor = '  EldenStartIndicator ();\n'
    arm_code = arm_anchor + r"""
  {
    EFI_EVENT ResetTimer;
    if (EFI_ERROR (gBS->CreateEvent (EVT_TIMER | EVT_NOTIFY_SIGNAL, TPL_NOTIFY, EldenGuaranteedReset60, NULL, &ResetTimer))) {
      ResetTimer = NULL;
    }
    if (ResetTimer != NULL) {
      gBS->SetTimer (ResetTimer, TimerRelative, 60 * 10000000ULL);
    }
    DEBUG ((DEBUG_ERROR, "\n*** ELDEN: 60s DXE auto-reset armed ***\n"));
  }
"""
    if arm_anchor not in ep_txt:
        raise RuntimeError('EldenStartIndicator anchor not found')
    ep_txt = ep_txt.replace(arm_anchor, arm_code, 1)
    ep_c.write_text(ep_txt, encoding='utf-8')
    # Ensure INF links UefiRuntimeServicesTableLib for gRT->ResetSystem
    ep_inf = mu / 'Platforms/EldenPhase2Pkg/EldenPayloadDxe.inf'
    inf_txt = ep_inf.read_text(encoding='utf-8')
    if 'UefiRuntimeServicesTableLib' not in inf_txt:
        inf_txt = inf_txt.replace('  UefiBootServicesTableLib\n', '  UefiBootServicesTableLib\n  UefiRuntimeServicesTableLib\n')
        ep_inf.write_text(inf_txt, encoding='utf-8')
        print('Added UefiRuntimeServicesTableLib to EldenPayloadDxe.inf')
    print('Patched EldenPayloadDxe.c with 60s guaranteed DXE auto-reset')

# 3. Ensure PmicDxeLA.efi (274432 B) is in PatchedBinaries
fw_extra = t / 'vendor-fw/PmicDxeLA.efi'
pmic_dst = mu / 'Platforms/PakalaPkg/Device/lenovo-y700g4/PatchedBinaries/PmicDxeLa.efi'
if fw_extra.is_file():
    shutil.copy2(fw_extra, pmic_dst)

# Remove UFSDxe inclusion if present (release-uefi-notes says exclude UFSDxe, UniXNURamDiskDxe, EldenRamDiskDxe)
# Use ELDEN_PHASE2=1 and ELDEN_EMBEDDED_PAYLOAD=1; check PakalaNoSb.dsc !ifdef ELDEN_PHASE2 -> -DELDEN_EMBEDDED_PAYLOAD=1
# Also patch DXE.dsc.inc if EldenPayloadDxe path differs.

# 4. Fetch BaseCrypto Mu_CryptoBin v1.1.3
crypto_dir = t / 'basecrypto'
marker = crypto_dir / 'Driver/Bin/CryptoDriver.inc.dsc'
if not marker.is_file():
    zpath = t / 'Mu_CryptoBin_v1_1_3.zip'
    url = 'https://github.com/microsoft/mu_crypto_release/releases/download/v1.1.3/Mu_CryptoBin_v1_1_3.zip'
    urllib.request.urlretrieve(url, zpath)
    crypto_dir.mkdir(exist_ok=True)
    with zipfile.ZipFile(zpath) as zf:
        zf.extractall(crypto_dir)
    zpath.unlink(missing_ok=True)

# 5. Build BaseTools
base = mu / 'MU_BASECORE'
bt = base / 'BaseTools'
if not (bt / 'Source/C/bin/GenFw').is_file():
    run(['make', '-C', str(bt / 'Source/C'), '-j6'])

# 6. EDK2 build environment with LLVM 20/22
llvm_bin = Path('/opt/homebrew/opt/llvm@20/bin')
if not (llvm_bin / 'lld-link').is_file():
    lld_p = subprocess.check_output(['brew', '--prefix', 'lld@20'], text=True).strip()
    clang_dir = llvm_bin
else:
    clang_dir = llvm_bin
edk_llvm = t / 'edk2-llvm'
edk_llvm.mkdir(exist_ok=True)
for name in ('clang', 'llvm-lib', 'llvm-rc'):
    src = llvm_bin / name
    if src.exists():
        (edk_llvm / name).unlink(missing_ok=True)
        (edk_llvm / name).symlink_to(src)
for cand in (llvm_bin / 'lld-link', Path('/opt/homebrew/opt/lld/bin/lld-link'), Path('/opt/homebrew/opt/lld@20/bin/lld-link')):
    if cand.exists():
        (edk_llvm / 'lld-link').unlink(missing_ok=True)
        (edk_llvm / 'lld-link').symlink_to(cand)
        break

conf = mu / 'Build/Conf'
conf.mkdir(parents=True, exist_ok=True)
for name in ('target', 'tools_def', 'build_rule'):
    shutil.copy2(bt / 'Conf' / f'{name}.template', conf / f'{name}.txt')

packages = [
    mu, mu / 'Platforms', unx_pkg / 'package', unx_pkg / 'drivers/DarwinBoot',
    base, mu / 'Common/MU', mu / 'Common/MU_TIANO', mu / 'Common/MU_OEM_SAMPLE',
    mu / 'Silicon/Arm/MU_TIANO', mu / 'Features/DFCI', mu / 'Features/CONFIG',
    mu / 'Binaries', mu / 'Silicon/QC/Sm8750', mu / 'Platforms/CranePkg', mu / 'Platforms/SurfaceDuoACPI',
]
env = dict(os.environ)
env['WORKSPACE'] = str(mu)
env['PACKAGES_PATH'] = os.pathsep.join(str(p) for p in packages)
env['EDK_TOOLS_PATH'] = str(bt)
env['CONF_PATH'] = str(conf)
env['PYTHON_COMMAND'] = sys.executable
env['CLANG_BIN'] = str(edk_llvm) + os.sep
env['PATH'] = os.pathsep.join([str(edk_llvm), str(bt / 'BinWrappers/PosixLike'), str(bt / 'Source/C/bin'), env.get('PATH', '')])

crypto_rel = os.path.relpath(crypto_dir, mu)
cmd = [
    str(bt / 'BinWrappers/PosixLike/build'),
    '-p', 'PakalaPkg/PakalaNoSb.dsc', '-a', 'AARCH64', '-b', os.environ.get('UEFI_BUILD_TARGET', 'DEBUG'), '-t', 'CLANGPDB', '-n', '6',
    '-D', 'TARGET_DEVICE=lenovo-y700g4', '-D', 'FDT=y700g4.dtb',
    '-D', f'SHARED_CRYPTO_PATH={crypto_rel}',
    '-D', 'ELDEN_PHASE2=1', '-D', 'ELDEN_EMBEDDED_PAYLOAD=1',
]
try:
    run(cmd, cwd=mu, env=env)
except subprocess.CalledProcessError:
    # Fallback: try CLANGPDB with native xcrun clang via CLANG_BIN?
    raise

fd_src = mu / 'Build/PakalaPkg' / (os.environ.get('UEFI_BUILD_TARGET', 'DEBUG') + '_CLANGPDB') / 'FV' / 'SM8750_EFI.fd'
assert fd_src.is_file() and fd_src.stat().st_size == 0x400000, f'FD wrong: {fd_src.exists()}'
shutil.copy2(fd_src, out / 'SILICIUM_UEFI.fd')
print('UEFI FD built OK:', out / 'SILICIUM_UEFI.fd', flush=True)



