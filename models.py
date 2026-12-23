"""The list of models the app offers, and getting the chosen one ready to answer.

One graphics card, so one model at a time: before a model is used, whatever else is holding GPU memory through
this app's other routes (llama-swap, a model file this app started itself, Ollama) is asked to unload.
The Agent Swarm's own servers are never touched; the app only reports that they are up.
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

import discover
import sysinfo

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {                                      # everything lives in the app's own folder unless local.json says otherwise
    "llama_server": os.path.join(HERE, "engine", "llama.cpp", "llama-server.exe"),
    "llama_swap": os.path.join(HERE, "engine", "llama-swap", "llama-swap.exe"),      # optional: only for hand-tuned models
    "llama_swap_config": os.path.join(HERE, "config.yaml"),
    "llama_swap_url": "http://127.0.0.1:9292",
    "ollama_url": "http://127.0.0.1:11434",
    "lmstudio_url": "http://127.0.0.1:1234",
    "model_folders": [os.path.join(HERE, "models")],
    "runner_port": 9601,
    "voice_dir": os.path.join(HERE, "voice"),                                        # optional: offline speech-to-text
    "gguf_check": os.path.join(HERE, "gguf_check.py"),
}


def paths():
    """Where things are on this PC. local.json next to this file overrides any default (for another PC)."""
    merged = dict(DEFAULTS)
    try:
        with open(os.path.join(HERE, "local.json"), encoding="utf-8") as handle:
            merged.update({k: v for k, v in json.load(handle).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return merged


P = paths()
RUNNER_STATE = os.path.join(HERE, "run", "runner.json")
LOCK = threading.RLock()
CACHE = {"time": 0, "models": [], "notes": []}
# For a found model: both spellings chat templates use to switch thinking off, and a zero thinking budget for
# models that think regardless (the server then ends the thinking at once).
GENERIC_FAST = {"chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "none"}, "thinking_budget_tokens": 0}


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
    os.replace(temp, path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def http(url, body=None, timeout=5, method=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        raw = resp.read()
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


# ----------------------------------------------------------------------------- the list

def tuned():
    return read_json(os.path.join(HERE, "models.json"), {"tuned": []})


def refresh(extra_folders=(), force=False):
    """Rebuild the list of models: the tuned ones, then everything else found on this PC."""
    with LOCK:
        if not force and time.time() - CACHE["time"] < 20:
            return CACHE["models"]
        config = tuned()
        hidden = config.get("hidden_llama_swap", [])
        swap_ids = discover.llama_swap_models(P["llama_swap_url"])
        models, notes = [], []
        tuned_ids = set()
        for entry in config["tuned"]:
            tuned_ids.add(entry["id"])
            models.append(dict(entry, provider="tuned", group="tuned", base=P["llama_swap_url"] + "/v1", model=entry["id"],
                               tools=True, sub="Tuned for this PC"))
        for swap_id in swap_ids or []:
            if swap_id in tuned_ids or any(swap_id.startswith(h) or swap_id.endswith(h) for h in hidden if h):
                continue
            models.append({"id": "swap-" + swap_id, "provider": "llama-swap", "group": "found", "label": swap_id,
                           "base": P["llama_swap_url"] + "/v1", "model": swap_id, "eyes": False, "tools": None,
                           "kind": "uncensored" if discover.UNCENSORED.search(swap_id) else "stock",
                           "sub": "From the model server's own list", "blurb": "", "size_gb": 0})
        folders = list(dict.fromkeys(list(P["model_folders"]) + [f for f in extra_folders if f]))
        on_disk = discover.scan_folders(folders, discover.llama_swap_files(P["llama_swap_config"]))
        names = [model["label"] for model in on_disk]
        # Graphics memory measured on this PC by tests\try_models.py (loaded at 32K memory, with its vision file where it
        # has one) beats a guess from the file's size.
        tried = {row.get("file"): row for row in (read_json(os.path.join(HERE, "run", "models-tried.json")) or {}).get("rows", [])}
        memory = tuned_memory()
        for model in on_disk:
            measured = tried.get(os.path.basename(model["path"]), {})
            if measured.get("loads") and (measured.get("gpu_gb") or 0) > 0.5:
                model["needs_gb"] = measured["gpu_gb"]
            # Working memory measured for this model on this PC (setup\tune_memory.py), and the graphics memory it takes with it
            model["run_context"] = run_context(model, memory)
            chosen = memory.get(os.path.basename(model["path"])) or {}
            if chosen.get("context") == model["run_context"] and (chosen.get("needs_gb") or 0) > 0.5:
                model["needs_gb"] = chosen["needs_gb"]
            if len(model["label"]) < 4:
                model["label"] = os.path.basename(model["path"])[:-5]
            elif names.count(model["label"]) > 1 and model["quant"]:
                # two builds of one model in the same folder carry the same name inside the file: say which is which
                model["label"] = f"{model['label'][:44]} ({model['quant']}, {model['size_gb']:g} GB)"
            blind = model["eyes"] and vision_refused(model.get("mmproj"))      # it has a vision file, but this PC's llama.cpp cannot load it
            if blind:
                model["eyes"] = False
            bits = [f"{model['size_gb']} GB file"] + ([model["quant"]] if model["quant"] else []) + \
                   (["reads images"] if model["eyes"] else ["text only here: its vision file needs a newer llama.cpp"] if blind else ["text only"])
            if not model["has_template"]:
                bits.append("no chat template in the file, may answer oddly")
            models.append(dict(model, group="found", base=f"http://127.0.0.1:{P['runner_port']}/v1", model="found",
                               tools=None, sub="Model file in " + model["folder"], blurb=", ".join(bits)))
        for model in discover.ollama_models(P["ollama_url"]):
            bits = [f"{model['size_gb']} GB"] + ([model["quant"]] if model["quant"] else []) + \
                   (["reads images"] if model["eyes"] else ["text only"])
            models.append(dict(model, group="found", sub="From Ollama", blurb=", ".join(bits)))
        for model in discover.lmstudio_models(P["lmstudio_url"]):
            models.append(dict(model, group="found", sub="From LM Studio", blurb="", tools=None))
        if swap_ids is None:
            notes.append("The model server is not running yet. It starts by itself when you send a message.")
        CACHE.update(time=time.time(), models=models, notes=notes, folders=folders)
        return models


MEMORY_FILE = os.path.join(HERE, "memory.json")
GENERAL_CONTEXT = 32768                           # what a model file is started with until it has been measured on this PC


def tuned_memory():
    """Working memory chosen per model file on this PC: {file name: {"context": tokens, "needs_gb": ..., ...}}.
    Written by setup\\tune_memory.py, which measures the largest that fits the graphics card; a line can also be set by hand."""
    found = read_json(MEMORY_FILE)
    return found.get("models", {}) if isinstance(found, dict) and isinstance(found.get("models"), dict) else {}


def run_context(model, memory=None):
    """How many tokens of working memory a model file is started with. Never more than the model was trained for."""
    native = int(model.get("context") or 0)
    entry = (tuned_memory() if memory is None else memory).get(os.path.basename(model.get("path", ""))) or {}
    try:
        chosen = int(entry.get("context") or 0)
    except (TypeError, ValueError):
        chosen = 0
    if chosen >= 2048:
        return min(chosen, native) if native else chosen
    return min(native or GENERAL_CONTEXT, GENERAL_CONTEXT)


def find(model_id):
    for model in refresh():
        if model["id"] == model_id:
            return model
    for model in refresh(force=True):
        if model["id"] == model_id:
            return model
    return None


def fast_params(model):
    """What to add to a request so the model answers without thinking first."""
    if model["provider"] in ("ollama", "lmstudio"):
        return {"reasoning_effort": "none"}
    return model.get("fast") or GENERIC_FAST


# ----------------------------------------------------------------------------- what is loaded right now

def loaded():
    """What is holding the GPU through this app's routes: [{"provider", "id", "label"}]."""
    out = []
    try:
        for entry in http(P["llama_swap_url"] + "/running", timeout=2).get("running", []):
            if entry.get("state") in ("ready", "starting", "loading"):
                out.append({"provider": "llama-swap", "id": entry["model"], "state": entry.get("state")})
    except Exception:
        pass
    state = runner_state()
    if state:
        out.append({"provider": "disk", "id": state["id"], "state": "ready" if runner_healthy() else "starting"})
    try:
        for entry in http(P["ollama_url"] + "/api/ps", timeout=2).get("models", []):
            out.append({"provider": "ollama", "id": "ollama-" + entry.get("name", ""), "state": "ready"})
    except Exception:
        pass
    return out


def swarm_running():
    """Is the Agent Swarm holding GPU memory? (its own model servers, which this app never touches)"""
    state = read_json(os.path.join(HERE, "run", "swarm-servers.json"))      # a separate program's record; absent here
    if not isinstance(state, dict) or not state.get("servers"):
        return False
    servers = state["servers"].values() if isinstance(state["servers"], dict) else state["servers"]
    return any(sysinfo.process_image(server.get("pid", 0)) == "llama-server.exe" for server in servers)


# ----------------------------------------------------------------------------- a model file this app starts itself

def port_listening(port):
    """Is something listening on this PC's own address at that port? Quick: a quarter of a second at most."""
    import socket
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.25).close()
        return True
    except OSError:
        return False


def port_owner(port):
    """The process listening on 127.0.0.1:port, or None."""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10, creationflags=sysinfo.NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3].upper() == "LISTENING" and parts[4].isdigit():
            return int(parts[4])
    return None


def adopt_runner():
    """A model server of this app's is running, but the app's record of it is gone (2026-12-21: Clear everything
    deleted the record and the model stayed on the graphics card, 12 GB, shown as "Loaded: nothing", with Unload
    unable to reach it). Find it by its port, work out which model it is from its command line, and write the record
    again. None when nothing of ours is there."""
    pid = port_owner(P["runner_port"])
    if not pid or sysinfo.process_image(pid) != "llama-server.exe":
        return None
    try:
        line = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                              capture_output=True, text=True, timeout=20, creationflags=sysinfo.NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        line = ""
    found = re.search(r"\s-m\s+(\S+\.gguf)", line)
    path = found.group(1).strip('"') if found else ""
    known = next((m for m in CACHE["models"] if m.get("provider") == "disk" and os.path.normcase(m.get("path", "")) == os.path.normcase(path)), None)
    context = re.search(r"\s-c\s+(\d+)", line)
    state = {"pid": pid, "id": known["id"] if known else "found", "path": path, "context": int(context.group(1)) if context else 32768,
             "started": time.time(), "vision": "--mmproj" in line, "adopted": True}
    write_json(RUNNER_STATE, state)
    return state


def runner_state():
    state = read_json(RUNNER_STATE)
    if isinstance(state, dict) and state.get("pid") and sysinfo.process_image(state["pid"]) == "llama-server.exe":
        return state
    if port_listening(P["runner_port"]):          # no record (or a stale one), yet something answers where our model server lives
        return adopt_runner()
    if isinstance(state, dict):                   # the record is of a server that is gone
        # ... unless another thread has just written the record of the server it started in its place (2026-12-21: the
        # side panel's look read the old record, the reply's thread wrote the new one, and the look then deleted it).
        now = read_json(RUNNER_STATE)
        if isinstance(now, dict) and now.get("pid") != state.get("pid"):
            return now if sysinfo.process_image(now.get("pid") or 0) == "llama-server.exe" else None
        try:
            os.remove(RUNNER_STATE)
        except OSError:
            pass
    return None


def runner_healthy():
    try:
        return http(f"http://127.0.0.1:{P['runner_port']}/health", timeout=2).get("status") == "ok"
    except Exception:
        return False


def stop_runner():
    state = runner_state()
    if state:
        subprocess.run(["taskkill", "/PID", str(state["pid"]), "/T", "/F"], capture_output=True, creationflags=sysinfo.NO_WINDOW)
        for _ in range(40):
            if sysinfo.process_image(state["pid"]) != "llama-server.exe":
                break
            time.sleep(0.25)
    try:
        os.remove(RUNNER_STATE)
    except OSError:
        pass


NO_VISION = os.path.join(HERE, "run", "no-vision.json")      # vision files this PC's llama.cpp could not load: {file: which llama.cpp}


def found_server():
    """The llama-server that starts found model files: a newer one installed beside the tuned models' (local.json
    "llama_server_found", or the newest llama.cpp-* folder beside the engine), else the same one."""
    named = P.get("llama_server_found")
    if named and os.path.isfile(named):
        return named
    parent = os.path.dirname(os.path.dirname(P["llama_server"]))
    try:
        newer = sorted(d for d in os.listdir(parent) if d.lower().startswith("llama.cpp-") and os.path.isfile(os.path.join(parent, d, "llama-server.exe")))
    except OSError:
        newer = []
    return os.path.join(parent, newer[-1], "llama-server.exe") if newer else P["llama_server"]


def server_mark(path):
    try:
        return f"{path}|{int(os.path.getmtime(path))}"
    except OSError:
        return path


def vision_refused(mmproj):
    """Did this PC's llama.cpp already fail to load this vision file? (A newer llama.cpp gets a fresh try.)"""
    return bool(mmproj) and (read_json(NO_VISION) or {}).get(os.path.normcase(mmproj)) == server_mark(found_server())


def extra_args(model):
    """Start-up settings a found model needs beyond the general ones, from "found_args" in models.json: each rule has a
    word or pattern looked for in the model file's path, and the arguments to add. {templates} is this app's templates
    folder. (NemoChonk, 2026-12-21: without its official chat template its thinking runs into its answer and it never
    makes a tool call.)"""
    out = []
    for rule in tuned().get("found_args") or []:
        try:
            if re.search(rule["match"], model["path"], re.IGNORECASE):
                out += [str(arg).replace("{templates}", os.path.join(HERE, "templates")) for arg in rule["args"]]
        except (KeyError, TypeError, re.error):
            pass
    return out


def start_runner(model, say, cancelled, context=None):
    context = int(context or run_context(model))      # an explicit size is for setup\tune_memory.py, which tries several
    server = found_server()
    # A model must never fail to start because of its vision file (2026-12-21: Muse-Glimmer loaded fine until its
    # mmproj finished downloading, which the installed llama.cpp did not know: "unknown projector type"). It is tried
    # with the vision file first, and without it when that is what went wrong; the model is then text only.
    tries = [True, False] if model.get("mmproj") and not vision_refused(model["mmproj"]) else [False]
    for with_vision in tries:
        args = [server, "--host", "127.0.0.1", "--port", str(P["runner_port"]), "-np", "1", "--jinja", "--no-webui",
                "-m", model["path"], "-c", str(context), "--fit", "on", "--fit-target", "1536", "--alias", "found"] + extra_args(model)
        if with_vision:
            args += ["--mmproj", model["mmproj"]]
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        log = open(os.path.join(HERE, "logs", "found-model.log"), "w", encoding="utf-8")
        log.write(" ".join(args) + "\n")
        log.flush()
        proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | sysinfo.NO_WINDOW)
        write_json(RUNNER_STATE, {"pid": proc.pid, "id": model["id"], "path": model["path"], "context": context, "started": time.time(),
                                  "vision": with_vision})
        started, failed = time.time(), False
        while time.time() - started < 600:
            if cancelled():
                stop_runner()
                raise RuntimeError("stopped")
            if proc.poll() is not None:
                try:
                    os.remove(RUNNER_STATE)
                except OSError:
                    pass
                tail = tail_log("found-model.log", 12)
                if with_vision and re.search(r"(?i)projector|multimodal|mmproj|mtmd", tail):
                    refused = read_json(NO_VISION) or {}
                    refused[os.path.normcase(model["mmproj"])] = server_mark(server)
                    write_json(NO_VISION, refused)
                    CACHE["time"] = 0                 # the list is rebuilt, with this model as text only
                    say(f"{model['label']}: this PC's llama.cpp cannot load its vision file, so it is starting as text only")
                    failed = True
                    break
                raise RuntimeError(f"{model['label']} did not start. The last lines of its log:\n" + tail)
            if runner_healthy():
                return
            say(f"Loading {model['label']} from disk ({int(time.time() - started)} s)")
            time.sleep(1)
        if not failed:
            stop_runner()
            raise RuntimeError(f"{model['label']} was still loading after 10 minutes, so it was stopped.")


def tail_log(name, lines):
    try:
        with open(os.path.join(HERE, "logs", name), encoding="utf-8", errors="replace") as handle:
            return "".join(handle.readlines()[-lines:]).strip()
    except OSError:
        return "(no log)"


# ----------------------------------------------------------------------------- make the chosen model the one that is loaded

def unload_llama_swap():
    try:
        if http(P["llama_swap_url"] + "/running", timeout=2).get("running"):
            http(P["llama_swap_url"] + "/unload", timeout=60)
    except Exception:
        pass


def unload_ollama(keep=None):
    try:
        for entry in http(P["ollama_url"] + "/api/ps", timeout=2).get("models", []):
            if entry.get("name") != keep:
                http(P["ollama_url"] + "/api/generate", {"model": entry["name"], "keep_alive": 0}, timeout=30)
    except Exception:
        pass


def ensure_llama_swap(say):
    if discover.llama_swap_models(P["llama_swap_url"]) is not None:
        return
    say("Starting the model server")
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    log = open(os.path.join(HERE, "logs", "llama-swap.log"), "a", encoding="utf-8")
    port = P["llama_swap_url"].rsplit(":", 1)[1].strip("/")
    subprocess.Popen([P["llama_swap"], "-config", P["llama_swap_config"], "-listen", f"127.0.0.1:{port}"],
                     cwd=os.path.dirname(P["llama_swap_config"]), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | sysinfo.NO_WINDOW)
    for _ in range(60):
        time.sleep(0.5)
        if discover.llama_swap_models(P["llama_swap_url"]) is not None:
            return
    raise RuntimeError("The model server (llama-swap) did not start. See logs\\llama-swap.log in the app's folder.")


def prepare(model, say=lambda text: None, cancelled=lambda: False):
    """Get `model` ready and everything else out of the GPU's way. Slow the first time (a load from disk)."""
    with LOCK:
        provider = model["provider"]
        if provider in ("tuned", "llama-swap"):
            stop_runner()
            unload_ollama()
            ensure_llama_swap(say)
        elif provider == "disk":
            state = runner_state()
            if state and state["id"] == model["id"] and runner_healthy():
                return
            stop_runner()
            unload_llama_swap()
            unload_ollama()
            start_runner(model, say, cancelled)
        elif provider == "ollama":
            stop_runner()
            unload_llama_swap()
            unload_ollama(keep=model["model"])
        else:
            stop_runner()
            unload_llama_swap()
            unload_ollama()


def free_gpu():
    """Unload everything this app can unload. Returns what it did, in plain words."""
    before = loaded()
    with LOCK:
        stop_runner()
        unload_llama_swap()
        unload_ollama()
        # Unload checks its own work. Anything
        # of this app's still answering on its model port is stopped by the port it holds, whatever the records say.
        for _ in range(3):
            if not port_listening(P["runner_port"]):
                break
            pid = port_owner(P["runner_port"])
            if not pid or sysinfo.process_image(pid) != "llama-server.exe":
                break
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=sysinfo.NO_WINDOW)
            time.sleep(0.7)
        try:
            os.remove(RUNNER_STATE)
        except OSError:
            pass
    left = loaded()
    for _ in range(12):                           # the model server takes a moment to let go
        if not left:
            break
        time.sleep(0.5)
        left = loaded()
    if left:
        return "STILL LOADED, could not be unloaded: " + ", ".join(item["id"] for item in left) + "."
    if not before:
        return "Nothing was loaded."
    return "Unloaded: " + ", ".join(item["id"] for item in before) + "."
