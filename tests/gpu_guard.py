"""Stops a live test from starting while the user is using the app or has another model loaded.

Why this exists: on 2026-12-21 I ran live tests against "qwen4" while he was working in the app on "qwen4-uncensored".
The model server holds one model at a time, so every request of mine unloaded his model and every step of his loaded
it back. To him it looked like the model "booting up and down" and forgetting what he had just said.

    import gpu_guard; gpu_guard.check("qwen4")        # exits with a message when the card is not free

Pass FORCE as a command-line word to run anyway (only when he has said the card is free).
"""
import json
import re
import sys
import urllib.request

SWAP = "http://127.0.0.1:9292"
APP = "http://127.0.0.1:9595"
RUNNER_PORT = 9601


def fetch(url, headers=None, timeout=4):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def busy(model_id=None):
    """Reasons the graphics card is not free for a test with this model; an empty list when it is."""
    reasons = []
    try:
        page = fetch(APP + "/")
        token = re.search(r'const TOKEN = "([^"]+)"', page)
        if token:
            state = json.loads(fetch(APP + "/api/state?rev=0&conv=", {"X-LM-Token": token.group(1)}))
            if (state.get("run") or {}).get("active"):
                reasons.append(f"a reply is being made in the Local Models window right now ({state['settings'].get('model')})")
    except Exception:
        pass                                      # the app is not running: nothing of his to disturb there
    try:
        for entry in json.loads(fetch(SWAP + "/running")).get("running", []):
            if entry.get("model") and entry["model"] != model_id:
                reasons.append(f"the model server has {entry['model']} loaded ({entry.get('state')}); asking for {model_id or 'another model'} would unload it")
    except Exception:
        pass
    # A model file the app started itself (More models / Uncensored models) is served on its own port, not by the model
    # server above. Until 2026-12-21 this guard did not look there, so a test could have stopped one he was using.
    import socket
    try:
        socket.create_connection(("127.0.0.1", RUNNER_PORT), timeout=0.3).close()
        reasons.append(f"a model file the app started is loaded (its model server answers on port {RUNNER_PORT}); a test would stop it")
    except OSError:
        pass
    return reasons


def check(model_id=None):
    reasons = busy(model_id)
    if reasons and "FORCE" not in sys.argv:
        print("NOT STARTED, the graphics card is in use:\n  - " + "\n  - ".join(reasons) +
              "\nRun it when he is done, or add the word FORCE if he has said the card is free.")
        sys.exit(3)
    if "FORCE" in sys.argv:
        sys.argv.remove("FORCE")


if __name__ == "__main__":
    found = busy(sys.argv[1] if len(sys.argv) > 1 else None)
    print("free" if not found else "in use:\n  - " + "\n  - ".join(found))
