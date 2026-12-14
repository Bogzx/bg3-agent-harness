# Game updates

## Steam now installs a newer build (2026-12-13)

Since 2026-12-10, Steam installs a newer build of BG3 than the one the harness is pinned to. The new build is Patch 8
Hotfix 11, game version 4.1.1.7854485, Steam buildid 27290467 (going by api.steamcmd.net). We found no patch notes from
Larian for it. The pin is still the build before it: buildid 25605617, game version 4.1.1.7631656 (Patch 8 Hotfix 10),
which bg3le shows as v4.76.31.656. bench-v0.12 and community-arena-v1 pin the same build. A new install gets the newer
build, and so does an older install the next time Steam updates it.

We are moving the pin to Hotfix 11 (decided 2026-12-13), with a new benchmark release. This page will say when, with
the date and the release tag. Until then, getting the old build with `download_depot` (below) is the only way to play
on the pinned build, and once the pin has moved you won't need it.

On Linux, getting the old build back is enough for local runs, but not for a bench run that counts: a counted run also
needs the release's own bg3le, and that is not published yet, so a Linux run can't count for now even on the pinned
build ([SETUP.md](SETUP.md#which-bg3le-a-counted-run-needs)). On Windows the steps below are untested, and a Windows
bench run waits until the pin has moved.

On the newer build:

- `tools/ci/game_build.py` exits 1, the doctor's build row says the game is not on the pinned build, and the
  launcher refuses to start the game (exit 6 on Linux and on Windows).
- `BG3AI_ALLOW_OTHER_BUILD=1` makes the launcher start it anyway, but we haven't tested bg3le, the Script Extender or
  the mod on this build. The run records buildid 27290467, and the bench's check (P02) refuses a run whose build is
  not the release's, so the bench site won't take such a run.

What to do until the pin moves:

- Linux: download the pinned build with Steam's `download_depot`
  ([below](#getting-the-pinned-build-with-download_depot)). It takes about 155 GB of free disk on top of the
  installed game, and a download of that size with Steam online (about 3.5 hours at 100 Mbit/s, 25 minutes at
  1 Gbit/s: computed from the size, not measured).
- Windows: the same console command with the Windows depot ids ([below](#on-windows-not-run-by-us)), with the same
  disk and download. **We have not run these commands on Windows, and we haven't checked the folder the console
  downloads into.**

On Windows the harness can't yet tell that a downloaded copy is the pinned build: `tools/dev/game_fingerprints.json`
holds only the Linux fingerprint of 25605617. On such a copy the doctor's `win-game` row warns with Steam's buildid
(`buildid ?` for a copy without Steam's manifest). The launcher refuses to start the game (exit 6) when Steam's manifest
names 27290467, and only warns when the folder has no manifest. With `BG3AI_ALLOW_OTHER_BUILD=1` the run records buildid
27290467 (or none), and the bench refuses it. Setup, the doctor's other rows, the mod install and the offline tools
don't depend on the build and work as before. A bench run on Windows waits for the pin move.

## About the pin

The harness is tied to one BG3 build. A new build can move or change the engine functions bg3le finds in it (by
symbol, by byte pattern, or through the code that calls them) and the UI and engine state the mod reads, and
benchmark runs only compare when they played on the same build. So the build is pinned, the machine stays offline so
Steam can't change it, and a new build is accepted only after the checks below pass on it.

Read this page if the doctor or the launcher says your game is not on the pinned build, or before you update the
game. The commands below are for Linux and were run there only, except the Windows part of the download_depot
section, which nobody has run. On Windows ([WINDOWS.md](WINDOWS.md)):

- `uv run python tools/steam_paths.py buildid` prints your build, and the doctor's `win-game` row warns when it is
  not the pin.
- The Windows launcher runs the same build check (`tools/ci/game_build.py`, below) before every start, and refuses
  another build unless `BG3AI_ALLOW_OTHER_BUILD=1`.
- The doctor's `updates` row reads the same Steam settings as on Linux. A bench run refuses to start the game while
  Steam is online if `%LOCALAPPDATA%\bg3ai\require-steam-offline` exists or `BG3AI_REQUIRE_STEAM_OFFLINE=1` is set
  (read from the code; not tried on the test machine).
- The only file fingerprint is the Linux build's, so the build check can't recognise a `download_depot` copy of the
  Windows build by its files. Nobody has moved a Windows machine to a new build with this procedure.

The pinned build today: Steam buildid **25605617** (game version 4.1.1.7631656, shown by bg3le as v4.76.31.656,
Patch 8 Hotfix 10).

## The pinned build's depots

Each pinned build is recorded here with the Steam depots it installs and their manifest ids, so the exact build can
be fetched again after Steam has moved on. `python3 tools/steam_paths.py depots` prints them for the installed build
(from `InstalledDepots` in the appmanifest).

| buildid | game version | depot | manifest id | size |
|---|---|---|---|---|
| 25605617 | 4.1.1.7631656 (v4.76.31.656 in bg3le, Patch 8 Hotfix 10) | 2330359 | 1591643763935820945 | 334 MB |
| | | 2378501 | 3452110053832236087 | 154.9 GB |
| | | 2378503 | 1723944792970805542 | 573 B |
| 27290467 | 4.1.1.7854485 (Patch 8 Hotfix 11), from api.steamcmd.net, not installed by us | 2330359 | 7214081855074270273 | 334 MB |
| | | 2378501 | 2237837045496325922 | 155.0 GB |
| | | 2378503 | 1723944792970805542 | 573 B |

The 25605617 rows were recorded on the reference machine (native Linux build, English). The 27290467 rows were read
from https://api.steamcmd.net/v1/info/1086940 on 2026-12-13, and 27290467 is not the pin. Another game language may
install another language depot: compare with `steam_paths.py depots` on your machine.

## Where the pin lives

| What | Where |
|---|---|
| the pinned buildid | `WANT_BUILD` in `tools/dev/first_launch.sh`; `tools/bench_preflight.py` reads it from there (its `PINNED_BUILD` is only a fallback) |
| the installed buildid | `AppState.buildid` in Steam's `appmanifest_1086940.acf`: `python3 tools/steam_paths.py buildid` prints it (`manifest` prints the file it reads) |
| the pinned build's depots | the table above; `python3 tools/steam_paths.py depots` prints the installed ones |
| the pinned build's file fingerprint | `tools/dev/game_fingerprints.json` (one per buildid); `python3 tools/game_fingerprint.py make` prints the installed game's, `check` compares it |
| the check of one against the other | `python3 tools/ci/game_build.py` (below) |
| the build a series played on | `pins.game_build` in `runtime/sessions/<series>/series.json`, and in every run's manifest |
| the docs that name it | README.md, docs/SETUP.md, docs/WINDOWS.md, docs/BENCHMARK.md, runner/README.md, this file |

## Staying on the pinned build

`uv run python -m bg3harness.doctor` runs the build check below with the rest of a new machine's checks (Steam
offline, bg3le, display, screenshot layer, ffmpeg, ...), each failure with what to do.

- Steam in offline mode on the machine that runs the harness. With
  `touch ~/.config/bg3ai/require-steam-offline` (or `BG3AI_REQUIRE_STEAM_OFFLINE=1`) the launcher refuses to start
  the game while Steam is online. If the same account plays on another machine, offline mode also keeps the two
  from kicking each other.
- Automatic updates for BG3 set to "Only update this game when I launch it" in Steam (Properties > Updates).
  The preflight warns when the game's `AutoUpdateBehavior` lets Steam update it in the background.
- Launch only through the runner (`runner/launch_game.sh` or `runner/play.py run`), never from Steam's Play
  button while online. `runner/launch_game.sh` runs the build check below and refuses another build (exit 6) unless
  `BG3AI_ALLOW_OTHER_BUILD=1`; when it can't tell, or an update is pending, it only warns.
- Check before every series: `python3 tools/bench_preflight.py [--series NAME]`. Its `install` line warns about
  a pending update and its `build` line fails when the installed buildid is not the pinned one (or, with
  `--series`, not the series' frozen one).

## The build check

`python3 tools/ci/game_build.py [--manifest PATH] [--pin-file PATH] [--game DIR]` compares the installed buildid with
the pin and prints one line. It reads the appmanifest that `tools/steam_paths.py` finds and `WANT_BUILD` in
`tools/dev/first_launch.sh`, and when the manifest is missing or names another build, the game's files against the
pinned build's fingerprint (a download_depot copy, below). It never starts or talks to Steam. Unlike the preflight it
has no fallback pin: a `WANT_BUILD` line it can't read is an answer of its own.

| Exit | Meaning | What to do |
|---|---|---|
| 0 | the installed build is the pin (by its manifest or its files' fingerprint), no update pending | nothing |
| 1 | the installed build is not the pin | a new build is installed: run the procedure below before any run or series |
| 2 | the installed build is the pin, but Steam has an update pending (`StateFlags` UpdateRequired, or a `TargetBuildID` that differs) | keep Steam offline; update only on purpose, as below |
| 3 | can't tell: no manifest, no `buildid` in it, or no `WANT_BUILD` pin | fix the install or the pin file |
| 64 | bad arguments | |

Its tests run on fixture manifests: `uv run pytest tools/ci/test_game_build.py`.

A series never continues across a build change: the runner refuses a run whose pins differ from the series' first
run. `--allow-version-drift` overrides that and records the drift, and such a run is not comparable.

## Getting the pinned build with download_depot

For a machine whose game Steam has already updated past the pin, or to keep a copy of the pinned build before
updating. On Linux the copy plays local runs, but a bench run on it still can't count until the release's bg3le is
published ([SETUP.md](SETUP.md#which-bg3le-a-counted-run-needs)). On Windows the steps are untested
([below](#on-windows-not-run-by-us)), and a Windows bench run waits for the pin move. Steam's console command
`download_depot` downloads one depot at one manifest id, which is one exact build. It needs a Steam account that owns
the game, and Steam online while it downloads (on a machine that shares its account with one that plays, make sure
nobody plays meanwhile).

1. Check the disk: the content depot is ~155 GB, on top of the installed game.
2. Open the Steam console: `steam steam://open/console` (or that URL in a browser on the same machine).
3. Run one `download_depot` per depot of the pinned build, with the ids from the table above:

       download_depot 1086940 2330359 1591643763935820945
       download_depot 1086940 2378501 3452110053832236087
       download_depot 1086940 2378503 1723944792970805542

   The console says where each one finished: on Linux
   `<Steam root>/ubuntu12_32/steamapps/content/app_1086940/depot_<depot>/`.
4. Put Steam back in offline mode.
5. Merge the depot folders into one game folder (`cp -a depot_<depot>/. <folder>/` for each) and check that
   `<folder>/bin/bg3` is there.
6. Point the harness at it: `BG3_DIR=<folder>` (the launcher, the preflight, the doctor and the run pins all read
   it). Check it with `python3 tools/game_fingerprint.py check`.

Steam writes `appmanifest_1086940.acf` only for its own installs, so the copy has none (or the one two levels above
names the build Steam updated to). The build check then compares the copy's files with the pinned build's
fingerprint in `tools/dev/game_fingerprints.json`: the executable `bin/bg3` and the main game data paks
(`Data/Game.pak`, `GustavX.pak`, `Shared.pak` and every `Data/Patch*.pak` hotfix), each by size and sha256, about
2 GB to read. The large asset paks (textures, sounds, models) are not hashed. A copy that matches is the pinned build:
the preflight's `install` and `build` lines pass, `tools/ci/game_build.py --game <folder>` exits 0, and a run's pins
record `game_build` = the pin with `game_build_by: "fingerprint"` (`"appmanifest"` for a Steam install). Copying the
depots over the Steam install works the same way, since the files then match while Steam's manifest names the newer
build; Steam may replace them when it next updates, so keep it offline.

### On Windows (not run by us)

Nobody on the project has run the steps in this section. The depot and manifest ids are the Windows depots of build
25605617 as api.steamcmd.net listed them on 2026-12-03. The folder in step 2 is where Steam usually puts them, and we
haven't checked it. We don't know which of the two 300-400 MB depots holds `bin\bg3.exe`, so download all four.

1. Check the disk: about 155 GB free on top of the installed game, as on Linux.
2. With Steam online, open its console (`steam://open/console` in the Run box, Win+R) and run:

       download_depot 1086940 1086941 8253106406752983615
       download_depot 1086940 1419652 1625295449847783523
       download_depot 1086940 1419653 3221749745104422496
       download_depot 1086940 1086942 17875152607970122

   The last one is the English depot. Another game language has its own depot, and its 25605617 manifest id is not
   recorded here. The console says where each depot finished, probably
   `<Steam>\steamapps\content\app_1086940\depot_<depot>\`.
3. Put Steam back in offline mode.
4. Copy the four folders into one game folder of its own, not over the Steam install
   (`robocopy <depot folder> <game folder> /E` for each), and check that `<game folder>\bin\bg3.exe` is there.
5. Point the harness at it: set `BG3_DIR=<game folder>` (the Windows launcher, the doctor and the run pins read it).

The harness can't confirm this copy yet, because `tools/dev/game_fingerprints.json` has no `25605617/windows` entry.
The top of this page says what the doctor, the launcher and a run do with it. If you run these steps, please open an
issue with the console's output, the time and disk they took, and the output of
`uv run python tools/game_fingerprint.py make --game <game folder>` (it reads about 2 GB). That output is the Windows
fingerprint the launcher and the run pins need to recognise the copy.

## When a new build comes out

Don't update the harness machine first. Do it on purpose, in this order, and move the pin only when every step
passes.

1. Finish or stop the running series. A series' results stay tied to the old pin.
2. Keep the old build: its depots and manifest ids are in the table above, so `download_depot` can fetch it again
   (section above), or copy the game folder. Then update the game. Take Steam online, let it update BG3, and go
   back to offline mode. Note the new buildid
   (`python3 tools/steam_paths.py buildid`; `python3 tools/ci/game_build.py` now exits 1) and the game version
   from the patch notes, and its depots (`python3 tools/steam_paths.py depots`).
3. Check that bg3le still resolves. Rebuild it if its patches changed (`tools/build_bg3le.sh`), then run
   `tools/dev/first_launch.sh -- --continue`. Its `install` step only warns about the new buildid; the `health`
   step fails on any `WARNING: resolve:` line in bg3le's log. A failed resolve means bg3le's addresses need
   re-resolving for the new build, upstream or in `patches/bg3le/`, before anything else.
4. Run the conformance checks.
   - Offline first: `python3 tools/dev/acceptance.py --check` (tools, RPC ops, Lua snippets and saves still match
     the harness), the Lua Docker suites (`bash tools/ci/lua_suites.sh`) and the offline suite.
   - Then live: `python3 tools/dev/acceptance.py` with the game running (about 28 minutes for every section;
     `--list` shows them, `--section NAME` runs one). Every section must pass as it did on the old build.
5. Check the fake-mod fixtures. The integration tests replay Lua replies recorded on the pinned build
   (`packages/harness/tests/fixtures/rpc/*_live4.jsonl`: trade, dialogue, pickpocket, load, area; replayed by
   `packages/harness/tests/test_fixtures_live4.py` through the fake mod, `bg3harness.testing`). Record the same
   situations again on the new build with the fixture recorder (`BG3AI_RPC_RECORD=<file>` on the bridge,
   `bridge/src/bg3ai/rpc_record.py`) and compare them with the old
   files: a reply whose shape changed means the mod or the bridge must change, and the fixture is replaced in the
   same commit. `uv run pytest packages/harness/tests/test_fixtures_live4.py` must pass on the new files.
6. Run the stress-test matrix (`tools/stress/matrix.toml`, [STRESS-TEST.md](STRESS-TEST.md)): every BG3 situation
   (game lifecycle, movement, combat, dialogue, trade, stealth, inventory, party, puzzles, UI states, special
   forms) from its start save, with a result for each row. `uv run python tools/stress/run.py --check` (offline)
   first, then `uv run python tools/stress/run.py` (results in `runtime/stress/results.json`, docs/STRESS-TEST.md
   rendered from them). Compare with the last run on the old build; every new failure is fixed or written down
   before the pin moves.
7. Check the benchmark's start saves. Load every scenario's start save on the new build and check that it
   starts where its scenario file says. Then run each scenario's oracle run and both baselines again: the oracle
   must still pass and the baselines must still fail. A start save that no longer works is made again, and the
   scenario gets a new name, because a series freezes the save's sha1.
8. Move the pin in one commit: `WANT_BUILD` in `tools/dev/first_launch.sh` (after it `tools/ci/game_build.py`
   exits 0 again), `PINNED_BUILD` in `packages/harness/src/bg3harness/preflight.py` (its fallback), the buildid and
   game version in README.md, docs/SETUP.md, docs/BENCHMARK.md and this file, the new build's depots and manifest
   ids in the table above (keep the old rows), the new build's fingerprint in `tools/dev/game_fingerprints.json`
   (`python3 tools/game_fingerprint.py make` on the updated install, under the new buildid; keep the old entries), a
   CHANGELOG entry, and any bg3le patch or mod fix the checks needed.
   A changed patch also needs a new prebuilt bg3le: `python3 tools/bg3le_prebuilt.py pack` prints the package and
   its sha256; once it is published, its URL and sha256 go into `patches/bg3le-prebuilt.toml` in the same commit
   (`fetch` refuses a package whose patch list isn't `patches/bg3le`). That commit bumps the harness version, and
   the next benchmark release gets a new `bench-v` tag: results from before and after the move are not compared on
   one leaderboard.

If a step fails and can't be fixed soon, stay on the old build. Steam has no supported way back to an older build, so
before updating, keep a copy of the game folder or a second machine on the pinned build.
