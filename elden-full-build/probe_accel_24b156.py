#!/usr/bin/env python3
"""Local, opt-in 24B156 C++ object probe. No linking, deploy, network or device access.
Use --compile only on your own trusted XNU build: compilation databases include compiler flags.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

RECORD = Path('build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json')
EXPECTED = {
    'NativeAdrenoAccelerator.cpp':'0dc05a4a6e5ea9d7e320436454106ab0c9395a9617d34cb30db455939e525cfd',
    'NativeAdrenoPublish.h':'14199393554b5a2be9e40b14da8026c9d6185aa050ca01be487cdcdc642e050f',
    'NativeAdrenoStatus.h':'2d1848b4edd67949311ac853ec59dfa2de57cfdb8e35164db08f325086bc40fe',
    'scripts/build-adreno830.py':'40554d787a84167db90652d19ae06d7cef54303f87cc6944151a701d7fa076c3',
    'abi/ioaccelerator-base-abi-24B156.json':'cedb824fd8c52187dc26efbbfd6a675b13090579a85a33befa7aef5ee84557c8',
    'OriginalAcceleratorABI.h':'2eb54113be34c87f574d278716da09d00aac6211b7542b585510ef2a01d25c05',
}
TEXT_NAMES = ('_native_adreno_accelerator_instance_size','_native_adreno_accelerator_allocate',
              '_native_adreno_accelerator_set_coherent_imports','__GLOBAL__sub_I_NativeAdrenoAccelerator.cpp')


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def audit(raw, bindings):
    """Check the original, not-yet-staged object. The initializer is still local here."""
    need(32 <= len(raw) <= 128*1024*1024, 'invalid object length')
    h = struct.unpack_from('<6I',raw)
    need(h[:4] == (0xfeedfacf,0x100000c,0xc0000002,1),'expected arm64e.kernel MH_OBJECT')
    p, end = 32, 32+h[5]
    need(end <= len(raw) and h[4] <= h[5]//8, 'load command bounds')
    sections, builds, symtabs = [None], [], []
    for _ in range(h[4]):
        need(p+8 <= end, 'truncated load command')
        cmd,size = struct.unpack_from('<II',raw,p)
        need(8 <= size <= end-p and not size%8,'bad command size')
        if cmd == 0x32:
            need(size >= 24 and 24+8*struct.unpack_from('<I',raw,p+20)[0] <= size,'short LC_BUILD_VERSION')
            builds.append(struct.unpack_from('<3I',raw,p+8))
        if cmd == 2:
            need(size == 24, 'bad LC_SYMTAB')
            symtabs.append(struct.unpack_from('<4I',raw,p+8))
        if cmd == 0x19:
            need(size >= 72, 'short LC_SEGMENT_64')
            count = struct.unpack_from('<I',raw,p+64)[0]
            need(72+80*count <= size, 'section count')
            for i in range(count):
                q = p+72+i*80
                sec = raw[q:q+16].split(bytes(1))[0]
                sections.append((sec,*struct.unpack_from('<QQI',raw,q+32)))
        p += size
    need(p == end and len(builds)==len(symtabs)==1, 'incomplete or duplicate commands')
    need(builds[0][:2] == (2,0x1b0200),'expected iOS minimum 27.2')
    need(any(s[0]==b'__mod_init_func' and s[2]>=8 and end<=s[3]<=len(raw)-s[2] for s in sections[1:]),
         'expected an initializer section before staging')
    table,count,strings,n = symtabs[0]
    need(end <= table <= len(raw)-16*count and end <= strings <= len(raw)-n,'table bounds')
    found, imported = {}, set()
    for i in range(count):
        pos,t,k,desc,val = struct.unpack_from('<IBBHQ',raw,table+16*i)
        if t & 0xe0:
            continue
        need(pos<n,'symbol name offset')
        stop = raw.find(bytes(1),strings+pos,strings+n)
        need(stop!=-1,'unterminated string')
        name = raw[strings+pos:stop].decode('utf8','replace')
        if (t&15)==1 and not val and 'IOAcceleratorES' in name:
            imported.add(name)
        if name not in TEXT_NAMES:
            continue
        need(name not in found and (t&14)==14 and 0<k<len(sections) and not desc&128,'invalid definition: '+name)
        need(name==TEXT_NAMES[-1] or (t&1),'missing external definition: '+name)
        sec,va,span,off = sections[k]
        need(sec==b'__text' and end<=off<=len(raw)-span and va<=val<=va+span-4, 'invalid code range')
        addr = off+val-va
        found[name] = raw[addr:min(addr+12,off+span)]
    need(set(found)==set(TEXT_NAMES),'missing initializer or accelerator definitions')
    need(len(bindings)==3 and imported==set(bindings),'unexpected IOAcceleratorES imports')
    need(found[TEXT_NAMES[0]]==struct.pack('<3I',0xd503245f,0x52801100,0xd65f03c0),'instance size entry differs from the 136-byte reference')
    return dict(sha256=digest(raw),subtype='0xc0000002',min_os='27.2',sdk_field=hex(builds[0][2]),
                instance_bytes=136,expected_imports=len(imported),text_symbols=sorted(found))


def inputs(board, metal, tree):
    contents, errors = {}, []
    for rel,want in EXPECTED.items():
        path = (metal if rel=='OriginalAcceleratorABI.h' else board)/rel
        if not path.is_file():
            errors.append('missing: '+rel)
            continue
        data = path.read_text(encoding='utf-8').encode()
        if digest(data)!=want:
            errors.append('source differs: '+rel)
        else:
            contents[rel] = data
    record = tree/RECORD
    if not record.is_file():
        errors.append('missing: '+RECORD.as_posix())
    if not (tree/'.cache/xnu-work/osfmk').is_dir():
        errors.append('missing: .cache/xnu-work/osfmk')
    return contents, errors


def recipe(verified,record,src,obj,board,tree):
    """Reuse only the pinned board command transformer and its warnings list."""
    fname = 'scripts/build-adreno830.py'
    need(digest(verified[fname])==EXPECTED[fname], 'unexpected command transformer')
    ns = {}
    nodes = ast.parse(verified[fname]).body
    fn, = [n for n in nodes if isinstance(n,ast.FunctionDef) and n.name=='command']
    warns, = [ast.literal_eval(n.value) for n in nodes if isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='WARNINGS']
    exec(compile(ast.Module(body=[fn],type_ignores=[]),fname,'exec'),ns)
    args = record['arguments']
    need(isinstance(args,list) and all(isinstance(a,str) and a for a in args),'invalid compile arguments')
    need(Path(record['file']).name=='IOPlatformExpert.cpp' and args.count(record['file'])==1,'wrong source record')
    need(args.count('-o')==1 and '-c' in args,'expected one compile-only output')
    extra = warns+['-Wno-overloaded-virtual','-I',str(board),'-I',str(tree/'.cache/xnu-work/osfmk')]
    cmd = ns['command'](record,src,obj,extra)
    need(cmd.count(str(src))==1 and cmd[cmd.index('-o')+1]==str(obj),'record substitution failed')
    need(not any(a.startswith(('@','-fplugin','-save-temps','-serialize-diagnostics','-fprofile-generate','-MJ','-MF'))
                 or a in ('-load','-plugin','-add-plugin','-dependency-file','--serialize-diagnostics','-emit-llvm') for a in cmd),
         'unsupported side output, plugin, response file or mode')
    return cmd


def pin_sdk(cmd, sdk_path, cwd):
    """Clang -MJ can omit the implicit sysroot. Never replace an explicit conflicting SDK."""
    args = list(cmd)
    roots = []
    for i,flag in enumerate(args):
        if flag in ('-isysroot','--sysroot'):
            need(i+1<len(args) and not args[i+1].startswith('-'),'missing sysroot path')
            roots.append(args[i+1])
        elif flag.startswith('--sysroot='):
            roots.append(flag[len('--sysroot='):])
        elif flag.startswith('-isysroot'):
            roots.append(flag[len('-isysroot'):].removeprefix('='))
    need(len(roots)<=1,'multiple SDK selections in compile record')
    if roots:
        need(roots[0] and (cwd/roots[0]).resolve()==sdk_path.resolve(),'explicit SDK differs from active Xcode')
        return args,'record'
    args[1:1]=['-isysroot',str(sdk_path)]
    return args,'pinned-from-xcrun'


def xcrun(*args):
    return subprocess.check_output(['/usr/bin/xcrun',*args],text=True,timeout=20).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--board',type=Path,required=True,help='pinned drivers/adreno830 directory')
    parser.add_argument('--metal',type=Path,required=True,help='directory with OriginalAcceleratorABI.h')
    parser.add_argument('--tree',type=Path,required=True,help='local XNU bootstrap tree, not a downloaded compile record')
    parser.add_argument('--compile',action='store_true',help='compile once on this Mac; no link or staging')
    parser.add_argument('--save',type=Path,help='new .o path, created only after object checks')
    opts=parser.parse_args()
    board,metal,tree = (v.resolve() for v in (opts.board,opts.metal,opts.tree))
    if opts.save:
        need(opts.compile and opts.save.suffix=='.o' and not opts.save.exists(),'--save requires --compile and a new .o path')
    data,errors=inputs(board,metal,tree)
    if sys.platform!='darwin' or not Path('/usr/bin/xcrun').is_file():
        errors.append('macOS xcrun required')
    if errors:
        print(json.dumps(dict(status='BLOCKED',verified_source_files=len(data),errors=errors),indent=2))
        return 2
    record=json.loads((tree/RECORD).read_text().strip().rstrip(','))
    cwd=Path(record['directory']).resolve()
    need(cwd.is_dir() and cwd.is_relative_to(tree),'record does not belong to this tree')
    compiler=Path(xcrun('--sdk','iphoneos','--find','clang++'))
    sdk=xcrun('--sdk','iphoneos','--show-sdk-version')
    need(sdk.split('.')[:2]==['27','2'],'use the iPhoneOS 27.2 SDK, not '+sdk)
    sdk_path=Path(xcrun('--sdk','iphoneos','--show-sdk-path')).resolve()
    with tempfile.TemporaryDirectory(prefix='a830-object-') as td:
        root=Path(td)
        src=root/'Adreno830/NativeAdrenoAccelerator.cpp'
        header=root/'AdrenoMetal/OriginalAcceleratorABI.h'
        for p in [src,header]:
            p.parent.mkdir();p.write_bytes(data[p.name])
        obj=root/'NativeAdrenoAccelerator.o'
        cmd=recipe(data,record,src,obj,board,tree)
        # Keep the original compiler path spelling (clang++ may be a symlink to clang).
        need(Path(cmd[0]).resolve()==compiler.resolve(),'compiler differs from active Xcode')
        cmd,sdk_mode=pin_sdk(cmd,sdk_path,cwd)
        print('SDK selection:',sdk_mode,'verified',sdk,file=sys.stderr,flush=True)
        if not opts.compile:
            print(json.dumps(dict(status='INPUTS_ONLY',sdk=sdk,compiled=False)))
            return 0
        run=subprocess.run(cmd,cwd=cwd,capture_output=True,text=True,timeout=180)
        log=run.stdout+'\n'+run.stderr
        print('Accelerator compiler exit:',run.returncode,'warnings:',log.count('warning:'),file=sys.stderr,flush=True)
        if run.returncode or 'warning:' in log:
            print(log[-4000:],file=sys.stderr)
            raise ValueError('compile failed or emitted warnings')
        raw=obj.read_bytes()
        abi=json.loads(data['abi/ioaccelerator-base-abi-24B156.json'])
        print('Raw accelerator:',len(raw),'bytes, sha256:',digest(raw),file=sys.stderr,flush=True)
        print('Raw accelerator header:',[hex(x) for x in struct.unpack_from('<4I',raw)],file=sys.stderr,flush=True)
        result=audit(raw,abi['fileset_bindings'])
        if opts.save:
            with opts.save.open('xb') as out:
                out.write(raw)
    print(json.dumps(dict(status='OBJECT_CHECKS_ONLY',sdk_selection=sdk_mode,root121_checked=False,vtable_checked=False,linked=False,
                          runtime_qualified=False,**result),indent=2))
    return 0

if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,IndexError,TypeError,struct.error,subprocess.SubprocessError) as err:
        print(json.dumps({'status':'BLOCKED','reason':str(err)}))
        sys.exit(2)
