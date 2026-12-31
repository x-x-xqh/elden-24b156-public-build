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


GROUPS = ('battery', 'wifi', 'iris', 'arbiter')


def board_wifi(board,dest):
    """Only the board component API matches the 24B156 power-management caller."""
    component=board/'drivers/wifi/component'
    known={'nw_abi.h':'b2c1aba29ed761b5f468632eedd048286fd7302deeb376b67172cc2b955492cc',
           'nw_control.h':'a76f9ecbe38da4dd3d202192cce5cd4d61b5d8ec1b03982995203b97c4423c32',
           'nw_control_endpoint.h':'1c31a66dbde5608f0cefa2d077cf7e84d8921d15203c45cad2491da6c2774c9a',
           'PlatformShutdownApi.h':'877b096741c31d055dbe2d4d7023e1d5cd0224a6d1e4a84b4cd5d97928422687'}
    impl=component/'src/nw_wifi.c'
    check(digest(impl)=='b6feaaaa4da7ce8aae7b1383e52d78070595e5191259b3b8f11e4f77f820d6d9','unknown board Wi-Fi implementation')
    signature='uint32_t nw_wifi_last_wow_reason(void)'
    check(impl.read_text(encoding='utf8').count(signature+' {')==1,'missing power-reason implementation')
    dest.mkdir()
    for name,want in known.items():
        header=component/'include'/name
        check(digest(header)==want,'wrong board header: '+name)
        shutil.copyfile(header,dest/name)
    api=dest/'nw_abi.h'
    text=api.read_text(encoding='utf8')
    anchor='void nw_wifi_pm_stats(char *text, int size);'
    check(text.count(anchor)==1 and 'nw_wifi_last_wow_reason' not in text and 'void nw_wifi_set_power_save(int enabled, int timeout_ms);' in text,'board declarations')
    # Expose the existing C symbol inside extern C. Never define missing runtime functions.
    api.write_text(text.replace(anchor,signature+';\n'+anchor))
    return dest


def compare_member(payload,original):
    """Accept only exact bytes or the exact Darwin ar newline padding to eight bytes."""
    check(len(original)>32 and original[:4]==bytes.fromhex('cffaedfe'),'Mach-O member')
    if payload==original:
        return 0
    count=(-len(original))%8
    check(count and payload==original+b'\n'*count,'member content or padding mismatch')
    return count


def adapt_fixed_channel(board, dest):
    """Adapt only the two diagnostic callers to the pinned, fixed-channel AWDL engine."""
    wifi=board/'drivers/wifi'
    src=wifi/'EldenWifi24B156'
    driver=src/'EldenWifi24B156.cpp'
    net=src/'WifiNet.cpp'
    engine=wifi/'awdl_probe/nw_awdl_probe.c'
    for path,want in [(driver,'91225f01909ad9ea9bbd635d5561f6fe387939978bf2b79b0853cfef7d2d05c5'),
                      (net,'63d5e1bac4ec3c66d99191bda84232580127a44270781116023b78153afdf44f'),
                      (engine,'938e2212cbb1ac59b1e358f7d51b1fa65c0ee2a77580af7fff0de18774abdadc'),
                      (engine.with_suffix('.h'),'2bc4ec92aebd000803d53869dc00ad938ac9b560d7903135169825e2c397de73')]:
        check(digest(path)==want,'unexpected AWDL source: '+path.name)
    impl=engine.read_text(encoding='utf8')
    check(re.findall(r'^#define\s+AWDL_FREQ\s+(\d+)u\b',impl,re.M)==['2437'] and
          'if (enabled > 0)' in impl and 'awdl_pm_enable(&p->pm)' in impl,'AWDL fixed channel mismatch')
    text=driver.read_text(encoding='utf8')
    old='awdlProbe >= 2u ? NW_AWDL_CMD_ALWAYS_ON : (awdlProbe ? 1 : 0)'
    check(text.count(old)==1,'power mode')
    # The v1 endpoint has only enable, not forced-awake or a matching disable command.
    text=text.replace(old,'awdlProbe ? 1 : 0')
    netcode=net.read_text(encoding='utf8')
    check(netcode.count('NW_AWDL_CMD_DEMAND_PULSE')==2,'demand requests')
    netcode=netcode.replace('nw_wifi_awdl_probe_set(NW_AWDL_CMD_DEMAND_PULSE);','nw_wifi_awdl_probe_set(1);')
    old='gAwdlOperMode = in[1];\n        nw_wifi_awdl_probe_set(in[1] ? NW_AWDL_CMD_OPER_ON : NW_AWDL_CMD_OPER_OFF);'
    check(netcode.count(old)==1,'operating mode')
    netcode=netcode.replace(old,'if (in[1] != 1u) return EOPNOTSUPP;\n        gAwdlOperMode = 1u;\n        nw_wifi_awdl_probe_set(1);')
    for var,count in [('ch',2),('chNum',1)]:
        old='uint32_t '+var+' = NW_AWDL_CH_2G_6, chFlags = NW_AWDL_FLAGS_2G;'
        call='nw_wifi_awdl_get_channel(&'+var+', &chFlags);'
        check(netcode.count(old)==netcode.count(call)==count,'channel query')
        netcode=netcode.replace(old,'uint32_t '+var+' = 0u, chFlags = 0u;')
        netcode=netcode.replace(call,'(void)sheng_wifi_mhz_to_channel(2437u, 0u, &'+var+', &chFlags);')
    check(not re.search(r'NW_AWDL_(?:CH_|FLAGS_|CMD_(?:OPER|ALWAYS|DEMAND))|nw_wifi_awdl_get_channel',text+netcode),'stale AWDL v2 call')
    for p,s in [(driver,text),(net,netcode)]:
        with (dest/p.name).open('x',encoding='utf8',newline='\n') as f:
            f.write(s)
    return dict(profile='v1 fixed channel, enable only',frequency_mhz=2437,
                missing_modes=['dynamic channel','force awake','demand pulse','disable'],
                hashes={p.name:digest(dest/p.name) for p in [driver,net]})


def arbiter(tree,env,lib):
    board=Path(os.environ['RUNNER_TEMP'])/'board'
    src=board/'soc/sm8750/EldenMm0Arbiter.c'
    check(digest(src)=='c17a69d95174391529fca0d6fe02da0b4ab652de6cbe0eb6c745628a0b6f8dce','arbiter changed')
    path=tree/'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
    rec=json.loads(path.read_text(encoding='utf8').strip().rstrip(','))
    cwd=Path(rec['directory'])
    obj=tree/'build/elden-arbiter/EldenMm0Arbiter.o'
    obj.parent.mkdir()
    sdk=subprocess.check_output(['xcrun','--sdk','iphoneos','--show-sdk-path'],text=True).strip()
    args=diag_cmd(rec,src,obj,'startup.c')+['-I',str(src.parent/'include'),'-mgeneral-regs-only','-Oz']
    args,_=pin_sdk(args,Path(sdk),cwd)
    rc,msg=run(args,cwd,env,100)
    if rc:print('arbiter compile:',msg[-1200:],flush=True)
    check(rc==0 and obj.is_file(),'arbiter compile rc='+str(rc))
    header(obj)
    subprocess.run(['xcrun','ar','rcs',lib,obj],check=True,timeout=25)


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


def diag_cmd(rec, src, target, expected='sleh.c'):
    arr = rec['arguments']
    file = rec['file']
    check(Path(file).name==expected and arr.count(file)==arr.count('-o')==1 and '-c' in arr, expected+' record')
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
    rec = json.loads(recs[0].read_text(encoding='utf8').strip().rstrip(','))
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
    dest=tree/'build'/('measure-'+name)
    dest.mkdir()
    lib=dest/('measure-'+name+'.a')
    shutil.copyfile(previous,lib)
    before=members(previous)
    check(digest(previous)==digest(lib),'copy mismatch')
    write(dest,'build-report.json',dict(scope='diagnostic-copy',archive_sha256=digest(previous),members=before))
    compat=None
    if name=='arbiter':
        arbiter(tree,env,lib)
    else:
        source = tree/'scripts'/('build-elden-'+name+'-24b156.py')
        s=detached(source.read_text(encoding='utf8'),name)
        if name=='wifi':
            compat=adapt_fixed_channel(Path(os.environ['RUNNER_TEMP'])/'board',dest)
            marker='def compile_cpp(src, dst):'
            check(s.count(marker)==1,'wifi recipe changed')
            s=s.replace(marker,marker+"\n    if src.name in ('WifiNet.cpp','EldenWifi24B156.cpp'):\n        src=OUT/src.name")
        derived=source.with_name('measure-'+name+'.py')
        with derived.open('x') as f:
            f.write(s)
        rc,log=run([sys.executable,'-B',derived,'--force'],tree,env,225)
        if rc!=0:
            print('Recipe error:',name,log[-2000:],flush=True)
        check(rc==0,'builder rc='+str(rc))
    names=members(lib)
    check(names[:len(before)]==before and len(set(names))==len(names)>len(before),'not append-only')
    added=names[len(before):]
    check(all(re.fullmatch(r'[A-Za-z0-9_+.\-]+\.o',m) for m in added),'invalid member name')
    check(len(added)=={'iris':5,'wifi':24,'arbiter':1}.get(name,len(added)), 'unexpected member count')
    builds={}
    padding={}
    providers={}
    for member in added:
        path=tree/'build'/('elden-'+name)/member
        lookup=subprocess.check_output(['xcrun','ar','p',lib,member])
        body=path.read_bytes()
        print('Member check',member,len(lookup),len(body),'prefix',lookup.startswith(body),flush=True)
        if lookup!=body and lookup.startswith(body):
            tail=lookup[len(body):]
            print('ar tail',member,len(tail),tail.hex() if len(tail)<=7 else 'unexpected',flush=True)
        padding[member]=compare_member(lookup,body)
        builds[member]=header(path)
        for sym in subprocess.check_output(['xcrun','nm','-gUj',path],text=True).splitlines():
            if sym.startswith(('_elden_','_native_','_qcom_mdt_','_EldenWifiSmmu4K')):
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
                  total_members=len(names),ar_padding=padding,providers=providers,removed=removed,introduced=new,
                  trace_count=len(traces),provider_matches=sorted(set(providers)&set(removed)))
    if compat:report['awdl_profile']=compat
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
            next_env=env.copy()
            if name=='wifi':
                api=board_wifi(Path(os.environ['RUNNER_TEMP'])/'board',tree/'build/measure-headers')
                next_env['ELDEN_NW_ABI_INC']=str(api)
                result['wifi_header_sha256']=digest(api/'nw_abi.h')
            previous,report=stage(tree,next_env,name,previous,report,script)
            result['groups'][name]=report
        except (ValueError, OSError, KeyError, subprocess.SubprocessError, TypeError) as err:
            result['errors'][name]=type(err).__name__
            print('Recipe error:',name,str(err)[:500],flush=True)
    write(output,'groups.json',result)
    check(not result['errors'] and result.get('stack',{}).get('confirmed'), 'incomplete driver/stack survey')
