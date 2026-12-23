"""Make the Sandbox computer: a Linux system of its own, inside this PC, for a model to work in.

    python setup\\make_sandbox.py            build it (about ten minutes, 1.5 GB of downloads), lock it down, test the wall, save a clean copy
    python setup\\make_sandbox.py test       test the wall again, from the inside, as the user a model runs as
    python setup\\make_sandbox.py remove     delete the sandbox and its clean copy

Started by "Add the Sandbox.cmd". It needs WSL 2, which Windows has to install itself (once, as administrator, with a
restart): if it is missing this says how. What it does:
  1. downloads Canonical's Ubuntu 24.04 image for WSL (one dated release, checked against a recorded SHA-256)
  2. brings it in as its own WSL system, named lm-sandbox, in the app's sandbox folder. Other WSL systems are not touched
  3. sets it up from the inside (sandbox-setup.sh): Chromium, a few tools, the user "agent" with no way to become root,
     and the settings that keep the Windows drives and Windows programs out
  4. tests the wall from the inside (sandbox-isolation-test.sh). If any check fails, it stops and says which
  5. saves a copy of it as it is when new. "Reset it to new" in the app puts that copy back
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import fetch  # noqa: E402
import sandbox  # noqa: E402

NO_WINDOW = 0x08000000


def wsl(args, timeout=1800, text=None):
    return subprocess.run(["wsl"] + args, input=text, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)


def words(done):
    return (done.stdout + done.stderr).decode("utf-16-le", "replace").replace("\x00", "").strip()


def distros():
    done = wsl(["-l", "-q"], 60)
    if done.returncode != 0:
        return None
    return [name.strip().strip("\x00﻿") for name in done.stdout.decode("utf-16-le", "replace").splitlines() if name.strip().strip("\x00﻿")]


def run_script(name, user, timeout=2400):
    """Run one of the shell scripts in this folder inside the sandbox, through stdin, with Unix line ends."""
    with open(os.path.join(HERE, name), "rb") as handle:
        script = handle.read().replace(b"\r\n", b"\n").lstrip(b"\xef\xbb\xbf")
    done = subprocess.run(["wsl", "-d", sandbox.DISTRO, "-u", user, "--", "bash", "-s"], input=script, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    return done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")


def test():
    out = run_script("sandbox-isolation-test.sh", sandbox.USER, 600)
    walls = [line for line in out.splitlines() if line.startswith("WALL ")]
    holes = [line for line in walls if "FAIL" in line]
    for line in out.strip().splitlines():
        print("    " + line)
    print(f"\n  {len(walls) - len(holes)} of {len(walls)} wall checks hold" + ("" if not holes else ". HOLES:\n    " + "\n    ".join(holes)))
    if any("127.0.0.1" in line for line in holes):
        print("  The sandbox can reach programs on this PC through 127.0.0.1. That happens when WSL is set to \"mirrored\" networking\n"
              "  (networkingMode=mirrored in .wslconfig in your user folder). The sandbox needs WSL's ordinary (NAT) networking.")
    return not holes and len(walls) >= 18


def snapshot():
    print("  Saving the clean copy ...")
    sandbox.BOX.stop_browser()
    subprocess.run(["wsl", "-d", sandbox.DISTRO, "-u", "root", "--", "bash", "-c",
                    "rm -rf /home/agent/snap/chromium/common/chromium /home/agent/.cache/* /home/agent/downloads/* /home/agent/work/* /tmp/lm-* "
                    "/home/agent/.bash_history /root/.bash_history; apt-get clean; journalctl --rotate >/dev/null 2>&1; journalctl --vacuum-time=1s >/dev/null 2>&1; true"],
                   capture_output=True, timeout=300, creationflags=NO_WINDOW)
    wsl(["-t", sandbox.DISTRO], 120)
    time.sleep(2)
    temp = sandbox.CLEAN + ".new"
    done = wsl(["--export", sandbox.DISTRO, temp])
    if done.returncode != 0 or not os.path.isfile(temp):
        print("  The clean copy could not be saved: " + words(done)[:300])
        return False
    os.replace(temp, sandbox.CLEAN)
    print(f"  Clean copy: {sandbox.CLEAN} ({os.path.getsize(sandbox.CLEAN) / 2**30:.1f} GB)")
    return True


def remove():
    sandbox.BOX.stop_browser() if sandbox.exists() else None
    if sandbox.exists():
        wsl(["-t", sandbox.DISTRO], 120)
        done = wsl(["--unregister", sandbox.DISTRO], 300)
        print("  Removed the sandbox." if done.returncode == 0 else "  It could not be removed: " + words(done)[:300])
    for path in (sandbox.CLEAN, os.path.join(sandbox.HOME_DIR, sandbox.DISTRO)):
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.isfile(path):
            os.remove(path)
    return 0


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else "make"
    have = distros()
    if have is None:
        print("WSL (Windows Subsystem for Linux) is not installed, and Windows has to install it itself.\n"
              "  1. Right-click the Start button, choose Terminal (Admin).\n"
              "  2. Type:  wsl --install --no-distribution     and press Enter.\n"
              "  3. Restart the PC, then run \"Add the Sandbox.cmd\" again.")
        return 1
    if what == "test":
        if sandbox.DISTRO not in have:
            print("The sandbox is not on this PC yet.")
            return 1
        return 0 if test() else 1
    if what == "remove":
        return remove()

    print(f"The Sandbox computer: a Linux system of its own, named {sandbox.DISTRO}, in {sandbox.HOME_DIR}")
    if sandbox.DISTRO not in have:
        with open(os.path.join(HERE, "sandbox.lock.json"), encoding="utf-8") as handle:
            image = json.load(handle)["image"]
        print(f"\n1 of 5  Ubuntu 24.04 for WSL, from Canonical ({image['size'] / 1e6:.0f} MB)")
        os.makedirs(sandbox.HOME_DIR, exist_ok=True)
        archive = os.path.join(sandbox.HOME_DIR, "_download", image["name"])
        try:
            fetch.get(image["url"], archive, image["size"], image["sha256"], image["name"])
        except RuntimeError as exc:
            print("  STOPPED: " + str(exc))
            return 1
        print("\n2 of 5  Bringing it in as its own system")
        done = wsl(["--import", sandbox.DISTRO, os.path.join(sandbox.HOME_DIR, sandbox.DISTRO), archive, "--version", "2"], 1800)
        if done.returncode != 0 or sandbox.DISTRO not in (distros() or []):
            print("  It could not be brought in: " + words(done)[:400])
            return 1
        shutil.rmtree(os.path.dirname(archive), ignore_errors=True)
        print(f"  {sandbox.DISTRO} is in {os.path.join(sandbox.HOME_DIR, sandbox.DISTRO)}")
    else:
        print("\n1 and 2 of 5  It already exists; setting it up again")

    print("\n3 of 5  Setting it up from the inside: the browser, a few tools, the model's user (several minutes: the browser is a big download)")
    out = run_script("sandbox-setup.sh", "root")
    for line in out.strip().splitlines():
        print("    " + line[:200])
    if "SETUP-OK" not in out:
        print("\n  NOT READY: the set-up did not finish (the lines above say where). Run this again; to start over: python setup\\make_sandbox.py remove")
        return 1
    wsl(["-t", sandbox.DISTRO], 120)               # the settings in /etc/wsl.conf count from the next start
    time.sleep(3)
    # While it was being set up the Windows drives were still mounted (/mnt/c and so on). They are not any more, but the
    # empty folders they were mounted on are left behind, and a model that sees /mnt/c thinks there is a C: drive.
    # (Through stdin, like the scripts: on a wsl.exe command line the $ signs are used up before bash sees them.)
    subprocess.run(["wsl", "-d", sandbox.DISTRO, "-u", "root", "--", "bash", "-s"],
                   input=b'for d in /mnt/?; do [ -d "$d" ] && ! mountpoint -q "$d" && rmdir "$d" 2>/dev/null; done; true\n',
                   capture_output=True, timeout=120, creationflags=NO_WINDOW)

    print("\n4 of 5  Testing the wall from the inside, as the user a model runs as")
    if not test():
        print("\n  NOT READY: the wall has a hole, so no clean copy was saved and the app should not be given this sandbox.\n"
              "  To remove it: python setup\\make_sandbox.py remove")
        return 1

    print("\n5 of 5  The clean copy")
    if not snapshot():
        return 1
    print("\nDone. In the app, choose Sandbox computer in the access menu (the button that says what the model may touch).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
