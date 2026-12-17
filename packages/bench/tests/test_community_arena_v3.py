# pyright: basic
"""community-arena-v3: the submitter's cost cap per side (D263-D268, ARENA-V3-CAP.md). The release sets no cap; each
side's cap is at least its player's suggestion (the floor, review M1) or none (half of what budget.json has left), the
match's cap is the two together, recorded in pairing.json, sent with both tickets and checked by R13 against the
server ticket's cap (M2). v1 and v2 keep their release cap. Offline, with test_community_arena's fakes."""

import io
import json
from pathlib import Path

import pytest
from test_community_arena import (
    FLASH,
    PRO,
    REPO,
    FakeRun,
    FakeSite,
    answer,
    checks,
    make_match,
    server_ticket,
)

from bg3bench import arena_play, cli, community_arena, facts
from bg3bench.submission import arena_pack, arena_validate

PKG = Path(__file__).resolve().parent.parent
V2 = community_arena.load(community_arena.release_path("community-arena-v2"))
V3 = community_arena.load(community_arena.release_path("community-arena-v3"))
OPUS = "pi/claude-opus-5-5"
SUGGESTED = {"pi/claude-haiku-5-5": 1.0, OPUS: 3.0, "pi/claude-sonnet-5-5": 1.1, FLASH: 0.5, PRO: 1.0}


# ------------------------------------------------------------------------------------------------------ release


def test_v3_is_v2_on_bench_v0132s_pins_with_no_release_cap_and_doubled_suggestions_per_player():
    v013 = json.loads((PKG / "releases" / "bench-v0.13.json").read_text())
    assert V3.name == "community-arena-v3" and V3.pins == v013["pins"]
    assert V3.pins["code_sha1"] == "3da82e58a610e463e4641835f46c46a10aec31e1"
    assert V3.doc["platform_pins"] == v013["platform_pins"]
    assert V3.max_cost_per_match is None and "expected_cost_per_side" not in V3.doc
    assert V3.doc["suggested_cap_per_side"] == SUGGESTED
    assert {p: V3.suggested_cap(p) for p in V3.players} == SUGGESTED
    assert V3.suggested_cap(community_arena.SCRIPTED_PLAYER) == 0.0
    same = {"schema", "kind", "community", "arena", "arenas", "seeds", "players", "bench_commit", "tickets", "versions"}
    assert {k: V3.doc[k] for k in same} == {k: V2.doc[k] for k in same}  # the same players, digests and served sides
    assert V3.doc["save_zip"] == {**V2.doc["save_zip"], "key": "saves/community-arena-v3/" + V2.doc["save_zip"]["zip"]}
    assert V2.max_cost_per_match == 0.6  # v1 and v2 as released


def test_a_release_without_a_cap_needs_a_suggestion_above_0_for_every_player():
    doc = json.loads(community_arena.release_path("community-arena-v3").read_text())
    assert community_arena.errors(doc) == []
    need = "needs suggested_cap_per_side"
    for bad in (
        {k: v for k, v in doc.items() if k != "suggested_cap_per_side"},
        {**doc, "suggested_cap_per_side": {**SUGGESTED, PRO: 0}},
        {**doc, "suggested_cap_per_side": {k: v for k, v in SUGGESTED.items() if k != PRO}},
        {**doc, "suggested_cap_per_side": {**SUGGESTED, FLASH: True}},
    ):
        assert any(need in e for e in community_arena.errors(bad))
    assert "max_cost_per_match must be > 0" in community_arena.errors({**doc, "max_cost_per_match": 0})[0]


# ------------------------------------------------------------------------------------------------------ the cap


def seats(x="profiles/deepseek-flash.toml", y="profiles/deepseek-v4-pro.toml"):
    return arena_play.seat(x, V3, REPO), arena_play.seat(y, V3, REPO)


def budget(tmp_path, cap, spent=0.0):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "budget.json").write_text(json.dumps({"cap": cap, "spent": spent}))
    return tmp_path


def test_the_match_cap_is_the_two_sides_caps_each_at_least_its_floor(tmp_path):
    x, y = seats()
    assert arena_play.match_cap(V3, (x, y), ["0.5", "$1.25"], tmp_path) == arena_play.MatchCap(
        {"X": 0.5, "Y": 1.25}, 1.75, False
    )
    with pytest.raises(arena_play.ArenaPlayError, match=r"pi/deepseek-flash's cap: \$0\.49 is under the suggested"):
        arena_play.match_cap(V3, (x, y), ["0.49", "1"], tmp_path)
    # D276 b: a floor only for a model bench-v0.11 measured; deepseek-v4-pro's $1.00 is a suggestion only
    assert arena_play.match_cap(V3, (x, y), ["0.5", "0.99"], tmp_path).max_cost == 1.49
    for bad in ("0", "-1", "abc", "nan", "inf"):
        with pytest.raises(arena_play.ArenaPlayError, match="not a number of US dollars above 0, or none"):
            arena_play.match_cap(V3, (x, y), [bad, "1"], tmp_path)
    with pytest.raises(arena_play.ArenaPlayError, match="over \\$1000, the most the site takes"):
        arena_play.match_cap(V3, (x, y), ["999", "2"], tmp_path)


def test_none_is_half_of_what_the_budget_has_left_to_the_cent_and_must_still_reach_the_floor(tmp_path):
    x, y = seats()
    got = arena_play.match_cap(V3, (x, y), ["none", "1"], budget(tmp_path / "a", 10.0, 6.987))
    assert got == arena_play.MatchCap({"X": "none", "Y": 1.0}, 1.5, True)  # (10 - 6.987) / 2 = 1.5065 -> 1.50
    # the floor: X's suggestion (0.50) + Y's cap (1.00); half of 2.98 left is 1.49
    with pytest.raises(arena_play.ArenaPlayError, match=r"\$1\.49, under the \$1\.50 these caps need"):
        arena_play.match_cap(V3, (x, y), ["none", "1"], budget(tmp_path / "b", 10.0, 7.02))
    with pytest.raises(arena_play.ArenaPlayError, match="a cap of none stops at the global budget"):
        arena_play.match_cap(V3, (x, y), ["none", "none"], tmp_path / "c")
    big = arena_play.match_cap(V3, (x, y), ["NONE", "none"], budget(tmp_path / "d", 1e6))
    assert (big.max_cost, big.uncapped) == (arena_play.MAX_MATCH_CAP, True)


def test_a_scripted_side_has_no_floor(tmp_path):
    x = arena_play.seat("scripted", V3, REPO, plumbing=True)
    y = arena_play.seat("profiles/deepseek-flash.toml", V3, REPO)
    assert arena_play.match_cap(V3, (x, y), ["0.01", "0.5"], tmp_path).max_cost == 0.51


def test_a_scripted_sides_suggestion_is_sent_as_null():
    # ARENA-V3-CAP.md 7.1: S is null only for a scripted side; the site answers 400 to any other shape for it
    x = arena_play.seat("scripted", V3, REPO, plumbing=True)
    y = arena_play.seat("profiles/deepseek-flash.toml", V3, REPO)
    assert arena_play.suggested(x, y)["A"] is None
    assert arena_play.suggested(y, x)["B"] is None
    assert arena_play.suggested(x, y)["B"] == {"usd": y.suggestion.usd, "floor": True, "source": "release"}  # pyright: ignore[reportOptionalMemberAccess]


# ------------------------------------------------------------------------------------------------------ pairing


def setup(tmp_path, results, answers, rel=V3, budget_cap=20.0):
    runtime = tmp_path / "runtime"
    (runtime / "sessions").mkdir(parents=True)
    (runtime / "budget.json").write_text(json.dumps({"cap": budget_cap, "spent": 0}))
    run = FakeRun(runtime, results)
    mr = arena_play.MatchRun(rel, REPO, runtime, runtime / "sessions" / "p", run=run, environ={})
    site = FakeSite(answers=answers)
    t = arena_play.ArenaTicketed(mr, site, token=lambda: "tok", values=lambda t: [],  # pyright: ignore[reportArgumentType]
                                 start_beats=lambda tick, s: lambda: None)  # fmt: skip
    return t, site, run, runtime


def test_a_v3_pairing_sends_its_cap_with_both_tickets_records_it_and_plays_with_it(tmp_path):
    t, site, run, runtime = setup(tmp_path, [(0, "wipe"), (0, "wipe")], [answer(1), answer(2)])
    x, y = seats()
    cap = arena_play.match_cap(V3, (x, y), ["0.75", "none"], runtime)  # none: half of $20 -> the match's $10
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append, cap=cap) == 0
    issues = [c[1] for c in site.calls if c[0] == "issue"]
    assert [(i["match"], i["max_cost"], i["uncapped"]) for i in issues] == [(1, 10.0, True), (2, 10.0, True)]
    assert [run.cmds[i][0][run.cmds[i][0].index("--max-cost") + 1] for i in (0, 1)] == ["10", "10"]
    pairing = json.loads((runtime / "sessions" / "p" / "pairing.json").read_text())
    assert (pairing["caps"], pairing["max_cost"], pairing["uncapped"]) == ({"X": 0.75, "Y": "none"}, 10.0, True)
    assert said[0] == "Cap: $10.00 a match, both sides together (none: half of what the budget file has left)"


def test_a_v3_pairing_needs_room_for_both_matches_caps_and_takes_no_ticket_without_it(tmp_path):
    t, site, run, runtime = setup(tmp_path, [], [], budget_cap=3.0)
    x, y = seats()
    cap = arena_play.match_cap(V3, (x, y), ["0.5", "1.25"], runtime)
    with pytest.raises(arena_play.ArenaPlayError, match=r"less than the \$3\.50 a pairing's two matches need"):
        arena_play.play_pairing(t, x, y, "p", say=lambda m: None, cap=cap)
    assert site.calls == [] and run.cmds == []


def test_v3_needs_the_submitters_cap_and_v2_takes_none(tmp_path):
    t, site, _, _ = setup(tmp_path, [], [])
    x, y = seats()
    with pytest.raises(arena_play.ArenaPlayError, match=r"community-arena-v3: give each side's cap \(--cap X Y\)"):
        arena_play.play_pairing(t, x, y, "p", say=lambda m: None)
    t2, site2, _, _ = setup(tmp_path / "v2", [], [], rel=V2)
    with pytest.raises(arena_play.ArenaPlayError, match="the release fixes the cap per match"):
        arena_play.play_pairing(t2, x, y, "p", say=lambda m: None, cap=arena_play.MatchCap({"X": 1, "Y": 1}, 2, False))
    assert site.calls == site2.calls == []


def test_a_v2_tickets_request_names_no_cap(tmp_path):
    t, *_ = setup(tmp_path, [], [], rel=V2)
    job = {"match": 1, "A": arena_play.Seat("x", FLASH, "d", "pi"), "B": arena_play.Seat("y", PRO, "e", "pi"),
           "max_cost": 2.0, "uncapped": False}  # fmt: skip
    assert "max_cost" not in t.cell(job) and "uncapped" not in t.cell(job)


# ------------------------------------------------------------------------------------------------------ bg3bench arena


def arena_cli(tmp_path, argv, *, answers=(), interactive=False, rel=V3):
    asked, out = list(answers), io.StringIO()
    deps = cli.Deps(interactive=lambda: interactive, ask=lambda prompt: (out.write(prompt + "\n"), asked.pop(0))[1],
                    code_digest=lambda repo: rel.pins["code_sha1"], environ={"BG3BENCH_SITE": "http://127.0.0.1:1"})  # fmt: skip
    a = cli.parser().parse_args(["arena", "--pair", "profiles/deepseek-flash.toml", "profiles/deepseek-v4-pro.toml",
                                 "--arena-release", str(community_arena.release_path(rel.name)),
                                 "--runtime", str(budget(tmp_path, 20.0)), *argv])  # fmt: skip
    x, y = seats()
    return cli._arena_cap(a, deps, rel, (x, y), tmp_path, out), out.getvalue()


def test_bg3bench_arena_takes_cap_asks_each_side_at_a_terminal_and_refuses_otherwise(tmp_path):
    cap, _ = arena_cli(tmp_path, ["--cap", "0.6", "none"])
    assert (cap.caps, cap.max_cost, cap.uncapped) == ({"X": 0.6, "Y": "none"}, 10.0, True)
    with pytest.raises(cli.Refused, match="plays with your own cost cap per side") as e:
        arena_cli(tmp_path, [])
    assert e.value.next_step == "pass --cap X_USD Y_USD (or none)"
    # at a terminal: one plain question per side, Enter takes the suggestion, a cap under a floor is asked again
    cap, said = arena_cli(tmp_path, [], answers=["0.4", "", "0.5"], interactive=True)
    assert (cap.caps, cap.max_cost) == ({"X": 0.5, "Y": 0.5}, 1.0)  # v4-pro: never measured, no floor
    assert "Cap for pi/deepseek-flash, US dollars (Enter for 0.50, or none): " in said
    assert "Cap for pi/deepseek-v4-pro, US dollars (Enter for 1.00, or none): " in said
    assert "$0.40 is under the suggested $0.50, the lowest cap allowed" in said
    with pytest.raises(cli.Refused, match=r"\$0\.40 is under the suggested \$0\.50"):
        arena_cli(tmp_path, ["--cap", "0.4", "1"])
    with pytest.raises(cli.Refused, match=r"community-arena-v2 fixes the cap at \$0\.6 a match"):
        arena_cli(tmp_path, ["--cap", "1", "1"], rel=V2)
    assert arena_cli(tmp_path, [], rel=V2)[0] is None


# ------------------------------------------------------------------------------------------------------ R13


def v3_bundle(tmp_path, *, played_cap=1.5, reason="wipe", costs=None):
    m = make_match(tmp_path / "sessions" / "p~m1", release=V3, reason=reason)
    recs = [json.loads(ln) for ln in (m / "facts.jsonl").read_text().splitlines()]
    for r in recs:
        if r.get("ev") == "arena_end":
            r["max_cost"] = played_cap
    (m / "facts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in facts.check(recs)))
    if costs is not None:
        doc = json.loads((m / "arena.json").read_text())
        (m / "arena.json").write_text(json.dumps({**doc, "costs": costs, "max_cost": played_cap}))
    return arena_pack.pack_match(m, tmp_path / "out", V3, plumbing=False).bundle_dir


def r13(bdir, ticket, where="job"):
    return checks(arena_validate.validate(bdir, V3, where=where, submission=False, ticket=ticket))["R13"]


def test_v3_r13_checks_the_cost_against_the_server_tickets_cap(tmp_path):
    bdir = v3_bundle(tmp_path)
    good = server_ticket(bdir) | {"max_cost": 1.5, "uncapped": False}
    assert r13(bdir, good) == (True, "")
    assert r13(bdir, None, where="panel") == (
        None,
        "no server ticket here: the job checks the cost against the ticket's cap",
    )
    assert r13(bdir, {**good, "max_cost": None}) == (False, "the server's ticket names no max_cost")
    assert r13(bdir, {**good, "max_cost": 2.0}) == (False, "the match played with a cap of 1.5, not its ticket's $2")


def test_v3_r13_rejects_a_match_over_its_tickets_cap_unless_it_ended_over_budget(tmp_path):
    over = v3_bundle(tmp_path / "a", played_cap=0.5, costs={"A": 0.4, "B": 0.3})
    t = server_ticket(over) | {"max_cost": 0.5}
    assert r13(over, t) == (
        False,
        "both sides cost $0.7000, over its ticket's $0.5 per match, and the match didn't end over_budget",
    )
    capped = v3_bundle(tmp_path / "b", played_cap=0.5, costs={"A": 0.4, "B": 0.3}, reason="over_budget")
    assert r13(capped, server_ticket(capped) | {"max_cost": 0.5}) == (True, "")


def test_v2_r13_still_reads_the_release_cap_and_never_the_ticket(tmp_path):
    m = make_match(tmp_path / "sessions" / "p~m1", release=V2)
    bdir = arena_pack.pack_match(m, tmp_path / "out", V2, plumbing=False).bundle_dir
    t = server_ticket(bdir) | {"max_cost": 0.000001}
    got = checks(arena_validate.validate(bdir, V2, where="job", submission=False, ticket=t))["R13"]
    assert got == (True, "")


def test_none_with_an_unreadable_budget_file_is_refused_with_its_reason(tmp_path):
    x, y = seats()
    (tmp_path / "budget.json").write_text("{not json")
    with pytest.raises(arena_play.ArenaPlayError, match="budget.json: unreadable"):
        arena_play.match_cap(V3, (x, y), ["none", "1"], tmp_path)
