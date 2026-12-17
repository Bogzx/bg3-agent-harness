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
PASTED = "pasted-value-never-shown"
SCEN = "fight_act1_windmill"
SAVE = "Tav-26221264947__SCN-fight_act1_windmill"
LSV = b"a fake windmill save"
ZIP = make_zip({f"{SAVE}/{SAVE}.lsv": LSV})
PIN = json.loads((matrix_cli.RELEASES / f"{TAG}.json").read_text(encoding="utf-8"))["pins"]["code_sha1"]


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
        getpass=lambda prompt: PASTED,
        run=kw.pop("run", lambda argv, cwd, env: pytest.fail(f"ran {argv}")),
        fetch=kw.pop("fetch", lambda url, env: pytest.fail(f"fetched {url}")),
        doctor=kw.pop("doctor", lambda: [Check("install", "PASS")]),
        cli=kw.pop("cli", lambda argv, gp, env: pytest.fail(f"bg3bench {argv}")),
        open_page=kw.pop("open_page", lambda url: None),
        steam=kw.pop("steam", lambda: (True, "Steam runs")),
        steam_running=kw.pop("steam_running", lambda: True),
        offline_required=kw.pop("offline_required", lambda: (False, "not required")),
        code=kw.pop("code", lambda repo: PIN),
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
    # live-11: npm's audit and funding lines came in the middle of the wizard
    # live-19 E: npm's deprecation warn and its spinner's raw escapes too: errors only, no progress
    quiet = ["--ignore-scripts", "--no-audit", "--no-fund", "--loglevel=error", "--no-progress"]
    assert ran == [([npm, "ci", *quiet], repo / "tools" / "pi")]
    assert "2 of 3 checks pass." in t.out.getvalue() and "WARN pi: no pi" in t.out.getvalue()
    assert "fix: cd tools/pi && npm ci" in t.out.getvalue()


@pytest.mark.parametrize("windows", [False, True])
def test_checks_say_steam_must_run_before_step_6(repo, tmp_path, windows):
    """live-19 B: step 1 said only a FAIL stops the run, and then step 6 stopped on the Steam WARN."""
    checks = [Check("install", "PASS"), Check("steam", "WARN", "no Steam client running")]
    w, t = wizard(repo, tmp_path, doctor=lambda: checks, windows=windows)
    start.step_checks(w)
    assert ("Steam must be running before step 6." in t.out.getvalue()) is not windows  # Windows' launcher starts it
    w, t = wizard(repo, tmp_path, doctor=lambda: [Check("steam", "PASS")])
    start.step_checks(w)
    assert "Steam must" not in t.out.getvalue()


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
    # live-11 #9: each DeepSeek named by the model id its endpoint is sent and the endpoint's host
    assert "profiles/deepseek-flash.toml: deepseek-flash from api.deepseek.com, key DEEPSEEK_API_KEY" in text
    assert "deepseek-v4.1-flash-pi.toml: deepseek/deepseek-v4.1-flash-1214 from openrouter.ai: status offline" in text
    assert "opus-5.5-claude-code.toml: pilot" in text
    # the status only: GPT-6 and deepseek-v4-pro profiles have played live though they aren't verified (review-210 F1)
    assert "deepseek-v4-pro.toml: deepseek-v4-pro from api.deepseek.com: status offline, not a verified profile" in text
    assert "never played" not in text
    # live-11 #9: the profiles it doesn't offer came before the ones it offers
    assert text.index("Profile (number") < text.index("Not offered here")
    # live-11: the intro said "has played the game live through pi, so its run counts" (review-210 F1's rule)
    assert "The model you benchmark: one of the verified pi profiles (any other needs allow_unverified" in text
    assert "played the game live" not in text and "its run counts" not in text
    assert "$1.40 is the suggestion for this profile on fight_act1_windmill (community-v013.toml)" in text
    state = json.loads((repo / start.STATE).read_text(encoding="utf-8"))
    assert state == {"profile": "profiles/deepseek-flash.toml", "scenario": SCEN, "max_cost": 1.4}
    assert f"DEEPSEEK_API_KEY={PASTED}" in (repo / ".env").read_text(encoding="utf-8").splitlines()
    assert PASTED not in text and PASTED not in json.dumps(state)
    # again: kept, and the key is there now: nothing asked but "Keep it?"
    w, t = wizard(repo, tmp_path, [""])
    start.step_model(w)
    assert "API key: DEEPSEEK_API_KEY is set." in t.out.getvalue()


def test_model_suggests_the_rule_where_no_matrix_caps_the_cell_and_refuses_a_key_into_an_env_git_tracks(repo, tmp_path):
    opus = [c.path for c in start.choices(repo)[0]].index("profiles/claude-opus-5-5.toml") + 1
    scen = start.playable(repo).index("fight_act3_sarevok") + 1  # no matrix caps opus there
    w, t = wizard(repo, tmp_path, [str(opus), str(scen), "abc", "12.5", "45", "y"])
    w.ignored = lambda p: False
    with pytest.raises(start.Stop, match="not ignored by git"):
        start.step_model(w)
    text = t.out.getvalue()
    # D276 b: 3 x Opus's highest measured $/min in bench-v0.11 (0.222528) x the scenario's 60 minutes, a floor
    assert (
        "$40.10 is the suggestion for this profile on fight_act3_sarevok (3 x this model's highest cost a minute in "
        "bench-v0.11, over 60 minutes), and the lowest cap allowed." in text
    )
    assert "is not a number of US dollars above 0, or none" in text  # "abc" asked again
    assert "$12.50 is under the suggested $40.10, the lowest cap allowed" in text
    assert w.state["max_cost"] == 45.0 and not (repo / ".env").exists()


# ------------------------------------------------------------------------------------------------------- 3 budget


@pytest.mark.parametrize(("max_cost", "cap"), [(1.4, 3.0), (20.98, 42.0)])
def test_budget_offers_room_for_two_attempts_and_writes_it(repo, tmp_path, max_cost, cap):
    w, _ = wizard(repo, tmp_path, [""])
    chosen(w, max_cost)
    start.step_budget(w)
    b = json.loads((repo / "runtime/budget.json").read_text(encoding="utf-8"))
    assert (b["cap"], b["spent"]) == (cap, 0.0)


def test_budget_shows_the_cap_in_dollars_and_cents(repo, tmp_path):
    (repo / "runtime").mkdir()
    (repo / "runtime/budget.json").write_text('{"cap": 1.5, "spent": 0}', encoding="utf-8")
    w, t = wizard(repo, tmp_path)
    chosen(w)
    start.step_budget(w)
    assert "$0.00 of $1.50 spent" in t.out.getvalue()  # live-11: "$0.00 of $1.5 spent" beside the plan's $1.50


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
    assert "$0.50 of $1.00 spent, $0.50 free" in t.out.getvalue()


def test_the_budget_question_asks_again_for_a_bad_or_too_small_cap(repo, tmp_path):
    w, t = wizard(repo, tmp_path, ["abc", "1", "$2.5"])
    chosen(w, 1.4)  # a run holds back $1.40, so the cap must be at least that
    start.step_budget(w)
    assert t.out.getvalue().count("give a number of US dollars above 1.395") == 2
    b = json.loads((repo / "runtime/budget.json").read_text(encoding="utf-8"))
    assert (b["cap"], b["spent"]) == (2.5, 0.0)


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
    assert len(urls) == 2 and f"Start save {SAVE} is in {tmp_path / 'Story'}: sha1 checked." in t.out.getvalue()


def test_a_save_put_there_by_hand_is_named_without_brackets_in_brackets(repo, tmp_path, monkeypatch):
    """live-19 F: "(sha1 checked; not installed by bg3bench (by hand, or Steam's cloud put it back))"."""
    (tmp_path / "Story" / SAVE).mkdir(parents=True)
    (tmp_path / "Story" / SAVE / f"{SAVE}.lsv").write_bytes(LSV)
    published(monkeypatch)
    w, t = wizard(repo, tmp_path)
    chosen(w)
    start.step_save(w)
    said = "sha1 checked; not installed by bg3bench (by hand, or Steam's cloud put it back)."
    assert f"is in {tmp_path / 'Story'}: {said}\n" in t.out.getvalue()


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
    assert calls == [(["login", "--site", tickets.PUBLIC_SITE], PASTED)]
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
    with pytest.raises(start.Stop, match=r"^1 thing above stops the run \(each line names its fix\): fix it, then"):
        start.step_plan(w)  # live-19 F: "1 thing(s) above are missing"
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
        assert PASTED not in text and text.isascii()  # cmd and PowerShell consoles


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


# ---------------------------------------------------------------------------------------- refusals and the defaults


def test_each_step_stops_with_what_to_do_when_it_cant_go_on(repo, tmp_path, monkeypatch):
    w, _ = wizard(repo, tmp_path, ["", "n"])  # keep the choice; the key: not pasted
    chosen(w)
    with pytest.raises(start.Stop, match="put DEEPSEEK_API_KEY=<your key> in"):
        start.step_model(w)
    (repo / "runtime").mkdir(exist_ok=True)
    (repo / "runtime/budget.json").write_text("{", encoding="utf-8")
    with pytest.raises(start.Stop, match="unreadable"):
        start.step_budget(w)
    with pytest.raises(start.Stop, match="no Story save folder"):  # BG3AI_SAVE_DIR names no folder
        start.step_save(w)
    with pytest.raises(start.Stop, match="the matrix records no folder"):
        start.run_dir(w, {"attempts": [{"result": {"valid": False}, "run_dir": "x"}]})
    assert start.run_dir(w, {"attempts": [{"result": {"valid": True}, "run_dir": "rel/r1"}]}) == repo / "rel/r1"
    w, _ = wizard(repo, tmp_path, cli=lambda a, gp, e: 1)
    w.state["run_dir"] = "/runs/r1"
    with pytest.raises(start.Stop, match="submit stopped"):
        start.step_submit(w)


def test_the_save_step_refuses_another_save_in_its_folder_a_no_and_a_site_without_saves(repo, tmp_path, monkeypatch):
    story = tmp_path / "Story"
    story.mkdir()
    published(monkeypatch)  # the save is published; the site below names no download place
    w, _ = wizard(repo, tmp_path, ["n", "y"], fetch=lambda u, e: b'{"saves_base_url": null}')
    chosen(w)
    with pytest.raises(start.Stop, match="saves install <the zip>"):
        start.step_save(w)
    with pytest.raises(start.Stop, match="names no download place"):
        start.step_save(w)
    (story / SAVE).mkdir()
    (story / SAVE / "x.lsv").write_bytes(b"another save")
    with pytest.raises(start.Stop, match="move that folder out of"):
        start.step_save(w)
    monkeypatch.setattr(saves, "load", lambda *a: {TAG: {}})
    with pytest.raises(start.Stop, match="not a published save"):
        start.step_save(w)


def test_the_model_step_asks_again_on_a_bad_number_and_a_new_choice_drops_the_old_matrix(repo, tmp_path):
    (repo / "profiles/broken.toml").write_text("client = ", encoding="utf-8")  # a profile of your own, broken: skipped
    w, t = wizard(repo, tmp_path, ["n", "99", "", "", "", "y"])  # not kept, a bad number, then the defaults
    chosen(w)
    w.state["matrix"] = "start-1"
    start.step_model(w)
    assert "give a number from 1 to" in t.out.getvalue() and "broken.toml" not in t.out.getvalue()
    assert "matrix" not in w.state and w.state["profile"] == "profiles/deepseek-flash.toml"


def test_login_leaves_the_page_line_to_login_when_no_browser_opens(repo, tmp_path, monkeypatch):
    """live-11: "Open .../account in your browser." came twice, the wizard's and then login's own first line."""
    monkeypatch.setattr(matrix_cli, "login_problem", lambda env: "no site token")

    def no_browser(url):
        raise OSError("no display")

    w, t = wizard(repo, tmp_path, [""], cli=lambda a, gp, e: 0, open_page=no_browser)
    start.step_login(w)
    assert "/account" not in t.out.getvalue().replace(f"Site (Enter for {tickets.PUBLIC_SITE}): ", "")


def test_a_first_login_says_not_logged_in_yet_without_the_internal_reason(repo, tmp_path):
    """live-11: a first login said "Not logged in to the site (no site URL (--site or $BG3BENCH_SITE))."."""
    w, t = wizard(repo, tmp_path, [""], cli=lambda a, gp, e: 0)
    start.step_login(w)
    assert "Not logged in to the site yet." in t.out.getvalue() and "--site or" not in t.out.getvalue()
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / tickets.SITE_FILE).write_text("not a url\n", encoding="utf-8")
    w, t = wizard(repo, tmp_path, [""], cli=lambda a, gp, e: 0)
    start.step_login(w)
    assert "Not logged in to the site (" in t.out.getvalue()  # another case: its reason stays


@pytest.mark.parametrize("windows", [False, True])
def test_plan_wont_offer_to_play_while_steam_isnt_running(repo, tmp_path, monkeypatch, windows):
    """live-11: step 6 asked "Play it now?" with no Steam, and after a y the launch refused ("Steam not ready")."""
    plan_ok(monkeypatch)
    w, t = wizard(repo, tmp_path, [""], steam=lambda: (False, "Steam isn't running (offline: ...)"), windows=windows)
    chosen(w)
    if windows:  # the Windows launcher starts Steam itself; launch_ok is the Linux launcher's check
        with pytest.raises(start.Stop, match="nothing was played"):
            start.step_plan(w)
        return
    with pytest.raises(start.Stop, match="1 thing"):
        start.step_plan(w)
    assert "Play it now?" not in t.out.getvalue()


STEAM_SAID = (
    ("no Steam", False, False, "missing: Steam: not running: start Steam and leave it running\n"),
    ("no Steam, offline required", False, True,
     ("missing: Steam: not running: start Steam in offline mode and leave it running (this machine requires it, "
      "docs/SETUP.md)\n")),
    ("Steam online, offline required", True, True,
     ("missing: Steam: NOT offline: last Steam login was online [required: m]: restart Steam in offline mode "
      "(docs/SETUP.md)\n")),
)  # fmt: skip


@pytest.mark.parametrize(("case", "running", "required", "line"), STEAM_SAID, ids=[c[0] for c in STEAM_SAID])
def test_plans_steam_line_says_what_to_do_in_plain_words(repo, tmp_path, monkeypatch, case, running, required, line):
    """live-19 A: with no Steam it read "Steam isn't running (Steam offline not required: not required (no ...
    require-steam-offline, no BG3AI_REQUIRE_STEAM_OFFLINE=1))", and a Steam running online where offline is
    required was told to start Steam."""
    plan_ok(monkeypatch)
    said = "NOT offline: last Steam login was online [required: m]" if running else "Steam isn't running (...)"
    # the Linux launcher's check: off Windows on any host (Windows' launcher starts Steam itself, the test above)
    w, t = wizard(repo, tmp_path, steam=lambda: (False, said), steam_running=lambda: running,
                  offline_required=lambda: (required, "m"), windows=False)  # fmt: skip
    chosen(w)
    with pytest.raises(start.Stop, match="1 thing"):
        start.step_plan(w)
    assert line in t.out.getvalue() and ("Steam isn't running" in t.out.getvalue()) is False


def test_plan_prints_the_code_digest_and_stops_when_it_isnt_the_releases(repo, tmp_path, monkeypatch):
    """live-19 D: the README says a run from main counts while main's code digest is the release's, and nothing
    printed it; a run from other code would spend money and fail P02."""
    plan_ok(monkeypatch)
    w, t = wizard(repo, tmp_path, [""])
    chosen(w)
    with pytest.raises(start.Stop, match="nothing was played"):
        start.step_plan(w)
    assert f"Code digest {PIN}: the same as {TAG}'s code pin.\n" in t.out.getvalue()
    other = "f" * 40
    for code, shown in ((other, other), (None, "none: not a git checkout")):
        w, t = wizard(repo, tmp_path, code=lambda repo, c=code: c)
        chosen(w)
        with pytest.raises(start.Stop, match="1 thing"):
            start.step_plan(w)
        assert f"code: this checkout's code digest ({shown}) is not {TAG}'s code pin ({PIN})" in t.out.getvalue()
        assert "Play it now?" not in t.out.getvalue()
    monkeypatch.setattr(start.suite, "code_exceptions", lambda tag: {other: "why"})
    w, t = wizard(repo, tmp_path, [""], code=lambda repo: other)
    chosen(w)
    with pytest.raises(start.Stop, match="nothing was played"):
        start.step_plan(w)
    assert f"Code digest {other}: not {TAG}'s code pin ({PIN}), but one its suite.json lets count." in t.out.getvalue()


def test_a_release_before_code_pins_has_no_code_problem(repo, tmp_path, monkeypatch):
    (tmp_path / "rel").mkdir()
    (tmp_path / "rel" / f"{TAG}.json").write_text('{"pins": {}}', encoding="utf-8")
    monkeypatch.setattr(start.matrix_cli, "RELEASES", tmp_path / "rel")
    w, t = wizard(repo, tmp_path, code=lambda repo: pytest.fail("read the code digest"))
    assert start.code_problem(w) is None and "Code digest" not in t.out.getvalue()


def test_plan_refusals_name_bg3le_and_the_login_and_main_stops_on_them(repo, tmp_path, monkeypatch):
    plan_ok(monkeypatch)
    monkeypatch.setattr(matrix_cli, "bg3le_problem", lambda repo, env: "another sha256")
    monkeypatch.setattr(matrix_cli, "login_problem", lambda env: "no token")
    w, t = wizard(repo, tmp_path)
    chosen(w)
    with pytest.raises(start.Stop, match=r"^2 things above stop the run \(each line names its fix\): fix them, then"):
        start.step_plan(w)
    monkeypatch.setattr(matrix_cli, "main", lambda argv, **kw: 2)
    with pytest.raises(start.Stop, match="the plan above refuses"):
        start.step_plan(w)
    for raised, rc in ((start.Stop("x"), 1), (start.client_setup.SetupRefused(".env is not UTF-8"), 1)):

        def doctor(e=raised):
            raise e

        w, t = wizard(repo, tmp_path, doctor=doctor)
        assert start.main(w) == rc and "Stopped" in t.out.getvalue()


def test_the_defaults_reach_the_network_terminal_doctor_and_commands_as_given(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            seen["n"] = n
            return b"body"

    def urlopen(req, timeout):
        seen["url"], seen["timeout"] = req.full_url, timeout
        return Resp()

    w = start.Wizard(io.StringIO())
    assert w.steam is start.steam_paths.launch_ok  # the runner's own Steam check
    assert w.steam_running is start.steam_paths.steam_running
    assert w.offline_required is start.steam_paths.offline_required
    assert w.code is start.harness_pins.code_digest  # what the run records and P02 compares
    monkeypatch.setattr(start.urllib.request, "urlopen", urlopen)
    assert start._fetch("https://site.example/api/config", {}) == b"body"
    assert seen == {"url": "https://site.example/api/config", "timeout": 60, "n": saves.MAX_ZIP_BYTES + 1}
    monkeypatch.setattr(start.guided, "ask_line", lambda prompt, out: " y \n")
    assert start._ask("q? ") == "y"
    from bg3harness import doctor

    monkeypatch.setattr(doctor, "doctor", lambda: ["row"])
    assert start._doctor() == ["row"]
    from bg3bench import cli

    monkeypatch.setattr(cli, "read_secret", lambda prompt: PASTED)
    assert start._secret("key: ") == PASTED
    calls = []
    monkeypatch.setattr(cli, "main", lambda argv, deps: calls.append((argv, deps.getpass("t"), deps.environ)) or 0)
    assert start._cli(["login"], lambda p: PASTED, {"A": "1"}) == 0
    assert calls == [(["login"], PASTED, {"A": "1"})]


def test_bg3bench_start_runs_the_walk(monkeypatch):
    from bg3bench import cli

    monkeypatch.setattr(start, "main", lambda: 7)
    assert cli.main(["start"]) == 7
