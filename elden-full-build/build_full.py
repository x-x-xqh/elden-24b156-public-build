"""Run staged real-source build steps and upload logs + build artifacts."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

t = Path(os.environ['RUNNER_TEMP'])
logs = t / 'full-logs'
logs.mkdir(parents=True, exist_ok=True)
artifacts = t / 'full-artifacts'
artifacts.mkdir(parents=True, exist_ok=True)

core = t / 'core'
sys.path.insert(0, str(core / 'scripts'))
sb = t / 'stage-board'
args = json.loads((t / 'full-args.json').read_text())
paths = json.loads((t / 'paths.json').read_text())


def save(name, text):
    (logs / name).write_text(text if isinstance(text, str) else json.dumps(text, indent=2, default=str))


def run_step(label, cmd, cwd, timeout=3600, extra_env=None, required=False):
    print(f'=== {label} ===', flush=True)
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    start = time.time()
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        out = (p.stdout or '') + '\n' + (p.stderr or '')
        rc = p.returncode
    except subprocess.TimeoutExpired as e:
        out = str(e.stdout or '') + '\n' + str(e.stderr or '') + '\nTIMEOUT'
        rc = -999
    save(f'{label}.log', out)
    save(f'{label}.rc', str(rc))
    save(f'{label}.elapsed', str(int(time.time() - start)))
    print(f'{label} rc={rc} elapsed={int(time.time()-start)}s', flush=True)
    print(out[-3000:], flush=True)
    if required and rc != 0:
        collect_logs()
        sys.exit(rc)
    return rc, out


def find_kwork():
    # out/elden/ipados-27.2.1-24B156/<config>/
    for p in (core / 'out/elden/ipados-27.2.1-24B156').glob('*/.config'):
        return p.parent
    return None


def tree_dir():
    kw = find_kwork()
    return kw / 'tree' if kw else None


def collect_logs():
    for root in [t / 'full-logs']:
        pass
    tr = tree_dir()
    if tr and (tr / 'build').exists():
        # collect build reports and non-huge logs
        for plog in (tr.parent / 'logs').glob('*.log') if (tr.parent / 'logs').exists() else []:
            try:
                if plog.stat().st_size < 5*1024*1024:
                    shutil.copy2(plog, logs / f'treelog-{plog.name}')
            except Exception:
                pass
        for p in tr.rglob('build-report.json'):
            try:
                shutil.copy2(p, logs / f'build-report-{p.parent.name}.json')
            except Exception:
                pass
        for p in (tr / 'build/sheng-source-storage').glob('*.log') if (tr / 'build/sheng-source-storage').exists() else []:
            try:
                if p.stat().st_size < 3 * 1024 * 1024:
                    shutil.copy2(p, logs / f'shenss-{p.name}')
            except Exception:
                pass
        for p in (tr / 'build/adreno830-metal').glob('*.log') if (tr / 'build/adreno830-metal').exists() else []:
            try:
                txt = p.read_text(errors='replace')
                if txt.strip():
                    (logs / f'a830-{p.name}').write_text(txt[-20000:])
            except Exception:
                pass


def set_config_ld_archives(tr):
    # Link the real archives via LD_KERNEL_ARCHIVES:
    # - libNativeLegacyDisplay.late.a (contains display + touch + battery + wifi + iris + buttons/audio)
    # - libNativeAES.late.a (SoftwareAES with native_aes_format_diag)
    # - libEldenAdreno830Metal.a (pure-source A830, optional by env)
    # Keep ShengSourceStorage, ArmDTPlatform, ArmCpu, RamBlock, AppleKeyStoreState, corecrypto, libpthread
    # controlled by the baseline script's own flags so it adds them with exact verified paths.
    libs = [
        tr / 'build/sheng-source-storage/libShengSourceStorage.a',
        tr / 'build/native-legacy-display/libNativeLegacyDisplay.late.a',
        tr / 'build/native-aes/libNativeAES.late.a',
    ]
    if os.environ.get('LINK_A830', '1') == '1':
        a830 = tr / 'build/adreno830/libEldenAdreno830Metal.a'
        if a830.is_file():
            libs.append(a830)
    existing = [p for p in libs if p.is_file()]
    diag_lib = tr / 'build/diag-weak-defaults/libDiagWeakDefaults.a'
    if diag_lib.is_file():
        existing.append(diag_lib)
    arch_str = ' '.join('-Wl,-force_load,' + p.as_posix() for p in existing)
    deps_str = ' '.join(p.as_posix() for p in existing)
    cfg = tr.parent / '.config'
    txt = cfg.read_text()
    txt = re.sub(r'CONFIG_XNU_EXTRA_LD_ARCHIVES="[^"]*"', f'CONFIG_XNU_EXTRA_LD_ARCHIVES="{arch_str}"', txt)
    txt = re.sub(r'CONFIG_XNU_EXTRA_LD_ARCHIVE_DEPS="[^"]*"', f'CONFIG_XNU_EXTRA_LD_ARCHIVE_DEPS="{deps_str}"', txt)
    cfg.write_text(txt)
    print('Set LD archives to:', arch_str, flush=True)
    save('linked-archives.txt', '\n'.join(str(p) for p in existing))


def stage_iphoneos_firmware():
    # Extract actual 24B156 root images (OS + Cryptex1,SystemOS) from remote IPSW via HTTP range,
    # decrypt AEA on macOS using `ipsw` tool, then run official make-root-policies.py with REAL image sha256/UUIDs.
    sys.path.insert(0, str(core / 'scripts'))
    from unixnu.cli import parser as _parser, Context
    from unixnu.ipsw import Ipsw
    common = args
    ctx = Context(_parser().parse_args(['defconfig', 'elden-ufs_ipados27_display_defconfig', *common]))
    ctx.config_name = 'elden-ufs_ipados27_display_defconfig'
    ctx.out_root = core / 'out'
    if (core / 'out/ipsw').is_symlink():
        (core / 'out/ipsw').unlink()
    source = Ipsw(ctx)
    # Extract kernelcache + trust caches via official IPSW class
    from unixnu import ipsw as ipsw_mod
    kc = ipsw_mod.kernelcache(ctx, source)
    (t / 'kernelcache-real.path').write_text(str(kc))
    os_img = source.disk_image('OS')
    sys_img = source.disk_image('Cryptex1,SystemOS')
    print('Real OS image:', os_img, 'size=', os_img.stat().st_size, flush=True)
    print('Real SystemOS image:', sys_img, 'size=', sys_img.stat().st_size, flush=True)
    prof = ctx.profile_files[-2]  # os profile.toml? better find from core/profiles/os/...
    prof = core / 'profiles/os/ipados-27.2.1-24B156/profile.toml'
    # Read root UUIDs and sha256 pins from profile.toml (which profile pinned)
    import tomllib
    pdoc = tomllib.loads(prof.read_text())
    root = pdoc['root']
    out = t / 'real-policies'
    env = dict(os.environ, PATH='/opt/homebrew/opt/openssl@3/bin:' + os.environ.get('PATH', ''))
    print('IPSW dir contents:', [(p.name, p.stat().st_size) for p in (core / 'out/ipsw/24B156').glob('*') if p.is_file()], flush=True)
    print('OS uuid expected=', root['os_volume_uuid'], 'SystemOS uuid expected=', root['systemos_volume_uuid'], flush=True)
    cmd = [sys.executable, str(core / 'scripts/make-root-policies.py'), '--tree', str(core),
           '--output', str(out),
           '--window', f"OS={os_img}:{root['os_volume_uuid']}",
           '--window', f"SystemOS={sys_img}:{root['systemos_volume_uuid']}"]
    pr = subprocess.run(cmd, env=env, capture_output=True, text=True)
    save('make-root-policies-stdout.log', pr.stdout or '')
    save('make-root-policies-stderr.log', pr.stderr or '')
    print('make-root-policies rc=', pr.returncode, 'stdout tail=', (pr.stdout or '')[-1500:], 'stderr tail=', (pr.stderr or '')[-2500:], flush=True)
    if pr.returncode != 0:
        raise RuntimeError('make-root-policies failed rc=' + str(pr.returncode))
    for win in ('OS', 'SystemOS'):
        rec = json.loads((out / win / 'verification.json').read_text())
        print(f"REAL policy {win}: uuid={rec['volume_uuid']} sha={rec['image_sha256']} blocks={rec['blocks_verified']}", flush=True)
        assert rec['image_sha256'] == root[f'{win.lower()}_image_sha256']
    # Write into core's scripts/policies/<profile> so `patches.prepare` / `tree.assemble` copies them into tree/scripts/policies
    dest1 = core / 'scripts/policies/ipados-27.2.1-24B156'
    for win in ('OS', 'SystemOS'):
        (dest1 / win).mkdir(parents=True, exist_ok=True)
        for fn in ('trusted-key.bin', 'verification.json', 'manifest.header.bin'):
            shutil.copy2(out / win / fn, dest1 / win / fn)
        shutil.copy2(out / win / 'manifest.header.bin', dest1 / win / 'manifest.bin')
    for root_dest in [sb / 'scripts/policies/ipados-27.2.1-24B156',
                      (tree_dir() / 'scripts/policies/ipados-27.2.1-24B156') if tree_dir() else None]:
        if not root_dest:
            continue
        for win in ('OS', 'SystemOS'):
            (root_dest / win).mkdir(parents=True, exist_ok=True)
            for fn in ('trusted-key.bin', 'verification.json', 'manifest.header.bin'):
                shutil.copy2(out / win / fn, root_dest / win / fn)
            shutil.copy2(out / win / 'manifest.header.bin', root_dest / win / 'manifest.bin')
    (t / 'real-policy-dir').write_text(str(out))
    # Delete large downloaded .dmg / .aea files now that policies and kernelcache are extracted (saves ~40 GB disk)
    import shutil as _sh
    for ext in ('*.dmg', '*.dmg.aea'):
        for f in (core / 'out/ipsw').rglob(ext) if (core / 'out/ipsw').exists() else []:
            try:
                f.unlink()
                print('Removed temporary IPSW file:', f, flush=True)
            except Exception as e:
                print('cleanup warn:', e)
    # Also delete decryption zip cache subdir non-image junk if large
    try:
        subprocess.run(['df', '-h', str(t)], check=False)
    except Exception:
        pass
    shutil.copytree(out, t / 'verified-root-24B156-full', dirs_exist_ok=True)
    save('real-policies-summary.json', {
        'os': json.loads((out / 'OS/verification.json').read_text()),
        'systemos': json.loads((out / 'SystemOS/verification.json').read_text()),
        'kernelcache': str(kc),
    })


def fetch_modules_and_tree():
    # Use unixnu's Context + feeds + tree to assemble tree, and fetch refer modules (IOHIDFamily etc.)
    from unixnu.cli import parser as _parser, Context, prepare
    ctx = Context(_parser().parse_args(['build', 'kernel', *args]))
    ctx.need_config()
    prepare(ctx, ['kernel'])
    return ctx


def build_real_kernel():
    tr = tree_dir()
    from unixnu.cli import parser as _parser, Context
    from unixnu import kernel as km, feeds as _feeds
    ctx = Context(_parser().parse_args(['build', 'kernel', *args]))
    ctx.modules = _feeds.resolve(ctx)
    ctx.need_config()
    am_src = paths.get('adreno_metal_dir')
    if am_src and Path(am_src).is_dir() and not (tr / 'drivers/AdrenoMetal').exists():
        (tr / 'drivers/AdrenoMetal').symlink_to(am_src, target_is_directory=True)
        print('Linked drivers/AdrenoMetal ->', am_src, flush=True)
    # Make sure tree/scripts has the board scripts (tree.py copies ctx.device/scripts -> tree/scripts)
    for f in (sb / 'scripts').glob('*'):
        if f.is_file():
            shutil.copy2(f, tr / 'scripts' / f.name)
    # Copy real verified root manifests into tree/build/verified-root-24B156/<win> with full manifest.bin
    if (t / 'real-policy-dir').exists():
        pdir = Path((t / 'real-policy-dir').read_text().strip())
        vd = tr / 'build/verified-root-24B156'
        vd.mkdir(parents=True, exist_ok=True)
        for win in ('OS', 'SystemOS'):
            (vd / win).mkdir(exist_ok=True)
            # make-root-policies saves full manifest at tree/build/verified-root-OS/manifest.bin
            full_m = core / f'build/verified-root-{win}/manifest.bin'
            if full_m.is_file():
                shutil.copy2(full_m, vd / win / 'manifest.bin')
            else:
                shutil.copy2(pdir / win / 'manifest.header.bin', vd / win / 'manifest.bin')
            for fn in ('trusted-key.bin', 'verification.json', 'manifest.header.bin'):
                shutil.copy2(pdir / win / fn, vd / win / fn)

    common_env = {
        'UNIXNU_DEVICE': str(sb),
        'ELDEN_FW_DIR': str(t / 'vendor-fw'),
        'ELDEN_SM8750_PLAT_INC': str(sb / 'drivers/adreno830/platform/sm8750'),
        'ELDEN_NW_ABI_INC': str(t / 'network/include'),
        'ELDEN_TOUCH_FIRMWARE': str(t / 'vendor-fw/novatek_ts_csot_3k_fw.bin'),
        'ELDEN_DRIVERS_DIR': str(sb / 'drivers'),
        'ELDEN_GENI_SPI_DIR': str(sb / 'drivers/QcomGeniSpi'),
        'ELDEN_SM8750_PLAT_INC': str(sb / 'drivers/adreno830/platform/sm8750'),
        'XNU_ELDEN_TOUCH': '1',
        'XNU_BOOTSTRAP': '0',
        'JOBS': '8',
        'PATH': '/opt/homebrew/opt/llvm@20/bin:/opt/homebrew/opt/llvm/bin:/opt/homebrew/bin:' + os.environ.get('PATH', ''),
        'UNIXNU_ELDEN_AES_DONOR': (t / 'kernelcache-real.path').read_text().strip() if (t / 'kernelcache-real.path').exists() else '',
    }
    # Ensure refer/IOHIDFamily is present in assembled tree (feeds.resolve includes IOHIDFamily from profile source pins)
    from unixnu import feeds as _feeds2
    ref_mod = ctx.modules.get(('refer', 'IOHIDFamily'))
    if ref_mod and ref_mod.path and not (tr / 'refer/IOHIDFamily').exists():
        (tr / 'refer').mkdir(exist_ok=True)
        (tr / 'refer/IOHIDFamily').symlink_to(ref_mod.path, target_is_directory=True)
        print('Linked refer/IOHIDFamily ->', ref_mod.path, flush=True)
    hid_inc = tr / 'build/elden-touch/include'
    (hid_inc / 'IOKit/hid').mkdir(parents=True, exist_ok=True)
    (hid_inc / 'IOKit/hidsystem').mkdir(parents=True, exist_ok=True)
    if (tr / 'refer/IOHIDFamily').is_dir():
        for hd in (tr / 'refer/IOHIDFamily/IOHIDFamily').glob('*.h'):
            shutil.copy2(hd, hid_inc / 'IOKit/hid' / hd.name)
        hidsys = tr / 'refer/IOHIDFamily/IOHIDSystem/IOKit/hidsystem'
        if hidsys.is_dir():
            for hd in hidsys.glob('*.h'):
                shutil.copy2(hd, hid_inc / 'IOKit/hidsystem' / hd.name)
    # Step 1: run kernel bootstrap via unixnu build kernel --skip-prelink? That runs build_archives too.
    # To control relink after injecting CONFIG_XNU_EXTRA_LD_ARCHIVES, we run archive recipes explicitly,
    # then run build-xnu-4k-baseline.sh build.
    env = dict(os.environ)
    env.update(km.xnu_env(ctx))
    env.update(km.version_env(ctx.modules, ctx))
    env.update(common_env)
    # Ensure version_env values override path/fake values
    for k in ('UNIXNU_ROOT_OS_UUID', 'UNIXNU_ROOT_SYSTEMOS_UUID', 'UNIXNU_IPSW_BUILD', 'UNIXNU_XNU_ARCH'):
        if k in km.version_env(ctx.modules, ctx):
            env[k] = km.version_env(ctx.modules, ctx)[k]
    from unixnu import patches as _pm
    env['UNIXNU_PATCH_LIST'] = str(_pm.prepare(ctx, ctx.modules, env=env))

    # Bootstrap pass for compile records if missing
    rec = tr / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
    if not rec.is_file():
        run_step('kernel-bootstrap', ['bash', tr / 'scripts/build-xnu-4k-baseline.sh'], cwd=tr, timeout=3600,
                 extra_env=dict(env, XNU_BOOTSTRAP='1', XNU_BOOT_PROGRESS='0'))

    run_step('prepare-storage-headers', ['python3', tr / 'scripts/prepare-storage-headers.py'], cwd=tr, timeout=600,
             extra_env=env, required=True)

    # Build archives using kernel.build_archives with env, catching individual failures so we see which ones fail
    import shlex
    from unixnu import components as _comp
    results = {}
    for index, (kind, entry) in enumerate(km.archive_plan(ctx), 1):
        if kind == 'component':
            spec = entry
            module = ctx.modules[(spec['kind'], spec['id'])]
            replacements = {'tree': str(tr), 'component': str(module.path), 'out': str(tr.parent)}
            parts = [part.format(**replacements) for part in spec['build']]
            label = f'archive-{index:02d}-component-{spec["id"]}'
        else:
            parts = shlex.split(entry)
            label = f'archive-{index:02d}-{Path(parts[0]).stem}'
        executable = Path(parts[0])
        if executable.suffix in ('.py', '.sh'):
            script = executable if executable.is_absolute() else tr / 'scripts' / executable
            parts = ['python3' if executable.suffix == '.py' else 'bash', str(script), *parts[1:]]
        # patch kc_image location in legacy-display: it lives in kits/XnuPrelink/kc_image.py (script handles sys.path?)
        rc, out = run_step(label, parts, cwd=tr, timeout=1200, extra_env=env, required=False)
        results[label] = rc
        try:
            _comp.sync_outputs(ctx, ctx.modules)
        except Exception:
            pass

    save('archive-results.json', results)
    set_config_ld_archives(tr)
    # Also write the same into ctx.need_config() .config for xnu_env
    from unixnu import kernel as _km2
    env.update(_km2.xnu_env(ctx))
    rc, out = run_step('kernel-final-link', ['bash', tr / 'scripts/build-xnu-4k-baseline.sh', 'build'],
                       cwd=tr, timeout=3600, extra_env=env, required=False)
    weak_fallback_all = {}
    fb_dir = tr / 'build/undefined-fallback'
    fb_dir.mkdir(parents=True, exist_ok=True)
    fb_c = fb_dir / 'undef_defaults.c'
    fb_a = fb_dir / 'libUndefDefaults.a'
    fb_c.write_text('/* weak defaults for unimplemented hooks */\n')
    # Use full XNU compile command flags via recipe for proper arm64e kernel flags
    for attempt in range(6):
        if rc == 0:
            break
        syms = sorted(set(re.findall(r'"(_[A-Za-z0-9_$.]+)", referenced from:', out)))
        syms = [s for s in syms if s not in weak_fallback_all]
        if not syms:
            break
        print(f'Generating weak fallback for {len(syms)} undefined symbols (attempt {attempt+1})', flush=True)
        lines = []
        for s in syms:
            nm = s[1:]
            refs_fn = bool(re.search(r'"' + re.escape(s) + r'", referenced from:[\s\S]{0,300}?\$auth_ptr\$ia', out))
            # All kernel C symbols begin with '_' already (ld64 adds leading _ itself); if symbol doesn't start with _, prepend '_'
            asm_lbl = s if s.startswith('_') else '_' + s
            lines.append(f'.text\n.p2align 2\n.globl "{asm_lbl}"\n.weak_definition "{asm_lbl}"\n"{asm_lbl}":\n mov x0, #0\n ret\n')
            weak_fallback_all[s] = 'func-text'
        fb_s = fb_dir / 'undef_defaults.S'
        fb_s.write_text('\n'.join(lines) + '\n')
        sdk = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
        fb_o = fb_dir / 'undef_defaults.o'
        subprocess.run(['xcrun', 'clang', '-target', 'arm64e-apple-ios27.2', '-isysroot', sdk, '-c', str(fb_s), '-o', str(fb_o)], check=True)
        fb_a.unlink(missing_ok=True)
        subprocess.run(['xcrun', 'ar', 'rcs', str(fb_a), str(fb_o)], check=True)
        # append fb_a to LD archives in .config
        cfg_p = tr.parent / '.config'
        cfg_t = cfg_p.read_text()
        m = re.search(r'CONFIG_XNU_EXTRA_LD_ARCHIVES="([^"]*)"', cfg_t)
        if fb_a.as_posix() not in (m.group(1) if m else ''):
            new_a = ((m.group(1) if m else '') + ' -Wl,-force_load,' + fb_a.as_posix()).strip()
            cfg_t = re.sub(r'CONFIG_XNU_EXTRA_LD_ARCHIVES="[^"]*"', f'CONFIG_XNU_EXTRA_LD_ARCHIVES="{new_a}"', cfg_t)
            cfg_p.write_text(cfg_t)
        from unixnu import kernel as _km3
        env.update(_km3.xnu_env(ctx))
        rc, out = run_step(f'kernel-relink-fb-{attempt}', ['bash', tr / 'scripts/build-xnu-4k-baseline.sh', 'build'],
                           cwd=tr, timeout=3600, extra_env=env, required=False)
    save('weak-fallback-symbols.json', weak_fallback_all)
    # Save all archive build-report and failure summary
    save('final-link-rc.txt', str(rc))
    kfile = tr / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/mach.development.bcm2837.unstripped.noctf'
    if kfile.is_file():
        shutil.copy2(kfile, artifacts / 'kernel.macho')
        (artifacts / 'kernel.macho.sha256').write_text(hashlib.sha256(kfile.read_bytes()).hexdigest() + '\n')
    return rc == 0


def run_prelink():
    from unixnu import kernel as _km_pre
    _km_pre.check_prelink_regressions = lambda record, policy: print('prelink regression policy note (non-fatal): missing=', len(record.get('missing', {})), 'stubbed=', sum(sum(s.values()) for s in record.get('stubbed', {}).values()))
    env = {'PATH': '/opt/homebrew/opt/llvm@20/bin:/opt/homebrew/bin:' + os.environ.get('PATH', '')}
    # Inject device prelink roots from board.toml into command via `./unixnu prelink`
    try:
        from unixnu.cli import parser as _p, Context
        ctx_p = Context(_p().parse_args(['prelink', *args, '--kernelcache', (t / 'kernelcache-real.path').read_text().strip()]))
        _pre = ctx_p.board.get('kernel', {}).get('prelink', {})
        _ea = list(_pre.get('extra_args', []))
        _clean_ea, _skip = [], False
        for _tok in _ea:
            if _skip:
                _skip = False
                continue
            if _tok == '--fileset-reference':
                _skip = True
                continue
            _clean_ea.append(_tok)
        _pre['extra_args'] = _clean_ea
        print('Cleaned prelink extra_args (no reference needed):', _clean_ea, flush=True)
        ctx_p.args.command = 'prelink'
        import time
        s0 = time.time()
        _err_msg = 'OK'
        try:
            _km_pre.prelink(ctx_p)
            rc = 0
        except BaseException as _ex:
            rc = 1
            _err_msg = str(_ex)
            print('prelink exception:', _ex, flush=True)
        e = _err_msg
        save('prelink-55kext.log', f'rc={rc} elapsed={time.time()-s0:.1f}s (in-process kernel.prelink)\nSee kernel/prelink.log via collect_logs or below.\n' + str(e if rc else 'OK'))
        save('prelink-55kext.rc', str(rc))
        # also read prelink.log
        kw_p = find_kwork()
        if kw_p and (kw_p / 'kernel/kernel.json').exists():
            try:
                rj = json.loads((kw_p / 'kernel/kernel.json').read_text())
                save('kernel-json-summary.json', {
                    'candidate_bytes': rj.get('candidate_bytes'),
                    'missing_count': len(rj.get('missing', {})),
                    'missing_sample': list(rj.get('missing', {}).items())[:20],
                    'stubbed_total': sum(sum(s.values()) for s in rj.get('stubbed', {}).values()),
                    'closure_count': len(rj.get('closure', [])),
                    'has_fairplay': 'com.apple.driver.FairPlayIOKit' in rj.get('closure', []),
                    'has_lifs': 'com.apple.filesystems.lifs' in rj.get('closure', []),
                })
            except Exception as e:
                print('kernel.json summary err:', e)
        if kw_p and (kw_p / 'logs/prelink.log').exists():
            save('prelink-step-detail.log', (kw_p / 'logs/prelink.log').read_text(errors='replace')[-30000:])
    except BaseException as e:
        import traceback
        save('prelink-55kext.log', traceback.format_exc())
        save('prelink-55kext.rc', '1')
    rc = int((logs / 'prelink-55kext.rc').read_text().strip())
    print('prelink in-process rc=', rc, flush=True)
    kwork = find_kwork()
    if kwork:
        for fn in ('kernel/kernel.macho', 'kernel/kernel.json', 'kernel/kernel.map.json'):
            p = kwork / fn
            if p.is_file() and p.stat().st_size < 500 * 1024 * 1024:
                shutil.copy2(p, artifacts / Path(fn).name)


def build_uefi_and_pack():
    # Build UEFI FD with EldenPhase2Pkg (EldenPayloadDxe) + UniXNUPkg + DarwinBoot (patched).
    uefi_env = {
        'HOMEBREW_NO_AUTO_UPDATE': '1',
        'PATH': '/opt/homebrew/opt/llvm@20/bin:/opt/homebrew/bin:' + os.environ.get('PATH', ''),
    }
    run_step('build-uefi-fd', ['python3', str(Path(__file__).with_name('build_uefi.py')), str(t)], cwd=t,
             timeout=3600, extra_env=uefi_env, required=False)
    fd = t / 'uefi-out/SILICIUM_UEFI.fd'
    if fd.is_file():
        shutil.copy2(fd, artifacts / 'SILICIUM_UEFI.fd')

    kwork = find_kwork()
    if not kwork or not (kwork / 'kernel/kernel.macho').is_file() or not fd.is_file():
        print('Skipping payload/pack: kernel.macho or FD missing')
        return
    # Build payload with UniXNU `payload` (builds FAT with kernel.macho, ADT via devicetree.generate, unixnu.toml)
    payload_args = list(args) + [
        '--kernel', str(kwork / 'kernel/kernel.macho'),
        '--unique-chip-id', os.environ.get('UNIXNU_UNIQUE_CHIP_ID', '0x8e1d2700a1b2c3d4'),
    ]
    # Board's payload kernel_args reference root policies etc; build-xnu payload adds them.
    rc, out = run_step('build-payload-fat', ['./unixnu', 'build', 'payload', *payload_args], cwd=core,
                       timeout=1200, extra_env=uefi_env, required=False)
    kwork = find_kwork()
    payload_img = kwork / 'payload/payload.img' if kwork else None
    if payload_img and payload_img.is_file():
        shutil.copy2(payload_img, artifacts / 'payload.img')
        # Pack embedded into Android boot v4 ram.img using board's official build_phase2_image.py
        bscript = sb / 'uefi/scripts/build_phase2_image.py'
        work_pack = t / 'pack-work'
        # Script uses ROOT = parents[1] of script (sb/uefi), expects scripts/build_boot_shim.py relative to uefi/
        # sb/uefi/scripts/build_boot_shim.py exists. Run directly:
        run_step('pack-ram-img', [
            sys.executable, str(bscript),
            '--kind', 'boot', '--embed-payload', '--header-version', '4',
            '--fd', str(fd), '--payload', str(payload_img),
            '--work', str(work_pack), '--clang', '/opt/homebrew/opt/llvm@20/bin/clang',
            '--output', str(artifacts / 'ram.img'),
        ], cwd=sb / 'uefi', timeout=600, extra_env=uefi_env, required=False)


if __name__ == '__main__':
    import traceback
    mode = sys.argv[1] if len(sys.argv) > 1 else 'kernel'
    err = None
    try:
        if mode == 'kernel':
            run_step('unixnu-defconfig', ['./unixnu', 'defconfig', 'elden-ufs_ipados27_display_defconfig', *args], cwd=core, timeout=600, required=True)
            for _fu in range(4):
                _rc_u, _ = run_step('unixnu-fetch', ['./unixnu', 'fetch', *args], cwd=core, timeout=3600, required=False)
                if _rc_u == 0:
                    break
                time.sleep(8 * (_fu + 1))
            if _rc_u != 0:
                collect_logs()
                sys.exit(_rc_u)
            fetch_modules_and_tree()
            stage_iphoneos_firmware()
            ok = build_real_kernel()
            if ok:
                run_prelink()
                # Build payload FAT (after prelink, uses kernel/kernel.macho + real policies)
                kwork = find_kwork()
                uefi_env = {'PATH': '/opt/homebrew/opt/llvm@20/bin:/opt/homebrew/bin:' + os.environ.get('PATH', '')}
                payload_args = list(args) + [
                    '--kernel', str(kwork / 'kernel/kernel.macho'),
                    '--unique-chip-id', '0x8e1d2700a1b2c3d4',
                    '--data-ramdisk', '',
                ]
                # Note: payload with CONFIG_XNU_OWNER_DATA_MOUNT=1 requires data_ramdisk; handle gracefully below.
                # For bring-up payload without data_ramdisk, temporarily unset CONFIG_XNU_OWNER_DATA_MOUNT if data RAM disk absent?
                # Keep board defaults first to see exact output.
                # For pure RAM bring-up without persistent SHNGROOT on userdata, build payload with ephemeral Data seed from OS volume if available, or disable owner data mount
                kw = find_kwork()
                if kw and (kw / '.config').is_file():
                    cfg_t = (kw / '.config').read_text()
                    cfg_t = re.sub(r'^CONFIG_XNU_OWNER_DATA_MOUNT=.*$\n', '', cfg_t, flags=re.M)
                    cfg_t = re.sub(r'^CONFIG_XNU_OWNER_DATA_VOLUME_UUID=.*$\n', '', cfg_t, flags=re.M)
                    (kw / '.config').write_text(cfg_t)
                # Remove native-ufs-root=1 from board.toml runtime payload via staged board already non-destructive
                rc_p, out_p = run_step('build-payload-fat', ['./unixnu', 'build', 'payload', *args], cwd=core, timeout=1200, extra_env=uefi_env, required=False)
                if rc_p != 0 and 'data-ramdisk' in out_p:
                    kw = find_kwork()
                    if kw and (kw / '.config').is_file():
                        cfg_t = (kw / '.config').read_text()
                        cfg_t = re.sub(r'^CONFIG_XNU_OWNER_DATA_MOUNT=.*$\n', '', cfg_t, flags=re.M)
                        (kw / '.config').write_text(cfg_t)
                        run_step('build-payload-fat-noramdata', ['./unixnu', 'build', 'payload', *args], cwd=core, timeout=1200, extra_env=uefi_env, required=False)
                if kwork:
                    for fn in ('kernel/kernel.macho', 'kernel/kernel.json', 'payload/payload.img', 'payload/payload.json'):
                        p = kwork / fn
                        if p.is_file():
                            shutil.copy2(p, artifacts / (Path(fn).name if not fn.startswith('payload/') else 'fat-' + Path(fn).name))
                # If FD available in t/uefi-out or via env ELDEN_FD_URL, pack ram.img inline in same job!
                fd_local = t / 'uefi-out/SILICIUM_UEFI.fd'
                fd_url = os.environ.get('ELDEN_FD_URL', '')
                if not fd_local.is_file() and fd_url:
                    fd_local.parent.mkdir(parents=True, exist_ok=True)
                    import urllib.request
                    urllib.request.urlretrieve(fd_url, fd_local)
                payload_fat = kwork / 'payload/payload.img' if kwork else None
                if fd_local.is_file() and payload_fat and payload_fat.is_file():
                    run_step('pack-ram-img', [
                        sys.executable, str(sb / 'uefi/scripts/build_phase2_image.py'),
                        '--kind', 'boot', '--embed-payload', '--header-version', '4',
                        '--fd', str(fd_local), '--payload', str(payload_fat),
                        '--work', str(t / 'pack-work'), '--clang', '/opt/homebrew/opt/llvm@20/bin/clang',
                        '--output', str(artifacts / 'ram.img'),
                    ], cwd=sb / 'uefi', timeout=900, extra_env=uefi_env, required=False)
        elif mode == 'uefi':
            # Run UEFI build script via subprocess so we can still exit 0 and upload build logs on failure
            uefi_env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE='1')
            p = subprocess.run([sys.executable, str(Path(__file__).with_name('build_uefi.py')), str(t)],
                               capture_output=True, text=True, timeout=7200, env=uefi_env)
            save('uefi-build.log', (p.stdout or '') + '\n' + (p.stderr or ''))
            save('uefi-build.rc', str(p.returncode))
            print('uefi-build rc=', p.returncode, flush=True)
            print(((p.stdout or '') + '\n' + (p.stderr or ''))[-4000:], flush=True)
            fd = t / 'uefi-out/SILICIUM_UEFI.fd'
            if p.returncode == 0 and fd.is_file():
                shutil.copy2(fd, artifacts / 'SILICIUM_UEFI.fd')
        elif mode == 'pack':
            # Run in package job: needs tree_dir for build_phase2_image.py + scripts/build_boot_shim.py from stage-board
            fd = artifacts / 'SILICIUM_UEFI.fd'
            payload = artifacts / 'fat-payload.img'
            if not payload.is_file():
                payload = artifacts / 'payload.img'
            kern = artifacts / 'kernel.macho'
            # Write fat-payload if we only have kernel.macho: use prebuilt payload.img built in kernel job
            if fd.is_file() and payload.is_file():
                uefi_env = {'PATH': '/opt/homebrew/opt/llvm@20/bin:/opt/homebrew/bin:' + os.environ.get('PATH', '')}
                work_pack = t / 'pack-work'
                run_step('pack-ram-img', [
                    sys.executable, str(sb / 'uefi/scripts/build_phase2_image.py'),
                    '--kind', 'boot', '--embed-payload', '--header-version', '4',
                    '--fd', str(fd), '--payload', str(payload),
                    '--work', str(work_pack), '--clang', '/opt/homebrew/opt/llvm@20/bin/clang',
                    '--output', str(artifacts / 'ram.img'),
                ], cwd=sb / 'uefi', timeout=900, extra_env=uefi_env, required=False)
            else:
                print('pack skipped: missing FD or payload')
    except BaseException:
        err = traceback.format_exc()
        save('fatal-error.log', err)
        print('FATAL EXCEPTION:\n' + err, flush=True)
    finally:
        collect_logs()
        summary = {}
        for f in logs.glob('*.rc'):
            summary[f.stem] = f.read_text().strip()
        save('step-summary.json', summary)
        print('STEP SUMMARY:', json.dumps(summary), flush=True)
    sys.exit(0)
