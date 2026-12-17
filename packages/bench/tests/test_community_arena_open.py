# pyright: basic
"""community-arena-v3 is open to any pi model (D276 c): `open_players` names the prompt and tools every pi side is
served, a player the release doesn't list plays by its own profile (digest recorded, not pinned), its cap's suggestion
is costcap's rule (a floor only for a model bench-v0.11 measured, D276 b), and the client log must name its model (R14,
bench M01's rule, a flag; R15, bench M02's, a reject). v1 and v2 stay closed, with no R14/R15. Offline, with
test_community_arena's fakes."""

import json
import re
from pathlib import Path

import pytest
from test_community_arena import (
    FLASH,
    HAIKU,
    PRO,
    REPO,
    answer,
    checks,
    jsonl,
    make_match,
    match_facts,
    server_ticket,
)
from test_community_arena_v3 import V2, V3, setup

from bg3bench import arena, arena_play, community_arena, costcap
from bg3bench.submission import arena_pack, arena_validate, bundle

NEW = "pi/new-model"  # a model no release lists and bench-v0.11 never ran
DIGEST = "cd" * 32


def test_v3_names_the_sides_every_pi_player_is_served_and_v1_v2_stay_closed():
    op = V3.open_players
    assert op is not None and op["client"] == "pi"
    assert all(e["sides"] == op["sides"] for e in V3.players.values())  # what every listed player is served
    assert V3.player_problem(NEW, DIGEST) is None and V3.player_problem(NEW, None) is None
    assert V3.player_problem("claude/claude-opus-5-5", DIGEST) == (
        "claude/claude-opus-5-5 is not a pi model: community-arena-v3 plays any pi model"
    )
    assert V3.player_problem("pi/", DIGEST) is not None
    assert (
        V3.player_problem(FLASH, "0" * 64)
        == f"{FLASH}: the profile isn't the one community-arena-v3 allows (profile digest differs)"
    )
    v1 = community_arena.load(community_arena.release_path("community-arena-v1"))
    for rel in (v1, V2):
        assert rel.open_players is None
        assert str(rel.player_problem(NEW, DIGEST)).startswith(f"{NEW} is not a player of {rel.name}")


def test_open_players_must_name_both_sides_and_go_with_the_submitters_caps():
    doc = json.loads(community_arena.release_path("community-arena-v3").read_text())
    assert community_arena.errors(doc) == []
    bad = {**doc, "open_players": {"client": "pi", "sides": {"A": doc["open_players"]["sides"]["A"]}}}
    assert "open_players needs a client and sides A and B" in community_arena.errors(bad)[0]
    fixed = {**doc, "max_cost_per_match": 0.6}
    assert "open_players needs the submitter's caps (max_cost_per_match null)" in community_arena.errors(fixed)


# ------------------------------------------------------------------------------------------------------ seat, cap


def test_an_unlisted_measured_model_plays_v3_with_the_rule_on_the_arenas_wall_cap_as_its_floor():
    s = arena_play.seat("profiles/gpt-6-astra-pi.toml", V3, REPO)  # status offline: never played live
    assert (s.player, s.unverified) == ("pi/gpt-6-astra", True)
    assert s.suggestion == costcap.Suggestion(87.7, True, "measured")  # 60 min x 0.486809 x 3 = 87.63
    with pytest.raises(arena_play.ArenaPlayError, match="is not a player of community-arena-v2"):
        arena_play.seat("profiles/gpt-6-astra-pi.toml", V2, REPO)
    flash = arena_play.seat("profiles/deepseek-flash.toml", V3, REPO)
    with pytest.raises(
        arena_play.ArenaPlayError, match=r"pi/gpt-6-astra's cap: \$10\.00 is under the suggested \$87\.70"
    ):
        arena_play.match_cap(V3, (s, flash), ["10", "0.5"], Path("/nonexistent"))


def test_a_model_we_never_ran_and_a_listed_unmeasured_one_have_no_floor(tmp_path):
    new = arena_play.seat("profiles/deepseek-v4.1-flash-pi.toml", V3, REPO)
    pro = arena_play.seat("profiles/deepseek-v4-pro.toml", V3, REPO)
    assert new.suggestion == costcap.Suggestion(3.1, False, "priced")
    assert pro.suggestion == costcap.Suggestion(1.0, False, "release")  # listed, never measured
    assert arena_play.match_cap(V3, (new, pro), ["0.1", "0.2"], tmp_path).max_cost == 0.3
    flash = arena_play.seat("profiles/deepseek-flash.toml", V3, REPO)
    assert flash.suggestion == costcap.Suggestion(0.5, True, "release")


def test_a_v3_ticket_and_pairing_json_carry_each_sides_suggestion_and_an_unlisted_side_plays_unverified(tmp_path):
    t, site, run, runtime = setup(tmp_path, [(2, None)], [answer(1)], budget_cap=200.0)  # match 1 refused by play.py
    x = arena_play.seat("profiles/gpt-6-astra-pi.toml", V3, REPO)
    y = arena_play.seat("profiles/deepseek-flash.toml", V3, REPO)
    cap = arena_play.match_cap(V3, (x, y), ["90", "0.5"], runtime)
    assert arena_play.play_pairing(t, x, y, "p", say=lambda m: None, cap=cap) == 2
    issues = [c[1] for c in site.calls if c[0] == "issue"]
    astra = {"usd": 87.7, "floor": True, "source": "measured"}
    flash = {"usd": 0.5, "floor": True, "source": "release"}
    assert [(i["side_a"], i["suggested"]) for i in issues] == [("pi/gpt-6-astra", {"A": astra, "B": flash})]
    assert t.cell({"match": 2, "A": y, "B": x, "max_cost": 90.5, "uncapped": False})["suggested"] == {
        "A": flash,
        "B": astra,
    }
    assert "--allow-unverified" in run.cmds[0][0]
    pairing = json.loads((runtime / "sessions" / "p" / "pairing.json").read_text())
    assert pairing["suggested"] == {"X": astra, "Y": flash}


# ------------------------------------------------------------------------------------------------------ pack, R06, R14, R15


def message(model, response=None):
    m = {"role": "assistant", "model": model, "api": "openai-completions", "provider": "p"}
    return {"type": "message_end", "message": m | ({"responseModel": response} if response else {})}


def open_match(tmp_path: Path, *, b_log=("new-model", None), a_log=("deepseek-flash", None), served=None, model=None):
    """A v3 match: A FLASH (listed), B NEW (unlisted, its own profile), each side's raw stream naming `*_log`."""
    m = make_match(tmp_path / "sessions" / "p~m1", FLASH, HAIKU, release=V3)
    doc = json.loads((m / "arena.json").read_text())
    side = dict(doc["sides"]["B"])
    side |= {"player": NEW, "profile": "profiles/new-model.toml", "digest": DIGEST, "model": model or "new-model"}
    if served is not None:
        side["manifest"] = {**side["manifest"], "prompt": {"sha256": served, "parts": []}}
    doc["sides"]["B"] = side
    (m / "arena.json").write_text(json.dumps(doc, indent=1) + "\n")
    recs = match_facts({"A": FLASH, "B": NEW})
    for r in recs:
        if r.get("ev") == "arena_end":
            r["max_cost"] = 0.6  # the cap it played with: the server ticket's below (R13)
    (m / "facts.jsonl").write_text(jsonl(recs))
    for s, log in (("A", a_log), ("B", b_log)):
        (m / f"{s}.jsonl").write_text("" if log is None else jsonl([message(*log)] * 3))
        rows = [json.loads(ln) for ln in (m / f"{s}.events.jsonl").read_text().splitlines()]
        init = {
            "v": 1,
            "seq": -1,
            "t": 109.0,
            "src": "client",
            "kind": "init",
            "model": FLASH[3:] if s == "A" else "new-model",
        }
        (m / f"{s}.events.jsonl").write_text(jsonl([init, *rows]))
    t = json.loads((m / "ticket.json").read_text())
    t["cell"]["side_b"] = NEW
    (m / "ticket.json").write_text(json.dumps(t))
    return m


def verdict(bdir, rel=V3):
    players = json.loads((bdir / bundle.ENVELOPE).read_text())["players"]
    server = server_ticket(bdir, side_a=players["A"], side_b=players["B"], max_cost=0.6)
    return arena_validate.validate(bdir, rel, where="job", submission=False, ticket=server)


def test_an_unlisted_side_packs_with_its_model_log_and_passes_r06_r14_r15(tmp_path):
    p = arena_pack.pack_match(open_match(tmp_path), tmp_path / "out", V3)
    mi = p.envelope["model_identity"]
    assert mi["B"]["model_ids"] == {"new-model": 3} and mi["A"]["model_ids"] == {"deepseek-flash": 3}
    assert mi["B"]["source"] == "logged" and mi["B"]["requested"] == {"new-model": 3}
    v = verdict(p.bundle_dir)
    c = checks(v)
    assert (c["R06"], c["R14"], c["R15"]) == ((True, ""), (True, ""), (True, ""))
    assert v.accepted and v.as_json()["flags"] == []


def test_r14_flags_a_side_whose_log_names_another_model_or_an_unlisted_side_with_no_log(tmp_path):
    other = arena_pack.pack_match(
        open_match(tmp_path / "a", b_log=("new-model", "other-model")), tmp_path / "a" / "o", V3
    )
    v = verdict(other.bundle_dir)
    ok, why = checks(v)["R14"]
    assert ok is False and why.startswith("side B: the manifest says 'new-model', the log other-model x3")
    assert v.accepted and v.as_json()["flags"] == ["model_unconfirmed"]  # a flag: the site counts no pairing with it
    nolog = arena_pack.pack_match(open_match(tmp_path / "b", b_log=None), tmp_path / "b" / "o", V3)
    ok, why = checks(verdict(nolog.bundle_dir))["R14"]
    assert ok is False and "side B (pi/new-model): no model log in the bundle (model_identity missing)" in why
    listed = arena_pack.pack_match(open_match(tmp_path / "c", a_log=None), tmp_path / "c" / "o", V3)
    ok, why = checks(verdict(listed.bundle_dir))["R14"]
    assert ok is None and why.startswith("side A (pi/deepseek-flash): no model log")  # its digest pins the model


def test_r15_rejects_a_model_identity_block_edited_after_packing(tmp_path):
    p = arena_pack.pack_match(open_match(tmp_path), tmp_path / "out", V3)
    env = json.loads((p.bundle_dir / bundle.ENVELOPE).read_text())
    env["model_identity"]["B"]["requested"] = {"other-model": 3}
    env["model_identity"]["B"]["model_ids"] = {"other-model": 3}
    (p.bundle_dir / bundle.ENVELOPE).write_bytes(bundle.canonical_bytes(env))
    v = verdict(p.bundle_dir)
    ok, why = checks(v)["R15"]
    assert ok is False and why.startswith("side B: model_identity says the client asked for other-model")
    assert not v.accepted


def test_r06_holds_an_unlisted_side_to_its_profiles_model_and_open_players_prompt(tmp_path):
    for i, (kw, why) in enumerate((
        ({"model": "renamed"}, "side B: pi/new-model isn't the model its profile names, or no profile digest"),
        ({"served": "ee" * 32}, "side B: pi/new-model was served another prompt than the release's"),
    )):  # fmt: skip
        m = open_match(tmp_path / str(i), **kw)
        with pytest.raises(arena_pack.PackError, match=f"refused, {re.escape(why)}$"):
            arena_pack.pack_match(m, tmp_path / str(i) / "o", V3)


def test_a_v2_bundle_and_verdict_stay_as_released(tmp_path):
    m = make_match(tmp_path / "sessions" / "p~m1", FLASH, PRO, release=V2)
    p = arena_pack.pack_match(m, tmp_path / "out", V2)
    assert "model_identity" not in p.envelope
    codes = [c["code"] for c in verdict(p.bundle_dir, V2).as_json()["checks"]]
    assert codes == [f"R{i:02d}" for i in range(1, 14)]


def test_ratings_take_players_never_seen_before(tmp_path):
    grades = []
    for i, sides in enumerate(({"A": NEW, "B": FLASH}, {"A": FLASH, "B": NEW}), 1):
        files = {"facts.jsonl": jsonl(match_facts(sides)).encode()}
        grades.append(arena_pack.grade(files, V3, 2031) | {"pairing": "p1", "match": i})
    r = arena.results(grades, seed=1, b=50, min_pairings=1)
    assert {row["player"] for row in r["models"]} == {NEW, FLASH}


def test_r14_rejects_a_v3_bundle_packed_without_model_identity():
    ok, why = arena_validate.r14_model({"players": {"A": FLASH, "B": "pi/new-model"}}, V3)
    assert ok is False and why == "bundle.json has no model_identity: pack the match with this release's bg3bench"


def test_r13_holds_a_crashed_v3_match_to_its_tickets_cap_without_an_arena_end():
    # a crashed match has no facts.jsonl to read the played cap from: only the cost is held to the ticket's
    usage = b'{"kind": "usage", "cost_usd": 0.4}\n'
    raw = {"A.events.jsonl": usage, "B.events.jsonl": usage}
    env = {"crashed": True}
    assert arena_validate.r13_cost(raw, env, {}, V3, {"max_cost": 1.0}) == (True, "")
    ok, why = arena_validate.r13_cost(raw, env, {}, V3, {"max_cost": 0.5})
    assert ok is False and why.startswith("both sides cost $0.8000, over its ticket's $0.5 per match")
