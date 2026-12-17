# pyright: basic
"""A cost cap's suggestion for any model (D276 b, ARENA-V3-CAP.md section 5): 3 x the model's own highest measured
$/min in bench-v0.11 where we ran it (a floor), else 3 x the dearest measured token mix at the profile's prices (no
floor), else nothing (a profile priced all zero: the default is none). Used by bg3bench start (where no matrix caps the
cell) and bg3bench arena (a player community-arena-v3 doesn't list)."""

import json
import re
from pathlib import Path

import pytest
from bg3harness import profiles
from test_start_wizard import SCEN, repo, wizard  # noqa: F401 (repo: the fixture)

from bg3bench import costcap, start

PKG = Path(__file__).resolve().parent.parent
REPO = PKG.parents[1]


def prof(name):
    return profiles.load(REPO / "profiles" / name)


def priced(tmp_path, rate, model="never-run-model", tier=None):
    """A pi profile of a model bench-v0.11 never ran: `rate` USD per M tokens of input, output and cache reads, and
    a prompt-length tier with `tier` for each."""
    text = (REPO / "profiles" / "deepseek-flash.toml").read_text(encoding="utf-8")
    text = text.replace('model = "deepseek-flash"', f'model = "{model}"')
    table = "".join(f"{k} = {rate}\n" for k in ("input", "output", "cache_read"))
    if tier is not None:
        table += "\n[[model_info.cost.tiers]]\ninput_tokens_above = 100000\n"
        table += "".join(f"{k} = {tier}\n" for k in ("input", "output", "cache_read", "cache_write"))
    text = re.sub(r"^cost = .*$", "", text, flags=re.MULTILINE) + "\n[model_info.cost]\n" + table
    p = tmp_path / f"{model}.toml"
    p.write_text(text, encoding="utf-8")
    return p


# ------------------------------------------------------------------------------------------------------ the table


def test_the_rates_table_is_bench_v011s_measured_cost_a_minute_and_says_its_source():
    t = costcap.rates()
    assert t["source"].startswith("results-with-additional.v0111.json: bench-v0.11.1 (bench-v0.11) results")
    assert "(173 runs)" in t["source"]
    got = {p: m["usd_per_min"] for p, m in t["measured"].items()}
    assert got == {
        "pi/claude-haiku-5-5": 0.063887,
        "pi/claude-opus-5-5": 0.222528,
        "pi/claude-sonnet-5-5": 0.135293,
        "pi/deepseek-flash": 0.010534,
        "pi/gpt-6-astra": 0.486809,
        "pi/gpt-6-luna": 0.01175,
        "pi/gpt-6.1-sol": 0.066475,
    }
    assert sum(m["runs"] for m in t["measured"].values()) == 173
    assert len(t["mixes"]) == 32 and all(set(m["per_min"]) == set(costcap.TOKENS) for m in t["mixes"])


def run(rid, model, cost, wall_s, tokens, valid=True):
    return {"run_id": rid, "client": "pi", "model": model, "cost_usd": cost, "wall_s": wall_s, "valid": valid,
            "tokens": dict(zip(costcap.TOKENS, tokens, strict=True))}  # fmt: skip


def test_build_rates_keeps_each_models_highest_cost_a_minute_and_only_mixes_no_other_run_beats_everywhere():
    doc = {"bench_tag": "b", "suite": "s", "runs": [
        run("a1", "a", 1.0, 600, (600, 60, 6000, 0)),      # $0.10 a minute; mix 60/6/600/0
        run("a2", "a", 3.0, 600, (60, 600, 600, 0)),       # $0.30 a minute; mix 6/60/60/0
        run("b1", "b", 0.5, 600, (60, 6, 600, 0)),         # mix 6/0.6/60/0: under a1 in every class
        run("b2", "b", 9.0, 120, (99999, 0, 0, 0)),        # too short to count
        run("b3", "b", 9.0, 600, (99999, 0, 0, 0), valid=False),
    ]}  # fmt: skip
    t = costcap.build_rates(doc, "r.json")
    assert t["source"] == "r.json: b (s) results, the valid runs of 3 minutes or more with a cost (3 runs)"
    assert t["measured"] == {
        "pi/a": {"usd_per_min": 0.3, "run": "a2", "runs": 2},
        "pi/b": {"usd_per_min": 0.05, "run": "b1", "runs": 1},
    }
    assert [m["run"] for m in t["mixes"]] == ["a1", "a2"]
    assert t["mixes"][0]["per_min"] == {"input": 60.0, "output": 6.0, "cache_read": 600.0, "cache_write": 0.0}


# ------------------------------------------------------------------------------------------------------ the rule


def test_a_measured_model_gets_3x_its_own_highest_cost_a_minute_rounded_up_and_a_floor():
    s = costcap.suggest(prof("deepseek-flash.toml"), 60)
    assert s == costcap.Suggestion(1.9, True, "measured")  # 60 x 0.010534 x 3 = 1.896
    assert (s.lowest, s.default) == (1.9, 1.9)
    assert costcap.suggest(prof("claude-opus-5-5.toml"), 60) == costcap.Suggestion(40.1, True, "measured")
    assert costcap.suggest(prof("gpt-6-astra-pi.toml"), 60).floor  # measured, though no verified profile


def test_a_model_we_never_ran_is_priced_from_its_profile_with_no_floor(tmp_path):
    s = costcap.suggest(prof("deepseek-v4.1-flash-pi.toml"), 60)
    assert s == costcap.Suggestion(3.1, False, "priced") and s.lowest is None  # ARENA-V3-CAP.md s5: $3.10
    p = profiles.load(priced(tmp_path, 1.0))
    mix = max(sum(m["per_min"][k] for k in costcap.TOKENS) for m in costcap.rates()["mixes"])
    assert costcap.suggest(p, 10).usd == pytest.approx(int(10 * mix * 3 / 1e6 * 10 + 1) / 10)


def test_a_priced_profiles_dearest_tier_rate_counts(tmp_path):
    """Haiku's prompts over 100K tokens cost 5x (its tier): the rule can't tell a run's prompt sizes, so each rate is the
    highest of the base and the tiers'. Without it Haiku priced at $0.0213 a minute against $0.0639 measured."""
    base, tiered = profiles.load(priced(tmp_path, 1.0, "m1")), profiles.load(priced(tmp_path, 1.0, "m2", tier=5.0))
    assert tiered.model_info and tiered.model_info.cost_tiers
    b, t = costcap.suggest(base, 10).usd, costcap.suggest(tiered, 10).usd
    assert b is not None and t == pytest.approx(5 * b, rel=0.01)


def test_a_profile_priced_all_zero_gets_no_suggestion_and_none_by_default(tmp_path):
    p = profiles.load(priced(tmp_path, 0))
    s = costcap.suggest(p, 60)
    assert s == costcap.Suggestion(None, False, "unpriced") and (s.lowest, s.default) == (None, costcap.NONE)
    assert costcap.suggest(prof("opus-5.5-claude-code.toml"), 60).usd is None  # no pi prices at all


def test_ask_takes_the_default_and_the_floor_apart():
    said = []
    answers = iter(["", "0.5"])
    assert costcap.ask(lambda p: said.append(p) or next(answers), said.append, "cap", costcap.NONE) == costcap.NONE
    assert said == ["cap, US dollars (Enter for none): "]
    assert costcap.ask(lambda p: said.append(p) or next(answers), said.append, "cap", 3.1) == 0.5  # no floor
    said.clear()
    answers = iter(["0.5", "2"])
    assert costcap.ask(lambda p: said.append(p) or next(answers), said.append, "cap", 1.9, 1.9) == 2.0
    assert said[1] == "  $0.50 is under the suggested $1.90, the lowest cap allowed: give at least that, or none"


# ------------------------------------------------------------------------------------------------------ the wizard


def test_the_wizard_keeps_a_matrixs_suggestion_and_uses_the_rule_where_no_matrix_caps_the_cell(repo):  # noqa: F811
    assert start.suggestion(repo, "profiles/deepseek-flash.toml", SCEN) == (
        costcap.Suggestion(1.4, True, "matrix"),
        "community-v013.toml",
    )
    s, why = start.suggestion(repo, "profiles/gpt-6-luna-pi.toml", SCEN)  # no matrix: 60 min x 0.01175 x 3 = 2.115
    assert s == costcap.Suggestion(2.2, True, "measured")
    assert why == "3 x this model's highest cost a minute in bench-v0.11, over 60 minutes"
    s, why = start.suggestion(repo, "profiles/deepseek-v4.1-flash-pi.toml", SCEN)
    assert s == costcap.Suggestion(3.1, False, "priced") and "we never ran this model" in why


def model_step(repo, tmp_path, rate, answer):  # noqa: F811
    """bg3bench start's model step on a never-run model's profile priced at `rate`, the windmill, cap `answer`."""
    (repo / "profiles" / "never-run-model.toml").write_text(priced(tmp_path, rate).read_text(encoding="utf-8"))
    pick = str([c.path for c in start.choices(repo)[0]].index("profiles/never-run-model.toml") + 1)
    w, t = wizard(repo, tmp_path, [pick, str(start.playable(repo).index(SCEN) + 1), answer, "n"])
    with pytest.raises(start.Stop):  # "n": no key pasted
        start.step_model(w)
    return w, t.out.getvalue()


def test_the_wizard_takes_a_cap_under_a_priced_suggestion(repo, tmp_path):  # noqa: F811
    w, text = model_step(repo, tmp_path, 0.3, "0.5")
    assert "is the suggestion for this profile on fight_act1_windmill (from the profile's prices" in text
    assert ", not a lower limit." in text and w.state["max_cost"] == 0.5


def test_the_wizard_offers_none_by_default_for_a_profile_priced_all_zero(repo, tmp_path):  # noqa: F811
    w, text = model_step(repo, tmp_path, 0, "")
    assert "No suggestion (the profile's prices are all 0): Enter takes none." in text
    assert "max_cost, US dollars (Enter for none): " in text and w.state["max_cost"] == costcap.NONE


def test_floors_lists_each_scenarios_lowest_cap_for_the_measured_models_only(capsys):
    got = costcap.floors(REPO, "bench-v0.13")
    windmill = got["fight_act1_windmill"]
    assert windmill["pi/deepseek-flash"] == 1.4 and windmill["pi/gpt-6-astra"] == 87.7  # a matrix's, then the rule
    assert set(windmill) == set(costcap.rates()["measured"])  # deepseek-v4-pro and the like have no floor
    assert costcap.main(["floors"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["floors"] == got and out["release"] == "bench-v0.13" and out["rates"] == costcap.rates()["source"]


def test_build_rates_keeps_a_models_first_run_when_a_later_one_costs_less_a_minute(tmp_path, capsys):
    doc = {"bench_tag": "b", "suite": "s", "runs": [
        run("a1", "a", 3.0, 600, (60, 600, 600, 0)),       # $0.30 a minute
        run("a2", "a", 1.0, 600, (600, 60, 6000, 0)),      # $0.10 a minute: not the model's highest
    ]}  # fmt: skip
    t = costcap.build_rates(doc, "r.json")
    assert t["measured"] == {"pi/a": {"usd_per_min": 0.3, "run": "a1", "runs": 2}}
    results = tmp_path / "results.json"
    results.write_text(json.dumps(doc))
    assert costcap.main(["rates", str(results)]) == 0  # the CLI prints the same table, named by the file
    assert json.loads(capsys.readouterr().out) == costcap.build_rates(doc, "results.json")


def test_floors_skips_a_profile_that_doesnt_load(monkeypatch):
    load = profiles.load

    def broken_flash(path, *a, **k):
        if Path(path).name == "deepseek-flash.toml":
            raise profiles.ProfileError("broken")
        return load(path, *a, **k)

    monkeypatch.setattr(profiles, "load", broken_flash)
    got = costcap.floors(REPO, "bench-v0.13")
    assert "pi/deepseek-flash" not in got["fight_act1_windmill"] and "pi/gpt-6-astra" in got["fight_act1_windmill"]
