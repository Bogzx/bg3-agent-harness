# pyright: basic
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bg3bench.serve import panel, security
from bg3bench.serve.settings import Settings, SettingsError, set_dotenv

REPO = Path(__file__).resolve().parents[3]
SCENARIOS = REPO / "packages" / "bench" / "scenarios"


@pytest.fixture
def profiles(tmp_path: Path) -> Path:
    d = tmp_path / "profiles"
    d.mkdir()
    for name in ("deepseek-flash", "opus-5.5-pi", "sonnet-5.5-claude-code", "codex"):
        shutil.copy(REPO / "profiles" / f"{name}.toml", d)
    return d


@pytest.fixture
def scenarios() -> dict[str, dict]:
    return panel.load_scenarios(SCENARIOS)


def plan(scs, prof_dir, tmp_path, budget=None, verified=None, form=None):
    b = tmp_path / "budget.json"
    if budget is not None:
        b.write_text(json.dumps(budget))
    form = {"profiles": ["deepseek-flash"], "scenarios": ["act1_get_item"], "max_cost_usd": 1.5, **(form or {})}
    return panel.plan_run(form, scenarios=scs, prof_dir=prof_dir, budget=b, youtube_verified=verified)


def test_mask_never_shows_more_than_four_characters():
    assert security.mask(None) is None and security.mask("") is None
    assert security.mask("short-key") == "set"
    assert security.mask("fake-0123456789abcdefXYZW") == "…XYZW"


def test_host_ok():
    assert security.host_ok("127.0.0.1:8790", 8790) and security.host_ok("LOCALHOST:8790", 8790)
    for bad in (None, "", "127.0.0.1", "127.0.0.1:8791", "[::1]:8790", "evil.example:8790", "localhost:8790.evil"):
        assert not security.host_ok(bad, 8790)


def test_issue_token_is_private_and_fresh(tmp_path):
    a, b = security.issue_token(tmp_path / "cfg"), security.issue_token(tmp_path / "cfg")
    f = tmp_path / "cfg" / security.TOKEN_FILE
    assert a != b and f.read_bytes() == (b + "\n").encode() and security.is_private(f)  # LF on Windows too


def test_write_private_on_windows_gives_the_empty_file_a_user_only_acl(tmp_path, monkeypatch):
    # Windows has no POSIX modes and a file inherits its folder's ACL (other users can read some folders): the empty
    # file gets an ACL of this user alone, inheritance off, before the text is written
    calls = []

    def run(cmd):
        if cmd[0] == "whoami":
            return '"host\\me","S-1-5-21-7"\r\n'
        calls.append((cmd, Path(cmd[1]).read_text()))
        return ""

    monkeypatch.setattr(security.sys, "platform", "win32")
    monkeypatch.setattr(security, "_run", run)
    security._whoami.cache_clear()
    try:
        security.write_private(tmp_path / "t", "secret\n")
    finally:
        security._whoami.cache_clear()
    # /remove:g: a 0o700 folder (Python 3.13+ mkdir, mkdtemp) gives the file these three as explicit entries
    want = ["/inheritance:r", "/remove:g", "*S-1-5-18", "*S-1-5-32-544", "*S-1-3-4", "/grant:r", "*S-1-5-21-7:F"]
    assert calls == [(["icacls", str(tmp_path / ".t.tmp"), *want], "")]
    assert (tmp_path / "t").read_bytes() == b"secret\n"


def test_the_acl_tools_run_checked_and_return_their_output():
    assert security._run([sys.executable, "-c", "print('icacls output')"]) == "icacls output\n"
    with pytest.raises(subprocess.CalledProcessError):
        security._run([sys.executable, "-c", "raise SystemExit(5)"])


def test_write_private_on_windows_writes_nothing_when_the_acl_cannot_be_set(tmp_path, monkeypatch):
    def run(cmd):
        if cmd[0] == "whoami":
            return '"host\\me","S-1-5-21-7"\r\n'
        raise subprocess.CalledProcessError(5, cmd)  # icacls refused

    monkeypatch.setattr(security.sys, "platform", "win32")
    monkeypatch.setattr(security, "_run", run)
    security._whoami.cache_clear()
    try:
        with pytest.raises(subprocess.CalledProcessError):
            security.write_private(tmp_path / "t", "secret\n")
    finally:
        security._whoami.cache_clear()
    assert not (tmp_path / "t").exists() and (tmp_path / ".t.tmp").read_bytes() == b""  # the text never went in
    (tmp_path / ".t.tmp").unlink()  # its handle was closed (Windows can't remove an open file)


def test_is_private_on_windows_reads_the_acl_with_icacls(tmp_path, monkeypatch):
    f = tmp_path / "t"
    listings = {
        "user only": f"{f} HOST\\Me:(F)\n\nSuccessfully processed 1 files; Failed processing 0 files\n",
        "inherited": f"{f} HOST\\Me:(F)\n{' ' * len(str(f))} BUILTIN\\Users:(I)(RX)\n\nSuccessfully processed 1 files\n",
        # windows-latest, 2026-12-04: a file made in a 0o700 folder before write_private removed the folder's entries
        "0o700 folder": f"{f} HOST\\Me:(F)\n"
        + "".join(
            f"{' ' * len(str(f))} {n}:(F)\n"
            for n in ("NT AUTHORITY\\SYSTEM", "BUILTIN\\Administrators", "OWNER RIGHTS")
        )
        + "\nSuccessfully processed 1 files; Failed processing 0 files\n",
    }

    def run(cmd):
        return '"host\\me","S-1-5-21-7"\r\n' if cmd[0] == "whoami" else listings[case]

    monkeypatch.setattr(security.sys, "platform", "win32")
    monkeypatch.setattr(security, "_run", run)
    security._whoami.cache_clear()
    try:
        case = "user only"
        assert security.is_private(f)
        for case in ("inherited", "0o700 folder"):
            assert not security.is_private(f), case
    finally:
        security._whoami.cache_clear()


def test_set_dotenv_replaces_one_line_and_keeps_the_rest(tmp_path):
    env = tmp_path / ".env"
    set_dotenv(env, "A_KEY", "v1")
    assert env.read_text() == "A_KEY=v1\n"
    env.write_text("X=1\nA_KEY=old\n# c\nA_KEY=dup\n")
    set_dotenv(env, "A_KEY", "v2")
    assert env.read_text() == "X=1\nA_KEY=v2\n# c\n"


def test_settings_view_masks_and_rejects_bad_prefs(tmp_path):
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=fake-abcdefghijklmnop1234\n")
    s = Settings(
        tmp_path / ".env", tmp_path / "cfg", lambda: ["OPENROUTER_API_KEY", "DEEPSEEK_API_KEY"], ignored=lambda _: True
    )
    v = s.view()
    assert v["keys"] == [
        {"name": "DEEPSEEK_API_KEY", "masked": None},
        {"name": "OPENROUTER_API_KEY", "masked": "…1234"},
    ]
    assert v["prefs"] == {"youtube_verified": None, "record_cap_gb": 50}
    with pytest.raises(SettingsError):
        s.set_prefs({"youtube_verified": "yes"})
    with pytest.raises(SettingsError):
        s.set_prefs({"other": 1})


def test_story_saves_status(tmp_path):
    story = tmp_path / "Story"
    (story / "Tav-1__SCN-a").mkdir(parents=True)
    assert panel.StorySaves(story).status("Tav-1__SCN-a", "x")["status"] == "installed"
    assert panel.StorySaves(story).status("Tav-1__SCN-b", "x")["status"] == "missing"
    assert panel.StorySaves(story).status(None, None)["status"] == "none"
    assert panel.StorySaves(tmp_path / "nope").status("Tav-1__SCN-a", "x")["status"] == "unknown"
    assert panel.StorySaves(None).status("Tav-1__SCN-a", "x")["status"] == "unknown"


def test_profiles_offer_pi_only(profiles):
    rows = {r["name"]: r for r in panel.profile_rows(profiles, lambda n: n == "DEEPSEEK_API_KEY")}
    assert rows["deepseek-flash"]["offered"] and rows["deepseek-flash"]["key_set"] is True
    assert rows["opus-5.5-pi"]["key_set"] is False and rows["opus-5.5-pi"]["status"] == "offline"
    claude = rows["sonnet-5.5-claude-code"]
    assert not claude["offered"] and claude["why"].startswith("v1 offers pi only: a Claude Code run is a pilot")
    assert claude["api_key_env"] is None
    assert rows["codex"]["why"] == "v1 offers pi only"


def test_plan_jobs_reserve_and_budget(scenarios, profiles, tmp_path):
    r = plan(scenarios, profiles, tmp_path, budget={"cap": 5.0, "spent": 1.0}, form={"repeats": 2})
    assert [j["repeat"] for j in r["jobs"]] == [1, 2] and r["reserve_usd"] == 3.0 and r["fits_budget"]
    assert r["gaps"] == {"deepseek-flash": []} and r["skipped"] == {}
    r = plan(scenarios, profiles, tmp_path, budget={"cap": 5.0, "spent": 4.0}, form={"repeats": 2})
    assert not r["fits_budget"]


def test_plan_without_a_budget_file_never_fits(scenarios, profiles, tmp_path):
    r = plan(scenarios, profiles, tmp_path)
    assert not r["fits_budget"] and "no budget file" in r["budget"]["error"]


def test_plan_paid_run_needs_a_max_cost(scenarios, profiles, tmp_path):
    r = plan(scenarios, profiles, tmp_path, budget={"cap": 5.0, "spent": 0.0}, form={"max_cost_usd": None})
    assert r["needs_max_cost"] == ["act1_get_item"] and not r["fits_budget"]


def test_plan_youtube_note(scenarios, profiles, tmp_path):
    r = plan(scenarios, profiles, tmp_path, verified=True)
    assert r["youtube"]["long_scenarios"] == ["act1_get_item"] and not r["youtube"]["warn"]
    assert plan(scenarios, profiles, tmp_path, verified=False)["youtube"]["warn"]


def test_plan_skips_scenarios_that_are_not_ready(scenarios, profiles, tmp_path):
    not_ready = sorted(n for n, sc in scenarios.items() if panel.scenario.not_ready(sc))
    if not not_ready:
        pytest.skip("every scenario of the suite is ready")
    r = plan(scenarios, profiles, tmp_path, form={"scenarios": [not_ready[0], "act1_get_item"]})
    assert list(r["skipped"]) == [not_ready[0]] and {j["scenario"] for j in r["jobs"]} == {"act1_get_item"}


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"profiles": ["nope"]}, "unknown profile"),
        ({"profiles": ["../profiles/deepseek-flash"]}, "unknown profile"),
        ({"profiles": ["opus-5.5-pi"]}, "never played live"),
        ({"scenarios": ["nope"]}, "unknown scenarios"),
        ({"scenarios": []}, "non-empty list"),
        ({"repeats": 0}, "repeats"),
        ({"repeats": True}, "repeats"),
        ({"max_cost_usd": -1}, "max_cost_usd"),
        ({"condition": "rules+bogus"}, "condition"),
        ({"condition": 3}, "condition must be"),
        ({"profiles": ["deepseek-flash", "deepseek-flash"]}, "duplicate"),
    ],
)
def test_plan_refusals(scenarios, profiles, tmp_path, body, error):
    with pytest.raises(panel.PanelError, match=error):
        plan(scenarios, profiles, tmp_path, form=body)


def test_plan_allow_unverified(scenarios, profiles, tmp_path):
    r = plan(scenarios, profiles, tmp_path, form={"profiles": ["opus-5.5-pi"], "allow_unverified": True})
    assert r["jobs"][0]["client"] == "pi" and r["jobs"][0]["profile"] == "opus-5.5-pi"


def test_results_and_queue_ignore_broken_files(tmp_path):
    (tmp_path / "sessions" / "broken").mkdir(parents=True)
    (tmp_path / "sessions" / "broken" / "manifest.json").write_text("{")
    (tmp_path / "sessions" / "broken" / "result.json").write_text("{}")
    run = tmp_path / "sessions" / "ok"
    (run / "saves" / "a").mkdir(parents=True)
    (run / "saves" / "a" / "x.lsv").write_bytes(b"12345")
    (run / "manifest.json").write_text(json.dumps({"run_id": "ok-r1"}))
    (run / "result.json").write_text(json.dumps({"valid": False, "invalid_reason": "operator", "pilot": ["p"]}))
    (row,) = panel.results(tmp_path / "sessions")
    assert row["run_id"] == "ok-r1" and row["saves_bytes"] == 5 and row["pilot"] == ["p"] and row["valid"] is False
    assert row["recovered_launches"] == []
    assert panel.results(tmp_path / "none") == []
    (tmp_path / "matrix" / "m").mkdir(parents=True)
    (tmp_path / "matrix" / "m" / "progress.json").write_text("[]")
    assert panel.queue(tmp_path / "matrix") == []


def test_a_result_row_carries_the_runs_recovered_launches(tmp_path):
    # bench-v0.10: a failed launch of the start save before run_start is disclosed in result.json, the run stays valid
    run = tmp_path / "sessions" / "r"
    run.mkdir(parents=True)
    launch = {"t": 1793400000.0, "attempt": 1, "save": "Tav-1__SCN-fight_act2_balthazar", "error": "LinuxCrashReporter"}
    (run / "manifest.json").write_text(json.dumps({"run_id": "r1"}))
    (run / "result.json").write_text(json.dumps({"valid": True, "recovered_launches": [launch]}))
    (row,) = panel.results(tmp_path / "sessions")
    assert row["valid"] is True and row["recovered_launches"] == [launch]


@pytest.mark.parametrize(("state", "live", "shown"), [
    ("running", (), "unknown"), ("waiting", (), "unknown"), ("running", ("m",), "running"),
    ("stopped", (), "stopped"), ("finished", (), "finished"),
])  # fmt: skip
def test_queue_trusts_a_live_state_only_with_a_live_process(tmp_path, state, live, shown):
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "progress.json").write_text(json.dumps({"state": state, "stop_reason": None}))
    (row,) = panel.queue(tmp_path, live)
    assert row["state"] == shown and (row["stop_reason"] is None) == (shown == state)


def test_results_send_created_as_epoch_seconds_newest_first(tmp_path):
    """manifest.v1's created is epoch seconds: the API sends a number (or null), sorted as a number."""
    for name, created in (("a", 9.5), ("b", 10), ("c", "2026-10-25T10:00:00Z"), ("d", True), ("e", None)):
        run = tmp_path / "sessions" / name
        run.mkdir(parents=True)
        (run / "manifest.json").write_text(json.dumps({"run_id": name, "created": created}))
        (run / "result.json").write_text("{}")
    rows = panel.results(tmp_path / "sessions")
    assert [(r["dir"], r["created"]) for r in rows] == [
        ("b", 10.0), ("a", 9.5), ("c", None), ("d", None), ("e", None)
    ]  # fmt: skip


def test_panel_checks():
    lines = panel.panel_checks(which=lambda _: None, env={}, disk_free=lambda: 5 * 2**30)
    assert [s for s, _, _ in lines] == ["FAIL", "FAIL", "WARN"]
    lines = panel.panel_checks(which=lambda n: f"/usr/bin/{n}", env={"DISPLAY": ":1"}, disk_free=lambda: 100 * 2**30)
    assert [s for s, _, _ in lines] == ["PASS", "PASS", "PASS"]
    assert panel.preflight_view(lines) == {
        "checks": [{"status": s, "name": n, "detail": d} for s, n, d in lines],
        "fails": 0,
        "warns": 0,
        "ready": True,
    }


def test_git_ignored(tmp_path, monkeypatch):
    from bg3bench.serve import settings

    assert not settings.git_ignored(tmp_path / ".env")  # not a checkout
    assert settings.git_ignored(REPO / ".env")  # the repo's .gitignore

    def no_git(*a, **kw):
        raise OSError("no git")

    monkeypatch.setattr(settings.subprocess, "run", no_git)
    assert not settings.git_ignored(REPO / ".env")


def test_broken_profile(profiles, scenarios, tmp_path):
    (profiles / "broken.toml").write_text("client = [")
    rows = {r["name"]: r for r in panel.profile_rows(profiles, lambda n: False)}
    assert rows["broken"]["why"] == "the profile doesn't load" and not rows["broken"]["offered"]
    with pytest.raises(panel.PanelError, match="broken"):
        plan(scenarios, profiles, tmp_path, form={"profiles": ["broken"]})


def test_settings_odd_inputs(tmp_path):
    s = Settings(tmp_path / ".env", tmp_path, lambda: ["DEEPSEEK_API_KEY"], ignored=lambda _: True)
    (tmp_path / "panel.json").write_text("[1]")
    assert s.prefs()["youtube_verified"] is None
    for bad in ("two words", '"quoted', "tab\tkey"):
        with pytest.raises(SettingsError, match="whitespace"):
            s.set_site_token(bad)


def test_a_site_token_that_is_not_utf8_counts_as_no_token(tmp_path):
    """review-200 R2: the panel's own token read raised UnicodeDecodeError, so New run and Settings answered 500."""
    s = Settings(tmp_path / ".env", tmp_path, lambda: ["DEEPSEEK_API_KEY"], ignored=lambda _: True)
    (tmp_path / "site-token").write_bytes(b"\xff\xfebgb_token")
    assert s.site_token() is None
    assert s.view()["site_token"] == security.mask(None)
