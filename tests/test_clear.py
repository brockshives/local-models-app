"""Clear: does a conversation really leave nothing behind? No model, no GPU, a few seconds. Everything happens in a
temporary folder; one small file goes to the real Recycle Bin (local-models-clear-test.txt) to prove that route works.

    python -I tests\\test_clear.py            (from the app's folder)

What is checked: the app writes down what a conversation made and where it browsed; Clear deletes exactly
that; what it is only fairly sure about goes to the Recycle Bin; files the user made are left alone; nothing with the
conversation's words in it is left anywhere, not in the old "removed" folder either.
"""
import json
import os
import shutil
import sys
import tempfile
import time

TEMP = tempfile.mkdtemp(prefix="studio-clear-")
os.environ["STUDIO_SETTINGS"] = os.path.join(TEMP, "settings.json")
os.environ["STUDIO_CONVERSATIONS"] = os.path.join(TEMP, "app", "conversations")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
import clear  # noqa: E402
import convo  # noqa: E402
import tools  # noqa: E402

FAILED = []
WORD = "ZEBRAQUARTZ"                                # stands for whatever the model said or found: must be nowhere afterwards
convo.ROOT = os.path.join(TEMP, "app", "conversations")
clear.HERE, clear.HOME = os.path.join(TEMP, "app"), os.path.join(TEMP, "home")
WATCH, PCFILES, ELSEWHERE = os.path.join(TEMP, "home", "Desktop"), os.path.join(TEMP, "home", "Documents", "work"), os.path.join(TEMP, "elsewhere")
for folder in (WATCH, PCFILES, ELSEWHERE, convo.ROOT):
    os.makedirs(folder)
tools.HOME = os.path.join(TEMP, "home")
tools._WATCHED[:] = [os.path.join(TEMP, "home"), WATCH]
FAKE = {"id": "fake", "label": "Fake", "model": "fake", "eyes": False}


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:900]}"), flush=True)
    if not ok:
        FAILED.append(label)


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


def text_of(path):
    return open(path, encoding="utf-8").read() if os.path.isfile(path) else None


def words_left():
    """Every file under the temporary folder that still holds the conversation's word."""
    hits = []
    for root, _dirs, files in os.walk(TEMP):
        for name in files:
            try:
                if WORD in open(os.path.join(root, name), encoding="utf-8", errors="replace").read():
                    hits.append(os.path.join(root, name))
            except OSError:
                pass
    return hits


def conversation(name):
    """A conversation as one looks after a model has worked: messages, a job folder, files made in several ways, browsing."""
    conv_dir = os.path.join(convo.ROOT, name)
    put(os.path.join(conv_dir, "conv.json"), json.dumps({"id": name, "title": f"about {WORD}", "items": [{"type": "user", "text": f"find {WORD}"}], "api": []}))
    put(os.path.join(conv_dir, "actions.log"), f"Open https://example.com/{WORD}\n")
    put(os.path.join(conv_dir, "job", "findings.md"), f"### 1.\n{WORD} was found\n")
    put(os.path.join(conv_dir, "job", "state.json"), json.dumps({"started": 1, "findings": 1}))
    put(os.path.join(conv_dir, "job", "downloads", "page.html"), f"<p>{WORD}</p>")
    mine = put(os.path.join(WATCH, f"mine-{name}.txt"), "the user's own file, made before the model did anything")
    existing = put(os.path.join(PCFILES, f"existing-{name}.txt"), "ORIGINAL")
    time.sleep(1.3)                                 # so that the user's own files are clearly older than the model's
    box = tools.Toolbox({"touch": "pc", "pc_chrome": False, "pc_files": True, "pc_commands": True, "pc_screen": False}, FAKE, conv_dir, {})
    made = os.path.join(PCFILES, f"made-{name}.txt")
    box.write_file(made, f"written by the model: {WORD}")
    box.write_file(existing, f"changed by the model: {WORD}")
    pdf = put(os.path.join(tools.HOME, "Downloads", "Local Models", f"report-{name}.pdf"), f"%PDF {WORD}")
    box.remember_original(pdf, False)
    by_command, folder, named = os.path.join(WATCH, f"from-command-{name}.txt"), os.path.join(WATCH, f"cmd-folder-{name}"), os.path.join(ELSEWHERE, f"named-{name}.txt")
    box.run_powershell(f"Set-Content -Path '{by_command}' -Value '{WORD}'; New-Item -ItemType Directory -Path '{folder}' | Out-Null; "
                       f"Set-Content -Path '{folder}\\inner.txt' -Value '{WORD}'; Set-Content -Path {named} -Value '{WORD}'")
    box.browser = type("B", (), {"mode": "mine"})()
    for address in (f"https://example.com/{WORD}", "https://example.com/two", f"https://example.com/{WORD}", "chrome://settings"):
        box.note_visit(address)
    box.browser = type("B", (), {"mode": "private"})()
    box.note_visit("https://private.example/x")
    old = os.path.join(convo.ROOT, "_removed", name + "-1700000000")
    put(os.path.join(old, "conv.json"), json.dumps({"title": WORD}))
    return {"dir": conv_dir, "mine": mine, "existing": existing, "made": made, "pdf": pdf, "by_command": by_command, "folder": folder, "named": named, "old": old}


def main():
    # ---- 1. what the app writes down while a model works
    c = conversation("20260101-000001")
    index = json.load(open(os.path.join(c["dir"], "changed.json"), encoding="utf-8"))
    by = {os.path.basename(e["file"]): (e.get("by"), bool(e.get("backup"))) for e in index}
    expect("1. files the app's own tools made or changed are written down as certain, with the original of a changed file kept",
           by.get("made-20260101-000001.txt") == ("tool", False) and by.get("existing-20260101-000001.txt") == ("tool", True) and by.get("report-20260101-000001.pdf") == ("tool", False), by)
    expect("1. files a command of the model's left behind are written down too, as likely: one in a watched folder, a new folder and the file in it, and one at a path the command names",
           by.get("from-command-20260101-000001.txt") == ("command", False) and by.get("cmd-folder-20260101-000001") == ("command", False) and
           by.get("inner.txt") == ("command", False) and by.get("named-20260101-000001.txt") == ("command", False), by)
    expect("1. a watched folder itself (the Desktop, the home folder) is never written down as the model's, however new it is",
           not any(os.path.normcase(e["file"]) in (os.path.normcase(WATCH), os.path.normcase(tools.HOME)) for e in index), [e["file"] for e in index])
    expect("1. a file the user made beforehand in the same folder is not taken for the model's", "mine-20260101-000001.txt" not in by, by)
    visited = json.load(open(os.path.join(c["dir"], "visited.json"), encoding="utf-8"))
    expect("1. every web address the model's browser was at is kept by browser, once each, web addresses only",
           visited == {"mine": [f"https://example.com/{WORD}", "https://example.com/two"], "private": ["https://private.example/x"]}, visited)

    # ---- 2. the list shown before anything is cleared
    plan = clear.plan(c["dir"])
    expect("2. the plan names what would go: 2 files it made, 3 its commands probably made (files only, never a folder), 1 it changed, 2 addresses in Chrome, the job's findings and downloads",
           len(plan["made"]) == 2 and sorted(os.path.basename(p) for p in plan["maybe"]) == ["from-command-20260101-000001.txt", "inner.txt", "named-20260101-000001.txt"] and
           plan["changed"] == [c["existing"]] and plan["visited"] == {"mine": 2, "private": 1} and
           plan["job"] == {"findings": 1, "downloads": 1, "report": False} and plan["size"] > 100, plan)
    expect("2. looking at the plan changes nothing", os.path.isfile(c["made"]) and os.path.isdir(c["dir"]))

    # ---- 3. Clear, with the choices as the dialog has them to begin with
    forgotten, binned, since_seen = [], [], []
    real_recycle = clear.recycle
    clear.recycle = lambda path: (binned.append(path), clear.delete(path))[1]      # the real Recycle Bin is tried once, in part 6
    done, left, used = clear.clear_conversation(c["dir"], {"made": True, "maybe": "recycle", "restore": False, "history": True}, lambda urls, since: (forgotten.extend(urls), since_seen.append(since), {'forgotten': len(urls), 'cache': True, 'downloads': 1})[2])
    expect("3. the conversation's folder is gone: messages, thinking, the list of actions, the job folder with findings and downloads", not os.path.exists(c["dir"]), os.listdir(convo.ROOT))
    expect("3. the files its tools made anywhere on the PC are deleted", not os.path.exists(c["made"]) and not os.path.exists(c["pdf"]), (os.path.exists(c["made"]), os.path.exists(c["pdf"])))
    expect("3. the files its commands probably made go to the Recycle Bin, file by file, and the folder it made, now empty, goes too",
           sorted(os.path.basename(p) for p in binned) == ["from-command-20260101-000001.txt", "inner.txt", "named-20260101-000001.txt"] and
           not os.path.exists(c["by_command"]) and not os.path.exists(c["folder"]) and not os.path.exists(c["named"]), binned)
    expect("3. the user's own file is untouched", text_of(c["mine"]) == "the user's own file, made before the model did anything")
    expect("3. its browsing in the user's Chrome is handed over to be taken out of the history: those two addresses and nothing else",
           forgotten == [f"https://example.com/{WORD}", "https://example.com/two"] and used == {"private": True, "sandbox": False}, (forgotten, used))
    expect("3. Chrome is also told since when, so that it can remove its cached copies of those sites and the files it downloaded from them, and what it did is said",
           len(since_seen) == 1 and abs(since_seen[0] - time.mktime(time.strptime("20260101-000001", "%Y%m%d-%H%M%S"))) < 1 and
           any("cached copies" in line and "1 file(s) Chrome downloaded" in line for line in done), (since_seen, done))
    expect("3. the copy that the older Remove had kept is deleted too", not os.path.exists(c["old"]))
    expect("3. a file it changed keeps its changes unless asked otherwise, and that is said", f"changed by the model" in text_of(c["existing"]) and any("keep its changes" in line for line in left), left)
    os.remove(c["existing"])                        # (the one place its words were meant to stay, by the choice above)
    expect("3. nothing with the conversation's words in it is left anywhere", words_left() == [], words_left())
    expect("3. it says in plain words what was done", any("deleted" in line for line in done) and any("Recycle Bin" in line for line in done) and any("Chrome" in line for line in done), done)

    # ---- 4. the other choices
    c = conversation("20260101-000002")
    done, left, _used = clear.clear_conversation(c["dir"], {"made": True, "maybe": "keep", "restore": True, "history": False}, lambda urls, since: (forgotten.append("NO"), 0)[1])
    expect("4. asked to, it puts a changed file back as it was", text_of(c["existing"]) == "ORIGINAL", text_of(c["existing"]))
    expect("4. told to keep the files its commands probably made, it keeps them and says so", os.path.isfile(c["by_command"]) and any("were kept" in line for line in left), left)
    expect("4. with the history choice off, Chrome is not touched", "NO" not in forgotten)
    for path in (c["by_command"], c["named"]):
        os.remove(path)
    shutil.rmtree(c["folder"])
    c = conversation("20260101-000003")
    binned.clear()
    clear.clear_conversation(c["dir"], {"maybe": "delete"}, None)
    expect("4. told to delete those for good, nothing goes to the Recycle Bin and they are gone", binned == [] and not os.path.exists(c["by_command"]) and not os.path.exists(c["folder"]))
    c = conversation("20260101-000005")
    later = put(os.path.join(c["folder"], "the-users-own.txt"), "put there by the user afterwards")
    done, left, _used = clear.clear_conversation(c["dir"], {"maybe": "delete"}, None)
    expect("4. a folder the model made is NOT swept away when the user has since put something of their own in it: the model's file goes, the folder and the user's file stay, and that is said",
           text_of(later) == "put there by the user afterwards" and not os.path.exists(os.path.join(c["folder"], "inner.txt")) and any("was kept" in line and "cmd-folder" in line for line in left), left)
    shutil.rmtree(c["folder"])
    done, left, _used = clear.clear_conversation(os.path.join(convo.ROOT, "20260101-000009"), {}, None)
    expect("4. clearing a chat that was never saved does nothing and claims nothing", done == [] and left == [], (done, left))
    c = conversation("20260101-000004")
    done, left, _used = clear.clear_conversation(c["dir"], {}, lambda urls, since: (_ for _ in ()).throw(RuntimeError("the helper in Chrome is its older version")))
    expect("4. when Chrome's history cannot be reached, the rest is still cleared and what was left is said plainly",
           not os.path.exists(c["dir"]) and any("Chrome's history still has the 2 address" in line and "older version" in line for line in left), left)

    # ---- 5. Clear everything: the app's own records
    put(os.path.join(clear.HERE, "logs", "app.log"), f"12:00 something about {WORD}\n")
    put(os.path.join(clear.HERE, "run", "rough-real-pc.json"), json.dumps({"said": WORD}))
    put(os.path.join(clear.HERE, "run", "helper-seen"), "")
    put(os.path.join(clear.HERE, "run", "discovery.json"), "{}")
    put(os.path.join(clear.HERE, "run", "runner.json"), json.dumps({"pid": 4242, "id": "disk-abc"}))      # the app's record of the model server it has running
    put(os.path.join(clear.HERE, "logs", "llama-swap.log"), "model server log\n")
    put(os.path.join(convo.ROOT, "_removed", "20250101-000000-1", "conv.json"), json.dumps({"t": WORD}))
    put(os.path.join(clear.HOME, "Downloads", "Local Models", "left.bin"), WORD)
    done = clear.clear_app()
    expect("5. the logs are emptied, saved test results deleted, earlier removed conversations deleted for good, and the app's downloads folder deleted; what the app needs to run stays",
           text_of(os.path.join(clear.HERE, "logs", "app.log")) == "" and not os.path.exists(os.path.join(clear.HERE, "run", "rough-real-pc.json")) and
           os.path.isfile(os.path.join(clear.HERE, "run", "helper-seen")) and os.path.isfile(os.path.join(clear.HERE, "run", "discovery.json")) and
           not os.path.exists(os.path.join(convo.ROOT, "_removed")) and not os.path.exists(os.path.join(clear.HOME, "Downloads", "Local Models")), done)
    # 2026-12-21: Clear everything deleted this record, and the model it described stayed on the graphics card (12 GB),
    # shown as "Loaded: nothing", with Unload unable to reach it.
    expect("5. the app's record of the model server it has running is NOT deleted, so the model can still be unloaded; the model server's log is emptied like the others",
           json.load(open(os.path.join(clear.HERE, "run", "runner.json")))["pid"] == 4242 and text_of(os.path.join(clear.HERE, "logs", "llama-swap.log")) == "")
    for name in os.listdir(PCFILES) + os.listdir(WATCH):      # what parts 3 and 4 left on purpose
        for folder in (PCFILES, WATCH):
            if os.path.isfile(os.path.join(folder, name)) and not name.startswith("mine-"):
                os.remove(os.path.join(folder, name))
    expect("5. after all of it, the conversation's word is in no file at all", words_left() == [], words_left())

    # ---- 6. the real Recycle Bin, once
    clear.recycle = real_recycle
    victim = put(os.path.join(TEMP, "local-models-clear-test.txt"), "a test file from tests\\test_clear.py; safe to delete")
    expect("6. a file really does leave its folder for the Recycle Bin", clear.recycle(victim) and not os.path.exists(victim))

    shutil.rmtree(TEMP, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
