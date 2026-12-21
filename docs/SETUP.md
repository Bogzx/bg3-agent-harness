# Setting up a Linux machine

This page takes a Linux machine from nothing to a running game that the agent can play, with the checks and the
gotchas on the way. On Windows, read [WINDOWS.md](WINDOWS.md) instead. Once the doctor (step 3) shows no FAIL, go
on to [QUICKSTART.md](QUICKSTART.md), or to [packages/bench/docs/SUBMIT.md](../packages/bench/docs/SUBMIT.md) to
submit a benchmark run.

It was tested on Debian 13 (KDE Plasma on Wayland with Xwayland), first with an AMD RX 6900 XT (Mesa RADV) and then
with an NVIDIA RTX 3050 4 GB under PRIME offload.

## 1. Steam and the game

Install Baldur's Gate 3 through Steam. Use the **native Linux build** (Larian's Vulkan port, `bin/bg3`), not the
Windows build under Proton. Steam installs **Steam Linux Runtime 3.0 (sniper)** with it.

The harness is pinned to Steam buildid **27290467** (game version 4.1.1.7854485, Patch 8 Hotfix 11). Check yours with
`python3 tools/ci/game_build.py`: it says whether the installed build is the pinned one and, when it can't tell, why
(`python3 tools/steam_paths.py buildid` prints only the number, nothing when it finds no install, and "download not
finished" with exit 3 while Steam is still downloading the game). The scripts find the install through `$BG3_DIR`,
else Steam's `libraryfolders.vdf` (any library), else `~/.local/share/Steam`.
On another build, bg3le may need its addresses re-resolved (it logs `WARNING: resolve:` lines when they don't match),
and the launcher refuses to start the game. [GAME-UPDATES.md](GAME-UPDATES.md) says how to get the pinned build
("Getting the pinned build with download_depot"), how to keep Steam from updating the game ("Staying on the pinned
build"), and how to move to a new one.

If the same Steam account plays on another machine, keep Steam in offline mode on this one: an online launch here
kicks the other session. `touch ~/.config/bg3ai/require-steam-offline` (or `BG3AI_REQUIRE_STEAM_OFFLINE=1`) makes
the launcher refuse to start the game while Steam is online.

## 2. What to install

You need 16 GB of RAM, a GPU with 4 GB or more, and a Linux with systemd user sessions. Then these packages:

- `git`, `python3`, `curl`. Only if you build bg3le yourself (section 3): `docker.io` (add your user to the `docker`
  group, then log in again) and `gcc`.
- `ffmpeg`: every bench run is screen-recorded, and the evidence video is rendered with it.
- `vulkan-tools` (vkcube, for `tools/dev/check_screenshot_layer.sh` below).
- `mesa-vulkan-drivers` **with the screenshot layer** (`VK_LAYER_MESA_screenshot`). Check that
  `/usr/share/vulkan/explicit_layer.d/VkLayer_MESA_screenshot.json` exists. Debian 13 needs Mesa from
  trixie-backports (26.x) for it: add the line `deb http://deb.debian.org/debian trixie-backports main` to a file in
  `/etc/apt/sources.list.d/`, then run `sudo apt update` and
  `sudo apt install -t trixie-backports mesa-vulkan-drivers`. The layer works on NVIDIA too, under PRIME offload.
  Check it without the game with `tools/dev/check_screenshot_layer.sh` (it runs vkcube).
- `uv` (https://docs.astral.sh/uv/). It installs the Python the packages need: 3.14, from the repo's
  `.python-version`, the one CI tests (`uv run python -V` in the repo says which one runs). The system `python3` only
  runs the standard-library tools (`tools/steam_paths.py`, `tools/bg3le_prebuilt.py`, ...).
- Node.js 22.19 or newer with npm, for the pi client (non-Claude models) and to build the web apps (the bench panel
  and the playthrough app). You don't need it to play with Claude Code. Debian 13's `nodejs` package is 20.19.2, too
  old: take the Linux x64 tarball of the current Node.js 22 LTS from https://nodejs.org/dist/latest-v22.x/, check it
  against `SHASUMS256.txt` in the same folder (`sha256sum -c --ignore-missing SHASUMS256.txt`), unpack it and put its
  `bin/` first on your PATH.
- An MCP client for the agent. The runner drives Claude Code (`claude`) by default. `--client codex` and
  `--client gemini` are wired but not tested live.

On hybrid NVIDIA laptops, `runner/launch_game.sh` turns on PRIME offload by itself (`BG3AI_PRIME=0` turns it off).

## 3. Clone and install

```bash
git clone https://github.com/Bogzx/bg3-agent-harness.git && cd bg3-agent-harness
uv sync --locked                                # every package and the dev tools, into .venv (from the repo root)
uv run python tools/bg3le_prebuilt.py fetch     # bg3le and the input shim, a 13 MB download
```

Stay on main: a run played from it counts while its code digest is the release's
([README](../README.md#where-to-start)). To play from the release's tag instead, run `git checkout bench-v0.13.2` after
these three commands. The download stays in `build/`, which git ignores.

`fetch` installs the package that `patches/bg3le-prebuilt.toml` names, an asset of the release bench-v0.13.2 on GitHub:
bg3le into `build/bg3le/dist` and the input shim into `build/bg3sdl`. It checks the download's sha256, every file
against the package's manifest and its patch list against `patches/bg3le`, and the launcher refuses the installed files
later if one no longer matches. Its bg3le is the one bench-v0.13 and community-arena-v3 pin, so runs played with it
count ([Which bg3le a counted run needs](#which-bg3le-a-counted-run-needs)). The licences of everything in it are in
`build/bg3le/dist/PREBUILT.json`. The tags' own `patches/bg3le-prebuilt.toml` is empty, so run `fetch` on main, before
you check a tag out.

With the package installed, go on to [the machine check](#check-the-machine).

### Or build bg3le yourself

You need this only to change bg3le or its patches, or if you'd rather not run a downloaded binary. A benchmark run
counts on the site only when it was played with the release's own bg3le. From bench-v0.13 on, the
bg3le you build here at the release's tag is that bg3le. So is one built on main while main's bg3le build inputs are
the tag's. One built from other code, or for bench-v0.12 or earlier, plays and is fine for local runs only
([Which bg3le a counted run needs](#which-bg3le-a-counted-run-needs)).

```bash
git submodule update --init --recursive
tools/build_bg3le.sh                 # 11-14 min at first with BG3LE_JOBS=2 (below) -> build/bg3le/dist/libbg3le.so
native/bg3sdl/build.sh               # -> build/bg3sdl/libbg3sdl.so (the input shim; needs the bg3le build's sysroot)
```

The first bg3le build, measured in a fresh clone on 2026-12-13 (16-core laptop, 15 GB RAM): 645 s with `BG3LE_JOBS=2`,
plus the SDK image's 1.4 GB download; on a 16-core desktop with `BG3LE_JOBS=4` it took 7.9 min, the download included,
and about 6 GB of RAM. The `bg3ai/bg3le-builder` image was already built on both machines. On 2026-12-16 a third fresh
clone on the desktop took 796 s with `BG3LE_JOBS=2` while other jobs ran, including the SDK's 1.4 GB download and the
builder image's build. The script builds that image quietly, so after its "building the bg3le-builder image" line it
prints nothing for 1-2.5 min. Set `BG3LE_JOBS=2` on a 16 GB machine (the default is 6, and each clang job takes 1-2
GB). The compile runs inside Docker, so `systemd-run -p MemoryMax=...` or `ulimit` on your shell doesn't limit it: cap
it with `BG3LE_JOBS`, and with `BG3LE_MEMORY` (for example `BG3LE_MEMORY=6g`, passed to `docker run --memory`), which
makes the build fail instead of the machine running out of RAM. It also needs about 12 GB of disk in two
places. In the clone: `build/bg3le` (about 4 GB, the SDK's sysroot and the build) and the fetched externals in
`third_party/bg3le` (0.4 GB). In Docker's data root (`docker info -f '{{.DockerRootDir}}'`, usually `/var/lib/docker`
on the root disk): the Steam Runtime sniper SDK image (5.4 GB, pulled on the first build) and the `bg3ai/bg3le-builder`
image (1.3 GB). Check the root disk's free space first: that pull can fill a small root disk. When the build fails, its
last line names the first compiler error.

Run `uv sync` from the repo root, not inside a package: `cd bridge && uv sync` syncs the bridge alone and removes
the other packages from the shared `.venv`. `uv sync --locked --package <name>` installs one package and what it
needs (`bg3ai-bridge`, `bg3-agent-harness`, `bg3bench` or `bg3play`).

`tools/build_bg3le.sh` applies every patch in `patches/bg3le/` (crash fixes for this game build).
`python3 tools/bg3le_buildinfo.py` says whether `build/bg3le/dist` has all of them. `runner/launch_game.sh` refuses
a stale build (exit 4) unless `BG3AI_ALLOW_STALE_BG3LE=1`. It also refuses a game build other than the pinned one
(exit 6; `tools/ci/game_build.py` compares them) unless `BG3AI_ALLOW_OTHER_BUILD=1`. When the game exits, it
prints the paths of the game log and the bg3le log, and after a crash the first `crash:` and `WARNING: resolve`
lines.

From bench-v0.13 on, the build is reproducible: building a release's tag gives the `libbg3le.so` whose sha256 the
release pins (`bg3le_sha256` in `packages/bench/releases/<suite>.json`), however the repo is cloned (which machines
this was checked on: [Which bg3le a counted run needs](#which-bg3le-a-counted-run-needs)). The
script pins what it builds with: the toolchain image (`tools/bg3le-builder`), the Steam Runtime sniper SDK by
digest, bg3le's externals by commit and the Noesis SDK zip by sha256. It stops with a sentence when it finds
something else: an external at another commit or a Noesis folder it did not unpack (move that folder aside and
rerun, it fetches the pinned one), or a sysroot from another SDK image (rerun with `--clean`). A run records the
sha256 of the library's own bytes.

A local build replaces the downloaded package. `python3 tools/bg3le_prebuilt.py pack` makes such a package from a local
build of both, and [RELEASING.md](RELEASING.md#publishing-the-prebuilt-bg3le) says how a release's is published.

### Which bg3le a counted run needs

On Linux, a benchmark run or a community arena match counts only when it was played with the release's exact bg3le
binary. The release file pins its sha256 (`bg3le_sha256` in `packages/bench/releases/bench-v0.12.json` and in the
community arena's release), and the site rejects a run that recorded another one (check P02, R05 for an arena
match).

The package `tools/bg3le_prebuilt.py fetch` installs on main holds bench-v0.13's binary (section 3). From bench-v0.13
on, a bg3le you build with `tools/build_bg3le.sh` at the release's tag is the release's binary too.
The build pins its toolchain, SDK and externals, and keeps the checkout's path, the clone's git state and the build
date out of the library (section 3). This was checked on 2026-12-14 on two machines, a desktop and a laptop, both
Debian 13 with Docker 29. A plain `git clone --recursive` on each machine, plus a clone on the laptop that borrows
objects from another checkout, built the same commit into byte-identical libraries (sha256 `1619f67b...` for that
commit). It has not been tried on another Linux distribution. If your build's sha256 is not the release's, `bench run`
says so before the run (below), and a run played on it is a local run. community-arena-v3 (as v2) pins bench-v0.13's
bg3le, so the same holds for its matches.

A build on main gives the same binary while main's build inputs are the tag's, that is while
`git diff --stat bench-v0.13 HEAD -- tools/build_bg3le.sh tools/bg3le-builder patches/bg3le third_party` prints
nothing (it printed nothing on 2026-12-17, at main 341846dd). It compares commits, not your files: a build leaves the
bg3le patches applied in third_party/bg3le, which the same command without HEAD reports as a change, even at the
tag. You don't need to check it by hand: `bench plan`, step 6 of `uv run bg3bench start` and `bench run` compare
the library's sha256 with the release's pin either way.

Up to bench-v0.12 and community-arena-v1, the build is not reproducible. A bg3le you build yourself for those releases
has another sha256, even from the same sources: the binary holds the checkout's path and the build's date, and the
build pulls a compiler and an SDK image that change over time. It plays well and is fine for local runs, but the site
rejects a run played on it. No prebuilt of those releases' binary is published, so a Linux run of those releases
can't count.

`bench run` on a machine logged in to the site (or with `ticket = "required"` in the matrix), the panel's Start and
`bg3bench arena` compare the two sha256s and refuse such a run before its first ticket and before any model call.
`bench run --local` plays it as a local run that takes no ticket, and so does a machine that isn't logged in; both
print a warning, and `bg3bench submit` refuses the run. The tag bench-v0.12.4 and newer code have this check. The
tags bench-v0.12.3 and community-arena-v1 don't: at those tags nothing warns before the run, and `bg3bench submit`
refuses it afterwards.

A Windows run doesn't load bg3le. Its pin is the Script Extender digest ([WINDOWS.md](WINDOWS.md)), and the site
lists its runs with the `parity_unchecked` flag.

### Benchmark runs and arena matches

The two use different tags. Section 3's checkout is for benchmark runs. For community arena matches, check out
`community-arena-v3` instead ([SUBMIT-ARENA.md](SUBMIT-ARENA.md)). The two tags have the same patches, native code,
submodules, mod, `uv.lock` and pi, so the builds of this step carry over: to switch, run `git checkout` with the
other tag, then `git submodule update --init --recursive` and `uv sync --locked`, without building again. What an
arena player does differently:

- Plays with `bg3bench arena --pair <profile A> <profile B>` instead of `bench run`: two models, both through pi,
  one on each side, so pi and both models' API keys are needed.
- Uses the arena's own start save, from the site's community arena page.
- Pays for both sides and sets each side's cap: the budget file needs both matches' caps left, $3.00 for
  deepseek-flash against deepseek-v4-pro at the suggested caps ([SUBMIT-ARENA.md](SUBMIT-ARENA.md#money)).

### Check the machine

```bash
uv run python -m bg3harness.doctor
```

The doctor checks the game build, Steam offline, bg3le, the mod, the screenshot layer, the input shim, the display,
ffmpeg and the recording encoder, RAM, VRAM, disk, uv, Node and pi. It prints PASS, WARN or FAIL per line, with the
fix for each failure. Fix every FAIL first. `--json` prints the same as data. It changes one thing: the first time,
it saves the video encoder that works for bench recordings to `~/.config/bg3ai/record-encoder`.

`--claude-probe` also checks that Claude Code can call the bg3 tools: it starts Claude Haiku once in `play/`, the
way a run does (about $0.005, needs a logged-in `claude`), and fails when Claude Code can't use the tools there.

The offline tests are in [CONTRIBUTING.md](../CONTRIBUTING.md#running-the-tests).

### Memory and heat limits

By default the harness doesn't refuse, pause or stop a run because RAM runs low or the machine runs hot, and the
game has no memory cap. It still logs free RAM and the game's memory to `runtime/ram.log` and the temperatures to
`runtime/thermal.log`. Each guard below is off until you set its variable, either in the environment that starts the
runner or, so that every run on the machine gets it, as a `KEY=VALUE` line in `~/.config/bg3ai/guards`
(`$BG3AI_CONFIG_DIR/guards`; `$BG3AI_GUARDS_FILE` names another file). `play.py`, the playthrough app, the doctor,
the bench preflight and a standalone `python -m bg3harness.ramwatch` read that file when they start. The file holds
only these variables, and one set in the environment wins over the file. For example:

```bash
mkdir -p ~/.config/bg3ai
printf '%s\n' BG3AI_RAMWATCH_KILL=1 BG3AI_HEAT_KILL_CPU_C=97 BG3AI_HEAT_PAUSE_CPU_C=92 BG3AI_RECORD_GUARD=1 \
    BG3AI_GAME_MEMORY_MAX=10G > ~/.config/bg3ai/guards
```

| Variable | Default | When set |
|---|---|---|
| `BG3AI_GAME_MEMORY_MAX=10G` | no cap | the game's own cgroup gets that memory cap, and `BG3AI_GAME_SWAP_MAX` of swap (default `2G`, `4G` under a cap below 10G). A game that goes past it is killed by the kernel, and the run ends as a harness failure. The doctor warns when the machine has less RAM than the cap |
| `BG3AI_RAMWATCH_KILL=1` | off | the RAM watchdog kills the game above 9.5 GB of RAM or 9 GB of RAM plus swap (less under a smaller cap), or when less than 700 MB of RAM is left; when RAM runs low it marks this user's test runs (pytest, unittest, the Lua suites) as the kernel's first OOM victims and then stops them before the game |
| `BG3AI_HEAT_KILL_CPU_C=97` | off | the watchdog kills the game when the CPU stays at that temperature or above for `BG3AI_HEAT_KILL_S` seconds (default 20) |
| `BG3AI_HEAT_PAUSE_CPU_C=92` | off | the runner starts no session while the CPU stays at that temperature for `BG3AI_HEAT_PAUSE_S` seconds (default 60). It opens the game menu and waits until the CPU stays under it as long |
| `BG3AI_RECORD_GUARD=1` | off | the bench recording stops while less than 1.5 GB of RAM is available or the CPU is at 90 C or more, so the video has a gap |

The numbers in the first column are the ones our 15 GB test laptop uses. The GPU temperature is never a limit. The
runner log names the guards that are on when the watchdog starts (`ramwatch: RAM kills off ...`), and
`launch_game.sh` prints the game's cgroup and its cap. These stay as they are:

- The game always runs in its own cgroup (`BG3AI_GAME_SCOPE=0` turns that off), so running out of memory kills
  the game, never the terminal or service that started it.
- Between sessions the runner restarts a game that holds 7000 MB of RAM plus swap or more (less under a smaller
  cap; `BG3AI_RELAUNCH_RAM_MB`, `0` turns it off), and reloads the save.
- The recording always stops while its disk has less than 1 GB free.

Windows has none of these limits: the RAM watchdog, the heat guards and the RAM check are Linux-only, and the
game runs without a memory cap.

## 4. First launch

Steam must be running. `tools/dev/first_launch.sh` does one supervised launch and checks every layer in order:
install, builds, display, bg3le's Lua debug server, the mod, the GPU, the game's cgroup, one screenshot. It stops at
the first failure and gives the reason. With `-- --load <save>` (or `-- --continue`) it says READY only once the
game's own load of that save has finished, so don't load the save again after READY.

The same by hand:

```bash
runner/launch_game.sh
cd bridge && PYTHONPATH=src python3 -m bg3ai.luadebug 'return Mods.BG3AI.BG3AI.rpc([[{"op":"sys.info"}]])'
uv run --project bridge python tools/dev/smoke.py     # once a game is loaded: every read tool answers
```

The game needs a display. From a shell without one (ssh, or a terminal multiplexer started outside the desktop
session), the runner finds the desktop's Xwayland itself (`bg3harness/display_env.py`). `DISPLAY` and `XAUTHORITY`
in the environment win.

The window layout doesn't matter: click coordinates come from the input shim's view of the game window.

## 5. A playthrough

```bash
uv run python tools/memory/new_playthrough.py my-run          # playthroughs/my-run/memory (its own git repo) + play/memory
BG3AI_SAVE_PREFIX=Claude- uv run python runner/play.py run --playthrough my-run --save-owner Claude --session-minutes 60
uv run --project bridge python runner/dashboard/serve.py --port 8765    # http://localhost:8765
```

The first line creates the playthrough's memory. The second plays it, one session after another; add `--plan` to
see what it would do without starting the game. The third serves a simple dashboard of the run.
[runner/README.md](../runner/README.md) has every runner option, and [APP.md](APP.md) the app for watching a run.

## 6. Rules learned the hard way

- One game instance per machine. Don't hot-reload the mod (`Ext.Debug.Reset()`) or send live test actions during
  an agent session: a reset wipes the jobs in flight.
- The native `bg3` ignores SIGTERM. Stop it with SIGKILL after ~10 s (the launcher clears the
  `ModCrashSanityCheck` it leaves behind).
- Your own saves are safe: save and load are gated in the mod, the bridge (it only touches saves named with
  `BG3AI_SAVE_PREFIX`) and the runner (`--save-owner`).
- **Never write engine system arrays or structs through unverified Script Extender mappings** (`Ext.System.*`,
  component fields through `Ext.Entity`). The field offsets can be wrong for this game build. Reads then return
  quiet garbage, but writes corrupt the game's heap and crash it minutes later in unrelated code. This happened
  once with lockpicking requests that were mapped 8 bytes off. Before any such write, prove the layout on this
  build, and prefer the game's own input route (clicks, keys, Osiris calls).
