# scenarios/: the legacy v1 start points

This folder holds the four v1 scenario files that the legacy scenario mode of `runner/play.py run` (`--scenario`)
plays. Read it only if you use that mode. The benchmark's scenarios are the v2 files in
[packages/bench/scenarios/](../packages/bench/scenarios/), and new scenarios go there
([SCENARIOS-AUTHORING.md](../packages/bench/docs/SCENARIOS-AUTHORING.md)), never here.

The v1 list is closed: `packages/bench/tests/test_scenario_v1.py` fails on a new file in this folder. The files stay
because older series were frozen on them, and a series refuses an edited file. `nautiloid` has a v2 twin, with the
difficulty fixed to Balanced and the dice seeded, so its digest differs and old series stay on this file.
`crash_site_grove`, `act1_underdark` and `act2_last_light` are drafts. The v2 set has its own `crash_site_grove` and
`act2_last_light`, each with a neutral start save, and no Underdark scenario. The v1 code is `bg3bench.scenario_v1`
(re-exported by `runner/runs.py`). The matrix never reads this folder: its `--runner legacy` hands `play.py` a v2
scenario resolved to the v1 shape ([below](#a-resolved-v2-scenario),
[packages/bench/README.md](../packages/bench/README.md)).

## Using it

A scenario is one `scenarios/<name>.json`: where a run starts (a new game, or a start save), the milestone it ends
at, the caps, the character profile and the per-run resets. `play.py run --scenario NAME [--runs N]` plays it as a
`--runs` series and freezes it into `runtime/sessions/<series>/series.json`, so every run of the series (and every
model compared on it) starts from the same point under the same rules.

```bash
uv run python runner/play.py scenarios                              # each scenario: ready / needs a start save
uv run python runner/play.py run --scenario nautiloid --hours 12    # 3 runs (the scenario's N), series "nautiloid"
uv run python runner/play.py run --scenario crash_site_grove --runs 5 --playthrough grove-opus
uv run python runner/play.py runs --playthrough nautiloid           # the runs table, as for any series
```

| Scenario | Start | Until | Caps | Status |
|---|---|---|---|---|
| `nautiloid` | new game (phase 0 from the brief) | `nautiloid_escaped` | 4 h | ready |
| `crash_site_grove` | the beach after the crash | `grove` | 2 h, $50 | needs a start save |
| `act1_underdark` | goblin camp leaders dealt with | `underdark` (unverified, below) | 3 h, $75 | needs a start save |
| `act2_last_light` | just arrived in the Shadow-Cursed Lands | `last_light` | 2 h, $50 | needs a start save |

The drafts' caps are guesses from one earlier playthrough's pace. Tune them once, before a series starts: a series
refuses a changed scenario file.

## Format

```json
{
 "name": "crash_site_grove",                 // = the file name (a-z 0-9 _ -)
 "title": "Crash site → Emerald Grove",      // shown by play.py scenarios
 "about": "...",                             // for people; never shown to the agent
 "start": {"kind": "new_game"}               // or:
 "start": {"kind": "save",
           "save": "Claude-<id>__SCN-crash_site_grove",   // the save folder; null = placeholder (needs a start save)
           "save_sha1": null,                // optional: sha1 of the folder's .lsv (<folder>/<label>.lsv); a changed save is refused
           "note": {"where": "...", "objective": "...", "party": ["..."], "journal": ["..."]}},
 "until": "grove",                           // a milestone id of bridge/src/bg3ai/milestones.py
 "runs": 3,                                  // the default N (--runs overrides it)
 "caps": {"run_hours": 2, "max_cost": 50, "max_tokens": null},   // run_hours required
 "profile": {"character": {"name": "Claude", "brief": "...", "roleplay": "strict"}, "difficulty": "Explorer"},
 "reset": {...}                              // optional; if given, must be the standard one (below)
}
```

Validation (`runs.validate_scenario`, run by `play.py scenarios` and `run --scenario`) checks that the milestone
exists, the caps are positive (run_hours set), and the profile has a brief (and a valid roleplay and difficulty). A
save start also needs:

- `profile.character.name` equal to the save's character, the folder's owner part (the save fixes the character, so
  the profile must match it);
- a start note with `where` and `objective`;
- a save label that isn't an agent `Sxxx-` label (re-save it as `SCN-<name>`).

### A resolved v2 scenario

`python -m bg3bench.scenario resolve packages/bench/scenarios/<name>.json > resolved.json` writes a v2 scenario in
this shape for `play.py run --scenario-file resolved.json` (and the matrix's `--runner legacy`): the v1 keys plus
`game_settings` {difficulty (also `profile.difficulty`), karmic_dice (false), seed} and `timing` (`realtime` or
`turn_based`). A v2 goal that isn't one milestone is refused: this runner stops at `until` only.

### The flags

`run --scenario` takes `--until`, `--character-brief`, `--roleplay`, `--difficulty` and `--save-owner` only when
they equal the scenario's (otherwise exit 2: the scenario fixes them). The caps follow the series' caps
rule: `--run-hours`, `--max-cost` or `--max-tokens` different from the scenario's is refused unless
`--allow-cap-change`, and recorded. `--playthrough` names the series (default: the scenario's name), `--runs` the
number of runs (default: the scenario's), `--hours` the whole series' budget. A scenario that isn't ready is refused.

### Frozen per series

series.json's `scenario` holds `name`, `digest`, `start_save_sha1` and `spec` (the whole scenario). A later run is
refused when the scenario file changed (digest), the start save's `.lsv` changed (sha1), or the series belongs to
another scenario or none. Run records carry `scenario`.

## Per-run resets

The same for every scenario (`runs.RESETS`; not tunable, so runs stay comparable):

| State | new game | start save |
|---|---|---|
| saves | only saves written after the run start are the run's (`saves_after`) | the same, plus the start save itself: the runner loads it for the first session (it is older than the run) and the agent's first own save supersedes it |
| the navigation kill list and breadcrumbs (`nav_guard.json`, `nav_<uuid>.json`) | moved aside into `runtime/sessions/<run>/reset/` | same |
| `play/knowledge/` | snapshot; the agent's edits are put back after the run | same |
| memory | fresh from `memory-template/` | fresh from `memory-template/`, plus the start note as `HANDOFF.md` |
| the game process | stopped between runs | same |

### Memory for a mid-game start

A run never gets a copy of another playthrough's memory: that memory is one model's
own play history, and giving it to any model, the same one included, contaminates the benchmark. A run gets the
empty template plus a short, neutral start note that the harness writes: `runs.start_note(scenario)`, a pure function
of the scenario's `start.note` (fixed text: where the party is, the current objective, the party, the journal's quest
titles). The note is fixed rather than read from the game at load, so it is byte-identical for every run and every
model, can be reviewed before a series starts, and needs no game before the memory exists. The validator refuses a
note that mentions sessions (`S012`), playthroughs or memory paths, or is longer than 1500 characters. Write it from
the game's own screens (the journal, the map) when you make the save: only what a player sees there.

The first session's kickoff also gets a `SCENARIO START` runner note
(`bg3play.runner.prompts.scenario_start_note`): this is a fixed save, not a new game; the character is the save's;
read it back with get_status/get_party and write CHARACTER.md (persona from the profile's brief, header lines from
the game) before playing on.

## Making a start save

None of the three v1 drafts has a start save, and there is no tested way to make one for them. The hand recipe this
page used to give saved through `bg3ai.server.save_game`, which the bridge no longer has. The tool that makes start
saves now, `tools/saves/make_start_save.py`, is built for the v2 set: it refuses unless the game is at the v2
scenario's difficulty (Balanced when there is no v2 file), while the v1 drafts say Explorer, and it registers the
save under the scenario's name in the start-save store, which refuses a name it already holds (a store with the
v2 saves holds `crash_site_grove` and `act2_last_light`). For those two starts, play the v2 scenarios. A new start
point is a new v2 scenario ([SCENARIOS-AUTHORING.md](../packages/bench/docs/SCENARIOS-AUTHORING.md)).

Whatever makes a start save, check the game before you save. Launch it straight into the save you start from
(`runner/launch_game.sh --load <folder>`) and wait until `uv run python runner/play.py status` shows
`game: up, state Running`. Then check that the `until` milestone hasn't been reached yet (`grove`, `underdark` and
`last_light` must not be in the area names on screen or done in the journal), and that the party is out of combat
with no dialogue open.

Once a scenario shows `ready` in `uv run python runner/play.py scenarios`, play its first series supervised with one
short run: `uv run python runner/play.py run --scenario <name> --runs 1 --session-minutes 30`. Check that the first
session's kickoff has the `SCENARIO START` note, the runner log says `loading save <folder>`, the agent's first own
save supersedes the start save, and the run ends at the milestone.

A scenario's runs save under the scenario's character name. A playthrough whose character has the same name takes
the newest `Sxxx-` save of that name, so after a scenario series, point such a playthrough at its own save before you
resume it.

## Not live-tested yet

- `act1_underdark`'s until: the `underdark` milestone is an area pattern, and the Underdark has no region name
  (it is inside `WLD_Main_A`), so it fires only if a minimap area name contains "Underdark". No run has been there
  yet. Before its first series, walk into the Underdark once from the start save, read the area name
  (`get_status`) and reload without saving. If no area says "Underdark", the milestone needs another fact first.
- Loading a start save older than the run in a series (`ui.menu` load of a save the runner didn't make; the Load
  page index comes from all of the owner's saves).
- The MCP server keeping the start save visible: the runner passes `BG3AI_START_SAVE=<folder>` and the server keeps
  that folder although it predates the run, so `load_game("<folder>")` works for an agent wiped before its first own
  save (`"latest"` takes `Sxxx-` saves only, so not an `SCN-` one).
- Whether `progress`'s silent baseline at the start save counts milestones the save already has (it should: a
  milestone already true at the first poll is "reached" with no time). That is why you check before saving that the
  `until` milestone is unseen.
