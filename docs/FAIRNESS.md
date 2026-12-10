# Fairness: the agent only knows what a player could know

This page states the fairness rule every agent plays under, and how the mod, the bridge and the runner enforce it.
Read it before you change what the agent sees or can do. For how the pieces fit together, see
[ARCHITECTURE.md](ARCHITECTURE.md); for the tools themselves, [MCP-SERVER.md](MCP-SERVER.md).

**Rule.** Everything the playing agent receives is something a human player could see on screen at that
moment, or remember having seen. General Baldur's Gate 3 knowledge (the model's own, or bg3.wiki
through a tool) is allowed, the way a player who read the wiki has it, and is tagged `[wiki]` in memory.

## Enforcement, layer by layer

| # | Layer | What it stops |
|---|---|---|
| 1 | **Perception gate** (`mod/.../Server/Visibility.lua`). The mod reports an entity only if a party member perceives it: the engine's `Osi.CanSee` (field of view, range, light, occlusion), or line of sight within that member's sight range (the free camera). | Enemies behind walls, out of range, or in darkness without darkvision |
| 2 | **Hidden things stay hidden** (same file). Off-stage and script-invisible entities are dropped. Invisible enemies show only when revealed (See Invisibility, Truesight, Faerie Fire). Sneaking enemies show only once the engine's sight sees them. Undiscovered traps are never flagged, so trapped chests and doors look like ordinary objects. Secret doors stay hidden until they can be interacted with. Scenery isn't listed. | Ambushes, stealthed or invisible creatures, traps and secret passages |
| 3 | **Only what the UI shows** (`State.lua`). Each output is built fresh from an allowlist of fields the game's UI shows: tooltip, Examine panel, turn-order bar, party panel, journal. Names come from `GetDisplayName`, so disguises and "Hooded Figure" stay as they are. Only statuses the portrait or Examine panel shows are listed. The game's Custom Mode HUD toggles (hide NPC HP, hide DCs, ...) are honoured. | True identities, technical or story statuses, internal template names, secret DCs, lock DCs outside the roll screen |
| 4 | **Containers and the journal.** Container contents only while the loot window is open (or remembered from it). Only journal entries the journal shows. | Peeking into chests, reading quest flags or future quest steps |
| 5 | **Fair events** (`Events.lua`). The combat log, toasts and journal updates, with actors nobody saw shown anonymously. A failed perception check never reveals what it was for. | Learning about hidden things from side-channel events |
| 6 | **Opaque ids** (`bridge/src/bg3ai/render.py`). GUIDs are replaced by session-local handles (`e12`), and any GUID in free text is scrubbed. | Using GUIDs and template names as identity hints |
| 7 | **Sandbox, enforced by the MCP server** (`bridge/src/bg3ai/memtools.py`). Every client runs with no built-in tools, so the agent's only tools are the bg3 server's (`bg3harness/clients.py`): Claude Code runs as `claude -p --tools ToolSearch --strict-mcp-config`; pi has no built-ins, only the bg3 tools through `tools/pi/bg3.ts`; Codex runs with its shell, file, web and agent features disabled; Gemini (unsupported) has its built-in tools excluded. The memory tools read and write only `memory/`, and read only `knowledge/` (shared by every playthrough). They refuse `..`, absolute paths, symlinks, hidden and git files (`.git`, `.gitattributes`), `snapshots/` and `markers.json`. So the agent has no shell, no web, and no access to game files, saves, logs, the debug port or this repo's source. `play/.claude/settings.json` denies the built-ins again (defence in depth, no hooks). For a client in a container, `tools/container/` gives it a network that reaches only the server and, through an egress proxy, its own model API. | Bypassing layers 1–6 through the eval port, game data files or story files |
| 8 | **Fair actions** (`Guard.lua` and `GuardGate.lua`, `GuardSpells.lua`, `GuardCast.lua`). An action's targets must be perceivable. Cheat calls (teleport, add gold, unlock, apply status, set flags, ...) are blocked. Spells use the engine's checked path, so their costs apply. | Acting on hidden things, and doing anything a player can't |
| 9 | **Harness-only data stays out of the tools** (`Server/Referee.lua`, `Server/RollLog.lua`, `Server/Scenario.lua`, `Server/Arena.lua`). The referee ring and the roll log record hidden facts for the graders. The scenario setup changes dice and names, and the match setup runs a two-team match. Referee, roll log and scenario setup never call `RPC.push`, so nothing from them reaches the event stream. Only the harness calls their ops (`ref.*`, `roll.*`, `scn.*`, `arena.*`), through `bridge/src/bg3ai/referee.py`, `bg3harness/game_settings.py` and `bg3harness/arena/match.py`; the mod refuses the scenario and match ops from a server that plays one side of a match. `facts.jsonl` and `rolls.jsonl` are written to the run's directory, outside `memory/` and `knowledge/`. `bridge/tests/test_referee.py` fails if any bridge module under `bridge/src/bg3ai/` (the `tools/` subpackage included) names one of these ops or imports the reader, or if a registered tool is named for them. | The agent learning hidden outcomes, other rolls or the setup from the benchmark's own records |
| 10 | **Setup switches** (`Scenario.lua`, `Arena.lua`). Every `scn.*` op is refused unless the game process was started with `BG3AI_SCENARIO_SETUP=1`, and every `arena.*` op unless it was started with `BG3AI_ARENA=1`. (On Windows, bg3se gives the mod no environment, so the runner writes the launch's switches to `BG3AI/switches.json` in the Script Extender folder before every launch; `Shared/Switches.lua` reads them, and no file means every switch is off.) The runner puts them in the game's env only for a benchmark run that needs them (`ChecksSide.setup_env` in `bg3harness/runner/checks_side.py`): the scenario switch for a seeded run or a scenario that fixes the difficulty, Karmic Dice or the avatar's name, the arena switch for a two-team match. `tools/saves/make_start_save.py` needs the scenario switch too. A normal playthrough never has either. | Setup ops running in a game that isn't a benchmark run or a start-save session |
| 11 | **Capabilities** (`bridge/src/bg3ai/capabilities.py`). `BG3AI_TOOLS` and `BG3AI_TOOLS_OFF` remove whole tool groups (memory, wiki, reload, saves, screenshots, raw_input) or single tools when the server starts, before any client lists them, and the rules text leaves out the rules of a group that is off. An unknown name stops the server. | A condition's switched-off tool (the wiki in a closed-book run, `load_game` with no reloads) being callable anyway |

Screenshots (`screenshot`, `zoom`) are fair by construction: they are the rendered frame.

## Auditing

* **Per-session audit** (`packages/harness/src/bg3harness/fairness.py`; a section of every `Sxxx.triage.md`). It
  scans every game-tool result the agent got, and the runner's prompts (the `.log`'s `[prompt]` lines). It flags
  as LEAK: raw GUIDs, DCs outside the roll screen and the pickpocket window, passive-roll subjects, story-flag and
  template names, engine status ids, waypoint and level ids, side-channel flags (`unseen_combatants`, `geo_gen`),
  puzzle or lock verdicts from story data, an unseen target's fate, and unlocalised engine text. It flags as CHECK:
  hidden-state words on entity lines. Memory, wiki and screenshot results are skipped. The audit is lexical: paths,
  maps and refusals built from hidden data pass it. `uv run python -m bg3harness.fairness runtime/sessions/<run>/Sxxx`
  prints it alone.
* **Where the game itself shows a DC** (checked in the game's XAML, Game.pak and the Patch 8 overrides). The roll
  screen shows it (`Library/DiceAnimation.xaml`: `Roll.DifficultyCheck`, hidden when `Roll.ShowDC` is false, which
  is how `DIALOGUE_DC_HIDE` reaches it; lockpick, disarm and dialogue checks all use this screen). The pickpocket
  window shows it (`Pages/Pickpocket.xaml`/`_c`: the selected item's `Roll.DifficultyCheck` under "Target", always
  shown, with the chance as a coloured pie). Nothing else does: not dialogue options before the roll, not locks or
  traps. So `pickpocket` prints "60% DC9", `lockpick`, `disarm` and `roll_check` print the roll screen's DC, and no
  other tool prints a DC.
* **Per-tool probe table** (`packages/bench/fairness_probes.json`, loaded and checked by
  `bg3bench/fairness_probes.py`). Every tool of the bg3 server has probes (call it with a start save's hidden fact,
  and expect the fact absent from the result, or a refusal) or a written exemption. The table is checked offline;
  the live half that runs the probes on a start save is not written yet.
* `dev.fairness_probe` (a mod op, never a tool) returns, for the current area, how many candidates each rule
  filtered. It returns counts only, never names.
* The fairness audit of 2026-10-10 is `research/fairness-audit-2026-10-10.md`.
* With the memory tools on, the agent is told to log `[note] fairness leak: …` if a tool ever shows it something a
  player couldn't see. The runner surfaces these notes.

## Known judgment calls

* **Place names.** Places are named as the map names them: get_map lists regions ("Shadow-Cursed Lands") and
  waypoint names ("Last Light Inn"), level_changed carries the region, and fast_travel and travel_to take those
  names. Level ids (WLD_Main_A) and waypoint ids (WAYP_CHA_Top) stay internal.
* **Perceived by any party member.** This is slightly *stricter* than a human with a free camera, who can pan to
  non-hidden NPCs far away. The screenshot tool covers that gap fairly.
* **Examine-panel data.** HP, AC, ability scores and resistances are exported for visible creatures, because the
  game shows them to every player through Examine.
* **Operator text.** The text the agent reads from us (the prompt files in `packages/harness/prompts/`,
  `knowledge/harness-news.md`, `tools.md`, tool descriptions) describes tool behaviour only: never a place, route,
  puzzle, item or encounter from a playthrough, and its examples are made up. `bridge/tests/test_tool_docs.py`
  guards the names that leaked once, and `packages/harness/prompts/tests/test_prompts.py` lints the prompt files for
  session anecdotes. Game facts learned in a run go to `research/` or `docs/`.
* **The Faith-Leap Trial.** Its floor mosaic is only what the screen shows: the agent reads it with screenshot and
  zoom. get_layout draws no picture of it. Navigation never answers from the hidden walkway layer: route,
  path_preview, WAYS, walk_toward and travel_to read it as no floor, the same as the chasm beside it. A move_to or
  jump the agent aims there itself is neither refused nor proven safe: a misstep has its in-game consequence.
* **Navigation knows only ground the party has seen or walked** (`Navigation.lua` `N.known`). That is the 4 m
  breadcrumb cell a member stood in, or a point a member sees now, remembered for the session once seen.
  * "Sees now" is what the screen shows: the point is within 16 m of the leader (the member the camera follows;
    `V.CAMERA_M`) or within a member's own Sight stat, and a clear eye ray from a member reaches it. So no ground
    behind a wall or under a floor. The Sight stat stays the range for characters and items. 16 m is what the
    default zoomed-out camera shows at 16:9, measured live (31.1 m ahead, 5.3 m behind, 13.5 m to each side; mean
    15.9 m).
  * Ground below a member's own floor also counts when the camera above would show it past a ledge: the eye ray
    stops on that floor short of its drop edge, and a ray over the edge reaches the spot. The ray must hit floor
    (not a wall or parapet face) within 5 m of the member, the edge must lie within 3 m past that hit, the spot
    must be at most 15 m below the member's feet, and the look over the edge (from 1 m above it) must be no steeper
    than 41 degrees down (the camera's pitch measured at 16:9, 40.7 degrees). So the dead ground at the foot of a
    face stays unseen. A floor that goes on (a storey over a room) is no edge (`VisibilityObjects.lua` `overEdge`).
    Rays that can't answer count as not seen.
  * A goal off that ground gets its straight distance and direction only. Walks and move_to/jump_to targets end on
    known ground, and WAYS, jump solvers, LOWER GROUND, get_layout cells (`?`), hazards on a route and
    teleport-landing floors are limited to it. route prints no floor heights (they came through solid floors).
  * This is stricter than a human in one way: a spot seen from afar and not asked about then is not remembered.
* **The walkthrough checklist.** `knowledge/walkthrough.md` lists timers, deadlines, points of no return,
  game-over traps and irreversible choices, without their solutions. Puzzle and encounter answers are not in
  play/knowledge: the agent looks them up with `wiki_page`, tagged `[wiki]`.
* **No oath guard.** A paladin's blow that breaks the oath is the agent's choice, and the game's consequence
  follows, as for a player.

To propose a new judgment call, see [CONTRIBUTING.md](../CONTRIBUTING.md).
