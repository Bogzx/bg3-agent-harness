"""Automatic validity checks: faults on OUR side (harness, mod, bridge, recorder, runner) in one run's logs.

Outcome-blind: no check reads the grade, the result or the score. A suspected check means "harness fault suspected,
goes to review", never a pass or a fail of the scenario. The model's own thinking time and its bad play are never
faults: a refusal of a call the model got wrong is the model's, a long model turn is the model's.

Inputs are parsed JSONL rows: the bundle's events logs ({file name: rows in file order}, line = index + 1), its
facts.jsonl, its manifest, and the pack-time summary validity.json (`summarize_rows` / `summarize`: the party-turn
spans from the raw activity samples, which a bundle does not ship). Times in details
are seconds from the run start (facts mark run_start, else the first event).

- V01 `lost_party_turns`: a party turn (summary span: in combat, a party member can act, and the fight went on after
  it) in which the agent started no acting call (any tool but the reads and wait_for, from 2 s before the span to its
  end, or a call still running when it began). Excluded when the logged data shows
  the turn's member could not act: down (death saving throws), asleep, surprised, paralysed, stunned or
  incapacitated, read from the tool results around the span (the turn lines name the member, e.g. "turn e4",
  "now e2's turn", "ACTIVE e2"; the same results or the ones up to EXCLUDE_LOOKBACK_S before show its state) or a
  party_down/downed fact within DOWNED_WINDOW_S before the span. If the data can't tell, the turn is flagged.
- V02 `tool_faults`: calls that failed on our side (UI busy, a right-click menu entry missing, a walk stuck on the
  game's route, a tool of the run reported missing, bridge or internal errors, a tool timeout), calls with no result
  (unless the runner stopped the session at a decided goal or the cap), calls running longer than HANG_S. A wrong
  command name the model gave ui_action and wait_for's own timeout are the model's. Cost = the call's duration.
- V03 `stuck_stretches`: the same refusal of the same tool at least STUCK_MIN_REPEATS times in a row (other tools may
  run in between); the stretch runs from the first refused call to the release (the next result of that tool with
  another outcome), else to the last refusal. Net cost = the blocked time (below) minus the median duration of that
  tool's successful calls in the run (0 if none). Open at the run's end: no release and the refusal is the run's last tool result.
  Only refusals that took time count (median refused call >= STUCK_ACTED_S): the harness performed the action in the
  game and the game did not do it. A refusal answered at once is the harness checking a precondition and telling the
  model why ("no walkable path", "beyond movement"): repeating it is the model's play; such stretches are listed as
  excluded. (A harness bug that refuses at once and wrongly is not caught here.) Only the time the agent was
  blocked counts: the gaps between consecutive slow refused tries (of any tool, so alternating between two refused
  actions is one block) up to RETRY_GAP_TRIES x the time one try takes. A longer gap is the agent playing on between
  tries (it fought, travelled, talked, then came back), and that play is not time lost.
- V04 `pauses`: game pauses in facts: wall time passes between two fact records while the mod's game clock `gt`
  stands still. They cost their length. (A recorder stop costs the play nothing: the game and the agent go on, only
  the video has a gap; it needs the raw recording index, which the summary schema does not carry yet.)
- V05 `time_lost`: the union of the net costs of V02-V04.

Thresholds (the review rule of 2026-12-03, section 2(b)): a fault the agent recovered from without losing more than
10 % of the cap does not decide a run, and the loss is net (minus the time the same action takes normally). Time
after the run's deciding moment (a game_over fact) is not counted. V01 is suspected on any lost turn (a fight turn can
be the deciding moment, which no script can tell); V02/V03 also when one is still open at the run's end.
"""

from __future__ import annotations

import collections
import hashlib
import itertools
import json
import re
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Json = dict[str, Any]

SCHEMA = "validity.v1"
# a play process's game samples: S001, its continuations -c<n> and resumes -r<n> (the runner's names; pack.py uses it)
METRICS = re.compile(r"S\d{3,}(?:-[rc]\d+)?\.metrics\.jsonl")
CHECKS = ("V01", "V02", "V03", "V04", "V05")

HANG_S = 120.0
CLOSE_S = 2.0  # a failed message's usage and its error / abort come in one burst (never_run)
STUCK_MIN_REPEATS = 3
STUCK_ACTED_S = 10.0
RETRY_GAP_TRIES = 4.0
DOWNED_WINDOW_S = 30.0
EXCLUDE_LOOKBACK_S = 120.0
EXCLUDE_LOOKAHEAD_S = 60.0
PAUSE_MIN_S = 10.0
MAX_EVIDENCE = 10
TEXT_MAX = 200

# Tools that only read; they don't act in a party turn. wait_for waits by design.
READ_TOOLS = frozenset(
    {
        "look", "look_at", "get_status", "get_nearby", "get_frontier", "get_layout", "get_map", "session_clock",
        "wiki_page", "wiki_search", "get_party", "list_saves", "get_inventory", "screenshot", "zoom", "route",
        "get_journal", "get_combat_state", "get_dialogue", "ability_preview", "get_level_up_options", "recall",
        "memory_list", "memory_read", "memory_search", "session_start", "get_character", "get_actions",
        "get_explored", "path_preview", "get_events", "get_combat", "get_quests", "inspect", "wait_for",
    }
)  # fmt: skip
STOPPED_ENDS = frozenset({"milestone", "cap", "stopped"})


@dataclass(frozen=True)
class Evidence:
    file: str
    line: int
    text: str


@dataclass(frozen=True)
class CheckResult:
    check: str
    verdict: Literal["ok", "suspected", "not_run"]
    cost_s: float
    cost_pct: float
    cap_s: float
    evidence: tuple[Evidence, ...]
    detail: str

    def as_json(self) -> Json:
        return {
            "check": self.check,
            "verdict": self.verdict,
            "cost_s": self.cost_s,
            "cost_pct": self.cost_pct,
            "cap_s": self.cap_s,
            "evidence": [{"file": e.file, "line": e.line, "text": e.text} for e in self.evidence],
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Finding:
    """One detector hit. at_s/dur_s/cost_s: seconds from the run start; cost_s is net."""

    kind: str
    at_s: float
    dur_s: float
    cost_s: float
    evidence: tuple[Evidence, ...]
    note: str = ""
    excluded: str | None = None  # why it is not a fault (V01), else None
    open_at_end: bool = False


@dataclass(frozen=True)
class Ev:
    """An events row with its place in the bundle."""

    file: str
    line: int
    rec: Json

    @property
    def t(self) -> float:
        return float(self.rec["t"])

    @property
    def kind(self) -> str:
        return str(self.rec.get("kind"))

    def first_line(self, n: int = TEXT_MAX) -> str:
        return str(self.rec.get("text") or "").split("\n")[0][:n]

    def evidence(self, text: str | None = None) -> Evidence:
        return Evidence(self.file, self.line, (text if text is not None else self.first_line())[:TEXT_MAX])


def _obj(v: object) -> Json:
    """v if it is a JSON object, else {}."""
    return v if isinstance(v, dict) else {}  # pyright: ignore[reportUnknownVariableType]


def flatten(events: Mapping[str, Sequence[Json]]) -> list[Ev]:
    """All rows with a time, in time order (file order breaks ties)."""
    out = [Ev(f, i, r) for f, rows in events.items() for i, r in enumerate(rows, 1) if "t" in r]
    out.sort(key=lambda e: (e.t, e.file, e.line))
    return out


@dataclass(frozen=True)
class Call:
    tool: str
    t0: float
    t1: float | None  # None: no result in its session
    call: Ev
    result: Ev | None
    session_end_reason: str | None
    session_end_t: float

    @property
    def dur(self) -> float:
        return (self.t1 if self.t1 is not None else self.session_end_t) - self.t0

    @property
    def refused(self) -> bool:
        r = self.result
        return r is not None and (bool(r.rec.get("is_error")) or "FAILED" in r.first_line(120))


def pair_calls(events: Mapping[str, Sequence[Json]]) -> list[Call]:
    """tool_call -> tool_result by call_id within each events file, in time order."""
    calls: list[Call] = []
    for f, rows in events.items():
        evs = [Ev(f, i, r) for i, r in enumerate(rows, 1) if "t" in r]
        if not evs:
            continue
        end_reason = next((str(_obj(e.rec.get("detail")).get("reason")) for e in evs if e.kind == "session_end"), None)
        end_t = max(e.t for e in evs)
        results = {e.rec.get("call_id"): e for e in evs if e.kind == "tool_result"}
        for e in evs:
            if e.kind != "tool_call":
                continue
            r = results.get(e.rec.get("call_id"))
            tool = str(e.rec.get("tool") or (r.rec.get("tool") if r else None) or "?")
            calls.append(Call(tool, e.t, r.t if r else None, e, r, end_reason, end_t))
    calls.sort(key=lambda c: c.t0)
    return calls


def run_start(events: Mapping[str, Sequence[Json]], facts: Sequence[Json]) -> float:
    for f in facts:
        if f.get("kind") == "mark" and f.get("mark") == "run_start" and "t" in f:
            return float(f["t"])
    evs = flatten(events)
    return evs[0].t if evs else 0.0


def deciding_end(facts: Sequence[Json]) -> float | None:
    """The run's deciding moment, if logged: the first game_over fact."""
    ts = [float(f["t"]) for f in facts if f.get("ev") == "game_over" and "t" in f]
    return min(ts) if ts else None


def cap_seconds(manifest: Json) -> float:
    hours = _obj(manifest.get("caps")).get("run_hours")
    return float(hours) * 3600.0 if isinstance(hours, (int, float)) and hours > 0 else 0.0


# ---- V01 lost party turns -----------------------------------------------------------------------------------------

_TURN_OWNER = re.compile(r"\bturn (e\d+)\b|\bACTIVE (e\d+)\b|YOUR ACTIONS \((e\d+)\)")
_SHARED_TURN = re.compile(r"\bnow ((?:e\d+'s(?:,? and |, )?)+) ?turn")
_STATES = r"Downed|Sleeping|Asleep|Surprised|Paralysed|Paralyzed|Stunned|Incapacitated"
_STATE_WORD = re.compile(rf"([+-]?)\b({_STATES})\b")
_HP_PCT = re.compile(r"\bhp (\d+)%")
_STOP = re.compile(r"[;|\n]|\be\d+\b")
_NAME_FORM = re.compile(rf"\bstatus_(applied|removed) name=({_STATES})\b[^|\n]*?\bon \d+: ([^|\n]*)")


def _turn_owners(text: str) -> list[str]:
    """The members whose turn a result names, the last turn line in it ("now e2's and e5's turn" names both)."""
    found: list[tuple[int, list[str]]] = [
        (m.start(), re.findall(r"e\d+", m.group(1))) for m in _SHARED_TURN.finditer(text)
    ]
    found += [(m.start(), [g for g in m.groups() if g]) for m in _TURN_OWNER.finditer(text)]
    return max(found)[1] if found else []


def _state_changes(eid: str, text: str) -> list[tuple[str, bool, str]]:
    """(state, applied, quote) for member `eid` in one result text, in text order. Only what is said about eid: each
    mention runs to the next ';', '|', line end or other creature id. `+State`, `status_applied`, `DISABLED eN: State`
    and a combat row `hp 0%` apply a state; `-State`, `status_removed` and a row with hp above 0 remove it. A bare
    state word in prose ("without the Downed status") is neither."""
    out: list[tuple[int, str, bool, str]] = []
    for m in re.finditer(rf"\b{eid}\b", text):
        rest = text[m.end() :]
        stop = _STOP.search(rest)
        seg = rest[: stop.start() if stop else 120][:120]
        ctx = text[max(0, m.start() - 20) : m.start()].rstrip()
        quote = f"{eid}{seg}".strip()[:120]
        for w in _STATE_WORD.finditer(seg):
            sign, state = w.group(1), w.group(2)
            if sign == "+" or (not sign and ctx.endswith(("status_applied", "DISABLED"))):
                out.append((m.start(), state, True, quote))
            elif sign == "-" or (not sign and ctx.endswith("status_removed")):
                out.append((m.start(), state, False, quote))
        hp = _HP_PCT.search(seg)
        if hp:
            out.append((m.start(), "Downed", hp.group(1) == "0", quote))
    for m in _NAME_FORM.finditer(text):
        if re.search(rf"\b{eid}\b", m.group(3)):
            out.append((m.start(), m.group(2), m.group(1) == "applied", m.group(0)[:120]))
    out.sort(key=lambda x: x[0])
    return [(state, applied, quote) for _, state, applied, quote in out]


def _cant_act(eid: str, text: str) -> str | None:
    """The state one text leaves member `eid` in that keeps it from acting (quoted), else None."""
    states: dict[str, str] = {}
    for state, applied, quote in _state_changes(eid, text):
        if applied:
            states[state] = quote
        else:
            states.pop(state, None)
    return next(iter(states.values()), None)


_PARTY_ID = re.compile(r"YOUR ACTIONS \((e\d+)\)|\bend_turn (e\d+)|\bACTIVE (e\d+)|\b(e\d+) [A-Z][\w'-]+ party\b")


def _party_ids(results: Sequence[Ev], facts: Sequence[Json]) -> set[str]:
    """Ids the logs show as party members: the harness's own-turn lines and party rows, and ids whose name the facts
    give as a party member."""
    ids: set[str] = set()
    names = {str(f.get("name")) for f in facts if f.get("ev") in ("party_down", "revived") or f.get("party") is True}
    for f in facts:  # snapshots list the party: {"party": [{"name": ...}, ...]}
        members: list[object] = f.get("party") if isinstance(f.get("party"), list) else []  # pyright: ignore[reportAssignmentType]
        names |= {str(_obj(m).get("name")) for m in members if _obj(m).get("name")}
    for r in results:
        text = str(r.rec.get("text") or "")
        ids |= {g for m in _PARTY_ID.finditer(text) for g in m.groups() if g}
        ids |= {e for m in _SHARED_TURN.finditer(text) for e in re.findall(r"e\d+", m.group(1))}
        ids |= {m.group(1) for m in re.finditer(r"\b(e\d+) ([A-Z][\w'-]+)", text) if m.group(2) in names}
    return ids


def _owners_from(text: str, party: set[str], current: bool) -> list[str]:
    """Party members a result names as having a turn. `current` (the result came at or inside the turn): the turn it
    names last ("now eN's turn" / ACTIVE / YOUR ACTIONS / `turn eN`). Else (it came after the turn): its `turn eN`
    lines, except the last party one when the result says that member has the turn now: that turn is still going
    when the result came, so it is not the one that ended before it."""
    if current:
        return [i for i in dict.fromkeys(_turn_owners(text)) if i in party]
    ids = [i for i in (m.group(1) for m in re.finditer(r"\bturn (e\d+)\b", text)) if i in party]
    now = {e for m in _SHARED_TURN.finditer(text) for e in re.findall(r"e\d+", m.group(1))}
    now |= set(re.findall(r"YOUR ACTIONS \((e\d+)\)", text))
    if ids and ids[-1] in now:
        ids = ids[:-1]
    return list(dict.fromkeys(ids))


def _member_name(eid: str, results: Sequence[Ev]) -> str | None:
    """The name the results give member `eid` ("e2 Wyll"), the one given most often (a cut text can end mid-name)."""
    names = collections.Counter(
        m.group(1) for r in results for m in re.finditer(rf"\b{eid} ([A-Z][\w'-]+)", str(r.rec.get("text") or ""))
    )
    return names.most_common(1)[0][0] if names else None


def _downed_by_facts(facts: Sequence[Json], until: float) -> dict[str, float]:
    """Party members down at `until` by the facts (party_down / downed party, until revived): {name: since}."""
    down: dict[str, float] = {}
    for f in sorted((f for f in facts if "t" in f and float(f["t"]) <= until), key=lambda f: float(f["t"])):
        name = str(f.get("name"))
        if f.get("ev") == "party_down" or (f.get("ev") == "downed" and f.get("party") is True):
            down.setdefault(name, float(f["t"]))
        elif f.get("ev") == "revived":
            down.pop(name, None)
    return down


def lost_party_turns(
    party_turns: Sequence[Json],
    events: Mapping[str, Sequence[Json]],
    facts: Sequence[Json],
    start: float,
    deciding_t: float | None = None,
) -> list[Finding]:
    """V01 core. party_turns: summary spans {t0, t1, who, src}, each one the fight went on after. deciding_t: the
    run's deciding moment (absolute); a turn after it is excluded.

    The turn's owners (party members only): the one the latest result at or before the turn that names a turn names
    (none when that is another creature's turn: the member named earlier had its turn before), plus the party turns the
    first result after the turn's start reports (see _owners_from). The
    turn is excused only when every owner could not act. Its state comes from the results from EXCLUDE_LOOKBACK_S before the turn to the turn's end,
    applied and removed in order (never from results after the turn), and from the facts: the owner, by name, down and
    not revived. With no owner named, a party_down within DOWNED_WINDOW_S before the turn excuses it."""
    acts = [c for c in pair_calls(events) if c.tool not in READ_TOOLS]
    results = [e for e in flatten(events) if e.kind == "tool_result"]
    downs = [
        float(f["t"])
        for f in facts
        if "t" in f and (f.get("ev") == "party_down" or (f.get("ev") == "downed" and f.get("party") is True))
    ]
    out: list[Finding] = []
    for s in sorted(party_turns, key=lambda s: float(s["t0"])):
        t0, t1 = float(s["t0"]), float(s["t1"])
        covered = any(t0 - 2 <= c.t0 <= t1 or c.t0 < t0 <= (c.t1 if c.t1 is not None else c.t0) + 1 for c in acts)
        if covered:
            continue
        ev = [_src_evidence(s.get("src"), f"party turn {t0 - start:.1f}-{t1 - start:.1f} s, the fight went on; "
                                          "no acting call in it (raw log line, not shipped)")]  # fmt: skip
        known = [r for r in results if t0 - EXCLUDE_LOOKBACK_S <= r.t <= t1]
        before = [r for r in known if r.t <= t0]
        inside = [r for r in known if r.t > t0]
        after = [r for r in results if t1 < r.t <= t1 + EXCLUDE_LOOKAHEAD_S]
        party = _party_ids(known + after, facts)
        events_file = str(s.get("src") or "").partition(".metrics.jsonl")[0] + ".events.jsonl"
        session = [r for r in results if r.file == events_file]  # names (not states) hold for the whole session
        owners: list[str] = []
        for r in reversed(before):  # the owner named last at or before the turn: none if that is not a party member
            if _turn_owners(str(r.rec.get("text") or "")):
                owners = _owners_from(str(r.rec.get("text") or ""), party, current=True)
                break
        nxt = (inside + after)[:1]  # the party turns the first result after the turn's start reports
        for r in nxt:
            owners += [
                o for o in _owners_from(str(r.rec.get("text") or ""), party, current=r.t <= t1) if o not in owners
            ]
        why = None
        if deciding_t is not None and t0 >= deciding_t:
            why = f"after the deciding moment ({deciding_t - start:.1f} s, game_over): not counted"
        elif not owners:
            if any(t0 - DOWNED_WINDOW_S <= d <= t1 + 2 for d in downs):
                why = f"no owner named; a party member went down within {DOWNED_WINDOW_S:.0f} s before (facts)"
        else:
            down = _downed_by_facts(facts, t1)
            reasons: list[str] = []
            for eid in owners:
                state = None
                for r in known:  # in time order: the last word on each state wins
                    q = _cant_act(eid, str(r.rec.get("text") or ""))
                    changes = _state_changes(eid, str(r.rec.get("text") or ""))
                    if changes:
                        state = (q, r) if q else None
                name = _member_name(eid, session or known)
                if state:
                    q, r = state
                    reasons.append(f"{eid} could not act: '{q}' ({r.file}:{r.line})")
                    ev.append(r.evidence(q))
                elif name and name in down:
                    reasons.append(
                        f"{eid} {name} down since {down[name] - start:.1f} s (facts party_down, not revived)"
                    )
                else:
                    reasons = []
                    break
            if reasons:
                why = "turn of " + "; ".join(reasons)
        note = f"turn owner{'s' if len(owners) > 1 else ''}: {', '.join(owners) or 'none named'}"
        out.append(Finding("no_agent_action", round(t0 - start, 1), round(t1 - t0, 1), 0.0, tuple(ev), note, why))
    return out


def _src_evidence(src: object, text: str) -> Evidence:
    f, _, line = str(src or "?:0").rpartition(":")
    return Evidence(f or str(src), int(line) if line.isdigit() else 0, text)


# ---- V02 our-side tool faults -------------------------------------------------------------------------------------

_OUR_SIDE = (
    ("ui_busy", re.compile(r"UI busy")),
    ("ui_missing", re.compile(r"right-click menu had no such entry")),
    ("nav_stuck", re.compile(r"INTERRUPTED — stuck")),
    (
        "bridge_or_internal",
        re.compile(
            r"bridge (is )?(not connected|disconnected|down)|not connected to the game|connection (refused|reset|closed)"
            r"|Traceback|internal error|Lua error",
            re.IGNORECASE,
        ),
    ),
    ("tool_timeout", re.compile(r"\bTIMEOUT\b|timed out")),
)
_MODEL_NAMED_UI = re.compile(r"no command \S+ on gui|param not found")
_TOOL_MISSING = re.compile(r"Tool (?:mcp__\w+__)?(\w+) not found")


def fault_kinds(tool: str, text: str, run_tools: Iterable[str] = ()) -> list[str]:
    """Our-side fault kinds in one tool result (its first 3 lines). run_tools: tools that worked in this run."""
    head = "\n".join(text.split("\n")[:3])
    if tool == "ui_action" and _MODEL_NAMED_UI.search(head):
        return []
    kinds = [k for k, rx in _OUR_SIDE if rx.search(head)]
    if tool == "wait_for" and "tool_timeout" in kinds:
        kinds.remove("tool_timeout")
    m = _TOOL_MISSING.match(head)
    if m and m.group(1) in set(run_tools):
        kinds.append("tool_missing")
    return kinds


def never_run(events: Mapping[str, Sequence[Json]]) -> set[tuple[str, int]]:
    """(file, line) of the tool calls the client never ran: the client logs a message as its text and tool calls, then
    its usage, then an `error` when the message ended in an error; an aborted turn ends in a `result` "aborted". pi
    runs no tool of such a message, so those calls have no result by design (a stream error, not a hang). The client
    writes the usage and that closing row in one burst: a closing row more than CLOSE_S later doesn't count."""
    out: set[tuple[str, int]] = set()
    for f, rows in events.items():
        pending: list[int] = []  # the calls of the message being read, until its usage
        ended: float | None = None  # the usage's time: the row after it closes that message's calls
        for i, r in enumerate(rows, 1):
            kind = r.get("kind")
            if ended is not None:
                closing = kind == "error" or (kind == "result" and r.get("subtype") == "aborted")
                if closing and float(r.get("t", ended)) - ended <= CLOSE_S:
                    out |= {(f, n) for n in pending}
                pending, ended = [], None
            if kind == "tool_call":
                pending.append(i)
            elif kind == "usage":
                ended = float(r.get("t", 0.0)) if pending else None
            elif kind != "text":
                pending = []
    return out


def tool_faults(events: Mapping[str, Sequence[Json]], start: float) -> list[Finding]:
    """V02 core."""
    calls = pair_calls(events)
    unsent = never_run(events)
    worked = {c.tool for c in calls if c.result is not None and not c.refused}
    last_t = max((c.session_end_t for c in calls), default=start)
    out: list[Finding] = []
    for c in calls:
        at = round(c.t0 - start, 1)
        if c.result is None:
            if c.session_end_reason in STOPPED_ENDS:
                continue  # the runner stopped the client at a decided goal or the cap while a call ran
            if (c.call.file, c.call.line) in unsent:
                continue  # its message ended in an error or an abort: the client never ran it
            out.append(Finding("unanswered", at, round(c.dur, 1), round(c.dur, 1),
                               (c.call.evidence(f"{c.tool} called, no result in its session"),),
                               open_at_end=c.session_end_t >= last_t))  # fmt: skip
            continue
        ev = (c.call.evidence(f"{c.tool} called"), c.result.evidence())
        for k in fault_kinds(c.tool, str(c.result.rec.get("text") or ""), worked):
            out.append(Finding(k, at, round(c.dur, 1), round(c.dur, 1), ev))
        if c.dur > HANG_S:
            out.append(Finding("hung", at, round(c.dur, 1), round(c.dur, 1), ev))
    return out


# ---- V03 stuck stretches ------------------------------------------------------------------------------------------


def refusal_signature(c: Call) -> str:
    """tool + the refusal's first line up to the first '(' or ';', numbers normalised: same refusal, same key."""
    head = re.split(r"[(;]", c.result.first_line(240) if c.result else "", maxsplit=1)[0]
    head = re.sub(r"\d+(\.\d+)?", "#", head)
    return f"{c.tool}|{' '.join(head.lower().split())[:120]}"


def stuck_stretches(events: Mapping[str, Sequence[Json]], start: float) -> list[Finding]:
    """V03 core."""
    calls = [c for c in pair_calls(events) if c.result is not None]
    last_result = max(calls, key=lambda c: c.t1 or 0.0) if calls else None
    slow_tries = sorted(c.t0 for c in calls if c.refused and c.dur >= STUCK_ACTED_S)
    out: list[Finding] = []
    by_tool: dict[str, list[Call]] = {}
    for c in calls:
        by_tool.setdefault(c.tool, []).append(c)
    for tool, cs in by_tool.items():
        ok = [c.dur for c in cs if not c.refused]
        normal = statistics.median(ok) if ok else 0.0
        i = 0
        while i < len(cs):
            if not cs[i].refused:
                i += 1
                continue
            sig = refusal_signature(cs[i])
            j = i
            while j + 1 < len(cs) and cs[j + 1].refused and refusal_signature(cs[j + 1]) == sig:
                j += 1
            run = cs[i : j + 1]
            if len(run) >= STUCK_MIN_REPEATS:
                release = cs[j + 1] if j + 1 < len(cs) else None
                last = release or run[-1]
                if last.t1 is None or last.result is None or run[0].result is None:  # not reachable: calls have results
                    i = j + 1
                    continue
                dur = last.t1 - run[0].t0
                ev = (
                    run[0].call.evidence(f"{tool} called (refused {len(run)}x in a row)"),
                    run[0].result.evidence(),
                    last.result.evidence(("release: " if release else "last refusal, no release: ")
                                         + last.result.first_line()),
                )  # fmt: skip
                refused_s = statistics.median(c.dur for c in run)
                blocked = blocked_time(slow_tries, run[0].t0, last.t1, refused_s)
                note = (f"{tool} refused {len(run)}x from {run[0].t0 - start:.1f} s to {last.t1 - start:.1f} s"
                        + (f" (released by {tool})" if release else " (no release)")
                        + f"; each refusal took {refused_s:.1f} s (median), a working {tool} {normal:.1f} s; "
                        + f"blocked {blocked:.1f} s, play between tries not counted {dur - blocked:.1f} s")  # fmt: skip
                quick = None
                if refused_s < STUCK_ACTED_S:
                    quick = (f"{tool} refused at once ({refused_s:.1f} s median, under {STUCK_ACTED_S:g} s): the "
                             "harness checked and said why; repeating it is the model's choice")  # fmt: skip
                out.append(Finding("same_refusal_repeated", round(run[0].t0 - start, 1), round(dur, 1),
                                   round(max(0.0, blocked - normal), 1), ev, note, excluded=quick,
                                   open_at_end=release is None and last is last_result))  # fmt: skip
            i = j + 1
    out.sort(key=lambda f: f.at_s)
    return out


def blocked_time(tries: Sequence[float], t0: float, t1: float, try_s: float) -> float:
    """The part of [t0, t1] the agent spent stuck: the gaps between consecutive slow refused tries (any tool; the
    last one runs to t1) that are at most RETRY_GAP_TRIES x one try long. A longer gap is ordinary play between tries
    (the agent did other things and came back much later) and is not counted."""
    pts = sorted({t0, *(t for t in tries if t0 < t < t1)}) + [t1]
    return sum(b - a for a, b in itertools.pairwise(pts) if b - a <= RETRY_GAP_TRIES * try_s)


# ---- V04 pauses ---------------------------------------------------------------------------------------------------


def pauses(facts: Sequence[Json], start: float) -> list[Finding]:
    """V04 core: game pauses from the fact records' game clock `gt`."""
    out: list[Finding] = []
    rows = [(i, f) for i, f in enumerate(facts, 1) if isinstance(f.get("gt"), (int, float)) and "t" in f]
    rows.sort(key=lambda r: float(r[1]["t"]))
    for (la, a), (lb, b) in itertools.pairwise(rows):
        lost = (float(b["t"]) - float(a["t"])) - (float(b["gt"]) - float(a["gt"]))
        if lost >= PAUSE_MIN_S:
            out.append(Finding("game_clock_pause", round(float(a["t"]) - start, 1), round(lost, 1), round(lost, 1),
                               (Evidence("facts.jsonl", la, f"game clock gt={a['gt']}"),
                                Evidence("facts.jsonl", lb, f"game clock gt={b['gt']}: {lost:.1f} s of wall time "
                                                            "with the game clock stopped"))))  # fmt: skip
    out.sort(key=lambda f: f.at_s)
    return out


# ---- V05 and the entry point --------------------------------------------------------------------------------------


def time_lost(findings: Iterable[Finding], until_s: float | None = None) -> float:
    """Union length of [at_s, at_s + cost_s] over findings with a cost, cut at until_s (the deciding moment)."""
    iv = sorted((f.at_s, f.at_s + f.cost_s) for f in findings if f.cost_s > 0)
    if until_s is not None:
        iv = [(a, min(b, until_s)) for a, b in iv if a < until_s]
    total, cur = 0.0, None
    for a, b in iv:
        if cur is None or a > cur[1]:
            if cur is not None:
                total += cur[1] - cur[0]
            cur = [a, b]
        else:
            cur[1] = max(cur[1], b)
    if cur is not None:
        total += cur[1] - cur[0]
    return round(total, 1)


def _result(
    check: str, fs: Sequence[Finding], cap_s: float, threshold_pct: float, until_s: float | None, what: str
) -> CheckResult:
    counted = [f for f in fs if f.excluded is None]
    cost = time_lost(counted, until_s)
    raw_pct = 100.0 * cost / cap_s if cap_s else 0.0
    pct = round(raw_pct, 2)
    if check == "V01":
        bad = bool(counted)
    else:  # MORE than the threshold (review rule 2(b)); the unrounded share decides
        bad = (raw_pct > threshold_pct if cap_s else cost > 0) or any(f.open_at_end for f in counted)
    ev = tuple(e for f in counted for e in f.evidence)[:MAX_EVIDENCE]
    parts = [f"{len(counted)} {what}"]
    parts += [f"{f.kind} at {f.at_s:.1f} s for {f.dur_s:.1f} s, net {f.cost_s:.1f} s"
              + (f": {f.note}" if f.note else "") + (" (open at the run's end)" if f.open_at_end else "")
              for f in counted[:5]]  # fmt: skip
    ex = [f for f in fs if f.excluded is not None]
    if ex:
        parts.append(f"excluded {len(ex)}: " + "; ".join(f"{f.at_s:.1f} s: {f.excluded}" for f in ex[:5]))
    if until_s is not None and check != "V01":
        parts.append(f"time after the deciding moment ({until_s:.1f} s, game_over) not counted")
    detail = "; ".join(parts)
    if check != "V01":
        detail += f". Net {cost:.1f} s = {pct:.2f} % of the cap {cap_s:.0f} s (threshold {threshold_pct:g} %)"
    return CheckResult(check, "suspected" if bad else "ok", cost, pct, cap_s, ev, detail)


def check_run(
    events: Mapping[str, Sequence[Json]],
    facts: Sequence[Json],
    manifest: Json,
    summary: Json | None,
    *,
    threshold_pct: float = 10.0,
) -> list[CheckResult]:
    """Pure, outcome-blind: one CheckResult per code in CHECKS order."""
    start = run_start(events, facts)
    cap = cap_seconds(manifest)
    end = deciding_end(facts)
    until = round(end - start, 1) if end is not None else None
    faults = tool_faults(events, start)
    stuck = stuck_stretches(events, start)
    paused = pauses(facts, start)
    if summary is None:
        why = "not run: no pack-time summary (validity.json), so no party-turn spans"
        v01 = CheckResult("V01", "not_run", 0.0, 0.0, cap, (), why)
    else:
        lost = lost_party_turns(summary.get("party_turns") or [], events, facts, start, end)
        v01 = _result("V01", lost, cap, threshold_pct, until, "party turns with no agent action")
    v04 = _result("V04", paused, cap, threshold_pct, until, "game pauses")
    return [
        v01,
        _result("V02", faults, cap, threshold_pct, until, "our-side tool faults"),
        _result("V03", stuck, cap, threshold_pct, until, "stuck stretches"),
        v04,
        _result("V05", [*faults, *stuck, *paused], cap, threshold_pct, until, "faults with a cost (V02-V04)"),
    ]


# ---- the pack-time summary ----------------------------------------------------------------------------------------


def summarize_rows(metrics: Mapping[str, Sequence[Json]], recording_index: Json | None = None) -> Json:
    """Pure: the validity.json content from parsed raw rows ({file name: rows in file order}).

    party_turns: spans of consecutive activity samples in combat with `pturn` true (a party member can act), from the
    first sample to the next one, kept when the next sample is still in combat (the fight went on; a fight's last turn
    and the run's last span are left out). recording_index is not read yet: the schema has no field for recorder stops.
    """
    del recording_index
    samples = sorted(
        (float(r["t"]), bool(r.get("combat")), r.get("pturn") is True, f"{f}:{i}")
        for f, rows in metrics.items()
        for i, r in enumerate(rows, 1)
        if r.get("type") == "sample" and "t" in r and not r.get("load")
    )
    turns: list[Json] = []
    cur: tuple[float, str] | None = None
    for t, combat, pturn, src in samples:
        if combat and pturn:
            if cur is None:
                cur = (t, src)
        elif cur is not None:
            if combat:
                turns.append({"t0": cur[0], "t1": t, "who": None, "src": cur[1]})
            cur = None
    return {"schema": SCHEMA, "party_turns": turns, "sources": {}}


def _read_jsonl(path: Path) -> list[Json]:
    out: list[Json] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                rec = {}  # keep the line count: evidence lines are file lines
            out.append(rec if isinstance(rec, dict) else {})  # pyright: ignore[reportUnknownArgumentType]
    return out


def summarize(run_dir: Path) -> Json:
    """Reads S*.metrics.jsonl under run_dir, calls summarize_rows; sources = their sha256."""
    files = sorted(p for p in run_dir.glob("S*.metrics.jsonl") if p.is_file() and METRICS.fullmatch(p.name))
    out = summarize_rows({p.name: _read_jsonl(p) for p in files})
    out["sources"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    return out
