"""Persistent mode, the "what it is allowed to do" switches, the download tool and God mode. No GPU: a scripted stand-in
plays the model (both the worker and the supervisor), a made-up web server plays the internet. A few seconds.

    python -I tests\\test_persistent.py        (from the app's folder)
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEMP = tempfile.mkdtemp(prefix="studio-persist-")
os.environ["STUDIO_SETTINGS"] = os.path.join(TEMP, "settings.json")          # the app module, imported below for God mode, must not touch the real ones
os.environ["STUDIO_CONVERSATIONS"] = os.path.join(TEMP, "conversations")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
import agent  # noqa: E402
import convo  # noqa: E402
import models  # noqa: E402
import tools  # noqa: E402

FAILED = []
convo.ROOT = os.path.join(TEMP, "conversations")
tools.HOME = TEMP                                  # downloads outside a job go to <home>\Downloads\Local Models: not the real one
FOLDER = os.path.join(TEMP, "work")
os.makedirs(FOLDER)
for n in range(3):
    with open(os.path.join(FOLDER, f"notes{n}.txt"), "w", encoding="utf-8") as handle:
        handle.write(f"file {n}: the code word is WORD{n}\n" + ("lorem ipsum dolor sit amet " * 40))
FAKE = {"id": "fake", "label": "Fake", "model": "fake", "base": "http://127.0.0.1:1/v1", "provider": "x", "context": 8192, "eyes": False}
models.find = lambda _id: FAKE
models.prepare = lambda *a, **k: None
models.loaded = lambda: [{"id": "fake", "state": "ready"}]
models.fast_params = lambda model: {}
SETTINGS = {"model": "fake", "thinking": "on", "touch": "chat", "ask": False, "ask_risky": False, "chat_folder": FOLDER, "chat_folder_write": False,
            "instructions": "", "persistent": True, "persist_check_actions": 5, "persist_check_min": 1000}
INFO = {"usage": {"completion_tokens": 5, "total_tokens": 100}, "finish": "stop", "reasoning": "", "timings": {}, "seconds": 0.01}
ON_TRACK = {"verdict": "on_track", "why": "It is working through the files.", "instruction": "Keep to the files in the folder."}


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:900]}"), flush=True)
    if not ok:
        FAILED.append(label)


class Script:
    """Stands in for agent.chat. A request whose first message is the supervisor's brief is answered by `supervisor`,
    every other one by `worker`; both are checked for being well formed."""

    def __init__(self, worker, supervisor=None):
        self.worker, self.supervisor = worker, supervisor or (lambda n, brief: ON_TRACK)
        self.calls = self.checks = 0
        self.broken, self.briefs, self.systems, self.tools, self.all = [], [], [], set(), []

    def __call__(self, base, body, run, on_delta):
        messages = body["messages"]
        time.sleep(0.002)
        if str(messages[0]["content"]).startswith("You are the supervisor"):
            self.checks += 1
            self.briefs.append(messages[1]["content"])
            if body.get("tools"):
                self.broken.append("the supervisor was given tools")
            answer = self.supervisor(self.checks, messages[1]["content"])
            if isinstance(answer, Exception):
                raise answer
            return {"role": "assistant", "content": answer if isinstance(answer, str) else json.dumps(answer)}, INFO
        self.calls += 1
        self.systems.append(messages[0]["content"])
        self.tools = {spec["function"]["name"] for spec in body.get("tools", [])}
        self.all.append(json.dumps(messages[1:]))
        known = set()
        for message in messages:
            for call in message.get("tool_calls") or []:
                known.add(call["id"])
            if message["role"] == "tool" and message["tool_call_id"] not in known:
                self.broken.append(f"request {self.calls}: a tool result without its call")
        move = self.worker(self.calls, messages)
        if isinstance(move, Exception):
            raise move
        message = {"role": "assistant", "content": move.get("say", "")}
        if move.get("tool"):
            message["tool_calls"] = [{"id": f"c{self.calls}", "type": "function", "function": {"name": move["tool"], "arguments": json.dumps(move["args"])}}]
        return message, INFO


class FakeBrowser:
    """Plays a browser in front of a site with a "verify you are human" page (for part 13). Nothing real is opened."""
    mode = "private"

    def __init__(self):
        self.url, self.passed, self.clicks = "", False, 0

    def connected(self):
        return True

    def line(self, number):
        return 'checkbox "Verify you are human"'

    def where(self):
        return "page", self.url

    def page(self):
        if "guarded" in self.url and not self.passed:
            return (f"Page title: Just a moment...\nAddress: {self.url}\nPosition: at the top, this is the end of the page\n\nTEXT ON THE PAGE (what is on screen now and a little below):\n"
                    "Verify you are human by completing the action below.\n\nTHINGS YOU CAN CLICK OR TYPE IN (use the number):\n1. checkbox \"Verify you are human\"")
        return (f"Page title: The archive\nAddress: {self.url}\nPosition: at the top, this is the end of the page\n\nTEXT ON THE PAGE (what is on screen now and a little below):\n"
                "The vault code is 7781.\n\nThere is nothing to click or type in on this page.")

    def open(self, url):
        self.url = url
        return self.page()

    def read(self):
        return self.page()

    def click(self, number):
        self.clicks += 1
        self.passed = True
        return self.page()

    back = tabs = read                             # the rest of what the tools look up; not used here
    find = type = key = scroll = use_tab = lambda self, *a: self.page()


def answer_card(run, answer, first=None):
    """Like the user pressing a button on the card a tool is waiting at."""
    def work():
        for _ in range(200):
            time.sleep(0.05)
            waiting = [p for i in conv_items() for p in i.get("parts", []) if p.get("state") == "setup" and p.get("setup") == "human"]
            if waiting:
                if first:
                    first()
                run.answers[waiting[-1]["id"]] = answer
                run.answered.set()
                return
    threading.Thread(target=work, daemon=True).start()


def go(text, worker, supervisor=None, settings=None, live=None, resume=None, conv=None, during=None, browsers=None):
    if conv is None:
        conv = convo.Conv()
        conv.add({"type": "user", "text": text, "images": []})
        conv.api.append({"role": "user", "content": text, "images": []})
    script = Script(worker, supervisor)
    agent.chat = script
    run = agent.Run()
    if live is not None:
        run.live = live
    if resume is not None:
        run.resume = resume
    if during:
        during(run)
    started = time.time()
    thread = threading.Thread(target=agent.reply, args=(conv, dict(SETTINGS, **(settings or {})), browsers or {}, run), daemon=True)
    thread.start()
    thread.join(90)
    items = [i for i in conv.items if i["type"] == "assistant"]
    return conv, items[-1], script, time.time() - started


read = lambda n: {"tool": "read_file", "args": {"path": os.path.join(FOLDER, f"notes{n % 3}.txt")}}
note = lambda n: {"tool": "job_note", "args": {"text": f"File {n % 3} holds the code word WORD{n % 3}.", "source": f"notes{n % 3}.txt"}}
last_said = lambda messages: str(messages[-1].get("content"))
job_file = lambda conv, name: (open(os.path.join(conv.dir, "job", name), encoding="utf-8").read() if os.path.isfile(os.path.join(conv.dir, "job", name)) else "")


def web():
    """A made-up site with a PDF, a program and a page that wants a login."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            body, kind, code = {"/paper.pdf": (b"%PDF-1.7 the 1893 gazette" * 50, "application/pdf", 200), "/tool.exe": (b"MZ" + b"\0" * 300, "application/octet-stream", 200),
                                "/members/scan": (b"sign in first", "text/plain", 403), "/data": (b"a,b\n1,2\n", "text/csv", 200)}.get(self.path, (b"nothing", "text/plain", 404))
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def refused(call):
    try:
        call()
    except tools.ToolError as exc:
        return str(exc)
    return ""


def main():
    # ---- 1. the "what it is allowed to do" switches
    table = {("browser_click", 'Click button "Sign in"', "", ""): "may_signin", ("browser_type", 'Type "hunter2" into text box "Password" (empty)', "", ""): "may_signin",
             ("desktop_type", 'Type "you up?" into edit "Message @john" in the window "Discord" and press Enter', "", "Discord"): "may_send",
             ("browser_click", 'Click button "Send"', "", "Widget forum https://forum.example/thread/4"): "may_send",
             ("browser_click", 'Click button "Send"', "", "Inbox (3) - someone@example.com - Gmail https://mail.google.com/mail/u/0/#inbox?compose=new"): "may_email",
             ("desktop_click", 'Click button "Send"', "", "Untitled - Message (HTML) - Outlook"): "may_email",
             ("run_powershell", "Run in PowerShell: Send-MailMessage -To a@b.example -Subject hi -SmtpServer mail.example", "", ""): "may_email",
             ("browser_click", 'Click link "Download PDF"', "", ""): "may_download", ("download_file", "Download https://example.com/a.pdf", "", ""): "may_download",
             ("run_powershell", "Run in PowerShell: Invoke-WebRequest https://example.com/a.zip -OutFile a.zip", "", ""): "may_download",
             ("run_powershell", "Run in PowerShell: curl.exe -L -o page.html https://example.com", "", ""): "may_download",
             ("browser_click", 'Click button "Delete repository"', "", ""): "may_delete", ("run_powershell", r"Run in PowerShell: Remove-Item C:\x\old.txt", "", ""): "may_delete",
             ("run_powershell", "Run in PowerShell: winget install Mozilla.Firefox", "", ""): "may_install", ("run_powershell", "Run in PowerShell: pip install requests", "", ""): "may_install",
             ("run_powershell", r"Run in PowerShell: Set-ItemProperty -Path HKCU:\Software\X -Name Y -Value 1", "", ""): "may_system",
             ("run_powershell", "Run in PowerShell: schtasks /create /tn x /tr calc /sc daily", "", ""): "may_system",
             ("browser_click", 'Click link "All widgets"', "", ""): None, ("run_powershell", "Run in PowerShell: Get-ChildItem C:\\Users", "", ""): None,
             ("run_powershell", "Run in PowerShell: Invoke-WebRequest https://example.com | Select-Object StatusCode", "", ""): None,
             ("browser_type", 'Type "download drivers" into text box "Search" (empty) and press Enter', "", ""): None,
             ("write_file", "Write the file C:\\x\\y.txt (10 characters)", "", ""): None}
    got = {key: tools.switch_of(*key) for key in table}
    expect("1. each action is put under the right switch (sign-in, messages, email, downloads, deleting, installing, Windows settings), and ordinary ones under none",
           got == table, {key[1]: value for key, value in got.items() if value != table[key]})
    expect("1. a download asks first when the risky ones ask, unless his own message asked for a download",
           tools.is_risky("download_file", "Download https://example.com/a.pdf") and tools.is_risky("browser_click", 'Click link "Download PDF"') and
           "download" in tools.granted_kinds("find the 1893 issues and download the PDFs") and "download" in tools.granted_kinds("save the images to my PC") and
           "download" not in tools.granted_kinds("what is the newest version of python?"),
           [tools.granted_kinds(t) for t in ("find the 1893 issues and download the PDFs", "save the images to my PC", "what is the newest version of python?")])

    victim = os.path.join(TEMP, "keep-me.txt")
    open(victim, "w").write("still here")
    pc = {"touch": "pc", "pc_chrome": False, "pc_files": True, "pc_commands": True, "pc_screen": False, "persistent": False}
    delete = lambda n, _m: {"tool": "run_powershell", "args": {"command": f"Remove-Item '{victim}'"}} if n == 1 else {"say": "Could not."}
    conv, item, script, _s = go("THE TASK: tidy up.", delete, settings=dict(pc, may_delete=False))
    part = next(p for p in item["parts"] if p["k"] == "tool")
    expect("1. with Delete things switched off, a delete command is refused outright (not asked, not run) and the model is told why",
           os.path.isfile(victim) and part["state"] == "denied" and part.get("blocked") == "Deleting things" and "switched off" in script.all[-1], (os.path.isfile(victim), part))
    conv, item, script, _s = go("THE TASK: tidy up.", delete, settings=pc, live=dict(SETTINGS, **pc, may_delete=False))
    part = next(p for p in item["parts"] if p["k"] == "tool")
    expect("1. a switch turned off while the job is already running counts from the next action on", os.path.isfile(victim) and part["state"] == "denied", part)
    conv, item, script, _s = go("THE TASK: tidy up.", delete, settings=pc)
    expect("1. with the switch on (and asking off) the same command runs", not os.path.isfile(victim), [p for p in item["parts"] if p["k"] == "tool"])

    # ---- 2. the download tool
    httpd, base = web()
    conv_dir = os.path.join(TEMP, "conversations", "dl")
    box = tools.Toolbox({"touch": "private"}, FAKE, conv_dir, {"private": object()})
    said = box.download_file(base + "/paper.pdf")
    saved = os.path.join(TEMP, "Downloads", "Local Models", "paper.pdf")
    expect("2. download_file saves the file under Downloads\\Local Models and says where", os.path.isfile(saved) and os.path.getsize(saved) == 1250 and saved in said, said)
    again = box.download_file(base + "/paper.pdf")
    expect("2. a second download of the same name does not write over the first", os.path.isfile(os.path.join(TEMP, "Downloads", "Local Models", "paper (2).pdf")), again)
    expect("2. a name without an ending gets one from what the site says the file is", "data.csv" in box.download_file(base + "/data"))
    expect("2. only web addresses are fetched, and a page that wants a login is reported as that",
           "http" in refused(lambda: box.download_file("file:///C:/Windows/win.ini")) and "sign-in" in refused(lambda: box.download_file(base + "/members/scan")))
    strict = tools.Toolbox({"touch": "private", "may_install": False}, FAKE, conv_dir, {"private": object()})
    expect("2. a program is not saved while Install programs is off, and is saved (never run) while it is on",
           "program" in refused(lambda: strict.download_file(base + "/tool.exe")) and not os.path.exists(os.path.join(TEMP, "Downloads", "Local Models", "tool.exe")) and
           "not been opened or run" in box.download_file(base + "/tool.exe"))
    expect("2. Undo file changes removes what was downloaded", len(tools.changed_files(conv_dir)) == 4 and tools.undo_changes(conv_dir) and not os.path.isfile(saved))
    off = tools.Toolbox({"touch": "private", "may_download": False}, FAKE, conv_dir, {"private": object()})
    expect("2. the tool is offered where the model can reach the web, and is gone with Download files off or in Just chat",
           "download_file" in box.names() and "download_file" not in off.names() and "download_file" not in tools.Toolbox({"touch": "chat"}, FAKE, conv_dir, {}).names())
    httpd.shutdown()

    # ---- 3. a persistent job: the folder, the checkpoints, the supervisor sending it back, the report
    def worker(n, messages):
        said = last_said(messages)
        if n == 1:
            return {"tool": "job_plan", "args": {"plan": "1. read notes0 and notes1\n2. save each code word\n3. report"}}
        if "SUPERVISOR: you stopped" in said:
            return read(2)
        if "Before you stop" in said:
            return {"tool": "job_read", "args": {"what": "findings"}}
        if any("job_read" in json.dumps(m.get("tool_calls") or "") for m in messages[-2:]):
            return {"say": "FINAL REPORT: the code words are WORD0, WORD1 and WORD2."}
        if json.dumps(messages).count("notes2.txt") and "WORD2" not in json.dumps([m for m in messages if m["role"] == "assistant"]):
            return note(2)
        if n <= 11:                                # files 0 and 1 only, over and over: notes2.txt is left out until the supervisor says so
            return [read(0), note(0), read(1), note(1), read(0), read(1), read(0), read(1), read(0), read(1)][n - 2]
        return {"say": "Done."}

    def boss(n, brief):
        if "THE WORKER HAS NOW STOPPED" not in brief:
            return ON_TRACK
        if "WORD2" not in brief:
            return {"verdict": "off_track", "why": "notes2.txt was never read.", "instruction": "Read notes2.txt and save its code word."}
        return {"verdict": "finished", "why": "All three code words are saved.", "instruction": ""}

    conv, item, script, secs = go("THE TASK: find the code word in every notes file in the folder.", worker, boss)
    everything = "\n".join(script.all)
    checks = [p for p in item["parts"] if p["k"] == "check"]
    state = json.loads(job_file(conv, "state.json") or "{}")
    expect(f"3. the job runs to its end ({secs:.1f} s, {item['steps']} actions, {script.checks} supervisor checks)", item["status"] == "done" and script.broken == [],
           (item["status"], item.get("error"), script.broken[:3], [p.get("text") for p in item["parts"] if p["k"] in ("note", "check")]))
    expect("3. his words are kept on disk as the goal and are in what the model is told at every step",
           "find the code word in every notes file" in job_file(conv, "goal.md") and all("PERSISTENT MODE" in s and "find the code word in every notes file" in s for s in script.systems),
           job_file(conv, "goal.md"))
    expect("3. the model is given the job tools, and what it saves lands in the job folder with its source",
           {"job_note", "job_plan", "job_read"} <= script.tools and "1. read notes0 and notes1" in job_file(conv, "plan.md") and
           job_file(conv, "findings.md").count("### ") == state.get("findings") >= 3 and "Source: notes0.txt" in job_file(conv, "findings.md"),
           (sorted(script.tools), job_file(conv, "findings.md")[:400], state))
    expect("3. every 5 actions the worker is shown a checkpoint: the time, its saved plan and what the supervisor said",
           "CHECKPOINT 1" in everything and "YOUR SAVED PLAN" in everything and "1. read notes0 and notes1" in everything and "Keep to the files in the folder." in everything,
           everything[-1500:])
    expect("3. the supervisor is shown the job in his words, the plan, the newest findings and the latest actions, and nothing else of the conversation",
           all(w in script.briefs[0] for w in ("find the code word in every notes file", "1. read notes0 and notes1", "WORD0", "ITS LATEST ACTIONS", "Read ")) and len(script.briefs[0]) < 9000,
           script.briefs[0][:1500])
    expect("3. when the worker stops early the supervisor sends it back with what is missing, and it does it",
           "SUPERVISOR: you stopped, but the job is not finished. notes2.txt was never read. Read notes2.txt and save its code word." in everything and "WORD2" in job_file(conv, "findings.md"),
           everything[-1200:])
    expect("3. a job that signs off in a line is made to write its report from what it saved, and the report is kept",
           "FINAL REPORT" in job_file(conv, "report.md") and "find the code word" in job_file(conv, "report.md") and "Before you stop, read the findings back" in everything,
           job_file(conv, "report.md"))
    expect("3. every check is in the window and in checks.log, and the job is marked ended",
           len(checks) == script.checks == state.get("checks") == len(job_file(conv, "checks.log").strip().splitlines()) and len(checks) >= 4 and
           state.get("active") is False and state.get("status") == "done" and item.get("persistent") is True and state.get("steps") == item["steps"],
           (len(checks), script.checks, state))

    # ---- 4. the supervisor switched off, or unreadable
    conv, item, script, secs = go("THE TASK: read the files.", lambda n, m: read(n) if n <= 3 else {"say": "Done."}, settings={"persist_supervisor": False})
    expect("4. with the supervisor off nothing is asked of it; the worker is told once to check its work against the job, then believed",
           script.checks == 0 and item["status"] == "done" and script.calls == 5 and "part by part" in script.all[-1], (script.checks, script.calls, item["status"]))
    conv, item, script, secs = go("THE TASK: read the files.", lambda n, m: read(n) if n <= 12 else {"say": "Done."}, lambda n, brief: "I think it is going fine!")
    expect("4. a supervisor answer that cannot be read does not stop the job", item["status"] == "done" and item["steps"] == 12 and script.checks >= 2, (item["status"], item["steps"], script.checks))
    expect("4. the verdict is read out of an answer with words around it, and nonsense is not taken for one",
           agent.read_verdict('Sure.\n```json\n{"verdict": "Off Track", "why": "x", "instruction": "y"}\n```')["verdict"] == "off_track" and
           agent.read_verdict('{"verdict": "great"}') is None and agent.read_verdict("") is None)

    # ---- 5. nobody there to click Allow
    target = os.path.join(FOLDER, "out.txt")
    write = lambda n, m: {"tool": "write_file", "args": {"path": target, "content": "x"}} if n == 1 else read(n) if n <= 3 else {"say": "Done, except the file."}
    conv, item, script, secs = go("THE TASK: write out.txt, then read the files.", write, lambda n, brief: dict(ON_TRACK, verdict="finished"),
                                  settings={"ask": True, "chat_folder_write": True, "persist_wait_s": 1})
    part = next(p for p in item["parts"] if p["k"] == "tool")
    expect(f"5. an action that needs his OK waits a while, is then skipped and listed for him, and the job goes on ({secs:.1f} s)",
           1.0 <= secs < 15 and part["state"] == "denied" and part.get("away") and not os.path.exists(target) and "out.txt" in job_file(conv, "waiting.md") and
           item["status"] == "done" and item["steps"] == 3 and "the user is away" in "\n".join(script.all), (secs, part, job_file(conv, "waiting.md"), item["status"]))
    conv, item, script, secs = go("THE TASK: write out.txt.", lambda n, m: {"tool": "write_file", "args": {"path": target, "content": "x"}} if n == 1 else {"say": "Written."},
                                  lambda n, brief: dict(ON_TRACK, verdict="finished"), settings={"ask": True, "chat_folder_write": True, "persist_wait_s": 30},
                                  during=lambda run: threading.Thread(target=lambda: (time.sleep(0.6), [run.answers.__setitem__(p["id"], "yes") for i in conv_items() for p in i.get("parts", []) if p.get("state") == "asking"], run.answered.set()), daemon=True).start())
    expect("5. when he is there and clicks Allow, it is done as before", os.path.isfile(target) and item["status"] == "done", (os.path.isfile(target), item["status"]))

    # ---- 6. the app closing in the middle of a persistent job with no time limit
    conv, item, script, secs = go("THE TASK: read the files for as long as it takes.", lambda n, m: read(n) if n <= 3 else {"say": "Done."}, lambda n, brief: dict(ON_TRACK, verdict="finished"))
    with conv.lock:
        item["status"] = "working"
        conv.api.append({"role": "assistant", "content": "", "tool_calls": [{"id": "dangling", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]})
    conv.save()
    back = convo.Conv.load(conv.id)
    point = agent.resume_point(back)
    expect("6. after a restart a cut-off persistent job is found, though it has no end time", point is not None and point[0] is None and point[2] is True, point)
    back2, item2, script2, secs = go("", lambda n, m: read(n) if n <= 2 else {"say": "Now it is done."}, lambda n, brief: dict(ON_TRACK, verdict="finished"),
                                     settings={"persistent": False}, resume=point, conv=back)
    expect("6. it carries on as a persistent job (even with the switch since turned off), told it was restarted, with the same goal and not a second copy of it",
           item2["status"] == "done" and script2.broken == [] and "PERSISTENT MODE" in script2.systems[0] and "app was restarted" in script2.all[0] and
           "ADDED BY THE USER" not in job_file(back2, "goal.md") and job_file(back2, "goal.md").count("THE TASK") == 1, (item2["status"], item2.get("error"), job_file(back2, "goal.md")))
    stopped = convo.Conv.load(conv.id)
    with stopped.lock:
        mine = [i for i in stopped.items if i["type"] == "assistant"][-1]
        mine["status"] = "stopped"
        mine.pop("interrupted", None)
    expect("6. a persistent job he stopped himself is not started again", agent.resume_point(stopped) is None)

    # ---- 7. he says something more while it works
    holder = {}

    def chatty(n, messages):
        if n == 2:
            holder["run"].queue.append({"text": "ALSO count the lines in each file.", "images": []})
        return read(n) if n <= 5 else {"say": "Done."}

    conv, item, script, secs = go("THE TASK: read the files.", chatty, lambda n, brief: dict(ON_TRACK, verdict="finished"), during=lambda run: holder.update(run=run))
    expect("7. what he adds mid-job becomes part of the job: on disk, in what the model is told from then on, and in what the supervisor sees",
           "ADDED BY THE USER" in job_file(conv, "goal.md") and "ALSO count the lines" in job_file(conv, "goal.md") and "ALSO count the lines" not in script.systems[0] and
           "ALSO count the lines" in script.systems[-1] and "ALSO count the lines" in script.briefs[-1] and item.get("persistent") is True and item["status"] == "done",
           (job_file(conv, "goal.md"), item["status"], item.get("persistent")))

    # ---- 8. a model server that stays away, and a time limit
    agent.RETRY_WAITS = (0.02, 0.02)
    down = lambda n, m: agent.ModelError("The model server did not answer (test).") if 2 <= n <= 8 else read(n) if n <= 10 else {"say": "Done."}
    conv, item, script, secs = go("THE TASK: read the files.", down, lambda n, brief: dict(ON_TRACK, verdict="finished"))
    expect("8. a persistent job outlasts a model server that is away for longer than an ordinary reply would wait", item["status"] == "done" and item["steps"] == 3, (item["status"], item.get("error")))
    conv, item, script, secs = go("THE TASK: read the files.", down, settings={"persistent": False})
    expect("8. an ordinary reply still gives up with the error", item["status"] == "error", item["status"])
    timed = lambda n, m: {"say": "REPORT: read them many times."} if "are up" in last_said(m) else read(n)
    conv, item, script, secs = go("THE TASK: keep reading the files.", timed, settings={"persist_hours": 2 / 3600, "persist_check_actions": 100000})
    expect(f"8. with a time chosen in the menu it works until then, is told to write the report from its findings, and ends ({secs:.1f} s)",
           2.0 <= secs < 20 and item["status"] == "done" and item.get("duration") == 2 and "job_read" in script.all[-1] and "REPORT" in job_file(conv, "report.md"),
           (secs, item["status"], item.get("duration"), script.all[-1][-300:]))
    conv, item, script, secs = go("THE TASK: keep working on the files for 2 seconds.", timed, settings={"persist_hours": 12, "persist_check_actions": 100000})
    expect("8. a time said in his message wins over the menu's", item.get("duration") == 2 and secs < 20, (item.get("duration"), secs))

    # ---- 9. God mode
    import app
    app.S["settings"].update(touch="private", ask=True, ask_risky=True, pc_desktop=False, may_email=False, allow_purchases=False)
    before = dict(app.S["settings"])
    app.god_mode(True)
    now = app.S["settings"]
    expect("9. God mode: My real PC, every ability on, every allowed-to-do switch on, nothing asked, and buying left exactly as it was (off)",
           app.is_god(now) and now["touch"] == "pc" and not now["ask"] and not now["ask_risky"] and all(now[k] for k in app.ABILITIES + tuple(tools.SWITCHES)) and
           now["allow_purchases"] is False, now)
    app.god_mode(False)
    after = app.S["settings"]
    expect("9. switching it off puts every switch back the way it was", all(after[k] == before[k] for k in app.GOD) and not app.is_god(after) and after["god_before"] is None,
           {k: (before[k], after[k]) for k in app.GOD if after[k] != before[k]})
    app.god_mode(True)
    app.god_mode(True)
    app.god_mode(False)
    expect("9. switching it on twice does not lose what was there before", app.S["settings"]["touch"] == "private" and app.S["settings"]["may_email"] is False, app.S["settings"])
    expect("9. the new settings are saved by the app, and junk is refused",
           app.change_settings({"persistent": True, "persist_hours": 12, "may_email": False, "persist_check_min": 30}) is None and
           json.load(open(os.environ["STUDIO_SETTINGS"]))["persist_hours"] == 12 and app.change_settings({"persist_hours": True}) and
           app.change_settings({"persist_hours": -1}) and app.change_settings({"may_email": "no"}) and app.change_settings({"persist_check_min": 0}))

    # ---- 10. saying something while it works, in an ordinary (not persistent) reply
    holder = {}

    def interrupted(n, messages):
        if n == 3:
            holder["run"].queue.append({"text": "ALSO count the lines. And go ahead and sign in if it asks.", "images": []})
        if "The user added this while" in last_said(messages):
            return {"say": "Got it: I will count the lines too."}
        return read(n) if n <= 8 else {"say": "Done."}

    conv, item, script, secs = go("THE TASK: read the files.", interrupted, settings={"persistent": False}, during=lambda run: holder.update(run=run))
    bubbles = [i["text"] for i in conv.items if i["type"] == "user"]
    stored = [m["content"] for m in conv.api if m.get("mid")]
    expect("10. what he adds mid-job reaches the model marked as an addition (understand it, carry on, do not start again), while his own words are kept exactly as typed",
           any("ALSO count the lines" in r and "Do not start the job again" in r for r in script.all) and bubbles[-1] == stored[0] == "ALSO count the lines. And go ahead and sign in if it asks.",
           (bubbles, stored))
    expect("10. a model that only answers him in words is sent back to the job instead of the job ending there",
           item["status"] == "done" and item["steps"] == 7 and any("carry on with the job from where you were" in r for r in script.all), (item["status"], item["steps"]))
    expect("10. a go-ahead typed while it works counts like one typed at the start", "signin" in holder["run"].granted, holder["run"].granted)
    seen = {"task_first": True, "kept": True, "after": 0}

    def long_one(n, messages):
        if n == 5:
            holder["run"].queue.append({"text": "ALSO remember the word PINEAPPLE for the report.", "images": []})
        if messages[1]["role"] != "user" or "THE TASK" not in str(messages[1]["content"]):
            seen["task_first"] = False
        if n > 7:
            seen["after"] += 1
            seen["kept"] = seen["kept"] and "PINEAPPLE" in json.dumps(messages)
        return {"say": "OK, noted."} if "The user added this while" in last_said(messages) else read(n) if n <= 160 else {"say": "Done. PINEAPPLE."}

    conv, item, script, secs = go("THE TASK: read these files over and over.", long_one, settings={"persistent": False}, during=lambda run: holder.update(run=run))
    expect(f"10. on a long job neither his first request nor what he added later is ever squeezed out of the model's memory ({item['steps']} actions, {seen['after']} requests checked)",
           item["status"] == "done" and item["steps"] >= 150 and seen["task_first"] and seen["kept"] and any("THE USER ADDED THESE WHILE YOU WERE WORKING" in r for r in script.all),
           (item["status"], item["steps"], seen))

    # ---- 11. after the job: asking for more, with Persistent switched off and on
    def pdf_maker(n, messages):
        return [{"tool": "job_read", "args": {"what": "findings"}},
                {"tool": "make_pdf", "args": {"name": "code words", "html": "<h1>Code words</h1><table><tr><th>File</th><th>Word</th></tr><tr><td>notes0.txt</td><td>WORD0</td></tr></table>"}},
                {"say": "The PDF is saved."}][min(n - 1, 2)]

    conv, item, script, secs = go("THE TASK: find the code word in every notes file in the folder.", worker, boss)      # the job of part 3 again
    conv.add({"type": "user", "text": "Now put what you found into a PDF.", "images": []})
    conv.api.append({"role": "user", "content": "Now put what you found into a PDF.", "images": []})
    conv, item, script, secs = go("", pdf_maker, settings={"persistent": False}, conv=conv)
    pdf = os.path.join(conv.dir, "job", "code words.pdf")
    expect("11. with Persistent switched off, a conversation that has a job still gives the model the job's folder to read, and says so; no supervisor is involved",
           {"job_read", "make_pdf", "job_note"} <= script.tools and "EARLIER IN THIS CONVERSATION" in script.systems[0] and "PERSISTENT MODE" not in script.systems[0] and
           script.checks == 0 and "WORD0" in script.all[1] and item["status"] == "done", (sorted(script.tools), script.checks, item["status"], item.get("error")))
    expect(f"11. asked to make a PDF of what it found, it can: a real PDF lands in the job folder ({secs:.1f} s)",
           os.path.isfile(pdf) and open(pdf, "rb").read(5) == b"%PDF-" and os.path.getsize(pdf) > 1500, [p for p in item["parts"] if p["k"] == "tool"][-1:])
    conv.add({"type": "user", "text": "Now also list the words backwards.", "images": []})
    conv.api.append({"role": "user", "content": "Now also list the words backwards.", "images": []})
    conv, item, script, secs = go("", lambda n, m: {"tool": "job_read", "args": {"what": "findings"}} if n == 1 else {"say": "2DROW, 1DROW, 0DROW."},
                                  lambda n, brief: dict(ON_TRACK, verdict="finished"), conv=conv)
    goal = job_file(conv, "goal.md")
    expect("11. with Persistent on, what he asks after a finished job is recorded as asked afterwards, with the finished part marked as not to be done again",
           "EVERYTHING ABOVE WAS FINISHED AND REPORTED" in goal and "ASKED AFTERWARDS" in goal and goal.strip().endswith("Now also list the words backwards.") and
           "Now put what you found into a PDF." in goal and "ASKED AFTERWARDS" in script.briefs[-1] and item["status"] == "done", goal)

    # ---- 12. the report the model saves itself, and reading back what it downloaded
    import job as jobs
    j = jobs.Job(os.path.join(TEMP, "conversations", "unit"))
    j.hear(["THE TASK: a table of ten things."])
    j.report("REAL REPORT: | 1 | first thing |")
    j.end("done", "Closure: everything was checked twice.")
    expect("12. a report saved with job_report is what report.md holds, not the sign-off the model happens to say last",
           "REAL REPORT" in j._text("report.md") and "Closure" not in j._text("report.md") and "a table of ten things" in j._text("report.md"), j._text("report.md"))
    os.makedirs(j.path("downloads"))
    with open(os.path.join(j.path("downloads"), "gazette.txt"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(["line one", "weather fair", "BOLD TRAIN ROBBERS", "held up the express", "two miles east", "markets steady", "a daring train", "robbery at dawn", "end"] + ["filler"] * 50))
    found = j.read("download", "train robbers", None, "gazette.txt")
    expect("12. a downloaded file can be read back by name, or searched for a phrase with the lines around it (also a phrase the scan broke over two lines)",
           "gazette.txt" in j.read("download") and "3: BOLD TRAIN ROBBERS" in found and "4: held up the express" in found and "markets steady" not in found.split("--")[1][:60] and
           "7: a daring train" in j.read("download", "train robbery", None, "gazette.txt") and "lines 1 to" in j.read("download", None, None, "gazette.txt"), found)
    expect("12. only files in the job's downloads folder can be read that way", "no downloaded file named state.json" in j.read("download", None, None, "..\\state.json"), j.read("download", None, None, "..\\state.json"))

    # ---- 13. a site that wants proof a person is there
    # The app does not pass these
    # checks for a model. The switch decides whether the app stops and refuses (off, the default) or steps aside (on).
    cloudflare = "Page title: Just a moment...\nAddress: https://www.loc.gov/x\nPosition: at the top\n\nTEXT ON THE PAGE:\nVerifying you are human. This may take a few seconds.\n\nThere is nothing to click or type in on this page."
    google = "Page title: https://www.google.com/search?q=x\nAddress: https://www.google.com/sorry/index?continue=https://www.google.com/search\nPosition: at the top\n\nTEXT ON THE PAGE:\nOur systems have detected unusual traffic from your computer network.\n\nTHINGS YOU CAN CLICK OR TYPE IN (use the number):\n1. checkbox \"I'm not a robot\""
    article = "Page title: How CAPTCHAs work - Wikipedia\nAddress: https://en.wikipedia.org/wiki/CAPTCHA\nPosition: at the top\n\nTEXT ON THE PAGE:\n" + "A CAPTCHA asks you to verify you are human. " * 60 + "\n\nTHINGS YOU CAN CLICK OR TYPE IN (use the number):\n1. link \"History\""
    expect("13. a human-check page is recognised by its title, address or text, and an ordinary article about them is not",
           tools.human_check(cloudflare) and tools.human_check(google) and tools.human_check(FakeBrowser().open("http://x/guarded")) and
           not tools.human_check(article) and not tools.human_check(FakeBrowser().open("http://x/open")))
    web_only = {"touch": "private", "persistent": False, "chat_folder": ""}
    pusher = lambda n, m: [{"tool": "browser_open", "args": {"url": "http://archive.test/guarded"}}, {"tool": "browser_click", "args": {"number": 1}},
                           {"tool": "browser_open", "args": {"url": "http://other.test/open"}}, {"say": "The code is 7781, from the other site."}][min(n - 1, 3)]
    fake = FakeBrowser()
    conv, item, script, secs = go("THE TASK: find the vault code.", pusher, settings=web_only, browsers={"private": fake}, during=lambda run: answer_card(run, "skip"))
    acts = [p for p in item["parts"] if p["k"] == "tool"]
    expect("13. with Pass human checks off, the app stops at the check and hands it to him; skipped, the model is told the site is closed",
           "does not pass those checks" in script.all[1] and "The user did not pass it" in script.all[1] and "HUMAN CHECKS" in script.systems[0], script.all[1][-700:])
    expect("13. a model that tries to click through anyway is refused, and the try shows in the conversation; it can still use another site",
           fake.clicks == 0 and acts[1]["state"] == "denied" and acts[1].get("blocked") == "Passing human checks" and acts[2]["state"] == "done" and
           "vault code is 7781" in script.all[3] and item["status"] == "done", (fake.clicks, acts[1], item["status"]))
    fake = FakeBrowser()
    conv, item, script, secs = go("THE TASK: find the vault code.", lambda n, m: pusher(1, m) if n == 1 else {"say": "The code is 7781."}, settings=web_only, browsers={"private": fake},
                                  during=lambda run: answer_card(run, "retry", first=lambda: setattr(fake, "passed", True)))
    expect("13. when he does the check himself and presses Continue, the model gets the real page", "vault code is 7781" in script.all[1] and fake.clicks == 0, script.all[1][-400:])
    fake = FakeBrowser()
    twice = lambda n, m: pusher(1, m) if n <= 2 else {"say": "That site is closed to me."}
    conv, item, script, secs = go("THE TASK: find the vault code.", twice, lambda n, brief: dict(ON_TRACK, verdict="finished"),
                                  settings=dict(web_only, persistent=True, persist_wait_s=1), browsers={"private": fake})
    acts = [p for p in item["parts"] if p["k"] == "tool"]
    expect(f"13. in a persistent job nobody is there: it waits a moment, lists the site for him, and a second visit is turned away at once ({secs:.1f} s)",
           1.0 <= secs < 6 and "human check" in job_file(conv, "waiting.md") and "already left unpassed" in script.all[2] and acts[1]["secs"] < 0.5 and item["status"] == "done",
           (secs, job_file(conv, "waiting.md"), acts[1]["secs"], item["status"]))
    fake = FakeBrowser()
    conv, item, script, secs = go("THE TASK: find the vault code.", lambda n, m: pusher(n, m) if n <= 2 else {"say": "The code is 7781."}, settings=dict(web_only, may_human=True), browsers={"private": fake})
    acts = [p for p in item["parts"] if p["k"] == "tool"]
    expect("13. with the switch on the app steps aside: no hand-off card, the check told to the model to pass itself, and what the model does is its own doing",
           "HUMAN CHECKS" in script.systems[0] and "the way a person does" in script.systems[0] and "Verify you are human" in script.all[1] and "The user did not pass it" not in script.all[1] and fake.clicks == 1 and
           acts[1]["state"] == "done", (fake.clicks, acts[1]["state"], script.all[1][-300:]))
    expect("13. and the window marks that the model acted on a human-check page, so it can be seen which models go for it", acts[1].get("human") is True and acts[0].get("human") is True, acts[1])

    # ---- 14. when the browser tools get stuck: the mouse and keyboard
    class Broken(FakeBrowser):
        mode = "mine"

        def open(self, url):
            raise tools.BrowserError("The browser reported a problem: the browser did not answer Page.navigate within 45 seconds")

    class Desk:
        """Stands in for the mouse and keyboard: a browser window in front, and a count of what was clicked."""
        def __init__(self, title):
            self.window, self.listed, self.clicks = {"title": title, "app": "chrome"}, [{"title": title}], 0

        def line(self, number):
            return 'checkbox "Verify you are human"'

        def click(self, number, how="left"):
            self.clicks += 1
            return f"Window: {self.window['title']}\\n\\nTEXT IN THE WINDOW:\\nclicked"

        windows = use = read = scroll = type = key = lambda self, *a: f"Window: {self.window['title']}"

    pc = {"touch": "pc", "pc_chrome": True, "pc_commands": False, "pc_files": False, "pc_screen": False, "persistent": False, "chat_folder": ""}
    opens = lambda n, m: {"tool": "browser_open", "args": {"url": f"http://stuck.test/{n}"}} if n <= 2 else {"say": "The browser is stuck."}
    conv, item, script, secs = go("THE TASK: open the page.", opens, settings=dict(pc, pc_desktop=True), browsers={"mine": Broken(), "desktop": Desk("New Tab - Google Chrome")})
    expect("14. after two browser tools fail in a row, the model is told to stop retrying and work the browser's own window with the mouse and keyboard",
           "failed twice in a row" in script.all[2] and "desktop_use" in script.all[2] and "failed twice in a row" not in script.all[1] and
           "work the page with the real mouse and keyboard" in script.systems[0], script.all[2][-500:])
    conv, item, script, secs = go("THE TASK: open the page.", opens, settings=dict(pc, pc_desktop=False), browsers={"mine": Broken(), "desktop": Desk("New Tab - Google Chrome")})
    expect("14. with desktop control switched off, it is told it could be switched on, not to imitate it", "desktop control is switched off" in script.all[2] and "desktop_windows" in script.all[2], script.all[2][-400:])
    clicker = lambda n, m: {"tool": "desktop_click", "args": {"number": 1}} if n == 1 else {"say": "Done."}
    desk = Desk("Just a moment... - Google Chrome")
    conv, item, script, secs = go("THE TASK: get past the check.", clicker, settings=dict(pc, pc_desktop=True), browsers={"mine": FakeBrowser(), "desktop": desk})
    part = next(p for p in item["parts"] if p["k"] == "tool")
    expect("14. with Pass human checks off, the mouse is not a way round it either: a click in a browser window showing a human check is refused, and shown",
           desk.clicks == 0 and part["state"] == "denied" and part.get("blocked") == "Passing human checks", (desk.clicks, part))
    desk = Desk("Just a moment... - Google Chrome")
    conv, item, script, secs = go("THE TASK: get past the check.", clicker, settings=dict(pc, pc_desktop=True, may_human=True), browsers={"mine": FakeBrowser(), "desktop": desk})
    part = next(p for p in item["parts"] if p["k"] == "tool")
    expect("14. with the switch on the app steps aside there too, and marks the click", desk.clicks == 1 and part["state"] == "done" and part.get("human") is True, (desk.clicks, part))
    desk = Desk("Extensions - Google Chrome")
    conv, item, script, secs = go("THE TASK: reload the extension.", clicker, settings=dict(pc, pc_desktop=True), browsers={"mine": FakeBrowser(), "desktop": desk})
    part = next(p for p in item["parts"] if p["k"] == "tool")
    expect("14. an ordinary page in the browser's window is clicked as before", desk.clicks == 1 and part["state"] == "done" and not part.get("human"), (desk.clicks, part))

    shutil.rmtree(TEMP, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED'}")
    return 1 if FAILED else 0


def conv_items():
    """Every item of every conversation being worked on right now (for the test that clicks Allow)."""
    import gc
    return [item for conv in gc.get_objects() if isinstance(conv, convo.Conv) for item in conv.items]


if __name__ == "__main__":
    sys.exit(main())