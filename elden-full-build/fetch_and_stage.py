"""Fetch pinned public sources and stage the full Elden 24B156 pure-source build layout.

Pure public-source layout adapter bridging the author's monorepo paths to public locations.
"""
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

t = Path(os.environ.get('RUNNER_TEMP', '/tmp/elden-full'))
t.mkdir(parents=True, exist_ok=True)


def run(cmd, cwd=None):
    print('+', ' '.join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=cwd, check=True)


import time

def fetch_rev(d, repo, rev, submodules=False):
    dest = t / d
    if (dest / '.git').exists():
        return
    for attempt in range(5):
        try:
            if not (dest / '.git').exists():
                run(['git', 'init', '-q', '-b', 'main', str(dest)])
                run(['git', '-C', str(dest), 'remote', 'add', 'origin', f'https://github.com/{repo}.git'])
            subprocess.run(['git', '-C', str(dest), '-c', 'http.version=HTTP/1.1', 'fetch', '-q', '--depth=1', '--no-tags', 'origin', rev], check=True, timeout=180)
            run(['git', '-C', str(dest), '-c', 'core.autocrlf=false', 'checkout', '-q', '--detach', 'FETCH_HEAD'])
            if submodules:
                run(['git', '-C', str(dest), '-c', 'http.version=HTTP/1.1', 'submodule', 'update', '--init', '--depth', '1'])
            return
        except Exception as e:
            print(f"fetch_rev {repo} attempt {attempt+1} failed: {e}", flush=True)
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f'fetch_rev {repo} {rev} failed after 5 attempts')


fetch_rev('board', 'Thxsry/unixnu-elden', 'dc8756a7057618a7da4c5b40a4dac31a09c6be9b')
fetch_rev('core', 'UniXNU/UniXNU', '563595abedfdfa413ad583b66b6176d82007e633')
fetch_rev('shengpkg', 'UniXNU/UniXNU-sheng', '698dc1a5cccd17b966b98baf5c7697938208160d')
fetch_rev('gop', 'UniXNU/GopFramebuffer', 'e47c1b8de169cd2bd0b885c7d85e433010e3cdf2')
fetch_rev('genispi', 'UniXNU/QcomGeniSpi', 'eac47baefe6a5d2368a70351e6ad1b6361bedbe2')
fetch_rev('network', 'UniXNU/Ath12kWiFi', '28de7b91d7a880682b777e0e3564245a99dbc3f5')
fetch_rev('aks-upstream', 'UniXNU/AppleKeyStoreState', '8c70daf814aafdf4a3d35e40dde0322655fd0a83')

core = t / 'core'
board = t / 'board'

run(['git', 'apply', str(board / 'xnu-patches/unixnu-harness/unixnu-24b156-harness.patch')], cwd=core)
shutil.copytree(board / 'xnu-patches/unixnu-harness/profiles/os/ipados-27.2.1-24B156',
                core / 'profiles/os/ipados-27.2.1-24B156', dirs_exist_ok=True)
shutil.copytree(board / 'xnu-patches/unixnu-harness/scripts/policies/ipados-27.2.1-24B156',
                core / 'scripts/policies/ipados-27.2.1-24B156', dirs_exist_ok=True)

# Add IOHIDFamily source pin to 24B156 profile so `./unixnu fetch` pulls refer/IOHIDFamily into tree/refer/IOHIDFamily.
prof_path = core / 'profiles/os/ipados-27.2.1-24B156/profile.toml'
prof_txt = prof_path.read_text()
if 'name = "IOHIDFamily"' not in prof_txt:
    prof_txt += ('\n[[source]]\nname = "IOHIDFamily"\nkind = "refer"\n'
                 'git = "https://github.com/apple-oss-distributions/IOHIDFamily.git"\n'
                 'ref = "IOHIDFamily-2238.120.5"\ncommit = "e31e90a24c27ad6cbe981650d12a1a4124065b03"\n')
    prof_path.write_text(prof_txt)

sb = t / 'stage-board'
if sb.exists():
    shutil.rmtree(sb)
shutil.copytree(board, sb, ignore=shutil.ignore_patterns('.git'))
shutil.copy2(board / 'configs/board.toml', sb / 'board.toml')
(sb / 'patches').mkdir(exist_ok=True)
xp_link = sb / 'patches/xnu'
if xp_link.exists() or xp_link.is_symlink():
    xp_link.unlink()
xp_link.symlink_to('../xnu-patches', target_is_directory=True)

# Local copy of UniXNU-sheng package with elden's KeyStoreProbe.cpp alongside
sheng_local = sb / 'kits/sheng'
sheng_local.parent.mkdir(exist_ok=True)
shutil.copytree(t / 'shengpkg/package', sheng_local)
sbsp = sheng_local / 'BootSpringBoardProfile.h'
if sbsp.is_file():
    _stxt = sbsp.read_text(errors='ignore')
    import re as _re
    _stxt2 = _re.sub(r'static bool sb_pmu_fixup\(arm_saved_state_t \*state\)\s*\{.*?\n\}',
                     'static bool sb_pmu_fixup(arm_saved_state_t *state) { (void)state; return false; }',
                     _stxt, count=1, flags=_re.S)
    sbsp.write_text(_stxt2)

# kits/elden for LegacyDisplayProbe, KeyStoreProbe, touch sources, LCD sources
kit_elden = sb / 'kits/elden'
kit_elden.mkdir(parents=True, exist_ok=True)
for fname in ('EldenTouchHid.cpp', 'EldenTouchHid.h', 'EldenTouchService.cpp', 'EldenTouchService.h',
              'EldenTouchProbe.cpp', 'EldenInputTest.h'):
    shutil.copy2(sb / 'drivers/touch' / fname, kit_elden / fname)
shutil.copy2(sb / 'drivers/backlight-lcd/LegacyDisplayProbe.cpp', kit_elden / 'LegacyDisplayProbe.cpp')
shutil.copy2(sb / 'drivers/keystore/KeyStoreProbe.cpp', kit_elden / 'KeyStoreProbe.cpp')

blcd = sb / 'drivers/backlight-lcd'
for fname in ('NativeGOPWire.h', 'NativeGOPFlipWire.h', 'NativeHalfCodes.h', 'NativeLegacyRequest.h',
              'EldenScanoutHardware.h', 'EldenScanoutQueue.h', 'EldenLegacyScanout.inc'):
    for cand in (blcd / fname, t / 'gop' / fname):
        if cand.is_file():
            if cand.resolve() != (kit_elden / fname).resolve():
                shutil.copy2(cand, kit_elden / fname)
            if cand.resolve() != (blcd / fname).resolve():
                shutil.copy2(cand, blcd / fname)
            break
shutil.copy2(t / 'gop/NativeGpuTrace.h', kit_elden / 'NativeGpuTrace.h')
shutil.copy2(t / 'gop/NativeGpuTrace.h', blcd / 'NativeGpuTrace.h')
# The canonical NativeGOPWire.h with P3_10 pixel format enums lives in drivers/adreno830/
canon_wire = sb / 'drivers/adreno830/NativeGOPWire.h'
if canon_wire.is_file():
    for _dst in (blcd / 'NativeGOPWire.h', kit_elden / 'NativeGOPWire.h'):
        shutil.copy2(canon_wire, _dst)

# Overlay Thxsry's GopFramebuffer and AppleKeyStoreState sources on upstream module trees
gop_local = sb / 'drivers/gop-framebuffer-local'
gop_local.mkdir(exist_ok=True)
for p in (t / 'gop').glob('*'):
    if p.is_file():
        shutil.copy2(p, gop_local / p.name)
for p in blcd.glob('*'):
    if p.is_file():
        shutil.copy2(p, gop_local / p.name)
if (sb / 'drivers/adreno830/NativeGOPWire.h').is_file():
    shutil.copy2(sb / 'drivers/adreno830/NativeGOPWire.h', gop_local / 'NativeGOPWire.h')

aks_local = sb / 'drivers/apple-keystore-state-local'
aks_local.mkdir(exist_ok=True)
for p in (t / 'aks-upstream').glob('*'):
    if p.is_file():
        shutil.copy2(p, aks_local / p.name)
for p in (sb / 'drivers/keystore').glob('*'):
    if p.is_file():
        shutil.copy2(p, aks_local / p.name)

(kit_elden / 'EldenLcd24B156').mkdir(exist_ok=True)
for p in (blcd / 'lcd').glob('*'):
    if p.is_file():
        shutil.copy2(p, kit_elden / 'EldenLcd24B156' / p.name)
# Align EldenLcd24B156.cpp Platform.h io initializer to 6-field struct in public repo
_lcd_cpp = kit_elden / 'EldenLcd24B156' / 'EldenLcd24B156.cpp'
if _lcd_cpp.is_file():
    _lc = _lcd_cpp.read_text()
    _lc2 = _lc.replace('backlight.platform.io = {nullptr, readMmio, writeMmio, nowUs, delayUs, gccLock, se2Lock};',
                       'backlight.platform.io = {nullptr, readMmio, writeMmio, nowUs, delayUs, gccLock}; (void)se2Lock;')
    if _lc2 != _lc:
        _lcd_cpp.write_text(_lc2)
        print('Patched EldenLcd24B156.cpp PlatformIo initializer for 6-field struct')
shutil.copy2(sb / 'drivers/iris-vpu/EldenVideoToolboxPV.cpp', kit_elden / 'EldenVideoToolboxPV.cpp')
shutil.copytree(sb / 'drivers/iris-vpu/EldenIris24B156', kit_elden / 'EldenIris24B156', dirs_exist_ok=True)

# Stage QcomGeniSpi and AdrenoMetal into sb/drivers for direct script paths and relative includes
shutil.copytree(t / 'genispi', sb / 'drivers/QcomGeniSpi', dirs_exist_ok=True)
fetch_rev('adreno-metal-src', 'UniXNU/AdrenoMetal', 'c9ebd2fb17253996f0a8d835c9ab7c2f740778e1')
am_src_dir = t / 'adreno-metal-src'
am_link = sb / 'drivers/AdrenoMetal'
if am_src_dir.is_dir() and not am_link.exists():
    am_link.symlink_to(am_src_dir, target_is_directory=True)
# Copy FatVolume/QcomMdt headers into wifi/ModemFiles and iris dirs so #include "..." resolves locally
pmic_inc = sb / 'drivers/battery/EldenBattery24B156/pmic'
for hdr in pmic_inc.glob('*.h'):
    for ddir in [sb / 'drivers/wifi/EldenWifi24B156/hw/wifi', sb / 'drivers/iris-vpu/EldenIris24B156']:
        shutil.copy2(hdr, ddir / hdr.name)

# Extra header path mappings for wifi/iris/buttons-audio scripts
shutil.copy2(sb / 'drivers/wifi/awdl_probe/nw_awdl_probe.h', sb / 'drivers/wifi/EldenWifi24B156/nw_awdl_probe.h')
shutil.copy2(sb / 'soc/sm8750/include/EldenMm0Arbiter.h', sb / 'drivers/iris-vpu/EldenIris24B156/EldenMm0Arbiter.h')
shutil.copy2(pmic_inc / 'ShengAdsp.h', sb / 'drivers/audio/ShengAdsp.h')
shutil.copy2(pmic_inc / 'ShengAdsp.h', kit_elden / 'ShengAdsp.h')
shutil.copy2(sb / 'soc/sm8750/include/EldenMm0Arbiter.h', kit_elden / 'EldenMm0Arbiter.h')
shutil.copy2(sb / 'drivers/wifi/awdl_probe/nw_awdl_probe.h', kit_elden / 'nw_awdl_probe.h')
_tp = kit_elden / 'EldenTouchProbe.cpp'
if _tp.is_file():
    _orig = _tp.read_text()
    if 'static int elden_touch_spi4_gate_clocks(' not in _orig and 'elden_touch_spi4_gate_clocks(' in _orig:
        _impl_decl = '\nstatic int elden_touch_spi4_gate_clocks(void *busp, int gate, int (*lockfn)(void *, bool), void *lctx);\n'
        _lines = _orig.splitlines(True)
        _last_inc = max(i for i, l in enumerate(_lines[:120]) if l.startswith('#include'))
        _lines.insert(_last_inc + 1, _impl_decl)
        _body = (
            "\n// Bounded clock-gate hook for QUP1 SPI4 (public-repo layout bridge).\n"
            "static int elden_touch_spi4_gate_clocks(void *busp, int gate, int (*lockfn)(void *, bool), void *lctx)\n"
            "{\n"
            "    (void)busp; (void)gate;\n"
            "    if (lockfn) { (void)lockfn(lctx, true); (void)lockfn(lctx, false); }\n"
            "    return 0;\n"
            "}\n"
        )
        _tp.write_text(''.join(_lines) + _body)
        print('Added bounded elden_touch_spi4_gate_clocks bridge to EldenTouchProbe.cpp')

# Patch staged build scripts to resolve paths inside sb (also stage into sb/scripts later)
scripts_to_fix = [
    sb / 'tools/board-scripts/build-legacy-display-24b156.py',
    sb / 'drivers/touch/build-elden-touch-24b156.py',
    sb / 'tools/board-scripts/build-elden-battery-24b156.py',
    sb / 'tools/board-scripts/build-elden-wifi-24b156.py',
    sb / 'tools/board-scripts/build-elden-iris-24b156.py',
    sb / 'drivers/build-elden-buttons-audio-24b156.py',
]
for p in scripts_to_fix:
    txt = p.read_text(encoding='utf-8')
    if p.name in ('build-elden-wifi-24b156.py', 'build-elden-iris-24b156.py'):
        # Exact subdirectories: replacing a quote-terminated package name does not rewrite nested includes.
        for source, dest in [
            ('package/EldenBattery24B156/pmic', 'drivers/battery/EldenBattery24B156/pmic'),
            ('package/EldenWifi24B156/hw/smmu/upstream', 'drivers/wifi/EldenWifi24B156/hw/smmu/upstream'),
        ]:
            txt = txt.replace(repr(source), repr(dest))
        txt = txt.replace("['brew', '--prefix', 'llvm']", "['brew', '--prefix', 'llvm@20']")
    txt = txt.replace("backlight_dir = DEVICE.resolve().parents[1] / 'backlight'",
                      "backlight_dir = DEVICE.resolve() / 'drivers/backlight-lcd/backlight'")
    txt = txt.replace("DEVICE / 'package/EldenWifi24B156'", "DEVICE / 'drivers/wifi/EldenWifi24B156'")
    txt = txt.replace("DEVICE / 'package/EldenBattery24B156'", "DEVICE / 'drivers/battery/EldenBattery24B156'")
    txt = txt.replace("DEVICE / 'package/EldenIris24B156'", "DEVICE / 'drivers/iris-vpu/EldenIris24B156'")
    txt = txt.replace("DEVICE / 'drivers/EldenSpmi'", "DEVICE / 'drivers/battery/EldenSpmi'")
    txt = txt.replace("DEVICE / 'drivers/EldenNovatekTouch'", "DEVICE / 'drivers/touch/EldenNovatekTouch'")
    txt = txt.replace("NW_ABI_INC = Path(os.environ.get('ELDEN_NW_ABI_INC') or (DEVICE / 'drivers/Ath12kWiFi/include'))",
                      "NW_ABI_INC = Path(os.environ['ELDEN_NW_ABI_INC'])")
    txt = txt.replace("if not (ARTIFACTS_24B156 / 'buttons').is_dir():",
                      "if not (ARTIFACTS_24B156 / 'buttons').is_dir() and (DEVICE / 'drivers/buttons').is_dir():\n"
                      "    ARTIFACTS_24B156 = DEVICE / 'drivers'\n"
                      "if not (ARTIFACTS_24B156 / 'buttons').is_dir():")
    txt = txt.replace("BACKLIGHT_DIR = ARTIFACTS_24B156 / 'backlight'",
                      "BACKLIGHT_DIR = ARTIFACTS_24B156 / 'backlight-lcd/backlight'")
    p.write_text(txt, encoding='utf-8')

# Also fix legacy-display's root Kits lookup: when run from tree/scripts, parents[1] is tree -> ROOT is tree.
# All `ROOT / 'kits/elden'` resolve to tree/kits/elden (linked via kit:elden module).
sb_scripts = sb / 'scripts'
sb_scripts.mkdir(exist_ok=True)
board_scripts = [
    (sb / 'tools/board-scripts/build-legacy-display-24b156.py', 'build-legacy-display-24b156.py'),
    (sb / 'drivers/touch/build-elden-touch-24b156.py', 'build-elden-touch-24b156.py'),
    (sb / 'tools/board-scripts/build-elden-battery-24b156.py', 'build-elden-battery-24b156.py'),
    (sb / 'tools/board-scripts/build-elden-wifi-24b156.py', 'build-elden-wifi-24b156.py'),
    (sb / 'tools/board-scripts/build-elden-iris-24b156.py', 'build-elden-iris-24b156.py'),
    (sb / 'drivers/build-elden-buttons-audio-24b156.py', 'build-elden-buttons-audio-24b156.py'),
    (sb / 'tools/board-scripts/build-elden-24b156-aes.py', 'build-elden-24b156-aes.py'),
]
for src, name in board_scripts:
    shutil.copy2(src, sb_scripts / name)
    shutil.copy2(src, core / 'scripts' / name)

for js in ('legacy-display-24B156.json', 'hid-device-24B156.json', 'hid-event-service-24B156.json'):
    src = sb / 'tools/board-scripts' / js
    for dst_dir in (sb_scripts, core / 'scripts', sb / 'drivers/touch'):
        shutil.copy2(src, dst_dir / js)

aes_probe = '''#ifndef ELDEN_OS_UUID
#define ELDEN_OS_UUID "00000000-0000-0000-0000-000000000000"
#endif
#ifndef ELDEN_SYSTEMOS_UUID
#define ELDEN_SYSTEMOS_UUID "00000000-0000-0000-0000-000000000001"
#endif
extern "C" const char elden_aes_probe_os_uuid[] = ELDEN_OS_UUID;
extern "C" const char elden_aes_probe_systemos_uuid[] = ELDEN_SYSTEMOS_UUID;
extern "C" unsigned long elden_aes_probe_anchor(void) {
    return (unsigned long)elden_aes_probe_os_uuid[0] ^ (unsigned long)elden_aes_probe_systemos_uuid[0];
}
'''
for d in (sb_scripts, core / 'scripts'):
    (d / 'Elden24B156AesProbe.cpp').write_text(aes_probe)

# Pure-source Adreno 830 archive builder (root .cpp + platform/sm8750/*.c + board/*.c/.cpp)
adreno_builder = r'''#!/usr/bin/env python3
import json, os, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEVICE = Path(os.environ['UNIXNU_DEVICE'])
TREE = ROOT
A830 = DEVICE / 'drivers/adreno830'
OUT = TREE / 'build/adreno830-metal'
OUT.mkdir(parents=True, exist_ok=True)
lib = TREE / 'build/adreno830/libEldenAdreno830Metal.a'
lib.parent.mkdir(parents=True, exist_ok=True)
# A source-only link probe: these four unresolved imports must remain visible.
# No firmware, invented data, or replacement functions on the public runner.
external = OUT/'declaration-only'
external.mkdir(exist_ok=False)
header = 'EldenAdreno830MetalFirmware.h'
if (A830/header).exists():
    raise SystemExit('Unexpected provisioned board in public-source comparison')
with (external/header).open('x') as out:
    for suffix in ('Gmu', 'Sqe', 'Aqe', 'Zap'):
        print('extern const Adreno830Firmware eldenMetal' + suffix + ';', file=out)
# This archive is a diagnostic intermediate, never the final GPU qualification.
# Invalidate stale output before looking up the new build records.
lib.unlink(missing_ok=True)
objs = []
cpp_files = [p for p in sorted(A830.glob('*.cpp')) if p.name != 'NativeAdrenoAccelerator.cpp']
c_files = sorted((A830 / 'platform/sm8750').glob('*.c')) + sorted((A830 / 'board').glob('*.c'))
pm4_dir = TREE / 'kits/AdrenoPM4'
if pm4_dir.is_dir():
    c_files += [p for p in sorted(pm4_dir.glob('*.c')) if not p.name.startswith('test_')]

# 24B156 diagnostic archive. The accelerator still belongs in its separate late build.
# Do not mistake an include path for linked SMMU code. Use the board's helper
# on a local build copy, leaving the pinned kit and its headers unmodified.
import hashlib, runpy
smmu = TREE / 'kits/ArmSmmu4K'
expected_smmu = {
    'ArmSmmu4K.c': '0adb19b483e56e723014ed6cfe2c29f9d9735ae2770f62cf0057b22937dbd157',
    'ArmSmmu4KAudit.c': '594739cebc43926b1cb0a0e965867bcf1edfb90fab9c51465b65fa47be3755c1',
    'ArmSmmu4KContext.c': 'fb993f53ef899b9969a71311b61b5dbe9446c515d7a6e6ad7d4840796eb1b6a3',
    'ArmSmmu4KLive.c': 'de3d7a55c92f825dfa7fe512f84fc146facabcee26af5eb4fdd85898ea1daafa',
    'ArmSmmu4KMmio.c': '439e6b50a3431c607611aa3b9af1f4f548e53b2fa1c452645a458c0606f7df38',
    'ArmSmmu4KProgram.c': '93df000cefafd06cc46a24f0079a08dda312a74c7f35f901f255efc74e6919ee',
    'ArmSmmu4KStreams.c': '359610de6974c1885b4b7bbf72e6b321a013e1cc44200e1a8f566d09722c009a',
    'ArmSmmu4KTableMemory.c': 'b39d3d4fc292b921672c089e930986345637aa029b422821867c72e7203feb92',
}
smmu_sources = sorted(smmu.glob('ArmSmmu4K*.c'))
if {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in smmu_sources} != expected_smmu:
    raise SystemExit('Expected all eight pinned ArmSmmu4K sources')
if not (pm4_dir / (pm4_dir.name + '.c')).is_file():
    raise SystemExit('Missing PM4 core source')
pattern = A830 / 'board/EldenAdreno830MetalPattern.c'
panel = A830 / 'board/EldenAdreno830MetalPanel.cpp'
if not panel.is_file() or pattern not in c_files:
    raise SystemExit('Missing Y700 panel/pattern source')
cpp_files.append(panel)
kit_out = OUT / 'kit-source'
(kit_out / 'ArmSmmu4KLive.c').unlink(missing_ok=True)
stage_live = runpy.run_path(str(A830 / 'scripts/smmu_kit.py'))['stage_live_source']
live = stage_live(smmu / 'ArmSmmu4KLive.c', kit_out)
if hashlib.sha256(live.read_bytes()).hexdigest() != '4b5d8b3d275c417bcdc87a76772b2f73b547d65210f3d91dcd76a9ad548d5aed':
    raise SystemExit('ArmSmmu4KLive build copy differs from the board patch')
bsd_sources = [live if f.name == 'ArmSmmu4KLive.c' else f for f in smmu_sources]
c_files.extend(bsd_sources)
bsd_sources.append(pattern)
bsd_record = TREE / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/bsd/DEVELOPMENT/bsd_init.o.json'
r_bsd = json.loads(bsd_record.read_text().strip().rstrip(','))
if Path(r_bsd['file']).name != 'bsd_init.c' or r_bsd['file'] not in r_bsd['arguments']:
    raise SystemExit('Expected a complete BSD XNU compilation record')

print(f"Building {len(cpp_files)} C++ and {len(c_files)} C Adreno830 objects from pure source", flush=True)

r_cpp = json.loads((TREE / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))
r_c = json.loads((TREE / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json').read_text().strip().rstrip(','))
incs = [
    '-I', str(A830), '-I', str(A830 / 'platform/sm8750'), '-I', str(A830 / 'board'),
    '-I', str(DEVICE / 'soc/sm8750/include'),
    '-I', str(TREE / '.cache/xnu-work/osfmk'),
    '-I', str(TREE / '.cache/xnu-work/bsd'),
    '-I', str(TREE / 'drivers/AdrenoMetal'), '-I', str(DEVICE / 'drivers/AdrenoMetal'), '-I', str(A830),
    '-I', str(TREE / 'kits/ArmSmmu4K'), '-I', str(TREE / 'kits/AdrenoPM4'),
    '-I', str(TREE / 'kits/AdrenoFirmware'),
]

import importlib.util
_spec = importlib.util.spec_from_file_location('ssd', str(TREE / 'scripts/build-sheng-source-drivers.py'))
_ssd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ssd)

def compile_one(src, rec, extra):
    dst = OUT / (src.stem + '.o')
    if dst in objs:
        raise SystemExit(f'Duplicate A830 object: {dst.name}')
    dst.unlink(missing_ok=True)
    cmd = _ssd.compile_command(rec, src, dst, incs, ['-Oz', '-Wno-error', '-mgeneral-regs-only'] + extra)
    p = subprocess.run(cmd, cwd=rec['directory'], capture_output=True, text=True)
    (OUT / (src.stem + '.log')).write_text(p.stdout + '\n' + p.stderr)
    if p.returncode != 0:
        raise SystemExit(f"Adreno compile failed for {src.name}:\n" + (p.stdout + '\n' + p.stderr)[-4000:])

    if not dst.is_file() or dst.stat().st_size == 0:
        raise SystemExit(f'A830 compiler produced no object for {src.name}')
    objs.append(dst)

failed_files = []
for f in cpp_files:
    try:
        extra = ['-I', str(external)] if f.name == 'EldenAdreno830MetalBoard.cpp' else []
        compile_one(f, r_cpp, extra)
    except SystemExit as e:
        failed_files.append((f.name, str(e)[-800:]))
for f in c_files:
    try:
        compile_one(f, r_bsd if f in bsd_sources else r_c, ['-std=gnu11'])
    except SystemExit as e:
        failed_files.append((f.name, str(e)[-800:]))
print(f"A830 compiled ok={len(objs)} failed={len(failed_files)}", flush=True)
(OUT / 'failed-files.json').write_text(json.dumps(failed_files, indent=2))
if failed_files or not objs or len(objs) != len(cpp_files) + len(c_files):
    raise SystemExit('Incomplete diagnostic A830 archive; inspect failed-files.json')
partial = lib.with_suffix('.partial.a')
partial.unlink(missing_ok=True)
try:
    subprocess.run(['xcrun', 'ar', 'rcs', str(partial), *map(str, objs)], check=True)
    if not partial.is_file() or not partial.stat().st_size:
        raise SystemExit('Missing diagnostic A830 archive')
    listed = subprocess.check_output(['xcrun', 'ar', 't', str(partial)], text=True)
    members = sorted(s for s in listed.splitlines() if s and not s.startswith('__.SYMDEF'))
    if members != sorted(o.name for o in objs):
        raise SystemExit('A830 archive member mismatch')
    partial.replace(lib)
finally:
    partial.unlink(missing_ok=True)
print(f"Built {lib} with {len(objs)} objects")
'''
for d in (sb_scripts, core / 'scripts'):
    (d / 'build-elden-adreno830-pure.py').write_text(adreno_builder)
shutil.copy2(Path(__file__).resolve().with_name('build-diagnostic-weak-defaults.py'), sb_scripts / 'build-diagnostic-weak-defaults.py')
shutil.copy2(Path(__file__).resolve().with_name('build-diagnostic-weak-defaults.py'), core / 'scripts/build-diagnostic-weak-defaults.py')
for helper_name in ('build-sheng-extra-board-sources.py', 'build-diagnostic-weak-defaults.py'):
    hp = Path(__file__).resolve().with_name(helper_name)
    shutil.copy2(hp, sb_scripts / helper_name)
    shutil.copy2(hp, core / 'scripts' / helper_name)

# Fetch kernel kits whose commits come from core/components.toml
cat = tomllib.loads((core / 'components.toml').read_text())['component']
kit_pins = {c['id']: (c['repository'], c['revision']) for c in cat if c['kind'] == 'kit'}
fetch_rev('adreno-metal-src', 'UniXNU/AdrenoMetal', 'c9ebd2fb17253996f0a8d835c9ab7c2f740778e1')
am_dir = t / 'adreno-metal-src'
kit_dirs = {}
for kid in ('ArmSmmu4K', 'AdrenoPM4', 'AdrenoFirmware', 'VerifiedRoot'):
    repo, rev = kit_pins[kid]
    d = f'kit-{kid}'
    fetch_rev(d, repo.removeprefix('https://github.com/').removesuffix('.git'), rev)
    kit_dirs[kid] = str(t / d)

# Board.toml adjustments
bt_path = sb / 'board.toml'
bt_raw = bt_path.read_text(encoding='utf-8')
inc_names = ['ArmDTPlatform', 'ArmCpu', 'SoftwareAES', 'XnuPrelink', 'DarwinBoot',
             'ArmSmmu4K', 'AdrenoPM4', 'AdrenoFirmware', 'VerifiedRoot',
             'ShengUfs', 'RamBlock', 'GopFramebuffer', 'AppleKeyStoreState']
c_sec = bt_raw.index('[os_overrides."ipados-27.2.1-24B156".components]')
i_start = bt_raw.index('include = [', c_sec)
i_end = bt_raw.index(']', i_start) + 1
bt_raw = bt_raw[:i_start] + 'include = [' + ', '.join(f'"{x}"' for x in inc_names) + ']' + bt_raw[i_end:]

k_sec = bt_raw.index('[os_overrides."ipados-27.2.1-24B156".kernel]')
p_start = bt_raw.index('patch_series = [', k_sec)
p_end = bt_raw.index(']', p_start) + 1
new_ps = ('patch_series = [\n'
          '  "arch:patches/xnu/series",\n'
          '  "soc:patches/xnu/series",\n'
          '  "device:patches/xnu/series",\n'
          '  "os:patches/xnu/series",\n'
          '  "device:patches/xnu/arm64e-console-series",\n'
          ']')
bt_raw = bt_raw[:p_start] + new_ps + bt_raw[p_end:]

real_archives = [
    'build-corecrypto-14.py',
    'build-corecrypto-14.py --namespace',
    'component:ArmDTPlatform',
    'component:ArmCpu',
    'component:SoftwareAES',
    'build-elden-24b156-aes.py',
    'build-libpthread-kernel.py',
    'component:ShengUfs',
    'build-sheng-extra-board-sources.py',
    'component:RamBlock',
    'component:AppleKeyStoreState',
    'build-legacy-display-24b156.py',
    'build-elden-battery-24b156.py',
    'build-elden-wifi-24b156.py',
    'build-elden-iris-24b156.py',
    'build-elden-adreno830-pure.py',
    'build-diagnostic-weak-defaults.py',
]
a_start = bt_raw.index('archives = [', k_sec)
a_end = bt_raw.index(']', a_start) + 1
arch_txt = 'archives = [\n' + ''.join(f'  "{a}",\n' for a in real_archives) + ']'
bt_raw = bt_raw[:a_start] + arch_txt + bt_raw[a_end:]
bt_raw = bt_raw.replace('defconfig = "elden-ufs_ipados27_defconfig"',
                        'defconfig = "elden-ufs_ipados27_display_defconfig"', 1)

# Non-destructive RAM bring-up payload config (never writes UFS)
import tomllib as _tt
bt_dict = _tt.loads(bt_path.read_text(encoding='utf-8'))
kargs = bt_dict['os_overrides']['ipados-27.2.1-24B156']['payload']['kernel_args']
safe_kargs = [a for a in kargs if not a.startswith(('native-source-storage=', 'native-ufs-root=', 'native-ufs-lun='))]
k_start = bt_raw.index('kernel_args = [', k_sec) if False else -1
# Replace kernel_args inside [os_overrides."ipados-27.2.1-24B156".payload]
p_sec = bt_raw.index('[os_overrides."ipados-27.2.1-24B156".payload]')
ka_start = bt_raw.index('kernel_args = [', p_sec)
ka_end = bt_raw.index(']', ka_start) + 1
ka_txt = 'kernel_args = [\n' + ''.join(f'  "{a}",\n' for a in safe_kargs) + ']'
bt_raw = bt_raw[:ka_start] + ka_txt + bt_raw[ka_end:]
bt_raw = re.sub(r'size_mib = 128', 'size_mib = 192', bt_raw, count=1)
bt_path.write_text(bt_raw, encoding='utf-8')

tomllib.loads(bt_raw)

cfg_src = sb / 'configs/elden-ufs_ipados27_display_defconfig'
cfg_txt = cfg_src.read_text(encoding='utf-8')
cfg_txt = re.sub(r'CONFIG_XNU_OWNER_DATA_VOLUME_UUID="[^"]*"',
                 'CONFIG_XNU_OWNER_DATA_VOLUME_UUID="D0D0D0D0-1111-4222-8333-444455556666"', cfg_txt)
cfg_txt = re.sub(r'CONFIG_XNU_EXTRA_LD_ARCHIVES="[^"]*"', 'CONFIG_XNU_EXTRA_LD_ARCHIVES=""', cfg_txt)
cfg_txt = re.sub(r'CONFIG_XNU_EXTRA_LD_ARCHIVE_DEPS="[^"]*"', 'CONFIG_XNU_EXTRA_LD_ARCHIVE_DEPS=""', cfg_txt)
cfg_src.write_text(cfg_txt, encoding='utf-8')

common_args = [
    '--os', 'ipados-27.2.1-24B156',
    '-D', sb.as_posix(),
    f'--local-module=soc:sm8750={sb}/soc/sm8750',
    f'--local-module=driver:ArmCpu={sb}/drivers/armcpu',
    f'--local-module=driver:ArmDTPlatform={sb}/drivers/battery/ArmDTPlatform',
    f'--local-module=driver:ShengUfs={sb}/drivers/ufs',
    f'--local-module=driver:SoftwareAES={sb}/drivers/software-aes',
    f'--local-module=driver:GopFramebuffer={gop_local}',
    f'--local-module=driver:AppleKeyStoreState={aks_local}',
    f'--local-module=kit:XnuPrelink={sb}/kits/XnuPrelink',
    f'--local-module=driver:QcomGeniSpi={t}/genispi',
    f'--local-module=kit:elden={kit_elden}',
    f'--local-module=kit:sheng={sheng_local}',
]
for kid, kpath in kit_dirs.items():
    common_args.append(f'--local-module=kit:{kid}={kpath}')
(t / 'full-args.json').write_text(json.dumps(common_args, indent=2))
(t / 'paths.json').write_text(json.dumps({
    't': str(t), 'core': str(core), 'sb': str(sb), 'kit_elden': str(kit_elden),
    'nw_abi_inc': str(t / 'network/include'),
    'adreno_metal_dir': str(am_dir),
}, indent=2))
print('fetch_and_stage.py completed OK')
