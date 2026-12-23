"""Clear: take away what a conversation left behind, so that it looks as if it never happened.

What the app knows for certain about a conversation, and so can take away exactly:
  - the conversation itself: its folder (messages, the model's thinking, pictures, the job folder with findings,
    report, PDFs and downloads, the list of actions, the kept originals of changed files)
  - files its own tools made anywhere on the PC (write_file, download_file, make_pdf): changed.json, by "tool"
  - every web address its browser was at, and in which browser: visited.json
What it knows only as likely:
  - files that appeared in the user's folders while a command of the model's ran: changed.json, by "command".
    These go to the Recycle Bin unless the user says to delete them outright.
Nothing is copied aside. A cleared conversation is deleted, not moved (the older Remove moved it to _removed; Clear
empties that too).

What this cannot reach, and says so: searches made while signed in to Google (they are kept in the Google account),
OneDrive's online recycle bin, and anything a model did by hand in another program. It is an ordinary delete, not a
forensic wipe.
"""
import ctypes
import json
import os
import shutil
import time
from ctypes import wintypes

import convo

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
# Kept in run\ by Clear everything: facts about models (nothing anyone said), and runner.json, the app's record of the
# model server it has running. Deleting that record on 2026-12-21 left a model on the graphics card that the app could
# no longer see or unload.
KEEP_IN_RUN = {"helper-seen", "discovery.json", "models-measured.json", "models-tried.json", "no-vision.json", "runner.json"}


def recycle(path):
    """Send a file or folder to the Recycle Bin. True when it is gone from where it was."""
    class Op(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR), ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", wintypes.LPVOID), ("lpszProgressTitle", wintypes.LPCWSTR)]
    op = Op(None, 3, os.path.abspath(path) + "\0\0", None, 0x40 | 0x10 | 0x4 | 0x400, False, None, None)      # delete, allow undo, no questions, no windows
    try:
        ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    except Exception:
        pass
    return not os.path.exists(path)


def delete(path):
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)
    except OSError:
        pass
    return not os.path.lexists(path)


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def folder_size(path):
    total = count = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
                count += 1
            except OSError:
                pass
    return total, count


def plan(conv_dir):
    """What Clear would take away for one conversation. Nothing is changed."""
    index = _read(os.path.join(conv_dir, "changed.json"), [])
    here = lambda entry: os.path.lexists(entry["file"]) and not os.path.normcase(entry["file"]).startswith(os.path.normcase(conv_dir) + os.sep)
    # Only files are ever taken away by name. A folder the model's command made goes only if it is empty once those files
    # are gone: whatever else is in it by then is not known to be the model's.
    made = [e["file"] for e in index if not e.get("backup") and e.get("by", "tool") == "tool" and here(e) and not os.path.isdir(e["file"])]
    maybe = [e["file"] for e in index if not e.get("backup") and e.get("by") == "command" and here(e) and not os.path.isdir(e["file"])]
    folders = [e["file"] for e in index if not e.get("backup") and here(e) and os.path.isdir(e["file"]) and not os.path.islink(e["file"])]
    changed = [e["file"] for e in index if e.get("backup") and os.path.isfile(e["backup"]) and here(e)]
    visited = _read(os.path.join(conv_dir, "visited.json"), {})
    job = _read(os.path.join(conv_dir, "job", "state.json"), {})
    size, files = folder_size(conv_dir)
    downloads = len(os.listdir(os.path.join(conv_dir, "job", "downloads"))) if os.path.isdir(os.path.join(conv_dir, "job", "downloads")) else 0
    return {"exists": os.path.isdir(conv_dir), "size": size, "files": files, "made": made, "maybe": maybe, "folders": folders, "changed": changed,
            "visited": {mode: len(urls) for mode, urls in visited.items()}, "job": {"findings": job.get("findings", 0), "downloads": downloads,
                                                                                    "report": os.path.isfile(os.path.join(conv_dir, "job", "report.md"))} if job else None}


def forget_recent(paths):
    """Windows keeps a shortcut in Recent for a file that was opened. Take away the ones for files that were cleared."""
    recent = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Recent")
    gone = 0
    for path in paths:
        for name in (os.path.basename(path) + ".lnk", os.path.splitext(os.path.basename(path))[0] + ".lnk"):
            link = os.path.join(recent, name)
            if os.path.isfile(link) and delete(link):
                gone += 1
    return gone


def clear_conversation(conv_dir, options, forget_urls=None):
    """Take away what one conversation left. `options`: made (delete the files its tools made), maybe ("recycle",
    "delete" or "keep" for files its commands probably made), restore (put back the originals of files it changed),
    history (take its browsing out of the user's Chrome, through `forget_urls`). Returns (done, left): plain lines."""
    done, left = [], []
    before = plan(conv_dir)
    cleared = []
    if options.get("made", True):
        gone = [p for p in before["made"] if delete(p)]
        cleared += gone
        if before["made"]:
            done.append(f"{len(gone)} file(s) it made on this PC deleted")
        left += [f"could not delete {p}" for p in before["made"] if p not in gone]
    how = options.get("maybe", "recycle")
    if before["maybe"] and how != "keep":
        gone = [p for p in before["maybe"] if (delete(p) if how == "delete" else recycle(p))]
        cleared += gone
        done.append(f"{len(gone)} file(s) its commands probably made " + ("deleted" if how == "delete" else "sent to the Recycle Bin"))
        left += [f"could not remove {p}" for p in before["maybe"] if p not in gone]
    elif before["maybe"]:
        left.append(f"{len(before['maybe'])} file(s) its commands probably made were kept, as you chose")
    if how != "keep":
        for folder in sorted(before["folders"], key=len, reverse=True):      # the deepest first
            try:
                if not os.listdir(folder):
                    os.rmdir(folder)
                else:
                    left.append(f"the folder {folder} was kept: it still has things in it that the app does not know to be the model's")
            except OSError:
                pass
    if options.get("restore") and before["changed"]:
        index, back = _read(os.path.join(conv_dir, "changed.json"), []), 0
        for entry in index:
            if entry.get("backup") and entry["file"] in before["changed"]:
                try:
                    shutil.copy2(entry["backup"], entry["file"])
                    back += 1
                except OSError:
                    left.append(f"could not put back {entry['file']}")
        done.append(f"{back} file(s) it changed put back as they were")
    elif before["changed"]:
        left.append(f"{len(before['changed'])} file(s) it changed keep its changes (the originals it kept are deleted with the conversation)")
    visited = _read(os.path.join(conv_dir, "visited.json"), {})
    mine = visited.get("mine", [])
    if mine and options.get("history", True):
        try:                                      # the conversation's folder is named after when it began
            since = time.mktime(time.strptime(os.path.basename(conv_dir)[:15], "%Y%m%d-%H%M%S"))
        except ValueError:
            since = 0
        try:
            got = forget_urls(mine, since) if forget_urls else None
        except Exception as exc:
            got = None
            left.append(f"your Chrome's history still has the {len(mine)} address(es) it opened: {str(exc)[:200]}")
        else:
            if got is None:
                left.append(f"your Chrome's history still has the {len(mine)} address(es) it opened (Chrome's helper could not be reached)")
            else:
                got = got if isinstance(got, dict) else {"forgotten": got}
                done.append(f"{got.get('forgotten', 0)} address(es) taken out of your Chrome's history" +
                            (", with Chrome's cached copies of those sites" if got.get("cache") else "") +
                            (f", and {got['downloads']} file(s) Chrome downloaded from them" if got.get("downloads") else ""))
                if not got.get("cache"):
                    left.append("Chrome's cached copies of the pages it opened were not removed (the helper in Chrome is an older version: close Chrome completely and open it again once)")
    if cleared:
        forget_recent(cleared)
    name = os.path.basename(conv_dir)
    if before["exists"]:
        if delete(conv_dir):
            done.append("the conversation deleted: messages, the model's thinking, pictures" + (", its job folder" if before["job"] else ""))
        else:
            left.append(f"the conversation's folder could not be deleted ({conv_dir})")
    removed = os.path.join(convo.ROOT, "_removed")
    if os.path.isdir(removed):
        for old in os.listdir(removed):
            if old.startswith(name):
                delete(os.path.join(removed, old))
    return done, left, {"private": bool(visited.get("private")), "sandbox": bool(visited.get("sandbox"))}


def clear_app(logs=True):
    """For Clear everything: the app's own records that are not a conversation. Returns lines."""
    done = []
    removed = os.path.join(convo.ROOT, "_removed")
    if os.path.isdir(removed) and os.listdir(removed):
        count = len(os.listdir(removed))
        delete(removed)
        done.append(f"{count} conversation(s) that had been removed earlier, and were kept in a folder, deleted for good")
    if logs:
        emptied = 0
        for name in ("app.log", "found-model.log", "voice.log", "llama-swap.log"):
            path = os.path.join(HERE, "logs", name)
            if os.path.isfile(path):
                try:
                    open(path, "w").close()      # emptied, not deleted: the app may have it open
                    emptied += 1
                except OSError:
                    pass
        run = os.path.join(HERE, "run")
        gone = 0
        if os.path.isdir(run):
            for name in os.listdir(run):
                path = os.path.join(run, name)
                if os.path.isfile(path) and name not in KEEP_IN_RUN and name.lower().endswith((".json", ".log", ".txt")):
                    gone += delete(path)
        done.append(f"the app's logs emptied ({emptied}) and {gone} saved test result(s) deleted")
    downloads = os.path.join(HOME, "Downloads", "Local Models")
    if os.path.isdir(downloads) and os.listdir(downloads):
        count = len(os.listdir(downloads))
        delete(downloads)
        done.append(f"the app's own downloads folder deleted ({count} item(s))")
    return done
