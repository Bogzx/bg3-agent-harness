# bg3bench: the BG3 benchmark

Measures models playing Baldur's Gate 3 through the harness. It grades what the harness writes (`facts.jsonl`, the
roll log, run records) and drives runs through the harness's public API (`bg3harness.session.run_session`, a
`RunHost`). It imports the harness, never the playthrough app, and the harness never imports it; import-linter
checks both (`pyproject.toml` at the root).

Version: `pyproject.toml` (the version table in [CHANGELOG.md](../../CHANGELOG.md) says which). A results release
is the tag `bench-vX.Y` with this package at `X.Y.0`; `suite.json` pins the files each suite version was made of.

Submitting a run of your own to the BG3 Bench site: [docs/SUBMIT.md](docs/SUBMIT.md).

## What is here

| Path | What |
|---|---|
| `scenarios/*.json` | scenario files v2: start, goal, caps, game settings, dice seed, timing, conditions |
| `scenarios/quizzes/` | closed-book quizzes per scenario, for contamination checks |
| `schema/` | JSON Schemas: scenario v2, goal, run manifest, run result, release results, roll log, human results |
| `docs/SCENARIOS-AUTHORING.md` | the checklist for adding a scenario, from start save to baselines |
| `src/bg3bench/scenario.py` | load and validate scenario files, and convert the v1 files in `scenarios/` at the root |
| `src/bg3bench/scenario_v1.py` | the v1 format the legacy runner (`play.py run --scenario`) still plays; `scenarios/*.json` here is canonical, the root `scenarios/` is legacy and closed (its README) |
| `predicates.py`, `graders.py`, `facts.py` | goals over `facts.jsonl`: state, ever and never leaves, progress curve |
| `methods.py` | how a sandbox goal was reached (trade, pickpocket, loot, quest): reported, never graded |
| `stats.py`, `luck.py` | Wilson intervals, pass^k, two-level bootstrap, paired differences, the luck covariate |
| `manifest.py`, `results.py` | run manifest, run result and release `results.json` builders |
| `conditions.py`, `contamination.py` | condition ids (`rules`, `rules+coaching@<hash8>`, `+wiki`, ...): the tools each removes, the harness prompt condition it plays and what a session run can't play exactly (a pilot); quizzes, holdouts |
| `matrix.py`, `matrix_cli.py`, `matrices/` | the matrix runner: models x scenarios x conditions x repeats, resumable, under a global budget; its command line and matrix files |
| `series.py`, `resets.py`, `pins.py`, `records.py` | a series' runs: naming, runs.jsonl records, frozen caps/judge/client/sandbox, per-run resets and the FAIR-2 knowledge lock, version pins, the runs table and summary (moved from runner/runs.py, which re-exports them) |
| `preflight.py` | shim: the machine checks moved to `bg3harness.preflight` (CLI: `python3 tools/bench_preflight.py`) |
| `adapters/` | `session_run.py`: one matrix job = one `run_session` through a `RunHost` (the live one is `bg3harness.runner.run_host.LiveRunHost`); `legacy_cli.py` and `play_flags.py`: the `--runner legacy` fallback through `runner/play.py run`, until Phase D |
| `baselines/` | do-nothing and seeded random agents that speak MCP to the bg3 server |
| `fairness_probes.py` | every bg3 tool has a hidden-fact probe or a written exemption (`fairness_probes.json`) |
| `human.py` | the human baseline: reads a player's results file and adds the `human (<player>)` row ([docs/HUMAN-BASELINE.md](../../docs/HUMAN-BASELINE.md)) |
| `choices.py` | the choices grader: a choice scenario's picks from the facts' choice events (compared, never scored) and, given a judge, their fit to the character brief |
| `authoring.py` | the scenario authoring steps: register a start save, draft the file, attach the oracle, run the baselines ([docs/SCENARIOS-AUTHORING.md](docs/SCENARIOS-AUTHORING.md)) |
| `seriesview.py` | the series view: one row per run of a `play.py run --runs N` series, its spread and frozen settings, and the live run |
| `report.py`, `site/`, `export_inspect.py`, `publish.py` | series report, leaderboard page, Inspect `.eval`, release upload (dry run only) |

## Commands

```bash
# series report (Markdown + HTML) from a series' run folder
PYTHONPATH=src python3 -m bg3bench.report <runs_dir> <out_dir> [--series NAME]

# static leaderboard page from a release's results.json
PYTHONPATH=src python3 -m bg3bench.site.build <results.json> <out.html> [--families JSON]

# the files a release would upload, written to a folder instead (holdout scenarios are refused)
PYTHONPATH=src python3 -m bg3bench.publish <release_dir> --tag bench-v0.1 --hf-repo OWNER/NAME --dry-run <out_dir>
```

From the repo root:

```bash
# the runner's file for a v2 scenario (v1 shape + game_settings, timing); a goal that isn't one milestone is refused
uv run --project packages/bench python -m bg3bench.scenario resolve packages/bench/scenarios/nautiloid.json > resolved.json
# the matrix runner on this machine's game: one job is one bg3harness run_session (adapters/session_run.py, no
# resume: a crash is an invalid run, rerun) through the harness's LiveRunHost; runtime/STOP or Ctrl-C ends the run
# playing now (recorded invalid) and starts no new one
uv run python runner/play.py bench plan --matrix packages/bench/matrices/<file>.toml
uv run python runner/play.py bench run|resume|status --matrix packages/bench/matrices/<file>.toml
# --runner legacy (until Phase D) plays each job as one runner/play.py run --scenario-file <resolved> call instead
uv run --project packages/bench python -m bg3bench.matrix run --matrix <file>.toml --runner legacy

# the series view on http://127.0.0.1:8766/series, with the live row (the recorded rows only: python -m bg3bench.seriesview)
python3 runner/dashboard/seriesview.py

# register a start save for a scenario (copies it, runs the save inspector, writes registration.json)
uv run --project packages/bench python -m bg3bench.authoring register <save folder> <store> <name>
# validate a human baseline results file (docs/HUMAN-BASELINE.md)
uv run --project packages/bench python -m bg3bench.human check runtime/human/owner.json
```

`plan` is a dry run: the jobs, the budget reserve, and what a session run (per condition and client) and play.py
can't play exactly yet. A job with such a gap is refused unless the matrix file sets `allow_gaps = true`; its runs
are labelled `pilot` in result.json and `publish` refuses them. Every matrix needs `runtime/budget.json`
(`{"cap": ..., "spent": ...}`; a subscription client such as Claude Code is never charged, so a cap of 0 runs it);
without it `run` refuses. `plan` names each fix, and `run` refuses with all of them at once.

A bench run has no playthrough memory (the memory tools are off and the server's memory dir is the run's own empty
`memory/`), no wiki and no `load_game` unless its condition says `+wiki` or `+reloads:N`. Its kickoff starts with the
scenario's `task` and `scored_by`, and it ends once graded (an `until` milestone, or a goal scenario's live verdict)
or at its time cap (docs/BENCHMARK.md §2).
The format of a matrix file is in `matrix_cli.py`'s docstring; `matrices/community-v012.toml` is an example: one
bench-v0.12 run you can submit ([docs/SUBMIT.md](docs/SUBMIT.md)), DeepSeek V4.1 Flash through pi on
`fight_act1_windmill`, its comments listing what it needs. `matrices/try-claude-code.toml` is one ready run for a
Claude Code login (its comments list what it needs); its runs are pilot, so they can't be submitted.

The choice scenarios' result has the picks (`choices`), and the leaderboard adds a table of who picked what at each
scene. The fit score needs a judge: `bg3harness.judge` takes any client profile (Claude through `claude -p`, or a pi
profile's endpoint, which needs a cost cap), and a release refuses a judge that is also a contestant.

## Tests

```bash
cd packages/bench
uv run pytest -q tests --cov=bg3bench
uv run ruff check src tests
```

The tests are offline and deterministic. `test_probes.py` lists the bridge's tools through `uv run` in `bridge/`.
Tests that need an optional extra (inspect-ai, mcp, scipy) are skipped when it is not installed.

Two tests (marker `e2e`, run by default; `-m "not e2e"` skips them) play the whole pipeline with no game and no key,
through the real bridge and the fake mod (`bg3harness.testing.fakemod`, a TCP server that answers the bridge's mod
calls from a scripted game):

- `test_e2e_offline.py`: a scenario file, pi with a scripted stub model, the bridge, the fake mod, `facts.jsonl`,
  the grader, `result.json`, the stats, the report and the leaderboard. Needs `tools/pi/node_modules`
  (`cd tools/pi && npm ci --ignore-scripts`), skipped without it.
- `test_baseline_validity.py`: the do-nothing and random baselines play every scenario through the matrix runner
  from the scenario's start hosted by the fake mod, and every grader must fail them. `choice_act1_karlach` is a
  strict xfail until the harness keeps the avatar flag in `facts.jsonl`.

## Status (2026-12-04)

bench-v0.11 is released: [releases/bench-v0.11.json](releases/bench-v0.11.json) pins the game build, the mod, the code,
its 24 non-holdout scenarios and the start saves of the 22 that start from one. Its published runs played 7 of
those scenarios, through pi, with Claude, GPT and DeepSeek models.
bench-v0.12 ([releases/bench-v0.12.json](releases/bench-v0.12.json)) has bench-v0.11's scenarios, start saves and
grading with a newer harness, and is the first suite that takes community runs: each run needs a ticket from the
site ([docs/SUBMIT.md](docs/SUBMIT.md)). We have played no bench-v0.12 runs ourselves.
The human baseline protocol is [docs/HUMAN-BASELINE.md](../../docs/HUMAN-BASELINE.md).
