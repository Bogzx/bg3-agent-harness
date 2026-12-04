"""bg3bench.validity: the V01-V05 checks on trimmed real v0.11 run logs (fixtures/validity/README.md)."""

import json
from pathlib import Path
from typing import Any

import pytest

from bg3bench import validity

FX = Path(__file__).resolve().parent / "fixtures" / "validity"
Json = dict[str, Any]


def rows(path: Path) -> list[Json]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load(sub: str) -> tuple[dict[str, list[Json]], list[Json], Json]:
    d = FX / sub
    events = {p.name: rows(p) for p in sorted(d.glob("S*.events.jsonl"))}
    return events, rows(d / "facts.jsonl"), json.loads((d / "manifest.json").read_text())


def by_code(results: list[validity.CheckResult]) -> dict[str, validity.CheckResult]:
    return {r.check: r for r in results}


# ---- the entry point --------------------------------------------------------------------------------------------


def test_check_run_returns_the_five_codes_in_order_and_v01_not_run_without_a_summary():
    events, facts, manifest = load("h9-night")
    res = validity.check_run(events, facts, manifest, None)
    assert [r.check for r in res] == list(validity.CHECKS) == ["V01", "V02", "V03", "V04", "V05"]
    assert res[0].verdict == "not_run" and "no pack-time summary" in res[0].detail
    assert all(r.cap_s == 2700.0 for r in res)
    j = res[2].as_json()
    assert set(j) == {"check", "verdict", "cost_s", "cost_pct", "cap_s", "evidence", "detail"}
    assert j["evidence"][0] == {
        "file": "S001.events.jsonl",
        "line": 12,
        "text": "long_rest called (refused 5x in a row)",
    }


def test_cap_seconds_reads_the_manifest_caps():
    assert validity.cap_seconds({"caps": {"run_hours": 0.75}}) == 2700.0
    assert validity.cap_seconds({"caps": {}}) == 0.0
    assert validity.cap_seconds({}) == 0.0


# ---- V03 stuck stretches ----------------------------------------------------------------------------------------


def test_v03_h9_night_is_reported_at_its_net_share_under_the_line():
    # day-haiku act3_gold_max r001: long_rest refused 5x under Orin's note, released at 413 s. The hand review: 9.77 %
    # net (a working long rest ~10 s).
    events, facts, manifest = load("h9-night")
    v03 = by_code(validity.check_run(events, facts, manifest, None))["V03"]
    assert v03.verdict == "ok"
    assert v03.cost_s == 264.0 and v03.cost_pct == 9.78
    assert "long_rest refused 5x from 138.9 s to 413.1 s (released by long_rest)" in v03.detail
    assert [(e.file, e.line) for e in v03.evidence] == [
        ("S001.events.jsonl", 12),
        ("S001.events.jsonl", 14),
        ("S001.events.jsonl", 56),
    ]
    assert by_code(validity.check_run(events, facts, manifest, None, threshold_pct=9.7))["V03"].verdict == "suspected"


def test_v03_and_v05_flag_the_h9_night_on_a_shorter_cap():
    events, facts, _ = load("h9-night")
    res = by_code(validity.check_run(events, facts, {"caps": {"run_hours": 0.5}}, None))
    assert res["V03"].verdict == "suspected" and res["V03"].cost_pct == 14.67
    assert res["V05"].verdict == "suspected" and res["V05"].cost_s == 264.0


def _refusal_run(release_result_s: float) -> dict[str, list[Json]]:
    """3 refusals of 100 s each, back to back from 100 s, then a working call 10 s long ending at release_result_s."""
    ev: list[Json] = [{"t": 1000.0, "kind": "session_start"}]
    for i, (a, b) in enumerate([(100.0, 200.0), (200.0, 300.0), (300.0, 400.0)]):
        ev += [
            {"t": 1000.0 + a, "kind": "tool_call", "tool": "long_rest", "call_id": f"c{i}"},
            {"t": 1000.0 + b, "kind": "tool_result", "tool": "long_rest", "call_id": f"c{i}", "is_error": True,
             "text": f"long_rest: FAILED — the night at camp didn't end (try {i})"},
        ]  # fmt: skip
    ev += [
        {"t": 1000.0 + release_result_s - 10.0, "kind": "tool_call", "tool": "long_rest", "call_id": "ok"},
        {"t": 1000.0 + release_result_s, "kind": "tool_result", "tool": "long_rest", "call_id": "ok", "text": "done"},
    ]
    return {"S001.events.jsonl": ev}


def test_v03_threshold_is_more_than_10_percent_not_equal():
    # net = (470 - 100) - 10 = 360 s = exactly 10 % of 3600 s: not suspected; 0.1 s more is.
    manifest = {"caps": {"run_hours": 1.0}}
    at = by_code(validity.check_run(_refusal_run(470.0), [], manifest, None))["V03"]
    assert (at.cost_s, at.cost_pct, at.verdict) == (360.0, 10.0, "ok")
    over = by_code(validity.check_run(_refusal_run(470.1), [], manifest, None))["V03"]
    assert (over.cost_s, over.verdict) == (360.1, "suspected")


def test_v03_play_between_tries_is_not_time_lost():
    # night-luna act1_level_3 r003: fast_travel refused 3x ("can't fast travel now", ~30 s each) from 561 s, released
    # at 1530 s; between the tries the model travelled, looted, camped and fought. Only the gaps where it went straight
    # back to a refused action count; the whole stretch would be 968 s = 26.9 % of the hour.
    events, facts, manifest = load("play-between-tries")
    f = [x for x in validity.stuck_stretches(events, validity.run_start(events, facts)) if x.excluded is None]
    assert len(f) == 1 and f[0].dur_s == 968.6
    assert f[0].cost_s == 259.3 and "blocked 259.9 s, play between tries not counted 708.7 s" in f[0].note
    v03 = by_code(validity.check_run(events, facts, manifest, None))["V03"]
    assert (v03.verdict, v03.cost_pct) == ("ok", 7.2)


def test_blocked_time_counts_gaps_up_to_four_tries():
    # tries at 0, 30, 60 (30 s each), then 300 (a 240-s gap of other play), stretch ends at 330
    assert validity.blocked_time([0.0, 30.0, 60.0, 300.0], 0.0, 330.0, 30.0) == 90.0
    assert validity.blocked_time([0.0, 30.0, 60.0, 180.0], 0.0, 210.0, 30.0) == 210.0  # 120 s = 4 tries: counted


def test_v03_refusals_answered_at_once_are_the_models_play():
    # day-haiku crash_site_grove r001: move_to "beyond movement" 3x, each answered in ~0.3 s.
    events, facts, manifest = load("quick-refusals")
    f = validity.stuck_stretches(events, validity.run_start(events, facts))
    assert len(f) == 1 and f[0].excluded and "refused at once" in f[0].excluded
    v03 = by_code(validity.check_run(events, facts, manifest, None))["V03"]
    assert v03.verdict == "ok" and v03.cost_s == 0.0 and "excluded 1" in v03.detail


def test_v03_a_stretch_open_at_the_runs_end_is_suspected_whatever_its_cost():
    ev = _refusal_run(470.0)["S001.events.jsonl"][:-2]  # drop the release: the run ends on the third refusal
    v03 = by_code(validity.check_run({"S001.events.jsonl": ev}, [], {"caps": {"run_hours": 10.0}}, None))["V03"]
    assert v03.verdict == "suspected" and "open at the run's end" in v03.detail


# ---- V01 lost party turns ---------------------------------------------------------------------------------------


def test_summarize_keeps_party_turns_the_fight_went_on_after():
    summary = validity.summarize(FX / "lost-turns")
    assert summary["schema"] == "validity.v1"
    assert [t["src"] for t in summary["party_turns"]] == [
        "S001.metrics.jsonl:1",
        "S001.metrics.jsonl:35",
        "S001.metrics.jsonl:58",
        "S001.metrics.jsonl:67",
    ]
    assert set(summary["party_turns"][0]) == {"t0", "t1", "who", "src"}
    assert set(summary["sources"]) == {"S001.metrics.jsonl"}


def test_summarize_rows_drops_a_fights_last_turn_and_loading_samples():
    m = {"S001.metrics.jsonl": [
        {"type": "sample", "t": 1.0, "combat": True, "pturn": True},
        {"type": "sample", "t": 2.0, "combat": True, "pturn": False},  # the fight goes on: turn kept
        {"type": "sample", "t": 3.0, "combat": True, "pturn": True, "load": True},  # loading: ignored
        {"type": "sample", "t": 4.0, "combat": True, "pturn": True},
        {"type": "sample", "t": 5.0, "combat": False},  # the fight ended: its last turn is not a lost-turn span
        {"type": "tool", "t": 6.0},
    ]}  # fmt: skip
    assert validity.summarize_rows(m)["party_turns"] == [
        {"t0": 1.0, "t1": 2.0, "who": None, "src": "S001.metrics.jsonl:1"}
    ]


def test_v01_death_save_turns_are_excluded_by_the_facts():
    # day-opus-moonrise r001: Tav's and Karlach's turns at 635.2 s and 658.7 s, both down (party_down facts). The
    # result after them lists "turn e6 / turn e4 / turn e5; e3" with "now e5's and e3's turn": Shadowheart's turn was
    # still going when it came, and her earlier turn had ended before enemies' turns, so she owns neither span.
    events, facts, manifest = load("lost-turns")
    v01 = by_code(validity.check_run(events, facts, manifest, validity.summarize(FX / "lost-turns")))["V01"]
    assert v01.verdict == "ok"
    assert "excluded 2: 635.2 s: turn of e6 Tav down since 620.9 s (facts party_down, not revived); e4" in v01.detail
    assert "658.7 s: turn of e6 Tav down since 620.9 s" in v01.detail
    assert "e5" not in v01.detail


def test_v01_downed_member_read_from_the_tool_results():
    # day-sol act3_gold_max r001: downed Wyll's turn at 2579.5 s; no party_down fact near it, the result text says so.
    events, facts, manifest = load("lost-turn-text")
    start = validity.run_start(events, facts)
    downs = [f["t"] - start for f in facts if f.get("ev") in ("party_down", "downed")]
    assert downs == [pytest.approx(2541.7, abs=0.1)]  # 38 s before the turn: outside the 30-s window
    v01 = by_code(validity.check_run(events, facts, manifest, validity.summarize(FX / "lost-turn-text")))["V01"]
    assert v01.verdict == "ok"
    assert "turn of e2 could not act: 'e2 Wyll +Downed -Threatened' (S001.events.jsonl:5)" in v01.detail


def test_v01_flags_the_turn_when_the_data_cannot_tell():
    events, facts, manifest = load("lost-turns")
    no_downs = [f for f in facts if f.get("ev") not in ("party_down", "downed")]
    no_text = {k: [{**r, "text": ""} for r in v] for k, v in events.items()}
    v01 = by_code(validity.check_run(no_text, no_downs, manifest, validity.summarize(FX / "lost-turns")))["V01"]
    assert v01.verdict == "suspected"
    assert v01.detail.startswith("2 party turns with no agent action")
    assert ("S001.metrics.jsonl", 35) in [(e.file, e.line) for e in v01.evidence]


@pytest.mark.parametrize(
    ("text", "state"),
    [
        ("e2 Wyll +Downed -Threatened", "Downed"),
        ("DISABLED e2 Tav: Sleeping (2 turns): cannot act", "Sleeping"),
        ("combat: e5 Tav ... +Surprised", "Surprised"),
        ("e4 Karlach party init 3 hp 0% downed", "hp 0%"),
    ],
)
def test_v01_states_that_keep_a_member_from_acting(text: str, state: str):
    found = validity._cant_act("e2" if "e2" in text else ("e5" if "e5" in text else "e4"), text)  # pyright: ignore[reportPrivateUsage]
    assert found is not None and state in found
    assert validity._cant_act("e9", text) is None  # pyright: ignore[reportPrivateUsage]


def test_v01_the_harness_saying_a_member_is_not_downed_does_not_excuse_its_turn():
    text = "e2 Wyll is at 0 HP without the Downed status (no death saving throws): the game kept its turn open"
    assert validity._cant_act("e2", text) is None  # pyright: ignore[reportPrivateUsage]


# ---- V02 tool faults --------------------------------------------------------------------------------------------


def test_v02_ui_busy_is_ours_and_a_command_the_model_named_is_not():
    # sol-bench act3_gold_max r001: ui_action "no command 'help'" (the model's) at 120 s, flee "UI busy" at 2785 s.
    events, facts, manifest = load("tool-faults")
    f = validity.tool_faults(events, validity.run_start(events, facts))
    assert [(x.kind, x.at_s) for x in f] == [("ui_busy", 2784.8)]
    v02 = by_code(validity.check_run(events, facts, manifest, None))["V02"]
    assert (
        v02.verdict == "ok"
        and v02.cost_s == 0.2
        and ("S001.events.jsonl", 13) in [(e.file, e.line) for e in v02.evidence]
    )


@pytest.mark.parametrize(
    ("tool", "text", "kinds"),
    [
        ("move_to", "move_to: INTERRUPTED — stuck: the character kept using the same item", ["nav_stuck"]),
        ("lockpick", "lockpick: FAILED — the right-click menu had no such entry", ["ui_missing"]),
        ("get_status", "bridge disconnected", ["bridge_or_internal"]),
        ("trade", "trade: TIMEOUT after 30 s", ["tool_timeout"]),
        ("wait_for", "wait_for: TIMEOUT — still not your turn", []),
        ("ui_action", "FAILED: no command 'help' on gui::DCCrossplayNotifications", []),
        ("get_party", "Tool get_party not found", ["tool_missing"]),
        ("made_up", "Tool made_up not found", []),
        ("move_to", "move_to: FAILED — no walkable path there", []),
    ],
)
def test_v02_fault_kinds(tool: str, text: str, kinds: list[str]):
    assert validity.fault_kinds(tool, text, run_tools={"get_party"}) == kinds


def test_v02_unanswered_call_costs_to_its_session_end_unless_the_runner_stopped_it():
    ev: list[Json] = [
        {"t": 100.0, "kind": "session_start"},
        {"t": 110.0, "kind": "tool_call", "tool": "get_status", "call_id": "a"},
        {"t": 400.0, "kind": "session_end", "detail": {"reason": "exited", "exit": 1}},
    ]
    f = validity.tool_faults({"S001.events.jsonl": ev}, 100.0)
    assert [(x.kind, x.at_s, x.cost_s, x.open_at_end) for x in f] == [("unanswered", 10.0, 290.0, True)]
    stopped = [*ev[:2], {"t": 400.0, "kind": "session_end", "detail": {"reason": "milestone", "exit": -2}}]
    assert validity.tool_faults({"S001.events.jsonl": stopped}, 100.0) == []
    v02 = by_code(validity.check_run({"S001.events.jsonl": ev}, [], {"caps": {"run_hours": 1.0}}, None))["V02"]
    assert v02.verdict == "suspected"  # open at the run's end, though 290 s is 8 % of the cap


def test_v02_a_call_of_a_message_that_ended_in_a_stream_error_never_ran():
    # night-luna fight_act2_balthazar r002, 69.4 s: get_status, then its message's usage and a WebSocket error. pi runs
    # no tool of a message that ended in an error, so the call has no result by design: not a hang on our side.
    events, facts, manifest = load("stream-error")
    start = validity.run_start(events, facts)
    assert [e["kind"] for e in events["S001-c1.events.jsonl"][2:5]] == ["tool_call", "usage", "error"]
    assert [x.kind for x in validity.tool_faults(events, start)] == []
    v02 = by_code(validity.check_run(events, facts, manifest, None))["V02"]
    assert v02.verdict == "ok" and "unanswered" not in v02.detail


@pytest.mark.parametrize(
    "end",
    [
        {"t": 110.0, "kind": "error", "text": "WebSocket error"},
        {"t": 110.0, "kind": "result", "subtype": "aborted", "is_error": True},
    ],
)
def test_v02_calls_of_an_errored_or_aborted_message_are_not_unanswered(end: Json):
    ev: list[Json] = [
        {"t": 100.0, "kind": "session_start"},
        {"t": 110.0, "kind": "text", "text": "checking"},
        {"t": 110.0, "kind": "tool_call", "tool": "get_status", "call_id": "a"},
        {"t": 110.0, "kind": "tool_call", "tool": "look", "call_id": "b"},
        {"t": 110.0, "kind": "usage"},
        end,
        {"t": 400.0, "kind": "session_end", "detail": {"reason": "exited", "exit": 1}},
    ]
    assert validity.tool_faults({"S001.events.jsonl": ev}, 100.0) == []


@pytest.mark.parametrize(
    "late",
    [
        {"t": 310.0, "kind": "error", "text": "WebSocket error"},
        {"t": 310.0, "kind": "result", "subtype": "aborted", "is_error": True},
    ],
)
def test_v02_an_error_or_abort_long_after_the_message_does_not_close_its_calls(late: Json):
    # pi writes a failed message's usage and its error (or the abort) in one burst; a closing row 200 s later belongs to
    # something else, and the call the client sent stays unanswered
    ev: list[Json] = [
        {"t": 110.0, "kind": "tool_call", "tool": "get_status", "call_id": "a"},
        {"t": 110.0, "kind": "usage"},
        late,
        {"t": 400.0, "kind": "session_end", "detail": {"reason": "exited", "exit": 1}},
    ]
    f = validity.tool_faults({"S001.events.jsonl": ev}, 100.0)
    assert [(x.kind, x.at_s) for x in f] == [("unanswered", 10.0)]


def test_v02_a_call_whose_message_ended_normally_stays_unanswered():
    # the error comes after the call's own message (a later message failed): the call was sent and got no result
    ev: list[Json] = [
        {"t": 110.0, "kind": "tool_call", "tool": "get_status", "call_id": "a"},
        {"t": 110.0, "kind": "usage"},
        {"t": 115.0, "kind": "tool_call", "tool": "look", "call_id": "b"},
        {"t": 115.0, "kind": "usage"},
        {"t": 115.0, "kind": "tool_result", "tool": "look", "call_id": "b", "text": "ok"},
        {"t": 120.0, "kind": "usage"},
        {"t": 120.0, "kind": "error", "text": "WebSocket error"},
        {"t": 400.0, "kind": "session_end", "detail": {"reason": "exited", "exit": 1}},
    ]
    f = validity.tool_faults({"S001.events.jsonl": ev}, 100.0)
    assert [(x.kind, x.at_s) for x in f] == [("unanswered", 10.0)]


def test_v02_a_call_over_the_hang_limit_is_hung():
    ev: list[Json] = [
        {"t": 0.0, "kind": "tool_call", "tool": "travel_to", "call_id": "a"},
        {"t": 130.0, "kind": "tool_result", "tool": "travel_to", "call_id": "a", "text": "travel_to: done"},
    ]
    assert [(x.kind, x.cost_s) for x in validity.tool_faults({"S001.events.jsonl": ev}, 0.0)] == [("hung", 130.0)]


# ---- V04 pauses and V05 ----------------------------------------------------------------------------------------


def test_v04_game_clock_standing_still_is_a_pause():
    # day-sol act1_gold_max r001 facts, game clock held still for 30 s by hand (no v0.11 run had a game pause).
    _, facts, manifest = load("pause")
    v04 = by_code(validity.check_run({}, facts, manifest, None))["V04"]
    assert (v04.cost_s, v04.verdict) == (30.0, "ok")
    assert [(e.file, e.line) for e in v04.evidence] == [("facts.jsonl", 3), ("facts.jsonl", 4)]
    assert by_code(validity.check_run({}, facts, {"caps": {"run_hours": 0.05}}, None))["V04"].verdict == "suspected"


def test_v05_counts_overlapping_faults_once_and_stops_at_the_deciding_moment():
    f = [
        validity.Finding("a", 10.0, 50.0, 50.0, ()),
        validity.Finding("b", 40.0, 30.0, 30.0, ()),  # overlaps a: 10-70
        validity.Finding("c", 100.0, 50.0, 50.0, ()),
    ]
    assert validity.time_lost(f) == 110.0
    assert validity.time_lost(f, until_s=120.0) == 80.0
    game_over = [{"t": 1120.0, "ev": "game_over"}, {"kind": "mark", "mark": "run_start", "t": 1000.0}]
    v05 = by_code(validity.check_run(_refusal_run(470.0), game_over, {"caps": {"run_hours": 1.0}}, None))["V05"]
    assert v05.cost_s == 20.0 and "deciding moment" in v05.detail  # stretch from 100 s, cut at 120 s


# ---- V01 review probes P0-P6 (2026-12-03) --------------------------------------------------------------------------

_SPAN = [{"t0": 100.0, "t1": 130.0, "who": None, "src": "S001.metrics.jsonl:9"}]
_RUN_START = {"kind": "mark", "mark": "run_start", "t": 0.0}


def _ev(t: float, kind: str, **kw: object) -> Json:
    return {"t": float(t), "kind": kind, **kw}


def _call(t0: float, t1: float, tool: str, text: str, cid: str) -> list[Json]:
    return [_ev(t0, "tool_call", tool=tool, call_id=cid), _ev(t1, "tool_result", tool=tool, call_id=cid, text=text)]


def _v01(events: list[Json], facts: tuple[Json, ...] = ()) -> validity.CheckResult:
    summary = {"schema": "validity.v1", "party_turns": _SPAN}
    return validity.check_run(
        {"S001.events.jsonl": events}, [_RUN_START, *facts], {"caps": {"run_hours": 1.0}}, summary
    )[0]


_E2_TURN = _call(80, 95, "wait_for", "now e2's turn\nYOUR ACTIONS (e2) NOW Action 1/1", "a")


def test_v01_probe_control_a_lost_turn_with_nothing_to_excuse_it_is_suspected():
    assert _v01(_E2_TURN).verdict == "suspected"


def test_v01_another_members_party_down_does_not_excuse_the_owners_turn():  # P1 (A3)
    assert _v01(_E2_TURN, ({"t": 80.0, "ev": "party_down", "name": "Karlach"},)).verdict == "suspected"


def test_v01_the_owners_own_party_down_excuses_its_turn():
    named = _call(60, 70, "get_combat_state", "e2 Wyll party init 3 hp 40%", "n")
    r = _v01(named + _E2_TURN, ({"t": 80.0, "ev": "party_down", "name": "Wyll"},))
    assert r.verdict == "ok" and "Wyll" in r.detail
    revived = ({"t": 80.0, "ev": "party_down", "name": "Wyll"}, {"t": 90.0, "ev": "revived", "name": "Wyll"})
    assert _v01(named + _E2_TURN, revived).verdict == "suspected"  # back up before the turn: a normal turn


def test_v01_party_down_excuses_any_turn_when_no_owner_can_be_named():
    anon = _call(80, 95, "wait_for", "still waiting for my_turn", "a")
    assert _v01(anon, ({"t": 80.0, "ev": "party_down", "name": "Karlach"},)).verdict == "ok"


def test_v01_a_removed_downed_status_is_not_a_state():  # P2 (A1)
    old = _call(-15, -12, "get_combat_state", "e2 Wyll party hp 0% downed", "o")
    heal = _call(
        40, 45, "use_ability", "use_ability e4 Shadowheart: Healing Word on e2 Wyll -> e2 Wyll HP 9/40 -Downed", "h"
    )
    assert _v01(old + heal + _E2_TURN).verdict == "suspected"
    removed = _call(40, 45, "wait_for", "EVENTS\n  status_removed e2 Wyll: Downed", "r")
    assert _v01(_call(30, 32, "x", "e2 Wyll +Downed", "d") + removed + _E2_TURN).verdict == "suspected"


def test_v01_a_state_after_the_turn_does_not_excuse_it():  # P3 (A2)
    after = _call(135, 150, "wait_for", "EVENTS\n  turn e298 Fist: Attack\n  e2 Wyll +Downed", "x")
    assert _v01(_E2_TURN + after).verdict == "suspected"


def test_v01_another_creatures_state_on_the_same_line_is_not_the_owners():  # P4 (A1)
    same = _call(80, 95, "wait_for", "now e2's turn\nEVENTS e2 Wyll hit e298 Fist; e298 Fist downed", "a")
    r = _v01(same)
    assert r.verdict == "suspected" and "turn owner: e2" in r.detail
    assert validity._turn_owners("now e5's and e3's turn (shared turn group)") == ["e5", "e3"]  # pyright: ignore[reportPrivateUsage]
    nosemi = _call(80, 95, "wait_for", "now e2's turn\nEVENTS e2 Wyll hit e298 Fist +Downed", "a")
    assert _v01(nosemi).verdict == "suspected"


def test_v01_the_next_members_state_does_not_excuse_the_owners_turn():  # P5 (A2)
    nxt = _call(135, 150, "wait_for", "now e5's turn\ne5 Tav hp 0% downed", "x")
    assert _v01(_E2_TURN + nxt).verdict == "suspected"


_E4_DOWN = _call(60, 70, "get_combat_state", "e2 Wyll party init 3 hp 40%\ne4 Karlach party init 2 hp 0% downed", "k")
_ENEMY_TURN = _call(96, 97, "wait_for", "EVENTS\n  turn e298 Fist: Attack", "f")
_AFTER = _call(
    135,
    150,
    "wait_for",
    "now e2's turn\nYOUR ACTIONS (e2) NOW\nEVENTS\n  turn e4\n  roll_result roller=e4\n  turn e2",
    "x",
)


def test_v01_a_death_save_turn_between_turns_is_not_owned_by_the_neighbours():
    # e2's turn (80 s) ends, an enemy's turn follows (97 s), then downed e4's death-save turn (the span), then e2's
    # turn again, still going when the next result comes (150 s). e2 owns neither end of the span.
    assert _v01(_E4_DOWN + _E2_TURN + _ENEMY_TURN + _AFTER).verdict == "ok"


def test_v01_the_owner_named_before_the_turn_stays_while_no_other_turn_came():
    assert _v01(_E4_DOWN + _E2_TURN + _AFTER).verdict == "suspected"  # no enemy turn between: e2 may own the span


def test_v01_a_member_whose_turn_is_not_the_current_one_after_the_turn_stays_an_owner():
    after = _call(135, 150, "wait_for", "now e5's turn\nEVENTS\n  turn e2\n  turn e298 Fist\n  turn e5", "x")
    assert _v01(_E4_DOWN + _ENEMY_TURN + after).verdict == "suspected"  # e2's turn is listed and over: e2 owns it


def test_v01_the_owners_name_comes_from_the_whole_session():
    # day-sol act3_gold_max r001 at 2579.5 s: the owner e5 is down by the facts (party_down "Tav"), and the last result
    # that gives "e5 Tav" came 190 s before the turn
    named = _call(-95, -90, "get_combat_state", "e5 Tav party init 9 hp 20%", "n")
    r = _v01(named + _call(80, 95, "wait_for", "now e5's turn", "a"), ({"t": 60.0, "ev": "party_down", "name": "Tav"},))
    assert r.verdict == "ok" and "e5 Tav down since 60.0 s" in r.detail


def test_v01_the_owners_applied_state_before_or_in_the_turn_excuses_it():
    for text in ("e2 Wyll +Downed -Threatened", "DISABLED e2 Wyll: Sleeping (2 turns): cannot act",
                 "status_applied e2 Wyll: Surprised", "e2 Wyll party init 3 hp 0% downed"):  # fmt: skip
        r = _v01(_call(60, 70, "wait_for", text, "s") + _E2_TURN)
        assert r.verdict == "ok", text
    inside = _call(110, 112, "get_combat_state", "e2 Wyll party init 3 hp 0% downed", "i")
    assert _v01(_E2_TURN + inside).verdict == "ok"


def test_v01_a_turn_after_the_deciding_moment_is_not_counted():  # P6 (A7)
    r = _v01(_E2_TURN, ({"t": 50.0, "ev": "game_over"},))
    assert r.verdict == "ok" and "deciding moment" in r.detail


def test_summarize_reads_resumed_sessions_metrics(tmp_path: Path):  # P8 (A4)
    rows = [
        {"type": "sample", "t": t, "combat": True, "pturn": p}
        for t, p in [(1, True), (2, False), (3, True), (4, False)]
    ]
    (tmp_path / "S001-r1.metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "S001.notmetrics.jsonl").write_text("")
    s = validity.summarize(tmp_path)
    assert [t["src"] for t in s["party_turns"]] == ["S001-r1.metrics.jsonl:1", "S001-r1.metrics.jsonl:3"]
    assert set(s["sources"]) == {"S001-r1.metrics.jsonl"}
    assert validity.METRICS.fullmatch("S001-c2.metrics.jsonl") and not validity.METRICS.fullmatch("S1.metrics.jsonl")
