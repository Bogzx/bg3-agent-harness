# Playing on Windows

This page is for running the harness on Windows, with the Windows build of Baldur's Gate 3 and Norbyte's Script
Extender (bg3se). Its first part takes you from a Windows PC to a benchmark run submitted to the bench site.
Sections 1 to 6 explain each part, and the last sections cover Windows security and the known limits. Linux stays
the reference platform ([SETUP.md](SETUP.md)).

The Windows port is experimental. Everything below was checked on one test machine between 2026-12-03 and
2026-12-05 (Windows 11, an AMD RX 6900 XT, three monitors, BG3 Steam build 25605617), or by the offline tests. Bug
reports with the doctor's output are welcome.

For the community arena, read [SUBMIT-ARENA.md](SUBMIT-ARENA.md) after this page's setup: it plays from another
tag.

The bench scenarios start from saves this repo doesn't ship: download bench-v0.13's from the bench site's /submit page
([packages/bench/docs/SUBMIT.md](../packages/bench/docs/SUBMIT.md)). Each zip holds one save folder; it goes directly
into `%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3\PlayerProfiles\Public\Savegames\Story`, the folder the
harness reads (`uv run python tools/steam_paths.py saves` prints it).
`uv run bg3bench saves install <zips or their folder>` checks each zip against `packages/bench/saves.json` and unzips
it there; it was used on Windows for the first time on 2026-12-04. You can also play a save of your own, with your own
MCP client (section 6).

## Windows: from zero to a listed run

These are the steps from a Windows PC with Baldur's Gate 3 to a run on the bench site,
https://benchmark.bogdantruta.com, in order. Sections 1 to 6 below explain each part. Type the commands in a
terminal on the desktop, in the checkout's folder unless a step says otherwise. They are the same in Command Prompt
(cmd) and in Windows PowerShell, the shell Windows 11's Terminal opens by default. Each step says what it prints when
it worked.

The harness is pinned to Patch 8 Hotfix 11 (Steam buildid 27290467), the build Steam installs. On Windows the Script
Extender these steps pin, 33.0.0.0 (section 2), loads on that build: we checked it on 2026-12-16 on a Windows 11 PC with
an NVIDIA RTX 4070. bench-v0.13's release has Windows pins measured there, with parity unchecked: a Windows run carries
the "parity not checked" flag (section 6).

You need: the game on Steam at build 27290467, Git, ffmpeg 6.1 or newer (section 1), Node.js 22.19 or newer, a DeepSeek
API key with about $3 of credit (the run's cap is $0.70, and three attempts cost about $2.10, step 7), a GitHub account
at least 30 days old and a YouTube account verified by phone ([SUBMIT.md](../packages/bench/docs/SUBMIT.md), "Before you
start"). Claude Code is not needed: this run plays DeepSeek V4.1 Flash through pi, the cheapest ready example. To
benchmark another model, read "The model you benchmark" in
[SUBMIT.md](../packages/bench/docs/SUBMIT.md#the-model-you-benchmark): it says which profiles count and how to make its
matrix; the steps are the same with that matrix and the key its profile names. If Git or Node.js is missing, Windows'
winget installs it (winget's Node.js LTS was 26.14.0 on 2026-12-05); open a new terminal afterwards, so that it is on
the PATH:

```bat
winget install --id Git.Git -e
winget install --id OpenJS.NodeJS.LTS -e
```

An installed Node.js older than 22.19 needs a newer one in the same way. Node.js's winget package is a machine-wide
installer, so it asks for administrator rights (a UAC prompt). Without them, use the portable build: download the
`win-x64.zip` from https://nodejs.org/dist/latest-v22.x/ (Node.js 22, 22.19 or newer), check it against `SHASUMS256.txt`
in the same folder (`certutil -hashfile <zip> SHA256` prints its sha256), unzip it to a folder of yours, and put that
folder first on your user PATH (Settings > System > About > Advanced system settings > Environment Variables). In a new
terminal, `node --version` then prints the new version.

1. Install uv, get the repo and its Python:

   ```bat
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   git clone https://github.com/Bogzx/bg3-agent-harness.git
   ```

   Open a new Command Prompt, so that `uv` is on the PATH, then:

   ```bat
   cd bg3-agent-harness
   git checkout bench-v0.13
   uv python install 3.14
   uv sync --locked
   ```

   `git checkout` says you are in "detached HEAD" state, which is expected: you are on the benchmark's release.
   `uv sync` ends without an error.
2. Check the game: `uv run python tools/steam_paths.py buildid` prints `27290467` (while Steam is still downloading
   the game, it says "download not finished" instead), and `uv run python tools/steam_paths.py saves` prints your Story
   save folder,
   `C:\Users\<you>\AppData\Local\Larian Studios\Baldur's Gate 3\PlayerProfiles\Public\Savegames\Story`.
3. Install the Script Extender (section 2): its `DWrite.dll` and two settings files in the game's `bin` folder
   (`uv run python tools/steam_paths.py game` prints the game's folder). Start the game once from Steam, wait for the
   main menu and close it. Steam starts Larian's launcher first, which needs Microsoft's .NET 6 Desktop Runtime (x64);
   without it the start fails. Install that runtime from https://dotnet.microsoft.com/download/dotnet/6.0, or start the
   game once without Larian's launcher and without the mod: `uv run python -m bg3harness.game.winlaunch --first-start`.
   Either way the game writes its `modsettings.lsx`, which step 4 needs. Close the game at the main menu
   (`uv run python -m bg3harness.game.winlaunch stop` after a `--first-start`).
4. Install the mod (section 3): `uv run python tools/install_mod.py`. It prints `built BG3AI.pak from ...`, a `copying`
   line, `writing BG3AI.pak.json: mod_sha1 2c638770...` (bench-v0.13's mod pin) and a line saying it added BG3AI to
   `modsettings.lsx` (or that BG3AI is listed already).
5. Install pi, the agent client this run uses:

   ```bat
   cd tools\pi
   npm.cmd ci --ignore-scripts
   cd ..\..
   ```

   npm ends with an `added ... packages` line. Type `npm.cmd`, not `npm`: in Windows PowerShell, `npm` runs `npm.ps1`,
   which Windows' default execution policy refuses to load (`running scripts is disabled on this system`).
   npm also reports vulnerabilities and suggests `npm audit fix --force`. Don't run `npm audit fix`: it rewrites
   `tools\pi\package-lock.json`, and a run from a checkout with changed files is recorded as dirty, which the site
   refuses.
6. Check the setup (section 4): `uv run python -m bg3harness.doctor`. Its last line is `READY: 0 FAIL, <n> WARN`. Fix
   every FAIL. Expected WARN rows: Steam online, VRAM not checked (AMD cards), no `"DisableUpdates": true` yet
   (section 2), capture not tried while the game is closed, and, without Claude Code, `claude` (needed only for Claude
   Code profiles). For this run the `node` and `pi` rows must say PASS.
   The `pi` row starts pi the way a run does and then reads `pi <version> starts: ...`; a WARN there says why pi
   doesn't start and that it is "needed for pi profiles such as community-v013". The first time, the doctor also
   saves the video encoder that works for recordings to `%LOCALAPPDATA%\bg3ai\record-encoder` (the encoder's name;
   edit it to use another one).
7. Give the run its key and its budget. These two commands let Python write the files, so they are the same in cmd
   and PowerShell and the files come out as UTF-8 (PowerShell's `echo` and `>>` would write UTF-16, which the runner
   can't read, and PowerShell doesn't pass `{...}` on as text). The first writes `{"cap": 1.5, "spent": 0}` to
   `runtime\budget.json`; the second asks for the key and doesn't show it as you paste it, so the key stays out of
   the shell's history. Keep the key command last: a line pasted after it would be read as the key.

   ```bat
   uv run python -c "import json, os; os.makedirs('runtime', exist_ok=True); open('runtime/budget.json', 'w', encoding='utf-8').write(json.dumps({'cap': 1.5, 'spent': 0}))"
   uv run python -c "import getpass; k = getpass.getpass('DeepSeek API key: ').strip(); open('.env', 'a', encoding='utf-8').write(chr(10) + 'DEEPSEEK_API_KEY=' + k + chr(10))"
   ```

   The first command starts the budget over at $0 spent: run it once. The second adds a line to `.env`; the runner
   uses the last `DEEPSEEK_API_KEY` line, so running it again replaces a wrong key.

   `.env` is ignored by git, and the runner reads the key from it. The budget file is the runner's spending limit in
   USD: the runner refuses to start without it, and holds the run's cap ($0.70) back from it while the run plays. A
   run that ends invalid (for example the game crashed or hung, or the agent stopped answering) is played again, at
   most twice, and each rerun needs $0.70 free again. A run whose agent's client (pi) can't start is not played
   again: the matrix stops until you fix it (the two stops after step 13). A run stops once its cost reaches its cap,
   so one that used its whole cap ends a little over $0.70; a cap of 1.5 still leaves room for one rerun after it.
   With a cap of 1, a rerun starts only if the first run spent $0.30 or less; otherwise the run ends with
   `stopped: budget`. Three attempts cost about $2.10.
8. Log in to the site: `uv run bg3bench login --site https://benchmark.bogdantruta.com`. It tells you that while this
   computer is logged in every bench-v0.13 run reports to the site, and asks you to open the site's Account page, sign
   in with GitHub, create a token and paste it (you won't see it). Then it prints `The site accepts this token.` and
   `Saved: the token in C:\Users\<you>\.config\bg3bench\site-token (only you can read it), ...`.
9. Get the start save. On the site's /submit page, download `Tav-26221264947__SCN-fight_act1_windmill.zip` (15 MB):
   it is the only one this run needs. Then:

   ```bat
   uv run bg3bench saves install "C:\Users\<you>\Downloads\Tav-26221264947__SCN-fight_act1_windmill.zip"
   ```

   with your Windows user name for `<you>`, or the zip's own path if you saved it somewhere else. Keep the double
   quotes: they hold a path with a space together.

   It prints `Story save folder: ...` and `installed: Tav-26221264947__SCN-fight_act1_windmill`.
10. Check what the run still needs:

    ```bat
    uv run python runner/play.py bench plan --matrix packages/bench/matrices/community-v013.toml
    ```

    When everything is in place it prints one job (`deepseek-flash~fight_act1_windmill~rules~r1`, client `pi`),
    `1 jobs (1 paid), reserve $0.70` and `budget ...\runtime\budget.json: $0.00 of $1.50 spent`, and nothing else.
    Anything still missing gets a line of its own that ends with its fix: `budget ...: unreadable` (step 7's file),
    `missing: start save ...` (step 9), `missing: DEEPSEEK_API_KEY ...` (step 7), `missing: pi ...` (step 5), and
    `not logged in to the site ...` (step 8: without it the run plays without a ticket, and the site takes it into
    review). Fix those and run the command again.
11. Check the whole chain once (section 4), with the game closed:

    ```bat
    uv run python -m bg3harness.acceptance --launch --save Tav-26221264947__SCN-fight_act1_windmill
    ```

    It starts the game, loads the save from the main menu, runs its checks and closes the game, in about two minutes.
    Its last line is `7 PASS, 0 FAIL, 2 SKIP; summary ...`: the dialogue and combat rows skip (no conversation is
    open, no fight has started). It leaves a new save folder, `Claude-<n>__acc-<time>`, in the Story folder: delete
    that folder. Steam Cloud may put it back at the next game start (it did on the test machine on 2026-12-05); if it
    is back, delete it again.
12. Before you play, read the site's terms (/terms): you submit every valid run of a cell (one scenario, one model, one
    condition) or none of them. Then play the run, with the game closed:

    ```bat
    uv run python runner/play.py bench run --matrix packages/bench/matrices/community-v013.toml
    ```

    It starts the game, loads the save, lets the agent play for up to an hour and records the game window. Don't use
    the PC meanwhile: the game must stay visible, and some tools move the real mouse. At the end it prints a table
    whose last column reads `pass $<cost> <run id>` (or `fail ...`), then `stopped: finished`. The run's folder,
    `<run>` below, is `runtime\sessions\community-v013-fight_act1_windmill-deepseek-flash-pi-high-rules` (a second
    run of it gets `-r2` at the end).
13. Submit it, as steps 3 and 4 of [SUBMIT.md](../packages/bench/docs/SUBMIT.md) say: `uv run bg3bench submit <run>`
    packs and checks the run, renders the evidence video and prints the title and description to use. Upload the
    video to your YouTube channel (unlisted or public, embedding on), then send the run with
    `uv run bg3bench submit <run> --video <the YouTube URL>`. It prints the run's status page on the site. Once the
    site's checks pass, the run is listed as "community, not verified" and "parity not checked" (Known limits,
    below).

What has been checked on Windows: on 2026-12-04 and 2026-12-05, on a test machine that already had uv, the Script
Extender, ffmpeg and Node.js, two fresh clones went through these steps (one of them skipped step 11). Each played
the run of step 12 to a pass, and `bg3bench submit` packed it, rendered its video and uploaded it to a test copy of
the site. On a third clone, steps 5 and 7 were also run in Windows PowerShell 5.1. The commands ran over ssh and
through scheduled tasks in the desktop session. Not tested there: a person typing the commands in a desktop
terminal, the uv and Script Extender installs, a person signing in with GitHub at step 8, and the YouTube upload at
step 13 (a stand-in link was used). Checked by the offline tests only: the `claude` WARN in step 6, some of step
10's lines and the two stops below.

If pi can't start, the run stops before it launches the game. The stop is not an attempt, and once you have fixed
it the same command plays the job. Its last lines are:

```text
stopped: refused: start refused: ClientCannotStart: pi can't start (<the pi command>): <the error>; in tools/pi run npm.cmd ci --ignore-scripts, then uv run python -m bg3harness.doctor
next: fix what it names on this machine, then run the same command again: the job resumes (a refused start is not an attempt)
```

A pi that starts but exits with an error at `--version` reads `pi --version exited <n> (<the pi command>): run it to
see why; ...` instead. If pi passes that check but still fails when the run starts the agent, after the game has
launched, that run counts as one invalid attempt and the matrix stops instead of trying again. Its last lines name
the cause first (one line per cause the run recorded):

```text
<job>: setup_failed: OSError: <the error>
stopped: setup failed: the agent's client didn't start: OSError: <the error>
next: fix what it names on this machine, then run the same command again: the job resumes with its next attempt
```

## What works so far

Checked on that machine:

- bg3se v33, pinned by its updater config, loads the BG3AI mod at the main menu, and the bridge talks to it through
  bg3se's Lua debugger on 127.0.0.1:9998.
- An unmodified save loaded from the main menu's Load page keeps BG3AI loaded (the game shows its own "Mod
  Verification: New Mods Detected: BG3AI" box the first time, and Start Game loads the save with the mod).
- `tools/install_mod.py` built and installed the pak (the same mod digest as on Linux) and the doctor reported READY
  with no FAIL. From a terminal on the desktop the launcher started the game and the acceptance tool passed 7 rows
  and skipped 2 (section 4).
- The agent's reads (status, party, nearby, map), walking, dialogue lines, a full fight and saving all worked. Three
  agent sessions (Claude Code, Sonnet 5.5) won the `fight_act1_grove_gate` scenario, each with the agent on a Linux
  machine and none through the run host, so none was graded:
  - In the first (7.5 minutes) the bridge ran on the Linux machine and reached the game through an ssh tunnel. The
    save was a copy of the start save with BG3AI added to its module list (made with LSLib).
  - In the second (7.2 minutes) and the third (9.6 minutes) the bridge ran natively on Windows: the agent started it
    over ssh and talked to it through ssh's stdin and stdout. The unmodified start save was loaded from the main menu.
- A question box answered No with the game's own Escape key: the "Reset Tutorials" box got "Don't Reset" in 3 of 3
  tries, with no mouse input.
- Screenshots of the game window (DXGI Desktop Duplication) and recording with ffmpeg (h264_amf and libx264).
- A whole bench run of `community-v012.toml` (bench-v0.12, on Hotfix 10) through the run host, with its recording,
  then packed, rendered and uploaded with `bg3bench submit` (the steps at the top).

Does not work yet: screenshots and clicks from an ssh session (a shell outside the desktop). The launcher starts
and stops the game from there, but clicks and the recorder answer that they need the desktop session, a bridge
started there warns about it at its start (on stderr, which an MCP client may not show the agent), and screenshots
fail with the capture error (sections 5 and 6). Use a terminal on the desktop.

Not yet tested on Windows: playthrough runs and Claude Code running on the Windows machine itself. NVIDIA's
`h264_nvenc` is being checked: the doctor may pick it as the recording encoder on an NVIDIA card, and its first
Windows recordings are being looked at now.

Window capture (for a PC with no monitor attached, or with its display off when the run starts) is new: on such a PC
(Windows 11, an NVIDIA RTX 4070, ffmpeg 8.1, 2026-12-16) ffmpeg's `gfxcapture` of the game window gave clean recording
segments with `h264_nvenc` and screenshots that weren't black. The harness's own use of it passed its first live run
there the same day: the doctor's capture and record rows, `python -m bg3ai.screen_win --check`, and the acceptance tool
with `--launch` and a recording that shows the game window only.

## 1. Prerequisites

- Windows with a logged-in desktop session. The game, the screenshots and the mouse and keyboard tools all need the
  desktop: they don't work from a service or from an ssh session.
- Baldur's Gate 3 bought on Steam and installed through it. The harness is pinned to Steam build 27290467 (Patch
  8 Hotfix 11, game version 4.1.1.7854485); `uv run python tools/steam_paths.py buildid` prints yours. On another build
  the launcher refuses to start unless `BG3AI_ALLOW_OTHER_BUILD=1`.
- Git. The repo's `.gitattributes` checks text files out with LF on every OS, so a pak built on Windows matches the
  Linux one, and no git setting is needed. A clone made before the repo had a `.gitattributes` keeps its CRLF files,
  even after a pull: `git ls-files --eol | findstr w/crlf` lists them. If it lists any, clone again.

  ```bat
  git clone https://github.com/Bogzx/bg3-agent-harness.git
  ```

- uv, which also installs Python 3.14. Its official installer, run from PowerShell or cmd (the execution policy
  setting applies to this one PowerShell process only):

  ```bat
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

  Then, in the checkout:

  ```bat
  uv python install 3.14
  uv sync --locked
  ```

  On Windows this also installs `dxcam` (screenshots) and its numpy and comtypes dependencies.
- ffmpeg, if you record (every bench run is recorded): a full build, version 6.1 or newer, because the recorder uses
  its `ddagrab` filter. On a PC with no monitor attached (or with the display off when the run starts), desktop
  duplication gets no frames, and the recorder and the screenshots capture the game window itself with ffmpeg's
  `gfxcapture` instead, which needs ffmpeg 8.1 or newer (gyan.dev's 8.1 full build has it). The gyan.dev 9.1 build
  was tested (`winget install Gyan.FFmpeg`). AMD's `h264_amf` and the CPU's `libx264` both worked. On an NVIDIA card the
  doctor may pick NVIDIA's `h264_nvenc` (it saves the encoder that encodes its test frame); its first Windows recordings
  are being checked now. To use another encoder, write its name to `%LOCALAPPDATA%\bg3ai\record-encoder`.
- For a run you can submit (`community-v013.toml`, section 6): Node.js 22.19 or newer, pi installed from the
  checkout with `cd tools\pi` then `npm.cmd ci --ignore-scripts`, and a DeepSeek API key in the repo's `.env` as
  `DEEPSEEK_API_KEY=<your key>` (step 7 at the top writes it) or in the environment. The doctor's `node` and `pi`
  rows must pass for this run: the `pi` row starts pi the way a run does.
- An agent. The harness starts Claude Code for its own runs; any MCP client can use the bridge
  ([MCP-SERVER.md](MCP-SERVER.md)). Claude Code is not needed for `community-v013.toml`, which plays through pi.
  Install Claude Code with its native installer, which needs no admin rights and puts `claude.exe` in
  `%USERPROFILE%\.local\bin` ([Claude Code setup](https://code.claude.com/docs/en/setup.md)). This one command is
  for PowerShell only:

  ```powershell
  irm https://claude.ai/install.ps1 | iex
  ```

  Then log in with `claude auth login` (with `CLAUDE_CONFIG_DIR` set the way you run the harness, if you use it),
  and run `claude` once in the checkout's `play` folder (the harness starts it there) to accept the dialog that asks
  whether you trust the folder. Until you do, Claude Code ignores the permissions in
  `play\.claude\settings.json` and says so. The doctor's `--claude-probe` checks the result (section 4). The runner
  refuses an npm install's `claude.cmd`: Windows runs a `.cmd` file through cmd.exe, which cuts the agent's
  multi-line prompt at its first line break. Git for Windows is not needed for the agent: the play settings deny the
  Bash and PowerShell tools anyway. Claude Code on Windows is not yet tested with the harness.

## 2. Install the Script Extender (bg3se)

The mod needs Norbyte's Script Extender. Its updater (a `DWrite.dll` in the game's `bin` folder) downloads the
extender itself when the game starts. The harness requires a pinned extender version, so a series of runs
doesn't change extender halfway through.

`<game>` below is the game's folder, which `uv run python tools/steam_paths.py game` prints (by default
`C:\Program Files (x86)\Steam\steamapps\common\Baldurs Gate 3`).

1. Download the updater zip from the Script Extender's GitHub release v33,
   https://github.com/Norbyte/bg3se/releases/tag/v33 (`BG3SE-Updater-20261012.zip`, the tested one), and put its
   `DWrite.dll` in `<game>\bin\`, next to `bg3.exe`.
2. Create `<game>\bin\ScriptExtenderUpdaterConfig.json`, pinning the tested build (v33.0.0.0 on the Release channel):

   ```json
   {
     "UpdateChannel": "Release",
     "TargetResourceDigest": "10efd553682357315c002b1f6bdeba7ec97dad1d0bdde8136aefd5b60f66df2d"
   }
   ```

   After the first start has downloaded it (into `%LOCALAPPDATA%\BG3ScriptExtender`), you can add
   `"DisableUpdates": true`; the launcher warns when it is missing.
3. Create `<game>\bin\ScriptExtenderSettings.json`, which turns on the Lua debugger the bridge talks through:

   ```json
   {
     "EnableLuaDebugger": true,
     "LuaDebuggerPort": 9998,
     "SendCrashReports": false
   }
   ```

   The debugger listens on 127.0.0.1 only. `CreateConsole: true` opens bg3se's console window, which is useful the
   first time.

To make the two files with Notepad, save each one on your Desktop with "Save as type" set to "All files" (else
Notepad adds `.txt`) and "Encoding" set to "UTF-8", then copy both into `<game>\bin\` with File Explorer. Under
`Program Files (x86)` Windows may ask for administrator permission for that copy and for the `DWrite.dll`. Not
observed: on the test machine the files were written from an admin shell, so neither this Notepad route nor that
permission prompt was seen there.

## 3. Install the mod

bg3se loads mods as `.pak` files from the profile's `Mods` folder, listed in `modsettings.lsx`. Start the game once
first (it writes `modsettings.lsx` on its first start), close it, then from the checkout:

```bat
uv run python tools/install_mod.py --dry-run
uv run python tools/install_mod.py
```

The first prints what it would do; the second builds `mod\` into `BG3AI.pak`, copies it and adds BG3AI to
`modsettings.lsx`.

It writes `%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3\Mods\BG3AI.pak`, a build record beside it
(`BG3AI.pak.json`: the digest of the mod files it packed and the pak's sha256), and keeps a copy of the old
`modsettings.lsx` (`modsettings.lsx.bak-<time>`). Rebuild and reinstall the pak after every update of the
checkout: bg3se loads the pak, not the `mod\` folder. The launcher refuses to start the game (exit 4) when the pak has
no build record, was changed after it, or was built from other mod files than the run's (a run records the digest of
its mod files as its mod pin), and when the Mods folder holds more than one `BG3AI*.pak` (bg3se would load one of
them, and which one is not defined).

To remove the mod, close the game, delete `Mods\BG3AI.pak` and `Mods\BG3AI.pak.json`, and take BG3AI out of
`PlayerProfiles\Public\modsettings.lsx`. The simplest way is to copy the `modsettings.lsx.bak-<time>` from before
the first install back over it. That also drops any mod you enabled since then, so if you did, delete BG3AI's
`ModuleShortDesc` node under `Mods` and the `Module` node under `ModOrder` by hand instead (both carry BG3AI's
`UUID` from `mod\Mods\BG3AI\meta.lsx`).

## 4. Check the setup

```bat
uv run python -m bg3harness.doctor
```

On Windows the doctor adds its own section: the game executable and build, bg3se's updater, pin and debugger setting,
the mod pak and its modsettings entry, whether this shell is on the desktop, and a screenshot of the running game (it
must not be black; the row names the capture that worked, `dxgi` or `wgc` for window capture, and says "no monitor
attached" when Windows sees none). Its ffmpeg check (on both systems) also tests `ddagrab` on Windows, and says whether
ffmpeg has `gfxcapture` (window capture, ffmpeg 8.1 or newer), which a PC with no monitor attached needs to record. Fix
every FAIL first. On the test machine it reported READY with no FAIL; on an AMD card its VRAM row warns that it wasn't
checked, and its bg3se row warns about a missing `"DisableUpdates": true` until you add it after the first start
(section 2).

Before an agent run, check that Claude Code starts and reaches the bridge:

```bat
uv run python -m bg3harness.doctor --claude-probe
```

It runs the real play command once in `play\` with a small model (about $0.005) and fails with Claude Code's own
message, for example "Not logged in", when the agent couldn't start.

To test the screenshot path alone, with the game running and visible:

```bat
uv run python -m bg3ai.screen_win --check --out shot.png
```

It printed `OK: backend dxgi, 2560x1440, 367 ms, 0% black` on the test machine.

To check the whole chain before a real run, the acceptance tool goes through the steps an agent needs, in order:
launch, attach, read state, move, dialogue, combat turn, save/load, recorder on and off, clean stop. It prints
PASS, FAIL or SKIP for each, with the call it made and an excerpt of the answer, and writes `summary.json`. It
launches and loads the save the way the run host does and talks to the game through the bridge, so the same
command works on Linux. Run it from a terminal on the desktop, with the game closed. `<save>` is the folder name of
one of your saves, in the folder `uv run python tools/steam_paths.py saves` prints
(`%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3\PlayerProfiles\Public\Savegames\Story`):

```bat
uv run python -m bg3harness.acceptance --launch --save <save>
```

`--launch` starts the game, loads the save from the main menu and closes the game at the end. Without `--launch` it
checks a game you started with the launcher (section 5): it loads the save into it, runs its rows there (the party
moves, and the save/load row leaves the game in its new save `acc-<time>`) and leaves the game up. `--stop` closes
a game the tool didn't start.

Rows that can't run in the current game say SKIP and why (no conversation open, not in combat). The save/load row
leaves a save named `acc-<time>` in a new folder in the Story folder, `<name>-<n>__acc-<time>`
(`Claude-<n>__acc-<time>` on the test machine, from a `Tav-` start save). The tool doesn't remove it: delete that
folder when you are done. On the test machine, with the grove-gate scenario's start save, it passed 7 rows (launch,
attach, read state, move, save/load, recorder, stop) and skipped dialogue and combat: the fight in that save starts
only when the party walks to the gate.

## 5. Start the game and load a save

The launcher starts `bin\bg3.exe` (Vulkan, the same renderer as the Linux runs) without Larian's launcher, after
checking everything above. Run it from a terminal on the desktop, where it starts the exe directly:

```bat
uv run python -m bg3harness.game.winlaunch
uv run python -m bg3harness.game.winlaunch stop
```

The first starts the game, the second closes it cleanly. The first stays in the foreground until the game exits
(Ctrl-C there also closes the game cleanly), so run `stop` from a second terminal. The game opens at its title
screen ("Press any key to continue"): press a key to reach the main menu.

From an ssh session (or session 0) it starts the game through a one-shot interactive scheduled task instead, so that
the game shows on the logged-in desktop, and `stop` closes it through such a task too. Both worked from an ssh session
on the test machine (2026-12-04). Screenshots and clicks still need a terminal on the desktop (section 6).

Load saves from the main menu's Load page, never with the game's `-loadSaveGame` option: on Windows that option
drops BG3AI from the loaded game, because the save's own mod list replaces the load order and bg3se only starts mods
in it. The launcher refuses `--load` for that reason. A load from the menu keeps the mod. The first time, the game
asks about the new mod in a "Mod Verification" box; Start Game continues with BG3AI enabled (its checkbox is on by
default). The harness loads saves from the menu on Windows by itself; the acceptance tool's menu load worked on the
test machine (section 4).

## 6. Run an agent

The bench run host is started the same way as on Linux, from a terminal on the desktop, with the game closed (it
launches the game and records the run). `packages/bench/matrices/community-v013.toml` is the run you can submit to
the bench site: DeepSeek V4.1 Flash through pi on the windmill fight, capped at $0.70. The steps at the top of this
page play it; it needs pi and a DeepSeek key in `.env` (section 1) and `runtime\budget.json` (step 7 at the top).

`packages/bench/matrices/try-claude-code.toml` is one ready run for a Claude Code login (the grove-gate fight). It
needs the scenario's start save (from the bench site's /submit page), `runtime\budget.json`
(`{"cap": 0, "spent": 0}` is enough, step 7's second command with 0 for 1.5: a Claude Code run uses your
subscription and is never charged) and Claude Code logged in. Its runs are labelled pilot (Claude Code plays the
rules with coaching), so they can't be published or packed into a bundle.

```bat
uv run python runner/play.py bench run --matrix packages/bench/matrices/try-claude-code.toml
```

With Claude Code logged out, the run refuses at once, before it touches the game: "ClientNotLoggedIn: Claude Code is
not logged in (<its config folder>): run `claude auth login` with that CLAUDE_CONFIG_DIR".

A `try-claude-code.toml` run has been tried on Windows once, before that login check existed: the run host
started the game, loaded the start save from the main menu and started the agent, which stopped there because
Claude Code was not logged in. A whole Claude Code run has not been played on Windows yet. Whole runs of
`community-v012.toml` (bench-v0.12, on Hotfix 10) have been played (the steps at the top). The run host refuses a
start save that has a byte-identical copy in another save folder (the game exited loading a save with such a copy
beside it). If Steam Cloud holds such a copy, the game puts it back each time it starts.

With your own MCP client ([MCP-SERVER.md](MCP-SERVER.md)) you can play a save of your own:

1. Start the game from a terminal on the desktop: `uv run python -m bg3harness.game.winlaunch`.
2. Press a key at the title screen, then load your save from the main menu's Load page. The first time, the game's
   "Mod Verification" box asks about BG3AI: Start Game keeps it on.
3. Point your client at the bridge, run from the checkout's `play` folder: `uv run --project ..\bridge bg3ai-mcp`
   (stdio). `play\.mcp.json` is that config for Claude Code.

Claude Code started in `play\` reads the rules of play from `play\CLAUDE.md`; other clients get them from the
server. A bench scenario's kickoff (where to go, what counts as done) comes from the runner, so your client doesn't
get it.

The agent can also run on another machine. The second and third won sessions above ran that way: the client's MCP
config starts the bridge on the Windows machine over ssh, with Windows' OpenSSH server and its default cmd.exe
shell, for example command `ssh` with the arguments `-T`, `<user>@<windows-pc>` and
`cd /d C:\path\to\checkout\play && uv run --project ..\bridge bg3ai-mcp`. A bridge started over ssh runs outside
the desktop session: the game must already be up with your save loaded (steps 1 and 2, on the desktop),
screenshots fail, and the tools that click through Windows' SendInput (level-up spell picks among them) answer that
clicks need the desktop session. The engine tools worked in those sessions: reads, moving, dialogue and the fight.

`uv run python tools/memory/new_playthrough.py <name>` makes a playthrough's memory folder and points `play\memory`
at it. On Windows that is a directory junction, which needs neither Developer Mode nor admin rights (a symbolic link
would need one of them). The playthrough runner is not tested on Windows yet.

## Windows Security

Checked on the test machine on 2026-12-04: Windows 11 Pro 25H2 (build 26200), Microsoft Defender with real-time
protection and tamper protection on, the firewall on for every network type, UAC and SmartScreen at Windows'
defaults, and Smart App Control off. We turned nothing off and added no Defender exclusion, and none was needed.
Defender's detection history on that machine is empty after everything above: bg3se's `DWrite.dll` and the
extender it downloads, `BG3AI.pak`, uv and Python, the launcher, the screenshot and input helpers and the ffmpeg
recorder.

- PowerShell execution policy: the machine had Windows' default (Restricted), and uv's installer command failed
  under it. Running the installer in a PowerShell process started with `-ExecutionPolicy ByPass` (the command in
  section 1) worked. That setting lasts for that one process and doesn't change the machine's policy. The harness
  runs no PowerShell scripts.
- UAC: the setup steps were run from an admin shell on the test machine, so it showed no UAC prompt either way.
  uv and Python install into your user profile and the pak goes under `%LOCALAPPDATA%`, folders your account owns.
  The launcher's scheduled task (used from ssh) runs with normal rights. Not observed: whether copying `DWrite.dll`
  into Steam's game folder under `Program Files (x86)` asks for admin rights.
- Firewall: the one prompt came for the game itself (`bg3.exe`) at one of its first starts, and it was allowed for
  public networks. Nothing of the harness listens beyond 127.0.0.1: bg3se's Lua debugger listens on 127.0.0.1 only,
  the bridge talks to its MCP client over stdin and stdout, and the local web viewers bind 127.0.0.1 by default.
  Whether blocking the game at that prompt changes anything for the harness was not tested.
- Input, screenshots and recording: the input tools call Windows' SendInput and the screenshots use DXGI Desktop
  Duplication, both from the Python process, with no driver installed. The recorder is ffmpeg's `ddagrab` capture.
  Without a presented display, screenshots and the recording use ffmpeg's `gfxcapture` (Windows.Graphics.Capture)
  of the game window, also without a driver.
  In the runs on the test machine they added no firewall rule and raised no Defender event, and the runs finished.
  Nobody watched the desktop for a UAC or SmartScreen dialog during those runs.
- SmartScreen and downloaded files: on the test machine the files were fetched without a browser, so they had no
  "downloaded from the internet" mark and SmartScreen's check of downloaded files didn't apply to them. What Windows
  says about a zip downloaded with a browser was not tested.
- Smart App Control: it was off on the test machine. The updater's `DWrite.dll` from `BG3SE-Updater-20261012.zip` is
  not code-signed. Whether the game loads it with Smart App Control on was not tested.

## Known limits

- bg3se's Lua debugger serves one client connection at a time; a second one hangs at connect until the first
  closes. The bridge and the runner hold it only while their calls come back to back, and let it go after 0.3 s idle
  or 1 s held, so they take turns. Don't attach another debugger (for example VS Code's bg3se extension) while the
  harness runs.
- The game must be in front. Screenshots capture what the desktop shows, so the game window must be visible,
  not minimized and not covered. (Window capture, used when no monitor is attached or desktop duplication gives no
  frame, sees the game window alone, even covered; it still can't capture a minimized window.) Tools that click or press keys through Windows' SendInput (level-up spell picks,
  reaction prompts, the character-creation name field and the raw click and key tools) move the real mouse
  cursor and need the game focused: don't use the machine while an agent plays. The rest of the tools act through
  the game engine and don't touch the mouse. Question boxes are answered with the game's own key input (Enter for
  Yes, Escape for No).
- With a monitor attached, bench-v0.13 records the whole screen on Windows: close other windows and notifications
  first. Always-on-top widgets and overlays (for example an antivirus desktop widget) end up in the video over the
  game, so close them too. Window capture (no monitor attached) records the game window alone, without them.
- bg3se loads only when the game loads `bin\DWrite.dll`. A game started by a process whose image-load policy prefers
  System32 (`Get-ProcessMitigation -Id <pid>` shows `PreferSystem32: ON`; on the test machine every process started
  from WSL had it) loads `C:\Windows\System32\DWrite.dll` instead, so the game runs without bg3se and the launcher
  warns that no debugger answers on its port. A terminal on the desktop doesn't have it. Otherwise start through the
  launcher's scheduled task (`uv run python -m bg3harness.game.winlaunch --via task`), whose game has it off. The
  launcher doesn't check which DWrite.dll the game loaded.
- Of the developer checks in `tools/dev`, `smoke.py` runs on Windows. `check_vis.py`, `check_act.py`, `check_se.py`
  and `check_all.py` are Linux dev tools: some of their probes need bg3le, and check_vis's ray toggle is a Lua statement
  bg3se's eval refuses. None of them is part of a bench run.
- There is no sandbox yet. On Linux the agent can run in a container; on Windows it runs as your user, with your
  files.
- A stop can disable mods for the next start. The game creates a `ModCrashSanityCheck` folder in
  `%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3` when it starts and usually removes it once the main menu has loaded
  the mods (after "Press any key"), but not always: on the test machine two stops after a loaded save left it (cause
  not known), and a stop at the title screen leaves it, even a clean one. While that folder exists, the next start
  loads no mods. The launcher removes it before each start and after its own stop (`winlaunch stop` or Ctrl-C). If
  the game crashed or you closed it any other way, delete that folder before you start the game from Steam.
- Steam Cloud syncs your account's saves into the save folder, so the Load page lists them
  next to the scenario saves. The harness finds its save by name; leave the others where they are.
- Windows runs don't count like Linux runs yet. bench-v0.12's release has Windows pins (the game build, bg3se's digest,
  the mod and the code; not the game executable, since Vulkan and DX11 start different ones and the release holds one
  hash), but no parity test against Linux has been run, so the bench validator gives a Windows run of bench-v0.12 the
  `parity_unchecked` flag ("parity not checked"). bench-v0.13's release has Windows pins too, measured on Hotfix 11, and
  its Windows runs get the same flag. Earlier suites have no Windows pins, and the validator refuses their Windows runs
  as "not a counted run".
