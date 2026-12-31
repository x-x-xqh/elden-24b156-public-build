"""Isolated source/driver checks; no prelink, firmware, boot image or device."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from compare_24b156 import check, digest, header, members, parse, run, write
from probe_accel_24b156 import pin_sdk


GROUPS = ('battery', 'wifi', 'iris')


def detached(src, name):
    # Run the same append recipes, but only on separate copies of late62 + preceding groups.
    check(name in GROUPS, 'unknown group')
    old = "OUT = ROOT / 'build/native-legacy-display'"
    lib = "ARCHIVE = OUT / 'libNativeLegacyDisplay.late.a'"
    check(src.count(old)==src.count(lib)==1, 'archive output layout changed')
    check('ARCHIVE.is_file()' in src and 'build-report.json' in src, 'missing recipe guards')
    src = src.replace(old, "OUT = ROOT / 'build/measure-"+name+"'")
    src = src.replace(lib, "ARCHIVE = OUT / 'measure-"+name+".a'")
    return src.replace("['brew', '--prefix', 'llvm']", "['brew', '--prefix', 'llvm@20']")


def diag_cmd(rec, src, target):
    arr = rec['arguments']
    file = rec['file']
    check(Path(file).name=='sleh.c' and arr.count(file)==arr.count('-o')==1 and '-c' in arr, 'sleh record')
    check(Path(arr[0]).name in ('clang','clang-1','clang++') and '-mkernel' in arr, 'compiler')
    work = []
    i = 0
    while i < len(arr):
        a = arr[i]
        if a in ('-MJ','-MF','-MT','-MQ','-o','-dependency-file','--serialize-diagnostics'):
            check(i+1<len(arr),'incomplete option')
            if a=='-o':
                work.extend([a,str(target)])
            i += 2
            continue
        check(not a.startswith(('@','-save-temps','-fplugin','-MJ','-MF','-fprofile-generate')) and a not in ('-load','-plugin','-add-plugin'), 'side effect flag')
        if a not in ('-MD','-MMD','-MP'):
            work.append(str(src) if a == file else a)
        i += 1
    return work


def stack(tree, env):
    scope = tree/'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk'
    recs = list(scope.rglob('sleh.o.json'))
    if not recs:
        print('Stack record names:',[q.name for q in scope.rglob('*sleh*')][:16],flush=True)
    check(len(recs)==1,'sleh.o.json count: '+str(len(recs)))
    rec = json.loads(recs[0].read_text().strip().rstrip(','))
    cwd = Path(rec['directory'])
    src = (cwd/rec['file']).resolve(strict=True)
    check(src.is_relative_to(Path(os.environ['RUNNER_TEMP']).resolve()) and src.name=='sleh.c', 'sleh source outside build')
    sandbox = tree/'build/measure-stack'
    p = sandbox/'osfmk/arm64/sleh.c'
    p.parent.mkdir(exist_ok=False, parents=True)
    shutil.copyfile(src,p)
    patch = Path(__file__).with_name('sleh-observe.diff')
    check(digest(patch)=='4494478e6f62acf9b19e3d9bde6bf58db7bed45a87ce79ce785250e683cf0510', 'observation diff changed')
    before = digest(src)
    rc,msg = run(['patch','-F','0','-p1','-i',str(patch.resolve())],sandbox,env,15)
    check(rc==0 and b'KSTK-G2:' in p.read_bytes(), 'patch context: '+msg[:240])
    sdk = subprocess.check_output(['xcrun','--sdk','iphoneos','--show-sdk-path'],text=True).strip()
    results = {}
    for kind,source in [('control',src),('observe',p)]:
        obj=sandbox/(kind+'.o')
        args=diag_cmd(rec,source,obj)
        args += ['-iquote',str(src.parent)]
        args,selected=pin_sdk(args,Path(sdk),cwd)
        rc,log=run(args,cwd,env,130)
        if rc:
            print('sleh',kind,log[-1600:],flush=True)
        check(rc==0 and obj.is_file(),'compile '+kind+' rc='+str(rc))
        b=obj.read_bytes()
        results[kind]=dict(header(obj),g1=b'KSTK-G1:' in b,g2=b'KSTK-G2:' in b,
                           old_panic=b'Invalid kernel stack pointer (probable overflow)' in b, sdk=selected)
    check(digest(src)==before, 'sleh input changed')
    return dict(original=before,patched=digest(p),patch=digest(patch),objects=results,
                confirmed=all(t['g1']==t['g2']==(k=='observe') and t['old_panic'] for k,t in results.items()),runtime=False)


def stage(tree,env,name,previous,baseline,script):
    source = tree/'scripts'/('build-elden-'+name+'-24b156.py')
    s=detached(source.read_text(),name)
    derived=source.with_name('measure-'+name+'.py')
    with derived.open('x') as f:
        f.write(s)
    dest=tree/'build'/('measure-'+name)
    dest.mkdir()
    lib=dest/('measure-'+name+'.a')
    shutil.copyfile(previous,lib)
    before=members(previous)
    check(digest(previous)==digest(lib),'copy mismatch')
    write(dest,'build-report.json',dict(scope='diagnostic-copy',archive_sha256=digest(previous),members=before))
    rc,log=run([sys.executable,'-B',derived,'--force'],tree,env,225)
    if rc!=0:
        print('Recipe error:',name,log[-2000:],flush=True)
    check(rc==0,'builder rc='+str(rc))
    names=members(lib)
    check(names[:len(before)]==before and len(set(names))==len(names)>len(before),'not append-only')
    added=names[len(before):]
    check(all(re.fullmatch(r'[A-Za-z0-9_+.\-]+\.o',m) for m in added),'invalid member name')
    check(len(added)=={'iris':5,'wifi':24}.get(name,len(added)), 'unexpected member count')
    builds={}
    providers={}
    for member in added:
        path=tree/'build'/('elden-'+name)/member
        lookup=subprocess.check_output(['xcrun','ar','p',lib,member])
        check(lookup==path.read_bytes(),'different archive member: '+member)
        builds[member]=header(path)
        for sym in subprocess.check_output(['xcrun','nm','-gUj',path],text=True).splitlines():
            if sym.startswith(('_elden_','_native_')):
                providers.setdefault(sym,[]).append(member)
    rc,log=run(['bash',script,'build'],tree,dict(env,PROBE_LIB=str(lib)),330)
    report=parse(log,rc)
    traces=[l for l in log.splitlines() if lib.name in l and ('force_load' in l or 'loaded' in l or 'because' in l)]
    if not report['complete_undefined_table']:
        print('No comparable link:',name,log[-1500:],flush=True)
    check(report['complete_undefined_table'],'no complete ld table')
    removed=sorted(set(baseline['references'])-set(report['references']))
    new=sorted(set(report['references'])-set(baseline['references']))
    check(len(removed)>0 and set(removed)&set(providers),'no new provider witnessed')
    check(not set(providers).intersection(report['references']), 'defined export still missing')
    report.update(label=name,archive_sha256=digest(lib),parent_sha256=digest(previous),added=builds,
                  total_members=len(names),providers=providers,removed=removed,introduced=new,
                  trace_count=len(traces),provider_matches=sorted(set(providers)&set(removed)))
    print('Diagnostic link:',name,report['missing'],'removed',removed,'new',new,flush=True)
    return lib,report


def measure(tree,env,output,previous,report,script):
    result={'compile_only':True,'bootable':False,'runtime':False,'groups':{},'errors':{}}
    try:
        result['stack']=stack(tree,env)
        print('Stack diagnostic:',result['stack'],flush=True)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError, TypeError) as err:
        result['errors']['stack']=type(err).__name__
        print('Stack error:',str(err)[:420],flush=True)
    for name in GROUPS:
        try:
            previous,report=stage(tree,env,name,previous,report,script)
            result['groups'][name]=report
        except (ValueError, OSError, KeyError, subprocess.SubprocessError, TypeError) as err:
            result['errors'][name]=type(err).__name__
            print('Recipe error:',name,str(err)[:500],flush=True)
    write(output,'groups.json',result)
    check(not result['errors'] and result.get('stack',{}).get('confirmed'), 'incomplete driver/stack survey')
