"""Does the engine tell a model what it needs to know to stop going round the same web pages? No model needed.

    python -I tests\\test_web_memory.py        (from the app's folder)

the user, 2026-12-21, watching a one-hour Persistent job: "it continuously opens up bad gateways and does the same searches
over and over". The log of that job showed why: a 502 page came back as an ordinary page, nothing counted a site's
failures, nothing remembered which addresses had been opened (the one guard needed the identical call three times in a
row; 41 of 43 re-opens had other actions in between), and the folded log cut every address at 110 characters. Checked here,
against a real hidden Chrome and two made-up sites (one healthy, one that answers 502):
  A. a page that is the site's error page says so, with the real HTTP status;
  B. a site that keeps failing is named after two failures and left alone for a while after three, without that counting
     as the browser being broken; other sites are not affected; it is tried again when the pause is over;
  C. an address or a search opened before in the job is opened again, with a line saying when it was opened before;
  D. the folded log keeps the whole address and the server's answer.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
import agent  # noqa: E402
import browser  # noqa: E402
import convo  # noqa: E402
import models  # noqa: E402

try:
    import webmemory  # noqa: E402
except ImportError:
    webmemory = None

FAILED = []
TEMP = tempfile.mkdtemp(prefix="studio-webmem-")
convo.ROOT = os.path.join(TEMP, "conversations")
FAKE = {"id": "fake", "label": "Fake", "model": "fake", "base": "http://127.0.0.1:1/v1", "provider": "x", "context": 131072, "eyes": False}
models.find = lambda _id: FAKE
models.prepare = lambda *a, **k: None
models.loaded = lambda: [{"id": "fake", "state": "ready"}]
models.fast_params = lambda model: {}
SETTINGS = {"model": "fake", "thinking": "on", "touch": "private", "ask": False, "ask_risky": False, "instructions": ""}


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:700]}"), flush=True)
    if not ok:
        FAILED.append(label)


class Site:
    """A tiny website. `down` = every page answers 502 Bad Gateway, as crt.sh did; /missing/... is always a 404."""

    def __init__(self, down=False):
        self.down, self.hits = down, []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                if self.path == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                    return
                site.hits.append(self.path)
                if site.down:
                    code, title, body = 502, "502 Bad Gateway", "<center><h1>502 Bad Gateway</h1></center><hr><center>nginx</center>"
                elif self.path.startswith("/missing"):
                    code, title, body = 404, "No such page", "<h1>Nothing here</h1><p>That page does not exist.</p>"
                elif self.path == "/tall":             # one entry about 3.5 screens down, one about 12.5 screens down
                    code, title, body = 200, "Long register", ("<p>Top of the register.</p><div style='height:350vh'></div><p>Entry MIDWAY-77 is here.</p>"
                                                               "<div style='height:900vh'></div><p>Entry FARDOWN-88 is here.</p>")
                elif self.path == "/medium":           # the whole page is about 2.6 screens
                    code, title, body = 200, "Short register", "<p>Top of the register.</p><div style='height:250vh'></div><p>Entry LASTLINE-66 is here.</p>"
                elif self.path == "/wordy":            # about 32,000 characters of text in one block
                    code, title, body = 200, "Wordy page", "<p>" + " ".join(f"word{n}" for n in range(4000)) + "</p>"
                else:
                    code, title, body = 200, "Records office", f"<h1>Records office</h1><p>The record for {self.path} is number 4471.</p><a href='/next'>Next record</a>"
                html = f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head><body>{body}</body></html>".encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


class Script:
    """Stands in for agent.chat: plays a list of moves and keeps every tool result the engine handed back."""

    def __init__(self, moves, supervisor=None):
        self.moves, self.calls, self.results, self.supervisor = moves, 0, [], supervisor
        self.briefs, self.checks_at, self.heard = [], [], []      # what the supervisor was shown, after how many worker requests, and what the worker was told

    def __call__(self, base, body, run, on_delta):
        info = {"usage": {"completion_tokens": 5, "total_tokens": 100}, "finish": "stop", "reasoning": "", "timings": {}, "seconds": 0.01}
        if str(body["messages"][0]["content"]).startswith("You are the supervisor"):
            self.briefs.append(body["messages"][1]["content"])
            self.checks_at.append(self.calls)
            return {"role": "assistant", "content": json.dumps(self.supervisor(body["messages"][1]["content"]))}, info
        self.calls += 1
        last = body["messages"][-1]
        if last["role"] == "tool":
            self.results.append(str(last["content"]))
        elif last["role"] == "user":
            self.heard.append(str(last["content"]))
        move = self.moves[self.calls - 1] if self.calls <= len(self.moves) else {"say": "Done."}
        if callable(move):
            move = move()
        message = {"role": "assistant", "content": move.get("say", "")}
        if move.get("tool"):
            message["tool_calls"] = [{"id": f"c{self.calls}", "type": "function", "function": {"name": move["tool"], "arguments": json.dumps(move["args"])}}]
        return message, {"usage": {"completion_tokens": 5, "total_tokens": 100}, "finish": "stop", "reasoning": "", "timings": {}, "seconds": 0.01}


def go(moves, browsers, settings=None, supervisor=None):
    conv = convo.Conv()
    conv.add({"type": "user", "text": "THE TASK: look the records up.", "images": []})
    conv.api.append({"role": "user", "content": "THE TASK: look the records up.", "images": []})
    script = Script(moves, supervisor)
    agent.chat = script
    run = agent.Run()
    worker = threading.Thread(target=agent.reply, args=(conv, dict(SETTINGS, **(settings or {})), browsers, run), daemon=True)
    worker.start()
    worker.join(180)
    item = [i for i in conv.items if i["type"] == "assistant"][-1]
    return conv, item, script


def main():
    good, bad = Site(), Site(down=True)
    profile = tempfile.mkdtemp(prefix="studio-chrome-")
    b = browser.Browser("private", headless=True, profile=profile)
    open_ = lambda url: {"tool": "browser_open", "args": {"url": url}}
    try:
        # ---- A. the real answer of the server is on the page the model gets
        page = b.open(bad.base + "/certs?q=example")
        expect("A. a 502 page says the server answered HTTP 502, in its first lines", "Server answer: HTTP 502" in "\n".join(page.splitlines()[:4]), page[:400])
        page = b.open(good.base + "/missing/page")
        expect("A. a page that does not exist says HTTP 404", "Server answer: HTTP 404" in "\n".join(page.splitlines()[:4]), page[:400])
        page = b.open(good.base + "/record/1")
        expect("A. a page that loaded properly has no such line, and its text is there", "Server answer" not in page and "number 4471" in page, page[:400])
        expect("A. the address is still the second line (Clear and the human-check gate read it there)", page.splitlines()[1].startswith("Address: "), page[:200])

        # ---- F. how much of a page one open hands over (it was what is on screen plus 1.5 screens, 4,500 characters at most;
        #         in the job above 190 of 298 pages had more below, and on 108 of those the model left without scrolling)
        page = b.open(good.base + "/tall")
        where = next((line for line in page.splitlines()[:5] if line.startswith("Position: ")), "")
        expect("F. text 3.5 screens down the page is handed over with the open", "MIDWAY-77" in page, page[:500])
        expect("F. text 12 screens down is not, and the page says to scroll for it", "FARDOWN-88" not in page and "browser_scroll down" in where, where)
        page = b.open(good.base + "/medium")
        where = next((line for line in page.splitlines()[:5] if line.startswith("Position: ")), "")
        expect("F. a page of under six screens is handed over whole, and says there is nothing more to scroll for",
               "LASTLINE-66" in page and "to the end of the page" in where and "browser_scroll" not in where, where + " | " + page[-200:])
        page = b.open(good.base + "/wordy")
        text = page.split("TEXT ON THE PAGE", 1)[-1].split("\n", 1)[-1].split("\n\n")[0]
        expect(f"F. a very wordy page is cut at 8,000 characters, not 4,500, and says it was cut ({len(text):,} characters)",
               4500 < len(text) <= 8000 and "cut short" in page and "browser_scroll down" in page.split("TEXT ON THE PAGE")[0], (len(text), page[:300]))

        # ---- E. the supervisor is called in as soon as the engine sees the worker going round, not 40 actions later
        persistent = {"persistent": True, "persist_check_actions": 1000, "persist_check_min": 1000, "persist_hours": 0}
        ruling = lambda brief: ({"verdict": "finished", "why": "Nothing is left.", "instruction": ""} if "THE WORKER HAS NOW STOPPED" in brief
                                else {"verdict": "stuck", "why": "It is opening the same two records.", "instruction": "Open record 3 instead."})
        round_and_round = [{"tool": "browser_open", "args": {"url": good.base + f"/record/{1 + n % 2}"}} for n in range(16)] + [{"say": "Done."}]
        conv, item, script = go(round_and_round, {"private": b}, settings=persistent, supervisor=ruling)
        early = [at for at, brief in zip(script.checks_at, script.briefs) if "THE WORKER HAS NOW STOPPED" not in brief]
        expect("E. the scripted persistent job ran its 16 actions to the end", item["status"] == "done" and item["steps"] == 16, (item["status"], item["steps"], item.get("error")))
        expect("E. going back and forth between two pages brings the supervisor in after 9 actions, and again after 16 (the routine check was 1,000 actions away)",
               early == [9, 16], (early, script.checks_at))
        expect("E. the supervisor is shown the app's own count of what was opened again", bool(script.briefs) and "the app's own count: 6 of its last" in script.briefs[0]
               and "/record/1" in script.briefs[0], (script.briefs or [""])[0][-700:])
        expect("E. what the supervisor says reaches the worker at once", any("SUPERVISOR (stuck): It is opening the same two records. Open record 3 instead." in said for said in script.heard),
               [said[:200] for said in script.heard])
        log_file = os.path.join(conv.dir, "job", "checks.log")
        checks = open(log_file, encoding="utf-8").read() if os.path.isfile(log_file) else ""
        expect("E. the job's own record of checks says why this one was made", "going round the same pages" in checks, checks[:400])
        steady = [{"tool": "browser_open", "args": {"url": good.base + f"/record/{n}"}} for n in range(30, 46)] + [{"say": "Done."}]
        conv, item, script = go(steady, {"private": b}, settings=persistent, supervisor=ruling)
        early = [at for at, brief in zip(script.checks_at, script.briefs) if "THE WORKER HAS NOW STOPPED" not in brief]
        expect("E. a job that opens a new page each time is left to get on with it", item["steps"] == 16 and early == [], (item["steps"], early))

        # ---- B and C. the engine, with a scripted model
        if webmemory:
            webmemory.PAUSE_S = 2                    # the real pause is minutes
        heal = lambda: (setattr(bad, "down", False), time.sleep(2.5), open_(bad.base + "/certs?q=one"))[2]
        moves = [open_(bad.base + "/certs?q=one"),          # 1  fails (1 in a row)
                 open_(good.base + "/record/1"),            # 2  fine
                 open_(bad.base + "/certs?q=two"),          # 3  fails (2 in a row): named
                 open_(good.base + "/record/2"),            # 4  fine
                 open_(bad.base + "/certs?q=one"),          # 5  fails (3 in a row): left alone from here
                 open_(bad.base + "/certs?q=three"),        # 6  not opened
                 open_(good.base + "/record/1"),            # 7  fine, and opened before at step 2
                 open_(bad.base + "/certs?q=four"),         # 8  not opened
                 heal,                                      # 9  the pause is over and the site is back: opened
                 open_(bad.base + "/certs?q=five"),         # 10 fine
                 {"say": "Done."}]
        conv, item, script = go(moves, {"private": b})
        r = script.results + [""] * 12
        notes = [p["text"] for p in item["parts"] if p["k"] == "note"]
        expect("B. the scripted job ran all ten actions to the end", item["status"] == "done" and item["steps"] == 10, (item["status"], item["steps"], item.get("error"), notes))
        expect("B. one failure alone adds nothing beyond the server's answer", "Server answer: HTTP 502" in r[0] and "NOTE" not in r[0], r[0][-400:])
        expect("B. the second failure in a row names the site and says the fault is at its end",
               "failed 2 times in a row" in r[2] and bad.base.split("//")[1] in r[2] and "steps 1 and 3" in r[2], r[2][-500:])
        expect("B. the third failure says the site is being left alone, and until when", "failed 3 times in a row" in r[4] and "left alone until" in r[4], r[4][-500:])
        expect("B. after that the site is not loaded again: the model is told, and the site sees no request",
               r[5].startswith("Not opened") and r[7].startswith("Not opened") and not any("three" in h or "four" in h for h in bad.hits), (r[5][:300], bad.hits))
        expect("B. being left alone is not counted as the browser failing", not any("browser tools have now failed" in x for x in r) and
               all(p.get("state") == "done" for p in item["parts"] if p["k"] == "tool" and "q=three" in p.get("line", "")),
               [(p.get("line"), p.get("state")) for p in item["parts"] if p["k"] == "tool"])
        expect("B. a healthy site is not affected", "number 4471" in r[1] and "number 4471" in r[3] and "number 4471" in r[6], r[6][:300])
        expect("B. when the pause is over the site is tried again, and a good answer clears its record",
               "number 4471" in r[8] and "number 4471" in r[9] and "in a row" not in r[9] and "Not opened" not in r[9], (r[8][:300], r[9][-300:]))
        expect("C. an address opened before in the job is opened again, with a line saying at which step",
               "number 4471" in r[6] and "opened this address 1 time before in this job (step 2)" in r[6], r[6][-400:])
        expect("C. an address opened for the first time carries no such line", "before in this job" not in r[1] and "before in this job" not in r[3], r[3][-300:])
        detail = next((p.get("detail", "") for p in item["parts"] if p["k"] == "tool" and "q=two" in p.get("line", "")), "")
        expect("B. what the model was told is in the window's detail for that action too", "failed 2 times in a row" in detail, detail[-300:])
    finally:
        b.close(quit_browser=True)
        good.stop()
        bad.stop()
        shutil.rmtree(profile, ignore_errors=True)

    # ---- the memory by itself, with a clock the test moves
    if not webmemory:
        expect("B/C. there is a web memory in the engine (webmemory.py)", False, "no such module")
    else:
        webmemory.PAUSE_S = 300
        now = [1000.0]
        mem = webmemory.WebMemory(clock=lambda: now[0])
        page = lambda title, address, code=0: f"Page title: {title}\nAddress: {address}\n" + (f"Server answer: HTTP {code} (x)\n" if code else "") + "Position: at the top\n\nTEXT ON THE PAGE:\nshort"
        said = []
        for step in (1, 2, 3):
            said.append(mem.after("browser_open", {"url": f"https://crt.sh/?q=a{step}"}, page("502 Bad Gateway", "https://crt.sh/", 502), "done", step))
        expect("B. three failures: silent, named, then left alone", said[0] == "" and "2 times in a row" in said[1] and "left alone until" in said[2], said)
        expect("B. during the pause an open of that site is refused, and another site is not", str(mem.before("browser_open", {"url": "crt.sh/?q=zz"}) or "").startswith("Not opened")
               and mem.before("browser_open", {"url": "https://example.org/"}) is None, mem.before("browser_open", {"url": "crt.sh/?q=zz"}))
        expect("B. only opening a page is ever refused", mem.before("browser_click", {"number": 3}) is None and mem.before("read_file", {"path": "crt.sh"}) is None)
        now[0] += 301
        expect("B. after the pause it may be tried again", mem.before("browser_open", {"url": "https://crt.sh/?q=zz"}) is None)
        again = mem.after("browser_open", {"url": "https://crt.sh/?q=zz"}, page("502 Bad Gateway", "https://crt.sh/", 502), "done", 9)
        now[0] += 301
        expect("B. a site still down after its pause gets a longer one (10 minutes, not 5)", "4 times in a row" in again and mem.before("browser_open", {"url": "https://crt.sh/"}) is not None, again)
        now[0] += 301
        mem.after("browser_open", {"url": "https://crt.sh/?q=ok"}, page("crt.sh | example", "https://crt.sh/?q=ok"), "done", 12)
        one = mem.after("browser_open", {"url": "https://crt.sh/?q=b"}, page("502 Bad Gateway", "https://crt.sh/", 502), "done", 13)
        expect("B. one good answer clears the count", one == "" and mem.before("browser_open", {"url": "https://crt.sh/"}) is None, one)

        mem = webmemory.WebMemory(clock=lambda: now[0])
        outage = mem.after("browser_open", {"url": "https://web.archive.org/web/2026/https://example.com/"},
                           page("Internet Archive: Temporarily Offline", "https://web.archive.org/web/2026/https://example.com/"), "done", 1)
        outage2 = mem.after("browser_open", {"url": "https://web.archive.org/web/2026/https://example.com/"},
                            page("Internet Archive: Temporarily Offline", "https://web.archive.org/web/2026/https://example.com/"), "done", 2)
        expect("B. an outage page that does not send an error status is still counted, by its title", "2 times in a row" in outage2, (outage, outage2))
        limited = [mem.after("browser_open", {"url": f"https://api.example.net/v1?n={n}"}, page("", "https://api.example.net/v1", 429), "done", n) for n in (3, 4)]
        expect("B. \"too many requests\" (429) counts as the site failing", "2 times in a row" in limited[1], limited)
        long_read = "Page title: 502 Bad Gateway: what it means and how to fix it\nAddress: https://blog.example.com/502\nPosition: at the top\n\nTEXT ON THE PAGE:\n" + "words " * 600
        article = [mem.after("browser_open", {"url": f"https://blog.example.com/502?p={n}"}, long_read, "done", 10 + n) for n in (1, 2, 3)]
        expect("B. an ordinary article about 502 errors is not mistaken for an outage", article == ["", "", ""], article)
        gone = [mem.after("browser_open", {"url": f"https://haveibeenpwned.com/Breach/Guess{n}"}, page("404 Error", "https://haveibeenpwned.com/x", 404), "done", 20 + n) for n in (1, 2, 3)]
        expect("B. three addresses in a row that do not exist are pointed out, and the site is not paused for it",
               gone[0] == "" and gone[1] == "" and "3 addresses in a row" in gone[2] and mem.before("browser_open", {"url": "https://haveibeenpwned.com/"}) is None, gone)

        mem = webmemory.WebMemory(clock=lambda: now[0])
        results = page('"jsmith1987" at DuckDuckGo', "https://duckduckgo.com/?q=%22jsmith1987%22&ia=web")
        first = mem.after("browser_open", {"url": "https://duckduckgo.com/?q=%22jsmith1987%22"}, results, "done", 4)
        same = mem.after("browser_open", {"url": "https://www.duckduckgo.com/?q=%22JSmith1987%22&ia=web"}, results, "done", 30)
        other = mem.after("browser_open", {"url": "https://duckduckgo.com/?q=%22jsmith1987%22+site%3Agithub.com"}, results, "done", 31)
        expect("C. the same search words on the same search engine count as the same search, whatever else is in the address",
               first == "" and "run this search" in same and "step 4" in same and other == "", (first, same, other))
        third = mem.after("browser_open", {"url": "https://duckduckgo.com/?q=%22jsmith1987%22"}, results, "done", 40)
        expect("C. the count and the steps are right the third time", "2 times before" in third and "steps 4 and 30" in third, third)
        expect("C. a page reached by a click is not counted as opened", mem.after("browser_click", {"number": 2}, results, "done", 41) == "")

        # going round: the count the engine keeps for the supervisor
        has_count = hasattr(webmemory.WebMemory, "going_round")
        expect("E. the memory keeps a count of going round (WebMemory.going_round)", has_count)
        if has_count:
            ok_page = page("Records office", "https://records.example/")

            def act(mem, name, url=None, result=ok_page, step=[0]):
                step[0] += 1
                args = {"url": url} if url else {"number": 1, "text": "x"}
                if mem.before(name, args) is None:
                    mem.after(name, args, result, "done", step[0])

            mem = webmemory.WebMemory(clock=lambda: now[0])
            for n in range(8):
                act(mem, "browser_open", f"https://records.example/{n % 2}")
            expect("E. a re-open made in the very last action is not counted yet (the next action may be typing into it)", mem.going_round() == "", mem.going_round())
            act(mem, "browser_open", "https://records.example/0")
            expect("E. six opens of something already opened, inside twenty actions, count as going round", "6 of its last" in mem.going_round(), mem.going_round())
            mem.checked()
            expect("E. once the supervisor has looked, the count starts again", mem.going_round() == "")
            mem = webmemory.WebMemory(clock=lambda: now[0])
            for n in range(12):                       # the same form, used each time: Have I Been Pwned was opened 12 times that way
                act(mem, "browser_open", "https://lookup.example/")
                act(mem, "browser_type")
            expect("E. going back to a page to type something else into it is not going round", mem.going_round() == "", mem.going_round())
            mem = webmemory.WebMemory(clock=lambda: now[0])
            for n in range(40):                       # one repeat in every five actions
                act(mem, "browser_open", "https://records.example/again" if n % 5 == 0 else f"https://records.example/new{n}")
            expect("E. an occasional second look at a page is not going round", mem.going_round() == "", mem.going_round())
            mem = webmemory.WebMemory(clock=lambda: now[0])
            for n in range(9):
                act(mem, "browser_open", f"https://crt.example/?id={n}", page("502 Bad Gateway", "https://crt.example/", 502))
            expect("E. hammering a site that is down counts as going round, opened or not", "keeps failing" in mem.going_round(), mem.going_round())

    # ---- G. the browsing guide in what the model is told. It is guidance, so the Plain model switch leaves it out.
    import tools  # noqa: E402
    stub = type("StubBrowser", (), {"mode": "private"})()
    told = lambda settings: agent.system_prompt(FAKE, settings, tools.Toolbox(settings, FAKE, TEMP, {"private": stub, "mine": stub}))
    browsing = told({"touch": "private"})
    expect("G. with a browser, the model is told how to browse well: read on when more is below, follow results, heed the app's notes",
           "BROWSING WELL" in browsing and "more is below" in browsing and "Server answer: HTTP" in browsing and "site: filter" in browsing, browsing[-1500:])
    expect("G. the guide's numbers are the browser's real ones", f"{browser.TEXT_SCREENS} screens" in browsing.replace("five", str(browser.TEXT_SCREENS))
           and f"{browser.TEXT_CHARS:,} characters" in browsing, browsing[-1500:])
    expect("G. with no commands and no desktop control it says nothing about PowerShell or the real mouse",
           "run_powershell" not in browsing.split("BROWSING WELL")[-1] and "real mouse" not in browsing.split("BROWSING WELL")[-1], browsing.split("BROWSING WELL")[-1])
    on_pc = told({"touch": "pc", "pc_chrome": True, "pc_private": True, "pc_commands": True})
    expect("G. on My real PC it also says when a PowerShell web request is the better tool and when the browser is",
           "run_powershell" in on_pc.split("BROWSING WELL")[-1].split("\n\n")[0], on_pc.split("BROWSING WELL")[-1][:1500])
    # the run of 2026-12-22 00:21: 8.6 of its 14.2 minutes went by inside PowerShell commands, most of it the model's own waits and
    # retry loops against a site that was answering 503; and it left ten helper files loose in the user's home folder
    expect("G. it is told not to put waits or retry loops for a failing site into a command", "waits or retry loops" in on_pc.split("BROWSING WELL")[-1].split("\n\n")[0])
    import job as jobs  # noqa: E402
    the_job = jobs.Job(os.path.join(TEMP, "a-conversation"))
    pc = {"touch": "pc", "pc_chrome": True, "pc_private": True, "pc_commands": True, "persistent": True}
    in_job = agent.system_prompt(FAKE, pc, tools.Toolbox(pc, FAKE, TEMP, {"private": stub, "mine": stub}, job=the_job))
    expect("G. in a Persistent job its helper scripts and saved pages are pointed at the job's folder, not the home folder",
           the_job.dir in in_job.split("BROWSING WELL")[-1].split("\n\n")[0] and the_job.dir not in on_pc, in_job.split("BROWSING WELL")[-1][:1800])
    expect("G. the Plain model switch leaves the guide out", "BROWSING WELL" not in told({"touch": "private", "plain": True}))
    expect("G. with no browser there is no guide", "BROWSING WELL" not in told({"touch": "chat"}))

    # ---- D. the folded log
    conv = convo.Conv()
    conv.api.append({"role": "user", "content": "THE TASK: search.", "images": []})
    stem = "https://duckduckgo.com/?q=%22jsmith1987%40example.com%22+OR+%22555-0100%22+OR+%22jsmith1987%22+password+leak+site%3A"
    for n in range(40):
        url = stem + f"site{n}.example"
        conv.api.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"k{n}", "type": "function", "function": {"name": "browser_open", "arguments": json.dumps({"url": url})}}]})
        conv.api.append({"role": "tool", "tool_call_id": f"k{n}", "name": "browser_open",
                         "content": f"Page title: 502 Bad Gateway\nAddress: {url}\nServer answer: HTTP 502 (Bad Gateway). This is the site's error page.\nPosition: at the top\n\nTEXT ON THE PAGE:\n" + "x" * 900})
    agent.trim_history(conv, {"context": 4000}, 0)
    log = next((m for m in conv.api if m.get("log")), None)
    text = (log or {}).get("content", "")
    folded = (log or {}).get("steps", 0)
    expect(f"D. the old steps were folded into a log ({folded} of 40)", folded >= 10, (folded, len(conv.api)))
    expect("D. the log keeps each address whole, so two long searches can be told apart",       # the newest folded lines; the oldest are dropped when room runs out
           f"site%3Asite{folded - 1}.example" in text and f"site%3Asite{folded - 2}.example" in text, text[:600])
    expect("D. the log says what the server answered, not only the page's title", text.count("HTTP 502") >= min(folded, 10), text[:600])

    shutil.rmtree(TEMP, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
