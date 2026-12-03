# pyright: basic
"""Reading facts.jsonl v1 (packages/harness/schemas/facts.v1.schema.json) and folding it into game state.

The harness writes the file; the benchmark only reads it. `State` is what the graders test: snapshots replace the
current party, inventory, gold, region and combat flag; events update them between snapshots; places and quests seen
accumulate. The party is wiped when every real member is down or dead, or when the game showed its Game Over screen
(a `game_over` event: the prologue ends there with "Us" still standing) until a game is loaded again (a load mark). Each won combat keeps the names of the characters outside the party who died in it (`won_kills`, for a
goal's combats_won enemy): from a `kill` event (KilledBy, before the combat ends) or a `died` one (Died, after the
dying animation: the last kill's comes after combat_ended), during the combat or at the instant it ended (one poll's
diff writes combat_ended before its deaths), or after it ended: within AFTER_COMBAT_S, before another combat starts,
with the party not wiped. That is a target who surrendered, which ends the combat with them alive, executed in the
dialogue that follows (owner 2026-11-18: a win; v0.11 windmill's Fezzerk died 5.1-18.6 s after the end). A combat
the party left is not won (`left`, from `left_combats`: within LEFT_S of its end the party reached camp, or the fight
started again; owner 2026-11-19: "fleeing = fail"); a fight that starts again within LEFT_S is the same fight and
keeps its kills. The avatar is a party member the snapshot flags `avatar` or the one
named by the settings mark's `avatar_name` (a save start's avatar, renamed to the scenario's character): the live
snapshots' party rows (the mod's state.status) carry no avatar flag, so without the name every companions count
included the avatar. `from_progress` turns an old `Sxxx.progress.jsonl` (bg3ai.progress) into v1 events so archived runs can
be graded with the same leaves.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

VERSION = 1
KINDS = ("snapshot", "event", "mark")
# A death this long after a won combat ended still counts for it (State._killed). v0.11: a surrendered Fezzerk died
# 5.1-18.6 s after (one dialogue pick, then ~1.5 s); 1,299 dialogue picks took at most 31 s but one (127 s).
AFTER_COMBAT_S = 60.0
# A combat that ended without a wipe is left, not won, when within this many seconds of its end the party reaches camp
# (BG3's Flee sends whoever flees there) or a combat starts again (the same fight, after the party hid or went
# invisible). v0.11 Moonrise: camp 6.4, 7.6 and 12.1 s after the end, the fight again 5.8 s after; no won combat with a
# goal enemy's death had either, in all of its facts after the end (6.5 s to 58 min of them).
LEFT_S = 30.0
CAMP = "Campsite"  # the area name of the party's camp in every act


class FactsError(ValueError):
    """A facts record is malformed or out of order."""


def check(records: Iterable[dict]) -> list[dict]:
    """The records as a list, after checking version, kind and time order (the schema has the full contract)."""
    out, last = [], None
    for i, r in enumerate(records):
        if not isinstance(r, dict) or r.get("v") != VERSION:
            raise FactsError(f"record {i}: not a facts v{VERSION} record: {r!r}")
        if r.get("kind") not in KINDS:
            raise FactsError(f"record {i}: unknown kind {r.get('kind')!r}")
        t = r.get("t")
        if isinstance(t, bool) or not isinstance(t, int | float):
            raise FactsError(f"record {i}: t must be a number")
        if last is not None and t < last:
            raise FactsError(f"record {i}: t={t} goes back in time (previous {last})")
        last = t
        out.append(r)
    return out


def load(path: str | Path) -> list[dict]:
    """Read and check a facts.jsonl file."""
    with open(path, encoding="utf-8") as f:
        return check(json.loads(line) for line in f if line.strip())


def _combat_now(r: dict, on: bool) -> bool:
    """Whether a combat is on after record r (State's reading: snapshots' combat flag, combat_started/ended)."""
    if r["kind"] == "snapshot":
        return bool(r["combat"])
    if r["kind"] == "event" and r["ev"] in ("combat_started", "combat_ended"):
        return r["ev"] == "combat_started"
    return on


def _at_camp(r: dict) -> bool:
    return (r["kind"] == "event" and r["ev"] == "area" and r["name"] == CAMP) or (
        r["kind"] == "snapshot" and r.get("area") == CAMP
    )


def left_combats(records: Iterable[dict]) -> set[float]:
    """The end times of the combats the party left rather than won: a record within LEFT_S after the end puts the
    party at camp, or turns a combat on again. Pass the run's records (to its run_end): a record after them says
    nothing about the run."""
    recs = list(records)
    out: set[float] = set()
    on = False
    for i, r in enumerate(recs):
        was, on = on, _combat_now(r, on)
        if was and not on:
            for later in recs[i + 1 :]:
                if later["t"] - r["t"] > LEFT_S:
                    break
                if _at_camp(later) or _combat_now(later, False):
                    out.add(r["t"])
                    break
    return out


@dataclass
class Member:
    level: int | None = None
    dead: bool = False
    downed: bool = False
    avatar: bool = False
    summon: bool = False


@dataclass
class State:
    gold: int = 0
    party: dict[str, Member] = field(default_factory=dict)
    inv: list[dict] = field(default_factory=list)
    region: str | None = None
    regions: set[str] = field(default_factory=set)
    areas: set[str] = field(default_factory=set)
    quests_done: set[str] = field(default_factory=set)
    combat: bool = False
    combats_started: int = 0
    combats_won: int = 0
    wiped_this_combat: bool = False
    kills: set[str] = field(default_factory=set)  # non-party deaths in the combat on (or the last one)
    won_kills: list[set[str]] = field(default_factory=list)  # each won combat's kills
    ended_t: float | None = None  # when the last combat ended
    game_end: bool = False
    game_over: bool = False  # the Game Over screen came up, and no game was loaded since
    avatar_name: str | None = None  # the settings mark's avatar_name
    left: frozenset[float] = frozenset()  # end times of the combats the party left (left_combats)
    left_last: bool = False  # the last combat to end was left: one starting within LEFT_S goes on with its kills

    def real_party(self) -> list[Member]:
        return [m for m in self.party.values() if not m.summon]

    def companions(self) -> int:
        return sum(1 for n, m in self.party.items() if not (m.summon or m.avatar or n == self.avatar_name))

    def party_dead(self) -> int:
        return sum(1 for m in self.real_party() if m.dead)

    def wiped(self) -> bool:
        real = self.real_party()
        return self.game_over or (bool(real) and all(m.dead or m.downed for m in real))

    def party_level(self, agg: str = "min") -> int:
        levels = [m.level for m in self.real_party() if m.level is not None]
        if not levels:
            return 0
        return min(levels) if agg == "min" else max(levels)

    def item_count(self, name: str | None = None, tpl: str | None = None) -> int:
        if name is not None:
            return sum(int(i.get("count", 0)) for i in self.inv if str(i.get("name", "")).lower() == name.lower())
        return sum(int(i.get("count", 0)) for i in self.inv if i.get("tpl") == tpl)

    def _set_combat(self, on: bool, t: float) -> None:
        if on and not self.combat:
            self.combats_started += 1
            self.wiped_this_combat = False
            if not (self.left_last and self.ended_t is not None and t - self.ended_t <= LEFT_S):
                self.kills = set()  # else the fight the party left goes on, and its kills with it
            self.left_last = False
        elif not on and self.combat:
            self.ended_t = t
            self.left_last = t in self.left
            if not (self.left_last or self.wiped_this_combat or self.wiped()):
                self.combats_won += 1
                self.won_kills.append(self.kills)
        self.combat = on

    def _killed(self, name: str, t: float) -> None:
        """A character outside the party died: it counts for the combat on, the one that ended at this instant, or
        the last combat when it was won (its kills are won_kills' last), ended at most AFTER_COMBAT_S ago and left
        the party standing (no combat since: one would be on, or be the last)."""
        last_won = bool(self.won_kills) and self.won_kills[-1] is self.kills
        after = last_won and self.ended_t is not None and t - self.ended_t <= AFTER_COMBAT_S and not self.wiped()
        if self.combat or t == self.ended_t or after:
            self.kills.add(name)

    def apply(self, r: dict) -> None:
        """Fold one record into the state."""
        if r["kind"] == "snapshot":
            self._snapshot(r)
        elif r["kind"] == "event":
            self._event(r)
        elif r["kind"] == "mark" and r.get("mark") == "load":
            self.game_over = False
        elif r["kind"] == "mark" and r.get("mark") == "settings" and isinstance(r.get("detail"), dict):
            self.avatar_name = r["detail"].get("avatar_name") or self.avatar_name
        if self.combat and self.wiped():
            self.wiped_this_combat = True

    def _snapshot(self, r: dict) -> None:
        self.gold = int(r["gold"])
        self.party = {
            p["name"]: Member(
                p.get("level"), bool(p.get("dead")), bool(p.get("downed")), bool(p.get("avatar")), bool(p.get("summon"))
            )
            for p in r["party"]
        }
        self.inv = [dict(i) for i in r["inv"]]
        self.region = r["region"]
        if r["region"]:
            self.regions.add(r["region"])
        self.areas.update(r["areas"])
        if r.get("area"):
            self.areas.add(r["area"])
        self.quests_done.update(q for q, done in r["quests"].items() if done)
        self._set_combat(bool(r["combat"]), r["t"])

    def _event(self, r: dict) -> None:
        ev = r["ev"]
        if ev == "combat_started":
            self._set_combat(True, r["t"])
        elif ev == "combat_ended":
            self._set_combat(False, r["t"])
        elif ev == "kill":
            if r["victim"] not in self.party:
                self._killed(r["victim"], r["t"])
        elif ev in ("died", "downed", "revived"):
            if ev == "died" and not r["party"]:
                self._killed(r["name"], r["t"])
            elif r["party"]:
                m = self.party.setdefault(r["name"], Member())
                if ev == "died":
                    m.dead = True
                else:
                    m.downed = ev == "downed"
        elif ev == "level_up":
            self.party.setdefault(r["name"], Member()).level = int(r["level"])
        elif ev == "joined":
            self.party.setdefault(r["name"], Member())
        elif ev == "gold":
            self.gold = int(r["gold"])
        elif ev == "item_added":
            self.inv.append({k: r[k] for k in ("name", "tpl", "count") if k in r})
        elif ev == "quest_done":
            self.quests_done.add(r["title"])
        elif ev == "region":
            self.region = r["name"]
            self.regions.add(r["name"])
        elif ev == "area":
            self.areas.add(r["name"])
        elif ev == "game_end":
            self.game_end = True
        elif ev == "game_over":
            self.game_over = True


def party_losses(records: Iterable[dict]) -> dict[str, int]:
    """{fights, downs, deaths, wipes} over a run's facts: the combats started (State.combats_started); a real party
    member (no summon) going down or dying, seen by its event or by a snapshot (DeepSeek x Balthazar: Wyll dead in a
    snapshot, no died event), `revived` standing it up again; and the party wiped (every real member down or dead,
    once a snapshot has listed the party, or the Game Over screen: State.wiped) from not. A summon is a name any snapshot or died event marks summon (its
    downed/revived events carry no flag). The referee ring's `party_down` counts a down the 15 s poll can miss (a
    capture, a down and straight up): one per member until a read shows them up, and the read of that same down isn't
    a second. Only `downs` reads it: wipes and State stay the poll's, so it can't end a run or move a goal."""
    records = list(records)
    summons = {p["name"] for r in records if r["kind"] == "snapshot" for p in r["party"] if p.get("summon")}
    summons |= {r["name"] for r in records if r["kind"] == "event" and r["ev"] == "died" and r.get("summon")}
    st, party = State(), {}  # name -> [dead, downed]
    downs = deaths = wipes = 0
    listed = was_wiped = False
    ring_down: set[str] = set()  # a party_down has them down, and no read has shown them up since
    ring_counted: set[str] = set()  # a party_down counted a down that no read has shown yet

    def read_down(name: str) -> int:
        """A down a read showed: 1, or 0 when its party_down already counted it."""
        if name in ring_counted:
            ring_counted.remove(name)
            return 0
        return 1

    for r in records:
        st.apply(r)
        if r["kind"] == "snapshot":
            listed, now = True, {}
            for p in r["party"]:
                if p.get("summon"):
                    continue
                dead, downed = party.get(p["name"], [False, False])
                deaths += bool(p.get("dead")) and not dead
                if p.get("downed") and not p.get("dead") and not (dead or downed):
                    downs += read_down(p["name"])
                ring_down.discard(p["name"])  # read down or dead, `party` has them now
                now[p["name"]] = [bool(p.get("dead")), bool(p.get("downed"))]
            party = now
        elif r["kind"] == "event" and r["ev"] == "party_down" and r["name"] not in summons:
            dead, downed = party.get(r["name"], [False, False])
            if not (dead or downed or r["name"] in ring_down):
                downs += 1
                ring_down.add(r["name"])
                ring_counted.add(r["name"])
        elif (
            r["kind"] == "event"
            and r["ev"] in ("died", "downed", "revived")
            and r.get("party")
            and r["name"] not in summons
        ):
            m = party.setdefault(r["name"], [False, False])
            if r["ev"] == "died":
                deaths += not m[0]
                m[0] = True
            elif r["ev"] == "downed":
                downs += read_down(r["name"]) if not (m[0] or m[1]) else 0
                m[1] = True
            else:
                m[:] = [False, False]
                ring_down.discard(r["name"])
        wiped = st.game_over or (listed and bool(party) and all(dead or downed for dead, downed in party.values()))
        wipes += wiped and not was_wiped
        was_wiped = wiped
    return {"fights": st.combats_started, "downs": downs, "deaths": deaths, "wipes": wipes}


# bg3ai.progress record kinds -> v1 events. Kinds with no fact behind them (explore, talk, objective, ...) are
# dropped; "kill" is kept as a kill event without a killer.
_PROGRESS_KINDS = {
    "region": ("region", "name"),
    "area": ("area", "name"),
    "companion": ("joined", "name"),
    "quest_new": ("quest_added", "title"),
    "quest_done": ("quest_done", "title"),
    "kill": ("kill", "victim"),
    "story_kill": ("kill", "victim"),
}


def from_progress(records: Iterable[dict], started: float | None = None) -> Iterator[dict]:
    """Old progress records -> facts v1 records, starting with a run_start mark at `started` (default: the first
    record's time). Wall-clock only: these files have no game time."""
    first = True
    for r in records:
        t = r.get("t")
        if first:
            first = False
            yield {
                "v": VERSION,
                "kind": "mark",
                "t": t if started is None else started,
                "mark": "run_start",
                "detail": "from_progress",
            }
        kind, what = r.get("kind"), r.get("what")
        if r.get("type") != "progress" or not what:
            continue
        if kind in _PROGRESS_KINDS:
            ev, key = _PROGRESS_KINDS[kind]
            yield {"v": VERSION, "kind": "event", "t": t, "ev": ev, key: what}
        elif kind == "level_up" and " -> level " in what:
            name, level = what.rsplit(" -> level ", 1)
            yield {"v": VERSION, "kind": "event", "t": t, "ev": "level_up", "name": name, "level": int(level)}
        elif kind == "game_end":
            yield {"v": VERSION, "kind": "event", "t": t, "ev": "game_end"}
