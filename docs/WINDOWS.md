# Playing on Windows

How to run the harness on Windows with the Windows build of Baldur's Gate 3 and Norbyte's Script Extender (bg3se).
Linux stays the reference platform ([SETUP.md](SETUP.md)); this page lists what differs on Windows.

The Windows port is new. Everything below was checked on one machine on 2026-12-03 (Windows, an AMD RX 6900 XT, three
monitors, BG3 Steam build 25605617) or by the offline tests. Steps marked "not yet tested on Windows" have only
been tested offline with fakes. Bug reports with the doctor's output are welcome.

## What works so far

Checked on that machine:

- bg3se v33, pinned by its updater config, loads the BG3AI mod at the main menu, and the bridge talks to it through
  bg3se's Lua debugger on 127.0.0.1:9998.
- An unmodified start save loaded from the main menu's Load page keeps BG3AI loaded (the game shows its own "Mod
  Verification: New Mods Detected: BG3AI" box the first time, and Start Game loads the save with the mod).
- The agent's reads (status, party, nearby, map), walking, dialogue lines, a full fight and saving all worked. An
  agent session (Claude Code, Sonnet 5.5) won the `fight_act1_grove_gate` scenario in 7.5 minutes. In that session
  the bridge ran on a Linux machine and reached the game through an ssh tunnel.
- Screenshots of the game window (DXGI Desktop Duplication), recording with ffmpeg (h264_amf and libx264), and
  packing and validating a bench bundle, with the same result as on Linux.

Not yet tested on Windows: the bridge (`bg3ai-mcp`) running natively on Windows with an agent, the launcher
(`bg3harness-winlaunch`), the run host driving a whole bench run, the doctor's Windows section and
`tools/install_mod.py`.

## 1. Prerequisites

- Windows with a logged-in desktop session. The game, the screenshots and the mouse and keyboard tools all need the
  desktop: they don't work from a service or from an ssh session.
- Baldur's Gate 3 bought on Steam and installed through it. The harness is pinned to Steam build 25605617 (Patch
  8 Hotfix 10, game version 4.76.31.656); `uv run python tools/steam_paths.py buildid` prints yours. On another build
  the launcher refuses to start unless `BG3AI_ALLOW_OTHER_BUILD=1`.
- Git. The repo's `.gitattributes` checks text files out with LF on every OS, so a pak built on Windows matches the
  Linux one, and no git setting is needed. A clone made before 2026-12-04 keeps its CRLF files: clone again.

  ```powershell
  git clone https://github.com/Bogzx/bg3-agent-harness.git
  ```

- uv, which also installs Python 3.14. The official installer is `irm https://astral.sh/uv/install.ps1 | iex`; if
  PowerShell's execution policy blocks it, run that one command in `powershell -ExecutionPolicy Bypass`. Then, in
  the checkout:

  ```powershell
  uv python install 3.14
  uv sync --locked
  ```

  On Windows this also installs `dxcam` (screenshots) and its numpy and comtypes dependencies.
- ffmpeg, if you record (every bench run is recorded): a full build, version 6.1 or newer, because the recorder uses
  its `ddagrab` filter. The gyan.dev 9.1 build was tested (`winget install Gyan.FFmpeg`). AMD's `h264_amf` and the
  CPU's `libx264` both worked; NVIDIA's `h264_nvenc` is not yet tested on Windows.
- An agent. The harness starts Claude Code for its own runs; any MCP client can use the bridge
  ([MCP-SERVER.md](MCP-SERVER.md)). Install Claude Code with its native installer, which needs no admin rights and
  puts `claude.exe` in `%USERPROFILE%\.local\bin` ([Claude Code setup](https://code.claude.com/docs/en/setup.md)):

  ```powershell
  irm https://claude.ai/install.ps1 | iex
  ```

  Then run `claude` once and log in. The runner refuses an npm install's `claude.cmd`: Windows runs a `.cmd` file
  through cmd.exe, which cuts the agent's multi-line prompt at its first line break. Git for Windows is not needed
  for the agent: the play settings deny the Bash and PowerShell tools anyway. Claude Code on Windows is not yet
  tested with the harness.

## 2. Install the Script Extender (bg3se)

The mod needs Norbyte's Script Extender. Its updater (a `DWrite.dll` in the game's `bin` folder) downloads the
extender itself when the game starts. The harness requires a pinned extender version, so a series of runs
doesn't change extender halfway through.

1. Download the updater zip from the Script Extender's GitHub releases (Norbyte/bg3se; `BG3SE-Updater-20261012.zip`,
   release v33, was tested) and put its `DWrite.dll` in `<game>\bin\`, next to `bg3.exe`.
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

## 3. Install the mod

bg3se loads mods as `.pak` files from the profile's `Mods` folder, listed in `modsettings.lsx`. Start the game once
first (it writes `modsettings.lsx` on its first start), close it, then from the checkout:

```powershell
uv run tools/install_mod.py --dry-run   # what it would do
uv run tools/install_mod.py             # builds mod\ into BG3AI.pak, copies it, adds BG3AI to modsettings.lsx
```

It writes `%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3\Mods\BG3AI.pak`, a build record beside it
(`BG3AI.pak.json`: the digest of the mod files it packed and the pak's sha256), and keeps a copy of the old
`modsettings.lsx` (`modsettings.lsx.bak-<time>`). The live test placed the pak and the modsettings entry by hand;
`install_mod.py` itself is not yet tested on Windows. Rebuild and reinstall the pak after every update of the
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

```powershell
uv run python -m bg3harness.doctor
```

On Windows the doctor adds its own section: the game executable and build, bg3se's updater, pin and debugger
setting, the mod pak and its modsettings entry, whether this shell is on the desktop, and a screenshot of the
running game (it must not be black). Its ffmpeg check (on both systems) also tests `ddagrab` on Windows. Fix every
FAIL first. The Windows section has offline tests but is not yet tested on Windows.

To test the screenshot path alone, with the game running and visible:

```powershell
uv run python -m bg3ai.screen_win --check --out shot.png
```

It printed `OK: backend dxgi, 2560x1440, 367 ms, 0% black` on the test machine.

To check the whole chain before a real run, the acceptance tool goes through the steps an agent needs, in order:
launch, attach, read state, move, dialogue, combat turn, save/load, recorder on and off, clean stop. It prints
PASS, FAIL or SKIP for each, with the call it made and an excerpt of the answer, and writes `summary.json`. It
launches and loads the save the way the run host does and talks to the game through the bridge, so the same
command works on Linux. Run it from a terminal on the desktop, with the game closed:

```powershell
uv run python -m bg3harness.acceptance --launch --save Tav-1522126493__SCN-fight_act1_grove_gate --stop
```

Without `--launch` it uses the game that is already up. Rows that can't run in the current game say SKIP and why
(no conversation open, not in combat). The save/load row leaves a save named `acc-<time>` in the character's save
folder. The tool has offline tests but is not yet tested on Windows.

## 5. Start the game and a scenario

The launcher starts `bin\bg3.exe` (Vulkan, the same renderer as the Linux runs) directly, without Larian's launcher,
after checking everything above:

```powershell
uv run python -m bg3harness.game.winlaunch          # start the game to the main menu
uv run python -m bg3harness.game.winlaunch stop     # close it cleanly
```

The launcher is not yet tested on Windows; the game started the same way (bin\bg3.exe with Steam's `SteamAppId`
variable set) in the live test.

Load scenario saves from the main menu's Load page, never with the game's `-loadSaveGame` option: on Windows
that option drops BG3AI from the loaded game, because the save's own mod list replaces the load order and bg3se only
starts mods in it. A load from the menu keeps the mod. The first time, the game asks about the new mod in a "Mod
Verification" box; Start Game continues with BG3AI enabled (its checkbox is on by default). The harness's run host
loads saves from the menu on Windows by itself (rehearsed once, see section 6).

## 6. Run an agent

The bench run host is started the same way as on Linux, from a terminal on the desktop, with the game closed (it
launches the game and records the run):

```powershell
uv run --locked python runner/play.py bench run --matrix <your matrix>.toml
```

On Windows it has been rehearsed once (2026-12-04, `fight_act1_grove_gate`): it started the game, got past the splash
screen, loaded the start save from the main menu with the cutscene skipper running, applied the game settings and
started the agent, which stopped there because Claude Code was not logged in. A whole run, its recording and its
bundle have not been done on Windows yet, so treat them as untested. The run host refuses a start save that has a
copy in another save folder (same leader, save time and playthrough). If Steam Cloud holds such a copy, the game puts
it back each time it starts: in the rehearsal the first three attempts stopped on one until it was moved aside after
the game had started.

To drive the game with your own MCP client instead, start the game with the mod, load a save and run the bridge
([MCP-SERVER.md](MCP-SERVER.md)): `uv run --project bridge bg3ai-mcp`.

For a playthrough (`runner/play.py run`), `play\memory` points at the playthrough's memory folder. On Windows it is a
directory junction, which needs neither Developer Mode nor admin rights (a symbolic link would need one of them).

The playthrough runner is not tested on Windows yet.

## Known limits

- bg3se's Lua debugger serves one client connection at a time; a second one hangs at connect until the first
  closes. The bridge uses one connection at a time and closes it after each call. Don't attach another debugger
  (for example VS Code's bg3se extension) while the harness runs.
- The game must be in front. Screenshots capture what the desktop shows, so the game window must be visible,
  not minimized and not covered. Tools that click or press keys through Windows' SendInput (level-up spell picks,
  reaction prompts, the character-creation name field and the raw click and key tools) move the real mouse
  cursor and need the game focused: don't use the machine while an agent plays. The rest of the tools act through
  the game engine and don't touch the mouse. Question boxes are answered with the game's own key input (Enter for
  Yes; Escape for No, not yet tested on Windows).
- There is no sandbox yet. On Linux the agent can run in a container; on Windows it runs as your user, with your
  files.
- A crash can disable mods for the next start. If the game is killed or closed uncleanly, it leaves a
  `ModCrashSanityCheck` folder in `%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3`, and the next start loads no mods.
  The launcher deletes it before each start; if you start the game another way, delete it yourself.
- Steam Cloud syncs your account's saves into the save folder, so the Load page lists them
  next to the scenario saves. The harness finds its save by name; leave the others where they are.
- Windows runs don't count on the leaderboard yet. A release needs Windows pins (the game build,
  bg3se's digest, the executable and the mod) and a passed parity test against Linux first; until then the bench
  validator refuses a Windows run as "not a counted run".
