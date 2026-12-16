# pyright: basic
"""TEMPORARY (remove in Phase D): the matrix's fallback run_one through the legacy CLI (`--runner legacy`; the
default is adapters/session_run.py on run_session).

One job = one more run of a series: `uv run python runner/play.py run --scenario-file <resolved S> --playthrough <series>
--client C --model M [--effort E] --runs <records + 1> <condition flags>`, where the resolved file is the v2
scenario as `python -m bg3bench.scenario resolve` writes it (matrix_cli writes one per scenario). play.py's `--runs N` is the series' total (a
re-run resumes it), so the adapter counts the series' records first and reads the new one after. The series is per
(scenario, model, client, effort, condition): every repeat and rerun of a job appends to it.

The returned result is `charged`: play.py adds a paid run's cost to runtime/budget.json itself.

A job with a `profile` (profiles/*.toml) adds `--profile P`; a paid client's job (pi) adds `--max-cost <job max_cost>
--no-keeper`, as play.py requires. Conditions come as play.py flags plus environment (adapters/play_flags.py:
BG3AI_TOOLS_OFF for the bridge).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from bg3bench import results
from bg3bench.adapters.session_run import series_name
from bg3bench.manifest import run_id
from bg3bench.matrix import PAID_CLIENTS, RunResult

REPO = Path(__file__).resolve().parents[5]


def _records(sessions: Path, series: str) -> list[dict]:
    path = sessions / series / "runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# runner/legacy_cli.py's LOCK_FD_ENV: the runtime/runner.lock descriptor play.py bench holds, passed to each job so the
# job's `play.py run` goes on under it (review-hotfix11-prep N5)
LOCK_FD_ENV = "BG3AI_RUNNER_LOCK_FD"


def _handed_lock() -> tuple[int, ...]:
    """The descriptor LOCK_FD_ENV names, if this process has it open: the variable reaches every descendant of play.py
    bench, the descriptor only its jobs (review-hotfix11-prep N6-2: pass_fds of a closed one raised EBADF)."""
    fd = os.environ.get(LOCK_FD_ENV, "")
    if not fd.isdigit():
        return ()
    try:
        os.fstat(int(fd))
    except OSError:
        return ()
    return (int(fd),)


def _execute(cmd: Sequence[str], env: Mapping[str, str]) -> int:  # pragma: no cover - runs the game
    handed = _handed_lock()
    return subprocess.run(list(cmd), cwd=REPO, check=False, env={**os.environ, **env}, pass_fds=handed).returncode


class LegacyCli:
    """run_one for matrix.Matrix. condition_flags maps each condition id the legacy runner can play to its
    play.py flags (condition_env: its environment); any other condition is refused (today's play.py has no condition
    switch, adapters/play_flags.py). scenario_files maps each scenario to its resolved file."""

    def __init__(
        self,
        matrix: str,
        condition_flags: Mapping[str, Sequence[str]],
        *,
        scenario_files: Mapping[str, str | Path],
        condition_env: Mapping[str, Mapping[str, str]] | None = None,
        repo: Path = REPO,
        execute: Callable[[Sequence[str], Mapping[str, str]], int] = _execute,
        python: str = sys.executable,  # this Python (3.14: SaveTime), not the system python3 (Night N7: 3.13.5)
    ):
        self.matrix, self.condition_flags, self.repo = matrix, condition_flags, Path(repo)
        self.scenario_files = {k: Path(v) for k, v in scenario_files.items()}
        self.condition_env = condition_env or {}
        self.execute, self.python = execute, python
        self.sessions = self.repo / "runtime" / "sessions"

    def command(self, job: Mapping, series: str, runs: int) -> list[str]:
        if job["condition"] not in self.condition_flags:
            raise ValueError(f"the legacy runner can't play condition {job['condition']!r}")
        if job["scenario"] not in self.scenario_files:
            raise ValueError(f"no resolved file for scenario {job['scenario']!r}")
        scenario_file = str(self.scenario_files[job["scenario"]])
        cmd = [self.python, str(self.repo / "runner" / "play.py"), "run", "--scenario-file", scenario_file]
        cmd += ["--playthrough", series, "--client", job["client"], "--model", job["model"], "--runs", str(runs)]
        if job["effort"]:
            cmd += ["--effort", job["effort"]]
        if job.get("profile"):
            cmd += ["--profile", job["profile"]]
        if job["client"] in PAID_CLIENTS:
            if job["max_cost"] is None:
                raise ValueError(f"a paid job needs a max_cost: play.py caps every paid run ({job['id']})")
            cmd += ["--max-cost", f"{job['max_cost']:g}", "--no-keeper"]
        return cmd + list(self.condition_flags[job["condition"]])

    def env(self, job: Mapping) -> dict[str, str]:
        return dict(self.condition_env.get(job["condition"], {}))

    def __call__(self, job: dict) -> RunResult:
        series = series_name(self.matrix, job)
        before = _records(self.sessions, series)
        code = self.execute(self.command(job, series, len(before) + 1), self.env(job))
        after = _records(self.sessions, series)
        if len(after) <= len(before):
            return RunResult(None, False, False, None, f"no run record (play.py exit {code})")
        rec = after[len(before)]
        res = results.from_record(rec, run_id(series, rec["run"]))
        # play.py settles the budget itself: a paid run adds its cost to runtime/budget.json, a subscription run
        # isn't billed
        return RunResult(res["run_id"], res["valid"], res["passed"], res["cost_usd"], res["invalid_reason"], True)
