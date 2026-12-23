"""The Sandbox computer: a Linux system of its own for a model to work in, so that what it browses, downloads,
installs and runs does not happen on the user's Windows system.

It is the WSL distro `lm-sandbox` (made by setup\\make_sandbox.py). What the wall is, measured by
setup\\sandbox-isolation-test.sh as the user a model runs as:
  - that user (agent) is not root and cannot become root: no sudo, no su, not in the docker group
  - no Windows drive is mounted and it cannot mount one; it cannot run Windows programs
  - it cannot reach this app or the model server (they listen on Windows' own 127.0.0.1)
What it is not: a full virtual machine. Every WSL distro on this PC shares one Linux kernel, so a kernel or WSL
bug that gives root would open the Windows drives. It can reach the internet and the home network. And it runs
Linux programs only: a Windows .exe can be downloaded and looked at there, not run.

A model never gets root. Packages from Ubuntu's own archive are installed for it by install(), which runs apt as
root with nothing but checked package names.
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

NO_WINDOW = 0x08000000
DISTRO = os.environ.get("STUDIO_SANDBOX_DISTRO") or "lm-sandbox"
USER = "agent"
PORT = int(os.environ.get("STUDIO_SANDBOX_PORT", "9333"))      # the sandbox browser's DevTools port, reachable from this PC only
HOME_DIR = os.environ.get("STUDIO_SANDBOX_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox")
CLEAN = os.path.join(HOME_DIR, DISTRO + "-clean.tar")          # the sandbox as it was when new; Reset puts this back
FILES = rf"\\wsl.localhost\{DISTRO}\home\{USER}"                # where the user can look at its files from Windows
PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,60}$")
MAX_OUT = 9000


class SandboxError(Exception):
    """A refusal or failure the model (or the window) should read."""


def _wsl(args, timeout=60, text=None):
    try:
        return subprocess.run(["wsl"] + args, input=text, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise SandboxError("The sandbox did not answer in time.")
    except OSError as exc:
        raise SandboxError(f"WSL is not available on this PC ({exc}).")


def exists():
    try:
        listed = _wsl(["-l", "-q"], timeout=20).stdout.decode("utf-16-le", "replace")
    except SandboxError:
        return False
    return DISTRO in [name.strip().strip("\x00\ufeff") for name in listed.splitlines()]


def cut(text, limit=MAX_OUT):
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return text[:head] + f"\n[... {len(text) - limit:,} characters left out here ...]\n" + text[-(limit - head):]


# A short look at the wall, run as the model's user before a model works in the sandbox (and again every ten minutes
# while it does). The full test is setup\sandbox-isolation-test.sh; this is the part that can change while the PC is in
# use: Docker Desktop being started (it shares sockets into /mnt/wsl, which every Linux system here sees; whether the
# model's user can use them was not tried with Docker Desktop running), a drive getting mounted, the user ending up in
# a group that amounts to root. A line starting HOLE means: do not run anything.
WALL_CHECK = r'''
[ "$(id -u)" != "0" ] || echo "HOLE it runs as root"
sudo -n true 2>/dev/null && echo "HOLE sudo works without a password"
id -nG | tr ' ' '\n' | grep -qxE 'docker|sudo|lxd|disk|adm' && echo "HOLE its user is in a group that amounts to root ($(id -nG))"
mount | grep -E ' type (drvfs|9p) ' | grep -v ' /usr/lib/wsl/' | grep -q . && echo "HOLE a Windows drive is mounted"
[ -e /proc/sys/fs/binfmt_misc/WSLInterop ] && echo "HOLE Windows programs can be started from here"
find /mnt/wsl /var/run /run -maxdepth 5 -type s -writable 2>/dev/null | grep -qi docker && echo "HOLE Docker's control socket is within reach (Docker Desktop is running)"
echo "LOOKED"
'''


class Sandbox:
    def __init__(self):
        self.lock = threading.RLock()
        self.browser_proc = None
        self.wall_at = 0.0

    def wall(self):
        """Refuse to work in the sandbox while its wall has a hole. Looked at once every ten minutes."""
        if time.time() - self.wall_at < 600:
            return
        code, out = self.run(WALL_CHECK, timeout=60, check_wall=False)
        holes = [line[5:] for line in out.splitlines() if line.startswith("HOLE ")]
        if holes or "LOOKED" not in out:
            raise SandboxError("The sandbox's wall has a hole, so nothing was run in it: " + ("; ".join(holes) or "the check itself did not run") +
                               ". Tell the user. Until it is put right (close Docker Desktop if that is the cause; setup\\make_sandbox.py locks the sandbox "
                               "down again and tests it), do not use the sandbox.")
        self.wall_at = time.time()

    # ---- state, for the window

    def status(self):
        return {"exists": exists(), "clean": os.path.isfile(CLEAN), "browser": self.browser_up(), "files": FILES}

    def need(self):
        if not exists():
            raise SandboxError("The sandbox computer is not set up on this PC yet. It is made once with Add the Sandbox.cmd in the app's folder. "
                               "Tell the user; nothing can be done in the sandbox until then.")

    # ---- its browser (Chromium inside the sandbox, with no window; the app's browser tools drive it over DevTools)

    def endpoint(self):
        """(port, path) of the sandbox browser's DevTools socket, or None when it is not running."""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2) as resp:
                url = json.load(resp).get("webSocketDebuggerUrl", "")
        except Exception:
            return None
        found = re.search(r"ws://[^/]+(/.+)$", url)
        return (PORT, found.group(1)) if found else None

    def browser_up(self):
        return self.endpoint() is not None

    def start_browser(self):
        with self.lock:
            self.need()
            self.wall()
            if self.browser_up():
                return
            # This wsl.exe stays for as long as the browser runs: it is what keeps the sandbox awake.
            self.browser_proc = subprocess.Popen(
                ["wsl", "-d", DISTRO, "-u", USER, "--", "bash", "-lc",
                 f"exec chromium --headless=new --remote-debugging-port={PORT} --no-first-run --no-default-browser-check "
                 "--disable-gpu --window-size=1280,900 --disable-search-engine-choice-screen about:blank >/tmp/lm-chromium.log 2>&1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            end = time.time() + 60
            while time.time() < end:
                time.sleep(0.5)
                if self.browser_up():
                    return
                if self.browser_proc.poll() is not None:
                    break
            raise SandboxError("The sandbox's browser did not start. See /tmp/lm-chromium.log inside the sandbox.")

    def stop_browser(self):
        with self.lock:
            try:
                _wsl(["-d", DISTRO, "-u", USER, "--", "pkill", "-f", f"remote-debugging-port={PORT}"], timeout=20)
            except SandboxError:
                pass
            if self.browser_proc and self.browser_proc.poll() is None:
                try:
                    self.browser_proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self.browser_proc.kill()
            self.browser_proc = None

    # ---- commands, as the unprivileged user

    def run(self, command, timeout=300, user=USER, cancelled=lambda: False, check_wall=True):
        """Run a bash command (or a short script) in the sandbox. Returns (exit code, output)."""
        self.need()
        command = str(command or "").strip()
        if not command:
            raise SandboxError("Give a command to run.")
        if check_wall and user == USER:
            self.wall()
        script = ("cd ~/work 2>/dev/null || cd ~\n" if user == USER else "") + command + "\n"
        started = time.time()
        proc = subprocess.Popen(["wsl", "-d", DISTRO, "-u", user, "--", "timeout", "-k", "5", f"{int(timeout)}s", "bash", "-l", "-s"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        out = []
        reader = threading.Thread(target=lambda: out.append(proc.communicate(script.encode("utf-8"))[0]), daemon=True)
        reader.start()
        while reader.is_alive():
            reader.join(0.5)
            if cancelled() or time.time() - started > timeout + 20:
                proc.kill()
                reader.join(5)
                raise SandboxError("The command was stopped." if cancelled() else f"The command was stopped after {int(timeout)} seconds.")
        text = (out[0] if out else b"").decode("utf-8", "replace").replace("\r\n", "\n").strip()
        if proc.returncode == 124:
            raise SandboxError(f"The command was stopped after {int(timeout)} seconds without finishing. What it printed:\n{cut(text, 3000)}\n"
                               "A command here must end by itself; to leave something running, start it with nohup ... & and check on it later.")
        return proc.returncode, text

    def install(self, packages, cancelled=lambda: False):
        """Install packages from Ubuntu's own archive, as root, for a model that is not root. Only package names go in."""
        if isinstance(packages, str):
            packages = packages.replace(",", " ").split()
        names = [str(name).strip().lower() for name in (packages or []) if str(name).strip()]
        if not names:
            raise SandboxError("Say which packages to install, by their Ubuntu package names (for example: ffmpeg jq).")
        bad = [name for name in names if not PACKAGE.match(name)]
        if bad or len(names) > 25:
            raise SandboxError(f"These are not package names: {', '.join(bad)}. Only names from Ubuntu's own archive can be installed this way "
                               "(no file names, web addresses or options). Software from elsewhere is installed in your own home folder, "
                               "without root: pip install --user, npm, or a program unpacked into ~/work.")
        line = "DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends " + " ".join(names)
        code, text = self.run(line + " 2>&1 | tail -25", timeout=900, user="root", cancelled=cancelled)
        if "Unable to locate package" in text or "has no installation candidate" in text or "404  Not Found" in text:
            self.run("apt-get update -q 2>&1 | tail -3", timeout=600, user="root", cancelled=cancelled)      # the package lists were old
            code, text = self.run(line + " 2>&1 | tail -25", timeout=900, user="root", cancelled=cancelled)
        check = self.run("dpkg -s " + " ".join(names) + " 2>&1 | grep -c '^Status: install ok installed'", timeout=60)[1].strip().splitlines()
        done = check[-1] if check else "0"
        if done != str(len(names)):
            raise SandboxError(f"Not everything was installed ({done} of {len(names)}). What apt said:\n{cut(text, 2500)}")
        return f"Installed in the sandbox: {', '.join(names)}."

    # ---- back to new

    def reset(self):
        """Throw the sandbox away and put back the copy saved when it was new. Everything a model did there is gone."""
        with self.lock:
            if not os.path.isfile(CLEAN):
                raise SandboxError(f"There is no saved clean copy to go back to ({CLEAN}). Run Add the Sandbox.cmd again to make one.")
            self.stop_browser()
            self.wall_at = 0.0                    # what comes back is looked at afresh
            _wsl(["-t", DISTRO], timeout=60)
            _wsl(["--unregister", DISTRO], timeout=180)
            done = _wsl(["--import", DISTRO, os.path.join(HOME_DIR, DISTRO), CLEAN, "--version", "2"], timeout=900)
            if done.returncode != 0 or not exists():
                raise SandboxError("The clean copy could not be put back: " + done.stdout.decode("utf-16-le", "replace").strip()[:300])
            return "The sandbox is back to how it was when new. Everything that was downloaded, installed or changed in it is gone."

    def stop(self):
        self.stop_browser()
        try:
            _wsl(["-t", DISTRO], timeout=60)
        except SandboxError:
            pass


BOX = Sandbox()
