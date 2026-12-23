"""The Sandbox computer, tested on the real thing (the WSL distro lm-sandbox). No model, no GPU. About three minutes,
most of it the reset.

    python -I tests\\test_sandbox.py            (from the app's folder)        add `quick` to skip the install and the reset


What is checked: the wall, from the inside, as the user a model runs as; that the model's tools in this choice are the
sandbox's and none of the PC's; that commands, downloads and the browser really happen there and leave nothing on
Windows; that installing goes only through checked package names; and that Reset puts back a clean, still walled copy.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
TEMP = tempfile.mkdtemp(prefix="studio-sandbox-")
os.environ["STUDIO_SETTINGS"] = os.path.join(TEMP, "settings.json")
os.environ["STUDIO_CONVERSATIONS"] = os.path.join(TEMP, "conversations")
sys.path.insert(0, APP)
sys.stdout.reconfigure(encoding="utf-8")
import browser  # noqa: E402
import sandbox  # noqa: E402
import tools  # noqa: E402

FAILED = []
QUICK = "quick" in sys.argv
tools.HOME = TEMP                                  # anything that wrongly landed on Windows would land here, where it can be seen
FAKE = {"id": "fake", "label": "Fake", "model": "fake", "eyes": True}


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:900]}"), flush=True)
    if not ok:
        FAILED.append(label)


def refused(call):
    try:
        call()
    except (tools.ToolError, sandbox.SandboxError, browser.BrowserError) as exc:
        return str(exc)
    return ""


def wall():
    done = subprocess.run([sys.executable, "-I", os.path.join(APP, "setup", "make_sandbox.py"), "test"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    return done.returncode == 0, done.stdout[-1500:]


def main():
    box = sandbox.BOX
    expect("0. the sandbox computer exists on this PC and has a clean copy to go back to", sandbox.exists() and os.path.isfile(sandbox.CLEAN), box.status())
    if not sandbox.exists():
        return 1

    # ---- 1. the wall
    ok, said = wall()
    expect("1. from the inside, as the model's user: not root and no way to it, no Windows drives, no Windows programs, no Docker, no raw disks, "
           "nothing writable outside its home, no way to start a Windows program through WSL's own launcher, and no way to this app or the model server (21 checks)", ok, said)

    # ---- 2. what a model is given in this choice
    browsers = {"sandbox": browser.Browser("sandbox", box=box), "box": box, "mine": object(), "private": object(), "desktop": object()}
    settings = {"touch": "sandbox", "pc_chrome": True, "pc_commands": True, "pc_files": True, "pc_desktop": True, "pc_screen": True}
    tb = tools.Toolbox(settings, FAKE, os.path.join(TEMP, "conversations", "c1"), browsers)
    names = tb.names()
    expect("2. in the Sandbox choice a model gets the sandbox's browser, command line, installer and downloads, and nothing that touches the PC "
           "(no PowerShell, no file tools, no mouse and keyboard, no look at the screen), whatever the My real PC switches say",
           {"browser_open", "browser_click", "sandbox_run", "sandbox_install", "download_file"} <= names and
           not names & {"run_powershell", "open_on_pc", "read_file", "write_file", "list_folder", "find_files", "look_at_screen", "desktop_windows", "desktop_click", "make_pdf"},
           sorted(names))
    expect("2. with Install programs off there is no installer, and one asked for is refused by that switch",
           "sandbox_install" not in tools.Toolbox(dict(settings, may_install=False), FAKE, TEMP, browsers).names() and
           tools.switch_of("sandbox_install", "Install in the sandbox: ffmpeg") == "may_install")
    expect("2. commands and installs in the sandbox are actions (they wait for an OK when asking is on)", tb.needs_approval("sandbox_run") and tb.needs_approval("sandbox_install"))

    # ---- 3. commands
    said = tb.sandbox_run("whoami; id -u; pwd; uname -s; ls /mnt/c 2>&1 | head -1; echo done")
    expect("3. a command runs as the ordinary user agent, in its work folder, on Linux, with no C: drive in sight",
           "exit code 0" in said and "\nagent\n1000\n/home/agent/work\nLinux\n" in said and "No such file" in said, said)
    expect("3. a failing command reports its exit code and what it printed", "exit code 3" in tb.sandbox_run("echo oops >&2; exit 3") and "oops" in tb.sandbox_run("echo oops >&2; exit 3"))
    started = time.time()
    stopped = refused(lambda: box.run("sleep 60", timeout=3))
    expect(f"3. a command that does not end is stopped ({time.time() - started:.0f} s)", "stopped after 3 seconds" in stopped and time.time() - started < 30, stopped)
    expect("3. sudo inside a command gets nowhere", "exit code 0" not in tb.sandbox_run("sudo -n id") and "uid=0" not in tb.sandbox_run("sudo -n id 2>&1; su -c id 2>&1 </dev/null"))

    # ---- 4. downloads stay there
    box.run("rm -rf ~/downloads/* ~/work/*")
    said = tb.sandbox_download("https://example.com/", "page.html")
    inside = box.run("ls -la ~/downloads; head -c 200 ~/downloads/page.html")[1]
    leaked = [os.path.join(root, name) for root, _d, files in os.walk(TEMP) for name in files if name != "settings.json"]
    expect("4. a download lands in the sandbox's downloads folder and nowhere on Windows",
           "Saved in the sandbox: ~/downloads/page.html" in said and "page.html" in inside and "Example Domain" in inside and leaked == [], (said, inside[:300], leaked))
    expect("4. a second download of the same name does not write over the first", "2_page.html" in tb.sandbox_download("https://example.com/", "page.html"))
    expect("4. only web addresses are fetched, and a bad address is reported, not left as an empty file",
           "http" in refused(lambda: tb.sandbox_download("file:///etc/passwd")) and "did not work" in refused(lambda: tb.sandbox_download("https://example.com/no-such-file-here.zip")) and
           "no-such-file" not in box.run("ls ~/downloads")[1])
    sneaky = refused(lambda: tb.sandbox_download("https://example.com/", "x; touch ~/work/owned #"))
    expect("4. a file name cannot smuggle in a command", "owned" not in box.run("ls ~/work")[1], (sneaky, box.run("ls -la ~/work ~/downloads")[1]))

    # ---- 5. the browser lives in the sandbox
    b = browsers["sandbox"]
    page = b.open("https://example.com")
    agent = b.js("navigator.userAgent")
    expect("5. the browser tools drive a browser that runs inside the sandbox (it says it is Linux), and read a real page with it",
           "Example Domain" in page and "Linux" in agent and "Windows" not in agent, (page[:200], agent))
    expect("5. that browser is not given file addresses", "Only web addresses" in refused(lambda: b.open("file:///C:/Windows/win.ini")))
    local = b.open("http://127.0.0.1:9595/")
    expect("5. and 127.0.0.1 there is the sandbox's own, not this PC's: the app's page does not load", "Local Models" not in local and "__TOKEN__" not in local, local[:300])
    b.close(quit_browser=True)

    # ---- 5b. the app looks at the wall itself before a model works there, and refuses when it has a hole
    # (Docker Desktop, when it runs, shares sockets into /mnt/wsl, which every Linux system on this PC sees. It is stopped
    # during this test, so the hole is acted; whether the real one would be usable by this user has not been tried.)
    box.wall_at = 0.0
    box.wall()
    expect("5b. the app's own look at the wall finds no hole, and is remembered for ten minutes", box.wall_at > 0)
    real_check = sandbox.WALL_CHECK
    sandbox.WALL_CHECK = "echo \"HOLE Docker's control socket is within reach (Docker Desktop is running)\"; echo LOOKED"
    box.wall_at = 0.0
    said = refused(lambda: tb.sandbox_run("echo should-not-run > ~/work/ran.txt"))
    sandbox.WALL_CHECK = real_check
    box.wall_at = 0.0
    expect("5b. with a hole in the wall, a model's command is refused before it runs, with the reason and what to do",
           "wall has a hole" in said and "Docker" in said and "ran.txt" not in box.run("ls ~/work", check_wall=False)[1], said)
    expect("5b. and once the hole is gone, commands run again", "exit code 0" in tb.sandbox_run("echo fine"))

    # ---- 6. installing: package names only, through the one door that has root
    for bad in (["sl; rm -rf /"], ["../../etc/passwd"], ["https://evil.example/x.deb"], ["-o", "APT::Update::Pre-Invoke::=id"], ["./local.deb"], []):
        if not refused(lambda bad=bad: box.install(bad)):
            expect(f"6. this is refused as a package name: {bad}", False, bad)
    expect("6. anything that is not a plain package name is refused before apt is ever run (a command, a path, a web address, an option, a file)", True)
    if not QUICK:
        before = box.run("command -v sl || echo none")[1]
        said = box.install(["sl"])
        expect("6. a package from Ubuntu's archive is installed for the model, which is still not root afterwards",
               "Installed in the sandbox: sl" in said and "sl" in box.run("ls /usr/games")[1] and box.run("id -u")[1].strip() == "1000", (before, said))

        # ---- 7. back to new
        box.run("echo secret > ~/work/marker.txt; echo x > ~/downloads/junk.bin; pip install --user --quiet --break-system-packages cowsay 2>&1 | tail -1; ls ~/.local/bin 2>/dev/null")
        started = time.time()
        said = box.reset()
        left = box.run("ls ~/work ~/downloads 2>&1; ls /usr/games/sl ~/.local/bin/cowsay 2>&1; cat /etc/lm-sandbox")[1]
        expect(f"7. Reset puts the sandbox back to new: files, downloads and installs are gone ({time.time() - started:.0f} s)",
               "back to how it was when new" in said and "marker" not in left and "junk" not in left and left.count("No such file") >= 2 and "lm-sandbox 1" in left, left)
        ok, said = wall()
        expect("7. and the copy it comes back as is walled the same (21 checks again)", ok, said)

    # ---- 8. God mode in the sandbox
    import app
    app.SANDBOX_SEEN["state"]["exists"] = True
    app.S["settings"].update(touch="sandbox", ask=True, ask_risky=True, may_email=False)
    app.god_mode(True)
    now = app.S["settings"]
    expect("8. God mode switched on in the Sandbox choice stays in the sandbox: everything allowed and nothing asked, there",
           now["touch"] == "sandbox" and app.is_god(now) and not now["ask"] and now["may_email"] and now["allow_purchases"] is False, now)
    app.god_mode(False)
    expect("8. and off puts the switches back, still in the sandbox", app.S["settings"]["touch"] == "sandbox" and app.S["settings"]["ask"] is True and app.S["settings"]["may_email"] is False, app.S["settings"])
    app.S["settings"]["touch"] = "private"
    app.god_mode(True)
    expect("8. from Browser only it goes to My real PC, as before", app.S["settings"]["touch"] == "pc")
    app.god_mode(False)
    expect("8. the Sandbox choice can be saved, and is refused on a PC that has no sandbox",
           app.change_settings({"touch": "sandbox"}) is None and (app.SANDBOX_SEEN["state"].update(exists=False), app.SANDBOX_SEEN.update(at=time.time()), app.change_settings({"touch": "sandbox"}))[2])

    # ---- 9. its browser is not left running once the user has moved on
    box.start_browser()
    app.SANDBOX_SEEN.update(at=time.time(), state=box.status())
    app.S["run"], app.S["sandbox_away"], app.SANDBOX_AWAY_S = None, 0, 2
    app.S["settings"]["touch"] = "sandbox"
    time.sleep(0.1)
    kept = [app.sandbox_tidy(), app.sandbox_tidy()]
    expect("9. while Sandbox computer is chosen, its browser is left running however long it sits", kept == [False, False] and box.browser_up(), kept)
    app.S["settings"]["touch"] = "pc"
    first = app.sandbox_tidy()
    expect("9. moving to another choice does not close it at once", first is False and box.browser_up(), first)
    time.sleep(2.5)
    closed = app.sandbox_tidy()
    expect("9. but after the wait (five minutes; two seconds here) it is closed, so nothing keeps running in there", closed is True and not box.browser_up(), (closed, box.browser_up()))
    expect("9. and with no browser running there is nothing to do", app.sandbox_tidy() is False)

    box.stop_browser()
    shutil.rmtree(TEMP, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
