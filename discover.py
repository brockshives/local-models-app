"""Finds every model this PC can run, so a newly downloaded one shows up without editing anything.

Four places are looked at:
  tuned      the hand-tuned entries in models.json, served by llama-swap (settings measured on this PC)
  llama-swap any other model llama-swap's own config offers
  disk       GGUF model files found in the scan folders (the models folder and any the user adds); the app starts
             one of these itself with general settings (runner.py)
  ollama / lmstudio   whatever those programs list, if they are running

Reading a GGUF file here only parses its header (name, family, context size, whether it has a chat template).
Nothing in the file is loaded or run. Standard library only.
"""
import hashlib
import json
import os
import re
import struct
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "run", "discovery.json")
SCALAR = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
SHARD = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
UNCENSORED = re.compile(r"uncensor|abliterat|heretic|unfilter|decensor|lorablated|dolphin|\bnsfw\b|obliterat|amoral", re.IGNORECASE)
QUANT = re.compile(r"(?<![A-Za-z0-9])((?:[A-Z]{1,3}-)?I?Q\d(?:_[A-Z0-9]+)*|F16|BF16|F32)(?![A-Za-z0-9])", re.IGNORECASE)
WANTED = ("general.name", "general.architecture", "general.type", "general.basename", "general.size_label",
          "general.finetune", "general.quantized_by", "split.count")


def get_json(url, timeout=3):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as resp:
        return json.load(resp)


# ----------------------------------------------------------------------------- GGUF headers

def read_header(path):
    """A few facts from a GGUF file's header. Raises ValueError if it is not a GGUF file."""
    facts = {}
    with open(path, "rb", buffering=1 << 20) as f:
        def take(n):
            data = f.read(n)
            if len(data) != n:
                raise ValueError("the file ends inside its header")
            return data

        def string():
            n = struct.unpack("<Q", take(8))[0]
            if n > 64 << 20:
                raise ValueError("a header string is implausibly long")
            return take(n)

        def value(kind, keep):
            if kind in SCALAR:
                fmt = SCALAR[kind]
                return struct.unpack(fmt, take(struct.calcsize(fmt)))[0]
            if kind == 8:
                raw = string()
                return raw.decode("utf-8", "replace") if keep else len(raw)
            if kind == 9:
                inner, count = struct.unpack("<IQ", take(12))
                if inner in SCALAR:
                    f.seek(struct.calcsize(SCALAR[inner]) * count, 1)
                elif inner == 8:
                    for _ in range(count):
                        f.seek(struct.unpack("<Q", take(8))[0], 1)
                elif inner == 9:
                    for _ in range(count):
                        value(9, False)
                else:
                    raise ValueError("unknown array type in the header")
                return None
            raise ValueError("unknown value type in the header")

        if take(4) != b"GGUF":
            raise ValueError("not a GGUF file")
        take(4)                                         # version
        _tensors, pairs = struct.unpack("<QQ", take(16))
        if pairs > 100_000:
            raise ValueError("implausible header")
        for _ in range(pairs):
            key = string().decode("utf-8", "replace")
            kind = struct.unpack("<I", take(4))[0]
            keep = key in WANTED or key.endswith(".context_length")
            got = value(kind, keep)
            if key == "tokenizer.chat_template":
                facts["has_template"] = True
            elif key.endswith(".context_length"):
                facts["context"] = int(got)
            elif keep:
                facts[key] = got
            if key.endswith(".pooling_type"):
                facts["embedding"] = True
    return facts


def _load_cache():
    try:
        with open(CACHE, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _save_cache(cache):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    temp = CACHE + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(cache, handle)
    os.replace(temp, CACHE)


def scan_folders(folders, already_served=()):
    """Every runnable GGUF model in the folders. Split files count once; vision files (mmproj) and adapters
    are matched up or skipped, not listed. `already_served` are model files llama-swap already offers."""
    served = {os.path.normcase(os.path.realpath(p)) for p in already_served}
    cache, fresh, found = _load_cache(), {}, []
    for root in folders:
        if not os.path.isdir(root):
            continue
        depth0 = root.rstrip("\\/").count(os.sep)
        for folder, subdirs, names in os.walk(root):
            if folder.count(os.sep) - depth0 >= 6:
                subdirs[:] = []
            subdirs[:] = [d for d in subdirs if not d.startswith((".", "$")) and d.lower() not in ("node_modules", "venv", "__pycache__")]
            ggufs = sorted(n for n in names if n.lower().endswith(".gguf"))
            projectors = [n for n in ggufs if "mmproj" in n.lower()]
            for name in ggufs:
                path = os.path.join(folder, name)
                shard = SHARD.search(name)
                if name in projectors or (shard and shard.group(1) != "00001"):
                    continue
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                if stat.st_size < 80 << 20:                      # under 80 MB: an adapter, a vocabulary, a test file
                    continue
                key = f"{path}|{stat.st_size}|{int(stat.st_mtime)}"
                facts = cache.get(key)
                if facts is None:
                    try:
                        facts = read_header(path)
                    except (OSError, ValueError, struct.error) as exc:
                        facts = {"error": str(exc)[:120]}
                fresh[key] = facts
                if facts.get("error") or facts.get("embedding") or facts.get("general.type") in ("adapter", "mmproj", "projector") \
                        or facts.get("general.architecture") == "clip":
                    continue
                if os.path.normcase(os.path.realpath(path)) in served:
                    continue
                size = stat.st_size
                if shard:
                    for other in names:
                        m = SHARD.search(other)
                        if m and other != name and other[:m.start()] == name[:shard.start()]:
                            try:
                                size += os.path.getsize(os.path.join(folder, other))
                            except OSError:
                                pass
                stem = name[:shard.start()] if shard else name[:-5]
                projector = None
                if projectors:
                    projector = max(projectors, key=lambda p: len(os.path.commonprefix([p.lower().replace("mmproj-", ""), stem.lower()])))
                quant = QUANT.search(stem)
                label = str(facts.get("general.name") or "").strip()
                if not label or len(label) > 60 or label.lower() in ("model", "unknown"):
                    label = QUANT.sub("", stem).replace("-GGUF", "").strip("-_. ")
                label = re.sub(r"[_]+", " ", label).strip()
                found.append({
                    "id": "disk-" + hashlib.sha1(os.path.normcase(path).encode("utf-8")).hexdigest()[:10],
                    "provider": "disk", "label": label[:60], "path": path, "folder": os.path.basename(folder),
                    "size_gb": round(size / 2**30, 1), "quant": quant.group(1).upper() if quant else "",
                    "family": str(facts.get("general.architecture") or ""), "context": int(facts.get("context") or 0),
                    "mmproj": os.path.join(folder, projector) if projector else None, "eyes": bool(projector),
                    "kind": "uncensored" if UNCENSORED.search(path) else "stock",
                    "has_template": bool(facts.get("has_template")),
                })
    _save_cache(fresh)
    found.sort(key=lambda m: (m["label"].lower(), m["size_gb"]))
    return found


# ----------------------------------------------------------------------------- other programs' models

def llama_swap_models(base="http://127.0.0.1:9292"):
    """ids llama-swap offers, or None if it is not running."""
    try:
        return [m["id"] for m in get_json(base + "/v1/models").get("data", [])]
    except Exception:
        return None


def llama_swap_files(config_path):
    """Model files named in llama-swap's config (-m ...), so the disk scan does not list them twice."""
    try:
        with open(config_path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return []
    return [m.group(1).strip().strip('"') for m in re.finditer(r"(?:^|\s)-m\s+(\S+\.gguf)", text)]


def ollama_models(base="http://127.0.0.1:11434"):
    try:
        tags = get_json(base + "/api/tags").get("models", [])
    except Exception:
        return []
    out = []
    for tag in tags:
        details, caps = tag.get("details") or {}, tag.get("capabilities") or []
        if caps and "completion" not in caps:
            continue
        name = tag.get("name") or tag.get("model")
        out.append({"id": "ollama-" + name, "provider": "ollama", "label": name, "model": name, "base": base + "/v1",
                    "size_gb": round((tag.get("size") or 0) / 2**30, 1), "quant": details.get("quantization_level", ""),
                    "family": details.get("family", ""), "context": int(details.get("context_length") or 0),
                    "eyes": "vision" in caps, "tools": ("tools" in caps) if caps else None,
                    "kind": "uncensored" if UNCENSORED.search(name) else "stock"})
    return out


def lmstudio_models(base="http://127.0.0.1:1234"):
    try:
        data = get_json(base + "/v1/models", timeout=1.5).get("data", [])
    except Exception:
        return []
    return [{"id": "lmstudio-" + m["id"], "provider": "lmstudio", "label": m["id"], "model": m["id"], "base": base + "/v1",
             "size_gb": 0, "quant": "", "family": "", "context": 0, "eyes": False,
             "kind": "uncensored" if UNCENSORED.search(m["id"]) else "stock"}
            for m in data if "embed" not in m.get("id", "").lower()]


if __name__ == "__main__":
    import sys
    for model in scan_folders(sys.argv[1:] or [os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")]):
        print(f"{model['size_gb']:6.1f} GB  {model['kind']:10}  eyes={model['eyes']!s:5}  ctx={model['context']:7}  {model['label']}  [{model['quant']}]  {model['path']}")
    for model in ollama_models() + lmstudio_models():
        print(f"{model['size_gb']:6.1f} GB  {model['provider']}: {model['label']}")
