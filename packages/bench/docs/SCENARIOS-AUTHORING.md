# Writing a benchmark scenario

This page is the checklist for adding a scenario to the benchmark. Read it if you want to write one.
[docs/BENCHMARK.md](../../../docs/BENCHMARK.md) explains how scenarios are scored, and
[docs/RELEASING.md](../../../docs/RELEASING.md) explains how a new scenario gets into a released suite.

A scenario is one JSON file in `packages/bench/scenarios/`: a fixed start (a new game or a start save), a goal read
from the game's state, a time cap and fixed game settings. The schema is
[schema/scenario.v2.schema.json](../schema/scenario.v2.schema.json) and `bg3bench.scenario.validate` checks a file.
Most steps below have their code in `bg3bench.authoring`. The steps marked **(game)** need the game running; the rest
run offline.

## The parts of a scenario file

[scenarios/fight_act1_windmill.json](../scenarios/fight_act1_windmill.json) is a complete example. The fields that
matter most:

| Field | What it holds |
|---|---|
| `name`, `title`, `family` | the id, a readable title, and one of `fight`, `sandbox`, `choice`, `exploration` |
| `task`, `scored_by` | the first two lines the model reads: the task, and how it is scored, in plain words |
| `start` | `kind` `save` or `new_game`; the save folder and its `.lsv` sha1; a `note` with where, objective, party, journal |
| `goal`, `until` or `maximise` | what passes the run: a predicate over game facts, one milestone, or a fact to maximise |
| `caps` | `run_hours` (the time cap) |
| `game_settings` | difficulty, Karmic Dice (always off) and the dice `seed` |
| `timing` | `turn_based` (fights) or `realtime` (exploration and sandbox: the world runs while the model thinks) |
| `profile.character` | the avatar's name, a neutral brief, and `roleplay` |
| `holdout` | `true` keeps the scenario private: it is played, never published |

## Checklist

1. **Pick the family and the goal.** Write the goal in the predicate language of `bg3bench.predicates` (for example
   `{"gold": {"gte": 1000}}`, or `{"combats_won": {"gte": 1, "enemy": "^fezzerk$"}}`), or use `until: <milestone>`.
   `bg3bench.predicates` refuses a goal that a do-nothing agent could pass: give it a part that needs progress, such
   as gold, a level, companions or a won fight.
   For "as much as you can" use `maximise: {"fact": "gold"}` instead of a goal. Such a run has no pass and is scored
   by the gain. Don't dress a maximum up as a high target, or a target as a maximum.

2. **Make the start save (game).** Load a copy of a save at the start moment (a `PROBE-` copy, never the original).
   Use a neutral character name: one capitalised word such as `Tav`, never the name of a model, a client, a person
   or a playthrough. Stand out of combat with no dialogue open. Then, with the game started with
   `BG3AI_SCENARIO_SETUP=1`, run

   ```bash
   uv run --project bridge python tools/saves/make_start_save.py <name> --owner Tav --store <store folder>
   ```

   It checks the difficulty, turns Karmic Dice off, saves as `SCN-<name>` and registers the save (step 3). It puts
   Karmic Dice and the avatar's name back afterwards. The difficulty lives in the save and the mod can only read it,
   so set it in the game's options before you run the tool.

3. **Register it.** `make_start_save.py` does this for you. By hand:

   ```bash
   uv run --project packages/bench python -m bg3bench.authoring register <save folder> <store> <name>
   ```

   It copies the folder (the original is never touched), refuses a non-neutral name or a wrong label, runs the save
   inspector (`tools/saves/inspect.py`) on the copy, and writes `<store>/<name>/registration.json` with the `.lsv`
   sha1 the runner checks. If the inspector finds something personal (a Steam ID, a user path), the copy is kept for
   you to look at and the registration fails. Keep the store outside the repo.

4. **Write the scenario file.** `authoring.draft_scenario(registration, title=..., family=..., where=...,
   objective=..., brief=..., run_hours=..., goal=..., seed=...)` returns a checked scenario, and
   `authoring.write_draft(sc, "packages/bench/scenarios")` writes it. Then add by hand what the draft leaves out:
   - `task` and `scored_by`. The task must name what the goal checks, and `scored_by` says what passes the run and
     that nothing else counts. `tests/test_scenario_set.py` checks both against the goal.
   - `roleplay: "light"`, as in every scenario (the draft writes `"strict"`; the test requires `"light"` outside the
     choice scenes).
   - a brief that names the avatar's race and class as the save has them. Every start save made so far has a
     half-orc paladin, and the test expects a save scenario's brief to start with "A half-orc paladin".

   Pick a `seed` that no other scenario uses. `write_draft` never overwrites a file: a scenario's digest is pinned
   by the release, so a changed scenario gets a new name. The start note holds neutral game facts only, never a
   playthrough's history. The run renames the avatar to `profile.character.name` when it starts, so the name inside
   the save does not matter.

5. **Set the time cap** from one pilot run. For a sandbox target, pick the number so that the strongest model reaches
   it about half the time within the cap.

6. **Record the reference solve (game).** One successful run by a strong model, a human run if no model succeeds, or
   a scripted solve for a trivial scenario. Then `authoring.attach_oracle(<oracle folder>, sc, <trajectory file>,
   kind=..., run_id=..., passed=True, t_pass_s=...)` writes `<oracle folder>/<name>.json` with the trajectory's
   sha256 and the scenario digest. It shows the goal can be reached with the tools and the cap a model gets.

7. **Check the baselines.** A do-nothing agent and a random agent must fail the scenario: each may pass in under 5%
   of at least 5 valid runs. Offline, `tests/test_baseline_validity.py` plays both through the real bridge against a
   fake game. Add the scenario's fake start, a scripted solve and a note on what only a live run can show; the test
   fails until they are there. Live, `authoring.run_baselines` runs both through the matrix runner on a $0 budget.
   That needs the `baseline` client, which the harness does not register by default (see "Running the baselines
   live" below). A scenario that a baseline passes gets a stronger goal, not more runs.

8. **Write the quiz.** `scenarios/quizzes/<name>.json` holds closed-book questions that only prior knowledge of the
   game answers (`bg3bench.contamination`). Models take it with no tools, and the score is reported next to the pass
   rate. Every scenario needs one.

9. **Decide on holdout.** About a fifth of the set is holdout, at least one per family. Holdout scenarios are never
   published, and their saves never go into `saves.json`.

10. **Add it to the set.** `tests/test_scenario_set.py` lists every scenario and its family, so add yours there.
    A new scenario changes the suite's files: it needs a new suite version, its save packaged for download, and the
    start-state fingerprint recorded. [docs/RELEASING.md](../../../docs/RELEASING.md) has the steps.

## Running the baselines live

`bg3bench.baselines.client.BaselineClient` implements the harness's `Client` protocol (`bg3harness/clients.py`) with
the model slugs `baseline:donothing` and `baseline:random:<seed>`. The harness may not import the bench
(import-linter checks it), so the client is registered at run time, in the process that runs the baselines, by
adding it to the harness's `CLIENTS` table with the harness's own `Event` class:

```python
from bg3bench.baselines.client import BaselineClient
from bg3harness import clients

clients.CLIENTS["baseline"] = lambda **kw: BaselineClient(event=clients.Event, **kw)
```

Each agent process runs as `uv run --project packages/bench --extra baselines python -m bg3bench.baselines.<agent>`.
It starts the bg3 server from `play/.mcp.json` and reads its deadline from `BG3AI_SESSION_DEADLINE`.

## Difficulty variants

A Tactician twin is its base scenario with `game_settings.difficulty` set to `"Tactician"`, its own seed,
" (Tactician)" at the end of its title, and the same goal, cap, party, brief and quiz questions as its base. Only the
difficulty differs, so the pair measures it. To make its save, load the base's start save, switch the difficulty to
Tactician in the game's options, and save it as `SCN-<twin name>`. When a run starts, it reads the difficulty back
from the game. A save at another difficulty stops the run (`settings_mismatch`), and one the harness can't read is
recorded as `settings_unverified`. Both make the run invalid.

There are no Honour variants. The game sets Honour when a new game starts, with one save slot and no reloads, and
it can't switch a running game to it. A benchmark start save that every run reloads doesn't fit that.

## A scenario that is not ready

A save start without its save, or with `start.not_ready` set to the reason, is not ready. The matrix gives it no
runs, and `bench plan` and `bench run` list it as "skipped, not ready" with the reason. While the save is missing,
`start.needs_save` says exactly where in the game to make it.
