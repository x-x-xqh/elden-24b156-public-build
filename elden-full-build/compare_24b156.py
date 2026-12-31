"""Controlled archive comparison on one ephemeral XNU build; never produces an installable image."""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys


def check(cond, note):
    if not cond:
        raise ValueError(note)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse(text, rc):
    """Keep all ld missing names and references, not just a short console tail."""
    lines=text.replace(chr(0),'').replace(chr(65533),'').splitlines()
    begin='Undefined symbols for architecture arm64e.kernel:'
    end='ld: symbol(s) not found for architecture arm64e.kernel'
    complete=False
    active=False
    symbols={}
    name=None
    for line in lines:
        line=line.strip()
        if line==begin:
            check(not active and not complete,'multiple unresolved lists')
            active=True
        elif active and line==end:
            active=False
            complete=True
        elif active:
            match=re.fullmatch(r'"([^"\r\n]+)", referenced from:',line)
            if match:
                name=match[1]
                symbols.setdefault(name,[])
            elif 'referenced from:' in line:
                raise ValueError('unrecognized ld entry')
            elif line and name:
                symbols[name].append(line)
    ok=bool(complete and symbols and not active and rc!=0)
    return dict(rc=rc,complete_undefined_table=ok,missing=len(symbols),references=symbols,
                truncated_references=any('...' in ref for refs in symbols.values() for ref in refs),
                other_errors=[s.strip() for s in lines if ('error:' in s or s.startswith(('ld:', 'duplicate symbol '))) and 'warning:' not in s][:16])


def write(directory, name, doc):
    target=directory/name
    with target.open('x',encoding='utf-8') as f:
        json.dump(doc,f,indent=2,sort_keys=True)
        f.write('\n')


def run(args, cwd, env, timeout):
    p=subprocess.run(args,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                     text=True,errors='replace',timeout=timeout)
    return p.returncode,p.stdout.replace(os.environ['RUNNER_TEMP'],'<build>')


def header(obj):
    magic,cpu,sub,kind=struct.unpack_from('<4I',obj.read_bytes())
    check((magic,cpu,sub,kind)==(0xfeedfacf,0x100000c,0xc0000002,1),'not an arm64e.kernel object: '+obj.name+' '+hex(sub))
    return {'name':obj.name,'sha256':digest(obj),'size':obj.stat().st_size,'subtype':hex(sub)}


def members(lib):
    rows=subprocess.check_output(['xcrun','ar','t',lib],text=True).splitlines()
    return [r for r in rows if r and not r.startswith('__.SYMDEF')]


def split_names(names):
    extra=[s for s in names if s.startswith('ArmSmmu4K')]
    panel='EldenAdreno830MetalPanel.o'
    check(len(names)==len(set(names))==61 and len(extra)==8 and panel in names and 'NativeAdrenoAccelerator.o' not in names,'unexpected archive contents')
    check(all(re.fullmatch('[A-Za-z0-9_.+-]+[.]o',s) for s in names),'unsafe member')
    return [s for s in names if s not in extra+[panel]]


def prepare_script(src):
    anchor='make -C .cache/xnu-work "'+'$'+'{XNU_BUILD_TARGET:-build}"'
    check(src.count(anchor)==1,'unexpected XNU make entry')
    diag='''test "$BOOTSTRAP" = 1
    test -s "$PROBE_LIB"
    EXTRA_MAKE_ARGS+=("LD_KERNEL_ARCHIVES=-Wl,-force_load,$PROBE_LIB -Wl,-why_load")
    EXTRA_MAKE_ARGS+=("XNU_EXTERNAL_KERNEL_ARCHIVES=$PROBE_LIB")
    '''
    return src.replace(anchor,diag+anchor)


def compare(base,tree,env,output,accel):
    scripts=tree/'scripts'
    out=tree/'build/adreno830-metal'
    full=tree/'build/adreno830/libEldenAdreno830Metal.a'
    check(env['XNU_BOOTSTRAP']=='1' and not full.exists(),'expected a clean bootstrap')
    check(not (out/'failed-files.json').exists(),'unexpected prior results')
    rc,trace=run([sys.executable,scripts/'build-elden-adreno830-pure.py'],tree,env,310)
    errorfile=out/'failed-files.json'
    failures=json.loads(errorfile.read_text()) if errorfile.exists() else []
    print('Archive compiler exit:',rc,trace[-900:],flush=True)
    write(output,'archive-build.json',dict(rc=rc,failures=failures,tail=trace[-1800:]))
    check(rc==0 and not failures and errorfile.is_file() and full.is_file(),'incomplete diagnostic archive')
    names=members(full)
    subset=split_names(names)
    objects=[out/s for s in names]+[accel]
    data=[header(o) for o in objects]
    defs={}
    for obj in objects:
        rows=subprocess.check_output(['xcrun','nm','-gUj',obj],text=True).splitlines()
        for sym in rows:
            if sym.startswith('_'):
                defs.setdefault(sym,[]).append(obj.name)
    needs=subprocess.check_output(['xcrun','nm','-uj',out/'EldenAdreno830MetalBoard.o'],text=True).splitlines()
    fw=['_eldenMetal'+s for s in ('Aqe','Gmu','Sqe','Zap')]
    check(set(fw)<=set(needs) and not set(fw).intersection(defs),'expected four unresolved external firmware data symbols')
    write(output,'objects.json',dict(objects=data,providers=defs,firmware_data_imports=fw))
    script=scripts/'probe-link-only.sh'
    with script.open('x') as f:
        f.write(prepare_script((scripts/'build-xnu-4k-baseline.sh').read_text()))
    subprocess.run(['bash','-n',script],check=True)
    reports=[]
    for label,group in [('subset52',[out/s for s in subset]),('fixed61',objects[:-1]),('plus62',objects)]:
        lib=full if label=='fixed61' else full.parent/(label+'.a')
        if lib!=full:
            check(not lib.exists(),'archive exists')
            subprocess.run(['xcrun','ar','rcs',lib,*group],check=True)
        check(members(lib)==[p.name for p in group],'changed member order')
        rc,log=run(['bash',script,'build'],tree,dict(env,PROBE_LIB=str(lib)),330)
        report=parse(log,rc)
        report.update(label=label,archive_sha256=digest(lib),members=members(lib),
                      load_traces=[s[:430] for s in log.splitlines() if lib.name in s and ('loaded' in s or 'force_load' in s or 'because' in s)][:80])
        if not report['complete_undefined_table']:
            report['tail']=log[-1500:]
        write(output,label+'.json',report)
        print('Link comparison:',label,rc,report['missing'],'complete:',report['complete_undefined_table'],'load traces:',len(report['load_traces']),flush=True)
        reports.append(report)
    check(all(r['complete_undefined_table'] for r in reports),'need three complete ld tables')
    check(all(set(fw)<=set(r['references']) for r in reports),'ld did not report all firmware dependencies')
    check([header(o) for o in objects]==data,'object changed during relinks')
    for x,y in zip(reports,reports[1:]):
        missing=set(x['references'])-set(y['references'])
        print('DELTA',x['label'],y['label'],'removed:',sorted(missing),'added:',len(set(y['references'])-set(x['references'])),flush=True)
    # Follow the board build's late initialization contract on a separate copy.
    # No address bindings, firmware data or reference files are introduced.
    late=full.parent/'NativeAdrenoAccelerator.late.o'
    initializer='__GLOBAL__sub_I_NativeAdrenoAccelerator.cpp'
    prefix=subprocess.check_output(['brew','--prefix','llvm@20'],text=True).strip()
    tool=Path(prefix)/'bin/llvm-objcopy'
    check(tool.is_file() and not late.exists(),'expected llvm@20 and clean late output')
    subprocess.run([tool,'--remove-section=__DATA,__mod_init_func',
                    '--globalize-symbol='+initializer,accel,late],check=True)
    check(header(accel)==data[-1],'original object changed')
    exported=subprocess.check_output(['xcrun','nm','-gUj',late],text=True).splitlines()
    check(initializer in exported,'initializer still local')
    lib=full.parent/'late62.a'
    group=objects[:-1]+[late]
    check(not lib.exists(),'late archive already present')
    subprocess.run(['xcrun','ar','rcs',lib,*group],check=True)
    check(members(lib)==[o.name for o in group],'late member order')
    rc,log=run(['bash',script,'build'],tree,dict(env,PROBE_LIB=str(lib)),330)
    report=parse(log,rc)
    report.update(label='late62',archive_sha256=digest(lib),members=members(lib),
                  late_object=header(late),initializer_external=True)
    if not report['complete_undefined_table']:
        report['tail']=log[-1500:]
    write(output,'late62.json',report)
    print('Late comparison:',rc,report['missing'],'complete:',report['complete_undefined_table'],flush=True)
    check(report['complete_undefined_table'] and set(fw)<=set(report['references']),'incomplete late ld report')
    print('Initializer requirement before/after:',initializer in reports[-1]['references'],initializer in report['references'],flush=True)
    print('SCOPE: bootstrap link comparison only; unresolved kernel, not bootable',flush=True)
    from survey_24b156 import measure
    measure(tree,env,output,lib,report,script)
