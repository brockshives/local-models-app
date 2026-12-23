"""Give each model on this PC the largest working memory that really fits its graphics card.

    python setup\\tune_memory.py                 measure every model file the app starts itself, and save the result
    python setup\\tune_memory.py <words>         only the models whose name or file contains one of these words
    python setup\\tune_memory.py show            what is set now
    python setup\\tune_memory.py prove [<words>] fill a model's working memory with text, hide one fact near the start, ask for it back
    python setup\\tune_memory.py reset           back to the general setting for every model

Why: a model file is started with 32,768 tokens of working memory until it has been measured. That is safe on any card
and small for a long job: the conversation is folded into a summary every time it fills. Most models were trained for
far more, and a card with room to spare can hold it.

What "fits" means here, and how it is measured, for each model:
  1. the model is loaded at 32,768 tokens and asked to write a paragraph: that is its normal speed
  2. it is loaded again at larger sizes, the largest first (262,144, 196,608, 131,072, 98,304, 65,536, 49,152), never
     more than the model was trained for
  3. the first size at which it still writes at 75% of its normal speed or better, and leaves at least 1 GB of
     graphics memory free, is the one saved. A size that does not fit pushes part of the model into ordinary memory and
     it becomes several times slower, which is what the speed check catches
The result goes to memory.json in the app's folder: one line per model file, with the size chosen, the graphics memory
it takes and the speeds seen. The app reads that file each time it starts a model; nothing else needs restarting.
To set a size by hand, edit "context" in that file (or delete the line to go back to 32,768).

It needs the graphics card to itself, so it will not start while a model is loaded or a reply is running, and it
unloads its own model when it ends. A few minutes per model.
"""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import models  # noqa: E402
import sysinfo  # noqa: E402

SIZES = [262144, 196608, 131072, 98304, 65536, 49152]
KEEP_SPEED = 0.75                                 # of the speed at the general setting
KEEP_FREE_GB = 1.0
ASK = "Write a paragraph of about 150 words on how rivers shape the land."


def gpu():
    return sysinfo.snapshot().get("gpu") or {}


def card_free():
    """None when the card is free for this; otherwise why not."""
    try:
        import gpu_guard
        reasons = gpu_guard.busy(None)
    except Exception:
        reasons = []
        if models.port_listening(models.P["runner_port"]):
            reasons.append("a model is loaded")
    return "; ".join(reasons) if reasons else None


def server(path, body=None, timeout=900):
    request = urllib.request.Request(f"http://127.0.0.1:{models.P['runner_port']}{path}", data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.load(resp)


def load(model, context):
    """Start the model at this size. Returns (seconds to load, tokens it really has) or raises RuntimeError."""
    models.free_gpu()
    time.sleep(1.5)
    started = time.time()
    with models.LOCK:
        models.start_runner(model, lambda text: None, lambda: False, context=context)
    real = 0
    try:
        real = int((server("/props", timeout=30).get("default_generation_settings") or {}).get("n_ctx") or 0)
    except Exception:
        pass
    return time.time() - started, real or context


def speed():
    """Tokens a second while writing, best of two short runs."""
    best = 0.0
    for _ in range(2):
        out = server("/v1/chat/completions", {"model": "found", "messages": [{"role": "user", "content": ASK}], "max_tokens": 220, "temperature": 0.7})
        best = max(best, float((out.get("timings") or {}).get("predicted_per_second") or 0))
    return best


def measure(model, base_used, total):
    native = int(model.get("context") or 0)
    name = os.path.basename(model["path"])
    print(f"\n{model['label']}   (trained for {native:,} tokens)" if native else f"\n{model['label']}", flush=True)
    try:
        secs, real = load(model, models.GENERAL_CONTEXT if not native else min(native, models.GENERAL_CONTEXT))
        normal = speed()
        used = gpu().get("used_gb", 0) - base_used
    except Exception as exc:
        print(f"    could not be started: {str(exc)[:200]}")
        return None
    print(f"    {real:>7,} tokens: {normal:6.1f} tokens a second, {used:4.1f} GB of graphics memory   (the general setting)", flush=True)
    result = {"context": real, "needs_gb": round(used, 1), "tokens_per_s": round(normal, 1), "general_tokens_per_s": round(normal, 1), "trained_for": native,
              "when": time.strftime("%Y-%m-%d %H:%M"), "card_gb": round(total, 1), "tried": []}
    sizes = sorted({s for s in SIZES if not native or s <= native} | ({native} if native and SIZES[-1] < native < SIZES[0] else set()), reverse=True)
    for size in sizes:
        if size <= real:
            break
        try:
            secs, got = load(model, size)
            now = speed()
            took = gpu().get("used_gb", 0) - base_used
            free = total - gpu().get("used_gb", 0)
        except Exception as exc:
            print(f"    {size:>7,} tokens: would not start ({str(exc).splitlines()[0][:90]})", flush=True)
            result["tried"].append({"context": size, "fits": False, "why": "would not start"})
            continue
        fits = now >= normal * KEEP_SPEED and free >= KEEP_FREE_GB and got >= size * 0.98
        why = "" if fits else ("it came up with less memory than asked" if got < size * 0.98 else f"only {free:.1f} GB left free" if now >= normal * KEEP_SPEED else
                               f"{100 * now / max(normal, 0.1):.0f}% of its normal speed: part of it no longer fits on the card")
        print(f"    {size:>7,} tokens: {now:6.1f} tokens a second, {took:4.1f} GB of graphics memory   {'FITS' if fits else 'does not fit: ' + why}", flush=True)
        result["tried"].append({"context": size, "fits": fits, "tokens_per_s": round(now, 1), "needs_gb": round(took, 1), **({"why": why} if why else {})})
        if fits:
            result.update(context=got, needs_gb=round(took, 1), tokens_per_s=round(now, 1))
            break
    print(f"    chosen: {result['context']:,} tokens" + ("" if result["context"] > models.GENERAL_CONTEXT else "  (nothing larger fits this card)"), flush=True)
    return name, result


def save(found):
    data = models.read_json(models.MEMORY_FILE) or {}
    if not isinstance(data, dict):
        data = {}
    data["about"] = ("Working memory per model file on this PC, measured by setup\\tune_memory.py. 'context' is the number of tokens the app starts that file "
                     "with (delete a line to go back to 32768; edit it to set a size by hand; the app never uses more than the model was trained for).")
    data.setdefault("models", {}).update(found)
    models.write_json(models.MEMORY_FILE, data)


def wanted(words):
    listed = sorted((m for m in models.refresh(force=True) if m.get("provider") == "disk"), key=lambda m: m.get("size_gb") or 0)
    if not words:
        return listed
    return [m for m in listed if any(w.lower() in (m["label"] + " " + os.path.basename(m["path"])).lower() for w in words)]


def show():
    memory = models.tuned_memory()
    for model in wanted([]):
        entry = memory.get(os.path.basename(model["path"]))
        now = models.run_context(model, memory)
        print(f"  {model['label'][:50]:<50} {now:>7,} tokens" + (f"   measured {entry.get('when', '')}: {entry.get('needs_gb')} GB, {entry.get('tokens_per_s')} tokens a second" if entry else
                                                             "   general setting, not measured"))
    return 0


def prove(words):
    """Fill most of a model's working memory, hide one fact near the start, and ask for it back."""
    failed = 0
    for model in wanted(words)[: (None if words else 1)]:
        size = models.run_context(model)
        print(f"\n{model['label']}: {size:,} tokens of working memory", flush=True)
        try:
            load(model, size)
        except Exception as exc:
            print(f"    could not be started: {str(exc)[:200]}")
            failed += 1
            continue
        secret = "The code for the storage room is 7-4-1-9-2."
        line = "Shipment {n}: forty crates of spare parts were logged at the north gate and moved to bay {b} before noon.\n"
        per_line = len(server("/tokenize", {"content": line.format(n=123456, b=17)}).get("tokens", [])) or 24
        target = int(size * 0.80)
        lines = [line.format(n=100000 + i, b=i % 40) for i in range(target // per_line)]
        lines.insert(max(1, len(lines) // 20), secret + "\n")
        text = "Here is a long log. Read all of it.\n\n" + "".join(lines) + "\nQuestion: what is the code for the storage room? Answer with the code only."
        real = len(server("/tokenize", {"content": text}).get("tokens", []))
        started = time.time()
        try:
            out = server("/v1/chat/completions", {"model": "found", "messages": [{"role": "user", "content": text}], "max_tokens": 400, "temperature": 0}, timeout=3600)
        except Exception as exc:
            print(f"    FAILED: the model server refused {real:,} tokens: {str(exc)[:160]}")
            failed += 1
            continue
        said = (out["choices"][0]["message"].get("content") or "").strip()
        ok = "7-4-1-9-2" in said or "74192" in said.replace(" ", "").replace("-", "")
        failed += not ok
        print(f"    {'ok  ' if ok else 'FAIL'} given {real:,} tokens ({100 * real // size}% of its memory) with one fact near the start, it answered \"{said[-60:]}\" "
              f"({time.time() - started:.0f} s to read and answer)", flush=True)
    print(models.free_gpu())
    return 1 if failed else 0


def main():
    args = sys.argv[1:]
    if args[:1] == ["show"]:
        return show()
    if args[:1] == ["reset"]:
        try:
            os.remove(models.MEMORY_FILE)
        except OSError:
            pass
        print("Every model is back on the general setting (32,768 tokens).")
        return 0
    busy = card_free()
    if busy:
        print("NOT STARTED, the graphics card is in use: " + busy + "\nUnload the model (Unload in the app's side panel), wait for any reply to finish, and run this again.")
        return 3
    if args[:1] == ["prove"]:
        return prove(args[1:])
    todo = wanted(args)
    if not todo:
        print("No model file matches. The app's own models are the .gguf files in: " + ", ".join(models.P["model_folders"]))
        return 2
    models.free_gpu()
    time.sleep(2)
    start = gpu()
    total, base_used = start.get("total_gb", 0), start.get("used_gb", 0)
    if not total:
        print("The graphics card gave no numbers (nvidia-smi), so nothing can be measured.")
        return 2
    print(f"Graphics card: {total:.1f} GB, {base_used:.1f} GB in use by other things. {len(todo)} model(s) to measure.")
    found = {}
    try:
        for model in todo:
            got = measure(model, base_used, total)
            if got:
                found[got[0]] = got[1]
                save({got[0]: got[1]})          # saved as it goes: stopping half way keeps what was measured
    finally:
        print("\n" + models.free_gpu())
    bigger = sum(1 for entry in found.values() if entry["context"] > models.GENERAL_CONTEXT)
    print(f"\n{len(found)} model(s) measured, {bigger} now have more working memory. Saved in {models.MEMORY_FILE}")
    print("The app uses the new sizes the next time it starts each model.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
