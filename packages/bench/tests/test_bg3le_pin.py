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

from bg3bench import bg3le_pin, community_arena, matrix, matrix_cli, suite
from bg3bench.serve import launch, panel
from bg3bench.submission.pack import RELEASES

TAG = suite.suite_version()
RELEASE_SHA256 = bg3le_pin.release_sha256  # the real one: the fixture below stands in for the release's pin
# A run records the sha256 of the library's own bytes, never BUILDINFO's line (bg3harness.pins.bg3le_pin), so the
# release's bg3le here is a library whose bytes hash to the pin the tests give the release.
OWN_BYTES, RELEASED_BYTES = b"\x7fELF built on this machine", b"\x7fELF the release's build"
OWN = hashlib.sha256(OWN_BYTES).hexdigest()  # same sources, another machine (counted-runs-report.md: d4c4188b)
PINNED = hashlib.sha256(RELEASED_BYTES).hexdigest()


def dist(tmp_path: Path, data: bytes, name: str = "dist", lib: str = "libbg3le.so") -> Path:
    """A bg3le dist holding a library of `data`, beside a BUILDINFO whose sha256 line is the release's (a copied
    BUILDINFO must not pass); returns the library."""
    d = tmp_path / name
    d.mkdir()
    (d / lib).write_bytes(data)
    (d / "BUILDINFO").write_text(f"bg3le commit: 3728a68e\nsha256: {PINNED}\n")
    return d / lib


@pytest.fixture(autouse=True)
def release_pin(monkeypatch):
    """bench-v0.13's bg3le pin is a TODO- placeholder until its live checks: the suite's release pins PINNED here."""
    monkeypatch.setattr(bg3le_pin, "release_sha256", lambda path: PINNED)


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
    sha = RELEASE_SHA256(RELEASES / f"{TAG}.json")
    assert sha is not None and len(sha) == 64


def test_installed_hashes_the_library_the_launcher_loads(tmp_path):
    lib = dist(tmp_path, OWN_BYTES)  # its BUILDINFO says PINNED: the bytes decide, as the run's pin
    assert bg3le_pin.installed(tmp_path, {bg3le_pin.LIB_ENV: str(lib)}) == (lib, OWN)
    # review-hotfix11-prep H24: the file BG3AI_BG3LE_LIB names, not a libbg3le.so beside it
    other = dist(tmp_path, OWN_BYTES, "other", lib="bg3le-own.so")
    (other.parent / "libbg3le.so").write_bytes(RELEASED_BYTES)
    assert bg3le_pin.installed(tmp_path, {bg3le_pin.LIB_ENV: str(other)}) == (other, OWN)
    default = tmp_path / "build" / "bg3le" / "dist" / "libbg3le.so"  # no env: the repo's own build
    assert bg3le_pin.installed(tmp_path, {}) == (default, None)


def test_mismatch_names_both_digests_and_the_check(tmp_path, linux):
    env = {bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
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
    env = {bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
    assert bg3le_pin.mismatch(tmp_path, env, PINNED, TAG, "P02") is None


def test_release_sha256_of_a_missing_or_odd_file(tmp_path):
    assert RELEASE_SHA256(tmp_path / "none.json") is None
    (tmp_path / "r.json").write_text(json.dumps({"pins": {"bg3le_sha256": ""}}))
    assert RELEASE_SHA256(tmp_path / "r.json") is None
    (tmp_path / "r.json").write_text("[]")
    assert RELEASE_SHA256(tmp_path / "r.json") is None


# ------------------------------------------------------------------------------------------------------ bench run


def own_build(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A logged-in machine set up for community-v012.toml, its bg3le built here (not the release's)."""
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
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
        f"next: {bg3le_pin.RELEASE_BUILD}; to play a local run you won't submit, run the same command with --local",
    ]
    assert not (repo / "runtime" / "matrix").exists() and not (repo / "runtime" / "sessions").exists()
    # the plan says so too, and what run does about it
    code, out = main(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and f"bg3le: {why}: run refuses to start (its runs take tickets); to play a local run" in out
    # the release's own bg3le: it plays (the site is down, so without a ticket)
    environ[bg3le_pin.LIB_ENV] = str(dist(tmp_path, RELEASED_BYTES, "released"))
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
    assert code == 0 and "bg3le_sha256): a local run: bg3bench submit refuses it; tools/build_bg3le.sh at" in out


def test_bench_run_on_a_machine_not_logged_in_is_a_local_run(tmp_path, linux, capsys):
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
    host = Host([[("exited", 5)]])
    code, _ = main(repo, "run", "--matrix", str(path), environ=environ, host=host)
    assert code == 0 and len(host.started) == 1
    assert "this is a local run: bg3bench submit refuses it" in capsys.readouterr().err


def test_plan_on_a_machine_not_logged_in_says_once_that_the_run_is_local(tmp_path, linux):
    """walk 3 M3: the login line said "the site takes it into review" beside the bg3le line's "a local run"."""
    repo, path, _save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
    code, out = main(repo, "plan", "--matrix", str(path), environ=environ)
    why = bg3le_pin.mismatch(repo, environ, PINNED, TAG, "P02")
    assert code == 0 and "takes it into review" not in out and "not logged in" not in out
    assert f"bg3le: {why}: a local run: bg3bench submit refuses it; {bg3le_pin.RELEASE_BUILD}" in out.splitlines()
    # --local on a machine not logged in, the release's own bg3le: a local run too, so nothing about a review
    environ[bg3le_pin.LIB_ENV] = str(dist(tmp_path, RELEASED_BYTES, "released"))
    code, out = main(repo, "plan", "--matrix", str(path), "--local", environ=environ)
    assert code == 0 and "takes it into review" not in out and "bg3le:" not in out
    code, out = main(repo, "plan", "--matrix", str(path), environ=environ)  # it would be submitted: the login line
    assert code == 0 and "the run plays without a ticket and the site takes it into review" in out


def test_the_next_step_for_another_bg3le_is_the_build_at_the_release_tag(tmp_path, linux, capsys):
    """From bench-v0.13 on the build is reproducible: the next step said "a prebuilt ... is not published yet, so a
    Linux run can't count today" (walk 3 follow-up)."""
    repo, path, environ = own_build(tmp_path)
    code, _ = main(repo, "run", "--matrix", str(path), environ=environ, host=Host([[("exited", 5)]]))
    err = capsys.readouterr().err
    code_plan, out = main(repo, "plan", "--matrix", str(path), environ=environ)
    assert (code, code_plan) == (2, 0)
    for text in (err, out):
        assert "tools/build_bg3le.sh at the release's tag builds the bg3le it pins" in text
        assert "not published" not in text and "can't count" not in text


def test_a_placeholder_pin_says_the_release_is_not_published(tmp_path, linux, monkeypatch, capsys):
    """review-hotfix11-prep 4th S2: while bench-v0.13's pin is a TODO- placeholder, every Linux machine was told its
    bg3le is not the one the release pins (sha256 TODO-...) and to build it at a tag that doesn't exist yet."""
    placeholder = "TODO" + "-BG3LE-SHA256"  # built here so this file holds no marker (test_no_todo_markers)
    monkeypatch.setattr(bg3le_pin, "release_sha256", lambda path: placeholder)
    repo, path, environ = own_build(tmp_path)
    environ[bg3le_pin.LIB_ENV] = str(dist(tmp_path, RELEASED_BYTES, "released"))  # even the library it will pin
    why = f"{TAG}'s release doesn't pin a bg3le yet: it is not published, so the site takes no run of it"
    assert matrix_cli.bg3le_problem(repo, environ) == why
    assert bg3le_pin.next_step(placeholder) is None and bg3le_pin.next_step(PINNED) == bg3le_pin.RELEASE_BUILD
    code, _ = main(repo, "run", "--matrix", str(path), environ=environ, host=Host([[("exited", 5)]]))
    err = capsys.readouterr().err.splitlines()
    assert code == 2 and err == [
        f"refusing: {why}; nothing played, no ticket was taken",
        "next: to play a local run you won't submit, run the same command with --local",
    ]
    code, out = main(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and f"bg3le: {why}: run refuses to start (its runs take tickets); to play a local run" in out
    assert "build_bg3le.sh" not in out and placeholder not in out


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
    environ = {**ready(repo), bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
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
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k", bg3le_pin.LIB_ENV: str(dist(tmp_path, OWN_BYTES))}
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
        f"{why}; {bg3le_pin.RELEASE_BUILD}; to play a local run you won't submit, run it from a terminal: {local}"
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


def test_arena_refuses_a_bg3le_off_the_pin_before_the_first_ticket(tmp_path, linux, capsys, monkeypatch):
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    asked, urlopen = site_down()
    lib = dist(tmp_path, OWN_BYTES)
    env = {"BG3BENCH_SITE": "http://127.0.0.1:1", bg3le_pin.LIB_ENV: str(lib)}
    rc, _ = arena(tmp_path, *PAIR, "--out", "p", environ=env, urlopen=urlopen)
    err = capsys.readouterr().err
    assert rc == 1 and asked == [] and not (tmp_path / "sessions" / "p~m1").exists()
    assert (
        f"error: this machine's bg3le ({lib}, sha256 {OWN}) is not the one {REL.name} pins (sha256 "
        f"{REL.pins['bg3le_sha256']}): the site would reject a run played on it (R05, pins differ from the release: "
        "bg3le_sha256); no match played, no ticket was taken"
    ) in err
    assert f"next: {bg3le_pin.RELEASE_BUILD}" in err
    # the release's bg3le passes this check (the unreachable site then plays nothing): a release that pins PINNED
    rel = community_arena.load(community_arena.release_path(REL.name))
    rel.pins["bg3le_sha256"] = PINNED
    monkeypatch.setattr(community_arena, "load", lambda *a: rel)
    env[bg3le_pin.LIB_ENV] = str(dist(tmp_path, RELEASED_BYTES, "released"))
    rc, out = arena(tmp_path, *PAIR, "--out", "p", environ=env, urlopen=urlopen)
    assert rc == 2 and "refused, nothing played" in out and "bg3le" not in capsys.readouterr().err
