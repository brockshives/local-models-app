"""Drives a Chrome browser for the Local Models app: open a page, read it, click, type, scroll.

Two browsers, same code:
  "mine"     the user's own running Chrome, with their profile and logins. Chrome only allows this after the
             user switches on "remote debugging" on its chrome://inspect/#remote-debugging page (Chrome 144+),
             and it asks them to allow each new connection.
  "private"  a separate Chrome window with its own empty profile (run\\private-browser): none of the user's
             logins. Started by this module at a normal window size.

Both are reached the same way: Chrome writes a file named DevToolsActivePort into its profile folder (line 1
the port, line 2 the path); this module opens that WebSocket on 127.0.0.1 and speaks the Chrome DevTools
Protocol over it. Standard library only.
"""
import base64
import json
import os
import queue
import re
import secrets
import socket
import struct
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = 0x08000000
CHROME_CANDIDATES = [
    os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), r"Google\Chrome\Application\chrome.exe"),
    os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), r"Google\Chrome\Application\chrome.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
]
# The STUDIO_ overrides are for tests, so a test never touches the user's real Chrome or the real private profile.
MY_PROFILE = os.environ.get("STUDIO_MINE_PROFILE") or os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\User Data")
PRIVATE_PROFILE = os.environ.get("STUDIO_PRIVATE_PROFILE") or os.path.join(HERE, "run", "private-browser")
SETUP_PAGE = "chrome://inspect/#remote-debugging"


HELPER_DIR = os.environ.get("STUDIO_HELPER_DIR") or os.path.join(HERE, "chrome-helper")


class BrowserError(Exception):
    """Something the model (or the user) can act on, in plain words."""


class NeedSetup(BrowserError):
    """The user's own Chrome is not open to this app yet. `step` says which thing is missing."""

    def __init__(self, step, message):
        super().__init__(message)
        self.step = step


def chrome_path():
    for path in CHROME_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    return None


# ----------------------------------------------------------------------------- a small WebSocket client

class WebSocket:
    def __init__(self, host, port, path, timeout):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        # No Origin header on purpose: Chrome refuses connections that carry one it was not told to allow.
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("the browser closed the connection during the handshake")
            head += chunk
            if len(head) > 65536:
                raise OSError("handshake reply too long")
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in status + " ":
            raise OSError(f"the browser refused the connection: {status}")
        self.buffer = head.split(b"\r\n\r\n", 1)[1]
        self.sock.settimeout(None)
        self.write_lock = threading.Lock()

    def _read(self, count):
        while len(self.buffer) < count:
            chunk = self.sock.recv(max(65536, count - len(self.buffer)))
            if not chunk:
                raise OSError("connection closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def send(self, text, opcode=1):
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        head = bytes([0x80 | opcode])
        if len(data) < 126:
            head += bytes([0x80 | len(data)])
        elif len(data) < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", len(data))
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", len(data))
        mask = os.urandom(4)
        if data:
            repeated = (mask * (len(data) // 4 + 1))[:len(data)]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(repeated, "big")).to_bytes(len(data), "big")
        with self.write_lock:
            self.sock.sendall(head + mask + data)

    def recv(self):
        """The next whole text message, or None when the other side closed."""
        parts = []
        while True:
            first, second = self._read(2)
            opcode, length = first & 0x0F, second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if second & 0x80 else None
            data = self._read(length)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 8:
                return None
            if opcode == 9:
                self.send(data, opcode=10)
                continue
            if opcode == 10:
                continue
            parts.append(data)
            if first & 0x80:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ----------------------------------------------------------------------------- DevTools protocol

class CDPError(Exception):
    pass


class CDP:
    def __init__(self, port, path, handshake_timeout=20):
        self.ws = WebSocket("127.0.0.1", port, path, handshake_timeout)
        self.next_id = 0
        self.pending = {}
        self.lock = threading.Lock()
        self.alive = True
        self.on_event = None
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        try:
            while True:
                text = self.ws.recv()
                if text is None:
                    break
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if "id" in message:
                    with self.lock:
                        slot = self.pending.pop(message["id"], None)
                    if slot:
                        slot["reply"] = message
                        slot["done"].set()
                elif self.on_event:
                    try:
                        self.on_event(message)
                    except Exception:
                        pass
        except OSError:
            pass
        finally:
            self.alive = False
            with self.lock:
                waiting, self.pending = list(self.pending.values()), {}
            for slot in waiting:
                slot["reply"] = {"error": {"message": "the connection to the browser was lost"}}
                slot["done"].set()

    def post(self, method, params=None, session=None):
        """Send without waiting for the answer (safe to call from the event handler)."""
        with self.lock:
            self.next_id += 1
            message = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.ws.send(json.dumps(message))

    def send(self, method, params=None, session=None, timeout=30):
        if not self.alive:
            raise CDPError("the connection to the browser was lost")
        slot = {"done": threading.Event(), "reply": None}
        with self.lock:
            self.next_id += 1
            number = self.next_id
            self.pending[number] = slot
        message = {"id": number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            self.ws.send(json.dumps(message))
        except OSError as exc:
            self.alive = False
            raise CDPError(f"the connection to the browser was lost ({exc})")
        if not slot["done"].wait(timeout):
            with self.lock:
                self.pending.pop(number, None)
            raise CDPError(f"the browser did not answer {method} within {timeout} seconds")
        reply = slot["reply"]
        if "error" in reply:
            raise CDPError(str(reply["error"].get("message", reply["error"])))
        return reply.get("result", {})

    def close(self):
        self.alive = False
        self.ws.close()


class HelperLink:
    """The other way into the user's Chrome: the Local Models helper extension. It asks the app, over 127.0.0.1,
    whether there is anything to do (the app's /ext/next, held open up to 20 seconds), does it in a tab and
    reports back. Chrome shows no 'Allow remote debugging?' box on this route. This class is the app's end of
    it, with the same send / post / alive / close shape as CDP above, so Browser can use either."""

    def __init__(self):
        self.commands = queue.Queue()
        self.pending = {}
        self.lock = threading.Lock()
        self.next_id = 0
        self.last_seen = 0.0
        self.on_event = None
        self.port = 9595

    @property
    def alive(self):
        return time.time() - self.last_seen < 28

    def key(self):
        """The pass key the extension must show. Made once and written into the extension's config.js."""
        path = os.path.join(HELPER_DIR, "config.js")
        try:
            with open(path, encoding="utf-8") as handle:
                found = re.search(r'key:\s*"([A-Za-z0-9_-]{20,})"', handle.read())
            if found:
                return found.group(1)
        except OSError:
            pass
        key = secrets.token_urlsafe(24)
        os.makedirs(HELPER_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("// Written by the Local Models app. The helper shows this key to the app so nothing else on the PC can pose as it.\n"
                         f'const LM = {{ port: {self.port}, key: "{key}" }};\n')
        return key

    def seen_before(self):
        return os.path.exists(os.path.join(HERE, "run", "helper-seen"))

    # ---- called by the app's web server, for the extension
    def take(self, wait=20):
        first = self.last_seen == 0.0 or not self.seen_before()
        self.last_seen = time.time()
        if first:
            try:
                os.makedirs(os.path.join(HERE, "run"), exist_ok=True)
                open(os.path.join(HERE, "run", "helper-seen"), "w").close()
            except OSError:
                pass
        try:
            command = self.commands.get(timeout=wait)
        except queue.Empty:
            command = {}
        self.last_seen = time.time()
        return command

    def result(self, body):
        with self.lock:
            slot = self.pending.pop(body.get("id"), None)
        if slot:
            slot["reply"] = body
            slot["done"].set()

    def event(self, body):
        if self.on_event:
            try:
                self.on_event(body)
            except Exception:
                pass

    # ---- called by Browser
    def _queue(self, method, params, session, slot):
        with self.lock:
            self.next_id += 1
            number = self.next_id
            if slot is not None:
                self.pending[number] = slot
        self.commands.put({"id": number, "method": method, "params": params or {}, "session": session})
        return number

    def post(self, method, params=None, session=None):
        self._queue(method, params, session, None)

    def send(self, method, params=None, session=None, timeout=30):
        if not self.alive:
            raise CDPError("the connection to the browser was lost")
        slot = {"done": threading.Event(), "reply": None}
        number = self._queue(method, params, session, slot)
        if not slot["done"].wait(timeout):
            with self.lock:
                self.pending.pop(number, None)
            raise CDPError(f"the browser did not answer {method} within {timeout} seconds")
        if slot["reply"].get("error"):
            raise CDPError(str(slot["reply"]["error"]))
        return slot["reply"].get("result") or {}

    def close(self):
        pass                                    # the helper stays; there is nothing to hang up


HELPER = HelperLink()


def read_port_file(profile):
    """(port, path) from a profile's DevToolsActivePort file, or None."""
    try:
        with open(os.path.join(profile, "DevToolsActivePort"), encoding="utf-8") as handle:
            lines = handle.read().split("\n")
        return int(lines[0].strip()), lines[1].strip()
    except (OSError, ValueError, IndexError):
        return None


def chrome_running(profile=None):
    """Is a Chrome running? With `profile`, only one started on that profile folder counts; without, only one
    on the user's own (default) profile counts."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | ForEach-Object { $_.CommandLine }"],
            capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout
    except Exception:
        return False
    for line in out.splitlines():
        if "--type=" in line or not line.strip():      # helper processes; only the main one counts
            continue
        has_dir = "--user-data-dir" in line
        if profile and has_dir and os.path.normcase(profile) in os.path.normcase(line):
            return True
        if not profile and not has_dir:
            return True
    return False


HTTP_WORDS = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 410: "Gone", 429: "Too Many Requests",
              500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout"}

# ----------------------------------------------------------------------------- the page-reading script

SNAPSHOT_JS = r"""
((maxItems, maxText) => {
  const vh = innerHeight, vw = innerWidth;
  const DEPTH = __TEXT_SCREENS__;         // how many screens of text below the one on screen are read
  const SEL ='a[href],button,input,textarea,select,summary,[role="button"],[role="link"],[role="tab"],' +
    '[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="option"],[role="checkbox"],' +
    '[role="radio"],[role="switch"],[role="combobox"],[role="textbox"],[role="searchbox"],' +
    '[contenteditable=""],[contenteditable="true"],[onclick]';
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK', 'IFRAME', 'svg', 'CANVAS', 'VIDEO', 'AUDIO']);
  const clean = (s, n) => { s = String(s || '').replace(/\s+/g, ' ').trim(); return n && s.length > n ? s.slice(0, n - 1) + '…' : s; };
  const found = [], frags = [], seen = new Set();
  const range = document.createRange();

  function kindOf(el) {
    const tag = el.tagName, role = el.getAttribute('role') || '', type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'A' || role === 'link') return 'link';
    if (tag === 'SELECT' || role === 'combobox') return 'dropdown';
    if (tag === 'TEXTAREA' || role === 'textbox' || role === 'searchbox' || el.isContentEditable) return 'text box';
    if (tag === 'INPUT') {
      if (type === 'checkbox' || type === 'radio') return type === 'radio' ? 'radio button' : 'checkbox';
      if (['button', 'submit', 'reset', 'image'].includes(type)) return 'button';
      if (type === 'file') return 'file picker';
      return 'text box';
    }
    if (role === 'checkbox' || role === 'switch' || role === 'radio' || role === 'menuitemcheckbox' || role === 'menuitemradio') return role === 'switch' ? 'switch' : 'checkbox';
    if (role === 'tab') return 'tab';
    if (role === 'option' || role === 'menuitem') return 'menu item';
    return 'button';
  }
  function labelOf(el) {
    let text = el.getAttribute('aria-label') || '';
    if (!text && el.getAttribute('aria-labelledby')) {
      text = el.getAttribute('aria-labelledby').split(/\s+/).map(id => { const t = document.getElementById(id); return t ? t.innerText || t.textContent : ''; }).join(' ');
    }
    if (!text && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT')) {
      if (el.labels && el.labels.length) text = el.labels[0].innerText;
      text = text || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('name') || '';
      if (el.tagName === 'INPUT' && ['button', 'submit', 'reset'].includes((el.type || '').toLowerCase())) text = el.value || text;
    }
    if (!text) text = el.innerText || '';
    if (!clean(text)) { const img = el.querySelector('img[alt]'); text = img ? img.alt : ''; }
    if (!clean(text)) text = el.getAttribute('title') || '';
    if (!clean(text)) { const svg = el.querySelector('svg title'); text = svg ? svg.textContent : ''; }
    return clean(text, 90);
  }
  function stateOf(el, kind) {
    const bits = [];
    if (kind === 'text box') { const v = el.isContentEditable ? el.innerText : el.value; bits.push(clean(v) ? 'now says "' + clean(v, 40) + '"' : 'empty'); }
    if (kind === 'dropdown' && el.tagName === 'SELECT') {
      const pick = el.selectedOptions && el.selectedOptions[0];
      bits.push('now "' + clean(pick ? pick.text : '', 30) + '"; choices: ' + [...el.options].slice(0, 12).map(o => '"' + clean(o.text, 24) + '"').join(', ') + (el.options.length > 12 ? ', …' : ''));
    }
    if (kind === 'checkbox' || kind === 'radio button' || kind === 'switch') bits.push((el.checked || el.getAttribute('aria-checked') === 'true') ? 'ON' : 'off');
    if (el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-current')) bits.push('selected');
    if (el.getAttribute('aria-expanded') === 'true') bits.push('open');
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') bits.push('greyed out');
    return bits.length ? ' (' + bits.join('; ') + ')' : '';
  }
  function consider(el) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return;
    const kind = kindOf(el), label = labelOf(el);
    if (!label && kind !== 'text box' && kind !== 'dropdown') return;
    const key = kind + '|' + label + '|' + (el.href || '') + '|' + (kind === 'link' ? '' : Math.round(r.top) + ',' + Math.round(r.left));
    if (seen.has(key)) return;
    seen.add(key);
    const inView = r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
    found.push({ el, zone: inView ? 0 : (r.top >= vh ? 1 : 2), line: kind + ' "' + label + '"' + stateOf(el, kind) });
  }
  function walk(root) {
    for (let node = root.firstChild; node; node = node.nextSibling) {
      if (node.nodeType === 3) {
        const t = clean(node.nodeValue);
        if (!t) continue;
        range.selectNodeContents(node);
        const r = range.getBoundingClientRect();
        if (r.width < 1 || r.height < 1 || r.bottom < -vh * 0.3 || r.top > vh * (1 + DEPTH)) continue;
        frags.push([Math.round(r.top), t]);
      } else if (node.nodeType === 1) {
        if (SKIP.has(node.tagName)) continue;
        // A wrapper styled display: contents has no box of its own, so checkVisibility() calls it not visible while
        // everything inside it shows. Brave Search, Hugging Face and GitHub keep their whole content in such wrappers
        // (2026-12-22: GitHub's releases page handed over 247 of 20,761 characters). Look inside those; what is really
        // hidden in there fails its own test below.
        if (node.checkVisibility && !node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) &&
            getComputedStyle(node).display !== 'contents') continue;
        if (node.matches(SEL)) consider(node);
        if (node.tagName === 'SELECT' || node.tagName === 'TEXTAREA') continue;
        walk(node);
        if (node.shadowRoot) walk(node.shadowRoot);
      }
    }
  }
  if (document.body) walk(document.body);

  const ordered = found.filter(f => f.zone === 0).concat(found.filter(f => f.zone === 1), found.filter(f => f.zone === 2));
  window.__lmEls = ordered.map(f => f.el);
  window.__lmLines = ordered.map(f => f.line);
  const lines = []; let lastY = null, current = [];
  for (const [y, t] of frags) {
    if (lastY !== null && Math.abs(y - lastY) > 5) { lines.push(current.join(' ')); current = []; }
    current.push(t); lastY = y;
  }
  if (current.length) lines.push(current.join(' '));
  const kept = []; for (const line of lines) if (line !== kept[kept.length - 1]) kept.push(line);
  let text = kept.join('\n');
  const cut = text.length > maxText;
  if (cut) text = text.slice(0, maxText);
  const scrollTop = Math.round(scrollY), pageH = Math.round(document.documentElement.scrollHeight);
  let status = 0;                         // what the server answered for this page (200, 404, 502 ...); 0 = the browser does not say
  try { status = (performance.getEntriesByType('navigation')[0] || {}).responseStatus || 0; } catch (e) {}
  return {
    title: clean(document.title, 140), url: location.href, text, cut, status,
    whole: !cut && scrollTop + vh * (1 + DEPTH) >= pageH - 80,      // the text handed over runs to the end of the page
    items: ordered.slice(0, maxItems).map((f, i) => '[' + (i + 1) + '] ' + f.line + (f.zone === 1 ? '  (further down)' : f.zone === 2 ? '  (further up)' : '')),
    total: ordered.length, inView: found.filter(f => f.zone === 0).length,
    scrollTop, pageH, vh, vw,
  };
})(%d, %d)
"""
# How much of a page one read hands to the model. It was what is on screen plus 1.5 screens and 4,500 characters; in the
# job of 2026-12-21, 190 of 298 pages had more below that, and on 108 of them the model left without scrolling. Now five
# screens below the one on screen and 8,000 characters (the model's memory in that job sat
# at about 60,000 of 131,072 tokens, and old results are cut down to their first lines when room runs short).
TEXT_SCREENS, TEXT_CHARS = 5, 8000
SNAPSHOT_JS = SNAPSHOT_JS.replace("__TEXT_SCREENS__", str(TEXT_SCREENS))

FIND_JS = r"""
((needle) => {
  needle = needle.toLowerCase();
  const lines = window.__lmLines || [], hits = [];
  for (let i = 0; i < lines.length && hits.length < 40; i++) if (lines[i].toLowerCase().includes(needle)) hits.push('[' + (i + 1) + '] ' + lines[i]);
  const text = [];
  const all = (document.body ? document.body.innerText : '').split('\n');
  for (const line of all) { const t = line.trim(); if (t && t.toLowerCase().includes(needle)) { text.push(t.length > 220 ? t.slice(0, 219) + '…' : t); if (text.length >= 25) break; } }
  return { hits, text, known: lines.length };
})(%s)
"""

LOCATE_JS = r"""
((n) => {
  const el = (window.__lmEls || [])[n - 1];
  if (!el || !el.isConnected) return { err: 'stale' };
  el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  let top = document.elementFromPoint(x, y);
  while (top && top.shadowRoot && top.shadowRoot.elementFromPoint(x, y) && top.shadowRoot.elementFromPoint(x, y) !== top) top = top.shadowRoot.elementFromPoint(x, y);
  const ok = !!top && (top === el || el.contains(top) || top.contains(el));
  return { x, y, ok, tag: el.tagName, type: (el.getAttribute('type') || '').toLowerCase(), editable: !!el.isContentEditable,
           line: (window.__lmLines || [])[n - 1] || '', w: r.width, h: r.height };
})(%d)
"""

KEYS = {
    "enter": ("Enter", "Enter", 13, "\r"), "escape": ("Escape", "Escape", 27, None), "esc": ("Escape", "Escape", 27, None),
    "tab": ("Tab", "Tab", 9, None), "backspace": ("Backspace", "Backspace", 8, None), "delete": ("Delete", "Delete", 46, None),
    "space": (" ", "Space", 32, " "), "up": ("ArrowUp", "ArrowUp", 38, None), "down": ("ArrowDown", "ArrowDown", 40, None),
    "left": ("ArrowLeft", "ArrowLeft", 37, None), "right": ("ArrowRight", "ArrowRight", 39, None),
    "pagedown": ("PageDown", "PageDown", 34, None), "pageup": ("PageUp", "PageUp", 33, None),
    "home": ("Home", "Home", 36, None), "end": ("End", "End", 35, None),
}
OPENABLE = ("http://", "https://")


class Browser:
    """One browser the model can use. Every method returns plain text for the model, or raises BrowserError."""

    def __init__(self, mode, headless=False, profile=None, box=None):
        self.mode = mode                      # "mine" | "private" | "sandbox" (Chromium inside the sandbox computer; `box` is sandbox.Sandbox)
        self.box = box
        self.headless = headless
        self.profile = profile or (MY_PROFILE if mode == "mine" else PRIVATE_PROFILE)
        self.cdp = None
        self.session = None
        self.target = None
        self.proc = None
        self.lock = threading.RLock()
        self.dialogs = []
        self.tab_list = []
        self.status = "not connected"
        self.waiting_for_allow = False
        self.via = ""                         # "helper" (our extension, no prompt) or "switch" (Chrome's own, asks Allow)

    # ---- connection

    def _connect(self, handshake_timeout):
        found = self.box.endpoint() if self.mode == "sandbox" else read_port_file(self.profile)
        if not found:
            return False
        try:
            cdp = CDP(found[0], found[1], handshake_timeout)
            cdp.send("Browser.getVersion", timeout=handshake_timeout)
        except (OSError, CDPError):
            return False
        cdp.on_event = self._event
        self.cdp, self.session, self.target = cdp, None, None
        self.status = "connected"
        self.via = "switch" if self.mode == "mine" else ""
        return True

    def _use_helper(self, wait):
        """Use the helper extension if it is asking the app for work (waiting up to `wait` seconds for it)."""
        end = time.time() + wait
        while not HELPER.alive:
            if time.time() >= end:
                return False
            time.sleep(0.25)
        HELPER.on_event = self._event
        self.cdp, self.session, self.target = HELPER, None, None
        self.status, self.via = "connected", "helper"
        return True

    def connected(self):
        return bool(self.cdp and self.cdp.alive)

    def ensure(self):
        with self.lock:
            if self.connected():
                return
            self.cdp = None
            if self.mode == "sandbox":            # the browser lives inside the sandbox computer; nothing of this PC's Chrome is used
                if not self._connect(10):
                    try:
                        self.box.start_browser()
                    except Exception as exc:
                        raise BrowserError(str(exc))
                    if not self._connect(20):
                        raise BrowserError("The sandbox's browser is running but could not be reached.")
                return
            chrome = chrome_path()
            if not chrome:
                raise BrowserError("Google Chrome is not installed on this PC.")
            if self.mode == "private":
                if not self._connect(10):
                    self._start_private(chrome)
                return
            # the user's own Chrome. First choice: our helper extension, which needs no "Allow?" from Chrome.
            if not os.environ.get("STUDIO_NO_HELPER"):
                if self._use_helper(1.5):
                    return
                if HELPER.seen_before():
                    # It is installed but asleep (it checks in every 30 seconds when idle). Opening its wake page in
                    # Chrome rouses it at once; the helper closes that tab itself. When Chrome is not running at all,
                    # Chrome is simply started: the helper checks in as Chrome starts, and the user gets their usual
                    # first window instead of a page that vanishes.
                    self.status = "waking the Chrome helper"
                    subprocess.Popen([chrome, f"http://127.0.0.1:{HELPER.port}/ext/wake"] if chrome_running() else [chrome], creationflags=NO_WINDOW)
                    if self._use_helper(35):
                        return
            # Second choice: Chrome's own remote-debugging switch. Chrome asks the user to allow every new connection.
            self.waiting_for_allow = True
            self.status = "waiting for Chrome (if it asks, click Allow)"
            try:
                if self._connect(75):
                    return
                if not chrome_running() and not os.environ.get("STUDIO_NO_LAUNCH"):
                    subprocess.Popen([chrome], creationflags=NO_WINDOW)
                    end = time.time() + 12
                    while time.time() < end:
                        time.sleep(0.7)
                        if read_port_file(self.profile) and self._connect(75):
                            return
                    if not read_port_file(self.profile):
                        raise NeedSetup("helper", "Chrome is open, but the Local Models helper has not been added to it yet.")
                if read_port_file(self.profile):
                    raise NeedSetup("allow", "Chrome did not let this app in. When Chrome asks whether to allow remote "
                                             "debugging, click Allow, then try again.")
                raise NeedSetup("helper", "The Local Models helper has not been added to Chrome yet.")
            finally:
                self.waiting_for_allow = False
                if not self.connected():
                    self.status = "not connected"

    def _start_private(self, chrome):
        os.makedirs(self.profile, exist_ok=True)
        try:
            os.remove(os.path.join(self.profile, "DevToolsActivePort"))
        except OSError:
            pass
        args = [chrome, f"--user-data-dir={self.profile}", "--remote-debugging-port=0", "--no-first-run",
                "--no-default-browser-check", "--disable-search-engine-choice-screen",
                "--window-size=1280,900", "--window-position=120,60"]
        if self.headless:
            args += ["--headless=new", "--disable-gpu"]
        args.append("about:blank")
        self.proc = subprocess.Popen(args, creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 30
        while time.time() < end:
            time.sleep(0.4)
            if self._connect(10):
                return
        raise BrowserError("The private browser did not start.")

    def close(self, quit_browser=False):
        with self.lock:
            if quit_browser and self.mode == "private" and self.connected():
                try:
                    self.cdp.send("Browser.close", timeout=5)
                except CDPError:
                    pass
            if self.cdp:
                self.cdp.close()
            self.cdp = self.session = self.target = None
            self.via = ""
            self.status = "not connected"
            if quit_browser and self.mode == "sandbox" and self.box:
                self.box.stop_browser()
            if quit_browser and self.proc and self.proc.poll() is None:
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()

    def _event(self, message):
        if message.get("method") == "Page.javascriptDialogOpening" and message.get("sessionId") == self.session:
            params = message.get("params", {})
            accept = params.get("type") in ("alert", "beforeunload")
            self.dialogs.append(f"The page showed a pop-up message ({params.get('type')}): \"{str(params.get('message', ''))[:200]}\". "
                                + ("It was closed with OK." if accept else "It was closed with Cancel."))
            self.cdp.post("Page.handleJavaScriptDialog", {"accept": accept}, self.session)
        elif message.get("method") == "Target.detachedFromTarget" and message.get("params", {}).get("sessionId") == self.session:
            self.session = self.target = None

    # ---- the tab this app works in

    def _attach(self, target_id):
        self.session = self.cdp.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})["sessionId"]
        self.target = target_id
        self.cdp.send("Page.enable", session=self.session)

    def _call(self, method, params=None, timeout=30):
        if not self.session:
            raise BrowserError("No page is open yet. Open one with browser_open first.")
        try:
            return self.cdp.send(method, params, self.session, timeout)
        except CDPError as exc:
            text = str(exc)
            if "Cannot access" in text or "chrome://" in text:
                self.session = self.target = None
                raise BrowserError("That tab is one of Chrome's own pages, which cannot be worked in. Open a web page with browser_open.")
            if "ession with given id not found" in text or "No target with given id" in text or "not attached" in text or "No tab with" in text:
                self.session = self.target = None
                raise BrowserError("That tab was closed. Open a page again with browser_open.")
            if "connection to the browser was lost" in text:
                self.cdp = self.session = self.target = None
                raise BrowserError("The browser was closed. Open a page again with browser_open.")
            raise BrowserError(f"The browser reported a problem: {text[:300]}")

    def js(self, expression, timeout=30):
        for attempt in range(4):
            result = self._call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True},
                                timeout)
            details = result.get("exceptionDetails")
            if not details:
                return result.get("result", {}).get("value")
            text = str((details.get("exception") or {}).get("description") or details.get("text") or "")
            if "context was destroyed" in text or "Cannot find context" in text:      # the page was changing: wait, retry
                time.sleep(0.5)
                continue
            raise BrowserError(f"The page reported an error: {text[:300]}")
        raise BrowserError("The page kept changing and could not be read. Try browser_read again.")

    def settle(self, least=0.5, most=8.0):
        """Wait until the page has stopped loading and changing."""
        time.sleep(least)
        end, last, stable = time.time() + most, None, 0
        while time.time() < end:
            try:
                now = self.js("[document.readyState, document.body ? document.body.innerText.length : 0, location.href]")
            except BrowserError:
                if not self.session:
                    raise
                time.sleep(0.3)
                continue
            if now == last and now and now[0] == "complete":
                stable += 1
                if stable >= 2:
                    return
            else:
                stable = 0
            last = now
            time.sleep(0.3)

    def _targets(self):
        infos = self.cdp.send("Target.getTargets")["targetInfos"]
        return [t for t in infos if t.get("type") == "page" and not t.get("url", "").startswith(("devtools://", "chrome-extension://"))]

    # ---- what the model can do

    def open(self, url):
        url = str(url or "").strip()
        if url and "://" not in url and not url.startswith("about:"):
            url = "https://" + url
        if not url.lower().startswith(OPENABLE):
            raise BrowserError("Only web addresses starting with http:// or https:// can be opened.")
        with self.lock:
            self.ensure()
            if self.session:
                try:
                    self._call("Page.navigate", {"url": url}, timeout=45)
                except BrowserError:
                    if self.session:
                        raise
            if not self.session:
                try:
                    target = self.cdp.send("Target.createTarget", {"url": url})["targetId"]
                except CDPError as exc:
                    raise BrowserError(f"The browser could not open a new tab: {str(exc)[:200]}")
                self._attach(target)
            try:
                self._call("Page.bringToFront")
            except BrowserError:
                pass
            self.settle(0.8, 12)
            return self.read()

    def read(self, items=70, text=TEXT_CHARS):
        with self.lock:
            snap = self.js(SNAPSHOT_JS % (items, text))
            if not isinstance(snap, dict):
                raise BrowserError("The page could not be read.")
            return self._format(snap)

    def _format(self, snap):
        below = snap["pageH"] - snap["scrollTop"] - snap["vh"]
        where = "at the top" if snap["scrollTop"] < 40 else f"scrolled down {snap['scrollTop']} of {snap['pageH']} pixels"
        out = [f"Page title: {snap['title']}", f"Address: {snap['url']}"]
        # A 502 page used to reach the model as an ordinary page
        # whose title happened to say so. The server's own answer is a fact the model needs, so it is on the page it gets.
        status = snap.get("status") or 0
        if status >= 400:
            out.append(f"Server answer: HTTP {status}" + (f" ({HTTP_WORDS[status]})" if status in HTTP_WORDS else "") +
                       ". This is the site's error page, not the page that was asked for.")
        out += [f"Position: {where}" + (", this is the end of the page" if below <= 80 else
                                        ", more below (the text here already covers it, to the end of the page)" if snap.get("whole") else
                                        ", more below (browser_scroll down)")]
        if self.dialogs:
            out += self.dialogs
            self.dialogs = []
        out.append("")
        out.append(f"TEXT ON THE PAGE (what is on screen now and up to {TEXT_SCREENS} screens below)" + (", cut short:" if snap["cut"] else ":"))
        out.append(snap["text"] or "(no readable text)")
        out.append("")
        if snap["items"]:
            out.append("THINGS YOU CAN CLICK OR TYPE IN (use the number):")
            out += snap["items"]
            if snap["total"] > len(snap["items"]):
                out.append(f"({snap['total'] - len(snap['items'])} more are not listed. browser_find looks for one by its words; "
                           f"browser_scroll shows the next part of the page.)")
        else:
            out.append("There is nothing to click or type in on this page.")
        return "\n".join(out)

    def find(self, words):
        words = str(words or "").strip()
        if not words:
            raise BrowserError("Say which words to look for.")
        with self.lock:
            self.js(SNAPSHOT_JS % (0, 0))          # refresh the numbered list first, so the numbers are current
            result = self.js(FIND_JS % json.dumps(words))
        out = []
        if result["hits"]:
            out.append(f"Things you can click or type in that mention \"{words}\":")
            out += result["hits"]
        if result["text"]:
            out.append(f"Lines of page text that mention \"{words}\":")
            out += ["  " + line for line in result["text"]]
        if not out:
            out.append(f"Nothing on this page mentions \"{words}\". Try other words, or browser_scroll to load more of the page.")
        return "\n".join(out)

    def _locate(self, number):
        try:
            number = int(number)
        except (TypeError, ValueError):
            raise BrowserError("Give the number of the thing from the latest list, for example 12.")
        spot = self.js(LOCATE_JS % number)
        if not spot or spot.get("err"):
            raise BrowserError(f"Number {number} is not on the page any more: the page changed. Here is the page now.\n\n" + self.read())
        return spot

    def _mouse(self, x, y):
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            self._call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "none" if kind == "mouseMoved" else "left",
                                                    "clickCount": 0 if kind == "mouseMoved" else 1})

    def click(self, number):
        with self.lock:
            spot = self._locate(number)
            before = {t["targetId"] for t in self._targets()}
            note = ""
            if spot["ok"]:
                self._mouse(spot["x"], spot["y"])
            else:
                self.js(f"(window.__lmEls[{int(number) - 1}]).click()")
                note = "(Something was covering it, so it was pressed directly.) "
            time.sleep(0.4)
            fresh = [t for t in self._targets() if t["targetId"] not in before and t.get("openerId") == self.target]
            if fresh:                                # the click opened a new tab: carry on in it
                self._attach(fresh[-1]["targetId"])
                try:
                    self._call("Page.bringToFront")
                except BrowserError:
                    pass
                note += "(It opened in a new tab; you are now on that tab.) "
            self.settle(0.4, 8)
            return f"Clicked {spot['line']}. {note}The page now:\n\n" + self.read()

    def type(self, number, text, press_enter=False):
        text = str(text if text is not None else "")
        with self.lock:
            spot = self._locate(number)
            if spot["tag"] == "SELECT":
                done = self.js("((n, want) => { const el = window.__lmEls[n]; const w = want.trim().toLowerCase();"
                               " const o = [...el.options].find(o => o.text.trim().toLowerCase() === w) || [...el.options].find(o => o.text.toLowerCase().includes(w));"
                               " if (!o) return null; el.value = o.value; el.dispatchEvent(new Event('input', {bubbles: true}));"
                               " el.dispatchEvent(new Event('change', {bubbles: true})); return o.text; })(%d, %s)"
                               % (int(number) - 1, json.dumps(text)))
                if done is None:
                    raise BrowserError(f"That dropdown has no choice like \"{text}\". Its line in the list shows the choices.")
                self.settle(0.3, 5)
                return f"Chose \"{done}\" in {spot['line']}. The page now:\n\n" + self.read()
            if spot["tag"] not in ("INPUT", "TEXTAREA") and not spot["editable"]:
                # a styled box: click it and type into whatever takes the focus
                self._mouse(spot["x"], spot["y"])
                time.sleep(0.3)
            else:
                self._mouse(spot["x"], spot["y"])
                self.js("((n) => { const el = window.__lmEls[n]; el.focus(); if (el.select) { try { el.select(); } catch (e) {} } })(%d)"
                        % (int(number) - 1))
            self._call("Input.insertText", {"text": text})
            if press_enter:
                self._key("enter")
            self.settle(0.5 if press_enter else 0.3, 8 if press_enter else 3)
            return (f"Typed \"{text[:80]}\" into {spot['line']}" + (" and pressed Enter" if press_enter else "") +
                    ". The page now:\n\n" + self.read())

    def _key(self, name):
        key = KEYS.get(str(name or "").strip().lower().replace(" ", "").replace("arrow", ""))
        if not key:
            raise BrowserError("Keys you can press: " + ", ".join(sorted(k for k in KEYS if k != "esc")) + ".")
        base = {"key": key[0], "code": key[1], "windowsVirtualKeyCode": key[2], "nativeVirtualKeyCode": key[2]}
        down = dict(base, type="keyDown" if key[3] else "rawKeyDown")
        if key[3]:
            down["text"] = key[3]
        self._call("Input.dispatchKeyEvent", down)
        self._call("Input.dispatchKeyEvent", dict(base, type="keyUp"))
        return key[0]

    def key(self, name):
        with self.lock:
            pressed = self._key(name)
            self.settle(0.4, 6)
            return f"Pressed {pressed}. The page now:\n\n" + self.read()

    def scroll(self, direction):
        direction = str(direction or "down").strip().lower()
        if direction not in ("down", "up", "top", "bottom"):
            raise BrowserError("Scroll direction must be down, up, top or bottom.")
        with self.lock:
            self.js({"down": "window.scrollBy(0, Math.round(innerHeight * 0.85))", "up": "window.scrollBy(0, -Math.round(innerHeight * 0.85))",
                     "top": "window.scrollTo(0, 0)", "bottom": "window.scrollTo(0, document.documentElement.scrollHeight)"}[direction])
            self.settle(0.5, 5)
            return self.read()

    def back(self):
        with self.lock:
            self.js("history.back()")
            self.settle(0.6, 8)
            return "Went back. The page now:\n\n" + self.read()

    def tabs(self):
        with self.lock:
            self.ensure()
            self.tab_list = self._targets()
            if not self.tab_list:
                return "No tabs are open. Open a page with browser_open."
            lines = ["Tabs open in the browser:"]
            for index, tab in enumerate(self.tab_list, 1):
                mark = "  <- the tab you are working in" if tab["targetId"] == self.target else ""
                lines.append(f"({index}) {str(tab.get('title', ''))[:80]}  |  {str(tab.get('url', ''))[:110]}{mark}")
            lines.append("browser_use_tab switches to one of them by its number.")
            return "\n".join(lines)

    def use_tab(self, number):
        with self.lock:
            self.ensure()
            if not self.tab_list:
                self.tab_list = self._targets()
            try:
                tab = self.tab_list[int(number) - 1]
            except (TypeError, ValueError, IndexError):
                raise BrowserError("No tab has that number. browser_tabs lists them.")
            try:
                self._attach(tab["targetId"])
            except CDPError:
                raise BrowserError("That tab is gone. browser_tabs lists the tabs that are open now.")
            try:
                self._call("Page.bringToFront")
            except BrowserError:
                pass
            return "Switched tabs. The page now:\n\n" + self.read()

    def screenshot(self, max_width=1280):
        """JPEG bytes of what the tab is showing."""
        with self.lock:
            view = self._call("Page.getLayoutMetrics")["cssVisualViewport"]
            scale = min(1.0, max_width / max(1, view["clientWidth"]))
            data = self._call("Page.captureScreenshot", {
                "format": "jpeg", "quality": 62,
                "clip": {"x": view["pageX"], "y": view["pageY"], "width": view["clientWidth"], "height": view["clientHeight"],
                         "scale": scale}}, timeout=30)["data"]
            return base64.b64decode(data)

    def line(self, number):
        """The list line for a number ('button "Search"'), or '' if it is not known. Changes nothing."""
        try:
            with self.lock:
                if not self.session:
                    return ""
                return str(self.js("(window.__lmLines || [])[%d] || ''" % (int(number) - 1), timeout=5) or "")
        except Exception:
            return ""

    def where(self):
        """(title, url) of the working tab, for the app's status line; never raises."""
        try:
            with self.lock:
                if not self.session:
                    return None
                value = self.js("[document.title, location.href]", timeout=5)
                return value[0], value[1]
        except Exception:
            return None
