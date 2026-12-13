# pyright: basic
"""bench run on a machine that lacks a setup item, the runs' folders, and a job that gave up (QA walk-1213 M2, M3)."""

import io
from pathlib import Path

from bg3ai import hostos
from test_matrix_cli import Clock, community_repo, fake_repo, matrix_file, ready
from test_session_run import Host

from bg3bench import matrix, matrix_cli, tickets
from bg3bench.matrix import RunResult


def main(repo, *argv, environ, host=None, run_one=None, urlopen=None):
    out, clock = io.StringIO(), Clock()
    code = matrix_cli.main(
        list(argv), repo=repo, run_one=run_one, host=host, now=clock.now, sleep=clock.sleep, out=out,
        environ=environ, urlopen=urlopen,
    )  # fmt: skip
    return code, out.getvalue()


def logged_in(environ: dict[str, str]) -> None:
    cfg = Path(environ[tickets.CONFIG_ENV])
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / tickets.SITE_FILE).write_text("https://site.test\n")
    (cfg / tickets.SITE_TOKEN).write_text("token\n")


def test_run_with_a_missing_setup_item_refuses_before_its_first_attempt_and_ticket(tmp_path, monkeypatch, capsys):
    """The walk: with no DeepSeek key, `bench run` started the job three times (a site ticket each, on a logged-in
    machine: tickets.Ticketed takes it before the start), ended it gave_up and exited 0, and the same command again
    played nothing. It now refuses before the first job with plan's missing lines: no queue, no run folder, no ticket,
    exit 2."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, _save = community_repo(tmp_path)
    environ = ready(repo)
    del environ["DEEPSEEK_API_KEY"]
    logged_in(environ)
    asked: list = []

    def urlopen(*a, **k):
        asked.append(a)
        raise OSError("no site in a test")

    host = Host([[("exited", 5)]])
    code, out = main(repo, "run", "--matrix", str(path), environ=environ, host=host, urlopen=urlopen)
    key = (
        "missing: DEEPSEEK_API_KEY (the profile's api_key_env) is set neither in the env nor in "
        f"{repo / '.env'}: the run's start fails; put DEEPSEEK_API_KEY=<your key> in {repo / '.env'}"
    )
    err = capsys.readouterr().err.splitlines()
    assert code == 2 and out == "" and err[1:] == [key, f"next: {matrix_cli.SETUP_FIX}"]
    assert "nothing played, no attempt was used" in err[0]
    assert host.started == [] and asked == []
    assert not (repo / "runtime" / "matrix").exists() and not (repo / "runtime" / "sessions").exists()
    plan_code, plan_out = main(repo, "plan", "--matrix", str(path), environ=environ)
    assert plan_code == 0 and key in plan_out.splitlines()  # plan names it and exits 0 (test_pilot.py)
    # set up: it plays
    code, out = main(repo, "run", "--matrix", str(path), environ={**environ, "DEEPSEEK_API_KEY": "k"}, host=host)
    assert code == 0 and len(host.started) == 1
    assert main(repo, "plan", "--matrix", str(path), environ={**environ, "DEEPSEEK_API_KEY": "k"})[0] == 0


def test_run_prints_each_runs_folder_as_submit_takes_it(tmp_path, monkeypatch):
    """The walk: bench run never named a run's folder, and SUBMIT.md's `<series>-r001` didn't match the folders
    (run 1 has no suffix). Each run's folder is printed as it starts and ends, relative to the folder the command
    runs in, with the submit command once the folder holds a finished run."""
    repo = fake_repo(tmp_path)
    monkeypatch.chdir(repo)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    body += "\nallow_gaps = true\nrepeats = 2"
    host = Host([[("exited", 5)], [("exited", 5)]], cost=None)
    code, out = main(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), environ=ready(repo), host=host)
    assert code == 0
    first, second = (Path("runtime/sessions") / run_dir.name for _job, _sc, run_dir in host.started)
    assert (first.name, second.name) == ("m-nautiloid-claude-opus-5-5-claude-high-rules",
                                         "m-nautiloid-claude-opus-5-5-claude-high-rules-r2")  # fmt: skip
    lines = [ln.split(": ", 1)[1] for ln in out.splitlines() if ln.startswith("claude-opus-5-5~") and ": " in ln]
    assert lines == [
        f"playing in {first}",
        f"ended in {first}; to submit it: uv run bg3bench submit {first}",
        f"playing in {second}",
        f"ended in {second}; to submit it: uv run bg3bench submit {second}",
    ]
    failed = Host([], fail_start=True)  # a start that failed leaves no finished run
    code, out = main(repo, "run", "--matrix", str(matrix_file(tmp_path, body.replace("'m'", "'f'"))),
                     environ=ready(repo), host=failed)  # fmt: skip
    folder = Path("runtime/sessions") / "f-nautiloid-claude-opus-5-5-claude-high-rules"
    assert f"claude-opus-5-5~nautiloid~rules~r1: ended in {folder} without a finished run (nothing to submit)" in out


def test_a_job_that_gave_up_says_how_to_play_it_again_and_that_command_plays_it(tmp_path):
    """The walk: a job that gave up said nothing more, and the same command again played nothing. It gets a `next:`
    line with the command that plays it again (--retry-gave-up), which plays only the jobs that gave up."""
    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid', 'grove']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    path = matrix_file(tmp_path, body + "\nallow_gaps = true")
    played: list[str] = []

    def run_one(job):  # nautiloid's runs end invalid, grove's pass
        played.append(job["scenario"])
        if job["scenario"] == "nautiloid":
            return RunResult(None, False, False, 0.0, "runner_error", True)
        return RunResult("r", True, True, 0.0, None, True)

    again = f"uv run python runner/play.py bench run --matrix {path} --retry-gave-up"
    want = (
        "next: claude-opus-5-5~nautiloid~rules~r1 gave up after 3 invalid attempts (the last one's reason is above); "
        f"the same command again doesn't play it. Fix the cause, then play it again with: {again}"
    )
    code, out = main(repo, "run", "--matrix", str(path), environ=ready(repo), run_one=run_one)
    assert code == 0 and played == ["nautiloid"] * 3 + ["grove"] and out.rstrip().splitlines()[-1] == want
    code, out = main(repo, "run", "--matrix", str(path), environ=ready(repo), run_one=run_one)
    assert code == 0 and len(played) == 4 and out.rstrip().splitlines()[-1] == want  # the same command: nothing
    code, out = main(repo, "run", "--matrix", str(path), "--retry-gave-up", environ=ready(repo), run_one=run_one)
    assert code == 0 and played[4:] == ["nautiloid"] * 3  # grove, done, isn't played again
    assert "claude-opus-5-5~nautiloid~rules~r1: played again (it gave up before)" in out
    clock = Clock()
    state = matrix.Matrix(repo / "runtime" / "matrix" / "m", run_one, repo / "runtime" / "budget.json", now=clock.now,
                          sleep=clock.sleep).state()  # fmt: skip
    assert [len(st["attempts"]) for st in state.values()] == [6, 1]  # the earlier attempts stay in the queue
    assert [st["status"] for st in state.values()] == ["gave_up", "done"]
    # the legacy runner's command names it
    assert matrix_cli.again_command(matrix_cli.argparse.Namespace(matrix="x.toml", runner="legacy")) == (
        "uv run python runner/play.py bench run --matrix x.toml --runner legacy --retry-gave-up"
    )
