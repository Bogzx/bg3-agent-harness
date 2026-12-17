# bg3bench: the BG3 benchmark package

This package holds the benchmark: the scenarios, the graders, the matrix runner that plays them, the statistics,
the `bg3bench` command a submitter uses, and the local benchmark panel. It drives runs through the harness
(`bg3harness`) and grades what the harness writes. It never imports the playthrough app, and the harness never
imports it.

Where to start:

- What the benchmark measures and how it scores: [docs/BENCHMARK.md](../../docs/BENCHMARK.md).
- Playing your first run: [docs/QUICKSTART.md](../../docs/QUICKSTART.md).
- Submitting a run to the site: [docs/SUBMIT.md](docs/SUBMIT.md).
- The community arena: [docs/SUBMIT-ARENA.md](../../docs/SUBMIT-ARENA.md).
- Adding a scenario: [docs/SCENARIOS-AUTHORING.md](docs/SCENARIOS-AUTHORING.md).

The version is in `pyproject.toml`. A suite version `bench-vX.Y` belongs to bg3bench `X.Y.*`, and `suite.json` pins
the files each suite version was made of ([docs/RELEASING.md](../../docs/RELEASING.md)). The current suite is
bench-v0.13; its release file is [releases/bench-v0.13.json](releases/bench-v0.13.json).

## Playing a matrix

A matrix is a TOML file that lists models (profile files), scenarios, conditions and repeats. From the repo root:

```bash
uv run python runner/play.py bench plan --matrix packages/bench/matrices/community-v013.toml    # dry run
uv run python runner/play.py bench run --matrix packages/bench/matrices/community-v013.toml     # play it
uv run python runner/play.py bench status --matrix packages/bench/matrices/community-v013.toml  # where it is
```

`plan` writes nothing. It prints the jobs, the money each paid run holds back, the budget left, any scenario it skips
and why, and what this machine still lacks (the start save, an API key, pi, the site login), each with its fix. `run`
refuses with all of those fixes at once. `resume` continues a matrix that already has a queue. `runtime/STOP` or
Ctrl-C ends the run playing now (it is recorded invalid) and starts no new one.

`matrices/community-v013.toml` is an example: one bench-v0.13 run you can submit, DeepSeek V4.1 Flash through pi on
`fight_act1_windmill`. Its comments list what it needs. To benchmark another model, copy it and change `models` and
`max_cost` ([docs/SUBMIT.md](docs/SUBMIT.md#the-model-you-benchmark)). `matrices/try-claude-code.toml` is one run for a
Claude Code login; Claude Code runs are pilots, so they can't be submitted. The other files in `matrices/` are the
matrices we played for past releases, kept as a record.

A matrix file looks like this. The full format is in the docstring of `src/bg3bench/matrix_cli.py`.

```toml
name = "my-matrix"                        # runtime/matrix/<name>/ holds the queue; the name starts each run's id
models = ["profiles/deepseek-flash.toml"] # client profiles: client, model, effort
scenarios = ["fight_act1_windmill"]       # packages/bench/scenarios/<name>.json
conditions = ["rules"]
repeats = 1
allow_gaps = false                        # true: allow a condition the client can't play exactly (a pilot)
allow_unverified = false                  # true: allow a profile that has never played live

[budget]
max_cost = { fight_act1_windmill = 1.4 }  # USD per run: the reserve and the paid run's cap ("none": what the
                                          # budget has left as the run starts)
```

Every matrix needs a budget file, `runtime/budget.json`, for example `{"cap": 3.0, "spent": 0}`. A run starts only
if its `max_cost` fits in what is left. A subscription client such as Claude Code is never charged, so a cap of 0
runs it. An invalid run is played again, at most twice.

## What is here

| Path | What |
|---|---|
| `scenarios/*.json`, `scenarios/quizzes/` | the scenario files (v2) and a closed-book quiz per scenario |
| `schema/` | JSON Schemas: scenario, goal, run manifest, run result, release results, roll log, human results |
| `releases/` | one file per released suite (what a submitted run is checked against); `releases/arena/` for arenas |
| `suite.json`, `saves.json` | the file digests of each suite version; the start saves and their zips |
| `matrices/`, `arenas/` | matrix files; arena definitions |
| `src/bg3bench/scenario.py`, `predicates.py`, `graders.py`, `facts.py` | load and check scenarios; grade a run's `facts.jsonl` |
| `methods.py`, `choices.py`, `luck.py`, `behaviour.py` | how a goal was reached, the choices a run made, its dice luck, its play style: reported, not scored |
| `stats.py`, `results.py`, `report.py`, `site/` | statistics, a run's `result.json` and a release's `results.json`, the series report, a static leaderboard page |
| `conditions.py`, `contamination.py` | condition ids and what each removes; quizzes and the holdout |
| `matrix.py`, `matrix_cli.py`, `adapters/` | the matrix runner; each job is one harness `run_session` |
| `tickets.py`, `cli.py`, `submission/`, `saves.py` | the site's run tickets; the `bg3bench` command (login, submit, saves, arena); packing and checking a bundle |
| `arena*.py`, `community_arena.py` | two models fighting each other: arena files, the match grader, ratings, the community arena |
| `serve/` and `packages/bench/web/` | the local benchmark panel ([docs/QUICKSTART.md](../../docs/QUICKSTART.md), "The benchmark panel") |
| `authoring.py`, `baselines/` | the scenario authoring steps; do-nothing and random agents for the baseline check |
| `human.py` | the human baseline ([docs/HUMAN-BASELINE.md](../../docs/HUMAN-BASELINE.md)) |
| `series.py`, `records.py`, `pins.py`, `resets.py`, `seriesview.py` | a series of runs: run ids, `runs.jsonl` records, version pins, per-run resets, the runs table and the series view |
| `publish.py`, `export_inspect.py` | the files a release would upload (dry run only), Inspect `.eval` logs |

## Other commands

From the repo root:

```bash
# install the suite's start saves from the zips you downloaded
uv run bg3bench saves install <zips or their folder>
# series report (Markdown + HTML) from a run folder
uv run --project packages/bench python -m bg3bench.report <runs_dir> <out_dir> [--series NAME]
# static leaderboard page from a release's results.json
uv run --project packages/bench python -m bg3bench.site.build <results.json> <out.html> [--families JSON]
# register a start save for a new scenario (docs/SCENARIOS-AUTHORING.md)
uv run --project packages/bench python -m bg3bench.authoring register <save folder> <store> <name>
# check a human baseline results file (docs/HUMAN-BASELINE.md)
uv run --project packages/bench python -m bg3bench.human check runtime/human/owner.json
```

## Tests

```bash
uv run pytest -m "not live and not e2e" packages/bench/tests    # offline, from the repo root
uv run pytest -m "e2e and not live" packages/bench/tests        # the whole pipeline with no game and no key
```

The tests are offline and deterministic. Tests that need an optional extra (inspect-ai, mcp, scipy) are skipped
when it is not installed. The e2e tests play scenarios through the real bridge and a fake mod
(`bg3harness.testing.fakemod`) with a scripted model; `test_e2e_offline.py` needs pi installed
(`cd tools/pi && npm ci --ignore-scripts`). [CONTRIBUTING.md](../../CONTRIBUTING.md) has every CI job and how to run
it.
