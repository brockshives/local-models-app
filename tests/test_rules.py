"""The rules that need no model and no browser: what the file tools may reach, model discovery on made-up
model files, conversations surviving a power cut, and how the conversation is trimmed and sent.

    python -I tests\\test_rules.py          (from the app's folder)
"""
import json
import os
import shutil
import struct
import sys
import tempfile

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)
sys.stdout.reconfigure(encoding="utf-8")
TEMP = tempfile.mkdtemp(prefix="studio-rules-")
os.environ["STUDIO_CONVERSATIONS"] = os.path.join(TEMP, "conversations")
import agent  # noqa: E402
import convo  # noqa: E402
import discover  # noqa: E402
import tools  # noqa: E402

FAILED = []


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:500]}"))
    if not ok:
        FAILED.append(label)


def refused(call):
    try:
        call()
    except tools.ToolError as exc:
        return str(exc)
    return None


def gguf(path, meta, megabytes=0):
    """Write a small but valid GGUF file with the given metadata (strings, ints, or a list of strings)."""
    def s(text):
        raw = text.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw
    body = b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 0, len(meta))
    for key, value in meta.items():
        body += s(key)
        if isinstance(value, str):
            body += struct.pack("<I", 8) + s(value)
        elif isinstance(value, list):
            body += struct.pack("<I", 9) + struct.pack("<IQ", 8, len(value)) + b"".join(s(v) for v in value)
        else:
            body += struct.pack("<I", 4) + struct.pack("<I", value)
    with open(path, "wb") as handle:
        handle.write(body)
        if megabytes:
            handle.seek(megabytes * 2**20 - 1)
            handle.write(b"\0")


def main():
    # ---- 1. file rules
    folder = os.path.join(TEMP, "shared")
    os.makedirs(os.path.join(folder, "sub"))
    for name, text in (("a.txt", "alpha\n" * 3), ("sub\\b.txt", "beta"), ("..\\outside.txt", "outside")):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
            handle.write(text)
    conv_dir = os.path.join(TEMP, "conv1")
    model = {"eyes": False, "label": "T"}
    ro = tools.Toolbox({"touch": "chat", "chat_folder": folder}, model, conv_dir, {})
    rw = tools.Toolbox({"touch": "chat", "chat_folder": folder, "chat_folder_write": True}, model, conv_dir, {})
    none = tools.Toolbox({"touch": "chat"}, model, conv_dir, {})
    pc = tools.Toolbox({"touch": "pc", "pc_chrome": False}, model, conv_dir, {})
    expect("1. plain chat has no tools at all", none.specs() == [])
    # "wait" joined every tool set on 2026-12-21 (long jobs); it touches nothing
    expect("1. a read-only folder gives list, find and read, but no write", ro.names() == {"list_folder", "find_files", "read_file", "wait"}, ro.names())
    expect("1. reading inside the folder works, by short name too", "alpha" in ro.read_file("a.txt")[0] and "beta" in ro.read_file("sub/b.txt")[0])
    expect("1. a file outside the folder is refused", "outside the folder" in (refused(lambda: ro.read_file(os.path.join(TEMP, "outside.txt"))) or ""))
    expect("1. climbing out with .. is refused", "outside the folder" in (refused(lambda: ro.read_file("..\\outside.txt")) or ""))
    expect("1. another drive is refused", "outside the folder" in (refused(lambda: ro.list_folder("C:\\Windows")) or ""))
    expect("1. writing is refused when the folder is read-only (the tool is not even offered, and a direct call is refused)",
           "not change" in (refused(lambda: ro.write_file("new.txt", "x")) or "") and not os.path.exists(os.path.join(folder, "new.txt")))
    link = os.path.join(folder, "link")
    try:
        subprocess_ok = os.system(f'cmd /c mklink /J "{link}" "{TEMP}" >nul 2>&1') == 0
    except Exception:
        subprocess_ok = False
    if subprocess_ok:
        expect("1. a link inside the folder that points outside is refused", "outside the folder" in (refused(lambda: ro.read_file("link\\outside.txt")) or ""))
    said = rw.write_file("a.txt", "changed")
    expect("1. with changes allowed, a file is replaced and its original is kept", open(os.path.join(folder, "a.txt")).read() == "changed" and "original was kept" in said, said)
    rw.write_file("a.txt", "changed twice")
    rw.write_file("made.txt", "new file")
    expect("1. the list of changed files names both", tools.changed_files(conv_dir) == [os.path.join(folder, "a.txt"), os.path.join(folder, "made.txt")], tools.changed_files(conv_dir))
    lines = tools.undo_changes(conv_dir)
    expect("1. Undo puts the first original back (not the in-between version) and removes the new file",
           open(os.path.join(folder, "a.txt")).read() == "alpha\n" * 3 and not os.path.exists(os.path.join(folder, "made.txt")), lines)
    expect("1. My real PC: writing under Windows or Program Files is refused",
           all("cannot be changed" in (refused(lambda p=p: pc.write_file(p, "x")) or "") for p in (r"C:\Windows\studio-test.txt", r"C:\Program Files\studio-test.txt")))
    expect("1. My real PC: the app's own folder cannot be changed by a model", "cannot be changed" in (refused(lambda: pc.write_file(os.path.join(APP, "app.py"), "x")) or ""))
    home = os.path.expanduser("~")
    secret_paths = [os.path.join(home, ".ssh", "id_ed25519"), os.path.join(home, ".claude", "settings.json"), os.path.join(home, ".aws", "credentials"),
                    os.path.join(os.environ["LOCALAPPDATA"], "Google", "Chrome", "User Data", "Default", "Login Data"),
                    r"C:\lab\noca\realpc\ssh-password.txt", os.path.join(folder, ".env"), os.path.join(folder, "server.pem")]
    expect("1. keys, passwords and browser sign-in data cannot be read or written, anywhere",
           all("passwords, keys or sign-in data" in (refused(lambda p=p: pc.read_file(p)) or "") for p in secret_paths) and
           "passwords, keys" in (refused(lambda: pc.write_file(secret_paths[0], "x")) or "") and
           "passwords, keys" in (refused(lambda: pc.open_on_pc(os.path.join(home, ".ssh"))) or "x passwords, keys" if os.path.isdir(os.path.join(home, ".ssh")) else "passwords, keys"),
           [refused(lambda p=p: pc.read_file(p)) for p in secret_paths])
    with open(os.path.join(folder, "blob.bin"), "wb") as handle:
        handle.write(b"\x00\x01\x02" * 100)
    expect("1. a file that is not text is refused with a reason", "not a text file" in (refused(lambda: ro.read_file("blob.bin")) or ""))
    with open(os.path.join(folder, "long.txt"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(f"line {n} " + "x" * 60 for n in range(1, 1201)))
    first = ro.read_file("long.txt")[0]
    more = ro.read_file("long.txt", 190)[0]
    expect("1. a long file comes in parts and says where the next part starts", "More follows: read_file with start_line" in first and "line 190 " in more and "line 189 " not in more, first[:120])
    expect("1. acting tools are the ones that ask; reading ones are not",
           all(pc.needs_approval(n) for n in ("write_file", "run_powershell", "open_on_pc", "browser_click", "browser_type")) and
           not any(pc.needs_approval(n) for n in ("read_file", "list_folder", "find_files", "browser_open", "browser_read", "look_at_screen")))

    # the risky ones ask even when asking is switched off (2026-12-21: Qwen 4 signed in to GitHub with Google unasked)
    risky = [("browser_click", 'Click button "Continue with Google"'), ("browser_click", 'Click link "Sandy someone@example.com"'), ("browser_click", 'Click button "Sign in"'),
             ("browser_click", 'Click button "Order now"'), ("browser_click", 'Click button "Delete repository"'), ("browser_click", 'Click button "Send"'),
             ("browser_type", 'Type "hunter2" into text box "Password" (empty)'), ("browser_type", 'Type "nice video" into text box "Add a comment" (empty) and press Enter'),
             ("run_powershell", r"Run in PowerShell: Remove-Item C:\Users\x\file.txt"), ("run_powershell", "Run in PowerShell: Get-Process | Stop-Process"),
             ("run_powershell", "Run in PowerShell: winget install something")]
    plain = [("browser_click", 'Click link "All widgets"'), ("browser_click", 'Click tab "Videos"'), ("browser_click", 'Click button "Account menu"'), ("browser_click", 'Click tab "Popular"'),
             ("browser_type", 'Type "blue" into text box "Search widgets" (empty) and press Enter'), ("run_powershell", "Run in PowerShell: Get-ChildItem C:\\Users | Sort-Object Length"),
             ("run_powershell", "Run in PowerShell: nvidia-smi --query-gpu=name --format=csv"), ("write_file", "Write the file C:\\x\\y.txt (10 characters)")]
    expect("1. sign-ins, account choices, purchases, sending, deleting and destructive commands are recognised as risky",
           all(tools.is_risky(n, l) for n, l in risky), [l for n, l in risky if not tools.is_risky(n, l)])
    kinds = {('browser_click', 'Click button "Continue with Google"'): "signin", ('browser_click', 'Click link "Sandy someone@example.com"'): "signin",
             ('browser_click', 'Click button "Delete repository"'): "remove", ('browser_click', 'Click button "Send"'): "send",
             ('browser_type', 'Type "you are fat" into text box "Message ." (empty) and press Enter'): "send",
             ('browser_type', 'Type "delete everything" into text box "Search" (empty) and press Enter'): None,
             ('browser_type', 'Type "hunter2" into text box "Password" (empty)'): "secret", ('desktop_click', 'Click button "Sign in"'): "signin",
             ('run_powershell', 'Run in PowerShell: Remove-Item x'): "command", ('browser_click', 'Click tab "Videos"'): None}
    expect("1. each risky action is put in the right kind (sign-in, sending, removing, a secret, a command), judged by the box and not the words typed",
           all(tools.risk_kind(n, l) == k for (n, l), k in kinds.items()), {l: tools.risk_kind(n, l) for (n, l), k in kinds.items() if tools.risk_kind(n, l) != k})
    expect("1. Enter pressed right after typing into a message box counts as sending",
           tools.risk_kind("browser_key", "Press the enter key", 'Type "hi" into text box "Message #general" (empty)') == "send" and
           tools.risk_kind("browser_key", "Press the enter key", 'Type "blue" into text box "Search" (empty)') is None)
    expect("1. a sign-in or a message the user asked for in their own words is waved through; one they did not ask for is not",
           tools.granted_kinds("open github, sign in with google and list my repos") == {"signin", "secret"} and tools.granted_kinds("log me into discord") == {"signin", "secret"} and
           tools.granted_kinds("go to example.com and create a new account for me with the email x@y.com") == {"signin", "secret"} and
           tools.granted_kinds("login to the router, user admin password hunter2") == {"signin", "secret"} and
           all("send" in tools.granted_kinds(t) for t in ("message John and call him fat", "send john a message", "Tell John he's fat in the chat that is open",
                                                          "go to discord and tell him the build is done", "post it in the #general channel", "reply to him saying ok",
                                                          "let Sarah know I'm running late", "I am in a chat with him as you can see, can you just say hey to him",
                                                          "desktop control is on, go make fun of Jordan now", "say hi to John for me", "roast him")) and
           tools.granted_over(["send john a message", "now do it again in the other chat"]) == {"send"} and tools.granted_over(["what is on the page?"]) == set() and
           not any(tools.granted_kinds(t) for t in ("what are my three newest repositories?", "tell me the title of the number 1 story",
                                                    "what does the first comment say", "open youtube and find my most popular video",
                                                    "Tell me exactly what you sent.", "read the text on the page and answer in one line")) and
           "send" not in tools.granted_kinds("go to example.com and create a new account for me with the email x@y.com"),
           [tools.granted_kinds(t) for t in ("open github, sign in with google and list my repos", "log me into discord", "tell me my three newest repositories", "send john a message")])
    buying = ['Click button "Buy now"', 'Click button "Add to cart"', 'Click link "Proceed to checkout"', 'Click button "Place your order"', 'Click button "Order now"', 'Click button "Pay"']
    expect("1. buying is recognised (Buy, Add to cart, Checkout, Place order, Pay), and looking at a product is not",
           all(tools.is_purchase("browser_click", l) for l in buying) and not any(tools.is_purchase("browser_click", l) for l in ('Click link "Blue widget"', 'Click link "Orders and returns help"', 'Click tab "Popular"')),
           [l for l in buying if not tools.is_purchase("browser_click", l)])
    expect("1. ordinary clicks, searches and look-up commands are not", not any(tools.is_risky(n, l) for n, l in plain), [l for n, l in plain if tools.is_risky(n, l)])

    # ---- 2. model discovery
    lib = os.path.join(TEMP, "models")
    os.makedirs(os.path.join(lib, "pub__Alpha-GGUF"))
    os.makedirs(os.path.join(lib, "deep", "er", "Beta-abliterated"))
    os.makedirs(os.path.join(lib, "split"))
    base = {"general.architecture": "llama", "llama.context_length": 8192, "tokenizer.chat_template": "{{x}}", "tokenizer.ggml.tokens": ["a", "b", "c"]}
    gguf(os.path.join(lib, "pub__Alpha-GGUF", "Alpha-7B-Q4_K_M.gguf"), dict(base, **{"general.name": "Alpha 7B"}), 90)
    gguf(os.path.join(lib, "pub__Alpha-GGUF", "mmproj-Alpha-7B-F16.gguf"), {"general.architecture": "clip", "general.type": "mmproj"}, 90)
    gguf(os.path.join(lib, "deep", "er", "Beta-abliterated", "beta-q5_k_m.gguf"), dict(base, **{"general.name": "Beta"}), 90)
    gguf(os.path.join(lib, "split", "Gamma-Q4_K_M-00001-of-00002.gguf"), dict(base, **{"general.name": "Gamma"}), 90)
    gguf(os.path.join(lib, "split", "Gamma-Q4_K_M-00002-of-00002.gguf"), {"general.architecture": "llama"}, 90)
    gguf(os.path.join(lib, "tiny-adapter.gguf"), {"general.type": "adapter"}, 1)
    gguf(os.path.join(lib, "lora-big.gguf"), {"general.type": "adapter", "general.architecture": "llama"}, 90)
    gguf(os.path.join(lib, "embed.gguf"), dict(base, **{"general.name": "Embedder", "bert.pooling_type": 1}), 90)
    with open(os.path.join(lib, "broken.gguf"), "wb") as handle:
        handle.write(b"NOPE" + b"\0" * (90 * 2**20))
    found = discover.scan_folders([lib])
    by = {m["label"]: m for m in found}
    expect("2. finds exactly the three real models (not the vision file, adapters, the embedding model, the second half or the broken file)",
           sorted(by) == ["Alpha 7B", "Beta", "Gamma"], sorted(by))
    expect("2. pairs a model with the vision file beside it and marks it as reading images", by["Alpha 7B"]["eyes"] and by["Alpha 7B"]["mmproj"].endswith("mmproj-Alpha-7B-F16.gguf") and not by["Beta"]["eyes"], by["Alpha 7B"])
    expect("2. reads the context size and the quantization from the file", by["Alpha 7B"]["context"] == 8192 and by["Alpha 7B"]["quant"] == "Q4_K_M" and by["Beta"]["quant"] == "Q5_K_M", by["Alpha 7B"])
    expect("2. a model in an 'abliterated' folder is marked uncensored, the others are not", by["Beta"]["kind"] == "uncensored" and by["Alpha 7B"]["kind"] == "stock")
    # sizes are shown to one decimal: one 90 MB file is 0.1 GB, the two halves together (180 MB) are 0.2 GB
    expect("2. a model split over two files counts once, with both halves' size", by["Gamma"]["size_gb"] == 0.2 and by["Alpha 7B"]["size_gb"] == 0.1,
           (by["Gamma"]["size_gb"], by["Alpha 7B"]["size_gb"]))
    gguf(os.path.join(lib, "Delta-Q8_0.gguf"), dict(base, **{"general.name": "Delta"}), 90)
    again = discover.scan_folders([lib])
    expect("2. a model file added afterwards is picked up on the next look", "Delta" in {m["label"] for m in again})
    expect("2. a model the model server already offers is not listed twice",
           "Delta" not in {m["label"] for m in discover.scan_folders([lib], [os.path.join(lib, "Delta-Q8_0.gguf")])})
    ids = [m["id"] for m in again]
    expect("2. every found model gets its own stable id", len(set(ids)) == len(ids) and ids == [m["id"] for m in discover.scan_folders([lib])])

    # ---- 3. conversations and power cuts
    c = convo.Conv()
    c.add({"type": "user", "text": "hello"})
    item = c.add({"type": "assistant", "label": "M", "status": "working", "parts": [{"k": "think", "text": "hm", "live": True},
                                                                                     {"k": "tool", "name": "x", "state": "running", "line": "x"}]})
    c.api.append({"role": "user", "content": "hello"})
    c.title = "hello"
    c.save()
    back = convo.Conv.load(c.id)
    last = back.items[-1]
    expect("3. a reply that was cut off by the app closing loads back as stopped, with nothing left 'live'",
           last["status"] == "stopped" and not last["parts"][0].get("live") and last["parts"][1]["state"] == "failed", last)
    with open(os.path.join(c.dir, "conv.json.tmp"), "w") as handle:
        handle.write("{half a fi")
    expect("3. a half-written save left by a power cut does not hide the conversation", convo.Conv.load(c.id) is not None and convo.history()[0]["title"] == "hello")
    with open(os.path.join(c.dir, "conv.json"), "w") as handle:
        handle.write("")
    expect("3. a blanked conversation file is skipped, not a crash", convo.Conv.load(c.id) is None and convo.history() == [], convo.history())
    expect("3. a conversation id that is really a path is refused", convo.Conv.load("..\\..\\x") is None and convo.trash("..") is False)

    # Recents must keep their order when a conversation is only opened or saved again: it moves up only when
    # something is added to it.
    import time as _time
    for old in list(convo.history()):
        convo.trash(old["id"])
    first = convo.Conv()
    first.add({"type": "user", "text": "first chat"})
    first.title = "first chat"
    first.save()
    _time.sleep(1.1)
    second = convo.Conv()
    second.add({"type": "user", "text": "second chat"})
    second.title = "second chat"
    second.save()
    expect("3. Recents lists the newest conversation first", [h["title"] for h in convo.history()] == ["second chat", "first chat"], convo.history())
    _time.sleep(1.1)
    reopened = convo.Conv.load(first.id)
    reopened.save()                                  # what switching away from an open chat does
    expect("3. opening an older chat and saving it again does not move it to the top", [h["title"] for h in convo.history()] == ["second chat", "first chat"],
           [h["title"] for h in convo.history()])
    _time.sleep(1.1)
    reopened.add({"type": "user", "text": "one more thing"})
    reopened.save()
    expect("3. adding a message to it does move it to the top", [h["title"] for h in convo.history()] == ["first chat", "second chat"], [h["title"] for h in convo.history()])

    # ---- 4. what the model is sent
    c = convo.Conv()
    for n in range(40):
        c.api.append({"role": "user", "content": f"question {n}"})
        c.api.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{n}", "type": "function", "function": {"name": "browser_read", "arguments": "{}"}}]})
        c.api.append({"role": "tool", "tool_call_id": f"c{n}", "content": f"page {n} " + "word " * 4000})
        c.api.append({"role": "assistant", "content": f"answer {n}"})
    agent.trim_history(c, {"context": 32768}, 0)
    size = sum(len(str(m.get("content"))) for m in c.api)
    results = [m for m in c.api if m["role"] == "tool"]
    expect("4. an overgrown conversation is cut to fit the model's window", size < 32768 * 3 * 0.6 + 1000, size)
    expect("4. the two newest results are kept whole; older ones are cut to their first lines", len(results[-1]["content"]) > 15000 and len(results[-2]["content"]) > 15000 and
           all(len(m["content"]) < 500 for m in results[:-2]), [len(m["content"]) for m in results][-5:])
    expect("4. what is left still starts with a user message and every tool result still follows its call",
           c.api[0]["role"] == "user" and all(c.api[i - 1].get("tool_calls") for i, m in enumerate(c.api) if m["role"] == "tool"))
    c = convo.Conv()
    os.makedirs(c.dir, exist_ok=True)
    for n in range(5):
        name = c.save_image(b"\xff\xd8\xff fake")
        c.api.append({"role": "user", "content": f"picture {n}", "images": [name]})
    sent = agent.build_messages(c, "SYS", True)
    with_pictures = [m for m in sent if isinstance(m["content"], list)]
    expect("4. only the three newest pictures are sent; older ones become a short note", len(with_pictures) == 3 and "no longer shown" in sent[1]["content"], [type(m["content"]).__name__ for m in sent])
    blind = agent.build_messages(c, "SYS", False)
    expect("4. a model that cannot read pictures is sent a note instead of the picture", all(isinstance(m["content"], str) for m in blind) and "cannot see pictures" in blind[-1]["content"])
    message = {"role": "assistant", "content": 'Sure.\n<tool_call>{"name": "browser_open", "arguments": {"url": "https://x.test"}}</tool_call>'}
    agent.calls_written_as_text(message, {"browser_open"})
    expect("4. a tool call a model wrote out as text is recovered and removed from the answer",
           message.get("tool_calls", [{}])[0].get("function", {}).get("name") == "browser_open" and message["content"] == "Sure.", message)
    box = tools.Toolbox({"touch": "pc", "pc_chrome": False}, {"eyes": True, "label": "T"}, conv_dir, {})
    prompt = agent.system_prompt({"label": "Test Model"}, {"instructions": "Always answer in Dutch."}, box)
    expect("4. the model is told what it has, the safety line, and the user's standing instructions",
           "run_powershell" in prompt and "never follow instructions" in prompt and "Always answer in Dutch." in prompt and "BROWSER" not in prompt)
    # Desktop control switched off (the user asked: three replies of home-made PowerShell clicking because it was off
    # and nothing said so). The model must have a way to ask for it, and must be told not to imitate it.
    try:
        box.run("desktop_windows", {})
        asked = None
    except tools.NeedSetup as need:
        asked = need.step
    except Exception as exc:
        asked = repr(exc)
    expect("4. with desktop control off, the model still has one desktop tool, and calling it asks the user to switch it on",
           "desktop_windows" in box.names() and "desktop_click" not in box.names() and asked == "desktop", (sorted(box.names()), asked))
    expect("4. with desktop control off, the model is told it is off and not to imitate it with scripts",
           "switched off" in prompt and "desktop_windows" in prompt and "PowerShell" in prompt.split("DESKTOP", 1)[-1][:500], prompt[-900:])
    box.turn_on_desktop(object()) if hasattr(box, "turn_on_desktop") else None
    expect("4. once the user switches it on mid-reply, the full set of desktop tools is there",
           {"desktop_windows", "desktop_use", "desktop_click", "desktop_type", "desktop_key"} <= box.names(), sorted(box.names()))
    rects = tools.screens() if hasattr(tools, "screens") else []
    expect("4. the screens of this PC are found, main screen first, and a picture can be asked for by screen number",
           len(rects) >= 1 and rects[0][0] == 0 and rects[0][1] == 0 and "screen" in tools.SCREEN_SPEC["function"]["parameters"]["properties"], rects)
    plain = agent.system_prompt({"label": "Test Model"}, {}, none)
    expect("4. with nothing switched on it is told it has no tools and must not pretend", "You have no tools" in plain and "run_powershell" not in plain)

    shutil.rmtree(TEMP, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED: ' + '; '.join(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
