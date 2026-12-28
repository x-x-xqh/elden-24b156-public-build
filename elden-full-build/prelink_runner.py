import sys, struct
from pathlib import Path

import os
base = Path(os.environ["ELDEN_WORK_ROOT"])
kc_dir = Path(os.environ["ELDEN_PRELINK_DIR"])
sys.path.insert(0, str(kc_dir))
import kc_image, fileset_layout

# Precompute src_va -> tgt_va for all kind 2/13 split_references of native.macho
native_bytes = (Path(os.environ["ELDEN_PRELINK_WORK"]) / "native.macho").read_bytes()
_tmp_img = kc_image.Image(native_bytes)
split_targets = {}
for kind, si, so, ti, to in fileset_layout.split_references(_tmp_img):
    if kind in (2, 13):
        sec_s = _tmp_img.sections[si - 1] if si > 0 else None
        sec_t = _tmp_img.sections[ti - 1] if ti > 0 else None
        sva = (_tmp_img.base + so) if si == 0 else (sec_s['va'] + so if sec_s else None)
        tva = (_tmp_img.base + to) if ti == 0 else (sec_t['va'] + to if sec_t else None)
        if sva is not None and tva is not None:
            split_targets[sva] = tva

def fixed_fixups(self):
    # Only apply import-skipping on the native image (has imports count > 0); cache images use exact original logic
    found = self.command(kc_image.LC_DYLD_CHAINED_FIXUPS)
    if not found:
        return {}
    dataoff, _ = struct.unpack_from("<II", self.data, found[0] + 8)
    _, starts_offset, _, _, imports, _, _ = struct.unpack_from("<7I", self.data, dataoff)
    table = dataoff + starts_offset
    count, = struct.unpack_from("<I", self.data, table)
    result = {}
    for index in range(count):
        relative, = struct.unpack_from("<I", self.data, table + 4 + 4 * index)
        if not relative:
            continue
        at = table + relative
        _, page_size, fmt, segment_offset, _, pages = struct.unpack_from("<IHHQIH", self.data, at)
        if fmt not in (kc_image.PTR_ARM64E_KERNEL, kc_image.PTR_64_KERNEL_CACHE):
            raise ValueError(f'Unsupported chained pointer format {fmt}')
        for page, start in enumerate(struct.unpack_from(f"<{pages}H", self.data, at + 22)):
            if start == 0xffff:
                continue
            site = self.base + segment_offset + page * page_size + start
            for _it in range(1000):
                value, = struct.unpack_from("<Q", self.data, self.offset(site, 8))
                auth = value >> 63
                if fmt == kc_image.PTR_64_KERNEL_CACHE:
                    step = (value >> 51) & 0xfff
                    target = self.base + (value & 0x3fffffff)
                    result[site] = (target, auth, (value >> 49) & 3 if auth else None,
                                    (value >> 32) & 0xffff if auth else None, (value >> 48) & 1 if auth else None)
                else:
                    step = (value >> 51) & 0x7ff
                    if (value >> 62) & 1:  # bind
                        ordinal = value & 0xffff
                        if ordinal < imports and self.base == _tmp_img.base and self.data[:256] == _tmp_img.data[:256]:
                            # import slot: use target from split_references if known, else skip it
                            if site in split_targets:
                                result[site] = (split_targets[site], auth, (value >> 49) & 3 if auth else None,
                                                (value >> 32) & 0xffff if auth else None, (value >> 48) & 1 if auth else None)
                        # else unknown external ordinal -> skip
                    else:  # rebase
                        offset = value & 0xffffffff if auth else (value & 0x7ffffffffff) | ((value >> 43) & 0xff) << 56
                        target = self.base + offset
                        result[site] = (target, auth, (value >> 49) & 3 if auth else None,
                                        (value >> 32) & 0xffff if auth else None, (value >> 48) & 1 if auth else None)
                if not step:
                    break
                site += step * 4
    return result

kc_image.Image.fixups = fixed_fixups

import emit_prelink, os, json
work = Path(os.environ["ELDEN_PRELINK_WORK"])
out_k = Path(os.environ["ELDEN_PRELINK_OUT"])
if out_k.exists():
    out_k.unlink()

sys.argv = [
    str(kc_dir / "emit_prelink.py"),
    "--kernel", str(work / "native.macho"),
    "--prelinked", os.environ["ELDEN_KERNELCACHE"],
    "--slide=0",
]
roots = json.loads(os.environ["ELDEN_ROOTS_JSON"])
for r in roots:
    if r.startswith("!") or not r.startswith("-"):
        sys.argv += ["--root", r]
if os.environ.get("ELDEN_REF_KERNEL"):
    sys.argv += ["--fileset-reference", os.environ["ELDEN_REF_KERNEL"]]
out_map = out_k.with_suffix(".map.json")
out_map.unlink(missing_ok=True)
sys.argv += ["--early-security-init", "com.apple.driver.AppleMobileFileIntegrity=0xfffffe00092a1f10", "--allow-missing", "--split-text-const", "--expand-native-segments", "--output", str(out_k)]
emit_prelink.main()
print("PRELINK SUCCESS!!", out_k.exists(), out_k.stat().st_size if out_k.exists() else 0)
