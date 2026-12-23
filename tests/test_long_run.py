"""Can one request run for a very long time? The engine with a scripted stand-in for the model (no GPU, a few seconds).

    python -I tests\\test_long_run.py        (from the app's folder)


What a long job needs, each checked here: no pause after a fixed number of actions; the model's memory stays inside its
window by folding old steps into a log (the task itself is never dropped, and every tool result still has its call);
the window's list of actions stays short, with the full list in a file; a job asked to run "for N hours" is kept going
until then; a dropped connection to the model is retried; and a wait tool exists so "check every 10 minutes" works.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
import agent  # noqa: E402
import convo  # noqa: E402
import models  # noqa: E402
import tools  # noqa: E402

FAILED = []
TEMP = tempfile.mkdtemp(prefix="studio-long-")
convo.ROOT = os.path.join(TEMP, "conversations")
FOLDER = os.path.join(TEMP, "work")
os.makedirs(FOLDER)
for n in range(3):
    with open(os.path.join(FOLDER, f"notes{n}.txt"), "w", encoding="utf-8") as handle:
        handle.write(f"file {n}\n" + ("lorem ipsum dolor sit amet " * 110))
FAKE = {"id": "fake", "label": "Fake", "model": "fake", "base": "http://127.0.0.1:1/v1", "provider": "x", "context": 8192, "eyes": False}
models.find = lambda _id: FAKE
models.prepare = lambda *a, **k: None
models.loaded = lambda: [{"id": "fake", "state": "ready"}]
models.fast_params = lambda model: {}
SETTINGS = {"model": "fake", "thinking": "on", "touch": "chat", "ask": False, "chat_folder": FOLDER, "chat_folder_write": False, "instructions": ""}


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:700]}"), flush=True)
    if not ok:
        FAILED.append(label)


class Script:
    """Stands in for agent.chat: plays a list of moves and checks every request it is sent."""

    def __init__(self, moves):
        self.moves, self.calls, self.biggest, self.broken, self.saw_log, self.saw_keep, self.tools = moves, 0, 0, [], False, 0, set()

    def __call__(self, base, body, run, on_delta):
        self.calls += 1
        messages = body["messages"]
        self.tools = {spec["function"]["name"] for spec in body.get("tools", [])}
        self.biggest = max(self.biggest, len(json.dumps(messages)))
        known = set()
        for message in messages:
            for call in message.get("tool_calls") or []:
                known.add(call["id"])
            if message["role"] == "tool" and message["tool_call_id"] not in known:
                self.broken.append(f"request {self.calls}: a tool result without its call")
        if len(messages) < 2 or messages[1]["role"] != "user" or "THE TASK" not in str(messages[1]["content"]):
            self.broken.append(f"request {self.calls}: the task is no longer the first thing said")
        text = json.dumps(messages)
        self.saw_log = self.saw_log or "log of this job" in text
        self.saw_keep += "asked you to keep working" in str(messages[-1].get("content"))
        move = self.moves(self.calls, messages)
        if isinstance(move, Exception):
            raise move
        time.sleep(0.002)
        message = {"role": "assistant", "content": move.get("say", "")}
        if move.get("tool"):
            message["tool_calls"] = [{"id": f"c{self.calls}", "type": "function", "function": {"name": move["tool"], "arguments": json.dumps(move["args"])}}]
        return message, {"usage": {"completion_tokens": 5, "total_tokens": 100}, "finish": "stop", "reasoning": "", "timings": {}, "seconds": 0.01}


def go(text, moves, settings=None):
    conv = convo.Conv()
    conv.add({"type": "user", "text": text, "images": []})
    conv.api.append({"role": "user", "content": text, "images": []})
    script = Script(moves)
    agent.chat = script
    run = agent.Run()
    started = time.time()
    worker = threading.Thread(target=agent.reply, args=(conv, dict(SETTINGS, **(settings or {})), {}, run), daemon=True)
    worker.start()
    worker.join(120)
    item = [i for i in conv.items if i["type"] == "assistant"][-1]
    return conv, item, script, time.time() - started


def main():
    read = lambda n: {"tool": "read_file", "args": {"path": os.path.join(FOLDER, f"notes{n % 3}.txt")}, "say": f"Reading file {n % 3} (step {n})."}

    # ---- 1. three hundred actions in one reply
    agent.FOLD_AT, agent.FOLD_KEEP = 80, 40
    conv, item, script, secs = go("THE TASK: read these files over and over.", lambda n, _m: read(n) if n <= 300 else {"say": "All done."})
    notes = [p["text"] for p in item["parts"] if p["k"] == "note"]
    expect(f"1. 300 actions in one reply run to the end with no pause ({secs:.1f} s)", item["status"] == "done" and item["steps"] == 300 and not any("Paused" in n for n in notes),
           (item["status"], item["steps"], notes, item.get("error")))
    limit = int(FAKE["context"] * 3.0 * 0.6)
    expect(f"1. what is sent to the model stays inside its window all the way (largest request {script.biggest:,} characters, room for {limit:,} plus the prompt)",
           script.biggest < limit + 12000, script.biggest)
    expect("1. the task is never dropped and every tool result still has its call", script.broken == [], script.broken[:4])
    expect("1. the dropped steps are replaced by a log the model can read", script.saw_log)
    ids = [p["id"] for p in item["parts"]]
    log = os.path.join(conv.dir, "actions.log")
    logged = open(log, encoding="utf-8").read().count("read_file") + open(log, encoding="utf-8").read().count("Read ") if os.path.isfile(log) else 0
    expect(f"1. the window keeps a short list ({len(item['parts'])} parts) and the rest is in actions.log", len(item["parts"]) <= 90 and logged >= 150 and len(ids) == len(set(ids)),
           (len(item["parts"]), logged, len(ids) - len(set(ids))))
    conv.save()
    size = os.path.getsize(os.path.join(conv.dir, "conv.json"))
    expect(f"1. the saved conversation stays small ({size // 1024} KB)", size < 600_000, size)

    # ---- 2. "for N hours": parsed from his words, and the job is kept going until then
    wanted = {"work on this for 50 hours": 180000, "keep going for 3 days": 259200, "run it for an hour": 3600, "monitor the page for 90 minutes": 5400,
              "keep it going for the next 2 hours please": 7200, "find flights for 3 days in Rome": 0, "what happened in the last 50 hours?": 0, "say hey to him": 0}
    got = {text: (tools.asked_duration(text) if hasattr(tools, "asked_duration") else None) for text in wanted}
    expect("2. how long he asked for is read from his words, and ordinary sentences are not mistaken for it", got == wanted, {k: v for k, v in got.items() if v != wanted[k]})
    conv, item, script, secs = go("THE TASK: keep working on these files for 3 seconds.", lambda n, _m: read(n) if n % 2 else {"say": "That is everything."})
    expect(f"2. asked to work for 3 seconds, it is sent back to work each time it stops, until the time is up ({secs:.1f} s, {script.saw_keep} times)",
           3.0 <= secs < 20 and script.saw_keep >= 2 and item["status"] == "done", (secs, script.saw_keep, item["status"], item.get("error")))
    conv, item, script, secs = go("THE TASK: keep working on these files for 60 seconds.", lambda n, _m: {"say": "Nothing left to do."})
    expect(f"2. a model with truly nothing left to do is not spun for the whole time ({secs:.1f} s, {script.calls} requests)", secs < 10 and script.calls <= 4, (secs, script.calls))

    # ---- 3. a dropped connection does not end the job
    agent.RETRY_WAITS = (0.05, 0.05, 0.05)
    conv, item, script, secs = go("THE TASK: read a file.", lambda n, _m: agent.ModelError("The model server did not answer (test).") if n in (2, 3) else read(n) if n < 6 else {"say": "Done."})
    expect("3. two dropped connections in a row are retried and the job finishes", item["status"] == "done" and item["steps"] >= 3, (item["status"], item["steps"], item.get("error")))
    conv, item, script, secs = go("THE TASK: read a file.", lambda n, _m: agent.ModelError("The model server did not answer (test)."))
    expect("3. a model server that stays down ends the reply with the error, not a hang", item["status"] == "error" and script.calls <= 5, (item["status"], script.calls))

    # ---- 4. waiting
    conv, item, script, secs = go("THE TASK: check the file, wait, check again.",
                                  lambda n, _m: [read(0), {"tool": "wait", "args": {"seconds": 1}}, read(0), {"tool": "wait", "args": {"seconds": 1}}, read(0), {"say": "Checked three times."}][min(n - 1, 5)])
    expect(f"4. there is a wait tool, it really waits, and checking the same thing again after a wait is not treated as being stuck ({secs:.1f} s)",
           "wait" in script.tools and secs >= 2.0 and item["status"] == "done" and item["steps"] == 5 and not any("same request" in p.get("text", "") for p in item["parts"]),
           (sorted(script.tools), secs, item["status"], item["steps"]))

    # ---- 5. days long: nothing but Stop, the time running out or a truly stuck model ends it
    conv, item, script, secs = go("THE TASK: read the files.",
                                  lambda n, _m: read(0) if n <= 7 else read(n) if n <= 12 else {"say": ""} if n in (13, 20) else read(n) if n <= 25 else {"say": "Finished."})
    notes = [p["text"] for p in item["parts"] if p["k"] == "note"]
    expect("5. seven identical requests in a row get a firm push, not the end of the job; and two blank answers far apart do not end it either",
           item["status"] == "done" and item["steps"] >= 23 and notes == [], (item["status"], item["steps"], notes))
    conv, item, script, secs = go("THE TASK: read the files.", lambda n, _m: read(0))
    notes = [p["text"] for p in item["parts"] if p["k"] == "note"]
    expect(f"5. a model that only ever repeats itself is still stopped ({item['steps']} actions)", item["status"] == "done" and item["steps"] <= 20 and any("same request" in n for n in notes),
           (item["status"], item["steps"], notes))

    # ---- 6. the app closing in the middle of a timed job (a restart, a crash, a power cut): it carries on when the app is back
    conv, item, script, secs = go("THE TASK: keep working on these files for 2 seconds.", lambda n, _m: read(n) if n % 2 else {"say": "That is everything."})
    expect("6. a timed job records when it is due to end", item.get("deadline", 0) > 0 and item.get("duration") == 2, (item.get("deadline"), item.get("duration")))
    with conv.lock:                                   # make it look as it does on disk when the app is killed mid-job
        item["status"], item["deadline"], item["duration"] = "working", time.time() + 3, 7200
        conv.api.append({"role": "assistant", "content": "", "tool_calls": [{"id": "dangling", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]})
    conv.save()
    back = convo.Conv.load(conv.id)
    agent.RESUME_MIN_S = 0
    point = agent.resume_point(back) if hasattr(agent, "resume_point") else None
    expect("6. after a restart the cut-off job is found, with the time it still has", bool(point) and 0 < point[0] - time.time() <= 3 and point[1] == 7200, point)
    script = Script(lambda n, _m: read(n) if n % 2 else {"say": "That is everything."})
    agent.chat = script
    run = agent.Run()
    run.resume = point
    started = time.time()
    worker = threading.Thread(target=agent.reply, args=(back, dict(SETTINGS), {}, run), daemon=True)
    worker.start()
    worker.join(60)
    last = [i for i in back.items if i["type"] == "assistant"][-1]
    expect(f"6. it carries on until the original end time, not a fresh 2 hours, and what it sends the model is well formed ({time.time() - started:.1f} s)",
           last["status"] == "done" and 2.0 <= time.time() - started < 15 and script.broken == [] and script.saw_keep >= 1, (last["status"], time.time() - started, script.broken[:3], last.get("error")))
    stopped = convo.Conv.load(conv.id)
    with stopped.lock:
        mine = [i for i in stopped.items if i["type"] == "assistant"][-1]
        mine["status"], mine["deadline"] = "stopped", time.time() + 3000
        mine.pop("interrupted", None)
    expect("6. a job he stopped himself is not started again", (agent.resume_point(stopped) if hasattr(agent, "resume_point") else "missing") is None)

    shutil.rmtree(TEMP, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
