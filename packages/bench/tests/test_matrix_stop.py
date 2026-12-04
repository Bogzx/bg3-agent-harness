# pyright: basic
"""matrix_cli.print_stop: the console names why a job's last attempt was invalid and, for a stop a person must fix,
what to do next (QA Q7-18: the cause was only in result.json and the events log)."""

from __future__ import annotations

from test_matrix_cli import cli, fake_repo, matrix_file

from bg3bench import matrix
from bg3bench.matrix import RunResult

BODY = (
    "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/pi.toml']\nconditions = ['rules']\nallow_gaps = true\n"
    "[budget]\nmax_cost = { nautiloid = 1 }"
)
WHY = "the agent's client didn't start: OSError: [WinError 193] %1 is not a valid Win32 application"
CAUSE = [{"kind": "setup_failed", "detail": "OSError: [WinError 193] %1 is not a valid Win32 application", "t": 5.0}]


def test_a_setup_stop_prints_the_cause_and_the_next_step(tmp_path):
    repo = fake_repo(tmp_path)

    def run_one(job):
        return RunResult("m-r001", False, False, 0.0, "harness_failure", invalid_cause=CAUSE, setup_failed=WHY)

    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, BODY)), run_one=run_one)
    lines = out.rstrip().splitlines()
    assert code == 1 and lines[-2:] == [
        f"stopped: {matrix.SETUP}: {WHY}",
        (
            "next: fix what it names on this machine, then run the same command again: the job resumes with its "
            "next attempt"
        ),
    ]
    (cause,) = [ln for ln in lines if "setup_failed:" in ln]  # <job>: <kind>: <detail>, as result.json has it
    assert cause.endswith(
        "~nautiloid~rules~r1: setup_failed: OSError: [WinError 193] %1 is not a valid Win32 application"
    )


def test_a_refused_start_prints_the_next_step_and_a_finished_matrix_none(tmp_path):
    repo = fake_repo(tmp_path)

    def refused(job):
        return RunResult(
            None, False, False, 0.0, "start refused: ClientCannotStart: pi can't start", True, refused=True
        )

    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, BODY)), run_one=refused)
    assert code == 1 and out.rstrip().splitlines()[-1].startswith("next: fix what it names on this machine")
    assert "stopped: refused: start refused: ClientCannotStart: pi can't start" in out

    def passed(job):
        return RunResult("m-r001", True, True, 0.1)

    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, BODY)), run_one=passed)
    assert code == 0 and out.rstrip().endswith(f"stopped: {matrix.FINISHED}")
