# pyright: basic
"""bg3bench start (bg3bench.start): each step with fakes for the terminal, the network, the doctor and the commands it
runs (no game, no site), on a copy of the repo's profiles, matrices and scenarios."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest
from test_start_saves import make_zip

from bg3bench import matrix, matrix_cli, saves, start, suite, tickets
from bg3bench.adapters import legacy_cli

REPO = legacy_cli.REPO
TAG = suite.suite_version()
SECRET = "sk-wizard-test-0123456789abcdef"
SCEN = "fight_act1_windmill"
SAVE = "Tav-26221264947__SCN-fight_act1_windmill"
LSV = b"a fake windmill save"
ZIP = make_zip({f"{SAVE}/{SAVE}.lsv": LSV})


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "repo"
    shutil.copytree(REPO / "profiles", r / "profiles")
    shutil.copytree(REPO / "packages/bench/scenarios", r / "packages/bench/scenarios")
    m = r / "packages/bench/matrices"
    m.mkdir(parents=True)
    for p in [REPO / start.EXAMPLE, *sorted((REPO / start.EXAMPLE.parent).glob("launch-v1-*.toml"))]:
        shutil.copy(p, m / p.name)
    sc = r / "packages/bench/scenarios" / f"{SCEN}.json"  # its save is the fake one served below
    doc = json.loads(sc.read_text(encoding="utf-8"))
    doc["start"]["save_sha1"] = hashlib.sha1(LSV).hexdigest()
    sc.write_text(json.dumps(doc), encoding="utf-8")
    return r


class Term:
    """Scripted answers; every prompt and line shown is kept in `out`."""

    def __init__(self, answers):
        self.answers, self.out = list(answers), io.StringIO()

    def ask(self, prompt: str) -> str:
        print(prompt, file=self.out)
        assert self.answers, f"unexpected question: {prompt}"
        return self.answers.pop(0)


class Check:
    def __init__(self, name, status, detail="d", fix="f"):
        self.name, self.status, self.detail, self.fix = name, status, detail, fix


def wizard(repo, tmp_path, answers=(), **kw) -> tuple[start.Wizard, Term]:
    t = Term(answers)
    env = {saves.SAVE_DIR_ENV: str(tmp_path / "Story"), tickets.CONFIG_ENV: str(tmp_path / "cfg"), "PATH": ""}
    w = start.Wizard(
        out=t.out,
        repo=repo,
        environ=kw.pop("environ", env),
        ask=t.ask,
        getpass=lambda prompt: SECRET,
        run=kw.pop("run", lambda argv, cwd, env: pytest.fail(f"ran {argv}")),
        fetch=kw.pop("fetch", lambda url, env: pytest.fail(f"fetched {url}")),
        doctor=kw.pop("doctor", lambda: [Check("install", "PASS")]),
        cli=kw.pop("cli", lambda argv, gp, env: pytest.fail(f"bg3bench {argv}")),
        open_page=kw.pop("open_page", lambda url: None),
        python="PY",
        ignored=lambda p: True,
        **kw,
    )
    w.state = start.load_state(repo)
    return w, t


def chosen(w, max_cost=0.7, profile="profiles/deepseek-flash.toml"):
    w.state.update(profile=profile, scenario=SCEN, max_cost=max_cost)
    w.save_state()


# ------------------------------------------------------------------------------------------------------- 1 checks


@pytest.mark.parametrize(("windows", "npm"), [(False, "npm"), (True, "npm.cmd")])
def test_checks_show_what_fails_with_its_fix_and_install_pi_in_tools_pi_after_asking(repo, tmp_path, windows, npm):
    ran = []
    checks = [Check("install", "PASS"), Check("node", "PASS"), Check("pi", "WARN", "no pi", "cd tools/pi && npm ci")]
    w, t = wizard(repo, tmp_path, ["y"], doctor=lambda: checks, run=lambda a, c, e: ran.append((a, c)) or 0,
                  windows=windows)  # fmt: skip
    start.step_checks(w)
    assert ran == [([npm, "ci", "--ignore-scripts"], repo / "tools" / "pi")]
    assert "2 of 3 checks pass." in t.out.getvalue() and "WARN pi: no pi" in t.out.getvalue()
    assert "fix: cd tools/pi && npm ci" in t.out.getvalue()


def test_checks_never_offer_pi_without_node_and_a_fail_asks_whether_to_go_on(repo, tmp_path):
    checks = [Check("install", "FAIL", "no game", "install BG3"), Check("node", "WARN"), Check("pi", "WARN")]
    w, t = wizard(repo, tmp_path, ["n"], doctor=lambda: checks)
    with pytest.raises(start.Stop, match="fix the FAIL lines"):
        start.step_checks(w)
    assert "Install pi" not in t.out.getvalue()
    w, _ = wizard(repo, tmp_path, [""], doctor=lambda: checks)
    start.step_checks(w)  # Enter: go on


# -------------------------------------------------------------------------------------------------------- 2 model


def test_model_offers_verified_pi_profiles_takes_a_known_cap_and_pastes_the_key_unseen(repo, tmp_path):
    w, t = wizard(repo, tmp_path, ["", "", "", "y"])  # the example's profile, its scenario, its cap, paste the key
    start.step_model(w)
    text = t.out.getvalue()
    assert "profiles/deepseek-flash.toml: deepseek-flash, key DEEPSEEK_API_KEY" in text
    assert "opus-5.5-claude-code.toml: pilot" in text and "deepseek-v4-pro.toml: offline" in text
    assert "$0.70 is what community-v013.toml gives this profile" in text
    state = json.loads((repo / start.STATE).read_text(encoding="utf-8"))
    assert state == {"profile": "profiles/deepseek-flash.toml", "scenario": SCEN, "max_cost": 0.7}
    assert f"DEEPSEEK_API_KEY={SECRET}" in (repo / ".env").read_text(encoding="utf-8").splitlines()
    assert SECRET not in text and SECRET not in json.dumps(state)
    # again: kept, and the key is there now: nothing asked but "Keep it?"
    w, t = wizard(repo, tmp_path, [""])
    start.step_model(w)
    assert "API key: DEEPSEEK_API_KEY is set." in t.out.getvalue()


def test_model_asks_a_cap_where_no_matrix_gives_one_and_refuses_a_key_into_an_env_git_tracks(repo, tmp_path):
    opus = [c.path for c in start.choices(repo)[0]].index("profiles/claude-opus-5-5.toml") + 1
    scen = start.playable(repo).index("fight_act3_sarevok") + 1  # no matrix caps opus there
    w, t = wizard(repo, tmp_path, [str(opus), str(scen), "", "abc", "12.5", "y"])
    w.ignored = lambda p: False
    with pytest.raises(start.Stop, match="not ignored by git"):
        start.step_model(w)
    assert "No matrix here caps this profile on that scenario" in t.out.getvalue()
    assert "give a number of US dollars" in t.out.getvalue()  # "" and "abc" asked again
    assert w.state["max_cost"] == 12.5 and not (repo / ".env").exists()


# ------------------------------------------------------------------------------------------------------- 3 budget


@pytest.mark.parametrize(("max_cost", "cap"), [(0.7, 1.5), (20.98, 42.0)])
def test_budget_offers_room_for_two_attempts_and_writes_it(repo, tmp_path, max_cost, cap):
    w, _ = wizard(repo, tmp_path, [""])
    chosen(w, max_cost)
    start.step_budget(w)
    b = json.loads((repo / "runtime/budget.json").read_text(encoding="utf-8"))
    assert (b["cap"], b["spent"]) == (cap, 0.0)


def test_budget_never_edits_one_that_is_there(repo, tmp_path):
    (repo / "runtime").mkdir()
    (repo / "runtime/budget.json").write_text('{"cap": 1.0, "spent": 0.5}', encoding="utf-8")
    w, t = wizard(repo, tmp_path)
    chosen(w)
    with pytest.raises(start.Stop, match="raise cap in"):
        start.step_budget(w)
    assert (repo / "runtime/budget.json").read_text(encoding="utf-8") == '{"cap": 1.0, "spent": 0.5}'
    chosen(w, 0.5)
    start.step_budget(w)  # $0.50 free is room for it
    assert "$0.50 of $1 spent, $0.50 free" in t.out.getvalue()


# --------------------------------------------------------------------------------------------------------- 4 save


def published(monkeypatch, data=ZIP):
    s = saves.Save(SAVE, (SCEN,), hashlib.sha1(LSV).hexdigest(), f"{SAVE}.zip", f"saves/{TAG}/{SAVE}.zip",
                   len(ZIP), hashlib.sha256(ZIP).hexdigest(), None)  # fmt: skip
    monkeypatch.setattr(saves, "load", lambda *a: {TAG: {SAVE: s}})
    urls = []

    def fetch(url, env):
        urls.append(url)
        if url.endswith("/api/config"):
            return json.dumps({"saves_base_url": "https://saves.example"}).encode()
        return data

    return urls, fetch


def test_save_is_downloaded_checked_and_installed_once(repo, tmp_path, monkeypatch):
    (tmp_path / "Story").mkdir()
    urls, fetch = published(monkeypatch)
    w, t = wizard(repo, tmp_path, ["y"], fetch=fetch)
    chosen(w)
    start.step_save(w)
    assert urls == [f"{tickets.PUBLIC_SITE}/api/config", f"https://saves.example/saves/{TAG}/{SAVE}.zip"]
    assert (tmp_path / "Story" / SAVE / f"{SAVE}.lsv").read_bytes() == LSV
    w, t = wizard(repo, tmp_path, fetch=fetch)
    chosen(w)
    start.step_save(w)  # there: nothing asked, nothing fetched
    assert len(urls) == 2 and f"Start save {SAVE} is in" in t.out.getvalue()


def test_a_download_that_isnt_the_published_zip_is_not_installed(repo, tmp_path, monkeypatch):
    (tmp_path / "Story").mkdir()
    _, fetch = published(monkeypatch, ZIP + b"x")
    w, _ = wizard(repo, tmp_path, ["y"], fetch=fetch)
    chosen(w)
    with pytest.raises(start.Stop, match="size or sha256 differs"):
        start.step_save(w)
    assert list((tmp_path / "Story").iterdir()) == []


# -------------------------------------------------------------------------------------------------------- 5 login


def test_login_opens_the_account_page_and_runs_bg3bench_login_with_the_hidden_prompt(repo, tmp_path, monkeypatch):
    calls, opened = [], []
    monkeypatch.setattr(matrix_cli, "login_problem", lambda env: "no site token")
    w, _ = wizard(repo, tmp_path, [""], cli=lambda a, gp, e: calls.append((a, gp(""))) or 0, open_page=opened.append)
    start.step_login(w)
    assert opened == [f"{tickets.PUBLIC_SITE}/account"]
    assert calls == [(["login", "--site", tickets.PUBLIC_SITE], SECRET)]
    w, _ = wizard(repo, tmp_path, ["https://staging.example"], cli=lambda a, gp, e: 1)
    with pytest.raises(start.Stop, match="login above failed"):
        start.step_login(w)


# --------------------------------------------------------------------------------------------- 6 plan and 7 play


def test_the_matrix_it_writes_loads_as_one_rules_run_and_a_new_choice_gets_a_new_name(repo, tmp_path):
    w, _ = wizard(repo, tmp_path)
    chosen(w)
    p = start.matrix_path(w)
    assert p == repo / "runtime/start/start-1.toml"
    m = matrix_cli.load(p, repo)
    assert [(j["scenario"], j["condition"], j["max_cost"], j["profile"]) for j in m["jobs"]] == [
        (SCEN, "rules", 0.7, str(repo / "profiles/deepseek-flash.toml"))
    ]
    (repo / "runtime/matrix/start-2").mkdir(parents=True)  # played under that name elsewhere
    del w.state["matrix"]
    assert start.matrix_path(w).name == "start-3.toml"


def plan_ok(monkeypatch, blockers=()):
    monkeypatch.setattr(matrix_cli, "main", lambda argv, **kw: 0)
    monkeypatch.setattr(matrix_cli, "setup_needs", lambda m, repo, env: list(blockers))
    monkeypatch.setattr(matrix_cli, "bg3le_problem", lambda repo, env: None)
    monkeypatch.setattr(matrix_cli, "login_problem", lambda env: None)


def test_plan_stops_on_a_missing_thing_and_plays_nothing_unless_confirmed(repo, tmp_path, monkeypatch):
    plan_ok(monkeypatch, ["start save X is not in the Story save folder"])
    w, _ = wizard(repo, tmp_path)
    chosen(w)
    with pytest.raises(start.Stop, match="1 thing"):
        start.step_plan(w)
    plan_ok(monkeypatch)
    w, t = wizard(repo, tmp_path, [""])  # Enter: no
    chosen(w)
    with pytest.raises(start.Stop, match="nothing was played"):
        start.step_plan(w)
    with pytest.raises(start.Stop, match="step 6 wasn't confirmed"):
        start.step_play(w)
    assert "up to $0.70" in t.out.getvalue()


def played(repo, run_dir, valid=True):
    """What `bench run` leaves: the matrix's queue with one attempt."""

    def run(argv, cwd, env):
        name = Path(argv[-1]).stem
        m = matrix_cli.load(cwd / argv[-1], cwd)
        mx = matrix.Matrix(cwd / "runtime/matrix" / name, matrix_cli._no_run, cwd / "runtime/budget.json",
                           now=lambda: 1.0, sleep=lambda s: None)  # fmt: skip
        mx.create(name, m["jobs"])
        res = matrix.RunResult("r1", valid, True, 0.1, charged=True)
        for n in range(1 if valid else 3):
            mx._append(
                {"type": "start", "job": m["jobs"][0]["id"], "attempt": n + 1, "t": 1.0, "run_dir": str(run_dir)}
            )
            mx._append({"type": "end", "job": m["jobs"][0]["id"], "attempt": n + 1, "t": 2.0, "result": vars(res)})
        run.calls.append((argv, env))
        return 0

    run.calls = []
    return run


def test_play_runs_bench_run_with_recording_on_and_keeps_the_valid_runs_folder(repo, tmp_path, monkeypatch):
    plan_ok(monkeypatch)
    run = played(repo, tmp_path / "sessions" / "run1")
    env = {"BG3AI_BENCH_RECORD": "0", "PATH": ""}
    w, t = wizard(repo, tmp_path, ["y"], run=run, environ=env, windows=True)
    chosen(w)
    start.step_plan(w)
    start.step_play(w)
    argv, run_env = run.calls[0]
    assert argv == ["PY", "runner/play.py", "bench", "run", "--matrix", "runtime/start/start-1.toml"]
    assert "BG3AI_BENCH_RECORD" not in run_env and "BG3AI_BENCH_RECORD=0 is set: ignored here" in t.out.getvalue()
    assert w.state["run_dir"] == str(tmp_path / "sessions" / "run1")
    w, _ = wizard(repo, tmp_path, run=run)  # again: the run is done, nothing played or asked
    start.step_plan(w)
    start.step_play(w)
    assert len(run.calls) == 1


def test_a_job_that_gave_up_names_the_retry_command(repo, tmp_path, monkeypatch):
    plan_ok(monkeypatch)
    run = played(repo, tmp_path / "x", valid=False)
    w, _ = wizard(repo, tmp_path, ["y"], run=run)
    chosen(w)
    start.step_plan(w)
    with pytest.raises(start.Stop, match="didn't end valid"):
        start.step_play(w)
    with pytest.raises(start.Stop, match="--retry-gave-up"):
        start.step_play(w)


# ------------------------------------------------------------------------------------------------------- 8 and all


def test_submit_runs_bg3bench_submit_on_the_run(repo, tmp_path):
    calls = []
    w, t = wizard(repo, tmp_path, cli=lambda a, gp, e: calls.append(a) or 0)
    w.state["run_dir"] = "/runs/r1"
    start.step_submit(w)
    assert calls == [["submit", "/runs/r1"]] and "phone-verified" in t.out.getvalue()


def test_the_whole_walk_twice_asks_and_spends_only_once_and_shows_no_secret(repo, tmp_path, monkeypatch):
    (tmp_path / "Story").mkdir()
    plan_ok(monkeypatch)
    _, fetch = published(monkeypatch)
    run = played(repo, tmp_path / "sessions" / "run1")
    submits = []

    def cli_(argv, gp, env):
        submits.append(argv)
        return 0

    answers = ["", "", "", "y", "", "y", "y"]  # model x3, paste the key, budget, save, play (logged in: plan_ok)
    w, t = wizard(repo, tmp_path, answers, fetch=fetch, run=run, cli=cli_)
    assert start.main(w) == 0 and not t.answers, t.out.getvalue()
    w, t2 = wizard(repo, tmp_path, [""], fetch=lambda u, e: pytest.fail(u), run=run, cli=cli_)  # "Keep it?"
    assert start.main(w) == 0
    assert len(run.calls) == 1 and [a[0] for a in submits] == ["submit", "submit"]
    for text in (t.out.getvalue(), t2.out.getvalue()):
        assert SECRET not in text and text.isascii()  # cmd and PowerShell consoles


def test_ctrl_c_stops_with_a_line_saying_how_to_go_on(repo, tmp_path):
    def doctor():
        raise KeyboardInterrupt

    w, t = wizard(repo, tmp_path, doctor=doctor)
    assert start.main(w) == 130 and "Stopped (Ctrl-C)" in t.out.getvalue()


def test_ctrl_c_while_a_command_runs_waits_for_it_to_stop(monkeypatch):
    class Proc:
        waits = 0

        def __init__(self, *a, **kw):
            pass

        def wait(self):
            Proc.waits += 1
            if Proc.waits == 1:
                raise KeyboardInterrupt
            return 3

    monkeypatch.setattr(start.subprocess, "Popen", Proc)
    try:
        rc = start._run(["x"], Path("."), {})
    except KeyboardInterrupt:
        pytest.fail("Ctrl-C left the command running and reached the caller")
    assert rc == 3 and Proc.waits == 2
