"""Mouse and keyboard on the real desktop, for any program's window.

The same idea that makes the browser tools fast: instead of guessing from a picture, ask Windows for the list
of things in a window (every button, box, link, tab and menu item, with its name and where it is), show the model
that list with numbers, and click by number. A picture of the window is there as well for models that read
images, with a click-at-a-position tool for programs that expose no list.

All the work is done by desktop_helper.ps1, a small PowerShell program this module starts once and keeps
running. This moves the user's real mouse and types on their real keyboard.
"""
import json
import os
import queue
import subprocess
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = 0x08000000
OWN_WINDOWS = ("Local Models",)          # this app's own window is never offered: a model must not click in its own chat
KEYS = {"enter": "{ENTER}", "return": "{ENTER}", "escape": "{ESC}", "esc": "{ESC}", "tab": "{TAB}", "backspace": "{BACKSPACE}",
        "delete": "{DELETE}", "space": " ", "up": "{UP}", "down": "{DOWN}", "left": "{LEFT}", "right": "{RIGHT}", "home": "{HOME}",
        "end": "{END}", "pageup": "{PGUP}", "pagedown": "{PGDN}", "f1": "{F1}", "f2": "{F2}", "f3": "{F3}", "f4": "{F4}", "f5": "{F5}",
        "f6": "{F6}", "f11": "{F11}", "f12": "{F12}"}
MODIFIERS = {"ctrl": "^", "control": "^", "alt": "%", "shift": "+"}


class DesktopError(Exception):
    """A refusal or failure the model should read and act on."""


class Desktop:
    def __init__(self):
        self.proc = None
        self.lock = threading.RLock()
        self.answers = queue.Queue()
        self.listed = []            # the windows as last listed to the model
        self.window = None          # {"handle", "title", "app"}: the window being worked in
        self.items = []             # the numbered things in it, as last shown
        self.rect = None            # where that window is on screen, for clicking by position on its picture

    # ---- the helper

    def _start(self):
        if self.proc and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", os.path.join(HERE, "desktop_helper.ps1")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self.answers = queue.Queue()

        def read(proc, answers):
            for line in proc.stdout:
                answers.put(line)
            answers.put(None)
        threading.Thread(target=read, args=(self.proc, self.answers), daemon=True).start()
        first = self._answer(40)
        if not first.get("ready"):
            raise DesktopError("The desktop helper did not start.")

    def _answer(self, timeout):
        try:
            line = self.answers.get(timeout=timeout)
        except queue.Empty:
            self.stop()
            raise DesktopError("Windows took too long to answer (that window may be very large or frozen). Try again, or use another window.")
        if line is None:
            self.proc = None
            raise DesktopError("The desktop helper stopped. Try again.")
        try:
            return json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            return {"ok": False, "error": "unreadable answer from the desktop helper"}

    def call(self, command, timeout=30):
        with self.lock:
            self._start()
            self.proc.stdin.write((json.dumps(command) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
            answer = self._answer(timeout)
        if not answer.get("ok"):
            raise DesktopError(f"Windows reported a problem: {str(answer.get('error'))[:300]}")
        return answer

    def stop(self):
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            proc.kill()

    # ---- what the model can do

    def windows(self):
        found = [w for w in self.call({"do": "windows"})["windows"] if w["title"].strip() not in OWN_WINDOWS]
        self.listed = found
        if not found:
            return "No program windows are open on the desktop."
        lines = ["Windows open on this PC:"]
        for index, w in enumerate(found, 1):
            notes = [n for n, on in (("a dialog waiting for an answer", w.get("dialog")), ("in front", w.get("front")), ("minimized", w.get("small")),
                                     ("the one you are working in", self.window and w["handle"] == self.window["handle"])) if on]
            lines.append(f"({index}) {w['title'][:90]}  [{w['app']}]" + (f"  <- {', '.join(notes)}" if notes else ""))
        lines.append("desktop_use brings one to the front by its number and shows what is in it.")
        return "\n".join(lines)

    def use(self, number):
        if not self.listed:
            self.windows()
        try:
            chosen = self.listed[int(number) - 1]
        except (TypeError, ValueError, IndexError):
            raise DesktopError("No window has that number. desktop_windows lists them.")
        self.window = {"handle": chosen["handle"], "title": chosen["title"], "app": chosen["app"]}
        self.call({"do": "front", "handle": chosen["handle"]})
        return self.read()

    def _need_window(self):
        if not self.window:
            raise DesktopError("No window is chosen yet. List them with desktop_windows, then pick one with desktop_use.")

    def read(self, limit=110):
        self._need_window()
        try:
            tree = self.call({"do": "tree", "handle": self.window["handle"], "max": limit}, timeout=45)["tree"]
        except DesktopError as exc:
            if "problem" in str(exc):
                self.window = None
                raise DesktopError("That window is gone. List the windows again with desktop_windows.")
            raise
        self.items, self.rect = tree["items"], tree["rect"]
        self.window["title"] = tree.get("title") or self.window["title"]
        out = [f"Window: {self.window['title'][:120]}  [{self.window['app']}]", ""]
        if self.items:
            out.append("THINGS YOU CAN CLICK OR TYPE IN (use the number):")
            out += [f"[{n}] {self.line(n)}" for n in range(1, len(self.items) + 1)]
            if tree.get("total", 0) > len(self.items) + 40:
                out.append("(There is more in this window than is listed. Scroll with desktop_scroll, or look at a picture with desktop_look.)")
        else:
            out.append("This program does not tell Windows what is in its window, so there is no list. "
                       "Use desktop_look for a picture and desktop_click_at to click a position on it, or keyboard shortcuts with desktop_key.")
        text = (tree.get("text") or "").strip()
        if text:
            lines, kept = [], []
            for line in text.splitlines():
                if line and line not in kept[-3:]:
                    kept.append(line)
            out += ["", "TEXT IN THE WINDOW:", "\n".join(kept)[:3500]]
        return "\n".join(out)

    def line(self, number):
        """'button "Send"' for a number from the latest list, or '' if there is no such number."""
        try:
            item = self.items[int(number) - 1]
        except (TypeError, ValueError, IndexError):
            return ""
        extra = []
        if item["kind"] in ("text box", "text area", "dropdown") and item.get("value") is not None:
            extra.append(f"now says \"{str(item['value'])[:50]}\"" if str(item["value"]).strip() else "empty")
        if item.get("state"):
            extra.append(item["state"])
        return f"{item['kind']} \"{item['name'][:90]}\"" + (f" ({'; '.join(extra)})" if extra else "")

    def _item(self, number):
        self._need_window()
        try:
            return self.items[int(number) - 1]
        except (TypeError, ValueError, IndexError):
            raise DesktopError(f"Number {number} is not in the latest list. Here is the window now.\n\n" + self.read())

    def _front(self):
        self._need_window()
        self.call({"do": "front", "handle": self.window["handle"]})

    def click(self, number, how="left"):
        item = self._item(number)
        described = self.line(number)
        self._front()
        self.call({"do": "click", "x": item["x"], "y": item["y"], "how": how if how in ("left", "right", "double") else "left"})
        time.sleep(0.7)
        return f"Clicked {described}. The window now:\n\n" + self.read()

    def click_at(self, x, y, how="left"):
        self._need_window()
        if not self.rect:
            self.read()
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            raise DesktopError("Give x and y as numbers from 0 to 1000 (0, 0 is the picture's top-left corner; 1000, 1000 its bottom-right).")
        if not (0 <= fx <= 1000 and 0 <= fy <= 1000):
            raise DesktopError("x and y must be between 0 and 1000.")
        r = self.rect
        self._front()
        self.call({"do": "click", "x": int(r["left"] + (r["right"] - r["left"]) * fx / 1000), "y": int(r["top"] + (r["bottom"] - r["top"]) * fy / 1000),
                   "how": how if how in ("left", "right", "double") else "left"})
        time.sleep(0.7)
        return f"Clicked at ({fx:.0f}, {fy:.0f}). The window now:\n\n" + self.read()

    def type(self, text, number=None, press_enter=False):
        text = "" if text is None else str(text)
        self._front()
        where = "whatever has the cursor"
        if number not in (None, "", 0):
            item = self._item(number)
            where = self.line(number)
            self.call({"do": "click", "x": item["x"], "y": item["y"], "how": "left"})
            time.sleep(0.3)
            if item["kind"] == "text box":
                # A one-line box: what is typed replaces what was there (select it all first). A text area is a
                # document, where selecting everything and typing would wipe it, so there the text goes in at the cursor.
                self.call({"do": "keys", "keys": "^a"})
                time.sleep(0.15)
        for index, piece in enumerate(text.split("\n")):
            if index:
                self.call({"do": "keys", "keys": "+{ENTER}"})          # a new line inside the text, not Send
            if piece:
                self.call({"do": "type", "text": piece}, timeout=60)
        if press_enter:
            self.call({"do": "keys", "keys": "{ENTER}"})
        time.sleep(0.7 if press_enter else 0.3)
        return f"Typed \"{text[:80]}\" into {where}" + (" and pressed Enter" if press_enter else "") + ". The window now:\n\n" + self.read()

    def key(self, keys):
        self._front()
        sent = send_keys_for(keys)
        self.call({"do": "keys", "keys": sent})
        time.sleep(0.6)
        return f"Pressed {keys}. The window now:\n\n" + self.read()

    def scroll(self, direction):
        self._need_window()
        if not self.rect:
            self.read()
        r = self.rect
        notches = {"down": -5, "up": 5}.get(str(direction or "down").lower())
        if notches is None:
            raise DesktopError("Scroll direction must be down or up.")
        self._front()
        self.call({"do": "scroll", "x": (r["left"] + r["right"]) // 2, "y": (r["top"] + r["bottom"]) // 2, "notches": notches})
        time.sleep(0.6)
        return self.read()

    def look(self, width=1400):
        """(text, JPEG bytes): a picture of the window being worked in."""
        self._need_window()
        self._front()
        path = os.path.join(tempfile.gettempdir(), f"lm-window-{os.getpid()}.jpg")
        self.rect = self.call({"do": "shot", "handle": self.window["handle"], "path": path, "width": width})["rect"]
        with open(path, "rb") as handle:
            data = handle.read()
        try:
            os.remove(path)
        except OSError:
            pass
        return (f"A picture of the window \"{self.window['title'][:80]}\" is attached. To click something in it that is not in the "
                f"numbered list, use desktop_click_at with its position: x and y from 0 to 1000, where 0, 0 is the picture's "
                f"top-left corner and 1000, 1000 its bottom-right."), data


def send_keys_for(keys):
    """'ctrl+k' -> '^k', 'enter' -> '{ENTER}', 'alt+f4' -> '%{F4}', in the form Windows' SendKeys takes."""
    parts = [p.strip().lower() for p in str(keys or "").replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise DesktopError("Say which key to press, for example enter, escape, tab, ctrl+k or alt+f4.")
    out = ""
    for part in parts[:-1]:
        if part not in MODIFIERS:
            raise DesktopError(f"\"{part}\" cannot be held down. The keys that can are ctrl, alt and shift.")
        out += MODIFIERS[part]
    last = parts[-1]
    if last in ("win", "windows", "cmd"):
        raise DesktopError("The Windows key cannot be pressed this way. To start a program use open_on_pc.")
    if last in KEYS:
        return out + KEYS[last]
    if len(last) == 1:
        return out + ("{" + last + "}" if last in "+^%~(){}[]" else last)
    raise DesktopError(f"\"{last}\" is not a key this can press. Use a letter or digit, or one of: {', '.join(sorted(KEYS))}.")
