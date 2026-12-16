# BG3 AI: architecture

This page explains how the harness works: how the code gets into the game, how an agent reads and acts in it, and
how the three packages fit together. Read it if you want to understand or extend the harness. To run it, start with
the [README](../README.md) and [SETUP.md](SETUP.md) ([WINDOWS.md](WINDOWS.md) on Windows). The reference pages it
links to are [PROTOCOL.md](PROTOCOL.md) (mod ↔ bridge), [MCP-SERVER.md](MCP-SERVER.md) (the agent's tools) and
[FAIRNESS.md](FAIRNESS.md) (what the agent may see).

An AI agent plays Baldur's Gate 3 through a mod that (1) exposes everything the player can see, (2) lets it take
every action a player can, (3) gives it the real screen when needed, and (4) for long playthroughs, keeps a Markdown
memory across sessions. The same game environment serves a benchmark that measures models on short scenarios.
Two rules apply throughout:

* **Fair:** the agent only gets information a human player could see. Hidden enemies, undiscovered traps, story
  flags and secret DCs are never exposed. General game knowledge (the wiki) is allowed. Details:
  [FAIRNESS.md](FAIRNESS.md).
* **Efficient**, in three ways:
  * **Engine first.** Whatever the engine can tell or do goes through the engine, as compact text and direct
    actions. Screenshots are a tool the agent calls, for the cases text can't cover.
  * **Several actions per decision.** One observation carries enough to plan a whole sequence (positions,
    distances, ranges, costs, remaining resources, options). Outside combat, `do_actions` runs such a sequence in
    one call (a looting sweep, a dialogue chain) and stops only on a real interrupt.
  * **Cutscenes are skipped by default.** `Client/AutoSkip.lua` skips movies and cinematics and fast-forwards
    spoken lines, emitting each line as text. It never picks answers, rolls or decisions. It is a run setting:
    `play.py run --no-autoskip`, a scenario's `game_settings.autoskip = false` or playthrough.toml
    `[game] autoskip = false` turn it off (`BG3AI_AUTOSKIP=0`).

The research behind the game-side decisions is in `research/` (01–06).

## Three packages

The code is split into three packages with one-way dependencies, in one uv workspace (root `pyproject.toml`, one
`uv.lock`; members `bridge` and `packages/*`):

| Package | Import name | What it holds |
|---|---|---|
| `packages/harness` (+ `bridge/`, `mod/`, `native/`, `patches/`, `third_party/`, `tools/container/`) | `bg3harness` (bridge: `bg3ai`) | the game environment and the agent clients: launch, save load, crash recovery, `run_session`, the clients and their profiles, the event log, the facts stream, the prompt texts, two-team matches |
| `packages/bench` | `bg3bench` | scenarios, graders over `facts.jsonl`, statistics, manifests and pins, baselines, the fairness probe table, submissions, reports and the leaderboard site |
| `packages/playthrough` | `bg3play` | the playthrough app: supervisor, memory and keeper (`bg3play.memory`), the API server and the Svelte frontend in `packages/playthrough/web` |

The benchmark and the app import only the harness, never each other, and the harness imports neither. Import-linter
contracts (`tools/ci/import_contracts.py`) and a boundary test (`tools/ci/test_boundaries.py`) check this.
`runner/play.py` is the command line that drives play sessions (through `runner/legacy_cli.py` and
`runner/legacy_series.py`); the session host is `bg3harness/runner/run_host.py`. The modules already moved out of
`runner/` are one-line shims (`runner/_harness.py`; `tools/ci/runner_shims.py` checks them).

```
┌──────────── agent client (one play process; Claude Code by default) ─────────┐
│ system text from packages/harness/prompts (rules, optional coaching)         │
│ no built-in tools: only the bg3 server's                                     │
└───────────────┬──────────────────────────────────────────────────────────────┘
                │ MCP (stdio; streamable HTTP for a client in a container)
┌───────────────▼──────────── bridge/ : bg3 MCP server (bg3ai) ────────────────┐
│ server.py + tools/*.py: 94 tools in 22 group modules                         │
│ BG3AI_TOOLS / BG3AI_TOOLS_OFF remove tool groups at startup (capabilities.py)│
│ short handles (e12) instead of GUIDs · narrated text · event deltas ·        │
│ blocking actions with interrupts · session clock · wiki · screenshots ·      │
│ memory tools over memory/ (read-write) and knowledge/ (read-only)            │
└──────┬──────────────────────────────┬────────────────────┬──────────────────┘
       │ Lua debugger TCP :9998       │ screenshots         │ mouse and keys
┌──────▼──────── BG3 + Script Extender ────────────────────────────────────────┐
│ Linux: native build, bg3le (LD_PRELOAD), Steam's sniper runtime              │
│ Windows: Windows build, bg3se                                                │
│   mod/Mods/BG3AI (Lua):                                                       │
│     server ctx: Visibility → State · Events · Navigation · Guard → Actions   │
│                 harness only: Referee ring · RollLog · Scenario · Arena      │
│     client ctx: Noesis UI reader (dialogue, rolls, popups) · UI commands     │
│ screenshots: Mesa's Vulkan layer (Linux) · window capture, WGC (Windows)     │
│ input: SDL shim libbg3sdl.so (Linux) · SendInput (Windows)                    │
└──────────────────────────────────────────────────────────────────────────────┘
          ▲ runner/play.py + bg3harness: launch the game, load saves, run sessions
          │ (run_session), recover crashes, write events.jsonl / facts.jsonl / rolls.jsonl
```

## Key decisions

| Question | Decision | Why (details in research/) |
|---|---|---|
| How does our code get into the game? | On Linux, **bg3le** (github.com/lenonk/bg3le, pinned v0.3.6 as a submodule, built in Docker for the sniper runtime), injected with `LD_PRELOAD` into the **native Linux** build. On Windows, Norbyte's **bg3se** with the Windows build ([WINDOWS.md](WINDOWS.md)). | bg3se has no Linux build. bg3le ports its Lua API (`Ext.*`, `Osi.*`) to the native build, so the same mod runs on both. Writing our own injector would mean months of reverse engineering, since Larian's functions have no symbols. (01, 01b) |
| How does the agent talk to the mod? | The Script Extender's **Lua debugger TCP server** (127.0.0.1:9998). bg3le and bg3se speak the same debugger protocol in different versions, and `luadebug.py` handles both. The bridge evaluates `return Mods.BG3AI.BG3AI.rpc('<json>')` in the server or client context | No file polling, about one frame of latency. Long actions become jobs that are polled. (01, [PROTOCOL.md](PROTOCOL.md)) |
| What state does the agent see? | A **server-side visibility filter** built on the engine's own perception queries (`CanSee`, `HasLineOfSight`, `IsInvisible`, `IsTrapDiscovered`, `GetCanInteract`, ...), then a **UI-mirroring allowlist projection** that exports only fields the hover tooltip, Examine panel, turn-order bar and journal show, honouring the game's Custom Mode HUD toggles | Client-side replicated state is *not* filtered (sneaking enemies exist there with full HP). Rendering state mixes culling and fades. Osiris perception queries are what the game's own story uses. An allowlist makes leaks a code-review problem. (02) |
| How does the agent act? | In layers: **UI ICommands** (dialogue answers, rolls, reactions, menus, trade, level-up) → **engine cast requests** (spells, attacks) → **guarded Osiris** (movement, interaction, party) → **mouse and key input** (fallback). Every action passes a guard (the target is visible, it is the party's turn, no cheat calls) and is **confirmed by events** | UI commands are fair by construction: they send the same request a button does. Osiris calls skip the costs of spells, so they're guarded. Pixel clicking is the last resort. (03) |
| How does the benchmark know what happened? | Hidden rings in the mod (`Server/Referee.lua`, `Server/RollLog.lua`) that only the harness reads, plus the progress poller's state reads, written to `facts.jsonl` and `rolls.jsonl`. The agent never sees them | Graders need facts the agent may not see (a theft nobody witnessed, every die rolled). Keeping them in separate ops that no tool calls keeps the agent's side fair |
| Screen access? | Linux: **Mesa's `VK_LAYER_MESA_screenshot`**, enabled through env for the game only and triggered over an abstract socket. Windows: **Windows.Graphics.Capture** of the game window through ffmpeg's `gfxcapture` (`bridge/src/bg3ai/screen_win.py`) | The Mesa layer captures the exact presented frame, including the UI, whatever the compositor, focus or occlusion. On Windows window capture sees the game window alone, even covered, but not minimized. (05) |
| Input? | Engine first (`Ext.Input.InjectKeyPress`, Noesis `ICommand:Execute`). For raw mouse input on Linux, our **SDL2 `LD_PRELOAD` shim** (`native/bg3sdl`); on Windows, `SendInput` with the game window in front (`bridge/src/bg3ai/input_win.py`) | On Linux, desktop-level injection under Wayland is fragile and would take over the user's desktop. The shim only touches the game and works unfocused. (05) |
| Memory? | A `memory/` git repo per playthrough (playthrough app only). **Curated** files (within budgets, rewritten), **append-only** session logs, **generated** snapshots of live state, provenance tags `[seen]/[told]/[wiki]/[guess]`, a forced HANDOFF at wrap-up, and a lint plus a deletion guard | Lessons from Claude/Gemini Plays Pokémon and the Continual Harness paper: notes get hallucinated, over-deleted, or never re-read. Fresh contexts with good handoffs beat one long context. (04) |
| Knowledge? | The model's own BG3 knowledge (tagged `[wiki]`), a rate-limited **bg3.wiki tool**, and a spoiler-light **walkthrough checklist** of timers, points of no return and game-over traps | Most run-ending failures in BG3 are not combat: timers, irreversible choices, game-over dialogue options. (06) |

## The game environment (harness)

### The mod (`mod/Mods/BG3AI`)

On Linux it is loaded as a loose folder through `BG3LE_MOD_PATH`. On Windows, `tools/install_mod.py` packs it into
`BG3AI.pak` and installs it for bg3se. `BootstrapServer.lua` and `BootstrapClient.lua` load the modules. Every file
is under the 1000-line cap, so the big modules are split: the first file of each group loads the rest at its end
with `Ext.Require`.

| Module | Files |
|---|---|
| Visibility | `Server/Visibility.lua`, `VisibilityObjects.lua` |
| State | `Server/State.lua`, `StateWorld.lua`, `StateOps.lua`, `StateDialog.lua` |
| Navigation | `Server/Navigation.lua`, `NavigationSides.lua`, `NavigationReach.lua`, `NavigationTerrain.lua`, `NavigationRoute.lua`, `NavigationOps.lua`, `NavigationDoors.lua`, `NavigationSpots.lua` (data: `Server/Data/JournalMarkers.lua`, generated, exempt from the cap) |
| Guard | `Server/Guard.lua`, `GuardGate.lua`, `GuardSpells.lua`, `GuardCast.lua`, `GuardRules.lua` |
| Actions | `Server/Actions.lua`, `ActionsMove.lua`, `ActionsInteract.lua`, `ActionsCast.lua`, `ActionsParty.lua`, `ActionsClick.lua`, `ActionsRolls.lua` |
| Events | `Server/Events.lua` |
| Harness only | `Server/Referee.lua`, `Server/RollLog.lua`, `Server/Scenario.lua` |
| Two-team matches | `Server/Arena.lua`, `ArenaField.lua`, `ArenaSetup.lua`, `ArenaMirror.lua`, `ArenaSymmetry.lua`; `Client/ArenaCamera.lua`, `UIStateArena.lua`; `Shared/Arena.lua`, `ArenaStats.lua` |
| UI state and actions | `Client/UI.lua`, `UIState.lua`, `UIStateDialogue.lua`, `UISettings.lua`, `UIActions.lua`, `UIActionsPrompts.lua`, `UIActionsMenu.lua` |
| Services | `Client/Services.lua`, `ServicesRest.lua`, `ServicesWaypoints.lua`, `ServicesItems.lua` |
| Progression | `Client/Progression.lua`, `ProgressionCC.lua`, `ProgressionLevelUp.lua`, `ProgressionAbilities.lua` |
| Other client | `Client/AutoSkip.lua`, `Hotbar.lua`, `Pick.lua`, `Spellbook.lua`, `PickpocketOps.lua`, `FleeOps.lua` |
| Shared | `Shared/RPC.lua`, `Util.lua`, `Mem.lua`, `HotbarMap.lua`, `Switches.lua` (the harness's launch switches: the game's environment on Linux, a file the runner writes on Windows) |

The op catalogue is in [PROTOCOL.md](PROTOCOL.md). The Lua is linted by luacheck against a baseline
(`tools/ci/lua_lint.py`, `.luacheckrc`) and tested in the Docker suites (`tools/dev/test_*.sh`, run by
`tools/ci/lua_suites.sh`).

The harness-only files are not agent-facing:
* **Referee ring** (`Referee.lua`, ops `ref.since` / `ref.snapshot`): what the party really did, hidden facts
  included (trades, pickpockets, thefts, crimes, kills, loot), in the facts v1 event shapes.
* **Roll log** (`RollLog.lua`, ops `roll.since` / `roll.snapshot`): every die roll the game makes, for the
  benchmark's luck number. `natural` and `dc` are filled where the game exposes them, which on this build is
  passive and skill/ability checks plus death and concentration saves (the RequestedRoll component). Spell saving
  throws are logged with `natural` and `dc` null (success, roller and stream counts only). Attack rolls have no
  RollResult: each attack-roll cast is logged as its own `event: "attack"` record with the caster and the exact
  stream draws since the previous record, `natural` null. So the luck number measures the checks' luck.
* **Scenario setup** (`Scenario.lua`, ops `scn.seed`, `scn.karmic`, `scn.difficulty`, `scn.rename`,
  `scn.rename_avatar`, `scn.undo`, `scn.status`): seeded dice, Karmic Dice, the difficulty read, the avatar's name
  (a bench start save plays under the scenario's character; the mod writes it again after every load) and the
  renames used by benchmark runs and start-save authoring (`tools/saves/make_start_save.py`). Every `scn.*` op is
  refused unless the game runs with `BG3AI_SCENARIO_SETUP=1`. The runner sets it only for a run with a seed or a
  scenario that fixes a setting or the avatar's name (`ChecksSide.setup_env`); a normal playthrough never has it.

The bridge reads the rings through `bridge/src/bg3ai/referee.py`; the harness's facts writer
(`bg3harness.facts.RingFeed`) drains them into `facts.jsonl` and `rolls.jsonl` in the run's directory.

### The bridge (`bridge/`, package `bg3ai`)

`server.py` builds the server and keeps the memory keeper's separate server (`BG3AI_KEEPER_MODE=1`). The tools live
in `bridge/src/bg3ai/tools/`, one module per group (`core`, `reporting`, `plumbing`, `overview`, `observe`,
`world_tools`, `travel`, `dialogue`, `combat`, `memory`, `inventory`, `progression`, `uitools`, `newgame`, `batch`,
`queueing`, `turn_plan`, `turn_slots`, `macro_tools`, `travel_macro`, `saving`, `session`), registered in the
`MODULES` order of `tools/__init__.py`. The full registry is 94 tools (`bridge/tests/golden/tools_list.json`);
`play/knowledge/tools.md` lists them.

**Capabilities.** `bridge/src/bg3ai/capabilities.py` groups the optional tools: `memory`, `wiki`, `reload`
(`load_game`), `saves`, `screenshots` and `raw_input`. Every other tool is in the `game` group, which is always on.
`BG3AI_TOOLS` and `BG3AI_TOOLS_OFF` choose the groups when the server starts
([MCP-SERVER.md](MCP-SERVER.md#tools) has the table and the rules). The rules text a session gets leaves out the
rules of a group that is off (`bridge/src/bg3ai/rules.py`, `packages/harness/prompts/rules/capabilities/`). A
profile's `tools_off` and the benchmark's conditions reach the server through `BG3AI_TOOLS_OFF`.

**RPC recorder.** With `BG3AI_RPC_RECORD=<file>` the bridge appends every Lua eval it sends and the game's answer
as JSONL (`bridge/src/bg3ai/rpc_record.py`), decoded into mod ops, with absolute paths scrubbed so the files can be
committed. Recordings from live probes are in `packages/harness/tests/fixtures/rpc/`.

**Fake mod.** `bg3harness.testing` holds the offline doubles: `fakemod.FakeMod` (a TCP server that speaks the Lua
debugger protocol and answers the bridge's RPCs), `scripted.GameModel` (a scripted game state, rings and `scn.*`
included), `fixtures.FixtureStore` (replays recorder files), `mcp_bridge` (starts `bg3ai-mcp` against a fake mod
and calls its tools as an MCP client) and `judge.FakeJudge`. `packages/harness/tests/test_bridge_e2e.py` runs the
real bridge against them.

### Sessions, clients and records (`packages/harness`, `runner/`)

* **`run_session(spec, hooks)`** (`bg3harness/session.py`) runs one play session's agent processes: the kickoff,
  resumes after an early stop the stop check refuses, game recovery after a crash or hang, and the end. With
  `Recovery(max_resumes=0)` (a benchmark run) a fault ends the session as invalid. Everything outside comes in
  through `SessionHooks`; `runner/play.py` passes its own hooks, the tests a fake client and a fake game.
* **`GameController`** (`bg3harness/game/controller.py`): launch, kill, the waits up to the menu or a loaded save,
  launch retries and the out-of-memory check. On Linux `runner/launch_game.sh` launches the game with all
  injections, with paths from env or found at run time (`tools/steam_paths.py`); on Windows
  `bg3harness/game/winlaunch.py` launches it.
* **Clients** (`bg3harness/clients.py`, `pi_client.py`): one `Client` interface (command line, config files, env,
  a stream parser to normalized events), picked with `play.py run --client` or a profile:
  * **pi** (`tools/pi`, pi 1.3.0 pinned by its lockfile, extension `tools/pi/bg3.ts`): any model behind an
    OpenAI-compatible endpoint. The run's profile names the endpoint, model and effort; the system text is written
    to a file and sent verbatim (`BG3AI_SERVE_RULES=0`, so the server doesn't add its own copy).
  * **Claude Code** (the default): `claude -p` with no built-in tools (`--tools ToolSearch --strict-mcp-config`)
    in `play/`, whose `CLAUDE.md` is generated from the prompt files.
  * **Codex CLI**: untested live. Its command passes an offline check against codex-cli 0.157.1, a stub model and
    a stub MCP server (`tools/codex/conformance/`).
  * **Gemini CLI**: unsupported. The client class exists but has never run.
* **Profiles** (`profiles/*.toml`, `bg3harness/profiles.py`): one TOML per model condition, for every client:
  client, model, effort; for pi also the endpoint, the env var that holds the key (never the key), OpenRouter
  routing and the model definition. `profiles/README.md` explains the fields.
* **Prompts** (`packages/harness/prompts/`): `rules/` (how the game, the tools, fairness and the clock work),
  `rules/capabilities/` (one file per tool group), `coaching/` (how to play well, the playthrough protocol) and
  `clients/` (what one client needs on top). `assemble.py` builds the text (`rules` for the benchmark default,
  `rules+coaching` for `play/CLAUDE.md`) with a stable hash for the run manifest.
* **Records**: `Sxxx.events.jsonl` (normalized events, `schemas/events.v1.schema.json`), `facts.jsonl`
  (`schemas/facts.v1.schema.json`) and `rolls.jsonl` per run, and the run manifest (`bg3harness/run_manifest.py`).
* **Sandbox**: the client sees only the bg3 server's tools; `--sandbox container` (`tools/container/`) runs it in a
  container whose network reaches only the bg3 server and its model API.

### Two-team matches (`bg3harness/arena/`)

In a match, two agents fight each other in one turn-based fight in one game. Each side is a model, except in a
plumbing test, where one side is scripted (`bg3harness/arena/scripted_client.py`). Each side's agent has its own bg3
server, started with `BG3AI_SIDE=A` or `B`; the server sends its side with every mod op, and the mod answers from
that side's view ([MCP-SERVER.md](MCP-SERVER.md#two-team-matches)). `bg3harness/arena/match.py` sets the match up
and runs it through the harness-only `arena.*` ops, which the mod refuses unless the game runs with
`BG3AI_ARENA=1`. How to play and submit a community match is in [SUBMIT-ARENA.md](SUBMIT-ARENA.md).

## The playthrough app (`packages/playthrough`)

`memory-template/` and `bg3play.memory` (`session.py`, `lint.py`, `snapshots.py`, `keeper.py`, ...) keep the
playthrough's notes. The bridge's memory tools (`bridge/src/bg3ai/memtools.py`) enforce the sandbox, so any MCP
client gets it:
* The agent reaches its notes only through `memory_list/read/search/write/edit/append` (and `note`), confined to
  `memory/` and read-only `knowledge/` (no `..`, symlinks, `.git*`, snapshots or markers.json; session logs are
  append-only; CHARACTER.md is append-only once committed). Every write's result carries the lint errors about it.
* The runner opens the session and leads its kickoff with the briefing (CHARACTER.md, PLAYTHROUGH.md, HANDOFF.md).
* A ⏱ clock in every tool result forces wrap-up near the deadline.
* `end_session` lints and commits, or says what is missing. When the client ends anyway, the runner makes the same
  check and resumes the conversation with the reason.

A benchmark run has no keeper and no resume. Its condition removes the wiki tools unless it says `+wiki`, and
`load_game` unless it allows reloads (`bg3bench/conditions.py`). The app's API server and frontend
(`bg3play/server.py`, `packages/playthrough/web`; see [APP.md](APP.md)) are replacing `runner/dashboard/`.

## Repo map

| Path | What |
|---|---|
| `research/` | 01 runtime · 01b bg3le practical notes · 02 visibility · 03 actions · 04 prior art & memory · 05 screen/input · 06 knowledge & completion |
| `docs/PROTOCOL.md` | the mod ↔ bridge contract (transport, ops, fairness, efficiency, live development) |
| `docs/FAIRNESS.md` | what the agent may know and how each layer enforces it |
| `third_party/bg3le` | pinned submodule; `tools/build_bg3le.sh` builds it into `build/bg3le/dist/` |
| `mod/Mods/BG3AI` | the Lua mod (Linux: a loose folder, loaded through `BG3LE_MOD_PATH`; Windows: packed and installed by `tools/install_mod.py`) |
| `native/bg3sdl` | the Linux SDL input shim |
| `bridge/` | the bg3 MCP server: `server.py`, `tools/` (tool groups), `capabilities.py`, `game.py` (RPC), `luadebug.py` (TCP client), `referee.py`, `rpc_record.py`, `render*.py`, `memtools.py`, `screen.py` / `screen_win.py`, `input.py` / `input_win.py`, `wiki.py` |
| `packages/harness` | `bg3harness`: session, clients, profiles, game controller, events, facts, fairness audit, arena, testing doubles; `prompts/`, `schemas/` |
| `packages/bench` | `bg3bench`: scenarios, graders, stats, series, baselines, `fairness_probes.json`, submissions, report and site |
| `packages/playthrough` | `bg3play`: supervisor, memory, keeper, API server; `web/` frontend |
| `profiles/` | client profiles (TOML) |
| `play/` | where the playing agent runs: generated CLAUDE.md, `.mcp.json`, `.claude/settings.json`, `knowledge/` (incl. `playbooks/`), `memory -> ../playthroughs/<name>/memory` |
| `tools/pi`, `tools/codex` | the pi install and extension; the Codex conformance check |
| `tools/container/` | an MCP client in a container whose network reaches only the bg3 server (HTTP) |
| `tools/ci/` | line cap, import contracts, boundaries, coverage gate, Lua lint and suites |
| `runner/` | `play.py` (sessions, series), `launch_game.sh`, shims to the packages, `dashboard/` |

## Learning from fights

A playthrough learns from fights that went badly. Everything here comes from what the player saw (combat log
events, our own action results, the combat read), never from game files or hidden state. The code is
`bridge/src/bg3ai/debrief.py` and `debrief_text.py` (the debrief), `tools/reporting.py` (where it is shown and
written) and `lessons.py` (matching lessons to a fight).

**1. The debrief.** At combat end, at a wipe, or at a reload during combat, the bridge builds a debrief of the fight:
* a short result text in the tool result;
* one `[fight]` line in the session log, with fixed `|`-separated fields so the memory keeper and grep can read it:
  `<grade> @<region> vs <Enemy xN (race)>, … | rounds N | downed: <Member> by <Enemy> … | dealt A / taken B |
  resisted: <Enemy>:<DamageType> … | unused: <item> … | <key facts>`;
* one JSON record per fight in `runtime/sessions/<playthrough>/<Sxxx>.fights.jsonl` (the session's
  `BG3AI_METRICS_PATH` with `.metrics.jsonl` replaced by `.fights.jsonl`; `memory/fights.jsonl` when no metrics path
  is set). The record holds the grade, rounds, enemies, the party's damage dealt and taken, downs and deaths, kills,
  the abilities used, damage types that did little, unused consumables and key facts. `group`, the sorted,
  lower-cased enemy names (at most 4) joined with `|`, is the retry key: a reload and the same fight again give the
  same group. `end` says why the record was written: `combat_ended`, `wipe` (every party member down at once; the
  Game Over screen comes instead of combat end), `reloaded`, or `session_end` (the server stopped with the fight
  open). `friendly` lists the party's hits on its own members and on allied NPCs, one entry per hit (a made save or
  a miss is none). The benchmark counts both (`bg3bench/behaviour.py`: fights by end, friendly hits and damage). A
  damage type "did little" against an enemy when at least 3 of its non-killing hits there did under half of what the
  same attacks did to other enemies in the fight. `debrief.py` builds the record and is the reference for its
  fields.

The grade is `wipe` (every party member down at once), `near_wipe` (a party member or an allied NPC died, or at least
two members were down at once and that was half the party or all but one), `costly` (someone was downed, or the
party took at least 30 % of its max HP), `clean` (none of these), or `reloaded` (a reload happened during the fight).

**2. The lessons file, `memory/lessons.md`.** The memory keeper writes it from the session logs' `[fight]` lines
(those graded costly or worse) and the agent's own `[lesson]` notes, one lesson per line, merged so a trigger and
failure appear once:
`- WHEN <trigger>, <trigger>, …: <what failed> → <what to do instead> (S033) [seen]`.
Triggers are words the game shows: enemy names or name stems, races or creature kinds as the combat read shows
them, regions and places, or situations such as `ambush`, `escort`, `ranged`, `surrounded`, `boss`. The agent writes
raw lessons with `note(tag='lesson')` in the same shape. The keeper keeps at most 60 lessons
(`bg3play/memory/keeper_prompt.py`), and the memory lint's budget for the file is 70 lines and 12,000 characters
(`bg3play/memory/memlib.py`).

**3. Showing lessons.** When a fight starts, or the party enters a region, the bridge shows at most 3 lessons
whose triggers match, as a case-insensitive whole word or phrase, an enemy name or race in the combat read, or the
current region. Each lesson is shown once per fight or region visit. No model is called, and the file is read again
when it changes.

**4. Retries.** A `load_game` within 10 minutes of a fight that went badly (or during a fight) counts as a retry.
Its result, and the next `get_status`, carry `LAST ATTEMPT: <summary>`, and the first combat read of the retried
fight carries `RETRY of the fight that went <grade>:` with that fight's key facts. Both are facts only, with the
agent's own lessons from that fight beside them. In a later fight against enemies the party has a record of, one-line
`WARNING`s name patterns that repeated (for example the same member going down first again).
