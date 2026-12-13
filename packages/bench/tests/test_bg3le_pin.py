# pyright: basic
"""A run the site would reject for its bg3le (P02; R05 for an arena match) is refused before its first ticket and
model call: `bench run` on a logged-in machine, the panel's Start and `bg3bench arena`. A local run still plays, with
a warning: not logged in, or `bench run --local` (research/next-2026-12/round-1213/counted-runs-report.md: a
newcomer's own bg3le build has another sha256, and nothing warned before the paid run)."""

import hashlib
import json
from pathlib import Path

import pytest
from bg3ai import hostos
from test_community_arena import REL  # pyright: ignore[reportMissingImports]
from test_community_arena_paths import PAIR, arena  # pyright: ignore[reportMissingImports]
from test_matrix_cli import community_repo, fake_repo, matrix_file, ready  # pyright: ignore[reportMissingImports]
from test_matrix_run_setup import logged_in, main  # pyright: ignore[reportMissingImports]
from test_panel_launch import FakePopen  # pyright: ignore[reportMissingImports]
from test_session_run import Host  # pyright: ignore[reportMissingImports]

from bg3bench import bg3le_pin, matrix, matrix_cli, suite
from bg3bench.serve import launch, panel
from bg3bench.submission.pack import RELEASES

TAG = suite.suite_version()
PINNED = bg3le_pin.release_sha256(RELEASES / f"{TAG}.json")
OWN = "e" * 64  # a build of the same sources on another machine (counted-runs-report.md: d4c4188b, 8f602ae1)


def dist(tmp_path: Path, sha: str | None, name: str = "dist") -> Path:
    """A bg3le dist whose BUILDINFO records `sha` (None: no sha256 line); returns its libbg3le.so."""
    d = tmp_path / name
    d.mkdir()
    (d / "libbg3le.so").write_bytes(b"\x7fELF not really")
    (d / "BUILDINFO").write_text("bg3le commit: 3728a68e\n" + (f"sha256: {sha}\n" if sha else ""))
    return d / "libbg3le.so"


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostos, "WINDOWS", False)


def site_down():
    asked: list = []

    def urlopen(*a, **k):
        asked.append(a)
        raise OSError("no site in a test")

    return asked, urlopen


def test_the_suite_pins_a_bg3le():
    assert PINNED is not None and len(PINNED) == 64


def test_installed_reads_buildinfo_else_hashes_the_library(tmp_path):
    lib = dist(tmp_path, OWN)
    assert bg3le_pin.installed(tmp_path, {bg3le_pin.LIB_ENV: str(lib)}) == (lib, OWN)
    bare = dist(tmp_path, None, "bare")  # as the run records it (bg3harness.pins.bg3le_pin)
    assert (
        bg3le_pin.installed(tmp_path, {bg3le_pin.LIB_ENV: str(bare)})[1]
        == hashlib.sha256(b"\x7fELF not really").hexdigest()
    )
    default = tmp_path / "build" / "bg3le" / "dist" / "libbg3le.so"  # no env: the repo's own build
    assert bg3le_pin.installed(tmp_path, {}) == (default, None)


def test_mismatch_names_both_digests_and_the_check(tmp_path, linux):
    env = {bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN))}
    why = bg3le_pin.mismatch(tmp_path, env, PINNED, TAG, "P02")
    assert why == (
        f"this machine's bg3le ({tmp_path / 'dist' / 'libbg3le.so'}, sha256 {OWN}) is not the one {TAG} pins "
        f"(sha256 {PINNED}): the site would reject a run played on it (P02, pins differ from the release: "
        "bg3le_sha256)"
    )
    assert bg3le_pin.mismatch(tmp_path, env, OWN, TAG, "P02") is None  # the release's own build
    assert bg3le_pin.mismatch(tmp_path, env, None, TAG, "P02") is None  # a release without the pin
    assert bg3le_pin.mismatch(tmp_path, {}, PINNED, TAG, "P02") is None  # no build: the launcher refuses the run


def test_windows_keeps_its_own_rule(tmp_path, monkeypatch):
    """Windows plays through Script Extender: its P02 compares the extender digest, not a bg3le."""
    monkeypatch.setattr(hostos, "WINDOWS", True)
    env = {bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN))}
    assert bg3le_pin.mismatch(tmp_path, env, PINNED, TAG, "P02") is None


def test_release_sha256_of_a_missing_or_odd_file(tmp_path):
    assert bg3le_pin.release_sha256(tmp_path / "none.json") is None
    (tmp_path / "r.json").write_text(json.dumps({"pins": {"bg3le_sha256": ""}}))
    assert bg3le_pin.release_sha256(tmp_path / "r.json") is None
    (tmp_path / "r.json").write_text("[]")
    assert bg3le_pin.release_sha256(tmp_path / "r.json") is None


# ------------------------------------------------------------------------------------------------------ bench run


def own_build(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A logged-in machine set up for community-v012.toml, its bg3le built here (not the release's)."""
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN))}
    logged_in(environ)
    return repo, path, environ


def test_bench_run_on_a_logged_in_machine_refuses_a_bg3le_the_site_would_reject(tmp_path, linux, capsys):
    repo, path, environ = own_build(tmp_path)
    asked, urlopen = site_down()
    host = Host([[("exited", 5)]])
    code, out = main(repo, "run", "--matrix", str(path), environ=environ, host=host, urlopen=urlopen)
    err = capsys.readouterr().err.splitlines()
    why = bg3le_pin.mismatch(repo, environ, PINNED, TAG, "P02")
    assert code == 2 and out == "" and host.started == [] and asked == []  # no ticket, no model call
    assert err == [
        f"refusing: {why}; nothing played, no ticket was taken",
        f"next: {bg3le_pin.NOT_PUBLISHED}; to play a local run you won't submit, run the same command with --local",
    ]
    assert not (repo / "runtime" / "matrix").exists() and not (repo / "runtime" / "sessions").exists()
    # the plan says so too, and what run does about it
    code, out = main(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and f"bg3le: {why}: run refuses to start (its runs take tickets); to play a local run" in out
    # the release's own bg3le: it plays (the site is down, so without a ticket)
    environ[bg3le_pin.LIB_ENV] = str(dist(tmp_path, PINNED, "released"))
    code, _ = main(repo, "run", "--matrix", str(path), environ=environ, host=host, urlopen=urlopen)
    assert code == 0 and len(host.started) == 1


def test_bench_run_local_plays_without_a_ticket_and_warns(tmp_path, linux, capsys):
    repo, path, environ = own_build(tmp_path)
    asked, urlopen = site_down()
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(path), "--local", environ=environ, host=host, urlopen=urlopen)
    err = capsys.readouterr().err
    assert code == 0 and len(host.started) == 1 and asked == []  # logged in, yet no ticket asked for
    assert "warning: this machine's bg3le" in err and "this is a local run: bg3bench submit refuses it" in err
    code, out = main(repo, "plan", "--matrix", str(path), "--local", environ=environ)
    assert code == 0 and "(P02, pins differ from the release: bg3le_sha256): a local run; a prebuilt" in out


def test_bench_run_on_a_machine_not_logged_in_is_a_local_run(tmp_path, linux, capsys):
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN))}
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(path), environ=environ, host=host)
    assert code == 0 and len(host.started) == 1
    assert "this is a local run: bg3bench submit refuses it" in capsys.readouterr().err


def test_local_and_a_required_ticket_contradict(tmp_path, linux, capsys):
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k"}
    body = path.read_text().replace("[budget]", 'ticket = "required"\n\n[budget]')
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), "--local", environ=environ, host=host)
    assert code == 2 and host.started == []
    assert '--local takes no ticket, and this matrix has ticket = "required"' in capsys.readouterr().err


def test_resume_refuses_like_run(tmp_path, linux, capsys):
    """review-195: resume goes through run's check: a matrix begun with --local isn't resumed for submission."""
    repo, path, environ = own_build(tmp_path)
    asked, urlopen = site_down()
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(path), "--local", environ=environ, host=host, urlopen=urlopen)
    assert code == 0 and len(host.started) == 1
    capsys.readouterr()
    code, _ = main(repo, "resume", "--matrix", str(path), environ=environ, host=host, urlopen=urlopen)
    err = capsys.readouterr().err
    assert code == 2 and len(host.started) == 1 and asked == []
    assert err.startswith("refusing: this machine's bg3le") and "nothing played, no ticket was taken" in err


def test_the_legacy_runner_only_warns(tmp_path, linux, monkeypatch, capsys):
    """review-195: a legacy run takes no ticket, so it is a local run: a warning, not a refusal."""
    repo = fake_repo(tmp_path)
    environ = {**ready(repo), bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN))}
    logged_in(environ)
    asked, urlopen = site_down()
    played: list[str] = []

    class Legacy:
        def __init__(self, name, flags, **kw):
            pass

        def __call__(self, job):
            played.append(job["id"])
            return matrix.RunResult("r", True, True, 0.0, None, True)

    monkeypatch.setattr(matrix_cli.legacy_cli, "LegacyCli", Legacy)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    mfile = matrix_file(tmp_path, body + "\nallow_gaps = true")
    code, _ = main(repo, "run", "--matrix", str(mfile), "--runner", "legacy", environ=environ, urlopen=urlopen)
    err = capsys.readouterr().err
    assert code == 0 and len(played) == 1 and asked == [], err
    assert "warning: this machine's bg3le" in err and "this is a local run" in err and "refusing" not in err


def test_a_required_ticket_is_for_submission_even_when_not_logged_in(tmp_path, linux, capsys):
    """review-195: ticket = "required" makes the runs submitted ones: refused with the bg3le line, not warned as a
    local run and then refused for the missing login."""
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN))}
    body = path.read_text().replace("[budget]", 'ticket = "required"\n\n[budget]')
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), environ=environ, host=host)
    err = capsys.readouterr().err
    assert code == 2 and host.started == []
    assert err.startswith("refusing: this machine's bg3le") and "this is a local run" not in err


# ------------------------------------------------------------------------------------------------------- panel


def test_the_panels_start_refuses_it_and_names_the_terminal_command(tmp_path, linux):
    repo, path, environ = own_build(tmp_path)
    why = bg3le_pin.mismatch(repo, environ, PINNED, TAG, "P02")
    local = f"uv run python runner/play.py bench run --matrix {path} --local"
    assert launch.setup_needs(repo, path, environ) == [
        f"{why}; {bg3le_pin.NOT_PUBLISHED}; to play a local run you won't submit, run it from a terminal: {local}"
    ]
    popen = FakePopen()
    mp = launch.MatrixProcess(repo, popen=popen, which=lambda n: n, environ=environ)
    log = tmp_path / "m.log"
    with pytest.raises(panel.PanelError, match=r"^can't start: this machine lacks .*: this machine's bg3le"):
        mp.start("m", path, log, record=False)
    assert popen.calls == []
    not_logged_in = {k: v for k, v in environ.items() if k != "BG3BENCH_CONFIG_DIR"}
    assert launch.setup_needs(repo, path, not_logged_in) == []  # its runs take no ticket: a local run


# ------------------------------------------------------------------------------------------------------- arena


def test_arena_refuses_a_bg3le_off_the_pin_before_the_first_ticket(tmp_path, linux, capsys):
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    asked, urlopen = site_down()
    lib = dist(tmp_path, OWN)
    env = {"BG3BENCH_SITE": "http://127.0.0.1:1", bg3le_pin.LIB_ENV: str(lib)}
    rc, _ = arena(tmp_path, *PAIR, "--out", "p", environ=env, urlopen=urlopen)
    err = capsys.readouterr().err
    assert rc == 1 and asked == [] and not (tmp_path / "sessions" / "p~m1").exists()
    assert (
        f"error: this machine's bg3le ({lib}, sha256 {OWN}) is not the one community-arena-v1 pins (sha256 "
        f"{REL.pins['bg3le_sha256']}): the site would reject a run played on it (R05, pins differ from the release: "
        "bg3le_sha256); no match played, no ticket was taken"
    ) in err
    assert f"next: {bg3le_pin.NOT_PUBLISHED}" in err
    # the release's bg3le passes this check (the unreachable site then plays nothing)
    env[bg3le_pin.LIB_ENV] = str(dist(tmp_path, REL.pins["bg3le_sha256"], "released"))
    rc, out = arena(tmp_path, *PAIR, "--out", "p", environ=env, urlopen=urlopen)
    assert rc == 2 and "refused, nothing played" in out and "bg3le" not in capsys.readouterr().err
