"""Local Models: one chat window for every model on this PC.   http://127.0.0.1:9595   (started by the
Desktop shortcut "AI Models"; runs in the background with no window of its own)

The page (app.html) asks this server for the state a few times a second and posts what the user does. The
server keeps the conversation, runs the chat engine (agent.py) in a thread, and holds the two browsers the
model may be given. It can only be driven by its own page: every request needs the pass token baked into the
page at launch, and requests whose Host or Origin is not this address are refused.
"""
import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                      # -I mode drops the script folder

import agent      # noqa: E402
import browser    # noqa: E402
import clear      # noqa: E402
import convo      # noqa: E402
import desktop    # noqa: E402
import job as jobs  # noqa: E402
import models     # noqa: E402
import sandbox    # noqa: E402
import sysinfo    # noqa: E402
import tools      # noqa: E402

PORT = int(os.environ.get("STUDIO_PORT", "9595"))
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
TOKEN = os.environ.get("STUDIO_TOKEN") or secrets.token_urlsafe(24)
SETTINGS_FILE = os.environ.get("STUDIO_SETTINGS") or os.path.join(HERE, "settings.json")
IDLE_EXIT_S = 20 * 60
SANDBOX_AWAY_S = float(os.environ.get("STUDIO_SANDBOX_AWAY_S", "300"))
# A test's copy of the app that asks no model anything shares the one graphics card with the real app. With this set it
# never unloads or stops a model: not on Clear, not when it quits, not when it sits idle. (2026-12-21: such a copy's
# Clear unloaded the model another test was using; it would have done the same to one the user was chatting with.)
HANDS_OFF_MODELS = bool(os.environ.get("STUDIO_HANDS_OFF_MODELS"))
DEFAULTS = {"model": "", "thinking": "on", "touch": "chat", "ask": True, "pc_chrome": True, "pc_commands": True,
            "pc_files": True, "pc_screen": True, "chat_folder": "", "chat_folder_write": False, "instructions": "",
            "scan_folders": [], "ask_risky": True, "allow_purchases": False, "pc_desktop": False,
            # what it is allowed to do at all (off = refused outright, the way buying is)
            "may_signin": True, "may_send": True, "may_email": True, "may_download": True, "may_delete": True, "may_install": True,
            "may_system": True,
            # "Pass human checks". Off: at a "verify you are human" page the app stops, hands the check to the user and refuses a
            # model's own attempt to click through. On: the app steps aside. Like buying, it is not part of God mode.
            "may_human": False,
            # My real PC with its browsing in the private browser instead of his own Chrome (his files and programs, none of his logins)
            "pc_private": False,
            # Plain model: the app's guidance is left out of what a model is told, so it behaves as it would outside this app
            "plain": False,
            # Persistent mode: hours to run (0 = until the job is done), the supervisor, how often it looks in, and whether
            # the app starts by itself after Windows restarts while such a job is running
            "persistent": False, "persist_hours": 0, "persist_supervisor": True, "persist_check_min": 20, "persist_autostart": True,
            "god_before": None}      # what the switches were before God mode was switched on, to put back when it goes off
ABILITIES = ("pc_chrome", "pc_commands", "pc_files", "pc_desktop", "pc_screen")
# God mode: everything on, nothing asked (buying is not part of it). It applies where the model works: My real PC, or the
# Sandbox computer when that is the choice ("so i can god mode and sandbox it"). From the other choices it moves to My real PC.
GOD = {"ask": False, "ask_risky": False, **{key: True for key in ABILITIES + tuple(tools.SWITCHES)}}
GOD_PLACES = ("pc", "sandbox")
HELPER_KEY = secrets.token_urlsafe(24)      # replaced at start by the key in chrome-helper\config.js
LOCK = threading.RLock()
S = {"settings": dict(DEFAULTS), "conv": None, "run": None, "sys": None, "loaded": [], "swarm": False, "models": [],
     "notes": [], "last_poll": time.time(), "chrome": {"busy": False, "step": None, "ok": False, "message": ""},
     "history": [], "history_at": 0, "toast": None}
BROWSERS = {"mine": browser.Browser("mine"), "private": browser.Browser("private", headless=bool(os.environ.get("STUDIO_HEADLESS"))),
            "desktop": desktop.Desktop(),
            # the Sandbox computer: a Linux system of its own (sandbox.py), and the browser that runs inside it
            "box": sandbox.BOX, "sandbox": browser.Browser("sandbox", box=sandbox.BOX)}
SANDBOX_SEEN = {"at": 0.0, "state": {"exists": False, "clean": False, "browser": False, "files": sandbox.FILES}}


def sandbox_state(fresh=False):
    """Whether the sandbox computer exists, has a clean copy to go back to, and has its browser running. Asking WSL costs
    a process each time, so the answer is kept for a few seconds."""
    if fresh or time.time() - SANDBOX_SEEN["at"] > 8:
        try:
            SANDBOX_SEEN.update(at=time.time(), state=sandbox.BOX.status())
        except Exception as exc:
            log(f"sandbox state: {exc!r}")
    return SANDBOX_SEEN["state"]


def log(text):
    print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)


def show_in_folder(path):
    if not os.environ.get("STUDIO_NO_EXPLORER"):      # tests do not pop File Explorer windows on the desktop
        subprocess.Popen(["explorer", "/select,", path])


# ----------------------------------------------------------------------------- settings

def load_settings():
    saved = models.read_json(SETTINGS_FILE)
    if isinstance(saved, dict):
        S["settings"].update({k: v for k, v in saved.items() if k in DEFAULTS})
        return
    # First start: carry over what was chosen in the old launcher window, if it is there.
    old = models.read_json(os.path.join(HERE, "run", "old-launcher-state.json"))
    if isinstance(old, dict):
        if isinstance(old.get("model"), str):
            S["settings"]["model"] = old["model"]
        S["settings"]["thinking"] = "fast" if old.get("thinking") == "fast" else "on"
        S["settings"]["ask"] = old.get("approvals") != "auto"
        S["settings"]["touch"] = {"realpc": "pc", "sandbox": "private"}.get(old.get("control"), "chat")
    save_settings()


def save_settings():
    models.write_json(SETTINGS_FILE, S["settings"])


def change_settings(patch):
    kinds = {"model": str, "thinking": str, "touch": str, "ask": bool, "pc_chrome": bool, "pc_commands": bool, "pc_files": bool,
             "pc_screen": bool, "chat_folder": str, "chat_folder_write": bool, "instructions": str, "ask_risky": bool, "allow_purchases": bool, "pc_desktop": bool,
             "persistent": bool, "persist_supervisor": bool, "persist_autostart": bool, "persist_hours": (int, float), "persist_check_min": (int, float),
             "may_human": bool, "pc_private": bool, "plain": bool,
             **{key: bool for key in tools.SWITCHES}}
    for key, value in patch.items():
        if key not in kinds or not isinstance(value, kinds[key]) or (kinds[key] != bool and isinstance(value, bool)):
            return f"unknown setting {key}"
        if key == "persist_hours" and not 0 <= value <= 24 * 60:
            return "persist_hours must be between 0 and 1440"
        if key == "persist_check_min" and not 0 < value <= 24 * 60:
            return "persist_check_min must be more than 0"
        if key == "thinking" and value not in ("on", "fast"):
            return "thinking must be on or fast"
        if key == "touch" and value not in ("chat", "private", "pc", "sandbox"):
            return "touch must be chat, private, pc or sandbox"
        if key == "touch" and value == "sandbox" and not sandbox_state()["exists"]:
            return "The sandbox computer is not set up on this PC yet (Add the Sandbox.cmd in the app's folder makes it)."
        if key == "model" and not models.find(value):
            return "no such model"
        if key == "chat_folder" and value and not os.path.isdir(value):
            return "that folder does not exist"
        if key == "instructions":
            value = value[:4000]
        S["settings"][key] = value
    save_settings()
    return None


def god_mode(on):
    """One switch: My real PC with every ability on, every "allowed to do" switch on and nothing asked. Buying is not
    part of it and keeps its own switch. Switching it off puts the switches back the way they were before."""
    s = S["settings"]
    if on:
        if not is_god(s):
            s["god_before"] = {key: s.get(key, DEFAULTS[key]) for key in list(GOD) + ["touch"]}
        s.update(GOD)
        if s.get("touch") not in GOD_PLACES:
            s["touch"] = "pc"
    else:
        before = s.get("god_before")
        s.update({key: value for key, value in before.items() if key in GOD or key == "touch"} if isinstance(before, dict) else {"ask_risky": True})
        if is_god(s):                             # what was there before was God mode too: off must still mean off
            s["ask_risky"] = True
        s["god_before"] = None
    save_settings()


def is_god(s):
    return s.get("touch") in GOD_PLACES and all(s.get(key, DEFAULTS[key]) == value for key, value in GOD.items())


# ----------------------------------------------------------------------------- starting again after Windows restarts

RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "LocalModelsPersistentJob"
REAL_INSTALL = not os.environ.get("STUDIO_SETTINGS")      # a copy started with its own settings file (the tests) leaves Windows alone


def autostart(on):
    """While a persistent job is running, Windows starts this app again when the user signs in (after an update restarted
    the PC, say), and the app carries the job on. The entry is removed as soon as the job ends or is stopped."""
    if not REAL_INSTALL:
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if on:
                pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{pythonw if os.path.isfile(pythonw) else sys.executable}" "{os.path.join(HERE, "Local Models.pyw")}"')
            else:
                try:
                    winreg.DeleteValue(key, RUN_NAME)
                except FileNotFoundError:
                    pass
    except Exception as exc:
        log(f"autostart({on}): {exc!r}")


# ----------------------------------------------------------------------------- background sampling

def sandbox_tidy():
    """The sandbox's browser is not left running, pages and all, once the user has moved on to another choice: five
    minutes after it was first seen running with no reply going and Sandbox computer not chosen, it is closed and the
    sandbox can sleep. (Counted from when it was first seen unused, so one a test has just started is left alone.)
    Returns True when it closed it."""
    if S["run"] or S["settings"].get("touch") == "sandbox" or S.get("sandbox_busy") or not SANDBOX_SEEN["state"].get("browser"):
        S["sandbox_away"] = 0
        return False
    if not S.get("sandbox_away"):
        S["sandbox_away"] = time.time()
        return False
    if time.time() - S["sandbox_away"] <= SANDBOX_AWAY_S:
        return False
    log("the Sandbox computer is no longer chosen: closing its browser")
    S["sandbox_away"] = 0
    BROWSERS["sandbox"].close(quit_browser=True)
    sandbox_state(fresh=True)
    return True


SLOW_LOOK = {"at": 0.0, "busy": False}


def slow_look():
    """Look for new model files and at the sandbox. In a thread of its own: the look for models waits for the lock a
    model load holds for as long as the load takes, and the live numbers must not wait with it (2026-12-21: the side
    panel said "Loaded: qwen4" ten seconds after another model had taken its place)."""
    try:
        rescan()
        sandbox_state(fresh=True)
    except Exception as exc:
        log(f"slow look: {exc!r}")
    finally:
        SLOW_LOOK.update(at=time.time(), busy=False)


def sampler():
    while True:
        try:
            snap = sysinfo.snapshot()
            now_loaded = models.loaded()
            swarm = models.swarm_running()
            with LOCK:
                S["sys"], S["loaded"], S["swarm"] = snap, now_loaded, swarm
            if not SLOW_LOOK["busy"] and time.time() - SLOW_LOOK["at"] > 45:
                SLOW_LOOK["busy"] = True
                threading.Thread(target=slow_look, daemon=True).start()
            if time.time() - S["last_poll"] > IDLE_EXIT_S and not S["run"] and not S.get("idle_tidied"):
                # No window for 20 minutes: give back what costs something (the private browser, a model file this
                # app started), but keep running and keep the link to the user's Chrome. Chrome asks the user to
                # allow every NEW connection, so dropping it would mean another "Allow?" the next time.
                log("no window has been open for 20 minutes: closing the private browser and any model this app started")
                S["idle_tidied"] = True
                try:
                    BROWSERS["private"].close(quit_browser=True)
                    BROWSERS["sandbox"].close(quit_browser=True)      # lets the sandbox computer go to sleep
                    if not HANDS_OFF_MODELS:
                        models.stop_runner()
                except Exception as exc:
                    log(f"idle tidy: {exc!r}")
            elif time.time() - S["last_poll"] < 30:
                S["idle_tidied"] = False
            sandbox_tidy()
        except Exception as exc:
            log(f"sampler: {exc!r}")
        time.sleep(1.5)


def rescan():
    found = models.refresh(S["settings"].get("scan_folders", []), force=True)
    with LOCK:
        S["models"], S["notes"] = found, list(models.CACHE.get("notes", []))
    return found


def shutdown():
    try:
        BROWSERS["private"].close(quit_browser=True)
    except Exception:
        pass
    try:
        BROWSERS["mine"].close()
    except Exception:
        pass
    try:
        BROWSERS["sandbox"].close(quit_browser=True)
    except Exception:
        pass
    try:
        if not HANDS_OFF_MODELS:
            models.stop_runner()
    except Exception:
        pass
    voice_stop()
    os._exit(0)


# ----------------------------------------------------------------------------- offline voice (shared with the Agent Swarm's install)

VOICE = {"proc": None, "token": secrets.token_urlsafe(18), "lock": threading.Lock(), "port": PORT + 1}


def voice_python():
    return os.path.join(models.P["voice_dir"], "venv", "Scripts", "python.exe")


def voice_available():
    lock = models.read_json(os.path.join(models.P["voice_dir"], "voice.lock.json"), {}) or {}
    return os.path.isfile(voice_python()) and os.path.isfile(os.path.join(lock.get("dest", "-"), "model.bin"))


def voice_ready():
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{VOICE['port']}/health", headers={"X-Voice-Token": VOICE["token"]})
        with urllib.request.urlopen(request, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_voice():
    if not voice_available():
        return False
    with VOICE["lock"]:
        if voice_ready():
            return True
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        out = open(os.path.join(HERE, "logs", "voice.log"), "a", encoding="utf-8")
        VOICE["proc"] = subprocess.Popen(
            [voice_python(), os.path.join(HERE, "voice_shim.py"), models.P["voice_dir"], str(VOICE["port"])],
            cwd=models.P["voice_dir"], stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            env={**os.environ, "VOICE_TOKEN": VOICE["token"], "VOICE_PARENT_PID": str(os.getpid())},
            creationflags=sysinfo.NO_WINDOW)
        for _ in range(120):
            if voice_ready():
                return True
            if VOICE["proc"].poll() is not None:
                break
            time.sleep(0.5)
        return False


def voice_stop():
    proc = VOICE["proc"]
    if proc and proc.poll() is None:
        proc.kill()


# ----------------------------------------------------------------------------- the conversation

def conv():
    with LOCK:
        if S["conv"] is None:
            S["conv"] = convo.Conv()
        return S["conv"]


def running():
    run = S["run"]
    return run if run and run.active else None


def start_reply(extra_user=None, resume=None):
    """Start the model's reply to the conversation as it stands. `resume` = (end time, length asked) of a timed job
    that was cut off when the app closed."""
    c = conv()
    run = agent.Run()
    run.resume = resume
    run.live = S["settings"]                  # the asking and "allowed to do" switches count as they are now, also mid-job
    settings = dict(S["settings"])
    persistent = bool(settings.get("persistent") or (resume and len(resume) > 2 and resume[2]))

    def work():
        try:
            if persistent and settings.get("persist_autostart", True):
                autostart(True)
            while True:
                run.active = True
                agent.reply(c, settings, BROWSERS, run)
                run.resume = None
                with LOCK:
                    if run.stop.is_set() or not run.queue:
                        break
                    queued, run.queue = run.queue, []
                    for entry in queued:      # sent just as the reply was ending: answer them now
                        c.add({"type": "user", "text": entry["text"], "images": entry.get("images", [])})
                        c.api.append({"role": "user", "content": entry["text"], "images": entry.get("images", [])})
        finally:
            if persistent:
                autostart(False)              # only reached when the job ended or was stopped; a restart of the PC leaves the entry in place
            with LOCK:
                run.active = False
                if S["run"] is run:
                    S["run"] = None
                S["history_at"] = 0

    S["run"] = run
    threading.Thread(target=work, daemon=True).start()


# ----------------------------------------------------------------------------- Clear: as if it never happened

HELPER_WANTED = 3                             # the number LM.version answers in chrome-helper\background.js as it is on disk


def forget_in_chrome(urls, since=0):
    """Take what a model's tab left in the user's own Chrome away again, through the helper: the addresses out of the
    history, the cached copies of those sites, and files Chrome downloaded from them since `since`. Returns what was
    done ({"forgotten", "cache", "downloads"}); raises with the reason when Chrome could not be reached."""
    if not browser.HELPER.alive:
        try:
            BROWSERS["mine"].ensure()             # wakes the helper; starts Chrome when it is closed (its history cannot be reached otherwise)
        except browser.BrowserError as exc:
            raise RuntimeError(str(exc))
    version = helper_version()
    if not version.get("helper"):
        raise RuntimeError("the helper in Chrome is its older version, which cannot do this" +
                           (f" (Chrome answered: {version['error'][:160]})" if version.get("error") else "") +
                           ". Reload it on Chrome's extensions page (chrome://extensions, the round arrow on Local Models helper), then clear again")
    return browser.HELPER.send("LM.forget", {"urls": list(urls), "since": int(since * 1000)}, timeout=180)


def helper_version():
    """What the helper in the user's Chrome says about itself: {"helper": 3, "history": true, ...}, or {"error": why}."""
    if not browser.HELPER.alive:
        return {"error": "the helper is not checking in (Chrome is closed, or the helper is asleep)"}
    try:
        version = browser.HELPER.send("LM.version", timeout=15) or {"error": "an empty answer"}
    except browser.CDPError as exc:
        return {"error": str(exc)}
    # Chrome keeps running its saved copy of an unpacked extension's code even across a restart of Chrome (seen
    # 2026-12-21: new permissions active, old code running). A helper that can reload itself is told to when the
    # files in chrome-helper\ are newer than what is running; the very first one (1.0) cannot, and needs the reload
    # button on chrome://extensions pressed once.
    if 2 <= (version.get("helper") or 0) < HELPER_WANTED:
        try:
            browser.HELPER.send("LM.reload", timeout=10)
            time.sleep(4)
            for _ in range(20):
                if browser.HELPER.alive:
                    break
                time.sleep(1)
            version = browser.HELPER.send("LM.version", timeout=15) or version
        except browser.CDPError:
            pass
    return version


def conversation_dirs():
    try:
        return [os.path.join(convo.ROOT, name) for name in sorted(os.listdir(convo.ROOT)) if convo.ID.fullmatch(name)]
    except OSError:
        return []


def clear_plan(scope):
    c = conv()
    dirs = conversation_dirs() if scope == "all" else [c.dir]
    plans = [clear.plan(path) for path in dirs]
    removed = os.path.join(convo.ROOT, "_removed")
    visited = {}
    for one in plans:
        for mode, count in one["visited"].items():
            visited[mode] = visited.get(mode, 0) + count
    return {"scope": scope, "conversations": sum(1 for one in plans if one["exists"]), "size": sum(one["size"] for one in plans),
            "made": [p for one in plans for p in one["made"]], "maybe": [p for one in plans for p in one["maybe"]],
            "changed": [p for one in plans for p in one["changed"]], "visited": visited,
            "findings": sum((one["job"] or {}).get("findings", 0) for one in plans), "jobs": sum(1 for one in plans if one["job"]),
            "removed": len(os.listdir(removed)) if os.path.isdir(removed) else 0, "title": c.title if scope != "all" else "",
            "private_used": bool(visited.get("private")) or os.path.isdir(browser.PRIVATE_PROFILE), "sandbox": sandbox_state()["exists"],
            "sandbox_used": bool(visited.get("sandbox")), "loaded": bool(S["loaded"])}


def clear_now(scope, options):
    """Clear this conversation, or everything. Returns (done, left) as plain lines for the window."""
    c = conv()
    c.save()
    dirs = conversation_dirs() if scope == "all" else [c.dir]
    done, left, used = [], [], {"private": False, "sandbox": False}
    counts = {}
    # The model is unloaded FIRST, while the app still knows what it has running. (Done last, after Clear everything had
    # deleted the record of the model server, there was nothing left to tell it what to unload.)
    unloaded = None
    if options.get("unload", True) and not HANDS_OFF_MODELS:
        try:
            unloaded = models.free_gpu()
        except Exception as exc:
            left.append(f"the model could not be unloaded: {exc!r}"[:200])
    for path in dirs:
        some_done, some_left, some_used = clear.clear_conversation(path, options, forget_in_chrome)
        for line in some_done:                    # "3 file(s) ... deleted" across many conversations is added up, not repeated
            head, _, tail = line.partition(" ")
            if head.isdigit():
                counts[tail] = counts.get(tail, 0) + int(head)
            else:
                counts[line] = counts.get(line, 0) + 1
        left += some_left
        used = {key: used[key] or some_used[key] for key in used}
    for tail, number in counts.items():
        done.append(f"{number} {tail}" if not tail.startswith("the conversation") else (tail if number == 1 else f"{number} conversations deleted: messages, the models' thinking, pictures, job folders"))
    if options.get("private", True) and (used["private"] or scope == "all"):
        try:
            BROWSERS["private"].close(quit_browser=True)
            time.sleep(1)
            shutil.rmtree(browser.PRIVATE_PROFILE, ignore_errors=True)
            done.append("the private browser closed and everything it remembered deleted")
        except Exception as exc:
            left.append(f"the private browser could not be cleared: {exc!r}"[:200])
    if options.get("sandbox", True) and (used["sandbox"] or scope == "all") and sandbox_state()["exists"]:
        try:
            BROWSERS["sandbox"].close(quit_browser=True)
            if scope == "all" and sandbox_state()["clean"]:
                sandbox.BOX.reset()
                done.append("the sandbox computer put back to new")
            else:
                sandbox.BOX.run("pkill -u agent chrome 2>/dev/null; rm -rf ~/downloads ~/work ~/.cache ~/.local ~/.config/chromium ~/snap/chromium/common/chromium "
                                "~/.bash_history ~/.python_history /tmp/lm-* 2>/dev/null; mkdir -p ~/downloads ~/work; true", timeout=120)
                done.append("the sandbox's downloads, work folder, own installs and browser data deleted")
        except sandbox.SandboxError as exc:
            left.append(f"the sandbox could not be cleared: {exc}"[:200])
        sandbox_state(fresh=True)
    if scope == "all":
        done += clear.clear_app()
    if unloaded is not None:
        if models.loaded():                       # looked at again after everything else: is the card really free?
            left.append("a model is still loaded: " + ", ".join(entry["id"] for entry in models.loaded()))
        else:
            done.append("the model unloaded (its short-term memory of the chat goes with it)")
    with LOCK:
        S["conv"] = convo.Conv()
        S["history_at"] = 0
    return done, left


def store_images(c, images):
    names = []
    for data in (images or [])[:6]:
        if not isinstance(data, str) or not data.startswith("data:image/") or ";base64," not in data:
            continue
        try:
            raw = base64.b64decode(data.split(";base64,", 1)[1])
            names.append(c.save_image(tools.shrink_image(raw)))
        except Exception as exc:
            log(f"a picture could not be read: {exc!r}")
    return names


def export_markdown(c):
    lines = [f"# {c.title or 'Conversation'}", "", f"Saved from Local Models on {time.strftime('%Y-%m-%d %H:%M')}.", ""]
    for item in c.items:
        if item["type"] == "user":
            lines += ["## You", "", item.get("text", ""), ""]
        elif item["type"] == "note":
            lines += [f"*{item.get('text', '')}*", ""]
        else:
            lines += [f"## {item.get('label', 'Model')}", ""]
            for part in item.get("parts", []):
                if part["k"] == "text":
                    lines += [part["text"].strip(), ""]
                elif part["k"] == "tool":
                    lines += [f"- *{part.get('line', '')}*" + (f" -> {part.get('summary')}" if part.get("summary") else ""), ""]
                elif part["k"] in ("note", "check"):
                    lines += [f"*{part['text']}*", ""]
    path = os.path.join(c.dir, "conversation.md")
    os.makedirs(c.dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    return path


def pick_folder(title):
    script = ("Add-Type -AssemblyName System.Windows.Forms; "
              "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.ShowInTaskbar = $false; $f.Opacity = 0; "
              "$f.StartPosition = 'CenterScreen'; $f.Show(); $f.Activate(); "
              "$d = New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description = $args[0]; "
              "if ($d.ShowDialog($f) -eq 'OK') { [Console]::OutputEncoding = [Text.Encoding]::UTF8; Write-Output $d.SelectedPath }; $f.Close()")
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script, title], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600, creationflags=sysinfo.NO_WINDOW)
    except subprocess.TimeoutExpired:
        return ""
    path = (done.stdout or "").strip().splitlines()[-1] if (done.stdout or "").strip() else ""
    return path if os.path.isdir(path) else ""


def connect_chrome():
    """Try to reach the user's own Chrome now, so any one-time set-up is found before a task needs it."""
    state = S["chrome"]
    if state["busy"]:
        return
    state.update(busy=True, step=None, ok=False, message="Connecting to Chrome. If Chrome asks, click Allow.")

    def work():
        try:
            BROWSERS["mine"].ensure()
            state.update(ok=True, step=None, message="Connected to your Chrome.")
        except browser.NeedSetup as need:
            state.update(ok=False, step=need.step, message=str(need))
        except browser.BrowserError as exc:
            state.update(ok=False, step="error", message=str(exc))
        finally:
            state["busy"] = False
    threading.Thread(target=work, daemon=True).start()


def model_view(model):
    keep = ("id", "label", "group", "provider", "kind", "eyes", "blurb", "sub", "badge", "hue", "needs_gb", "size_gb", "quant", "path", "context", "run_context")
    return {key: model.get(key) for key in keep if model.get(key) is not None}


def state_view(since, conv_id):
    c = conv()
    with LOCK:
        S["last_poll"] = time.time()
        if time.time() - S["history_at"] > 5:
            S["history"], S["history_at"] = convo.history(), time.time()
        run = running()
        data = {"now": time.time(), "sys": S["sys"], "loaded": S["loaded"], "swarm": S["swarm"], "settings": S["settings"],
                "models": [model_view(m) for m in S["models"]], "notes": S["notes"], "history": S["history"],
                "voice": voice_available(), "chrome": dict(S["chrome"], connected=BROWSERS["mine"].connected(),
                                                           private=BROWSERS["private"].connected(), via=BROWSERS["mine"].via,
                                                           helper=browser.HELPER.alive, helper_seen=browser.HELPER.seen_before(),
                                                           helper_dir=browser.HELPER_DIR),
                "run": {"active": bool(run), "status": run.status if run else "", "started": run.started if run else 0,
                        "queue": [entry["text"] for entry in run.queue] if run else []},
                "toast": S["toast"], "folders": models.CACHE.get("folders", []), "god": is_god(S["settings"]),
                "sandbox": dict(SANDBOX_SEEN["state"], busy=bool(S.get("sandbox_busy")))}
    # Persistent mode: what the window shows about this conversation's job. While it runs, from the engine's own copy
    # (reading the file here could collide with the engine writing it).
    work = getattr(run, "job", None) if run else None
    running_job = bool(work)
    work = work or jobs.Job(c.dir)
    data["job"] = dict(work.view(), running=running_job) if work.exists() else None
    with c.lock:
        fresh = conv_id != c.id
        data["conv"] = {"id": c.id, "title": c.title, "order": [item["id"] for item in c.items], "rev": c.rev,
                        "items": [item for item in c.items if fresh or item.get("rev", 0) > since],
                        "changed": tools.changed_files(c.dir)}
    return data


# ----------------------------------------------------------------------------- what the page can ask for

def action(name, body):
    c = conv()
    if name == "send":
        text = str(body.get("text") or "").strip()[:200_000]
        images = store_images(c, body.get("images"))
        if not text and not images:
            return {"ok": False, "error": "Type something first."}
        with LOCK:
            run = running()
            if run:
                run.queue.append({"text": text, "images": images})
                return {"ok": True, "queued": True}
            c.add({"type": "user", "text": text, "images": images})
            c.api.append({"role": "user", "content": text, "images": images})
            start_reply()
        return {"ok": True}
    if name == "stop":
        run = running()
        if run:
            run.queue = []
            run.cancel()
        return {"ok": True}
    if name == "approve":
        run = running()
        if not run:
            return {"ok": False, "error": "Nothing is waiting for an answer."}
        answer = body.get("answer")
        if answer not in ("yes", "no", "all", "retry", "skip"):
            return {"ok": False, "error": "unknown answer"}
        run.answers[str(body.get("part"))] = answer
        run.answered.set()
        return {"ok": True}
    if name == "settings":
        error = change_settings(body if isinstance(body, dict) else {})
        return {"ok": not error, "error": error}
    if name == "god":
        god_mode(bool(body.get("on")))
        return {"ok": True}
    if name == "helper-check":                    # which helper is loaded in the user's Chrome, and what it can do
        return {"ok": True, "alive": browser.HELPER.alive, "version": helper_version()}
    if name == "clear-plan":                      # what Clear would take away; nothing is changed
        return {"ok": True, "plan": clear_plan("all" if body.get("scope") == "all" else "chat")}
    if name == "clear":
        if running():
            return {"ok": False, "error": "A reply is being written. Press Stop first."}
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        if options.get("maybe") not in ("recycle", "delete", "keep"):
            options["maybe"] = "recycle"
        done, left = clear_now("all" if body.get("scope") == "all" else "chat", options)
        return {"ok": True, "done": done, "left": left}
    if name == "prompt":                          # exactly what the chosen model would be told now, word for word: no hidden rules
        model = models.find(S["settings"].get("model"))
        if not model:
            return {"ok": False, "error": "No model is chosen."}
        work = jobs.Job(c.dir)
        box = tools.Toolbox(dict(S["settings"]), model, c.dir, BROWSERS, job=work if (S["settings"].get("persistent") or work.exists()) else None)
        box.persistent = bool(S["settings"].get("persistent"))
        if box.persistent and not work.exists():
            return {"ok": True, "text": agent.system_prompt(model, S["settings"], tools.Toolbox(dict(S["settings"]), model, c.dir, BROWSERS)) +
                    "\n\n[Persistent mode is on: when a job starts, the PERSISTENT MODE paragraph with your request is added here.]", "tools": sorted(box.names())}
        return {"ok": True, "text": agent.system_prompt(model, S["settings"], box), "tools": sorted(box.names())}
    if name == "sandbox-files":                   # the sandbox's files, seen from Windows. Looking is safe; opening one runs it here.
        if not sandbox_state(fresh=True)["exists"]:
            return {"ok": False, "error": "The sandbox computer is not set up on this PC."}
        try:
            sandbox.BOX.run("true", timeout=30)   # wakes it, so that Windows can show its folder
        except sandbox.SandboxError as exc:
            return {"ok": False, "error": str(exc)}
        if not os.environ.get("STUDIO_NO_EXPLORER"):
            subprocess.Popen(["explorer", sandbox.FILES])
        return {"ok": True, "path": sandbox.FILES}
    if name == "sandbox-reset":
        if running():
            return {"ok": False, "error": "A reply is being written. Press Stop first."}
        if S.get("sandbox_busy"):
            return {"ok": False, "error": "The sandbox is already being put back."}
        S["sandbox_busy"] = True
        try:
            BROWSERS["sandbox"].close(quit_browser=True)
            message = sandbox.BOX.reset()
        except sandbox.SandboxError as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            S["sandbox_busy"] = False
            sandbox_state(fresh=True)
        return {"ok": True, "message": message}
    if name == "open-job":
        folder = jobs.Job(c.dir).dir
        if not os.path.isdir(folder):
            return {"ok": False, "error": "This conversation has no job folder yet."}
        if not os.environ.get("STUDIO_NO_EXPLORER"):
            os.startfile(folder)
        return {"ok": True, "path": folder}
    if name in ("new", "open", "remove"):
        run = running()
        if run:
            run.queue = []
            run.cancel()
            for _ in range(40):
                if not running():
                    break
                time.sleep(0.1)
        with LOCK:
            c.save()
            if name == "remove":
                target = str(body.get("id"))
                if target == c.id:
                    S["conv"] = convo.Conv()
                if not convo.trash(target):
                    return {"ok": False, "error": "That conversation was not found."}
            elif name == "open":
                loaded = convo.Conv.load(str(body.get("id")))
                if not loaded:
                    return {"ok": False, "error": "That conversation could not be opened."}
                S["conv"] = loaded
            else:
                S["conv"] = convo.Conv()
            S["history_at"] = 0
        return {"ok": True}
    if name == "retry":
        if running():
            return {"ok": False, "error": "Wait for the current reply, or press Stop first."}
        with c.lock:
            last_user = max((i for i, item in enumerate(c.items) if item["type"] == "user"), default=None)
            if last_user is None:
                return {"ok": False, "error": "There is nothing to try again."}
            del c.items[last_user + 1:]
            last_api = max((i for i, m in enumerate(c.api) if m["role"] == "user" and not m.get("auto")), default=None)
            if last_api is not None:
                del c.api[last_api + 1:]
            c.bump()
        start_reply()
        return {"ok": True}
    if name == "pick-folder":
        path = pick_folder("Folder the model may read" if body.get("for") == "chat" else "Folder to look in for model files")
        if not path:
            return {"ok": True, "path": ""}
        if body.get("for") == "chat":
            change_settings({"chat_folder": path})
        else:
            folders = S["settings"].setdefault("scan_folders", [])
            if path not in folders:
                folders.append(path)
            save_settings()
            rescan()
        return {"ok": True, "path": path}
    if name == "forget-folder":
        folders = S["settings"].setdefault("scan_folders", [])
        if body.get("path") in folders:
            folders.remove(body.get("path"))
            save_settings()
            rescan()
        return {"ok": True}
    if name == "rescan":
        before = {m["id"] for m in S["models"]}
        found = rescan()
        new = [m["label"] for m in found if m["id"] not in before]
        return {"ok": True, "count": len(found), "new": new}
    if name == "free-gpu":
        if running():
            return {"ok": False, "error": "A reply is being written. Press Stop first."}
        return {"ok": True, "message": models.free_gpu()}
    if name == "chrome-connect":
        connect_chrome()
        return {"ok": True}
    if name == "chrome-open-setting":
        chrome = browser.chrome_path()
        if not chrome:
            return {"ok": False, "error": "Google Chrome is not installed."}
        subprocess.Popen([chrome, browser.SETUP_PAGE], creationflags=sysinfo.NO_WINDOW)
        return {"ok": True}
    if name == "chrome-open-extensions":
        chrome = browser.chrome_path()
        if not chrome:
            return {"ok": False, "error": "Google Chrome is not installed."}
        subprocess.Popen([chrome, "chrome://extensions"], creationflags=sysinfo.NO_WINDOW)
        return {"ok": True}
    if name == "chrome-dismiss":
        S["chrome"].update(step=None, message="")
        return {"ok": True}
    if name == "private-reset":
        if running():
            return {"ok": False, "error": "A reply is being written. Press Stop first."}
        BROWSERS["private"].close(quit_browser=True)
        time.sleep(1)
        shutil.rmtree(browser.PRIVATE_PROFILE, ignore_errors=True)
        return {"ok": True, "message": "The private browser was closed and everything it remembered was cleared."}
    if name == "undo-files":
        if running():
            return {"ok": False, "error": "A reply is being written. Press Stop first."}
        lines = tools.undo_changes(c.dir)
        c.add({"type": "note", "text": "Undo file changes: " + "; ".join(lines)})
        c.save()
        return {"ok": True}
    if name == "reveal":
        path = os.path.realpath(str(body.get("path") or ""))
        allowed = [os.path.realpath(p) for p in tools.changed_files(c.dir)] + [os.path.realpath(os.path.join(c.dir, "conversation.md"))]
        if path not in allowed or not os.path.exists(path):
            return {"ok": False, "error": "Only files this conversation wrote can be shown."}
        show_in_folder(path)
        return {"ok": True}
    if name == "export":
        if not c.items:
            return {"ok": False, "error": "The conversation is empty."}
        path = export_markdown(c)
        show_in_folder(path)
        return {"ok": True, "path": path}
    if name == "quit":
        run = running()
        if run:                                   # quitting on purpose ends the job for good: it is not carried on at the next start
            run.cancel()
        threading.Timer(2.0 if run else 0.3, shutdown).start()
        return {"ok": True}
    return {"ok": False, "error": "unknown action"}


WATCH_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Sandbox browser</title>
<style>html,body{margin:0;height:100%;background:#141517;color:#9aa0ab;font:13px "Segoe UI",sans-serif}
.bar{padding:8px 12px;border-bottom:1px solid #25282e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.bar b{color:#eceef2;font-weight:600}
img{display:block;max-width:100%;margin:0 auto}.none{padding:60px;text-align:center}</style></head><body>
<div class="bar" id="bar">Sandbox browser</div><img id="shot" alt=""><div class="none" id="none">Nothing is open in the sandbox's browser right now.</div>
<script>
const shot = document.getElementById("shot"), bar = document.getElementById("bar"), none = document.getElementById("none");
async function look() {
  try {
    const r = await fetch("/sandbox/shot?t=__TOKEN__&n=" + Date.now());
    if (r.ok) {
      const page = JSON.parse(r.headers.get("X-Page") || "[]"), old = shot.src;
      shot.src = URL.createObjectURL(await r.blob()); if (old) URL.revokeObjectURL(old);
      shot.style.display = "block"; none.style.display = "none";
      bar.innerHTML = "<b></b> &nbsp; <span></span>"; bar.querySelector("b").textContent = page[0] || "Sandbox browser"; bar.querySelector("span").textContent = page[1] || "";
    } else { shot.style.display = "none"; none.style.display = "block"; bar.textContent = "Sandbox browser"; }
  } catch (e) { none.textContent = "Local Models is not running."; none.style.display = "block"; shot.style.display = "none"; }
  setTimeout(look, 1000);
}
look();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "local-models"

    def log_message(self, *_args):
        pass

    def allowed(self, need_token, token=None):
        if self.headers.get("Host") not in HOSTS:
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{host}" for host in HOSTS}:
            return False
        return not need_token or secrets.compare_digest(token if token is not None else self.headers.get("X-LM-Token", ""), TOKEN)

    def send(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith(("text/", "application/json")) else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def helper_allowed(self):
        """A request from the Local Models helper extension in the user's Chrome: this address, and its pass key."""
        return self.headers.get("Host") in HOSTS and secrets.compare_digest(self.headers.get("X-LM-Ext", ""), HELPER_KEY)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
        if path == "/ext/wake":
            return self.send(200, b"<!doctype html><title>Local Models</title><p>Waking the Local Models helper. This tab closes by itself.</p>", "text/html")
        if path == "/ext/next":
            if not self.helper_allowed():
                return self.send(403, {"error": "forbidden"})
            return self.send(200, browser.HELPER.take(20))
        if path == "/":
            if not self.allowed(False):
                return self.send(403, {"error": "forbidden"})
            with open(os.path.join(HERE, "app.html"), encoding="utf-8") as handle:
                page = handle.read().replace("__TOKEN__", TOKEN)
            return self.send(200, page.encode("utf-8"), "text/html")
        if path == "/sandbox/view":               # a window that shows what the sandbox's browser is showing, a picture every second
            if not self.allowed(False):
                return self.send(403, {"error": "forbidden"})
            return self.send(200, WATCH_PAGE.replace("__TOKEN__", TOKEN).encode("utf-8"), "text/html")
        if path == "/sandbox/shot":
            if not self.allowed(True, params.get("t", "")):
                return self.send(403, {"error": "forbidden"})
            shown = BROWSERS["sandbox"]
            try:
                where = shown.where() if shown.connected() and shown.session else None
                data = shown.screenshot(max_width=1100) if where else None
            except Exception:
                where = data = None
            if not data:
                return self.send(404, {"error": "nothing is open in the sandbox's browser"})
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Page", json.dumps([where[0][:120], where[1][:300]]))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass
            return None
        if path == "/img":
            if not self.allowed(True, params.get("t", "")):
                return self.send(403, {"error": "forbidden"})
            name, c = params.get("f", ""), conv()
            if not name.startswith("img-") or "/" in name or "\\" in name or ".." in name:
                return self.send(404, {"error": "not found"})
            try:
                with open(os.path.join(c.dir, name), "rb") as handle:
                    return self.send(200, handle.read(), "image/png" if name.endswith(".png") else "image/jpeg")
            except OSError:
                return self.send(404, {"error": "not found"})
        if not self.allowed(True):
            return self.send(403, {"error": "forbidden"})
        if path == "/api/state":
            try:
                since = int(params.get("rev", "0"))
            except ValueError:
                since = 0
            return self.send(200, state_view(since, params.get("conv", "")))
        if path == "/api/voice":
            if voice_available() and not voice_ready():
                threading.Thread(target=ensure_voice, daemon=True).start()
            return self.send(200, {"available": voice_available(), "ready": voice_ready()})
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if self.path in ("/ext/result", "/ext/event"):
            if not self.helper_allowed() or length > 60_000_000:
                return self.send(403, {"error": "forbidden"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad request"})
            (browser.HELPER.result if self.path == "/ext/result" else browser.HELPER.event)(body)
            return self.send(200, {"ok": True})
        if not self.allowed(True) or not self.path.startswith("/api/"):
            return self.send(403, {"error": "forbidden"})
        if self.path.startswith("/api/transcribe"):
            if not 0 < length <= 60_000_000:
                return self.send(200, {"ok": False, "error": "no recording, or more than 60 MB of it"})
            audio = self.rfile.read(length)
            if not ensure_voice():
                return self.send(200, {"ok": False, "error": "The offline voice service did not start. See logs\\voice.log."})
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{VOICE['port']}/transcribe" + ("?fast=1" if "fast=1" in self.path else ""),
                    data=audio, headers={"X-Voice-Token": VOICE["token"], "Content-Type": "application/octet-stream"})
                with urllib.request.urlopen(request, timeout=300) as resp:
                    return self.send(200, json.load(resp))
            except Exception as exc:
                return self.send(200, {"ok": False, "error": f"The voice service did not answer: {exc!r}"[:300]})
        name = self.path[5:]
        if length > (48_000_000 if name == "send" else 200_000):
            return self.send(200, {"ok": False, "error": "That is too much to send at once."})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            result = action(name, body if isinstance(body, dict) else {})
        except Exception as exc:
            log(f"action {name} failed: {exc!r}")
            result = {"ok": False, "error": repr(exc)}
        self.send(200, result)


def main():
    if sys.stdout is None or sys.stderr is None:      # started with no window (pythonw)
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        sys.stdout = sys.stderr = open(os.path.join(HERE, "logs", "app.log"), "a", encoding="utf-8", buffering=1)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"Local Models is already running at http://127.0.0.1:{PORT}/")
        return 0
    log(f"--- Local Models started on http://127.0.0.1:{PORT}/ ---")
    global HELPER_KEY
    browser.HELPER.port = PORT
    HELPER_KEY = browser.HELPER.key()            # also writes chrome-helper\config.js the first time
    os.makedirs(convo.ROOT, exist_ok=True)
    sysinfo.cpu_percent()
    rescan()
    load_settings()
    sandbox_state(fresh=True)
    if S["settings"].get("touch") == "sandbox" and not SANDBOX_SEEN["state"]["exists"]:
        S["settings"]["touch"] = "chat"           # the sandbox was removed from this PC since it was chosen
    if not models.find(S["settings"]["model"]):      # nothing chosen yet, or the chosen model was removed: the smallest one here
        usable = sorted((m for m in S["models"] if m.get("provider") == "disk"), key=lambda m: m.get("size_gb") or 0) or S["models"]
        S["settings"]["model"] = usable[0]["id"] if usable else ""
    recent = convo.history(1)
    if recent and time.time() - recent[0]["updated"] < 6 * 3600:      # carry on where the window was closed
        S["conv"] = convo.Conv.load(recent[0]["id"])
    # A job he asked to run for hours or days, cut off by the app closing (a restart, a crash, a power cut), carries on
    # by itself. One he stopped, or the app being quit from its own menu, does not.
    last = (S.get("conv") if recent and S.get("conv") and S["conv"].id == recent[0]["id"] else convo.Conv.load(recent[0]["id"])) if recent else None
    point = agent.resume_point(last) if last else None
    if point:
        S["conv"] = last
        log(f"carrying on with the {'persistent' if point[2] else 'timed'} job in {last.id}: " +
            (f"{int(point[0] - time.time())} s of it left" if point[0] else "no time limit"))
        start_reply(resume=point)
    else:
        autostart(False)                          # no job to carry on: Windows need not start this app at sign-in
    threading.Thread(target=sampler, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
