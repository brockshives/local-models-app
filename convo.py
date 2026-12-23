"""One conversation: what the window shows (items) and what the model is sent (api), kept in a folder.

    conversations\\<id>\\conv.json     the conversation
    conversations\\<id>\\img-N.jpg     pictures the user attached or a tool produced
    conversations\\<id>\\changed.json  files the model changed (with backup\\ holding the originals)

`items` is the display: a list of {"id", "type": "user" | "assistant" | "note", ...}. An assistant item holds
`parts`, in order: {"k": "think" | "text" | "tool" | "note", ...}. Every change bumps `rev` and stamps the item,
so the window can ask for only what changed since it last looked.
"""
import json
import os
import re
import shutil
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("STUDIO_CONVERSATIONS") or os.path.join(HERE, "conversations")      # the override is for tests
ID = re.compile(r"\d{8}-\d{6}(-\d+)?")


class Conv:
    def __init__(self, conv_id=None):
        self.lock = threading.RLock()
        self.id = conv_id or self.fresh_id()
        self.dir = os.path.join(ROOT, self.id)
        self.rev = 1
        self.title = ""
        self.created = time.time()
        self.updated = self.created      # when something was last added; this, not the file's date, orders Recents
        self.items = []
        self.api = []
        self.next_id = 1
        self.next_image = 1

    @staticmethod
    def fresh_id():
        base = time.strftime("%Y%m%d-%H%M%S")
        name, n = base, 1
        while os.path.exists(os.path.join(ROOT, name)):
            n += 1
            name = f"{base}-{n}"
        return name

    # ---- changes (call with self.lock held, or through these helpers)

    def bump(self, item=None):
        with self.lock:
            self.rev += 1
            if item is not None:
                item["rev"] = self.rev
            return self.rev

    def add(self, item):
        with self.lock:
            item["id"] = self.next_id
            self.next_id += 1
            item.setdefault("t", time.time())
            self.items.append(item)
            self.updated = time.time()
            self.bump(item)
            return item

    def save_image(self, data, extension=".jpg"):
        with self.lock:
            os.makedirs(self.dir, exist_ok=True)
            name = f"img-{self.next_image}{extension}"
            self.next_image += 1
        with open(os.path.join(self.dir, name), "wb") as handle:
            handle.write(data)
        return name

    # ---- disk

    def save(self):
        with self.lock:
            if not self.items:
                return
            data = {"id": self.id, "title": self.title, "created": self.created, "updated": self.updated, "items": self.items,
                    "api": self.api, "next_id": self.next_id, "next_image": self.next_image}
            os.makedirs(self.dir, exist_ok=True)
            temp = os.path.join(self.dir, "conv.json.tmp")
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            for attempt in range(8):               # Recents reads the start of this file every few seconds; on Windows a
                try:                               # swap fails for the instant a reader has it open, so try again
                    os.replace(temp, os.path.join(self.dir, "conv.json"))
                    break
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(0.05 * (attempt + 1))

    @classmethod
    def load(cls, conv_id):
        if not ID.fullmatch(conv_id or ""):
            return None
        try:
            with open(os.path.join(ROOT, conv_id, "conv.json"), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        conv = cls(conv_id)
        conv.title, conv.created = data.get("title", ""), data.get("created", time.time())
        conv.updated = data.get("updated", conv.created)
        conv.items, conv.api = data.get("items", []), data.get("api", [])
        conv.next_id, conv.next_image = data.get("next_id", len(conv.items) + 1), data.get("next_image", 1)
        for item in conv.items:
            item["rev"] = 1
            if item.get("type") == "assistant" and item.get("status") == "working":
                # the app was closed (or the PC lost power) in the middle of this reply
                item["status"] = "stopped"
                item["interrupted"] = True         # agent.resume_point() carries a timed job on from here
                item["error"] = "The app was closed while this reply was being written."
                for part in item.get("parts", []):
                    part.pop("live", None)
                    if part.get("k") == "tool" and part.get("state") in ("running", "asking", "setup"):
                        part["state"] = "failed"
        return conv


def history(limit=60):
    """[{id, title, updated, count}] newest first."""
    out = []
    try:
        names = [n for n in os.listdir(ROOT) if ID.fullmatch(n)]
    except OSError:
        return out
    for name in sorted(names, reverse=True)[:limit * 2]:
        path = os.path.join(ROOT, name, "conv.json")
        try:
            updated = os.path.getmtime(path)
            with open(path, encoding="utf-8") as handle:
                head = handle.read(600)
        except OSError:
            continue
        if not head.lstrip().startswith('{"id"'):      # blanked or damaged (a power cut): it could not be opened, so do not list it
            continue
        match = re.search(r'"title": "((?:[^"\\]|\\.)*)"', head)
        try:
            title = json.loads('"' + match.group(1) + '"') if match else ""
        except ValueError:
            title = ""
        stamp = re.search(r'"updated": ([0-9.]+)', head)      # opening or re-saving a conversation does not change this
        out.append({"id": name, "title": title or "Untitled", "updated": float(stamp.group(1)) if stamp else updated})
    out.sort(key=lambda entry: entry["updated"], reverse=True)
    return out[:limit]


def trash(conv_id):
    """Move a conversation out of the list. It is kept in conversations\\_removed, not deleted."""
    if not ID.fullmatch(conv_id or ""):
        return False
    source = os.path.join(ROOT, conv_id)
    if not os.path.isdir(source):
        return False
    target = os.path.join(ROOT, "_removed")
    os.makedirs(target, exist_ok=True)
    shutil.move(source, os.path.join(target, conv_id + f"-{int(time.time())}"))
    return True
