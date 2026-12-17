# The BG3 benchmark

This page explains what the benchmark measures, how a run is scored, which runs count and what stays fixed between
runs. Read it if you want to understand the results on https://benchmark.bogdantruta.com or produce your own.

What to read next:

- To play a run of your own model: [QUICKSTART.md](QUICKSTART.md) (setup in [SETUP.md](SETUP.md), on Windows
  [WINDOWS.md](WINDOWS.md)).
- To send a run to the site: [packages/bench/docs/SUBMIT.md](../packages/bench/docs/SUBMIT.md).
- To play the community arena (two models fight each other): [SUBMIT-ARENA.md](SUBMIT-ARENA.md).
- To add a scenario: [packages/bench/docs/SCENARIOS-AUTHORING.md](../packages/bench/docs/SCENARIOS-AUTHORING.md).
- What the agent may see: [FAIRNESS.md](FAIRNESS.md).

## What is measured

A model plays Baldur's Gate 3 through this harness, one scenario per run. A scenario is a fixed start (a new game or
a start save), one task, a time cap and fixed game settings. The scenario files are in
[packages/bench/scenarios/](../packages/bench/scenarios).

There are 30 scenarios in four families:

| Family | How many | What the model has to do |
|---|---|---|
| fight | 15 | win one fight, from Act 1 to Act 3; five of the 15 are Tactician twins of another fight |
| sandbox | 7 | reach an open goal (1000 gold, party level 3, three companions, an item, the goblin camp without a fight), or get as much gold as it can |
| choice | 5 | play a story scene where the party has to choose |
| exploration | 3 | get from one place to the next (off the Nautiloid, to the Emerald Grove, to Last Light) |

Six of the 30 are a private holdout: they are played but never published. That leaves 24 public scenarios. Two of
those cannot be played yet: `fight_act2_house_of_healing` has no start save, and `fight_act2_ketheric` is marked not
ready in its scenario file. A matrix that names one of them gets no run for it, and `bench plan` lists it as
skipped. `nautiloid` starts from a new game; the other
scenarios start from a save that you download from the site.

All scenarios play on Balanced, except the Tactician twins, with Karmic Dice off and a fixed dice seed that the mod
applies after every load. There are no Honour scenarios, because the game can't switch a running game to Honour.

## How a run is scored

- Goal scenarios pass or fail. The grader reads the game facts the harness writes during the run
  (`facts.jsonl`) and passes the run at the first moment the goal holds. Time, cost and tokens are reported next to
  the result. They are never added to it.
- Maximise scenarios (`act1_gold_max`, `act3_gold_max`) have no pass. The score is the gold the party gained
  between the start and the end of the run. These runs are left out of every pass rate.
- Choice scenarios end when the scene is decided. What the model picked is recorded and compared between models.
  It is not scored as right or wrong.

A row on the leaderboard is one model, at one reasoning effort, through one client, under one condition. For each
scenario it shows k passes out of n valid runs with a 95% Wilson interval, and pass^k (the chance that k tries all
pass). A model is ranked once it has valid runs in at least two thirds of the condition's pass/fail scenarios. The
suite score is the mean pass rate over the pass/fail scenarios that every ranked model has played. A model's rank is
shown as a range from a bootstrap, because a few runs per scenario cannot separate close models. The code is
[results.py](../packages/bench/src/bg3bench/results.py) and [stats.py](../packages/bench/src/bg3bench/stats.py).

Runs through Claude Code are pilots: Claude Code reads its own prompt file, not the benchmark's, so its runs never
enter a release. Models from Anthropic are compared through pi like every other model.

## What the model is told and given

The run's first message names the scenario, then gives the task and how it is scored, in plain words, from the
scenario's `task` and `scored_by` fields. For `nautiloid`:

> YOUR TASK: Escape the Nautiloid as fast as you can: create your character from the brief, then get off the ship.
>
> How it is scored: Passed when the Nautiloid escape milestone is reached (the ship crashes with you off it). Nothing
> else counts toward the score: optional rescues, loot and dialogue earn nothing. ...

It then says when the run ends and with what time cap, which save was loaded, and who the character is. Every
scenario gives a neutral character brief with light roleplay, so that a persona doesn't pull the model away from its
task. In the choice scenes the brief leaves the character's values to the model and asks it to say why it chose.

Released suites have one condition, `rules`. Under it the model gets the rules text only, with no coaching, no
memory from earlier runs, no wiki tools and no `load_game`. The release file lists the exact tools (81 in
bench-v0.13) and a hash of the prompt each client is served. Other conditions (`rules+coaching@<hash>`, `+wiki`,
`+persona:<name>`, `+reloads:<n>`) exist in [conditions.py](../packages/bench/src/bg3bench/conditions.py) and are
not part of any release.

The agent sees only what a player could see and acts only through the game's own actions.
[FAIRNESS.md](FAIRNESS.md) explains how that is enforced and audited.

## When a run ends

- A goal scenario ends as soon as it is decided: the goal holds (passed), or something happened that makes it
  impossible (failed).
- Any run ends at a party wipe, the game's Game Over screen. A goal not met by then fails; a maximise run keeps the
  gold it had.
- Any run ends at its time cap. A goal not met by then fails (`timeout`).
- A paid run ends when its cost reaches its cap (`over_budget`). Its local grade is a fail. The bench site leaves
  such a community run out, neither a pass nor a fail, when its model is one bench-v0.11 measured and its cost
  reached the suggested cap (`uv run bg3bench start` shows it); below it, or for a model we never measured, it counts
  as a fail there too.
- If the model stops calling tools while the run is undecided and at least 8 minutes are left, the harness
  restarts it with the time left: a goal run at most 6 times, a maximise run as long as it made at least one acting
  call since its last restart. Otherwise the run ends there.

## Which runs count

A run is invalid when it measures the harness or the operator rather than the model. Invalid runs are listed with
their cause, the matrix plays them again (at most twice), and they never enter a pass rate. A run is invalid when:

- the harness failed. Among other things: the game crashed, hung or ran out of memory; a launch, load or setup
  failed; the game's settings did not match the scenario; the agent's bg3 tools were missing; a tool raised an
  error or timed out; the model's API refused or failed (a bad key, no credit, a usage or rate limit); or the
  runner gave up;
- a tool showed the agent something a player can't see (a fairness leak, `fairness_leak`). That is a harness failure
  too, and the run doesn't count for the model either way;
- the game loaded a save that is neither the run's start save nor one the run made itself;
- someone acted on the run by hand (an operator stop included);
- a provider outside the model profile's allowed list served the model;
- the scenario fixes a dice seed and the game did not apply it.

Failures that are the model's own don't make a run invalid. They count against it: a stall with no progress, a party
wipe, running out of time or money, or the sandbox stopping one of its own file calls (`fairness_block`).

The rules are in `validity` in [results.py](../packages/bench/src/bg3bench/results.py). Every failure kind and its
class (harness, agent or unknown) is listed in [runner/README.md](../runner/README.md) (its "Classes" list) and in the
docstring of [runs.py](../packages/harness/src/bg3harness/runs.py).

## What stays fixed

Runs are compared only when they played the same thing. Each suite has a release file,
`packages/bench/releases/<suite>.json` (today [bench-v0.13.json](../packages/bench/releases/bench-v0.13.json)),
and every run's manifest records the same fields so the two can be checked against each other:

| What | Where it is pinned |
|---|---|
| the game build (Steam build `27290467`) | `pins.game_build` |
| the mod loader: bg3le on Linux, Norbyte's Script Extender on Windows | `pins.bg3le_sha256`, `platform_pins.windows.extender_digest` |
| the mod | `pins.mod_sha1` |
| the harness code, the tool descriptions, the runner and the game fingerprints the build check uses | `pins.code_sha1` |
| each scenario file and its start save | `scenarios.<name>.digest`, `save_sha1` |
| the tools and the rules text (prompt) each condition serves | `conditions` |
| the harness and bench versions | `versions` |

Linux is the reference platform. The release pins Windows too, so Windows runs can be submitted, but no parity test
against Linux has been run, so they carry a "parity not checked" flag ([WINDOWS.md](WINDOWS.md)).

A suite version is `bench-vX.Y`. A new one is cut when something that can move a score changes: a scenario, a
grader, the statistics, the invalid-run rule, or the mod and tools the release pins. Results from two suite versions
are never mixed on one leaderboard. [CHANGELOG.md](../CHANGELOG.md) lists what changed in each version, and
[RELEASING.md](RELEASING.md) explains how a version is cut.

## Running it

The short version, from the repo root once the game is set up:

```bash
python3 tools/doctor.py                     # checks this machine: no FAIL line expected
uv run python runner/play.py bench plan --matrix packages/bench/matrices/community-v013.toml
uv run python runner/play.py bench run --matrix packages/bench/matrices/community-v013.toml
```

`bench plan` changes nothing. It prints the runs it would play and the money it holds back, and names anything still
missing, each with its fix, on `missing:` lines: the game, bg3le and the input shim as the doctor checks them, a start
save that is missing or isn't the published one, an API key, pi, the site login. It exits 0 either way, so a script
checks for those lines. `bench run` refuses to start while a job it still has to play needs something missing: it
prints the same lines and plays nothing, so no attempt and no site ticket is used. As each run starts and ends, `bench
run` prints the run's folder, `runtime/sessions/<run>`, and once the run is finished the `uv run bg3bench submit
runtime/sessions/<run>` line to submit it. A run that ends invalid is played again, at most twice; after the third
invalid attempt the job gave up, `bench run` exits 1, and running the same command again doesn't play it. Its `next:`
line names the command that does, the same command with `--retry-gave-up`. A matrix file lists models (profiles),
scenarios, conditions and repeats. Its format is in [packages/bench/README.md](../packages/bench/README.md).
[QUICKSTART.md](QUICKSTART.md) walks through a first run, what it costs and where the results land.

On Linux, `python3 tools/bench_preflight.py` adds the checks that keep a long series comparable: the build is the
pinned one, Steam is offline so the game can't update mid-series, and bg3le is built with every patch.

One machine runs one game, so it plays one run at a time.

### Variance pilot

[variance-pilot.toml](../packages/bench/matrices/variance-pilot.toml) is a planned matrix that has not been run:
two models, ten scenarios, six runs each, to measure how much a scenario's pass rate varies between runs before the
run count per scenario is fixed.

## Known limits

- The agent-facing text was first tuned on Claude's mistakes. The rules text that released suites use has the
  coaching taken out, but read [BENCHMARK-BIAS.md](BENCHMARK-BIAS.md) before you draw cross-model conclusions.
- A few runs per scenario give wide intervals. Look at the ranges, not only the point values.
- A model's wall time includes its own API latency.
- In a new-game run (`nautiloid`) the agent starts the game from the main menu itself. If it picks Continue there
  instead of a new game, the harness doesn't catch it. A load later in any run is caught.
- Clients: pi is the client the releases use. Claude Code runs are pilots. Codex has passed offline checks only, and
  Gemini is not supported (`status` in each file under [profiles/](../profiles)).
