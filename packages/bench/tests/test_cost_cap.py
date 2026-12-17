# pyright: basic
"""A bench run's cost cap (D263-D265, D269): the suggestion doubled, `none` (what the budget files have left as the run
starts) in a matrix and in bg3bench start, and the suggestion as the lowest cap the wizard takes."""

import json

import pytest
from test_matrix import FakeRun, make
from test_matrix_cli import cli, fake_repo, matrix_file
from test_start_wizard import SCEN, repo, wizard  # noqa: F401 (repo: the fixture)

from bg3bench import costcap, matrix, matrix_cli, start

DS = [{"slug": "ds", "client": "pi"}]


def test_parse_takes_dollars_or_none_and_holds_the_floor():
    assert costcap.parse("$1.40") == 1.4 and costcap.parse(" None ") == costcap.NONE and costcap.parse(2) == 2.0
    assert costcap.parse("1.40", 1.4) == 1.4  # the suggestion itself is allowed
    for bad in ("", "0", "-2", "abc", "nan", "inf"):
        with pytest.raises(costcap.CapError, match="not a number of US dollars above 0, or none"):
            costcap.parse(bad)
    with pytest.raises(costcap.CapError, match=r"\$1\.39 is under the suggested \$1\.40, the lowest cap allowed"):
        costcap.parse("1.39", 1.4)
    assert costcap.parse("none", 1.4) == costcap.NONE
    assert costcap.floor_cents(1.0099999) == 1.0 and costcap.floor_cents(0.29 * 3) == 0.87


def test_ask_one_plain_question_enter_takes_the_suggestion():
    said = []
    answers = iter(["0.5", "", "x"])
    assert costcap.ask(lambda p: said.append(p) or next(answers), said.append, "max_cost", 1.4, 1.4) == 1.4
    assert said[0] == "max_cost, US dollars (Enter for 1.40, or none): "
    assert "under the suggested $1.40" in said[1]
    answers = iter(["", "none"])
    assert costcap.ask(lambda p: said.append(p) or next(answers), said.append, "max_cost", None) == costcap.NONE
    assert "max_cost, US dollars (or none): " in said


# ------------------------------------------------------------------------------------------------------ matrix


def test_a_none_cap_runs_with_what_every_budget_has_left_and_stops_under_a_cent(tmp_path):
    seen = []

    def run_one(job):
        seen.append(job["max_cost"])
        return matrix.RunResult(f"{job['id']}#{len(seen)}", True, True, 1.234)

    jobs = matrix.plan(DS, ["grove"], ["rules"], 4, max_cost={"grove": costcap.NONE})
    shared = tmp_path / "shared.json"
    shared.write_text(json.dumps({"cap": 4.0, "spent": 1.0}))
    m, budget, _ = make(tmp_path, run_one, cap=5.0, spent=0.5, jobs=[{**j, "shared": [str(shared)]} for j in jobs])
    assert m.run() == matrix.BUDGET
    # the least left: shared 3.00, then 1.766 -> 1.76; then 0.532 -> 0.53; then shared has nothing left
    assert seen == [3.0, 1.76, 0.53]
    assert [r["job"] for r in m._records() if r["type"] == "start"] == [j["id"] for j in jobs[:3]]
    assert json.loads(shared.read_text())["spent"] == pytest.approx(1.0 + 3 * 1.234)
    assert m.state()[jobs[3]["id"]]["status"] == "pending"  # 4.0 - 4.702 left: stopped before it, no attempt
    assert json.loads(budget.read_text())["spent"] == pytest.approx(0.5 + 3 * 1.234)


def test_an_interrupted_none_job_has_no_reserve_to_charge(tmp_path):
    jobs = matrix.plan(DS, ["grove"], ["rules"], 1, max_cost={"grove": costcap.NONE})
    run = FakeRun()
    m, _, _ = make(tmp_path, run, jobs=jobs)
    m._append({"type": "start", "job": jobs[0]["id"], "attempt": 1, "t": 1.0})  # the runner died mid-run
    assert m.run() == matrix.COST_UNKNOWN and run.calls == []


def test_a_matrix_file_takes_none_and_its_plan_says_so(tmp_path):
    root = fake_repo(tmp_path)
    body = matrix_file(tmp_path).read_text().replace("nautiloid = 2.5", 'nautiloid = "none"')
    path = matrix_file(tmp_path, body)
    m = matrix_cli.load(path, root)
    assert {j["scenario"]: j["max_cost"] for j in m["jobs"] if j["client"] == "pi"} == {"nautiloid": "none", "grove": 4}
    code, out = cli(root, "plan", "--matrix", str(path))
    assert code == 0 and "8 jobs (4 paid), reserve $8.00 + 2 capped at what the budget has left as each starts" in out
    pi = next(ln.split() for ln in out.splitlines() if ln.startswith("anthropic_claude-opus-5.5~nautiloid~rules~r1"))
    assert pi[-2:] == ["none", "none"]
    with pytest.raises(matrix_cli.MatrixFileError, match='USD > 0 or "none"'):
        matrix_cli.load(matrix_file(tmp_path, body.replace('"none"', '"lots"')), root)


# ------------------------------------------------------------------------------------------------------ wizard


def test_the_suggestions_are_doubled(repo):  # noqa: F811
    assert start.known_cost(repo, "profiles/deepseek-flash.toml", SCEN) == (1.4, "community-v013.toml")
    got = start.known_cost(repo, "profiles/claude-haiku-5-5.toml", SCEN)
    assert got is not None and got[1] == "launch-v1-haiku.toml, doubled"
    assert start.DEFAULT_CAP == 3.0 and start.default_cap(1.4) == 3.0


def test_the_wizard_takes_none_refuses_a_cap_under_the_suggestion_and_writes_none_into_the_matrix(repo, tmp_path):  # noqa: F811
    w, t = wizard(repo, tmp_path, ["", "", "1.0", "none", "n"])  # the example, its scenario, too low, none, no key
    with pytest.raises(start.Stop):
        start.step_model(w)
    text = t.out.getvalue()
    assert "$1.40 is the suggestion for this profile on fight_act1_windmill (community-v013.toml)" in text
    assert "max_cost, US dollars (Enter for 1.40, or none): " in text
    assert "$1.00 is under the suggested $1.40, the lowest cap allowed" in text
    assert w.state["max_cost"] == costcap.NONE
    assert start.cap_need(w) == 1.4  # none holds back the suggestion: the floor must fit in the budget
    w, _ = wizard(repo, tmp_path, [""])
    w.state.update(profile="profiles/deepseek-flash.toml", scenario=SCEN, max_cost="none")
    start.step_budget(w)  # Enter: the offered cap, room for two suggested attempts
    assert json.loads((repo / "runtime/budget.json").read_text())["cap"] == 3.0
    m = matrix_cli.load(start.matrix_path(w), repo)
    assert [j["max_cost"] for j in m["jobs"]] == [costcap.NONE]


def test_a_none_choice_says_what_it_may_spend(repo, tmp_path):  # noqa: F811
    (repo / ".env").write_text("DEEPSEEK_API_KEY=x\n", encoding="utf-8")
    w, t = wizard(repo, tmp_path, [""])
    w.state.update(profile="profiles/deepseek-flash.toml", scenario=SCEN, max_cost="none")
    w.save_state()
    start.step_model(w)  # "Keep it?" Enter
    assert "max_cost none (what the budget file has left) a run" in t.out.getvalue()
