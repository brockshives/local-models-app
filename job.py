"""Persistent mode: the part of a long job that is kept on disk, in the conversation's own folder.

    conversations\\<id>\\job\\goal.md        what the user asked for, in their words, and anything they added later
    conversations\\<id>\\job\\plan.md        the model's own plan: done, doing now, next (it replaces it as it goes)
    conversations\\<id>\\job\\findings.md    everything it found, numbered, each with where it came from (only ever added to)
    conversations\\<id>\\job\\waiting.md     things that needed the user's OK while they were away, and were skipped
    conversations\\<id>\\job\\checks.log     every supervisor check: the time, the verdict, what it told the worker
    conversations\\<id>\\job\\report.md      the final report
    conversations\\<id>\\job\\downloads\\    files it downloaded
    conversations\\<id>\\job\\state.json     counters for the window

A model's memory of a job's early steps is folded into a short log as the job grows (agent.compact_job). What must not
be lost over hours or days is therefore written here, and read back from here.
"""
import json
import os
import time

PLAN_SHOWN = 2500           # characters of the plan shown at a checkpoint
READ_CHARS = 12000


def swap_in(temp, path):
    """Put a freshly written file in place of the old one. On Windows that fails for the instant something else has the
    old file open, so try a few times: over days, one such instant must not end a job."""
    for attempt in range(8):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05 * (attempt + 1))


class Job:
    def __init__(self, conv_dir):
        self.dir = os.path.join(conv_dir, "job")
        self.state = {}
        try:
            with open(self.path("state.json"), encoding="utf-8") as handle:
                self.state = json.load(handle)
        except (OSError, ValueError):
            pass

    def path(self, name):
        return os.path.join(self.dir, name)

    def exists(self):
        return bool(self.state.get("started"))

    def save(self):
        os.makedirs(self.dir, exist_ok=True)
        temp = self.path("state.json.tmp")
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(self.state, handle, indent=1)
        swap_in(temp, self.path("state.json"))

    def _text(self, name):
        try:
            with open(self.path(name), encoding="utf-8") as handle:
                return handle.read()
        except OSError:
            return ""

    def _add(self, name, text):
        os.makedirs(self.dir, exist_ok=True)
        with open(self.path(name), "a", encoding="utf-8") as handle:
            handle.write(text)

    # ---- what the user asked for

    def hear(self, said):
        """`said` is every message the user has typed in this conversation, oldest first. The first one this job hears
        is the goal; later ones are added to it as further instructions. True when something new was recorded."""
        said = [str(text) for text in said if str(text or "").strip()]
        new = said[self.state.get("heard", 0):] if self.exists() else said[-1:]      # switched on mid-conversation: the newest message is the job
        self.state["heard"] = len(said)
        if not new:
            return False
        for text in new:
            if not self._text("goal.md"):
                self._add("goal.md", text.strip() + "\n")
            elif self.state.get("status") == "done" and not self.state.get("active"):
                # the job was finished and reported; this is what he wants next, with everything it found still to hand
                self._add("goal.md", f"\n\nEVERYTHING ABOVE WAS FINISHED AND REPORTED ({time.strftime('%Y-%m-%d %H:%M', time.localtime(self.state.get('ended') or time.time()))}). "
                                     f"Do not do it again; what it found is in the findings. ASKED AFTERWARDS ({time.strftime('%Y-%m-%d %H:%M')}):\n{text.strip()}\n")
                self.state.pop("reported", None)      # the next report is about this
            else:
                self._add("goal.md", f"\n\nADDED BY THE USER ({time.strftime('%Y-%m-%d %H:%M')}):\n{text.strip()}\n")
            self.state["active"] = True
        self.state.setdefault("started", time.time())
        self.state["active"] = True
        self.save()
        return True

    def goal(self, limit=8000):
        text = self._text("goal.md").strip()
        return text if len(text) <= limit else text[:limit // 2] + "\n[...]\n" + text[-limit // 2:]

    # ---- what the model saves (these three are its tools)

    def note(self, text, source=None):
        text = str(text or "").strip()
        if not text:
            return "Nothing was saved: give the finding in `text`."
        n = self.state.get("findings", 0) + 1
        self._add("findings.md", f"### {n}. {time.strftime('%Y-%m-%d %H:%M')}\n{text}\n" + (f"Source: {str(source).strip()}\n" if str(source or "").strip() else "") + "\n")
        self.state.update(findings=n, found_at=time.time())
        self.save()
        return f"Saved as finding {n}."

    def plan(self, text):
        text = str(text or "").strip()
        if not text:
            return "Nothing was saved: give the plan in `plan`."
        os.makedirs(self.dir, exist_ok=True)
        temp = self.path("plan.md.tmp")
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        swap_in(temp, self.path("plan.md"))
        self.state.update(plan_at=time.time(), plans=self.state.get("plans", 0) + 1)
        self.save()
        return "The plan is saved."

    def report(self, text):
        """The model's own final report (its job_report tool). Kept as it is: what the model says last is often only a sign-off."""
        text = str(text or "").strip()
        if not text:
            return "Nothing was saved: give the report in `report`."
        os.makedirs(self.dir, exist_ok=True)
        temp = self.path("report.md.tmp")
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(f"# Report\n\nSaved {time.strftime('%Y-%m-%d %H:%M')}, with {self.state.get('findings', 0)} findings in findings.md. The job:\n\n> " +
                         self.goal(1500).replace("\n", "\n> ") + "\n\n" + text + "\n")
        swap_in(temp, self.path("report.md"))
        self.state["reported"] = time.time()
        self.save()
        return "The report is saved. Give it as your answer too."

    def read_download(self, name, find=None, start_line=None):
        folder = self.path("downloads")
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            names = []
        if not str(name or "").strip():
            return ("Downloaded files:\n" + "\n".join(f"  {n}   {os.path.getsize(os.path.join(folder, n)):,} bytes" for n in names)) if names else "Nothing has been downloaded yet."
        name = os.path.basename(str(name).strip().replace("\\", "/"))
        if name not in names:
            return f"There is no downloaded file named {name}. The downloaded files are: {', '.join(names) or 'none'}."
        with open(os.path.join(folder, name), "rb") as handle:
            raw = handle.read(40 << 20)
        if b"\x00" in raw[:4000]:
            return f"{name} is not a text file ({len(raw):,} bytes), so it cannot be read here."
        lines = [line[:600] for line in raw.decode("utf-8", "replace").splitlines()]
        phrase = " ".join(str(find or "").lower().split())
        if phrase:
            hits = [i for i, line in enumerate(lines) if phrase in " ".join(line.lower().split())]
            if not hits:                              # scanned text often breaks a phrase over two lines
                hits = [i for i in range(len(lines) - 1) if phrase in " ".join((lines[i] + " " + lines[i + 1]).lower().split())]
            if not hits:
                return f"\"{phrase}\" is not in {name} ({len(lines):,} lines). Try a shorter phrase or one word."
            out, used, shown = [f"{len(hits)} place(s) in {name} have \"{phrase}\". Each with the lines around it:"], 0, set()
            for at in hits:
                block = [f"{n + 1}: {lines[n]}" for n in range(max(0, at - 2), min(len(lines), at + 5)) if n not in shown]
                shown.update(range(max(0, at - 2), min(len(lines), at + 5)))
                if used + sum(len(b) + 1 for b in block) > READ_CHARS:
                    out.append("[more places follow; narrow the phrase, or read from a line with start_line]")
                    break
                if block:
                    out += ["--"] + block
                    used += sum(len(b) + 1 for b in block)
            return "\n".join(out)
        try:
            first = max(1, int(start_line or 1))
        except (TypeError, ValueError):
            first = 1
        out, used, last = [], 0, first - 1
        for number in range(first, len(lines) + 1):
            if used + len(lines[number - 1]) > READ_CHARS and out:
                break
            out.append(lines[number - 1])
            used += len(lines[number - 1]) + 1
            last = number
        note = f"{name}: lines {first} to {last} of {len(lines)}."
        if last < len(lines):
            note += f" More follows: job_read with start_line {last + 1}. To jump to a phrase, use `find`."
        return note + "\n" + "\n".join(out)

    def read(self, what, find=None, start_line=None, name=None):
        if what == "download":
            return self.read_download(name, find, start_line)
        what = what if what in ("findings", "plan", "waiting") else "findings"
        text = self._text(what + ".md")
        if not text.strip():
            return {"findings": "No findings are saved yet.", "plan": "No plan is saved yet. Save one with job_plan.",
                    "waiting": "Nothing is waiting for the user."}[what]
        words = [w for w in str(find or "").lower().split() if w]
        if what == "findings" and words:
            hits = [block for block in text.split("### ")[1:] if all(w in block.lower() for w in words)]
            if not hits:
                return f"None of the {self.state.get('findings', 0)} saved findings contains all of: {' '.join(words)}."
            out = f"{len(hits)} of the {self.state.get('findings', 0)} saved findings contain {' '.join(words)}:\n\n" + "".join("### " + block for block in hits)
            return out[:READ_CHARS] + ("\n[more match; narrow the words]" if len(out) > READ_CHARS else "")
        lines = text.splitlines()
        try:
            first = max(1, int(start_line or 1))
        except (TypeError, ValueError):
            first = 1
        out, used, last = [], 0, first - 1
        for number in range(first, len(lines) + 1):
            if used + len(lines[number - 1]) > READ_CHARS and out:
                break
            out.append(lines[number - 1])
            used += len(lines[number - 1]) + 1
            last = number
        note = f"The job's {what}: lines {first} to {last} of {len(lines)}."
        if last < len(lines):
            note += f" More follows: job_read with start_line {last + 1}."
        return note + "\n" + "\n".join(out)

    def newest(self, count=6, each=320):
        """The newest findings, shortened, for the supervisor and the checkpoints."""
        blocks = self._text("findings.md").split("### ")[1:]
        return ["### " + (block.strip() if len(block) <= each else block[:each].strip() + " [...]") for block in blocks[-count:]]

    # ---- what the engine records

    def waiting(self, line, why):
        self._add("waiting.md", f"- {time.strftime('%Y-%m-%d %H:%M')}  {' '.join(str(line).split())[:400]}  ({why})\n")
        self.state["waiting"] = self.state.get("waiting", 0) + 1
        self.save()

    def check(self, verdict, why, instruction, moment):
        n = self.state.get("checks", 0) + 1
        self._add("checks.log", f"{time.strftime('%Y-%m-%d %H:%M:%S')}  check {n} ({moment}): {verdict}. {' '.join(str(why).split())}"
                                + (f"  NEXT: {' '.join(str(instruction).split())}" if instruction else "") + "\n")
        self.state.update(checks=n, last_check={"n": n, "t": time.time(), "verdict": verdict, "why": str(why)[:400], "instruction": str(instruction)[:600]})
        self.save()
        return n

    def worked(self, seconds, steps=0):
        """Add working time (it is counted only while the job is really running, so a night with the PC off does not count)."""
        self.state["worked_s"] = self.state.get("worked_s", 0) + max(0.0, seconds)
        self.state["steps"] = self.state.get("steps", 0) + max(0, steps)
        self.save()

    def end(self, status, report=None):
        # The report the model saved itself (job_report) stays. Without one, what it said last is kept as the report.
        if report and report.strip() and not self.state.get("reported"):
            os.makedirs(self.dir, exist_ok=True)
            with open(self.path("report.md"), "w", encoding="utf-8") as handle:
                handle.write(f"# Report\n\nWritten {time.strftime('%Y-%m-%d %H:%M')} after {self.state.get('steps', 0):,} actions and "
                             f"{self.state.get('findings', 0)} saved findings. The job: \n\n> " + self.goal(1500).replace("\n", "\n> ") + "\n\n" + report.strip() + "\n")
        self.state.update(active=False, ended=time.time(), status=status)
        self.save()

    def view(self):
        """What the window shows about the job."""
        keep = ("started", "active", "ended", "status", "findings", "checks", "last_check", "waiting", "worked_s", "steps", "plan_at", "until", "duration")
        return dict({key: self.state[key] for key in keep if key in self.state}, dir=self.dir,
                    report=os.path.isfile(self.path("report.md")))
