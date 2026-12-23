"""What the engine remembers, during one reply (one job), about the web pages the model opened.

the user, 2026-12-21, watching a one-hour Persistent job: "it continuously opens up bad gateways and does the same searches
over and over". That job's log: 263 page opens in 422 actions; crt.sh answered 502 on 8 opens and the Internet Archive was
offline for 13, and the model kept going back to both; one Wayback address was opened 10 times; 10 searches were run more
than once. The engine's only guard was "the identical call three times in a row", which never fired, because other actions
came in between.

Nothing here is a rule put in the prompt (he wants a model to behave in this app as it does bare). These are facts the
model had no way to know, added to the result of the open they belong to:
  - this site has now failed N times in a row in this job;
  - you have opened this address (or run this search) before, at these steps;
  - N addresses in a row on this site did not exist.
And one thing the engine does by itself: a site that failed three times in a row is not loaded again for a few minutes
(longer each time it is still down after its pause). The model is told so, and other sites are not affected.

Only browser_open is counted: it is how a model goes to a site (263 of the 308 browser actions in that job). The memory
lasts for one reply; a job carried on after the app restarts starts with an empty one.
"""
import re
import time
import urllib.parse

PAUSE_AFTER = 3                           # failures in a row before a site is left alone
PAUSE_S = 300                             # for this long the first time; doubled each time it is still down, up to PAUSE_MAX_S
PAUSE_MAX_S = 1800
# Going round: this many of the last LOOP_WINDOW actions went back to something already opened, or to a site that keeps
# failing. In Persistent mode the engine then brings the supervisor in at once (it used to look only every 40 actions or
# 20 minutes, and caught that job's 404 loop about ten actions late). 
LOOP_WINDOW = 20
LOOP_FLAGS = 6
USES_PAGE = {"browser_type", "browser_click", "browser_key"}      # going back to a page to use it (a form, a search box) is not going round
SEARCH_SITES = re.compile(r"(?i)^(duckduckgo\.com|html\.duckduckgo\.com|google\.[a-z.]+|bing\.com|search\.brave\.com|startpage\.com|"
                          r"search\.yahoo\.com|yandex\.[a-z.]+|ecosia\.org)$")
STATUS = re.compile(r"(?m)^Server answer: HTTP (\d{3})")
# A page that wants proof a person is there. The memory counts what was opened and pauses sites that keep failing: a
# check is not a failing site, so it is recognised here and not counted (a site in the middle of a check must not be
# left alone for five minutes while the model is passing it). HUMAN_NOTE is what the model is told on such a page.
HUMAN = re.compile(r"(?i)verif(y|ying) (that )?you(' a)?re (a )?human|just a moment|attention required|human verification|security check|i(' a)m not a robot|prove you(' a)re (human|not a robot)|unusual traffic from your (computer|network)|checking (if the site connection is secure|your browser)|needs to review the security of your connection")
HUMAN_ADDRESS = re.compile(r"(?i)/sorry/index|/cdn-cgi/challenge|[?&]captcha=|/recaptcha/|hcaptcha\.com/")
HUMAN_NOTE = ("NOTE: this is a check that a person is there, not the page you asked for, and \"Pass human checks\" is on: you pass it "
              "yourself, the way a person does, and you do it now rather than working around it. Read the page and the list of things you "
              "can click or type in, then act like a human in front of the check: click the checkbox or the button it shows (continue, "
              "verify, I am not a robot); for a picture or word puzzle, read what it asks (type the words, pick the images in order, order "
              "the things) and answer it; for a slider or drag-to-target, click the spot on the track where the handle should end up "
              "(desktop_click_at at that position), because the desktop tools move the cursor and press in one action and there is no way "
              "to hold and drag yet. To see where the handle, the checkbox or the pieces are, read the page with browser_read (its text and "
              "numbered list), and for a real picture bring the browser window to the front with desktop_use and take desktop_look. Then "
              "work the browser's own window with the real mouse and keyboard, the way a person moves a real mouse: desktop_use to bring it "
              "to the front, then desktop_click_at (x and y, 0 to 1000) to click where the check actually is, and desktop_type for anything "
              "it asks you to type, instead of clicking dead centre on the first frame. The point is to pass without being clocked: "
              "ordinary, human, not instant perfect clicks the moment the page loads. Do not hammer it or reload over and over. If it does "
              "not pass, browser_read again, try once more calmly (the check may reset or ask a different one), let the page settle between "
              "tries, and only if a site still will not pass, get what you need from another source.")

# A site's own outage page, for sites that do not send an error status with it (or a browser that does not report one).
DOWN_TITLE = re.compile(r"(?i)^\s*(50[0-4]\b|bad gateway|service (temporarily )?unavailable|gateway time-?out|internal server error)|"
                        r"temporarily (offline|unavailable)|\b(is|are) (currently )?(down|offline) for maintenance")
UNREACHABLE = re.compile(r"(?i)this site can.t be reached|\bERR_[A-Z_]{6,}|took too long to respond|refused to connect")


def site_of(url):
    """(site, key, is it a search?) for an address the model asked for. The key is what counts as "the same address": the
    page itself for an ordinary address, the search words for a search engine's results page."""
    url = str(url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    try:
        parts = urllib.parse.urlsplit(url)
        site = (parts.netloc or "").lower()
    except ValueError:
        return "", url, False
    site = site[4:] if site.startswith("www.") else site
    words = urllib.parse.parse_qs(parts.query).get("q")
    if words and SEARCH_SITES.match(site.split(":")[0]):
        return site, site + " search: " + " ".join(words[0].lower().split()), True
    return site, site + (parts.path.rstrip("/") or "") + ("?" + parts.query if parts.query else ""), False


def listed(steps):
    steps = [str(step) for step in steps[-6:]]
    return ("step " + steps[0]) if len(steps) == 1 else "steps " + ", ".join(steps[:-1]) + " and " + steps[-1]


def spell(seconds):
    seconds = int(max(0, seconds))
    return f"{seconds} seconds" if seconds < 90 else f"{round(seconds / 60)} minutes"


class WebMemory:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.opened = {}                  # key -> [(step, what it showed)]
        self.sites = {}                   # site -> {"fails": [(step, what)], "missing": n, "pauses": n, "until": t, "last": t}
        self.n = 0                        # actions seen (every tool call, not only the browser's)
        self.flags = []                   # (action number, "again" | "failing" | "held" | "missing", a few words) for the actions that went round
        self.floor = 0                    # the action number at the supervisor's last look: only what came after it is counted

    def _flag(self, kind, words):
        self.flags.append((self.n, kind, words))
        del self.flags[:-60]

    def going_round(self):
        """Words for the supervisor when the last actions were mostly re-opens and dead sites, or "". An address opened again
        in the very last action is not counted yet: the next action may be typing into it."""
        since = max(self.n - LOOP_WINDOW, self.floor)
        live = [flag for flag in self.flags if flag[0] > since and not (flag[1] == "again" and flag[0] == self.n)]
        if len(live) < LOOP_FLAGS:
            return ""
        return (f"{len(live)} of its last {min(LOOP_WINDOW, self.n - self.floor)} actions went back to something already opened in this job, "
                "or to a site that keeps failing: " + "; ".join(words for _n, _kind, words in live[-6:]))

    def checked(self):
        """The supervisor has just looked: start the count again."""
        self.floor = self.n

    def _site(self, site):
        return self.sites.setdefault(site, {"fails": [], "missing": 0, "pauses": 0, "until": 0.0, "last": 0.0})

    @staticmethod
    def judge(result, state):
        """('down' | 'missing' | 'ok', a few words on what came back) for the result of an open."""
        text = str(result or "")
        head = text[:900]
        address = next((line[9:].strip() for line in head.splitlines()[:4] if line.startswith("Address: ")), "")
        if HUMAN_ADDRESS.search(address) or HUMAN.search(head):
            return "human", "the site asked for a human check"
        title = next((line[12:].strip() for line in head.splitlines()[:4] if line.startswith("Page title: ")), "")
        found = STATUS.search(head)
        code = int(found.group(1)) if found else 0
        if code >= 500 or code == 429:
            return "down", f"HTTP {code}"
        if code in (404, 410):
            return "missing", f"HTTP {code}"
        if state == "failed":
            return ("down", " ".join(text.split())[:90]) if UNREACHABLE.search(head) or "did not answer" in head else ("ok", "")
        # by its title or text only when the page is short: an article about 502 errors is a long, healthy page
        if code < 400 and len(text) < 1500 and (DOWN_TITLE.search(title) or UNREACHABLE.search(head)):
            return "down", f"\"{title[:70]}\"" if title else "the site could not be reached"
        return "ok", title[:70]

    def before(self, name, args):
        """Text to give the model INSTEAD of opening the page (the site is being left alone), or None to go ahead.
        Called once for every tool call, which is also how the actions are counted."""
        self.n += 1
        if name in USES_PAGE and self.flags and self.flags[-1][0] == self.n - 1 and self.flags[-1][1] == "again":
            self.flags.pop()
        if name != "browser_open" or not isinstance(args, dict):
            return None
        site, _key, _search = site_of(args.get("url"))
        record = self.sites.get(site)
        now = self.clock()
        if not record or record["until"] <= now:
            return None
        fails = record["fails"]
        self._flag("held", f"{site} (not opened: it keeps failing)")
        return (f"Not opened: {site} failed the last {len(fails)} times it was opened in this job ({listed([s for s, _w in fails])}; the last "
                f"{spell(now - record['last'])} ago: {fails[-1][1]}). The fault is at the site's end, so it is being left alone until "
                f"{time.strftime('%H:%M:%S', time.localtime(record['until']))} ({spell(record['until'] - now)} from now). Other sites are not affected.")

    def after(self, name, args, result, state, step):
        """Text to add to the result of this call ("" when there is nothing the model does not already know)."""
        if name != "browser_open" or not isinstance(args, dict):
            return ""
        site, key, search = site_of(args.get("url"))
        if not site:
            return ""
        kind, what = self.judge(result, state)
        record, now, notes = self._site(site), self.clock(), []
        before = self.opened.setdefault(key, [])
        if before:
            times = f"{len(before)} time{'' if len(before) == 1 else 's'} before in this job ({listed([s for s, _w in before])})"
            last = f" Last time it showed: {before[-1][1]}." if before[-1][1] else ""
            notes.append((f"NOTE: you have run this search on {site} {times}." if search else f"NOTE: you have opened this address {times}.") + last)
        before.append((step, what if kind != "ok" else (f"\"{what}\"" if what else "")))
        if kind == "down":
            record["fails"].append((step, what))
            record["missing"], record["last"] = 0, now
            count = len(record["fails"])
            if count >= PAUSE_AFTER:
                pause = min(PAUSE_S * (2 ** record["pauses"]), PAUSE_MAX_S)
                record["pauses"] += 1
                record["until"] = now + pause
                notes.append(f"NOTE: {site} has now failed {count} times in a row in this job ({listed([s for s, _w in record['fails']])}: {what}). "
                             f"The fault is at the site's end, so it is being left alone until {time.strftime('%H:%M:%S', time.localtime(record['until']))} "
                             f"({spell(pause)}); an open of it before then is not carried out. Other sites are not affected.")
            elif count == 2:
                notes.append(f"NOTE: {site} has now failed {count} times in a row in this job ({listed([s for s, _w in record['fails']])}: {what}). "
                             "The fault is at the site's end, not in the address.")
        elif kind == "missing":
            record["missing"] += 1
            if record["missing"] % 3 == 0:
                notes.append(f"NOTE: that is {record['missing']} addresses in a row on {site} that do not exist ({what}). Its pages that do exist "
                             "are reached through its own links and its own search.")
        elif kind == "human":
            record.update(fails=[], missing=0, pauses=0, until=0.0)   # a check is not an outage: not counted, nothing paused
        else:
            record.update(fails=[], missing=0, pauses=0, until=0.0)
        if kind == "down" and len(record["fails"]) >= 2:
            self._flag("failing", f"{site} ({what}, {len(record['fails'])} times in a row)")
        elif kind == "missing" and record["missing"] >= 3:
            self._flag("missing", f"{site} ({record['missing']} addresses in a row that do not exist)")
        elif len(before) > 1:
            self._flag("again", f"{key[:90]} (opened {len(before)} times)")
        return "\n\n".join(notes)