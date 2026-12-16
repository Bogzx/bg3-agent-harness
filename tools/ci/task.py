"""Run what CI runs (.github/workflows/ci.yml), job by job, before you open a pull request.

    uv run tools/ci/task.py quick       # seconds, before a commit: ruff, ruff format, pytest's collection of CI's run
    uv run tools/ci/task.py ci          # every job below, in CI order; keeps going and prints a summary
    uv run tools/ci/task.py check       # job "lint": ruff, ruff format, legacy lists, pyright, import rules, line cap,
                                        # portability lint, scrub
    uv run tools/ci/task.py test        # job "test": pytest -m "not live and not e2e" with the coverage floors
    uv run tools/ci/task.py e2e         # job "e2e": builds the web apps, installs pi, pytest -m "e2e and not live"
    uv run tools/ci/task.py lua         # job "lua": the Lua suites in Docker
    uv run tools/ci/task.py ts          # job "typescript": npm ci, tsc --noEmit, check, lint, vitest per package
    uv run tools/ci/task.py windows     # job "windows" (windows-latest): installs pi, imports, the portable test subset
    uv run tools/ci/task.py --list [job...]   # print the commands without running them

`quick` is no CI job: it runs the cheap steps that break CI most often (an unformatted file; two test files pytest
imports under one module name, which stops the whole root run at collection while per-directory runs pass). Every
other task runs the commands of ci.yml (tools/ci/test_task.py fails when the two drift apart). Not run here: CI's
`playwright install-deps chromium` and the test and e2e jobs' ffmpeg installs (system packages that need sudo; the
tests say what is missing). The test and e2e jobs are heavy: on a shared machine cap them, for example
`systemd-run --user --scope -p MemoryMax=8G nice -n 15 uv run tools/ci/task.py test`.
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NPM_CI = ("npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund")


@dataclass(frozen=True)
class Step:
    argv: tuple[str, ...]
    cwd: str = "."  # relative to the repo root

    def show(self) -> str:
        cmd = shlex.join(self.argv)
        return cmd if self.cwd == "." else f"(cd {self.cwd} && {cmd})"


SYNC = Step(("uv", "sync", "--locked"))


def uv(*args: str) -> Step:
    return Step(("uv", "run", *args))


# The offline tests the windows job runs: whole folders green on Windows (win-suites, 2026-12-03: ~13 min on the
# test box at low priority, under the job's 20). Not yet: packages/harness/tests (test_preflight needs Windows
# library paths in steam_paths.libraries), packages/playthrough/tests (green, ~6 min more than the job's time).
WINDOWS_SUBSET = (
    "tools/ci/test_portable_imports.py",
    "tools/ci/test_windows_lint.py",
    "bridge/tests",
    "packages/bench/tests",
    "packages/harness/prompts/tests",
    "runner",
    "packages/harness/tests/test_io_one_client.py",
)

JOBS: dict[str, tuple[Step, ...]] = {
    "check": (
        SYNC,
        uv("ruff", "check", "."),
        uv("ruff", "format", "--check", "."),
        uv("python", "tools/ci/legacy_lint.py"),
        uv("pyright"),
        uv("python", "tools/ci/import_contracts.py"),
        uv("python", "tools/ci/test_boundaries.py"),
        uv("python", "tools/ci/line_cap.py"),
        uv("python", "tools/ci/windows_lint.py"),
        # without $USER and the hostname: on GitHub's runner they are "runner" and a random name, not the owner's
        uv("python", "tools/ci/scrub.py", "--no-local-terms"),
    ),
    "test": (
        # bench's Inspect export (test_export_inspect.py) and scipy (test_stats.py's cross-check)
        Step(("uv", "sync", "--locked", "--extra", "inspect", "--group", "crosscheck")),
        Step(("bash", "tools/ci/lua_images.sh", "5.4")),  # the Lua tests' image, by digest
        uv("pytest", "-m", "not live and not e2e", "--cov", "--cov-report="),
        uv("python", "tools/ci/coverage_gate.py"),
    ),
    "e2e": (
        SYNC,
        Step(NPM_CI, "packages/playthrough/web"),
        Step(("npm", "run", "build"), "packages/playthrough/web"),
        Step(NPM_CI, "packages/bench/web"),
        Step(("npm", "run", "build"), "packages/bench/web"),
        Step(NPM_CI, "tools/pi"),
        uv("playwright", "install", "chromium"),
        uv("pytest", "-m", "e2e and not live"),
    ),
    "lua": (Step(("bash", "tools/ci/lua_images.sh")), Step(("bash", "tools/ci/lua_suites.sh"))),
    # CI runs it on windows-latest with PYTHONUTF8=1; here it checks the same commands on this machine
    "windows": (
        SYNC,
        Step(("npm", "ci", "--prefix", "tools/pi", *NPM_CI[2:])),
        uv("python", "-c", "import bg3ai.server, bg3harness.runner.run_host, bg3bench.matrix, bg3play.server"),
        uv("pytest", "-m", "not live and not e2e", *WINDOWS_SUBSET),
    ),
}

# Not a CI job: the "check" job's ruff steps and the "test" job's pytest run, collected only (seconds, no tests run).
QUICK: tuple[Step, ...] = (
    uv("ruff", "check", "."),
    uv("ruff", "format", "--check", "."),
    uv("pytest", "--collect-only", "-qq", "-m", "not live and not e2e"),
)

# CI job id (ci.yml) of each task; "ts" steps are built per package (ts_steps).
CI_JOB = {"check": "lint", "test": "test", "e2e": "e2e", "lua": "lua", "ts": "typescript", "windows": "windows"}
TS_CHECKS: tuple[tuple[str, ...], ...] = (
    NPM_CI,
    ("npx", "tsc", "--noEmit"),
    ("npm", "run", "--if-present", "check"),
    ("npm", "run", "--if-present", "lint"),
    ("npm", "run", "--if-present", "test"),
)


def ts_packages(root: Path) -> list[str]:
    """The TypeScript packages CI checks: every package.json under packages/ or tools/ outside node_modules."""
    found = {
        p.parent.relative_to(root).as_posix()
        for top in ("packages", "tools")
        for p in (root / top).rglob("package.json")
        if "node_modules" not in p.parts
    }
    return sorted(found)


def ts_steps(root: Path) -> tuple[Step, ...]:
    return tuple(Step(argv, d) for d in ts_packages(root) for argv in TS_CHECKS)


def steps(task: str, root: Path = ROOT) -> tuple[Step, ...]:
    if task == "quick":
        return QUICK
    return ts_steps(root) if task == "ts" else JOBS[task]


TASKS = (*(j for j in JOBS if j != "windows"), "ts", "windows")  # ci.yml order


Runner = Callable[[Step], int]


def run_step(step: Step) -> int:
    return subprocess.run(step.argv, cwd=ROOT / step.cwd, check=False).returncode


def run_task(task: str, steps_: Sequence[Step], runner: Runner, out: Callable[[str], None]) -> bool:
    """Runs a job's steps in order and stops at the first failure, as a CI job does. True when all passed."""
    for step in steps_:
        out(f"[{task}] $ {step.show()}")
        rc = runner(step)
        if rc != 0:
            out(f"[{task}] FAILED (exit {rc}): {step.show()}")
            return False
    return True


def run_tasks(tasks: Sequence[str], runner: Runner, out: Callable[[str], None], root: Path = ROOT) -> int:
    """Runs every task (each to its first failure, like CI's independent jobs) and prints a summary. Exit 1 on any."""
    results = {task: run_task(task, steps(task, root), runner, out) for task in tasks}
    if len(tasks) > 1:
        out("summary: " + ", ".join(f"{t} {'ok' if ok else 'FAILED'}" for t, ok in results.items()))
    return 0 if all(results.values()) else 1


def expand(names: Sequence[str]) -> list[str]:
    return list(TASKS) if not names or "ci" in names else list(dict.fromkeys(names))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "tasks",
        nargs="*",
        choices=[*TASKS, "ci", "quick"],
        metavar="task",
        help="check, test, e2e, lua, ts, windows, ci, quick",
    )
    ap.add_argument("--list", action="store_true", help="print the commands instead of running them")
    args = ap.parse_args(argv)
    tasks = expand(args.tasks)
    if args.list:
        for task in tasks:
            for step in steps(task):
                print(f"{task}: {step.show()}")
        return 0
    if not args.tasks:
        ap.print_usage()
        return 2
    return run_tasks(tasks, run_step, lambda line: print(line, flush=True))


if __name__ == "__main__":
    sys.exit(main())
