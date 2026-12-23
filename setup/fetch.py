"""Download the model engine and model files for this app, and check every file before it is used.

    python setup\\fetch.py engine                         llama.cpp into engine\\llama.cpp
    python setup\\fetch.py models <id> [<id> ...] [--to <models folder>]
    python setup\\fetch.py list [--to <models folder>]    what can be fetched, and what is already there

Standard library only. Each file comes from its publisher (llama.cpp's GitHub releases; the model publishers'
repositories on Hugging Face at one exact commit) and must match the size and SHA-256 recorded in engine.lock.json or
models.lock.json. A download goes to <name>.part and is renamed only when it matches, so a file that is already there
and right is never written to, and a download that was cut off carries on where it stopped. Nothing downloaded is run
by this script. Model files are data; gguf_check.py looks inside them (read-only) once they are all there.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AGENT = "local-models-installer"


def lock(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as handle:
        return json.load(handle)


def models_folder(args):
    if "--to" in args:
        return os.path.abspath(args[args.index("--to") + 1])
    try:
        with open(os.path.join(ROOT, "local.json"), encoding="utf-8-sig") as handle:
            folders = json.load(handle).get("model_folders") or []
            if folders:
                return folders[0]
    except (OSError, ValueError):
        pass
    return os.path.join(ROOT, "models")


def sha256(path, say=None):
    digest, done, size, last = hashlib.sha256(), 0, os.path.getsize(path), 0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(8 << 20)
            if not block:
                break
            digest.update(block)
            done += len(block)
            if say and time.time() - last > 1:
                last = time.time()
                say(f"checking {done / 1e9:5.1f} of {size / 1e9:.1f} GB")
    return digest.hexdigest()


def line(text):
    sys.stdout.write("\r    " + text.ljust(96)[:96])
    sys.stdout.flush()


def get(url, target, size, digest, label):
    """Fetch url to target unless target is already the right file. Returns "had it" or "downloaded"; raises on a mismatch."""
    marks = os.path.join(os.path.dirname(target), ".verified.json")
    try:
        with open(marks, encoding="utf-8") as handle:
            verified = json.load(handle)
    except (OSError, ValueError):
        verified = {}
    name = os.path.basename(target)

    def remember():
        verified[name] = {"sha256": digest, "size": size, "mtime": int(os.path.getmtime(target))}
        with open(marks, "w", encoding="utf-8") as handle:
            json.dump(verified, handle, indent=1)

    if os.path.isfile(target) and os.path.getsize(target) == size:
        seen = verified.get(name) or {}
        if seen.get("sha256") == digest and seen.get("mtime") == int(os.path.getmtime(target)):
            print(f"    {label}: already here, checked before")
            return "had it"
        if sha256(target, line) == digest:
            remember()
            line("")
            print(f"\r    {label}: already here, matches".ljust(100))
            return "had it"
        line("")
        raise RuntimeError(f"{target} is the right size and the wrong contents. Move or delete it and run this again.")
    if os.path.isfile(target):
        raise RuntimeError(f"{target} exists and is {os.path.getsize(target):,} bytes; {size:,} was expected. Move or delete it and run this again.")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    part = target + ".part"
    for attempt in range(1, 9):
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have > size:
            os.remove(part)
            have = 0
        if have < size:
            request = urllib.request.Request(url, headers={"User-Agent": AGENT, **({"Range": f"bytes={have}-"} if have else {})})
            try:
                with urllib.request.urlopen(request, timeout=60) as resp:
                    if have and resp.status != 206:      # the server started from the beginning again
                        have = 0
                    started, got, last = time.time(), 0, 0
                    with open(part, "ab" if have else "wb") as out:
                        while True:
                            block = resp.read(1 << 20)
                            if not block:
                                break
                            out.write(block)
                            got += len(block)
                            if time.time() - last > 1:
                                last = time.time()
                                speed = got / max(0.5, time.time() - started)
                                left = (size - have - got) / max(1, speed)
                                line(f"{label}  {(have + got) / 1e9:6.2f} of {size / 1e9:.2f} GB   {speed / 1e6:5.1f} MB/s   "
                                     f"{'%d min left' % (left / 60 + 1) if left > 90 else '%d s left' % left}")
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                line("")
                print(f"\r    {label}: the connection dropped ({str(exc)[:80]}); carrying on from where it stopped (try {attempt} of 8)")
                time.sleep(min(30, 3 * attempt))
                continue
        if os.path.getsize(part) != size:
            continue
        if sha256(part, line) != digest:
            os.replace(part, target + ".bad")
            line("")
            raise RuntimeError(f"{label}: what was downloaded does not match the recorded SHA-256. It was kept as {name}.bad and is not used. "
                               "Run this again; if it happens twice, the publisher has changed the file and this list needs updating.")
        os.replace(part, target)
        remember()
        line("")
        print(f"\r    {label}: downloaded and checked ({size / 1e9:.2f} GB)".ljust(100))
        return "downloaded"
    raise RuntimeError(f"{label}: could not be downloaded after 8 tries. Check the internet connection and run this again; it carries on where it stopped.")


def engine():
    spec = lock("engine.lock.json")
    home = os.path.join(ROOT, "engine", "llama.cpp")
    mark = os.path.join(home, "engine.json")
    try:
        with open(mark, encoding="utf-8") as handle:
            if json.load(handle).get("build") == spec["build"] and os.path.isfile(os.path.join(home, "llama-server.exe")):
                print(f"  The model engine (llama.cpp {spec['build']}) is already installed.")
                return 0
    except (OSError, ValueError):
        pass
    print(f"  The model engine: llama.cpp {spec['build']} from its GitHub releases ({sum(f['size'] for f in spec['files']) / 1e6:.0f} MB)")
    downloads = os.path.join(ROOT, "engine", "_download")
    for item in spec["files"]:
        get(item["url"], os.path.join(downloads, item["name"]), item["size"], item["sha256"], item["name"])
    if os.path.isdir(home):
        shutil.rmtree(home)
    os.makedirs(home)
    for item in spec["files"]:
        with zipfile.ZipFile(os.path.join(downloads, item["name"])) as archive:
            for member in archive.infolist():
                name = os.path.basename(member.filename)      # flat: every file beside llama-server.exe, no paths taken from the archive
                if member.is_dir() or not name:
                    continue
                with archive.open(member) as source, open(os.path.join(home, name), "wb") as out:
                    shutil.copyfileobj(source, out)
    if not os.path.isfile(os.path.join(home, "llama-server.exe")):
        raise RuntimeError("The engine was unpacked but llama-server.exe is not in it.")
    with open(mark, "w", encoding="utf-8") as handle:
        json.dump({"build": spec["build"], "installed": time.strftime("%Y-%m-%d %H:%M")}, handle)
    shutil.rmtree(downloads, ignore_errors=True)
    print(f"  Installed in {home}")
    return 0


def state(model, folder):
    """ "installed", "partly" or "no" for one model of the list."""
    have = [os.path.isfile(os.path.join(folder, model["folder"], os.path.basename(f["path"]))) and
            os.path.getsize(os.path.join(folder, model["folder"], os.path.basename(f["path"]))) == f["size"] for f in model["files"]]
    return "installed" if all(have) else "partly" if any(have) else "no"


def listing(args):
    folder = models_folder(args)
    rows = []
    spec = lock("models.lock.json")
    for model in spec["models"]:
        size = sum(f["size"] for f in model["files"])
        rows.append({"id": model["id"], "label": model["label"], "kind": model["kind"], "download_gb": round(size / 1e9, 1), "reads_images": model["reads_images"],
                     "needs_gb": model["needs_gb"] or round(size / 1e9 * 1.08 + 1.5, 1), "measured": model["needs_gb"] is not None, "note": model["note"],
                     "state": state(model, folder)})
    print(json.dumps({"folder": folder, "suggest": spec.get("suggest", []), "models": rows}))
    return 0


def get_models(args):
    folder = models_folder(args)
    if "--to" in args:
        at = args.index("--to")
        args = args[:at] + args[at + 2:]
    wanted = [a for a in args if not a.startswith("--")]
    known = {m["id"]: m for m in lock("models.lock.json")["models"]}
    unknown = [w for w in wanted if w not in known]
    if unknown or not wanted:
        print("Not in the list: " + ", ".join(unknown) if unknown else "Name at least one model.")
        print("The list: " + ", ".join(known))
        return 2
    need = sum(f["size"] for w in wanted for f in known[w]["files"] if not os.path.isfile(os.path.join(folder, known[w]["folder"], os.path.basename(f["path"]))))
    os.makedirs(folder, exist_ok=True)
    free = shutil.disk_usage(folder).free
    if need > free - (2 << 30):
        print(f"Not enough room in {folder}: {need / 1e9:.1f} GB to download, {free / 1e9:.1f} GB free. Nothing was downloaded.")
        return 3
    new = []
    for ident in wanted:
        model = known[ident]
        print(f"  {model['label']}  ({model['repo']})")
        for item in model["files"]:
            target = os.path.join(folder, model["folder"], os.path.basename(item["path"]))
            url = f"https://huggingface.co/{model['repo']}/resolve/{model['commit']}/{item['path']}"
            if get(url, target, item["size"], item["sha256"], os.path.basename(item["path"])) == "downloaded":
                new.append(target)
    if new:
        print("  Looking inside the new model files (read-only: their chat templates, and anything after the model data)")
        done = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "gguf_check.py"), folder], capture_output=True, text=True, encoding="utf-8", errors="replace")
        lines = [l for l in done.stdout.splitlines() if ".gguf" in l.lower()]
        names = {os.path.basename(path).lower() for path in new}
        bad = [l for l in lines if "PROBLEM:" in l and any(name[:60] in l.lower() for name in names)]
        if done.returncode != 0 or not lines:
            print("  The check could not be run: " + (done.stderr.strip().splitlines() or ["no output"])[-1][:200])
            return 4
        for text in bad:
            print("    " + " ".join(text.split())[:220])
        if bad:
            print("  Something unusual was found in a new model file. Read the lines above (gguf_check_report.json has the detail) before using it.")
            return 4
        print(f"    {len(new)} new file(s) looked at: nothing unusual")
    return 0


def main():
    args = sys.argv[1:]
    try:
        if args[:1] == ["engine"]:
            return engine()
        if args[:1] == ["models"]:
            return get_models(args[1:])
        if args[:1] == ["list"]:
            return listing(args[1:])
    except RuntimeError as exc:
        print("\n  STOPPED: " + str(exc))
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
