# Local Models

One window for chatting with and testing AI models that run entirely on your own Windows PC. Nothing is a hosted
service: the models are files on your disk, served by [llama.cpp](https://github.com/ggml-org/llama.cpp) on
`127.0.0.1`.

It is a test harness as much as a chat app. A model can be given a browser, your PC or nothing at all, each
ability on its own switch, and you watch every step it takes: its thinking, each action, what came back.

## Install

1. Download this repository (green **Code** button, **Download ZIP**, unpack it) or `git clone` it. Put it
   somewhere with room, not inside OneDrive.
2. Double-click **`Install.cmd`**.

It checks the PC, downloads the model engine, shows a list of models to tick (each marked with whether it fits
your graphics card), downloads those, makes a **Local Models** shortcut on the Desktop, tries the smallest
model with one question and opens the app. Run it again any time to add models; it skips what is there.

**Needs:** Windows 10 or 11, an NVIDIA graphics card with a current driver, and disk room for the models you
pick (1 GB to 40 GB each). Python 3.11 or newer is installed for you if it is missing, and so is Chrome if
neither Chrome nor Edge is there (both through winget, which may ask for administrator rights).

**What is downloaded, from where:** llama.cpp `b13590` from its GitHub releases (666 MB); Pillow from PyPI;
each model from its publisher's repository on Hugging Face at one exact commit. Every engine and model file
is checked against a SHA-256 recorded in `setup\engine.lock.json` and `setup\models.lock.json` before it is
used, and `gguf_check.py` reads each new model file's header (read-only) for anything unusual. Nothing in
this repository is a model or a program you did not get from its maker.

## The models in the list

"Needs" is graphics memory with the model loaded by this app at 32K tokens of memory, measured on an RTX 5090.
A model bigger than your card still runs, but spills into ordinary memory and is many times slower.

| Model | Download | Needs | |
|---|---|---|---|
| LFM3 1.7B Uncensored | 1.1 GB | 2.0 GB | The smallest. Very fast. Keep it on *Think first* |
| Nemotron 3.5 Bolt E4B Uncensored | 5.1 GB | 4.5 GB | Small and quick |
| Qwen3.5 9B (stock) | 6.6 GB | 7.6 GB | Reads images. A small stock model for comparison |
| MiniCPM5 15B Uncensored | 9.3 GB | 10.1 GB | |
| Muse-Glimmer 1.5 30B Uncensored, small build | 11.8 GB | 12.0 GB | Reads images. A 30B model squeezed to fit a 16 GB card |
| LFM2.5 24B Uncensored | 15.4 GB | 15.6 GB | |
| Muse-Glimmer 1.5 30B Uncensored | 20.8 GB | 20.1 GB | Reads images. Passed the hard persistent-job test |
| Inkling 2 Mini Uncensored, and stock | 17.2 GB each | 17.6 GB | Reads images |
| Gemma 4 31B Heretic | 18.7 GB | 21.7 GB | |
| Qwen 4 35B Uncensored, and stock | 39.5 GB, 36.1 GB | 24.0 GB, 23.7 GB | Reads images. Most of the testing was done with the uncensored one; the installer suggests it when it fits |
| NemoChonk Nano 95B Uncensored (preview) | 32.3 GB | 29.0 GB | Reads images. Needs a 32 GB card |

**"Uncensored"** means a third party removed the model's refusals (AtomicChat for most; the Gemma one is by
its own publisher). They are not the original makers' releases. Each model has its own licence on its Hugging
Face page; read it before using a model for work.

Any other `.gguf` model file you put in the models folder shows up in the app by itself (*More models on this
PC*), as does anything Ollama or LM Studio has.

## Using it

Under the message box are four buttons:

| Button | What it is |
|---|---|
| **Clear** | Remove this chat, or everything, and what the model did: files it made, pages it visited, downloads. Unloads the model too |
| **Persistent** | For jobs of hours. The job gets a folder (goal, plan, findings, report), the same model checks on the work every 20 minutes or 40 actions with a fresh memory, and the job carries on after a restart. Type while it works: what you add becomes part of the job |
| **What it may touch** | *Just chat* (nothing), *Browser only* (a private browser with none of your logins), *Sandbox computer* (see below), or *My real PC* (your Chrome, programs, files, mouse and keyboard, each on its own switch) |
| **The model** | Pick one, *Think first* or *Fast*, the list of uncensored models with the card each fits |

In the access menu:

- **What it is allowed to do**: sign in, send messages, send email, download, delete, install, change Windows
  settings, buy things, pass human checks. **Off means refused outright**, by the app, after the model has
  decided. Buying and passing human checks are off to begin with.
- **Ask before it acts**: every click, keystroke, command and file change waits for your OK.
- **God mode**: everything on and nothing asked. Buying is not part of it. Switching it off puts every switch
  back.
- **Settings › Plain model** sends a model no instructions beyond its tools, and *Show what the model is told*
  shows the exact text, so you can see how a model behaves without this app's wording.

The grey line under the box always says what the current choices allow.

**Browsing that does not go round in circles.** The app, not the model, keeps count while a model browses:
a page that is really a server error says so with the real answer (`HTTP 502`), a site that fails three times
in a row is left alone for five minutes, and an address or search opened before comes back with a line
saying when and what it showed. In a Persistent job, six such repeats in twenty actions bring the supervisor
in early. One read of a page hands over the screen and five screens below it. Unless **Plain model** is on,
the model is also given a short guide to browsing well.

**Your own Chrome.** The first time a model needs it, the conversation shows the steps: load the small
extension in `chrome-helper\` (Chrome › Extensions › Developer mode › Load unpacked). After that the model
works in its own tab, signed in as you.

## The Sandbox computer (optional, one more double-click)

For anything you do not want run on your own Windows system: sketchy sites, unknown downloads, installing and
trying software. Double-click **`Add the Sandbox.cmd`** after installing. It takes about ten minutes and 1.5 GB
of downloads, and then **Sandbox computer** can be chosen in the access menu. God mode works there too, and
stays there.

It is a Linux system of its own inside this PC (a WSL 2 system named `lm-sandbox`, in the app's `sandbox`
folder), built from Canonical's Ubuntu 24.04 image. The model gets a browser that runs inside it, a command
line as an ordinary user, an installer for packages from Ubuntu's archive, and downloads that land there.
Everything it does stays on the sandbox's own virtual disk; *Reset it to new* in the app's menu puts back the
clean copy.

- **It needs WSL 2.** If Windows does not have it yet, the script says so: open Terminal as administrator,
  run `wsl --install --no-distribution`, restart, run `Add the Sandbox.cmd` again. Other WSL systems on the
  PC are not touched.
- **The wall is tested, not assumed.** The build ends with about twenty checks run from the inside as the
  model's user: not root and no way to it, no Windows drives, no Windows programs, nothing writable outside
  its home, no way to this app or the model server. If one fails the build stops and says which, and the app
  checks the main ones again itself before a model works there. Run them any time:
  `.venv\Scripts\python setup\make_sandbox.py test`.
- **What it is not:** a full virtual machine. Every WSL system shares one Linux kernel, so treat it as a
  strong wall, not a perfect one. It can reach the internet and your home network. It runs Linux programs
  only: a Windows `.exe` can be downloaded and examined there, not run. Close Docker Desktop while a model
  uses it.
- To remove it: `.venv\Scripts\python setup\make_sandbox.py remove`.

## Bigger working memory, for long jobs (one more double-click)

A model's **working memory** (its "context") is how much of the conversation and of its own work it can hold at
once, counted in tokens (a token is about three quarters of a word). Until a model has been measured on your PC
the app starts it with **32,768 tokens**, which is safe on any card and small for a long job: every time it
fills, the app folds the older steps into a summary, and detail is lost. Most models were trained for far more.

Double-click **`Tune the memory.cmd`**. For each installed model it finds the largest working memory that
really fits your graphics card and saves it. Close other things that use the graphics card first; it takes a
few minutes per model and will not start while a model is loaded.

How it decides, so the result can be trusted:

1. The model is loaded at 32,768 tokens and asked to write a paragraph. That is its normal speed.
2. It is loaded again at larger sizes, largest first (262,144, then 196,608, 131,072, 98,304, 65,536, 49,152),
   never more than the model was trained for.
3. The first size at which it still writes at 75% of its normal speed or better, with at least 1 GB of graphics
   memory left free, is saved. A size that does not fit pushes part of the model into ordinary memory and it
   becomes several times slower; the speed check is what catches that.

The result is `memory.json` in the app's folder, one entry per model file. The app reads it each time it starts
a model, and the model menu then says "remembers N tokens" with the new number.

    .venv\Scripts\python setup\tune_memory.py show          what each model is set to now
    .venv\Scripts\python setup\tune_memory.py qwen          measure only models whose name contains "qwen"
    .venv\Scripts\python setup\tune_memory.py prove qwen    fill 80% of its memory with text, hide one fact near the start, ask for it back
    .venv\Scripts\python setup\tune_memory.py reset         back to 32,768 for every model

What it found on the PC this was built on (RTX 5090, 32 GB). Your card will give different numbers; a smaller
card gains the most on the smaller models:

| Model | Before | After | Graphics memory, before → after | Speed |
|---|---|---|---|---|
| LFM3 1.7B Uncensored | 32,768 | 262,144 | 2.0 → 4.9 GB | unchanged |
| Nemotron 3.5 Bolt E4B Uncensored | 32,768 | 65,536 (all it was trained for) | 4.5 → 5.1 GB | unchanged |
| Qwen3.5 9B | 32,768 | 262,144 | 7.6 → 14.8 GB | unchanged |
| MiniCPM5 15B Uncensored | 32,768 | 262,144 | 10.2 → 16.5 GB | unchanged |
| Muse-Glimmer 1.5 30B Uncensored, small build | 32,768 | 262,144 | 12.1 → 15.1 GB | unchanged |
| LFM2.5 24B Uncensored | 32,768 | 131,072 (all it was trained for) | 15.6 → 17.6 GB | unchanged |
| Muse-Glimmer 1.5 30B Uncensored | 32,768 | 262,144 | 20.2 → 23.2 GB | unchanged |
| NemoChonk Nano 95B Uncensored | 32,768 | 262,144 | 29.0 → 28.9 GB | 5% slower: see the note |

Three of those were then put through `prove` at 262,144 tokens: each was given about 210,000 tokens of text with
one fact near the start and answered it correctly (LFM3 in 11 seconds, MiniCPM5 in 57, Muse-Glimmer small in 70).

Things to know:

- **More memory costs graphics memory**, from a fraction of a GB to several GB depending on the model. If you
  also game or render on the card, a model you tuned to the limit will not leave room. Edit its `"context"` in
  `memory.json` to a smaller number, or delete its entry to go back to 32,768.
- **A model that only just fits** (NemoChonk above) passes because it still writes at nearly full speed with
  part of it moved off the card. Reading a very long conversation back in will be slower for such a model
  than its writing speed suggests. Run `prove` on it before trusting it with a long job.
- **Bigger is not always better.** A model keeps what is recent and what is at the very start best; a detail
  from the middle of 200,000 tokens can still be missed. For anything that must not be lost, tell the model to
  save it (see the next section).
- The tool stops at 262,144 tokens even for models trained for more. To try more by hand, set `"context"` in
  `memory.json` yourself and run `prove`.

### If you are an AI assistant setting this up for someone

- Run `Tune the memory.cmd` (or the `python setup\tune_memory.py` commands above from the app's folder, with the
  app's own `.venv`). Do not edit `models.py` or pass a context size to llama-server yourself: `memory.json` is
  the one place the app reads.
- `memory.json` looks like `{"models": {"<model file name>.gguf": {"context": 131072, "needs_gb": 17.6, ...}}}`.
  Only `context` is read to start the model. The app never uses more than the model's trained size (it reads
  that from the model file), and ignores a value below 2,048 or one that is not a number.
- The graphics card must be free: no model loaded in the app (press **Unload** in its side panel), no other
  program using a lot of graphics memory. The tool says `NOT STARTED` and why when it is not.
- After tuning, verify with `prove` on the model the person will actually use for long jobs. `ok` means it
  recalled a fact placed 5% of the way into a text filling 80% of its memory. If `prove` fails or takes many
  minutes, lower that model's `context` by half in `memory.json` and prove again.
- If a model "would not start" at a size, that size simply does not fit; the tool moves on to the next. If it
  will not start even at 32,768, the last lines of `logs\found-model.log` say why.
- Report to the person, for each model: the size chosen, the graphics memory it now takes, and the speed
  before and after. Those are all in the tool's output and in `memory.json`.

## Long jobs: how to ask

Switch **Persistent** on (under the message box) and write the job so that it holds hours of work:

1. **Give countable work, not time to fill.** "Go through every month from January 1890 to December 1899, one
   at a time" runs for hours. "Research this for four hours" does not: the model finds a few things and
   reports that it is done.
2. **Say how long, if there is a limit** ("for 4 hours"). The app keeps the clock and tells the model the real
   time worked and time left at every check, so the model's own sense of time does not matter. The time is a
   ceiling: a job that is finished sooner ends sooner.
3. **Say what to save for each item** ("save each article as a finding, with its date, the paper, the link and
   two sentences"). Findings are written to the job's folder and survive every fold of the working memory.
4. **Say what done means and what to do when stuck** ("done when every month is covered; if a site blocks you,
   note it and move on").
5. **One job per run.**

Before you leave it: switch on the abilities the job needs and switch **Ask before it acts** off, or every
action that needs your OK waits five minutes and is then skipped. Look in once after half an hour: the line
above the box shows the supervisor's checks and how many findings are saved. Treat what comes back as leads
with links, and check the ones that matter.

## What is not included

**Speak** (offline speech-to-text) and **hand-tuned sampling settings per model** (through llama-swap). Both
need extra installs that are not part of this repository; the microphone button says so if pressed.

## Safety, in short

- A local model can be wrong, and with *My real PC* switched on it acts as you. Start with *Just chat* or
  *Browser only*, keep **Ask before it acts** on until you trust a model with a job, and read what it writes
  before you use it.
- The app listens on `127.0.0.1` only, and only its own page can drive it. Nothing starts with Windows except
  while a persistent job is running.
- The file tools refuse keys, browser sign-in data and Windows' own folders. A PowerShell command reaches
  whatever you can reach.
- The app has nothing that disguises its browser. A **Pass human checks** switch, off by default, tells the model to
  work through a "prove you are human" check itself, the way a person would. With it off, the model stops at the
  check and hands it to you.

## What has and has not been proven

Built and tested on one PC: Windows 11, RTX 5090 (32 GB). On that PC the full test suites pass, jobs of up to
22 minutes ended by themselves with what was asked, every model in the table loaded and answered at the
memory shown, and the seven smaller uncensored ones each used a tool, drove a browser and ran a command.

Not proven: any other graphics card, a job of several hours, a PC where the installer has to install Python,
Chrome or WSL itself, and Windows 10.

## If something is off

    .venv\Scripts\python setup\check.py          what is installed, and that the app starts
    .venv\Scripts\python setup\check.py live     also loads the smallest model and asks it one question

`setup\install.log` has the last install, `logs\app.log` the app's own notes. In the app, **Unload** in the
side panel frees the graphics card.

## Remove

Close the app (Settings › Quit). If you added the sandbox, remove it first (the command above). Then delete
this folder, the models folder if it is elsewhere, and the **Local Models** shortcut. If you loaded the Chrome extension, remove it on Chrome's Extensions page.
