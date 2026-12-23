"""Opens Local Models. The Desktop shortcut "AI Models" runs this with pythonw, so no terminal window appears.

Starts the app's server in the background if it is not already running (it has no window of its own and
closes itself 20 minutes after the last window is shut), then opens the app as its own window.
"""
import ctypes
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 9595
URL = f"http://127.0.0.1:{PORT}/"


def up():
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


def main():
    if not up():
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        subprocess.Popen([pythonw if os.path.isfile(pythonw) else sys.executable, "-I", os.path.join(HERE, "app.py")], cwd=HERE,
                         creationflags=0x00000008 | 0x00000200, close_fds=True)      # detached, own process group
        for _ in range(80):
            if up():
                break
            time.sleep(0.25)
        else:
            ctypes.windll.user32.MessageBoxW(0, "Local Models did not start.\n\nThe reason is in:\n" + os.path.join(HERE, "logs", "app.log"),
                                             "Local Models", 0x10)
            return 1
    for browser in (os.path.join(os.environ.get("ProgramFiles(x86)", ""), r"Microsoft\Edge\Application\msedge.exe"),
                    os.path.join(os.environ.get("ProgramFiles", ""), r"Microsoft\Edge\Application\msedge.exe")):
        if os.path.isfile(browser):
            subprocess.Popen([browser, f"--app={URL}", "--window-size=1320,980"], close_fds=True)
            return 0
    os.startfile(URL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
