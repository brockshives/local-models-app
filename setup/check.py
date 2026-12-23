"""Is this install working? Run by the installer at the end, and by hand any time something seems off.

    python setup\\check.py           what is installed, and that the app starts and lists the models (no model is loaded)
    python setup\\check.py live      also loads the smallest installed model and asks it one question (needs the card free)

Every line starts with ok or FAIL. It changes nothing: the app is started as a second copy on its own port with its own
empty settings and conversations, and that copy is closed again.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
PORT, TOKEN = 9589, "install-check"
FAILED = []


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok or not saw else f"\n       {str(saw)[:500]}"), flush=True)
    if not ok:
        FAILED.append(label)
    return ok


def call(path, body=None, timeout=30):
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-LM-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.load(resp)


def port_open(port):
    import socket
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def main():
    live = "live" in sys.argv[1:]
    expect(f"Python {sys.version.split()[0]} (3.11 or newer is needed)", sys.version_info >= (3, 11))
    try:
        import PIL
        expect(f"Pillow {PIL.__version__}, for pictures and screenshots", True)
    except ImportError as exc:
        expect("Pillow, for pictures and screenshots", False, f"{exc}. Run Install.cmd again.")
    import models
    import sysinfo
    server = models.P["llama_server"]
    built = ""
    if expect("the model engine is installed (engine\\llama.cpp\\llama-server.exe)", os.path.isfile(server), f"{server} is missing. Run Install.cmd again."):
        try:
            done = subprocess.run([server, "--version"], capture_output=True, text=True, timeout=60, creationflags=0x08000000)
            built = next((l.strip() for l in (done.stderr + done.stdout).splitlines() if "version" in l.lower()), "")
            expect(f"the model engine runs ({built[:70]})", done.returncode == 0, (done.stderr + done.stdout)[-400:])
        except (OSError, subprocess.TimeoutExpired) as exc:
            expect("the model engine runs", False, exc)
    gpu = (sysinfo.snapshot().get("gpu") or {})
    expect(f"the graphics card answers: {gpu.get('total_gb', 0):.0f} GB, {gpu.get('used_gb', 0):.1f} GB in use now", bool(gpu.get("total_gb")),
           "nvidia-smi gave no numbers. This app needs an NVIDIA graphics card with a current driver.")
    import browser
    try:
        chrome = browser.chrome_path()
    except Exception:
        chrome = None
    expect("Chrome is installed (the browser abilities use it)", bool(chrome), "Not found. Chat, files and commands work without it; install Chrome from google.com/chrome for the browser abilities.")
    found = sorted((m for m in models.refresh(force=True) if m.get("provider") == "disk"), key=lambda m: m.get("size_gb") or 0)
    expect(f"model files found in {models.P['model_folders'][0]}: {len(found)}", bool(found), "No model file is there. Run Install.cmd and tick at least one.")
    for model in found:
        print(f"       {model['label'][:52]:<52} {model.get('size_gb', 0):5.1f} GB  {'reads images' if model.get('eyes') else 'text only'}")

    # the app itself, as a second copy that touches nothing of the real one
    temp = tempfile.mkdtemp(prefix="local-models-check-")
    with open(os.path.join(temp, "settings.json"), "w", encoding="utf-8") as handle:
        json.dump({"model": found[0]["id"] if found else "", "thinking": "on", "touch": "chat", "ask": True}, handle)
    env = {**os.environ, "STUDIO_PORT": str(PORT), "STUDIO_TOKEN": TOKEN, "STUDIO_SETTINGS": os.path.join(temp, "settings.json"),
           "STUDIO_CONVERSATIONS": os.path.join(temp, "conversations"), "STUDIO_HEADLESS": "1", "STUDIO_NO_LAUNCH": "1", "STUDIO_NO_EXPLORER": "1", "STUDIO_NO_HELPER": "1",
           "STUDIO_HELPER_DIR": os.path.join(temp, "chrome-helper"), "STUDIO_PRIVATE_PROFILE": os.path.join(temp, "private-profile"), "STUDIO_MINE_PROFILE": os.path.join(temp, "mine-profile")}
    busy = port_open(models.P["runner_port"])
    if not live or busy:
        env["STUDIO_HANDS_OFF_MODELS"] = "1"      # this copy will not unload or stop a model that is in use
    log = open(os.path.join(temp, "server.log"), "w", encoding="utf-8")
    app = subprocess.Popen([sys.executable, "-I", os.path.join(ROOT, "app.py")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=0x08000000)
    try:
        state = None
        for _ in range(80):
            try:
                state = call("/api/state?rev=0&conv=")
                break
            except Exception:
                time.sleep(0.5)
        if expect("the app starts and answers", bool(state), "It did not answer within 40 seconds. logs\\app.log has the reason."):
            listed = [m["id"] for m in state["models"]]
            expect(f"the app lists the models ({len(listed)}) and has one chosen", bool(listed) and state["settings"]["model"] in listed, (listed, state["settings"].get("model")))
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=10) as resp:
                page = resp.read().decode("utf-8", "replace")
            expect("the app's window page loads", "Local Models" in page and len(page) > 50000, len(page))
            if live and busy:
                expect("a model answers a question", False, "A model is already loaded on this PC, so the live check was not run. Unload it, then: python setup\\check.py live")
            elif live and found:
                started = time.time()
                call("/api/new", {})
                call("/api/send", {"text": "Reply with the single word: ready", "images": []})
                item = None
                while time.time() - started < 600:
                    time.sleep(1.5)
                    state = call("/api/state?rev=0&conv=")
                    if not state["run"]["active"]:
                        break
                items = [i for i in state["conv"]["items"] if i["type"] == "assistant"]
                item = items[-1] if items else {}
                said = " ".join(p["text"] for p in item.get("parts", []) if p["k"] == "text")
                gpu_now = (sysinfo.snapshot().get("gpu") or {})
                expect(f"{found[0]['label']} loads and answers ({time.time() - started:.0f} s; it said \"{said.strip()[:40]}\"; {gpu_now.get('used_gb', 0):.1f} GB of graphics memory in use)",
                       item.get("status") == "done" and "ready" in said.lower(), (item.get("status"), item.get("error"), said[:200]))
                expect("and it is unloaded again afterwards", "Unloaded" in call("/api/free-gpu", {}, timeout=60).get("message", "") and not port_open(models.P["runner_port"]))
    finally:
        try:
            call("/api/quit", {})
        except Exception:
            pass
        time.sleep(1.5)
        if app.poll() is None:
            app.kill()
        log.close()
        if FAILED:
            try:
                print("       the app's own output: " + open(os.path.join(temp, "server.log"), encoding="utf-8", errors="replace").read()[-600:].strip())
            except OSError:
                pass
        shutil.rmtree(temp, ignore_errors=True)
    print("\n" + ("EVERYTHING CHECKED OUT" if not FAILED else f"{len(FAILED)} THING(S) NOT RIGHT, listed above"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
