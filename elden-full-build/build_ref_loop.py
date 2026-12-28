#!/usr/bin/env python3
"""Build a symbol-bearing RELEASE comparison kernel in an isolated output tree."""
import json
import os
import re
import shutil
import hashlib
import argparse
import fnmatch
from pathlib import Path
import subprocess


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def tree_hash(path):
    """Hash inputs by content; follow SDK header-directory links as the compiler does."""
    if not path.is_dir():
        raise FileNotFoundError(path)
    digest = hashlib.sha256()
    for directory, dirs, files in os.walk(path, followlinks=True):
        dirs[:] = sorted(d for d in dirs if d != '.git')
        for name in sorted(files):
            item = Path(directory) / name
            digest.update(str(item.relative_to(path)).encode() + b'\0')
            digest.update(file_hash(item).encode() + b'\0')
    return digest.hexdigest()


def reusable(final, record, inputs):
    try:
        saved = json.loads(record.read_text())
        return saved['inputs'] == inputs and saved['sha256'] == file_hash(final)
    except (OSError, ValueError, KeyError):
        return False


def linked_objects(directory, lto):
    if lto:
        # XNU splits the final link into non-LTO objects and the code generated
        # by its intermediate LTO link. There is no link.filelist in this mode.
        objects = (directory / 'nonltolink.filelist').read_text().splitlines()
        generated = directory / 'justlto.o'
        objects += [str(p) for p in sorted(generated.glob('*.o'))] if generated.is_dir() else [str(generated)]
    else:
        objects = (directory / 'link.filelist').read_text().splitlines()
        objects += [str(directory / name) for name in
                    ('version.o', 'lastkerneldataconst.o', 'lastkernelconstructor.o')
                    if (directory / name).is_file()]
    return [str(Path(name) if Path(name).is_absolute() else directory / name)
            for name in objects if name.strip()]


def require_link_phase(directory, lto, returncode, build_log, log_path):
    """Only repair comparison-link exports after compilation reached the link."""
    errors = re.findall(r'^.*:\d+:\d+: (?:fatal )?error:.*$', build_log, re.M)
    filelist = directory / ('nonltolink.filelist' if lto else 'link.filelist')
    if errors or not filelist.is_file():
        detail = '\n'.join(errors[:5]) or f'Link input list was not generated: {filelist}'
        raise SystemExit(f'RELEASE reference compilation failed ({returncode}); log {log_path}\n{detail}')


def target_define(target):
    if target not in ('ios', 'macosx'):
        raise SystemExit('UNIXNU_XNU_TARGET must be ios or macosx')
    return '-DXNU_TARGET_OS_OSX' if target == 'macosx' else '-DXNU_TARGET_OS_IOS'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', required=True, type=Path, help='prepared XNU build tree of the OS profile')
    parser.add_argument('--lto', action='store_true', help='enable the RELEASE default link-time optimization')
    options = parser.parse_args()
    mode = 'lto' if options.lto else 'snapshot'
    root = options.tree.resolve()
    build_root = root / 'build/xnu/fileset-reference'
    final = build_root / 'mach.release.bcm2837.unstripped.noctf'
    cache_record = final.with_suffix('.json')
    sdk = root / '.cache/fakeroot'
    target = os.environ.get('UNIXNU_XNU_TARGET', 'ios')
    deployment = target_define(target)
    archives = [root/'build/corecrypto-2023/libcorecrypto_kernel_noasm-namespaced.a']
    forced = [root/f'build/{folder}/{name}' for folder,name in (
        ('libpthread-kernel','libpthread_kernel.a'),('armdt-platform','libArmDTPlatform.a'),('armcpu','libArmCpu.a'))]
    inputs = {
        'mode': mode,
        'target': target,
        'script': file_hash(Path(__file__)),
        'source': tree_hash(root / '.cache/xnu-work'),
        'sdk': tree_hash(sdk),
        'archives': {str(p.relative_to(root)): file_hash(p) for p in archives + forced},
        'versions': {name: os.environ.get(name, default) for name, default in (
            ('UNIXNU_IOS_VERSION', '26.0'), ('UNIXNU_XNU_DARWIN', '25.5.0'),
            ('UNIXNU_XNU_VERSION', '12377.121.6'))},
        'compiler': subprocess.check_output(['xcrun', 'clang', '--version'], text=True),
        'environment': {name: value for name, value in os.environ.items()
                        if name.startswith(('XNU_', 'RC_', 'CCC_')) or name in ('CC', 'CXX', 'LD')},
    }
    if reusable(final, cache_record, inputs):
        print(f'reference inputs and digest match ({mode}): {final}')
        return
    # Separate workspaces prevent non-LTO objects and stale patched sources from
    # being reused after a mode, source, SDK, archive or compiler change.
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    output = build_root / f'{mode}-{key[:16]}'
    output.mkdir(parents=True, exist_ok=True)
    (output / 'inputs.json').write_text(json.dumps(inputs, indent=2) + '\n')
    source = output / 'source'
    if not source.exists():
        shutil.copytree(root/'.cache/xnu-work', source, symlinks=True,
                        ignore=shutil.ignore_patterns('.git'))
        # The shared tree currently has this observation hook at file scope. The
        # reference build disables observation hooks; repair only its private copy.
        sleh = source / 'osfmk/arm64/sleh.c'
        text = sleh.read_text()
        misplaced = '\n\tboot_progress_user_breakpoint(state, esr);\n#if __has_feature(ptrauth_calls)'
        if misplaced in text:
            sleh.write_text(text.replace(misplaced, '\n#if __has_feature(ptrauth_calls)', 1))
        manifest = {str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in source.rglob('*') if p.is_file()}
        (output/'source-sha256.json').write_text(json.dumps(manifest,indent=2)+'\n')
    env = dict(os.environ, KERNEL_SDKROOT=str(sdk),
               XNU_AVAILABILITY_PL=str(sdk/'usr/local/libexec/availability.pl'))
    flags = '-Wno-reserved-identifier -Wno-pre-c11-compat -Wno-missing-designated-field-initializers -Wno-suggest-override -Wno-unnecessary-virtual-specifier -Wno-suggest-destructor-override -Wno-ms-bitfield-padding -DXNU_NATIVE_PAN=1 -DXNU_SOURCE_CORECRYPTO14=1 -DXNU_BOOT_PROGRESS=0'
    args = ['make','-C',str(source),'build','SDKROOT=iphoneos',
        'ARCH_CONFIGS=ARM64','MACHINE_CONFIGS=BCM2837','KERNEL_CONFIGS=RELEASE',
        'ARCH_STRING_FOR_CURRENT_MACHINE_CONFIG=arm64e','LARGE_MEMORY_DEFINE=-UARM_LARGE_MEMORY',
        'ARM64_LINK_ADDR=0xfffffff007004000','ARM64_PLKSEG_ADDR=0xfffffff004004000',
        f'DEPLOYMENT_TARGET_FLAGS=-miphoneos-version-min={os.environ.get("UNIXNU_IOS_VERSION", "26.0")} {deployment}',
        f'DEPLOYMENT_LINKER_FLAGS=-Wl,-ios_version_min,{os.environ.get("UNIXNU_IOS_VERSION", "26.0")}',
        f'RC_DARWIN_KERNEL_VERSION={os.environ.get("UNIXNU_XNU_DARWIN", "25.5.0")}',
        f'RC_ProjectSourceVersion={os.environ.get("UNIXNU_XNU_VERSION", "12377.121.6")}',
        f'BUILD_LTO={int(options.lto)}','BOUND_CHECKS=0','BUILD_WERROR=0','MAKEJOBS=-j8',
        f'LDFLAGS_KERNEL_LTO=-miphoneos-version-min={inputs["versions"]["UNIXNU_IOS_VERSION"]} -Wl,-mllvm,-inline-threshold=100',
        f'CFLAGS_EXTRA={flags}',
        'copyio.o_CFLAGS_ADD=-march=armv8.1-a','pcb.o_CFLAGS_ADD=-march=armv8.1-a',
        'LD_KERNEL_ARCHIVES='+' '.join([f'-L{sdk}/usr/local/lib/kernel','-lfirehose_kernel',
                                        *map(str,archives),*(f'-Wl,-force_load,{p}' for p in forced)]),
        'XNU_EXTERNAL_KERNEL_ARCHIVES='+' '.join(map(str,archives+forced)),
        f'OBJROOT={output}/{mode}-obj',f'SYMROOT={output}/{mode}-sym',f'DSTROOT={output}/{mode}-dst']
    (output/f'{mode}-command.json').write_text(json.dumps(args,indent=2)+'\n')
    with (output/f'{mode}-build.log').open('w') as log:
        result = subprocess.run(args,cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT)
    print('RELEASE reference exit',result.returncode,'log',output/f'{mode}-build.log',flush=True)
    # The bring-up patch calls native hooks from the kernel core behind weak_import declarations; on arm64e
    # the authenticated pointer of an undefined weak symbol fails the link. The private copy stubs them: this
    # comparison kernel never runs, the prelink step reads its layout.
    # Robust loop: extract undefined symbols from each link pass and stub them until link succeeds.
    objdir = output / f'{mode}-obj/RELEASE_ARM64_BCM2837'
    require_link_phase(objdir, options.lto, result.returncode, (output / f'{mode}-build.log').read_text(), output / f'{mode}-build.log')

    extra_stub_names = set()
    objects = linked_objects(objdir, options.lto)
    objects += list(map(str, archives + forced))

    for round_no in range(1, 12):
        build_log = (output / f'{mode}-build.log').read_text(errors='replace')
        # Match common ld64 undefined symbol diagnostics
        names = set(re.findall(r'"(?:\s*)(_[A-Za-z0-9_\.]+)"', build_log))
        names.update(re.findall(r'Undefined symbols[^\n]*?\n((?:.*\n){1,400})', build_log) and [
            m.group(1) for m in re.finditer(r'"(_[A-Za-z0-9_\.]+)"', build_log)
        ])
        names = {n for n in names if n.startswith('_') and not any(ch in n for ch in (' ', '"'))}
        # Filter to ones currently undefined per nm on linked objects + archives
        present = set()
        for i in range(0, len(objects), 100):
            out = subprocess.run(['xcrun', 'nm', '-gUj', *objects[i:i+100]], capture_output=True, text=True).stdout
            present.update(l.strip() for l in out.splitlines() if l.startswith('_') and ' ' not in l)
        missing_forced = set()
        for fn in ('Private.exports', 'Private.arm64.exports'):
            fp = output / 'source/config' / fn
            for line in fp.read_text().splitlines():
                s = line.strip()
                if s.startswith('_') and ':' not in s and '*' not in s and '?' not in s:
                    if s not in present:
                        missing_forced.add(s)
        to_stub = (names - present) | missing_forced
        to_stub -= extra_stub_names
        print(f'[ref-link round {round_no}] result={result.returncode} present_syms={len(present)} candidate_missing={len(to_stub)}', flush=True)
        if not to_stub and result.returncode == 0:
            break
        if not to_stub:
            # print tail of log for diagnosis and retry once anyway
            print(build_log[-4000:], flush=True)
            if result.returncode != 0 and round_no >= 3:
                raise RuntimeError('Reference link stuck without new symbols')
        extra_stub_names |= to_stub
        if to_stub:
            stub_c = output / f'native-stubs-{round_no}.c'
            # emit both function-style and variable-style safe zero symbols? A single long definition works for addresses.
            stub_c.write_text(''.join(f'long {n[1:]};\n' for n in sorted(to_stub)) + '\n')
            stub_o = output / f'native-stubs-{round_no}.o'
            iphoneos = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
            subprocess.run(['xcrun', 'clang', '-arch', 'arm64e', '-mkernel', '-isysroot', iphoneos, '-c', '-o', str(stub_o), str(stub_c)], check=True)
            at = next(i for i, a in enumerate(args) if a.startswith('LD_KERNEL_ARCHIVES='))
            args[at] += f' -Wl,-force_load,{stub_o}'
            # Also append to XNU_EXTERNAL_KERNEL_ARCHIVES to satisfy export resolution order
            at2 = next(i for i, a in enumerate(args) if a.startswith('XNU_EXTERNAL_KERNEL_ARCHIVES='))
            args[at2] += f' {stub_o}'
        with (output / f'{mode}-build.log').open('a') as log:
            result = subprocess.run(args, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
        print(f'[ref-link round {round_no}] rc={result.returncode}', flush=True)
        if result.returncode == 0:
            break

    if result.returncode != 0:
        raise SystemExit(f'Reference link failed after loop rc={result.returncode}; see {output}/{mode}-build.log')

    built = output / f'{mode}-obj/RELEASE_ARM64_BCM2837/mach.release.bcm2837.unstripped'
    temporary = final.with_suffix('.tmp')
    shutil.copyfile(built, temporary)
    os.replace(temporary, final)
    cache_record.write_text(json.dumps({'inputs': inputs, 'sha256': file_hash(final), 'build': str(output)}, indent=2) + '\n')
    print('reference', final, flush=True)


if __name__ == '__main__':
    main()
