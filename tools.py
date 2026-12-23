"""The things a model can be allowed to do, and the rules around each.

Which tools exist in a conversation depends on what the user switched on:
  touch = "chat"     nothing, or (with a folder picked) reading that one folder, and changing it if allowed
  touch = "private"  a private browser with none of the user's logins
  touch = "pc"       the user's own Chrome, PowerShell and programs, files anywhere, a look at the screen;
                     each can be switched off on its own

Every tool returns plain text for the model. A few also return a picture (models that read images only).
"""
import fnmatch
import html
import io
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request

import browser as browser_mod
import desktop as desktop_mod
import sandbox as sandbox_mod
import sysinfo

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
MAX_RESULT = 14000
ACTS = {"browser_click", "browser_type", "browser_key", "write_file", "run_powershell", "open_on_pc",
        "desktop_click", "desktop_click_at", "desktop_type", "desktop_key", "download_file", "make_pdf", "sandbox_run", "sandbox_install"}
MAX_DOWNLOAD = 2 << 30                    # bytes; a download larger than this is stopped
# Files that run when opened. download_file saves these only when "Install programs" is switched on as well.
PROGRAM_ENDS = (".exe", ".msi", ".msix", ".appx", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".js", ".jse", ".wsf", ".scr", ".com",
                ".lnk", ".jar", ".reg", ".hta", ".dll", ".cpl", ".pif")
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
NO_WRITE = [os.environ.get("SystemRoot", r"C:\Windows"), os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), os.environ.get("ProgramData", r"C:\ProgramData"), HERE]
# Places that hold passwords, keys or sign-in cookies: never read or written through the file tools.
SECRET_PARTS = ["\\.ssh\\", "\\.aws\\", "\\.gnupg\\", "\\.azure\\", "\\.kube\\", "\\.docker\\config.json", "\\.claude\\",
                "\\.config\\gcloud\\", "\\google\\chrome\\user data\\", "\\microsoft\\edge\\user data\\",
                "\\mozilla\\firefox\\profiles\\", "\\microsoft\\credentials\\", "\\microsoft\\protect\\",
                "\\noca\\realpc\\ssh-", "\\.git-credentials", "\\.netrc", "\\.npmrc", "\\.pypirc"]
SECRET_NAMES = ("id_rsa", "id_ed25519", "id_ecdsa", ".env")
SECRET_ENDS = (".pem", ".key", ".kdbx", ".pfx", ".p12", ".ppk")


# Actions that change an account or cannot be taken back. These ask even when "Ask before it acts" is off
# (settings["ask_risky"], on by default): on 2026-12-21 Qwen 4, asked only to list repositories, signed the
# user in to GitHub with his Google account on its own initiative.
RISKY_CLICK = re.compile(r"(?i)\b(sign ?in|log ?in|sign ?up|register|continue with|use another account|choose an account|authori[sz]e|allow access|grant|"
                         r"buy|purchase|pay|checkout|place (your )?order|order now|subscribe|upgrade|donate|"
                         r"delete|remove|erase|discard|unsubscribe|deactivate|close account|sign ?out|log ?out|"
                         r"send|post|publish|submit|share|reply|comment|tweet|upload|merge|approve|confirm)\b|@[\w.-]+\.\w{2,}")
RISKY_TYPE = re.compile(r"(?i)password|passcode|card number|cvv|security code|one-time|verification code|ssn|social security")
RISKY_COMMAND = re.compile(r"(?i)(^|[\s;|&(])(remove-item|rm|del|erase|rd|rmdir|ri|clear-content|clear-recyclebin|format-volume|stop-process|kill|taskkill|"
                           r"stop-computer|restart-computer|shutdown|set-itemproperty|new-itemproperty|remove-itemproperty|reg(\.exe)?\s+(add|delete)|"
                           r"set-executionpolicy|schtasks|net\s+user|disable-\w+|uninstall-\w+|install-\w+|winget|choco|pip\s+install|npm\s+(i|install)|"
                           r"git\s+(push|reset|clean)|invoke-expression|iex|send-mailmessage)(\s|$)")


# Buying: not done at all unless the user switches "Let it buy things" on.
PURCHASE = re.compile(r"(?i)\b(buy|purchase|pay|pay now|checkout|check out|place (your |my )?order|order now|complete (your )?(order|purchase)|"
                      r"add to (cart|bag|basket)|proceed to|donate)\b")


def is_purchase(name, line):
    return name in ("browser_click", "browser_key", "browser_type") and bool(PURCHASE.search(line))


SIGNIN = re.compile(r"(?i)\b(sign ?in|log ?in|sign ?up|register|continue with|use another account|choose an account|authori[sz]e|allow access|grant access)\b|@[\w.-]+\.\w{2,}")
SENDING = re.compile(r"(?i)\b(send|post|publish|submit|share|reply|comment|tweet|upload|merge|approve|confirm)\b")
REMOVING = re.compile(r"(?i)\b(delete|remove|erase|discard|unsubscribe|deactivate|close account|sign ?out|log ?out)\b")
MONEY = re.compile(r"(?i)\b(subscribe|upgrade|donate|bid)\b")
MESSAGE_BOX = re.compile(r"(?i)\b(message|chat|reply|comment|compose|post|tweet|write|say something|email|subject)\b")
CLICKS, KEYS, TYPES = ("browser_click", "desktop_click"), ("browser_key", "desktop_key"), ("browser_type", "desktop_type")
DOWNLOAD_CLICK = re.compile(r"(?i)\b(download|save (file|as|image|link|video|page)|export (as|to|data|csv|pdf))\b")
DOWNLOAD_COMMAND = re.compile(r"(?i)\b(invoke-webrequest|iwr|wget|curl(\.exe)?|invoke-restmethod|irm)\b[^|;\n]*\s(-outfile|-o|--output|--remote-name)\b|"
                              r"\bstart-bitstransfer\b|\bbitsadmin\b|\.downloadfile\(|\bcertutil\b[^|;\n]*-urlcache")
# Which kind of command a PowerShell line is, for the "what it is allowed to do" switches. First match wins.
START = r"(^|[\s;|&({])"
COMMAND_SWITCHES = [
    ("may_email", re.compile(r"(?i)" + START + r"send-mailmessage\b|smtpclient|outlook\.application|\bmailto:")),
    ("may_install", re.compile(r"(?i)" + START + r"(install-\w+|uninstall-\w+|winget|choco|scoop|pip3?\s+install|npm\s+(i|install)|msiexec|add-appxpackage|"
                               r"remove-appxpackage)(\s|$)")),
    ("may_system", re.compile(r"(?i)" + START + r"(set-itemproperty|new-itemproperty|remove-itemproperty|reg(\.exe)?\s+(add|delete)|set-executionpolicy|schtasks|"
                              r"register-scheduledtask|unregister-scheduledtask|net\s+(user|localgroup)|disable-\w+|stop-computer|restart-computer|shutdown|"
                              r"set-service|new-service|sc(\.exe)?\s+(config|create|delete)|netsh|bcdedit|new-netfirewallrule|set-netfirewall\w*)(\s|$)")),
    ("may_delete", re.compile(r"(?i)" + START + r"(remove-item|rm|del|erase|rd|rmdir|ri|clear-content|clear-recyclebin|format-volume|git\s+(reset|clean))(\s|$)")),
    ("may_download", DOWNLOAD_COMMAND),
]
# Where an email is written, as opposed to a chat message or a post: judged by the page's title and address, or the window's title.
EMAIL_PLACE = re.compile(r"(?i)mail\.google\.|outlook\.(live|office)|mail\.yahoo|mail\.proton|proton\.me/mail|fastmail|icloud\.com/mail|"
                         r"\b(gmail|outlook|thunderbird|inbox|e-?mail|mailbox|compose)\b")
# The "what it is allowed to do" switches: setting -> what is said when it is off. Each is on unless switched off, except
# buying (allow_purchases), which has always been off unless switched on and is handled on its own.
SWITCHES = {
    "may_signin": "Signing in to accounts",
    "may_send": "Sending messages and posting",
    "may_email": "Sending email",
    "may_download": "Downloading files",
    "may_delete": "Deleting things",
    "may_install": "Installing or removing programs",
    "may_system": "Changing Windows settings",
}


# A page that wants proof a person is there (a CAPTCHA, Cloudflare's "Just a moment...", Google's "unusual traffic")
# instead of showing what was asked for. The app does not pass these for a model: with "Pass human checks" off (the
# default) it stops and hands the check to the user, and refuses a model's own attempt to click through.
HUMAN_TITLE = re.compile(r"(?i)^\s*(just a moment|attention required|security check|human verification|one more step|are you (a )?(human|robot)|"
                         r"verif(y|ying) (that )?you are (a )?human|please verify|robot check)")
HUMAN_TEXT = re.compile(r"(?i)verif(y|ying) (that )?you('| a)re (a )?human|checking (if the site connection is secure|your browser)|i('| a)m not a robot|"
                        r"unusual traffic from your (computer|network)|complete the (captcha|security check)|press (and|&) hold|"
                        r"prove you('| a)re (human|not a robot)|needs to review the security of your connection|enable javascript and cookies to continue|"
                        r"confirm (that )?you are (a )?human")
HUMAN_ADDRESS = re.compile(r"(?i)/sorry/index|/cdn-cgi/challenge|[?&]captcha=|/recaptcha/|hcaptcha\.com/")


def human_check(page):
    """Is this (a page as the browser tools hand it to a model) a "prove you are a person" check? Judged by its title, its
    address, or its text when there is little else on it. An ordinary article that mentions captchas is not one."""
    lines = str(page or "").splitlines()
    title = next((line[12:] for line in lines[:4] if line.startswith("Page title: ")), "")
    address = next((line[9:] for line in lines[:4] if line.startswith("Address: ")), "")
    body = str(page or "").split("TEXT ON THE PAGE", 1)[-1].split("THINGS YOU CAN CLICK OR TYPE IN", 1)[0]
    return bool(HUMAN_TITLE.search(title) or HUMAN_ADDRESS.search(address) or (len(body) < 1600 and HUMAN_TEXT.search(body)))


def switch_of(name, line, previous="", where=""):
    """The "what it is allowed to do" switch that covers this action ("may_send", "may_download" ...), or None when none does.
    `line` is the plain-words description of the call, `previous` the one before it, `where` the page or window it happens in."""
    if name == "download_file":
        return "may_download"
    if name == "sandbox_install":
        return "may_install"
    if name == "run_powershell":
        command = line.split("Run in PowerShell:", 1)[-1]
        return next((switch for switch, pattern in COMMAND_SWITCHES if pattern.search(command)), None)
    if name == "open_on_pc":
        return "may_email" if "mailto:" in line.lower() else None
    kind = risk_kind(name, line, previous)
    if kind in ("signin", "secret"):
        return "may_signin"
    if kind == "send":
        return "may_email" if EMAIL_PLACE.search(where or "") or re.search(r"(?i)\be-?mail\b|\bsubject\b", line) else "may_send"
    if kind == "remove":
        return "may_delete"
    if kind == "download":
        return "may_download"
    return None


def risk_kind(name, line, previous=""):
    """Which kind of risky action this is, or None: 'signin' (signing in, picking an account, granting access),
    'send' (sending or posting to other people), 'remove' (deleting, signing out), 'money', 'secret' (typing a
    password or card number), 'command' (a PowerShell command that removes, stops or installs).
    `line` is the plain-words description of the call; `previous` the one before it (Enter after typing a message)."""
    if name == "desktop_click_at":
        return "blind"                                       # no label to judge it by
    if name == "download_file":
        return "download"
    if name in TYPES:
        box = line.split(" into ", 1)[-1]                    # judge the box, not the words being typed
        if RISKY_TYPE.search(box):
            return "secret"
        if "press Enter" in line and (MESSAGE_BOX.search(box) or "whatever has the cursor" in box):
            return "send"
        return None
    if name in KEYS and re.search(r"(?i)\benter\b", line) and previous and " into " in previous and MESSAGE_BOX.search(previous.split(" into ", 1)[-1]):
        return "send"
    if name in CLICKS or name in KEYS:
        # a purchase is refused outright unless "Let it buy things" is on; when it is on, it still asks, as money
        for kind, pattern in (("money", PURCHASE), ("signin", SIGNIN), ("remove", REMOVING), ("send", SENDING), ("money", MONEY)):
            if pattern.search(line):
                return kind
        return "download" if name in CLICKS and DOWNLOAD_CLICK.search(line) else None
    if name == "run_powershell" and RISKY_COMMAND.search(line.split("Run in PowerShell:", 1)[-1]):
        return "command"
    if name == "run_powershell" and DOWNLOAD_COMMAND.search(line.split("Run in PowerShell:", 1)[-1]):
        return "download"
    return None


def is_risky(name, line, previous=""):
    """Is this one of the actions that asks even with asking switched off?"""
    return risk_kind(name, line, previous) is not None


# What the user's own message can wave through: if they told the model to sign in, the sign-in does not stop to ask.
SIGNIN_WORDS = (r"(?i)\b(sign|log)[ -]?(me |us )?(in|into|on|up)\b|\blog[ -]?in\b|\blogin\b|\bauthenticate\b|\bregister\b|\bpassword\b|\bcredentials?\b|"
                r"\b(create|make|open|set up)\b.{0,30}\baccount\b|\b(use|pick|choose|with)\b.{0,25}\baccount\b")
# Asking to sign in (or to create an account, or handing over a login) also covers typing the password that goes with it.
# Asking for a message, a post,
# a reply or an email in so many words covers sending it.
# Only a request to send something to somebody counts: "message John", "send ...", "tell him ...", "post it in ...".
# "Tell me the title", "what does the first comment say", "the text on the page" and "with the email x@y.com" do not.
NOT_A_PERSON = r"(?!me\b|us\b|you\b|it\b|what\b|how\b|which\b|whether\b|if\b|when\b|where\b|why\b|who\b|box\b|list\b|says?\b|is\b|was\b|that\b|from\b|on\b|in\b)"
SEND_PATTERNS = [
    re.compile(r"(?i)\b(send|dm|ping|tweet)\b"),
    re.compile(r"(?i)\b(message|msg)\s+" + NOT_A_PERSON + r"\w+"),
    re.compile(r"(?i)\b(email|e-mail|text)\s+(him|her|them|everyone|everybody)\b"),
    re.compile(r"\b(?:[Ee]mail|[Ee]-mail|[Tt]ext)\s+[A-Z][a-z]+\b"),
    re.compile(r"(?i)\b(tell|say\s+to|write\s+to|reply\s+to|respond\s+to)\s+" + NOT_A_PERSON + r"\w+"),
    re.compile(r"(?i)(^|[.,;:]\s*|\band\s+|\bthen\s+|\bplease\s+)(post|reply|comment|respond)\b"),
    re.compile(r"(?i)\blet\s+\w+\s+know\b"),
    re.compile(r"(?i)\bsay\s+(hi|hey|hello|yo|sup|thanks|sorry|bye|goodbye|happy\s+\w+|something)\b"),
    re.compile(r"(?i)\bsay\s+.{1,80}?\s+to\s+" + NOT_A_PERSON + r"\w+"),
    re.compile(r"(?i)\b(make\s+fun\s+of|roast|tease|greet|thank|congratulate|compliment|insult|troll|write\s+(him|her|them)|hit\s+(him|her|them)\s+up)\b"),
]
GRANTS = {"signin": [re.compile(SIGNIN_WORDS)], "secret": [re.compile(SIGNIN_WORDS)], "send": SEND_PATTERNS,
          # asking for a download in so many words covers the download ("download the PDFs", "save the images to my PC", "grab the file")
          "download": [re.compile(r"(?i)\bdownload(s|ed|ing)?\b|\b(save|grab|fetch|pull|get)\b.{0,40}\b(files?|pdfs?|images?|pictures?|videos?|documents?|copy|copies|installer)\b")]}


MAX_WAIT_S = 3600
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
SMALL_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "twelve": 12, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
DURATION = re.compile(r"(?i)\b(?:work|working|keep|run|running|going|continue|carry\s+on|stay|monitor|watch|grind|loop)\b[^.?!\n]{0,80}?\bfor\s+"
                      r"(?:the\s+next\s+|about\s+|around\s+|at\s+least\s+|up\s+to\s+)?(\d+(?:\.\d+)?|" + "|".join(SMALL_NUMBERS) + r")\s*"
                      r"(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b")


def as_number(value):
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def asked_duration(said):
    """How long the user asked for the work to go on, in seconds ("work on this for 50 hours"), or 0."""
    found = DURATION.search(said or "")
    if not found:
        return 0
    amount = SMALL_NUMBERS.get(found.group(1).lower()) or as_number(found.group(1))
    return int(min(amount * UNITS[found.group(2)[0].lower()], 60 * 86400))


def spell_time(seconds):
    seconds = max(0.0, float(seconds))
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds / size
            n = round(n) if abs(n - round(n)) < 0.05 or n >= 10 else round(n, 1)
            return f"{n:g} {word}{'' if n == 1 else 's'}"
    n = round(seconds)
    return f"{n} second{'' if n == 1 else 's'}"


def granted_over(messages):
    """The same, over everything the user said in one conversation: once they have asked for a message (or a sign-in)
    in a chat, later ones in that chat do not stop to ask either ("send it in the other chat", "do it again")."""
    out = set()
    for said in messages:
        out |= granted_kinds(said)
    return out


def granted_kinds(said):
    """Risk kinds the user asked for in so many words in their message."""
    return {kind for kind, patterns in GRANTS.items() if any(pattern.search(said or "") for pattern in patterns)}


class ToolError(Exception):
    """A refusal or failure the model should read and act on."""


def spec(name, description, properties=None, required=()):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties or {}, "required": list(required)}}}


BROWSER_SPECS = [
    spec("web_search", "Search the web. Returns up to ten results, each with its title, its web address and a few words from the "
                       "page. To read a result, open its address with browser_open.",
         {"query": {"type": "string", "description": "The words to search for"}}, ["query"]),
    spec("browser_open", "Open a web address in the browser tab you control. Returns the page: its text and a numbered list of "
                         "things you can click or type in.", {"url": {"type": "string", "description": "Web address, for example https://www.youtube.com"}}, ["url"]),
    spec("browser_read", "Read the page that is open now again (text and the numbered list). Use it if the page may have changed."),
    spec("browser_find", "Look on the open page for something by its words: returns matching clickable things with their "
                         "numbers and matching lines of text. Use it when what you want is not in the list.",
         {"words": {"type": "string", "description": "A word or short phrase to look for"}}, ["words"]),
    spec("browser_click", "Click one of the numbered things on the open page. Returns the page afterwards.",
         {"number": {"type": "integer", "description": "The number from the newest list"}}, ["number"]),
    spec("browser_type", "Type into a numbered text box (what was in it is replaced), or choose in a numbered dropdown by "
                         "giving the choice's words. Returns the page afterwards.",
         {"number": {"type": "integer"}, "text": {"type": "string"},
          "press_enter": {"type": "boolean", "description": "Press Enter after typing, for example to run a search"}}, ["number", "text"]),
    spec("browser_key", "Press one key on the open page: enter, escape, tab, space, up, down, left, right, pagedown, pageup, home, end, backspace, delete.",
         {"key": {"type": "string"}}, ["key"]),
    spec("browser_scroll", "Scroll the open page. Returns the part of the page now on screen.",
         {"direction": {"type": "string", "enum": ["down", "up", "top", "bottom"]}}, ["direction"]),
    spec("browser_back", "Go back to the previous page."),
    spec("browser_tabs", "List the tabs that are open in the browser."),
    spec("browser_use_tab", "Work in another open tab, by its number from browser_tabs.", {"number": {"type": "integer"}}, ["number"]),
]
BROWSER_LOOK = spec("browser_look", "Get a picture of what the open page looks like right now. Use it only when the text and "
                                    "the list are not enough (charts, images, layout).")
FILE_SPECS = {
    "list_folder": spec("list_folder", "List what is in a folder.", {"path": {"type": "string"}}, ["path"]),
    "find_files": spec("find_files", "Find files by name under a folder, looking in its subfolders too.",
                       {"folder": {"type": "string"}, "name": {"type": "string", "description": "Name or pattern, for example *.pdf or resume*"}},
                       ["folder", "name"]),
    "read_file": spec("read_file", "Read a text file (or look at a picture file). Long files come in parts: use start_line for the next part.",
                      {"path": {"type": "string"}, "start_line": {"type": "integer", "description": "First line to return, default 1"}}, ["path"]),
    "write_file": spec("write_file", "Create a text file, or replace all of an existing one, with the content given. "
                                     "The original of a replaced file is kept so the change can be undone.",
                       {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
}
PC_SPECS = [
    spec("run_powershell", "Run a PowerShell command on this PC as the user and get its output. For looking things up on the PC "
                           "and doing things there. One command or a short script; it must not wait for typed input.",
         {"command": {"type": "string"}}, ["command"]),
    spec("open_on_pc", "Open something on this PC so the user sees it: a file or folder (in its usual program), a program by "
                       "name (notepad, calc, explorer), or a settings page (ms-settings:display).",
         {"what": {"type": "string"}}, ["what"]),
]
SCREEN_SPEC = spec("look_at_screen", "Get a picture of one of the user's screens as it is right now. Without a number you get the main "
                                     "screen and are told how many screens there are.",
                   {"screen": {"type": "integer", "description": "Which screen: 1 is the main one, 2 the next, and so on."}})
WAIT_SPEC = spec("wait", "Do nothing for a while, then carry on. For jobs like 'check again every 10 minutes'. At most one hour per call; "
                         "call it again to wait longer.", {"seconds": {"type": "integer"}}, ["seconds"])
DOWNLOAD_SPEC = spec("download_file", "Download a file from a web address (http or https) and save it on this PC. Returns where it was saved. For "
                                      "PDFs, pictures, data files and the like. It does not open or run what it saves, and it does not use the browser's "
                                      "sign-ins: for a file that needs the user's login, click its download link in the browser instead.",
                     {"url": {"type": "string"}, "name": {"type": "string", "description": "File name to save it as (optional)"}}, ["url"])
# The Sandbox computer (sandbox.py): a Linux system of its own. What happens there does not happen on the user's PC.
SANDBOX_SPECS = [
    spec("sandbox_run", "Run a command (bash; one command or a short script) inside the sandbox computer and get its output. You are the user "
                        "'agent' there, not root. Commands start in ~/work; downloads are in ~/downloads. Use it for everything on the sandbox: "
                        "looking at files (ls, cat, head, file, strings, sha256sum, unzip -l), unpacking, running programs and scripts, python3, "
                        "pip install --user, git, curl. Linux programs only. Five minutes at most per command; start anything longer with "
                        "nohup ... & and check on it later.", {"command": {"type": "string"}}, ["command"]),
]
SANDBOX_DOWNLOAD_SPEC = spec("download_file", "Download a file from a web address (http or https) into the sandbox computer. It lands in ~/downloads there "
                                              "and never touches the user's PC. It is not opened or run; look at it with sandbox_run. Any kind of file "
                                              "can be fetched this way, programs included.",
                             {"url": {"type": "string"}, "name": {"type": "string", "description": "File name to save it as (optional)"}}, ["url"])
SANDBOX_INSTALL_SPEC = spec("sandbox_install", "Install packages into the sandbox computer from Ubuntu's own software archive, by package name (for "
                                               "example: ffmpeg jq nodejs). Names only: no files, web addresses or options. Software from anywhere "
                                               "else goes into your own home without root (pip install --user, or unpack it in ~/work).",
                            {"packages": {"type": "array", "items": {"type": "string"}}}, ["packages"])
PDF_SPEC = spec("make_pdf", "Make a PDF document and save it on this PC. Give the whole content as HTML: headings, paragraphs, lists, tables and "
                            "links (plain text works too). It is laid out as a clean printed page. Returns where the PDF was saved. Pictures "
                            "must be web addresses; scripts are not run.",
                {"name": {"type": "string", "description": "File name, for example train-robberies-1890s.pdf"},
                 "html": {"type": "string", "description": "The document's content as HTML"}}, ["name", "html"])
PDF_STYLE = ("<style>@page{margin:18mm 16mm} body{font:11pt/1.5 'Segoe UI',Arial,sans-serif;color:#111} h1{font-size:20pt;margin:0 0 8pt} "
             "h2{font-size:14pt;margin:16pt 0 6pt} h3{font-size:12pt;margin:12pt 0 4pt} table{border-collapse:collapse;width:100%;margin:8pt 0} "
             "th,td{border:1px solid #999;padding:4pt 6pt;text-align:left;vertical-align:top;font-size:9.5pt} th{background:#eee} "
             "a{color:#0b57d0;word-break:break-all} pre,code{font:9.5pt Consolas,monospace;white-space:pre-wrap} tr{break-inside:avoid}</style>")
# Persistent mode: the job's own folder, which outlives the model's memory of its early steps.
JOB_SPECS = [
    spec("job_note", "Save something you found or finished to the job's findings file, the moment you have it: the fact or result itself, and "
                     "where it came from. The findings file is on disk and is never lost; your memory of early steps is.",
         {"text": {"type": "string", "description": "The finding, complete enough to be used without the page it came from"},
          "source": {"type": "string", "description": "Where it came from: a web address, a file, a date and page"}}, ["text"]),
    spec("job_plan", "Save the plan for the job, replacing the one saved before: what is done, what you are doing now, what comes next. "
                     "Save it at the start and again whenever it changes. You are shown it at every checkpoint.",
         {"plan": {"type": "string"}}, ["plan"]),
    spec("job_read", "Read back what the job has saved: the findings (all of them in parts, or only those containing some words), the plan, "
                     "the list of things that are waiting for the user, or a file you downloaded (what = download: without a name you get the "
                     "list of downloaded files; with a name, the file's text in parts, or with `find` only the lines containing that phrase, "
                     "each with the lines around it).",
         {"what": {"type": "string", "enum": ["findings", "plan", "waiting", "download"]},
          "name": {"type": "string", "description": "For what = download: the downloaded file's name"},
          "find": {"type": "string", "description": "Findings containing these words, or lines of a downloaded file containing this phrase"},
          "start_line": {"type": "integer", "description": "First line to return, default 1"}}, ["what"]),
    spec("job_report", "Save the final report of the job, replacing any report saved before. Write it out in full (what was asked, what you found "
                       "with where each thing came from, what could not be done): it is the first thing the user reads.",
         {"report": {"type": "string"}}, ["report"]),
]
# Offered while the "Desktop control" switch is off, so a model has something better to do than imitate it with scripts.
DESKTOP_OFF_SPEC = spec("desktop_windows", "Mouse and keyboard control of any program's window on this PC (Discord, File Explorer, Settings and "
                                           "so on). It is switched off right now: calling this asks the user to switch it on, which is one click "
                                           "for them. Call it whenever a task needs clicking or typing in a program that is not the browser.")
DESKTOP_SPECS = [
    spec("desktop_windows", "List the program windows open on this PC, numbered."),
    spec("desktop_use", "Bring one of those windows to the front, by its number, and get what is in it: a numbered list of its "
                        "buttons, boxes, links, tabs and menu items, and its text.", {"number": {"type": "integer"}}, ["number"]),
    spec("desktop_read", "Read the window you are working in again (the numbered list and its text)."),
    spec("desktop_click", "Click one of the numbered things in the window with the real mouse. Returns the window afterwards.",
         {"number": {"type": "integer"}, "how": {"type": "string", "enum": ["left", "double", "right"], "description": "Default left"}}, ["number"]),
    spec("desktop_type", "Type text with the real keyboard. Give the number of a text box to click it first; without a number the "
                         "text goes wherever the cursor is. Returns the window afterwards.",
         {"text": {"type": "string"}, "number": {"type": "integer", "description": "The box to type into, from the latest list"},
          "press_enter": {"type": "boolean", "description": "Press Enter after typing (in a chat program this sends the message)"}}, ["text"]),
    spec("desktop_key", "Press a key or a shortcut in the window: enter, escape, tab, up, down, pagedown, f5, ctrl+k, ctrl+s, alt+f4 and so on.",
         {"keys": {"type": "string"}}, ["keys"]),
    spec("desktop_scroll", "Scroll the window you are working in. Returns what it shows afterwards.",
         {"direction": {"type": "string", "enum": ["down", "up"]}}, ["direction"]),
]
DESKTOP_EYES = [
    spec("desktop_look", "Get a picture of the window you are working in. Use it when the numbered list is missing something or the "
                         "program gives no list."),
    spec("desktop_click_at", "Click a position on the latest picture of the window: x and y from 0 to 1000 (0, 0 is the picture's "
                             "top-left corner, 1000, 1000 its bottom-right). Only for things that are not in the numbered list.",
         {"x": {"type": "number"}, "y": {"type": "number"}, "how": {"type": "string", "enum": ["left", "double", "right"]}}, ["x", "y"]),
]


_WATCHED = []


def watched_folders():
    """The user's own folders where a command is likely to leave a file: home, Desktop, Documents, Downloads, Pictures,
    Videos, Music, wherever Windows keeps them (OneDrive included). Used to notice what a model's command made, so that
    Clear can take it away again."""
    if _WATCHED:
        return _WATCHED
    found = [HOME]
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            for name in ("Desktop", "Personal", "{374DE290-123F-4565-9164-39C4925E467B}", "My Pictures", "My Video", "My Music"):
                try:
                    found.append(os.path.expandvars(winreg.QueryValueEx(key, name)[0]))
                except OSError:
                    pass
    except Exception:
        pass
    found += [os.path.join(HOME, name) for name in ("Desktop", "Documents", "Downloads")]
    for folder in found:
        folder = os.path.realpath(folder)
        if os.path.isdir(folder) and os.path.normcase(folder) not in [os.path.normcase(f) for f in _WATCHED]:
            _WATCHED.append(folder)
    return _WATCHED


def born(stat):
    return getattr(stat, "st_birthtime", None) or stat.st_ctime      # on Windows both are when the file was created


def made_since(since, command=""):
    """Files and folders that came into being since `since` in the watched folders (two levels deep) or at a path the
    command names. A guess, not a certainty: something the user made in the same seconds would be picked up too, which
    is why Clear sends these to the Recycle Bin unless told otherwise."""
    out, seen = [], set()
    watched = {os.path.normcase(folder) for folder in watched_folders()}

    def look(path, depth):
        if len(out) > 400:
            return
        try:
            entries = list(os.scandir(path))[:4000]
        except OSError:
            return
        for entry in entries:
            try:
                stat = entry.stat()
            except OSError:
                continue
            if entry.name.lower() in ("desktop.ini", "thumbs.db") or entry.name.startswith("~$"):
                continue
            fresh = born(stat) >= since - 0.5
            if fresh and os.path.normcase(entry.path) not in seen and os.path.normcase(entry.path) not in watched and not inside(entry.path, HERE):
                seen.add(os.path.normcase(entry.path))
                out.append(entry.path)
                # A new folder is noted, and so is every file in it. Clear takes the files; the folder goes only if that
                # leaves it empty, so nothing the user later puts in it can be swept away with it.
                if entry.is_dir() and not entry.is_symlink():
                    look(entry.path, 3)
            elif entry.is_dir() and depth > 0 and not entry.name.startswith(".") and entry.name.lower() not in ("appdata", "node_modules", "onedrive"):
                look(entry.path, depth - 1)

    for folder in watched_folders():
        look(folder, 1)
    for named in re.findall(r"[A-Za-z]:\\[^\s'\"|;<>*?,)]+", command or ""):
        try:
            full = os.path.realpath(named)
            if os.path.exists(full) and born(os.stat(full)) >= since - 0.5 and os.path.normcase(full) not in seen and not inside(full, HERE):
                seen.add(os.path.normcase(full))
                out.append(full)
        except OSError:
            pass
    return out[:200]


def cut(text, limit=MAX_RESULT):
    text = str(text)
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return text[:head] + f"\n[... {len(text) - limit:,} characters left out here ...]\n" + text[-(limit - head):]


def is_secret(path):
    low = os.path.normcase(path) + ("\\" if os.path.isdir(path) else "")
    name = os.path.basename(low.rstrip("\\"))
    return any(part in low for part in SECRET_PARTS) or name in SECRET_NAMES or name.startswith(".env.") or name.endswith(SECRET_ENDS)


def inside(path, root):
    path, root = os.path.normcase(path), os.path.normcase(root).rstrip("\\/")
    return path == root or path.startswith(root + os.sep)


# ----------------------------------------------------------------------------- web_search
# A model used to search by opening a search engine's
# page and reading all of it. web_search is one call that returns the results alone.
# The STUDIO_ overrides are for tests, so a test never asks a real search engine and never reads the real search.json.
# The search sites the no-key route reads, best first, as [name, address of a search without its words]. DuckDuckGo's plain page (html.duckduckgo.com), which this used
# to read, answered HTTP 403 from this PC and is gone. The order is from a measurement that evening.
SEARCH_ENGINES = [["DuckDuckGo", "https://duckduckgo.com/?q="], ["Startpage", "https://www.startpage.com/do/search?query="],
                  ["Bing", "https://www.bing.com/search?q="]]
if os.environ.get("STUDIO_SEARCH_PAGE"):
    SEARCH_ENGINES = [["DuckDuckGo", os.environ["STUDIO_SEARCH_PAGE"]]] + ([["Bing", os.environ["STUDIO_SEARCH_PAGE_2"]]] if os.environ.get("STUDIO_SEARCH_PAGE_2") else [])
SEARCH_PAGE = SEARCH_ENGINES[0][1]          # the address that stands for a search in the engine's memory of what was opened
# A search site that answers with a refusal (403,
# 429, a "prove you are a person" page) instead of results is left alone for SEARCH_REST_S and the next one is asked. Kept
# for as long as the app runs, for every conversation: site -> (when, what it answered). These are his rules: change the
# rest here, or empty SEARCH_ENGINES down to one site to switch the whole thing off.
SEARCH_REFUSED = {}
SEARCH_REST_S = 1800
# Search sites a model may open by itself with browser_open (Google is the usual one). When such a page refuses, the same
# words are searched on a site that answers. SEARCH_ALSO: (name, address beginning) pairs that count as well (the tests).
SEARCH_HOSTS = re.compile(r"(?i)^((html\.|lite\.|start\.)?duckduckgo\.com|google\.[a-z.]{2,6}|bing\.com|search\.brave\.com|startpage\.com|"
                          r"search\.yahoo\.com|yandex\.[a-z.]{2,6}|ecosia\.org|mojeek\.com)$")
SEARCH_ALSO = []
SEARCH_API = os.environ.get("STUDIO_SEARCH_API") or "https://api.search.brave.com/res/v1/web/search"
SEARCH_KEY_FILE = os.environ.get("STUDIO_SEARCH_KEY_FILE") or os.path.join(HERE, "search.json")
SEARCH_RESULTS, SEARCH_WORDS = 10, 240      # how many results one search returns, and how many characters of each one's text
# Reads the results off a search site's results page: DuckDuckGo's ordinary page, Bing, Startpage and DuckDuckGo's plain
# page (four layouts, tried in that order). Their links may go through a redirect (DuckDuckGo: /l/?uddg=<the real address>; Bing:
# /ck/a?...&u=a1<the real address in base64>): the real address is what the model gets. Adverts are left out.
SEARCH_RESULTS_JS = r"""
(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const real = href => {
    try {
      const parsed = new URL(href || '', location.href);
      const duck = parsed.searchParams.get('uddg');
      if (duck && /\/l\/?$/.test(parsed.pathname)) return duck;
      let packed = parsed.searchParams.get('u') || '';
      if (parsed.pathname.startsWith('/ck/a') && packed.startsWith('a1')) {
        packed = packed.slice(2).replace(/-/g, '+').replace(/_/g, '/');
        return decodeURIComponent(escape(atob(packed + '='.repeat((4 - packed.length % 4) % 4))));
      }
      return parsed.href;
    } catch (e) { return ''; }
  };
  const results = [];
  const add = (link, words) => {
    const address = link ? real(link.getAttribute('href')) : '';
    if (!/^https?:/i.test(address) || /duckduckgo\.com\/y\.js|bing\.com\/aclick|\/clev\?/.test(address)) return;
    results.push({ title: clean(link.textContent), url: address, text: clean(words ? words.textContent : '') });
  };
  for (const box of document.querySelectorAll('article[data-testid="result"]'))           // DuckDuckGo's ordinary page
    if (!box.closest('[data-layout="ad"]')) add(box.querySelector('a[data-testid="result-title-a"]') || box.querySelector('h2 a'), box.querySelector('[data-result="snippet"]'));
  if (!results.length) for (const box of document.querySelectorAll('li.b_algo'))             // Bing
    add(box.querySelector('h2 a'), box.querySelector('.b_caption p') || box.querySelector('p'));
  if (!results.length) for (const box of document.querySelectorAll('.result'))               // Startpage
    add(box.querySelector('a.result-title'), box.querySelector('p.description'));
  if (!results.length) for (const box of document.querySelectorAll('.result')) {             // DuckDuckGo's plain page
    if (box.classList.contains('result--ad') || box.closest('.result--ad')) continue;
    add(box.querySelector('a.result__a'), box.querySelector('.result__snippet'));
  }
  const top = clean(document.body ? document.body.innerText : '').slice(0, 1500);
  return { results, none: !!document.querySelector('.no-results, li.b_no') || /no results|did not match any/i.test(top) };
})()
"""


def search_key():
    """The user's own key for Brave's search service, from search.json ({"brave_key": "..."}), or "" when there is none."""
    try:
        with open(SEARCH_KEY_FILE, encoding="utf-8") as handle:
            return str(json.load(handle).get("brave_key") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""


def ask_search_service(words, token):
    """Brave's search service: results as a list of {title, url, text}. Raises OSError (urllib's errors are) or ValueError."""
    request = urllib.request.Request(SEARCH_API + "?" + urllib.parse.urlencode({"q": words, "count": SEARCH_RESULTS}),
                                     headers={"X-Subscription-Token": token, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as answer:
        data = json.loads(answer.read().decode("utf-8", "replace"))
    plain = lambda text: html.unescape(re.sub(r"<[^>]+>", "", str(text or "")))
    return [{"title": plain(r.get("title")), "url": str(r.get("url") or ""), "text": plain(r.get("description"))}
            for r in (data.get("web") or {}).get("results") or [] if str(r.get("url") or "").lower().startswith(("http://", "https://"))]


def search_listing(words, source, results):
    """What a model gets back from web_search."""
    results = results[:SEARCH_RESULTS]
    count = f"{len(results)} result{'' if len(results) == 1 else 's'}"
    if not results:
        return f"Web search: {words}  (from {source})\nNo results were found for these words."
    out = [f"Web search: {words}  ({count}, from {source})"]
    for number, result in enumerate(results, 1):
        text = " ".join(str(result.get("text") or "").split())
        out.append(f"\n{number}. {' '.join(str(result.get('title') or '(no title)').split())[:160]}\n   {result.get('url')}" +
                   (f"\n   {text[:SEARCH_WORDS]}{'...' if len(text) > SEARCH_WORDS else ''}" if text else ""))
    return "\n".join(out)


def search_site(url):
    """(name, words) when this address is a search on a search site (one of ours, or one a model opens by itself), else None.
    The name is what the site's refusals are kept under."""
    url = str(url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    try:
        parts = urllib.parse.urlsplit(url)
        asked = urllib.parse.parse_qs(parts.query)
    except ValueError:
        return None
    words = " ".join(str((asked.get("q") or asked.get("p") or asked.get("query") or asked.get("text") or [""])[0]).split())
    if not words:
        return None
    bare = lambda address: re.sub(r"(?i)^https?://(www\.)?", "", str(address).split("?")[0]).lower()
    here = bare(url)
    for name, start in [(name, page) for name, page in SEARCH_ENGINES] + list(SEARCH_ALSO):
        if here.rstrip("/") == bare(start).rstrip("/"):
            return name, words
    host = re.sub(r"(?i)^www\.", "", (parts.netloc or "").split(":")[0]).lower()
    return (host, words) if SEARCH_HOSTS.match(host) else None


def search_refusal(page):
    """What a search site answered instead of results (for a page as the browser tools hand it over), or ""."""
    answer = re.search(r"(?m)^Server answer: HTTP (\d{3})", str(page or "")[:700])
    if answer:
        return f"HTTP {answer.group(1)}"
    body = str(page or "").split("TEXT ON THE PAGE", 1)[-1]
    asked = human_check(page) or (len(body) < 1600 and re.search(r"(?i)solve the challenge|complete the challenge|verification required", body))
    return "it asked for proof that a person is there" if asked else ""


def search_resting(name, now=None):
    """What this search site answered when it refused, if that was less than SEARCH_REST_S ago; else ""."""
    when, what = SEARCH_REFUSED.get(name) or (0, "")
    return what if what and (now or time.time()) - when < SEARCH_REST_S else ""


def search_address(query):
    """The address that stands for this search in the engine's memory of what was opened (webmemory.py), so that a search
    run twice is noticed whichever way it was run."""
    return SEARCH_PAGE + urllib.parse.quote_plus(" ".join(str(query or "").lower().split()))      # capitals and spacing aside


class Toolbox:
    def __init__(self, settings, model, conv_dir, browsers, job=None):
        self.s = settings
        self.model = model
        self.conv_dir = conv_dir
        self.browsers = browsers                  # {"mine": Browser, "private": Browser}
        self.job = job                            # set in Persistent mode: the job's folder (job.Job)
        self.cancelled = lambda: False            # the engine points this at Stop, so a long download can be cut short
        touch = settings.get("touch", "chat")
        self.browser = None
        if touch == "private":
            self.browser = browsers["private"]
        elif touch == "pc" and settings.get("pc_chrome", True):
            # his files and programs, but browsing kept apart from his Chrome: the private browser, when he switches that on
            self.browser = browsers["private"] if settings.get("pc_private", False) else browsers["mine"]
        self.sandbox = None                       # set = everything happens in the sandbox computer (sandbox.Sandbox)
        if touch == "sandbox":
            self.browser, self.sandbox = browsers.get("sandbox"), browsers.get("box")
        self.folder = None                        # set = file tools are held inside this one folder
        self.files = self.can_write = False
        if touch == "chat" and settings.get("chat_folder") and os.path.isdir(settings["chat_folder"]):
            self.folder = os.path.realpath(settings["chat_folder"])
            self.files, self.can_write = True, bool(settings.get("chat_folder_write"))
        elif touch == "pc" and settings.get("pc_files", True):
            self.files = self.can_write = True
        self.commands = touch == "pc" and settings.get("pc_commands", True)
        # Mouse and keyboard in any program's window. Off unless switched on: it moves the user's real mouse.
        self.desktop = browsers.get("desktop") if touch == "pc" and settings.get("pc_desktop", False) else None
        self.desktop_off = touch == "pc" and self.desktop is None       # the switch is off (or there is no desktop here)
        self.desktop_spare = browsers.get("desktop")                    # what turn_on_desktop() switches in
        self.stale = False                                              # True = the tool list changed during a reply
        self.screen = touch == "pc" and settings.get("pc_screen", True) and model.get("eyes")
        # Saving files from the web: only where the model can reach the web at all, and only with "Download files" on.
        self.downloads = bool(self.browser or self.commands) and bool(settings.get("may_download", True))
        self.download_dir = os.path.join(job.dir, "downloads") if job else os.path.join(HOME, "Downloads", "Local Models")
        # Making a PDF: wherever the model may write files, and in any conversation that has a job (into the job's folder).
        self.docs = bool(job) or bool(self.files and self.can_write)
        self.persistent = bool(job)               # False = the job is from earlier in the conversation; only its folder is on offer

    def note_visit(self, address):
        """Keep, with the conversation, every web address the model's browser was at, by which browser. This is the list
        Clear works from when it takes the model's browsing out of Chrome's history."""
        address = str(address or "").strip()
        if not address.lower().startswith(("http://", "https://")) or not self.browser:
            return
        mode = getattr(self.browser, "mode", "private")
        seen = self.__dict__.setdefault("_visited", None)
        path = os.path.join(self.conv_dir, "visited.json")
        if seen is None:
            try:
                with open(path, encoding="utf-8") as handle:
                    seen = json.load(handle)
            except (OSError, ValueError):
                seen = {}
            self._visited = seen
        if address in seen.setdefault(mode, []):
            return
        seen[mode].append(address)
        try:
            os.makedirs(self.conv_dir, exist_ok=True)
            with open(path + ".tmp", "w", encoding="utf-8") as handle:
                json.dump(seen, handle)
            os.replace(path + ".tmp", path)
        except OSError:
            pass

    def place(self, name):
        """Where an action happens (the page's title and address, or the window's title): tells an email from a chat message."""
        try:
            if name.startswith("browser_") and self.browser:
                return " ".join(self.browser.where() or ())
            if name.startswith("desktop_") and self.desktop and self.desktop.window:
                return str(self.desktop.window.get("title", ""))
        except Exception:
            pass
        return ""

    # ---- what the model is told it has

    def specs(self):
        out = []
        if self.browser:
            out += BROWSER_SPECS + ([BROWSER_LOOK] if self.model.get("eyes") else [])
        if self.files:
            out += [FILE_SPECS["list_folder"], FILE_SPECS["find_files"], FILE_SPECS["read_file"]]
            if self.can_write:
                out.append(FILE_SPECS["write_file"])
        if self.commands:
            out += PC_SPECS
        if self.screen:
            out.append(SCREEN_SPEC)
        if self.desktop:
            out += DESKTOP_SPECS + (DESKTOP_EYES if self.model.get("eyes") else [])
        elif self.desktop_off:
            out.append(DESKTOP_OFF_SPEC)
        if self.sandbox:
            out += SANDBOX_SPECS + ([SANDBOX_INSTALL_SPEC] if self.s.get("may_install", True) else [])
        if self.downloads:
            out.append(SANDBOX_DOWNLOAD_SPEC if self.sandbox else DOWNLOAD_SPEC)
        if self.docs:
            out.append(PDF_SPEC)
        if self.job:
            out += JOB_SPECS
        if out:
            out.append(WAIT_SPEC)
        return out

    def turn_on_desktop(self, device=None):
        """The user switched desktop control on while a reply was waiting for it."""
        self.desktop = device or self.desktop_spare
        self.desktop_off = self.desktop is None
        self.stale = True

    def names(self):
        return {s["function"]["name"] for s in self.specs()}

    def needs_approval(self, name):
        return name in ACTS

    def describe(self, name, args):
        """One plain line saying what a call does, for the person watching."""
        get = lambda key, n=90: str(args.get(key, ""))[:n]
        thing = (lambda: self.browser.line(args.get("number")) or f"number {args.get('number')}") if self.browser else (lambda: "")
        return {
            "web_search": lambda: f"Search the web for \"{get('query', 120)}\"",
            "browser_open": lambda: f"Open {get('url', 120)}",
            "browser_read": lambda: "Read the page",
            "browser_find": lambda: f"Look for \"{get('words')}\" on the page",
            "browser_click": lambda: f"Click {thing()}",
            "browser_type": lambda: f"Type \"{get('text', 70)}\" into {thing()}" + (" and press Enter" if args.get("press_enter") else ""),
            "browser_key": lambda: f"Press the {get('key', 20)} key",
            "browser_scroll": lambda: f"Scroll {get('direction', 10) or 'down'}",
            "browser_back": lambda: "Go back a page",
            "browser_tabs": lambda: "List the open tabs",
            "browser_use_tab": lambda: f"Switch to tab {get('number', 5)}",
            "browser_look": lambda: "Look at the page (picture)",
            "list_folder": lambda: f"List the folder {get('path', 140)}",
            "find_files": lambda: f"Find files named {get('name', 60)} under {get('folder', 100)}",
            "read_file": lambda: f"Read {get('path', 140)}" + (f" from line {args.get('start_line')}" if args.get("start_line") else ""),
            "write_file": lambda: f"Write the file {get('path', 140)} ({len(str(args.get('content', ''))):,} characters)",
            "run_powershell": lambda: f"Run in PowerShell: {get('command', 400)}",
            "open_on_pc": lambda: f"Open {get('what', 160)} on this PC",
            "look_at_screen": lambda: "Look at the screen (picture)",
            "wait": lambda: f"Wait {spell_time(min(as_number(args.get('seconds')), MAX_WAIT_S))}",
            "download_file": lambda: f"Download {get('url', 200)}" + (f" as {get('name', 80)}" if args.get("name") else ""),
            "make_pdf": lambda: f"Make the PDF {get('name', 90)} ({len(str(args.get('html', ''))):,} characters)",
            "sandbox_run": lambda: f"Run in the sandbox: {get('command', 400)}",
            "sandbox_install": lambda: "Install in the sandbox: " + " ".join(str(p) for p in (args.get("packages") if isinstance(args.get("packages"), list) else [args.get("packages")]))[:200],
            "job_note": lambda: f"Save a finding: {' '.join(get('text', 150).split())}",
            "job_plan": lambda: "Save the plan",
            "job_read": lambda: (f"Read the downloaded file {get('name', 80)}" if args.get("what") == "download" and args.get("name") else
                                 "List the downloaded files" if args.get("what") == "download" else f"Read back the job's {get('what', 12) or 'findings'}") +
                                (f" for \"{get('find', 60)}\"" if args.get("find") else ""),
            "job_report": lambda: f"Save the final report ({len(str(args.get('report', ''))):,} characters)",
            "desktop_windows": lambda: "List the open windows",
            "desktop_use": lambda: f"Bring window {get('number', 5)} to the front" + (lambda t: f": {t}" if t else "")(self.window_title(args.get("number"))),
            "desktop_read": lambda: "Read the window",
            "desktop_click": lambda: f"{ {'double': 'Double-click', 'right': 'Right-click'}.get(args.get('how'), 'Click') } "
                                     f"{self.desktop.line(args.get('number')) or 'number ' + str(args.get('number'))}{self.in_window()}",
            "desktop_click_at": lambda: f"Click at position ({get('x', 6)}, {get('y', 6)}) on the picture{self.in_window()}",
            "desktop_type": lambda: f"Type \"{get('text', 200)}\" into " + (self.desktop.line(args.get("number")) if args.get("number") else "whatever has the cursor") +
                                    self.in_window() + (" and press Enter" if args.get("press_enter") else ""),
            "desktop_key": lambda: f"Press {get('keys', 30)}{self.in_window()}",
            "desktop_scroll": lambda: f"Scroll {get('direction', 10) or 'down'}{self.in_window()}",
            "desktop_look": lambda: f"Look at the window (picture){self.in_window()}",
        }.get(name, lambda: f"{name} {json.dumps(args)[:120]}")()

    def in_window(self):
        return f" in the window \"{self.desktop.window['title'][:60]}\"" if self.desktop and self.desktop.window else ""

    def window_title(self, number):
        try:
            return self.desktop.listed[int(number) - 1]["title"][:70]
        except (TypeError, ValueError, IndexError, AttributeError):
            return ""

    # ---- searching the web

    def web_search(self, query, lead=""):
        """Up to ten results for these words, as a short list: title, address, a few words. With a search key (search.json)
        Brave's search service is asked and no page is loaded. Without one, a search site's results page is opened in the
        model's browser tab and the results are read off it: the sites in SEARCH_ENGINES in order, leaving out any that
        refused a search in the last SEARCH_REST_S. A site that refuses now (an error page, a check that a person is
        there, a page with no list of results) is noted and the next is asked: the refusing page is never what the model
        gets. If every one is resting, the one that refused longest ago is asked again, so searching is never just off.
        `lead` is a first line for the result (browser_open uses it to say why a search page was not what came back)."""
        words = " ".join(str(query or "").split())
        if not words:
            raise ToolError("Say what to search for: web_search needs the words in \"query\".")
        lead = lead + "\n\n" if lead else ""
        note = ""
        token = search_key()
        if token:
            try:
                return lead + search_listing(words, "Brave Search", ask_search_service(words, token))
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                note = f"; the search key's service did not answer: {' '.join(str(exc).split())[:80].replace('(', '[').replace(')', ']')}"
        engines = [engine for engine in SEARCH_ENGINES if not search_resting(engine[0])]
        if not engines:
            engines = [min(SEARCH_ENGINES, key=lambda engine: SEARCH_REFUSED[engine[0]][0])]
        refused, empty = [], []
        for name, start in engines:
            address = start + urllib.parse.quote_plus(words)
            self.note_visit(address)
            try:
                page = self.browser.open(address)
                found = self.browser.js(SEARCH_RESULTS_JS)
            except BrowserError as exc:
                if not self.browser.connected():
                    raise                                 # the browser itself is not there: that is not the search site's doing
                page, found = "", {"error": " ".join(str(exc).split())[:80]}
            if isinstance(found, dict) and found.get("results"):
                SEARCH_REFUSED.pop(name, None)
                others = "".join(f"; {site} answered {what}" for site, what in refused)
                return lead + search_listing(words, name + others.replace("(", "[").replace(")", "]") + note, found["results"])
            if isinstance(found, dict) and found.get("none") and not search_refusal(page):
                empty.append(name)
                continue
            what = search_refusal(page) or (found.get("error") if isinstance(found, dict) and found.get("error") else "a page with no list of results")
            SEARCH_REFUSED[name] = (time.time(), what)
            refused.append((name, what.replace("it asked", "asked")))
        if empty:
            return lead + search_listing(words, " and ".join(empty) + note, [])
        return (lead + f"Web search: {words}\nNo search site gave results: " + "; ".join(f"{site} answered {what}" for site, what in refused) +
                f". {refused[-1][0]}'s page is what the browser tab shows now.")

    # ---- running one

    def run(self, name, args):
        """(text for the model, picture bytes or None). Raises ToolError / BrowserError for refusals."""
        if name not in self.names():
            raise ToolError(f"There is no tool named {name} here. The tools are: {', '.join(sorted(self.names())) or 'none'}.")
        if name == "web_search":
            return self.web_search(args.get("query")), None
        if name.startswith("browser_"):
            b = self.browser
            if name == "browser_look":
                b.ensure()
                return "A picture of the page as it looks now is attached.", b.screenshot()
            call = {"browser_open": lambda: b.open(args.get("url")), "browser_read": b.read,
                    "browser_find": lambda: b.find(args.get("words")), "browser_click": lambda: b.click(args.get("number")),
                    "browser_type": lambda: b.type(args.get("number"), args.get("text"), bool(args.get("press_enter"))),
                    "browser_key": lambda: b.key(args.get("key")), "browser_scroll": lambda: b.scroll(args.get("direction")),
                    "browser_back": b.back, "browser_tabs": b.tabs, "browser_use_tab": lambda: b.use_tab(args.get("number"))}[name]
            # A model that opens a search site's page
            # itself gets the same treatment as web_search: a site that refused lately is not loaded, and a refusal is
            # never what it gets back; the same words are searched on a site that answers. Any other page is untouched.
            asked = search_site(args.get("url")) if name == "browser_open" else None
            if asked and search_resting(asked[0]):
                ago = max(1, round((time.time() - SEARCH_REFUSED[asked[0]][0]) / 60))
                return self.web_search(asked[1], lead=f"{asked[0]} was not opened: it refused a search {ago} minute{'' if ago == 1 else 's'} ago "
                                                      f"({SEARCH_REFUSED[asked[0]][1]}). The same words were searched on a site that answers:"), None
            if name == "browser_open":
                self.note_visit(args.get("url"))
            page = call()
            self.note_visit(next((line[9:] for line in str(page).splitlines()[:3] if line.startswith("Address: ")), ""))
            if asked and search_refusal(page):
                what = search_refusal(page)
                SEARCH_REFUSED[asked[0]] = (time.time(), what)
                return self.web_search(asked[1], lead=f"{asked[0]} refused this search ({what}). The same words were searched on a site that answers:"), None
            return cut(page), None
        if name.startswith("desktop_") and not self.desktop:
            raise NeedSetup("desktop", "Desktop control (mouse and keyboard) is switched off.")
        if name.startswith("desktop_"):
            d = self.desktop
            if name == "desktop_look":
                return d.look()
            call = {"desktop_windows": d.windows, "desktop_use": lambda: d.use(args.get("number")), "desktop_read": d.read,
                    "desktop_click": lambda: d.click(args.get("number"), args.get("how") or "left"),
                    "desktop_click_at": lambda: d.click_at(args.get("x"), args.get("y"), args.get("how") or "left"),
                    "desktop_type": lambda: d.type(args.get("text"), args.get("number"), bool(args.get("press_enter"))),
                    "desktop_key": lambda: d.key(args.get("keys")), "desktop_scroll": lambda: d.scroll(args.get("direction"))}[name]
            return cut(call()), None
        if name == "list_folder":
            return self.list_folder(args.get("path")), None
        if name == "find_files":
            return self.find_files(args.get("folder"), args.get("name")), None
        if name == "read_file":
            return self.read_file(args.get("path"), args.get("start_line"))
        if name == "write_file":
            return self.write_file(args.get("path"), args.get("content")), None
        if name == "run_powershell":
            return self.run_powershell(args.get("command")), None
        if name == "open_on_pc":
            return self.open_on_pc(args.get("what")), None
        if name == "look_at_screen":
            return grab_screen(args.get("screen"))
        if name == "wait":                              # the engine does the waiting itself, so that Stop cuts it short
            return f"Waited {spell_time(min(as_number(args.get('seconds')), MAX_WAIT_S))}.", None
        if name == "sandbox_run":
            return self.sandbox_run(args.get("command")), None
        if name == "sandbox_install":
            try:
                return self.sandbox.install(args.get("packages"), cancelled=self.cancelled), None
            except SandboxError as exc:
                raise ToolError(str(exc))
        if name == "download_file":
            return (self.sandbox_download(args.get("url"), args.get("name")) if self.sandbox else self.download_file(args.get("url"), args.get("name"))), None
        if name == "make_pdf":
            return self.make_pdf(args.get("name"), args.get("html")), None
        if name == "job_note":
            return self.job.note(args.get("text"), args.get("source")), None
        if name == "job_plan":
            return self.job.plan(args.get("plan")), None
        if name == "job_read":
            return cut(self.job.read(args.get("what"), args.get("find"), args.get("start_line"), args.get("name"))), None
        if name == "job_report":
            return self.job.report(args.get("report")), None
        raise ToolError(f"There is no tool named {name}.")

    # ---- the sandbox computer

    def sandbox_run(self, command):
        started = time.time()
        try:
            code, output = self.sandbox.run(command, timeout=300, cancelled=self.cancelled)
        except SandboxError as exc:
            raise ToolError(str(exc))
        return f"Finished in {time.time() - started:.1f} s with exit code {code}.\n" + (cut(output, 9000) or "(no output)")

    def sandbox_download(self, url, name=None):
        """The same as download_file, but the file is fetched by the sandbox and stays there: it never touches this PC."""
        import shlex
        import urllib.parse
        url = str(url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise ToolError("Only web addresses starting with http:// or https:// can be downloaded.")
        wanted = str(name or "").strip() or urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path)) or "download"
        wanted = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]', "_", os.path.basename(wanted.replace("\\", "/"))).strip("._")[:150] or "download"
        script = (f"set -e; mkdir -p ~/downloads; cd ~/downloads; name={shlex.quote(wanted)}; n=1; "
                  'while [ -e "$name" ]; do n=$((n+1)); name="${n}_"' + shlex.quote(wanted) + "; done; "
                  f"curl -L --fail --silent --show-error --max-time 900 --max-filesize {MAX_DOWNLOAD} -A 'Mozilla/5.0 (X11; Linux x86_64) LocalModels/1.0' "
                  f'-o "$name" -- {shlex.quote(url)}; echo "SAVED ~/downloads/$name"; echo "SIZE $(stat -c %s "$name")"; echo "KIND $(file -b "$name" | cut -c1-120)"')
        try:
            code, output = self.sandbox.run(script, timeout=960, cancelled=self.cancelled)
        except SandboxError as exc:
            raise ToolError(str(exc))
        got = dict(line.split(" ", 1) for line in output.splitlines() if line.startswith(("SAVED ", "SIZE ", "KIND ")))
        if code != 0 or "SAVED" not in got:
            raise ToolError(f"The download did not work: {(output.strip().splitlines() or ['no reason given'])[-1][:300]}")
        return (f"Saved in the sandbox: {got['SAVED']} ({int(got.get('SIZE', 0)):,} bytes; {got.get('KIND', 'unknown kind')}). It is on the sandbox "
                "computer, not on the user's PC, and has not been opened or run. Look at it with sandbox_run (file, cat, strings, unzip -l, sha256sum).")

    # ---- making a PDF (Chrome prints the page to a file, with no window)

    def make_pdf(self, name, content):
        import html as html_mod
        import pathlib
        import tempfile
        chrome = browser_mod.chrome_path()
        if not chrome:
            raise ToolError("Making a PDF needs Google Chrome, which is not installed on this PC.")
        content = str(content or "").strip()
        if not content:
            raise ToolError("Give the document's content in `html`.")
        if len(content) > 3_000_000:
            raise ToolError("That is more than 3,000,000 characters; make it in parts.")
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", os.path.basename(str(name or "document").replace("\\", "/"))).strip(" .")[:120] or "document"
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        if "<" not in content:                              # plain text
            content = "<pre style='font:inherit'>" + html_mod.escape(content) + "</pre>"
        # Nothing in it runs or reaches into this PC's files: it is a document, not a program.
        content = re.sub(r"(?is)<(script|iframe|object|embed|frame|frameset)\b.*?</\1\s*>|<(script|iframe|object|embed|frame|link|meta|base)\b[^>]*>", "", content)
        body = re.search(r"(?is)<body[^>]*>(.*)</body>", content)
        own_style = "".join(re.findall(r"(?is)<style\b.*?</style>", content)) if body else ""
        named = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", content)
        heading = html_mod.escape(re.sub(r"<[^>]+>", "", named.group(1)).strip()[:150]) if named else html_mod.escape(name[:-4])
        page = ("<!doctype html><html><head><meta charset='utf-8'><title>" + heading + "</title><meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; "
                "img-src https: http: data:; style-src 'unsafe-inline'; font-src data:\">" + PDF_STYLE + own_style + "</head><body>" +
                (body.group(1) if body else content) + "</body></html>")
        folder = self.job.dir if self.job else self.folder if (self.folder and self.can_write) else self.download_dir
        os.makedirs(folder, exist_ok=True)
        stem, full, n = name[:-4], os.path.join(folder, name), 1
        while os.path.exists(full):
            n += 1
            full = os.path.join(folder, f"{stem} ({n}).pdf")
        work = tempfile.mkdtemp(prefix="lm-pdf-")
        try:
            source = os.path.join(work, "page.html")
            with open(source, "w", encoding="utf-8") as handle:
                handle.write(page)
            try:
                subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", f"--user-data-dir={os.path.join(work, 'profile')}",
                                "--no-pdf-header-footer", f"--print-to-pdf={full}", pathlib.Path(source).as_uri()],
                               capture_output=True, timeout=120, stdin=subprocess.DEVNULL, creationflags=sysinfo.NO_WINDOW)
            except subprocess.TimeoutExpired:
                raise ToolError("Chrome took more than two minutes to make the PDF. Try with less content, or without pictures.")
            if not os.path.isfile(full) or os.path.getsize(full) < 200:
                raise ToolError("Chrome did not produce the PDF. Check that the content is ordinary HTML and try again.")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self.remember_original(full, False)
        return f"Saved the PDF: {full} ({os.path.getsize(full):,} bytes). Tell the user where it is."

    # ---- saving a file from the web

    def download_file(self, url, name=None):
        import urllib.error
        import urllib.parse
        import urllib.request
        url = str(url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise ToolError("Only web addresses starting with http:// or https:// can be downloaded.")
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocalModels/1.0", "Accept": "*/*"})
        try:
            resp = urllib.request.urlopen(request, timeout=60)
        except urllib.error.HTTPError as exc:
            raise ToolError(f"The site answered {exc.code} ({exc.reason}) for that address" +
                            (": it wants a sign-in, or it does not let programs fetch it. If the page opens in the browser, read it there or use "
                             "its own download link; if it does not, this site is closed to you, so use another source." if exc.code in (401, 403) else "."))
        except (OSError, ValueError) as exc:
            raise ToolError(f"That address could not be reached: {getattr(exc, 'reason', exc)}")
        with resp:
            if not resp.geturl().lower().startswith(("http://", "https://")):
                raise ToolError("That address led somewhere that is not a web address, so nothing was saved.")
            kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
            given = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', resp.headers.get("Content-Disposition") or "")
            wanted = str(name or "").strip() or (urllib.parse.unquote(given.group(1)) if given else "") or \
                urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(resp.geturl()).path))
            wanted = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", os.path.basename(wanted.replace("\\", "/"))).strip(" .")[:150] or "download"
            if not os.path.splitext(wanted)[1]:
                wanted += {"application/pdf": ".pdf", "text/html": ".html", "text/plain": ".txt", "application/json": ".json", "text/csv": ".csv",
                           "image/jpeg": ".jpg", "image/png": ".png", "application/zip": ".zip"}.get(kind, "")
            if wanted.lower().endswith(PROGRAM_ENDS) and not self.s.get("may_install", True):
                raise ToolError(f"{wanted} is a program or script, and Installing or removing programs is switched off in this app, so it was not "
                                "saved. Do not look for another way to get it; tell the user it is waiting for them.")
            size = as_number(resp.headers.get("Content-Length"))
            if size > MAX_DOWNLOAD:
                raise ToolError(f"That file is {size / 2**30:.1f} GB, more than the {MAX_DOWNLOAD >> 30} GB this tool saves.")
            os.makedirs(self.download_dir, exist_ok=True)
            stem, extension = os.path.splitext(wanted)
            full, n = os.path.join(self.download_dir, wanted), 1
            while os.path.exists(full):                 # never write over something that is already there
                n += 1
                full = os.path.join(self.download_dir, f"{stem} ({n}){extension}")
            temp, got = full + ".part", 0
            try:
                with open(temp, "wb") as handle:
                    while True:
                        block = resp.read(262144)
                        if not block:
                            break
                        got += len(block)
                        if got > MAX_DOWNLOAD:
                            raise ToolError(f"The download was stopped at {MAX_DOWNLOAD >> 30} GB.")
                        if self.cancelled():
                            raise ToolError("The download was stopped.")
                        handle.write(block)
                os.replace(temp, full)
            except (OSError, ToolError) as exc:
                try:
                    os.remove(temp)
                except OSError:
                    pass
                raise exc if isinstance(exc, ToolError) else ToolError(f"The download broke off: {exc}")
        self.remember_original(full, False)             # so Undo file changes removes it
        return f"Saved {full} ({got:,} bytes{', ' + kind if kind else ''}). It has not been opened or run." + \
            (f" To read it: job_read with what \"download\" and name \"{os.path.basename(full)}\" (add `find` to get only the lines with a phrase)." if self.job else "")

    # ---- files

    def resolve(self, path, writing=False):
        path = str(path or "").strip().strip('"')
        if not path:
            raise ToolError("Give a file or folder path.")
        path = os.path.expandvars(os.path.expanduser(path))
        if not os.path.isabs(path):
            path = os.path.join(self.folder or HOME, path)
        full = os.path.realpath(path)
        if self.folder and not inside(full, self.folder):
            raise ToolError(f"That is outside the folder you were given ({self.folder}). Only that folder is available.")
        if is_secret(full):
            raise ToolError("That location holds passwords, keys or sign-in data, so it is not available through this tool.")
        if writing:
            if not self.can_write:
                raise ToolError("You may read here but not change anything. Tell the user if a change is needed.")
            for root in NO_WRITE:
                if root and inside(full, os.path.realpath(root)):
                    raise ToolError(f"Files under {root} cannot be changed through this tool.")
            if len(os.path.splitdrive(full)[1].strip("\\/")) == 0:
                raise ToolError("That is a whole drive, not a file.")
        return full

    def list_folder(self, path):
        full = self.resolve(path or (self.folder or HOME))
        if not os.path.isdir(full):
            raise ToolError(f"{full} is not a folder" + (" (it is a file: use read_file)." if os.path.isfile(full) else " or does not exist."))
        try:
            entries = sorted(os.scandir(full), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError as exc:
            raise ToolError(f"Could not open that folder: {exc.strerror or exc}")
        lines = [f"Folder {full} ({len(entries)} item(s)):"]
        for entry in entries[:300]:
            try:
                stat = entry.stat()
                when = time.strftime("%Y-%m-%d", time.localtime(stat.st_mtime))
                lines.append(f"  [folder] {entry.name}" if entry.is_dir() else f"  {entry.name}   {stat.st_size:,} bytes   {when}")
            except OSError:
                lines.append(f"  {entry.name}   (cannot be read)")
        if len(entries) > 300:
            lines.append(f"  ... and {len(entries) - 300} more")
        return "\n".join(lines)

    def find_files(self, folder, pattern):
        root = self.resolve(folder or (self.folder or HOME))
        pattern = str(pattern or "").strip()
        if not pattern:
            raise ToolError("Say what name to look for, for example *.pdf or budget*.")
        if not any(ch in pattern for ch in "*?"):
            pattern = f"*{pattern}*"
        hits, looked, skip = [], 0, {"node_modules", ".git", "__pycache__", "appdata", "$recycle.bin", "windows", "venv", ".venv"}
        for here, subdirs, names in os.walk(root):
            subdirs[:] = [d for d in subdirs if d.lower() not in skip]
            for name in names + subdirs:
                looked += 1
                if fnmatch.fnmatch(name.lower(), pattern.lower()):
                    full = os.path.join(here, name)
                    if not is_secret(full):
                        hits.append(full)
            if len(hits) >= 100 or looked > 150_000:
                break
        if not hits:
            return f"Nothing named like {pattern} under {root} (looked at {looked:,} names)."
        return f"{len(hits)} match(es) for {pattern} under {root}" + (" (stopped at 100)" if len(hits) >= 100 else "") + ":\n" + \
            "\n".join("  " + hit for hit in hits[:100])

    def read_file(self, path, start_line=None):
        full = self.resolve(path)
        if os.path.isdir(full):
            raise ToolError("That is a folder: use list_folder.")
        if not os.path.isfile(full):
            raise ToolError(f"There is no file at {full}.")
        size = os.path.getsize(full)
        extension = os.path.splitext(full)[1].lower()
        if extension in IMAGES:
            if not self.model.get("eyes"):
                raise ToolError("That is a picture, and this model cannot look at pictures.")
            return f"The picture {full} is attached.", shrink_image(full)
        if size > 30 << 20:
            raise ToolError(f"That file is {size / 2**20:.0f} MB, too big to read here.")
        with open(full, "rb") as handle:
            raw = handle.read()
        if b"\x00" in raw[:4000]:
            raise ToolError(f"{os.path.basename(full)} is not a text file ({size:,} bytes), so it cannot be read here.")
        lines = raw.decode("utf-8", "replace").splitlines()
        try:
            first = max(1, int(start_line or 1))
        except (TypeError, ValueError):
            first = 1
        out, used, last = [], 0, first - 1
        for number in range(first, len(lines) + 1):
            line = lines[number - 1]
            if used + len(line) > MAX_RESULT - 300 and out:
                break
            out.append(line[:3000])
            used += len(line) + 1
            last = number
        note = f"{full}: lines {first} to {last} of {len(lines)}."
        if last < len(lines):
            note += f" More follows: read_file with start_line {last + 1}."
        return note + "\n" + "\n".join(out), None

    def write_file(self, path, content):
        full = self.resolve(path, writing=True)
        content = "" if content is None else str(content)
        if len(content) > 600_000:
            raise ToolError("That is more than 600,000 characters; write it in smaller files.")
        if os.path.isdir(full):
            raise ToolError("That path is a folder.")
        existed = os.path.isfile(full)
        note = self.remember_original(full, existed)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        temp = full + ".writing.tmp"
        with open(temp, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(temp, full)
        return f"{'Replaced' if existed else 'Created'} {full} ({len(content):,} characters). {note}"

    def remember_original(self, full, existed, by="tool"):
        """Keep the original of a file the first time this conversation changes it, so Undo can put it back. `by` says how
        the app knows about the file: "tool" (one of its own tools wrote it: certain) or "command" (it appeared in the
        user's folders while a command of the model's ran: likely, not certain)."""
        index_path = os.path.join(self.conv_dir, "changed.json")
        try:
            with open(index_path, encoding="utf-8") as handle:
                index = json.load(handle)
        except (OSError, ValueError):
            index = []
        if any(os.path.normcase(entry["file"]) == os.path.normcase(full) for entry in index):
            return "The version from before this conversation is still kept."
        backup = None
        if existed:
            folder = os.path.join(self.conv_dir, "backup")
            os.makedirs(folder, exist_ok=True)
            backup = os.path.join(folder, f"{len(index) + 1:03d}_{os.path.basename(full)}")
            shutil.copy2(full, backup)
        index.append({"file": full, "backup": backup, "when": time.time(), "by": by, "dir": os.path.isdir(full)})
        os.makedirs(self.conv_dir, exist_ok=True)
        temp = index_path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(index, handle, indent=1)
        os.replace(temp, index_path)
        return "The original was kept and can be put back with Undo file changes." if existed else "It is a new file; Undo file changes removes it."

    # ---- the PC

    def run_powershell(self, command):
        command = str(command or "").strip()
        if not command:
            raise ToolError("Give a command to run.")
        script = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ProgressPreference = 'SilentlyContinue'\n" + command
        started = time.time()
        try:
            done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                                  stdin=subprocess.DEVNULL, cwd=HOME, creationflags=sysinfo.NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise ToolError("The command was stopped after 2 minutes without finishing. A command here must end by itself "
                            "(to start a program and leave it running, use open_on_pc).")
        output = (done.stdout or "") + (("\n[errors]\n" + done.stderr) if (done.stderr or "").strip() else "")
        try:                                       # what the command left in the user's folders is written down, so Clear can take it away
            for made in made_since(started, command):
                self.remember_original(made, False, by="command")
        except Exception:
            pass
        return f"Finished in {time.time() - started:.1f} s with exit code {done.returncode}.\n" + (cut(output.strip(), 9000) or "(no output)")

    def open_on_pc(self, what):
        what = str(what or "").strip().strip('"')
        if not what:
            raise ToolError("Say what to open.")
        candidate = os.path.expandvars(os.path.expanduser(what))
        if os.path.exists(candidate):
            full = os.path.realpath(candidate)
            if is_secret(full):
                raise ToolError("That location holds passwords, keys or sign-in data, so it is not opened.")
            os.startfile(full)
            return f"Opened {full}" + (" in File Explorer." if os.path.isdir(full) else " in its usual program.")
        try:
            done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                   "Start-Process -FilePath $args[0]", what], capture_output=True, text=True, timeout=30,
                                  stdin=subprocess.DEVNULL, creationflags=sysinfo.NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise ToolError("Windows took too long to open that.")
        if done.returncode != 0 or (done.stderr or "").strip():
            raise ToolError(f"Windows could not open \"{what}\": {(done.stderr or '').strip().splitlines()[0][:200] if done.stderr.strip() else 'unknown reason'}")
        return f"Opened {what}."


def undo_changes(conv_dir):
    """Put back every file this conversation changed and remove the ones it created. Returns lines for the user."""
    index_path = os.path.join(conv_dir, "changed.json")
    try:
        with open(index_path, encoding="utf-8") as handle:
            index = json.load(handle)
    except (OSError, ValueError):
        return ["This conversation has not changed any files."]
    lines = []
    for entry in reversed(index):
        try:
            if entry.get("backup"):
                shutil.copy2(entry["backup"], entry["file"])
                lines.append(f"Put back the original of {entry['file']}")
            elif os.path.isfile(entry["file"]):
                os.remove(entry["file"])
                lines.append(f"Removed {entry['file']} (it was new)")
        except OSError as exc:
            lines.append(f"Could not undo {entry['file']}: {exc.strerror or exc}")
    os.replace(index_path, index_path + f".undone-{int(time.time())}")
    return lines or ["Nothing to undo."]


def changed_files(conv_dir):
    try:
        with open(os.path.join(conv_dir, "changed.json"), encoding="utf-8") as handle:
            return [entry["file"] for entry in json.load(handle)]
    except (OSError, ValueError):
        return []


def shrink_image(path_or_bytes, longest=1568):
    """JPEG bytes no larger than `longest` pixels on its long side."""
    from PIL import Image
    image = Image.open(io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, (bytes, bytearray)) else path_or_bytes)
    image = image.convert("RGB")
    image.thumbnail((longest, longest))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80)
    return out.getvalue()


def screens():
    """Every screen of this PC as (left, top, right, bottom) in real pixels: the main one first, then left to right."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.windll.user32

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    found = []

    def each(handle, _dc, _rect, _data):
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(MonitorInfo)
        if user.GetMonitorInfoW(ctypes.c_void_p(handle), ctypes.byref(info)):
            r = info.rcMonitor
            found.append((not (info.dwFlags & 1), r.left, (r.left, r.top, r.right, r.bottom)))
        return 1

    callback = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)(each)
    before = None
    try:                                           # real pixels, the same as the capture uses, whatever the scaling is
        user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        before = user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    try:
        user.EnumDisplayMonitors(None, None, callback, None)
    finally:
        if before:
            user.SetThreadDpiAwarenessContext(ctypes.c_void_p(before))
    return [rect for _other, _left, rect in sorted(found)]


def grab_screen(which=None):
    """(what it is, a picture of one screen shrunk so a model can take it in). `which` counts from 1, the main screen."""
    try:
        from PIL import ImageGrab
        rects = screens()
        try:
            number = int(which) if which not in (None, "") else 1
        except (TypeError, ValueError):
            number = 1
        if not rects:
            image, number = ImageGrab.grab(), 1
        else:
            number = min(max(number, 1), len(rects))
            image = ImageGrab.grab(bbox=rects[number - 1], all_screens=True)
    except Exception as exc:
        raise ToolError(f"The screen could not be captured: {exc}")
    image = image.convert("RGB")
    image.thumbnail((1600, 1600))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=72)
    count = max(len(rects), 1)
    where = ""
    if count > 1:
        main = rects[0]
        sides = ["the main screen" if i == 0 else f"screen {i + 1}, to the {'left' if r[0] < main[0] else 'right' if r[0] > main[0] else 'top' if r[1] < main[1] else 'bottom'} of the main one"
                 for i, r in enumerate(rects)]
        where = f" This PC has {count} screens: " + "; ".join(sides) + ". Ask for another one with its number."
    return f"A picture of screen {number} of {count} as it is now is attached.{where}", out.getvalue()


DesktopError = desktop_mod.DesktopError
SandboxError = sandbox_mod.SandboxError
BrowserError = browser_mod.BrowserError
NeedSetup = browser_mod.NeedSetup
