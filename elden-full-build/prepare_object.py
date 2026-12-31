"""Prepare only local compile records on an ephemeral macOS runner. No packaging."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import build_full as build


def main():
    base = build.t
    root = build.core
    board = build.sb
    for cmd in [['defconfig','elden-ufs_ipados27_display_defconfig'],['fetch']]:
        print('STAGE:',cmd[0],flush=True)
        subprocess.run(['./unixnu',*cmd,*build.args],cwd=root,check=True,timeout=480)
    ctx = build.fetch_modules_and_tree()
    tree = build.tree_dir()
    if not tree or not tree.is_dir():
        raise SystemExit('Missing bootstrap tree')
    from unixnu import kernel, feeds, patches
    ctx.modules = feeds.resolve(ctx)
    ctx.need_config()
    for script in (board/'scripts').iterdir():
        if script.is_file():
            shutil.copy2(script,tree/'scripts'/script.name)
    am = tree/'drivers/AdrenoMetal'
    if not am.exists():
        am.symlink_to(base/'adreno-metal-src',target_is_directory=True)
    versions = kernel.version_env(ctx.modules,ctx)
    for key, want in [('UNIXNU_IOS_VERSION','27.2'),('UNIXNU_XNU_ARCH','arm64e'),('UNIXNU_IPSW_BUILD','24B156')]:
        print(key,versions.get(key))
        if versions.get(key)!=want:
            raise SystemExit('Unexpected profile: '+key)
    env = dict(os.environ)
    env.update(kernel.xnu_env(ctx))
    env.update(versions)
    env.update(UNIXNU_DEVICE=str(board), ELDEN_DRIVERS_DIR=str(board/'drivers'),
               ELDEN_GENI_SPI_DIR=str(board/'drivers/QcomGeniSpi'),
               ELDEN_SM8750_PLAT_INC=str(board/'drivers/adreno830/platform/sm8750'),
               ELDEN_NW_ABI_INC=str(base/'network/include'),
               XNU_BOOTSTRAP='1', XNU_BOOT_PROGRESS='0', JOBS='6')
    env['UNIXNU_PATCH_LIST']=str(patches.prepare(ctx,ctx.modules,env=env))
    output=base/'object-bootstrap.log'
    with output.open('wb') as stream:
        result=subprocess.run(['bash',tree/'scripts/build-xnu-4k-baseline.sh'],cwd=tree,
                              stdout=stream,stderr=subprocess.STDOUT,timeout=900,env=env)
    print('Bootstrap exit:',result.returncode,'(not a final kernel qualification)')
    if result.returncode:
        lines=output.read_text(errors='replace').splitlines()
        for line in [s for s in lines if 'error:' in s or 'Undefined symbols' in s or 'ld: ' in s][:5]:
            print('Bootstrap scope:',line[:200])
    directory=tree/'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837'
    records=['iokit/DEVELOPMENT/IOPlatformExpert.cpo.json','bsd/DEVELOPMENT/bsd_init.o.json']
    paths=[directory/r for r in records]
    for name,path in zip(records,paths):
        print('Record',name,'available:',path.is_file())
    for name in ['mach/clock.h','DriverKit/OSObject.h','DriverKit/IOService.h']:
        print('Generated',name,any(tree.glob('build/xnu/**/'+name)) or (tree/'.cache/fakeroot/usr/local/include/kernel'/name).is_file())
    if not paths[0].is_file():
        lines=output.read_text(errors='replace').splitlines()
        for line in [s for s in lines if 'error:' in s][:5]+lines[-6:]:
            print('Bootstrap diagnostic:',line[:300])
        raise SystemExit('Missing the actual IOPlatformExpert compile record')
    record=json.loads(paths[0].read_text().strip().rstrip(','))
    args=record['arguments']
    print('C++ source:',Path(record['file']).name,'compiler:',Path(args[0]).name)
    print('Recipe selectors:',[(v,args[i+1]) for i,v in enumerate(args[:-1]) if v in ('-arch','-target','-isysroot','--target')])
    print('Settings:',[v for v in args if v in ('-c','-mkernel','-fapple-kext') or v.startswith(('-miphoneos-version-min=','--target='))])
    from compare_24b156 import compare, digest, header, parse, write
    import sys
    export=base/'comparison'
    export.mkdir()
    log=output.read_text(errors='replace').replace(str(base),'<build>')
    first=parse(log,result.returncode)
    write(export,'bootstrap.json',first)
    print('BOOTSTRAP missing:',first['missing'],'complete:',first['complete_undefined_table'],flush=True)
    original=base/'board'
    mit=original/'LICENSES/MIT.txt'
    if digest(mit)!='3952400b1e99f4298dff3a856f1778cf663d75afdb8740debb3b2bf57d2fbde1':
        raise ValueError('unexpected board license')
    shutil.copyfile(mit,export/'MIT.txt')
    shutil.copyfile(original/'LICENSE',export/'BOARD-LICENSE.txt')
    obj=export/'NativeAdrenoAccelerator.o'
    probe=Path(__file__).with_name('probe_accel_24b156.py')
    subprocess.run([sys.executable,'-I','-B','-u',probe,'--tree',tree,'--board',original/'drivers/adreno830',
                    '--metal',base/'adreno-metal-src','--compile','--save',obj],check=True,timeout=235)
    if obj.is_symlink() or not 10000<=obj.stat().st_size<=2000000:
        raise ValueError('unexpected accelerator file')
    write(export,'identity.json',dict(run=os.environ['GITHUB_RUN_ID'],git=os.environ['GITHUB_SHA'],
        object=header(obj),reference_checked=False,firmware_used=False,bootable=False))
    compare(base,tree,env,export,obj)
    if not first['complete_undefined_table']:
        raise ValueError('missing bootstrap table')


if __name__=='__main__':
    main()
