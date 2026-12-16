# pyright: basic
"""bench run on a machine that lacks a setup item, the runs' folders, and a job that gave up (QA walk-1213 M2, M3)."""

import io
from pathlib import Path
from unittest import mock

import pytest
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


def test_run_on_a_machine_without_the_game_refuses_before_anything_is_made(tmp_path, monkeypatch, capsys):
    """Walk 2 M4: with no game, bg3le or shim, `bench run` made the run's session and playthrough folders and a mod
    snapshot, started a movie skipper, and the launch then refused with "Steam isn't running". It refuses first,
    naming each with the doctor's fix: no queue, no run folder, no host start, no ticket."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k"}
    logged_in(environ)
    game = Path(environ["BG3AI_GAME_DIR"])
    (game.parent.parent / "appmanifest_1086940.acf").unlink()
    (game / "bin" / "bg3").unlink()
    Path(environ["BG3AI_INPUT_LIB"]).unlink()
    asked: list = []

    def urlopen(*a, **k):
        asked.append(a)
        raise OSError("no site in a test")

    host = Host([[("exited", 5)]])
    code, out = main(repo, "run", "--matrix", str(path), environ=environ, host=host, urlopen=urlopen)
    err = capsys.readouterr().err.splitlines()
    assert code == 2 and out == "" and "nothing played, no attempt was used" in err[0]
    # the install and the shim: no native line while the install line fails (review-197 nit 1)
    assert [ln.split(":")[0] for ln in err[1:]] == ["missing", "missing", "next"]
    assert err[1].startswith("missing: no Steam manifest at") and "install Baldur's Gate 3 through Steam" in err[1]
    assert err[2].startswith("missing: no input shim") and not any(str(game / "bin" / "bg3") in ln for ln in err)
    assert host.started == [] and asked == []
    assert not (repo / "runtime" / "matrix").exists() and not (repo / "runtime" / "sessions").exists()


def test_before_play_runs_once_after_every_refusal_and_before_the_first_job(tmp_path, monkeypatch, capsys):
    """review-197 F3: play.py bench run started the movie skipper, the RAM watchdog and runtime/runner.lock before
    a refused start; matrix_cli.main calls its before_play only once the setup and bg3le refusals have passed."""
    monkeypatch.setattr(hostos, "WINDOWS", False)  # the shim and bg3le refusals are Linux's
    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    path = matrix_file(tmp_path, body + "\nallow_gaps = true")
    calls: list[str] = []
    host = Host([[("exited", 5)]], cost=None)
    host_start = host.start

    def start(*a, **k):
        calls.append("job")
        return host_start(*a, **k)

    monkeypatch.setattr(host, "start", start)

    def before_play() -> None:
        # review-hotfix11-prep 4th S3 (mutant K): before the queue is written, a ticket taken or the site asked
        assert not (repo / "runtime" / "matrix" / "m" / "queue.jsonl").exists()
        calls.append("before_play")

    def run(environ, urlopen=None):
        return matrix_cli.main(["run", "--matrix", str(path)], repo=repo, host=host, now=Clock().now,
                               sleep=Clock().sleep, out=io.StringIO(), environ=environ, urlopen=urlopen,
                               before_play=before_play)  # fmt: skip

    environ = ready(repo)
    Path(environ["BG3AI_INPUT_LIB"]).unlink()  # a refused start: no shim
    assert run(environ) == 2 and calls == [] and "missing: no input shim" in capsys.readouterr().err
    # mutant J: the bg3le refusal (a logged-in machine, a library that isn't the release's) comes first too
    environ = ready(repo)
    logged_in(environ)
    Path(environ["BG3AI_BG3LE_LIB"]).write_bytes(b"\x7fELF built on this machine")
    asked: list = []
    assert run(environ, lambda *a, **k: asked.append(a)) == 2 and calls == [] and asked == []
    assert "is not the one" in capsys.readouterr().err
    assert run(ready(repo)) == 0 and calls == ["before_play", "job"]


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
    assert lines == [  # pin-15: the run id too, the one its video title and the site name it by
        f"playing {first.name}-r001 in {first}",
        f"ended in {first}; to submit it: uv run bg3bench submit {first}",
        f"playing {first.name}-r002 in {second}",
        f"ended in {second}; to submit it: uv run bg3bench submit {second}",
    ]
    assert out.count(f"note: {matrix_cli.ONE_MACHINE}\n") == 1
    failed = Host([], fail_start=True)  # a start that failed leaves no finished run
    code, out = main(repo, "run", "--matrix", str(matrix_file(tmp_path, body.replace("'m'", "'f'"))),
                     environ=ready(repo), host=failed)  # fmt: skip
    folder = Path("runtime/sessions") / "f-nautiloid-claude-opus-5-5-claude-high-rules"
    assert f"claude-opus-5-5~nautiloid~rules~r1: ended in {folder} without a finished run (nothing to submit)" in out


def test_a_job_that_gave_up_says_how_to_play_it_again_and_that_command_plays_it(tmp_path, monkeypatch):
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
    # review 185 F2: a matrix that finished with a job that gave up exits 1, not 0
    code, out = main(repo, "run", "--matrix", str(path), environ=ready(repo), run_one=run_one)
    assert code == 1 and played == ["nautiloid"] * 3 + ["grove"] and out.rstrip().splitlines()[-1] == want
    code, out = main(repo, "run", "--matrix", str(path), environ=ready(repo), run_one=run_one)
    assert code == 1 and len(played) == 4 and out.rstrip().splitlines()[-1] == want  # the same command: nothing
    code, out = main(repo, "run", "--matrix", str(path), "--retry-gave-up", environ=ready(repo), run_one=run_one)
    assert code == 1 and played[4:] == ["nautiloid"] * 3  # grove, done, isn't played again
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
    # review 185 N1: a path with a space is quoted for the shell (not on Windows: cmd has no '...' quoting)
    monkeypatch.setattr(hostos, "WINDOWS", False)
    spaced = matrix_cli.argparse.Namespace(matrix="my matrices/x.toml", runner="session")
    assert matrix_cli.again_command(spaced) == (
        "uv run python runner/play.py bench run --matrix 'my matrices/x.toml' --retry-gave-up"
    )


class StopAfterOne(Host):
    """A host whose operator stop comes once its first run has started (LiveRunHost.stopped)."""

    def start(self, job, sc, run_dir):
        st = super().start(job, sc, run_dir)
        self.stopped = True
        return st


def test_the_refusal_counts_only_the_jobs_still_to_play(tmp_path, monkeypatch):
    """Review 185 F4: the refusal checked every job of the plan, finished ones too, so a half-played matrix whose
    finished model's key had left .env was refused although the jobs left don't need it. Only the jobs the queue
    still plays count (with --retry-gave-up, the ones that gave up as well)."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/pi.toml', 'profiles/claude.toml']\n"
    body += "conditions = ['rules']\nallow_gaps = true\n[budget]\nmax_cost = { nautiloid = 2.5 }\n"
    path = matrix_file(tmp_path, body)
    host = StopAfterOne([[("exited", 5)], [("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(path), environ=ready(repo), host=host)
    assert code == 1 and [j["client"] for j, _sc, _d in host.started] == ["pi"]  # stopped after the pi job
    no_key = {k: v for k, v in ready(repo).items() if k != "OPENROUTER_API_KEY"}  # the pi job's key, gone
    host.stopped = False
    code, _ = main(repo, "run", "--matrix", str(path), environ=no_key, host=host)
    assert code == 0 and [j["client"] for j, _sc, _d in host.started] == ["pi", "claude"]


def test_a_job_still_to_play_that_needs_the_missing_key_is_refused_on_resume(tmp_path, monkeypatch, capsys):
    """The other side of F4: the refusal still holds for a job the queue has to play."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml', 'profiles/pi.toml']\n"
    body += "conditions = ['rules']\nallow_gaps = true\n[budget]\nmax_cost = { nautiloid = 2.5 }\n"
    path = matrix_file(tmp_path, body)
    host = StopAfterOne([[("exited", 5)]])
    assert main(repo, "run", "--matrix", str(path), environ=ready(repo), host=host)[0] == 1  # claude played
    no_key = {k: v for k, v in ready(repo).items() if k != "OPENROUTER_API_KEY"}
    host.stopped = False
    code, _ = main(repo, "resume", "--matrix", str(path), environ=no_key, host=host)
    assert code == 2 and len(host.started) == 1 and "missing: OPENROUTER_API_KEY" in capsys.readouterr().err


def pi_then_claude(tmp_path):
    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/pi.toml', 'profiles/claude.toml']\n"
    body += "conditions = ['rules']\nallow_gaps = true\n[budget]\nmax_cost = { nautiloid = 2.5 }\n"
    no_key = {k: v for k, v in ready(repo).items() if k != "OPENROUTER_API_KEY"}  # the pi job's key
    return repo, matrix_file(tmp_path, body), no_key


def test_an_interrupted_job_whose_key_is_gone_is_refused_on_resume(tmp_path, monkeypatch, capsys):
    """Review 189 G1 (Q3): a job left interrupted (a crash mid-run) is played again, so its missing key refuses the
    resume before a start: the walk's M2 otherwise (failed starts, a ticket each, then gave_up)."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, no_key = pi_then_claude(tmp_path)

    def crash(job):  # the start record is written, the end never is
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        main(repo, "run", "--matrix", str(path), environ=ready(repo), run_one=crash)
    clock = Clock()
    state = matrix.Matrix(repo / "runtime" / "matrix" / "m", crash, repo / "runtime" / "budget.json", now=clock.now,
                          sleep=clock.sleep).state()  # fmt: skip
    assert [st["status"] for st in state.values()] == ["interrupted", "pending"]  # pi crashed, claude not started
    host = Host([[("exited", 5)], [("exited", 5)]])
    code, _ = main(repo, "resume", "--matrix", str(path), environ=no_key, host=host)
    assert code == 2 and host.started == [] and "missing: OPENROUTER_API_KEY" in capsys.readouterr().err


def gave_up_pi(repo, path):
    def run_one(job):  # the pi job's runs end invalid, claude's pass
        if job["client"] == "pi":
            return RunResult(None, False, False, 0.0, "runner_error", True)
        return RunResult("r", True, True, 0.0, None, True)

    assert main(repo, "run", "--matrix", str(path), environ=ready(repo), run_one=run_one)[0] == 1


def test_retry_gave_up_with_the_gave_up_jobs_key_missing_refuses(tmp_path, monkeypatch, capsys):
    """Review 189 G1 (Q4): --retry-gave-up plays the gave-up job again, so its missing key refuses."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, no_key = pi_then_claude(tmp_path)
    gave_up_pi(repo, path)
    capsys.readouterr()
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(path), "--retry-gave-up", environ=no_key, host=host)
    assert code == 2 and host.started == [] and "missing: OPENROUTER_API_KEY" in capsys.readouterr().err


def test_without_retry_a_gave_up_jobs_missing_key_refuses_nothing(tmp_path, monkeypatch, capsys):
    """Review 189 G1 (Q5): without --retry-gave-up nothing plays the gave-up job, so its missing key isn't a refusal
    (F4's other half): the run plays nothing and exits 1 for the job that gave up."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, no_key = pi_then_claude(tmp_path)
    gave_up_pi(repo, path)
    capsys.readouterr()
    host = Host([[("exited", 5)]])
    code, out = main(repo, "run", "--matrix", str(path), environ=no_key, host=host)
    assert code == 1 and host.started == [] and "missing:" not in capsys.readouterr().err
    assert "gave up after 3 invalid attempts" in out


def test_the_legacy_runner_is_refused_on_a_missing_setup_item_too(tmp_path, monkeypatch, capsys):
    """Review 185 F5 (P3): the refusal holds for `--runner legacy` as well, before play.py runs."""
    repo = fake_repo(tmp_path)
    seen = []
    kwdefaults = matrix_cli.legacy_cli.LegacyCli.__init__.__kwdefaults__
    monkeypatch.setitem(kwdefaults, "execute", lambda cmd, env: seen.append(cmd) or 2)
    environ = {k: v for k, v in ready(repo).items() if k != "OPENROUTER_API_KEY"}  # pi.toml's key
    code, _ = main(repo, "run", "--matrix", str(matrix_file(tmp_path)), "--runner", "legacy", environ=environ)
    assert code == 2 and seen == [] and "missing: OPENROUTER_API_KEY" in capsys.readouterr().err
    assert not (repo / "runtime" / "matrix").exists()


def test_a_folder_with_a_manifest_but_no_result_gets_no_submit_line(tmp_path):
    """Review 185 F5 (P5): finished = manifest.json and result.json, what `bg3bench submit` takes (cli._run_dir)."""
    run_dir = tmp_path / "runs" / "r"

    class Inner:
        def run_dir(self, job):
            return run_dir

        def __call__(self, job):
            run_dir.mkdir(parents=True)
            (run_dir / "manifest.json").write_text("{}")
            return RunResult("r", True, True, 0.0)

    out = io.StringIO()
    matrix_cli.Announced(Inner(), out)({"id": "j"})
    assert out.getvalue().splitlines()[-1] == f"j: ended in {run_dir} without a finished run (nothing to submit)"


def test_retry_gave_up_leaves_a_job_that_did_not_give_up_alone(tmp_path):
    """Review 185 F5 (P8): a job with two invalid attempts that a stop left pending isn't given a fresh count."""
    clock = Clock()

    def run_one(job):
        return RunResult(None, False, False, 0.0, "runner_error", True)

    budget = tmp_path / "budget.json"
    budget.write_text('{"cap": 10.0, "spent": 0.0}')
    attempts = {"n": 0}

    def stopped():
        attempts["n"] += 1
        return attempts["n"] > 2  # asked before each run: two attempts, then the operator's stop

    mx = matrix.Matrix(tmp_path / "m", run_one, budget, now=clock.now, sleep=clock.sleep, stopped=stopped)
    mx.create("m", [{"id": "a", "client": "claude", "max_cost": None}])
    assert mx.run() == matrix.STOPPED
    (st,) = mx.state().values()
    assert (st["status"], len(st["attempts"])) == ("pending", 2)
    assert mx.retry_gave_up() == [] and '"retry"' not in (tmp_path / "m" / "queue.jsonl").read_text()


def test_only_a_fail_is_named_and_an_update_pending_is_not(tmp_path, monkeypatch):
    """review-197 F1: the doctor's WARN is not a refusal. The pinned build held with Steam offline while Steam has
    Hotfix 11 pending (StateFlags 6, TargetBuildID 27290467) is the install WARN, and the launcher plays it; a FAIL of
    the same manifest (not fully installed) is named."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo = fake_repo(tmp_path)
    environ = ready(repo)
    manifest = Path(environ["BG3AI_GAME_DIR"]).parent.parent / "appmanifest_1086940.acf"
    state = '"AppState"\n{{\n\t"StateFlags"\t"{}"\n\t"buildid"\t"25605617"\n\t"TargetBuildID"\t"27290467"\n}}\n'
    manifest.write_text(state.format(6))
    assert matrix_cli.game_needs(repo, environ) == []
    manifest.write_text(state.format(2))
    needs = matrix_cli.game_needs(repo, environ)
    assert len(needs) == 1 and needs[0].startswith("not fully installed (StateFlags 2)")


def test_the_native_line_is_named_once_the_game_is_installed(tmp_path, monkeypatch):
    """review-197 nit 1: with no install, the native line ("untick Proton") is left out, since the install line says
    what to do; an installed game whose bin/bg3 isn't the native build is named."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo = fake_repo(tmp_path)
    environ = ready(repo)
    (Path(environ["BG3AI_GAME_DIR"]) / "bin" / "bg3").write_bytes(b"MZ")
    needs = matrix_cli.game_needs(repo, environ)
    assert len(needs) == 1 and needs[0].startswith(f"{Path(environ['BG3AI_GAME_DIR']) / 'bin' / 'bg3'} is not an ELF")
    # review-197 M14: an install that only WARNs (an update pending) still gets the native line
    manifest = Path(environ["BG3AI_GAME_DIR"]).parent.parent / "appmanifest_1086940.acf"
    manifest.write_text(
        '"AppState"\n{\n\t"StateFlags"\t"6"\n\t"buildid"\t"25605617"\n\t"TargetBuildID"\t"27290467"\n}\n'
    )
    assert matrix_cli.game_needs(repo, environ) == needs


@pytest.mark.parametrize("windows", [False, True])
def test_a_game_folder_without_a_steam_manifest_is_not_refused(tmp_path, monkeypatch, windows):
    """review-197 F2: a game folder with no Steam manifest whose files match no recorded fingerprint (a download_depot
    copy of another build, any Windows one) was refused as "isn't installed through Steam", where the launchers only
    warn that they can't tell its build. Nit 2: it is not fingerprinted (about 2 GB of paks) to find that out."""
    from bg3harness import game_fingerprint

    monkeypatch.setattr(hostos, "WINDOWS", windows)
    repo = fake_repo(tmp_path)
    environ = ready(repo)
    game = Path(environ["BG3AI_GAME_DIR"])
    (game.parent.parent / "appmanifest_1086940.acf").unlink()
    if windows:
        (game / "bin" / "bg3.exe").write_bytes(b"MZ")

    def no_fingerprint(*a, **k):
        raise AssertionError("game_needs fingerprinted the game's files")

    with mock.patch.object(game_fingerprint, "installed_build", no_fingerprint):
        assert matrix_cli.game_needs(repo, environ) == []
    # no game binary either: nothing a launcher could start, so the install line is named
    (game / "bin" / ("bg3.exe" if windows else "bg3")).unlink()
    needs = matrix_cli.game_needs(repo, environ)
    assert needs and needs[0].startswith("no Steam manifest at")


def test_a_start_save_the_suite_doesnt_publish_is_not_sent_to_the_site(tmp_path, monkeypatch):
    """review-197 nit 3: for a ready scenario whose save isn't in saves.json (act1_get_item, act2_last_light, ...), the
    fix said to download its zip from the site's Submit page, where there is none."""
    from bg3bench import saves, suite

    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, save = community_repo(tmp_path)
    environ = ready(repo)
    story = Path(environ["BG3AI_SAVE_DIR"])
    (story / save / f"{save}.lsv").unlink()
    (story / save).rmdir()
    published = saves.load()
    monkeypatch.setattr(saves, "load", lambda *a: {**published, suite.suite_version(): {}})
    _, out = main(repo, "plan", "--matrix", str(path), environ=environ)
    (line,) = [ln for ln in out.splitlines() if ln.startswith("missing: start save")]
    assert "Submit page" not in line
    assert line.endswith(
        f"the site has no download for it: {save} is not one of {suite.suite_version()}'s published saves "
        "(packages/bench/saves.json); put that save in the folder yourself, or leave the scenario out of the matrix"
    )


def test_a_run_that_will_be_submitted_keeps_the_install_check_on_a_folder_without_a_manifest(tmp_path, monkeypatch):
    """review-hotfix11-prep 4th S5: after F2, a ticketed run played a manifest-less folder of another build (no
    fingerprint match) and P02 rejected it after the ticket and the model spend. Only a local run takes F2's path."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k"}
    logged_in(environ)
    game = Path(environ["BG3AI_GAME_DIR"])
    (game.parent.parent / "appmanifest_1086940.acf").unlink()  # bin/bg3 stays: a copy whose build can't be told
    asked: list = []
    host = Host([[("exited", 5)]])
    code, _ = main(
        repo, "run", "--matrix", str(path), environ=environ, host=host, urlopen=lambda *a, **k: asked.append(a)
    )
    assert code == 2 and host.started == [] and asked == []
    assert any(ln.startswith("missing: no Steam manifest at") for ln in plan_lines(main, repo, path, environ))
    code, _ = main(repo, "run", "--matrix", str(path), "--local", environ=environ, host=host)
    assert code == 0 and len(host.started) == 1


def plan_lines(run, repo, path, environ) -> list[str]:
    """bench plan's lines for this machine."""
    return run(repo, "plan", "--matrix", str(path), environ=environ)[1].splitlines()
