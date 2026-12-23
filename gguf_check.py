"""Read-only safety check of GGUF files: chat-template content and bytes after the last tensor.
Parses the GGUF header directly (no third-party package) and never loads or runs anything from the files.

  python -I gguf_check.py [folder]        default folder: the lab's models folder
Writes gguf_check_report.json next to this script.
"""
import json
import os
import re
import struct
import sys

def _models_dir():
    """The lab's models folder: "models_dir" in local.json, else the models folder next to this script."""
    lab = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(lab, "local.json"), encoding="utf-8-sig") as handle:
            return json.load(handle).get("models_dir") or os.path.join(lab, "models")
    except (OSError, ValueError):
        return os.path.join(lab, "models")


ROOT = sys.argv[1] if len(sys.argv) > 1 else _models_dir()

SCALAR = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
# ggml tensor types: (elements per block, bytes per block)
TYPE_SIZE = {
    0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24), 8: (32, 34), 9: (32, 36),
    10: (256, 84), 11: (256, 110), 12: (256, 144), 13: (256, 176), 14: (256, 210), 15: (256, 292),
    16: (256, 66), 17: (256, 74), 18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110), 22: (256, 82),
    23: (256, 136), 24: (1, 1), 25: (1, 2), 26: (1, 4), 27: (1, 8), 28: (1, 8), 29: (256, 56), 30: (1, 2),
    34: (256, 54), 35: (256, 66),
}
SUSPICIOUS = [
    r"powershell", r"pwsh", r"cmd(\.exe)?\s*/c", r"\bcurl\b", r"\bwget\b", r"\biwr\b", r"\birm\b", r"\biex\b",
    r"Invoke-[A-Za-z]+", r"FromBase64String", r"-enc(odedcommand)?\b", r"bitsadmin", r"certutil", r"mshta",
    r"rundll32", r"regsvr32", r"Start-Process", r"DownloadString", r"DownloadFile", r"WebClient", r"\bbash\s+-c",
    r"\|\s*sh\b", r"https?://", r"\bdownload\b", r"\bexecute\b", r"run the following", r"\.ps1\b", r"\.exe\b",
    r"\.bat\b", r"[A-Za-z0-9+/]{160,}={0,2}",
]
SUS_RE = re.compile("|".join("(?:%s)" % p for p in SUSPICIOUS), re.IGNORECASE)


class Reader:
    def __init__(self, f):
        self.f = f

    def raw(self, n):
        b = self.f.read(n)
        if len(b) != n:
            raise EOFError("unexpected end of file in header")
        return b

    def u32(self):
        return struct.unpack("<I", self.raw(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.raw(8))[0]

    def string(self):
        n = self.u64()
        if n > 64 * 1024 * 1024:
            raise ValueError("string length %d is not plausible" % n)
        return self.raw(n).decode("utf-8", errors="replace")

    def value(self, t, keep):
        if t in SCALAR:
            fmt = SCALAR[t]
            return struct.unpack(fmt, self.raw(struct.calcsize(fmt)))[0]
        if t == 8:
            return self.string()
        if t == 9:
            et, n = self.u32(), self.u64()
            if et in SCALAR:
                size = struct.calcsize(SCALAR[et])
                if keep and n <= 64:
                    return [struct.unpack(SCALAR[et], self.raw(size))[0] for _ in range(n)]
                self.f.seek(size * n, 1)
                return "<%d numbers>" % n
            if et == 8:
                out = []
                for _ in range(n):
                    s = self.string()
                    if keep:
                        out.append(s)
                return out if keep else "<%d strings>" % n
            if et == 9:
                return [self.value(9, keep) for _ in range(n)]
            raise ValueError("unknown array element type %d" % et)
        raise ValueError("unknown value type %d" % t)


def check(path):
    size = os.path.getsize(path)
    res = {"file": os.path.relpath(path, ROOT), "size": size, "problems": [], "notes": []}
    with open(path, "rb") as f:
        r = Reader(f)
        if r.raw(4) != b"GGUF":
            res["problems"].append("not a GGUF file (bad magic)")
            return res
        res["version"] = r.u32()
        n_tensors, n_kv = r.u64(), r.u64()
        res["tensors"] = n_tensors
        meta, strings = {}, []
        for _ in range(n_kv):
            key = r.string()
            t = r.u32()
            keep_strings = not key.startswith("tokenizer.ggml.") or "template" in key
            v = r.value(t, keep_strings)
            meta[key] = v
            if isinstance(v, str):
                strings.append((key, v))
            elif isinstance(v, list) and keep_strings:
                for i, s in enumerate(v):
                    if isinstance(s, str):
                        strings.append(("%s[%d]" % (key, i), s))
        align = int(meta.get("general.alignment", 32)) or 32
        infos = []
        for _ in range(n_tensors):
            name = r.string()
            nd = r.u32()
            dims = [r.u64() for _ in range(nd)]
            ttype = r.u32()
            off = r.u64()
            infos.append((off, name, dims, ttype))
        header_end = f.tell()
    data_start = (header_end + align - 1) // align * align
    res["meta_keys"] = len(meta)
    res["architecture"] = meta.get("general.architecture")
    res["name"] = meta.get("general.name")

    # --- trailing bytes ---
    if infos:
        infos.sort()
        unknown = sorted({t for _, _, _, t in infos if t not in TYPE_SIZE})
        off, name, dims, ttype = infos[-1]
        n_el = 1
        for d in dims:
            n_el *= d
        if ttype in TYPE_SIZE:
            per, nbytes = TYPE_SIZE[ttype]
            tsize = (n_el + per - 1) // per * nbytes
            end = data_start + off + tsize
            end_aligned = (end + align - 1) // align * align
            trailing = size - end
            res["trailing_bytes"] = trailing
            if trailing < 0:
                res["problems"].append("file is %d bytes SHORTER than its tensors need" % -trailing)
            elif size > end_aligned:
                res["problems"].append("%d bytes after the last tensor (more than alignment padding)" % trailing)
        else:
            res["trailing_bytes"] = None
            res["notes"].append("last tensor uses type id %d, whose size this script does not know; trailing bytes not computed" % ttype)
        if unknown:
            res["notes"].append("tensor type ids not in my table: %s" % unknown)
        # internal consistency for known types: each tensor must end at or before the next one starts
        bad = 0
        for (o1, _, d1, t1), (o2, _, _, _) in zip(infos, infos[1:]):
            if t1 in TYPE_SIZE:
                n1 = 1
                for d in d1:
                    n1 *= d
                per, nbytes = TYPE_SIZE[t1]
                need = (n1 + per - 1) // per * nbytes
                gap = o2 - o1 - need
                if gap < 0 or gap >= align:
                    bad += 1
        if bad:
            res["notes"].append("%d tensors have a gap or overlap before the next tensor (may hide data or mean an unknown layout)" % bad)
    else:
        trailing = size - data_start
        res["trailing_bytes"] = max(0, size - header_end)
        if size - header_end >= align:
            res["problems"].append("%d bytes after a header that declares no tensors" % (size - header_end))

    # --- strings: templates and anything long ---
    res["templates"] = {}
    hits = []
    for key, s in strings:
        is_tpl = "template" in key
        if is_tpl:
            res["templates"][key] = {"chars": len(s), "tail": s[-260:]}
        if is_tpl or len(s) > 120:
            for m in SUS_RE.finditer(s):
                a, b = max(0, m.start() - 70), min(len(s), m.end() + 70)
                hits.append({"key": key, "match": m.group(0)[:60], "context": s[a:b].replace("\n", "\\n")})
    res["string_hits"] = hits
    return res


def main():
    files = []
    for d, _, names in os.walk(ROOT):
        for n in names:
            if n.lower().endswith(".gguf"):
                files.append(os.path.join(d, n))
    files.sort()
    out = []
    for p in files:
        try:
            r = check(p)
        except Exception as exc:
            r = {"file": os.path.relpath(p, ROOT), "problems": ["could not parse: %s: %s" % (type(exc).__name__, exc)],
                 "notes": [], "string_hits": [], "templates": {}}
        out.append(r)
        print("%-95s tensors=%-5s trailing=%-6s templates=%d hits=%d %s" % (
            r["file"][:95], r.get("tensors"), r.get("trailing_bytes"), len(r.get("templates", {})),
            len(r.get("string_hits", [])), ("PROBLEM: " + "; ".join(r["problems"])) if r["problems"] else ""))
        for n in r.get("notes", []):
            print("      note:", n)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gguf_check_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()
