#!/usr/bin/env python3
"""bg3harness.facts: facts.jsonl v1 from progress.read_game-shaped reads (status/journal/ui/explored/events, as the
mod's state.status, state.journal and events.since answer) and state.inventory replies.

    uv run pytest packages/harness/tests/test_facts.py
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from bg3harness import facts as F

SCHEMA = Path(__file__).resolve().parents[3] / "packages" / "harness" / "schemas" / "facts.v1.schema.json"


def member(name, level=1, hp=10, **kw):
    return {
        "uuid": f"{name}_0000",
        "name": name,
        "hp": hp,
        "max_hp": 12,
        "level": level,
        "pos": [1, 2, 3],
        "statuses": [],
        "region": "TUT_Avernus_C",
        **kw,
    }


READ = {
    "status": {
        "party": [member("Tav", active=True), member("Shadowheart")],
        "level": "TUT_Avernus_C",
        "region": "Nautiloid",
        "in_combat": False,
        "gold": 10,
        "camp": [],
    },
    "journal": {"quests": [{"title": "Escape the Nautiloid", "steps": ["Find a way out"], "done": False}]},
    "map": None,
    "markers": None,
    "explored": {"subregion": "Ruined Battlefield"},
    "events": None,
    "ui": {"screen": "game", "region": "Ruined Battlefield"},
}
INV = {
    "rev": 7,
    "gold": 10,
    "items": [
        {"uuid": "a", "name": "Gold", "owner": "Tav_0000", "count": 10, "gold": True},
        {"uuid": "b", "name": "Torch", "owner": "Tav_0000"},
    ],
}


class FakeRing:
    """ref.since / roll.since as the mod answers them: the ring holds records from before the run (seq 1-3)."""

    def __init__(self):
        self.ref = [{"seq": n, "t": 100 * n, "ev": "crime", "type": "old"} for n in (1, 2, 3)]
        self.rolls = [{"seq": 1, "t": 50, "roller": "old"}]
        self.fail = False
        self.first = 1  # the oldest seq the referee ring still holds
        self.fired = {"Osiris:Died": 2, "Osiris:ShortRested": 0}  # ref.snapshot's listener counts

    def __call__(self, op, args):
        if self.fail:
            raise OSError("no game")
        if op == "ref.snapshot":
            return {"fired": self.fired}
        ring = self.ref if op == "ref.since" else self.rolls
        evs = [r for r in ring if r["seq"] > args["seq"]][: args["limit"]]
        first = self.first if op == "ref.since" else 1
        return {"boot": "b1", "now": 10_000, "first": first, "latest": ring[-1]["seq"], "events": evs}


class Facts(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="bg3ai-facts-")) / "facts.jsonl"
        self.addCleanup(lambda: (self.path.unlink(missing_ok=True), self.path.parent.rmdir()))
        self.w = F.FactsWriter(self.path, snapshot_s=300)

    def records(self) -> list[dict]:
        return [json.loads(ln) for ln in self.path.read_text().splitlines()]

    def play(self) -> None:
        self.w.mark("run_start", {"playthrough": "x"}, now=1000.0)
        self.w.observe(READ, INV, now=1010.0)  # baseline: a snapshot, no events
        r = copy.deepcopy(READ)
        st = r["status"]
        st["in_combat"], st["gold"] = True, 35
        st["party"][1].update(downed=True, hp=0)
        st["party"].append(member("Lae'zel", level=2))
        r["events"] = [
            {"seq": 5, "kind": "died", "data": {"uuid": "g1", "name": "Imp"}},
            {"seq": 6, "kind": "died", "data": {"name": "Shadowheart"}},
            {"seq": 7, "kind": "dialogue_started", "data": {}},
        ]
        r["journal"]["quests"].append({"title": "Rescue the Illithid's Captive", "steps": ["a"], "done": True})
        r["ui"]["region"] = "Helm"
        inv = copy.deepcopy(INV)
        inv["items"][0]["count"] = 35
        inv["items"].append({"uuid": "c", "name": "Scimitar", "owner": "Tav_0000"})
        self.w.observe(r, inv, now=1025.0)
        r2 = copy.deepcopy(r)
        r2["status"]["in_combat"] = False
        r2["status"]["party"][1].update(downed=False, hp=4)
        r2["status"]["party"][0]["level"] = 3
        r2["status"]["region"] = "Ravaged Beach"
        r2["events"] = []
        self.w.observe(r2, {"unchanged": True, "rev": 8, "gold": 35}, now=1400.0)  # a cached reply: no items
        self.w.mark("run_end", {"outcome": "reached"}, now=1500.0)

    def test_records(self):
        self.play()
        recs = self.records()
        self.assertEqual([r["kind"] for r in recs][:2], ["mark", "snapshot"])
        self.assertTrue(all(r["v"] == 1 and "game_t" in r for r in recs))
        self.assertEqual([r["game_t"] for r in recs if r["kind"] == "mark"], [0.0, 500.0])
        evs = [
            {k: v for k, v in r.items() if k not in ("v", "kind", "t", "game_t")} for r in recs if r["kind"] == "event"
        ]
        self.assertEqual(
            evs,
            [
                {"ev": "area", "name": "Helm"},
                {"ev": "combat_started"},
                {"ev": "downed", "name": "Shadowheart", "party": True},
                {"ev": "joined", "name": "Lae'zel"},
                {"ev": "gold", "gold": 35, "delta": 25},
                {"ev": "item_added", "name": "Gold", "count": 25, "gold": True},
                {"ev": "item_added", "name": "Scimitar", "count": 1},
                {"ev": "quest_added", "title": "Rescue the Illithid's Captive"},
                {"ev": "quest_done", "title": "Rescue the Illithid's Captive"},
                {"ev": "died", "name": "Imp", "party": False},
                {"ev": "region", "name": "Ravaged Beach"},
                {"ev": "combat_ended"},
                {"ev": "level_up", "name": "Tav", "level": 2},
                {"ev": "level_up", "name": "Tav", "level": 3},
                {"ev": "revived", "name": "Shadowheart", "party": True},
            ],
        )
        snaps = [r for r in recs if r["kind"] == "snapshot"]
        self.assertEqual(len(snaps), 3)  # the first read, the fight's HP change, then 300 s later
        self.assertEqual([s["t"] for s in snaps], [1010.0, 1025.0, 1400.0])
        self.assertEqual(snaps[1]["party"][1]["hp"], 0)
        last = snaps[-1]
        self.assertEqual(last["areas"], ["Ruined Battlefield", "Helm"])
        self.assertEqual(last["quests"], {"Escape the Nautiloid": False, "Rescue the Illithid's Captive": True})
        self.assertEqual(len(last["inv"]), 3)  # the cached reply kept the last items
        self.assertEqual(
            last["party"][0],
            {"name": "Tav", "level": 3, "dead": False, "downed": False, "hp": 10, "max_hp": 12, "pos": [1, 2, 3]},
        )
        self.assertEqual(last["leader"], "Tav")
        ts = [r["t"] for r in recs]
        self.assertEqual(ts, sorted(ts))

    def test_in_combat_a_read_whose_party_hp_changed_is_a_snapshot(self):
        self.w.mark("run_start", now=1000.0)
        self.w.observe(READ, INV, now=1010.0)
        fight = copy.deepcopy(READ)
        fight["status"]["in_combat"] = True
        hit = copy.deepcopy(fight)
        hit["status"]["party"][0]["hp"] = 3
        out_of_fight = copy.deepcopy(READ)
        out_of_fight["status"]["party"][0]["hp"] = 5
        for k, r in enumerate([fight, hit, hit, out_of_fight]):
            self.w.observe(r, INV, now=1020.0 + 15 * k)
        snaps = [(r["t"], r["party"][0]["hp"]) for r in self.records() if r["kind"] == "snapshot"]
        # same HP in a fight: no snapshot; the first read after it: one (the party's HP at the fight's end)
        self.assertEqual(snaps, [(1010.0, 10), (1035.0, 3), (1065.0, 5)])

    def test_load_forces_a_snapshot_and_a_new_process_keeps_time_zero(self):
        self.play()
        w = F.FactsWriter(self.path)
        self.assertEqual(w.t0, 1000.0)
        w.mark("load", "Tav-1__S002", now=1600.0)
        w.observe(READ, INV, now=1601.0)  # a new process: baseline only
        self.assertEqual([r["kind"] for r in self.records()][-2:], ["mark", "snapshot"])
        self.assertEqual(self.records()[-1]["game_t"], 601.0)

    def test_the_game_over_screen_is_a_game_over_event_once_per_time_it_comes_up(self):
        # S2 (2026-10-29): Tav and Lae'zel down, "Us" up: the game's Game Over, which the party rows can't tell
        over = copy.deepcopy(READ) | {"ui": {"screen": "game_over", "popup": "Game Over"}}
        self.w.mark("run_start", now=0.0)
        self.w.observe(READ, INV, now=1.0)
        self.assertEqual([r["ev"] for r in self.w.observe(over, INV, now=2.0) if r["kind"] == "event"], ["game_over"])
        self.assertEqual(self.w.observe({"status": None, "ui": over["ui"]}, None, now=3.0), [])  # still up
        self.w.observe({"status": None, "ui": None}, None, now=4.0)  # a failed ui read says nothing
        self.assertEqual(self.w.observe(over, INV, now=5.0), [])
        self.assertEqual(self.w.game_over, 2.0)
        self.w.observe(READ, INV, now=6.0)  # loaded a save (a play run plays on)
        again = self.w.observe({"status": None, "ui": over["ui"]}, None, now=7.0)  # no session: still written
        self.assertEqual([(r["ev"], r["game_t"]) for r in again], [("game_over", 7.0)])
        self.assertEqual(self.w.game_over, 2.0)  # the run's first

    def test_a_game_over_the_tools_read_between_two_polls_is_written_once(self):
        # night-luna act3_gold_max r002: wait_for read the Game Over box (21:29:54) and the agent's confirm clicked
        # Main Menu 4 s later, between two 15 s facts polls: no game_over fact, so the run wasn't ended as wiped and
        # its agent was resumed at the menu. The bridge's actions.jsonl record carries the read (game_over_at).
        self.w.mark("run_start", now=0.0)
        self.w.observe(READ, INV, now=1.0)
        acts = [{"t": 9.0, "tool": "wait_for", "game_over_at": 8.5}, {"t": 13.0, "tool": "confirm"}]
        got = self.w.tools_game_over(acts)
        self.assertEqual([(r["ev"], r["t"], r["game_t"]) for r in got], [("game_over", 8.5, 8.5)])
        self.assertEqual(self.w.game_over, 8.5)
        self.assertEqual(self.w.tools_game_over(acts), [])  # read again: once
        self.assertEqual(self.w.observe({"status": None, "ui": {"screen": "main_menu"}}, None, now=16.0), [])

    def test_a_game_over_both_the_tools_and_a_poll_read_is_one_event(self):
        over = copy.deepcopy(READ) | {"ui": {"screen": "game_over", "popup": "Game Over"}}
        self.w.mark("run_start", now=0.0)
        self.w.observe(READ, INV, now=1.0)
        self.assertEqual(len(self.w.tools_game_over([{"t": 5.0, "tool": "wait_for", "game_over_at": 4.0}])), 1)
        self.assertEqual(self.w.observe(over, INV, now=16.0), [])  # the same box, still up at the next poll
        self.w.observe(READ, INV, now=31.0)  # a save loaded
        evs = [r["ev"] for r in self.w.observe(over, INV, now=400.0) if r["kind"] == "event"]
        self.assertEqual(evs, ["game_over"])  # a new one
        self.assertEqual(self.w.tools_game_over([{"t": 401.0, "tool": "wait_for", "game_over_at": 399.0}]), [])

    def test_nothing_is_written_after_run_end(self):
        # REVIEW-18s: a facts poll in flight when end_facts wrote run_end (a hung game's ring rpcs) finished after it
        # and wrote its records (referee_down, events, a snapshot) past the run's end
        logged: list[str] = []
        self.w.log = logged.append
        self.w.mark("run_start", now=0.0)
        self.w.observe(READ, INV, now=1.0)
        self.w.mark("run_end", {"outcome": "passed"}, now=30.0)
        later = copy.deepcopy(READ)
        later["status"]["gold"] = 99
        self.w.mark("referee_down", {"error": "TimeoutError"}, now=31.0)  # the in-flight poll's ring, then its read
        self.w.observe(later, INV, now=31.0)
        recs = self.records()
        self.assertEqual((recs[-1]["kind"], recs[-1].get("mark")), ("mark", "run_end"))
        self.assertEqual(len(logged), 2, logged)
        self.assertIn("after run_end", logged[0])

    def test_no_session_and_failed_reads(self):
        self.assertEqual(self.w.observe(None, None, now=1.0), [])
        self.assertEqual(self.w.observe({"status": None, "ui": {"screen": "credits"}}, None, now=2.0), [])
        self.w.observe(READ, None, now=3.0)  # no inventory read yet: []
        out = self.w.observe(READ, INV, now=4.0)  # its first read isn't new items
        self.assertEqual([r["kind"] for r in out], [])
        self.assertIsNone(self.records()[0]["game_t"])  # before run_start: null

    def test_end_reads_wait_for_the_area_after_a_region_change(self):  # live4: the naut runs had no beach area
        def at(region, area):
            r = copy.deepcopy(READ)
            r["status"]["region"], r["ui"]["region"], r["explored"] = region, area, None
            return r

        self.w.observe(at("Nautiloid", "Helm"), INV, now=1.0)
        self.w.observe(at("Wilderness", None), INV, now=2.0)  # the region event; the minimap has no area yet
        self.assertTrue(self.w.area_due)
        t, logs, sleeps = [0.0], [], []
        seq = iter([{"status": None}, None, at("Wilderness", None), at("Wilderness", "Ravaged Beach")])

        def read():
            got = next(seq)
            self.w.observe(got, INV, now=10 + t[0])
            return got

        def sleep(s):
            sleeps.append(s)
            t[0] += s

        n = F.end_reads(read, self.w, sleep, lambda: t[0], logs.append)
        self.assertEqual((n, sleeps), (4, [5.0, 5.0, 5.0]))
        self.assertEqual([r["name"] for r in self.records() if r.get("ev") == "area"], ["Ravaged Beach"])
        self.assertFalse(self.w.area_due)
        self.assertEqual(
            logs,
            [
                "facts: end read 1 has no status (no snapshot); waiting for the area",
                "facts: end read 2 has no status (no snapshot); waiting for the area",
            ],
        )

    def test_end_reads_give_up_after_the_wait_and_read_once_without_a_region_change(self):
        self.w.observe(READ, INV, now=1.0)
        logs = []
        self.assertEqual(F.end_reads(lambda: {"status": None}, self.w, self.fail, lambda: 0.0, logs.append), 1)
        self.assertEqual(logs, ["facts: end read 1 has no status (no snapshot)"])
        self.w.area_due = True  # a region change whose area never comes: 45 s of reads, every 5 s
        t = [0.0]

        def boom():
            raise OSError("loading screen")

        n = F.end_reads(boom, self.w, lambda s: t.__setitem__(0, t[0] + s), lambda: t[0], logs.append)
        self.assertEqual((n, t[0]), (10, 45.0))
        self.assertEqual(logs[-1], "facts: end read 10 failed: loading screen")

    def fail(self, _s):
        raise AssertionError("no wait")

    def test_snapshot_keeps_the_avatar_and_summon_flags(self):  # the bench's companions count skips the avatar
        read = copy.deepcopy(READ)
        read["status"]["party"] = [member("Tav", avatar=True), member("Shadowheart"), member("Scratch", summon=True)]
        party = F.snapshot(read, INV, [])["party"]
        flags = [(m.get("avatar"), m.get("summon")) for m in party]
        self.assertEqual(flags, [(True, None), (None, None), (None, True)])

    def test_the_leaders_path_is_pos_events_between_snapshots(self):
        def at(pos, leader="Tav", region="Nautiloid"):
            r = copy.deepcopy(READ)
            for m in r["status"]["party"]:
                m["active"] = m["name"] == leader
            r["status"]["party"][0]["pos"] = pos
            r["status"]["party"][1]["pos"] = [9, 9, 9]
            r["status"]["region"] = region
            return r

        self.w.mark("run_start", now=1000.0)
        self.w.observe(at([0, 0, 0]), INV, now=1010.0)  # the snapshot holds the start
        steps = [
            at([0.5, 0, 0]),
            at([3, 0, 4]),
            at([3, 0, 4]),
            at([3, 0, 4], leader="Shadowheart"),
            at([9, 9, 9], leader="Shadowheart", region="Ravaged Beach"),
        ]
        for k, r in enumerate(steps):
            self.w.observe(r, INV, now=1025.0 + 15 * k)
        pos = [(r["name"], r["pos"], r["region"]) for r in self.records() if r.get("ev") == "pos"]
        self.assertEqual(
            pos,
            [
                ("Tav", [3.0, 0.0, 4.0], "Nautiloid"),  # 0.5 m is no move; 5 m is
                ("Shadowheart", [9.0, 9.0, 9.0], "Nautiloid"),  # another leader
                ("Shadowheart", [9.0, 9.0, 9.0], "Ravaged Beach"),
            ],
        )  # another region
        snap = next(r for r in self.records() if r["kind"] == "snapshot")
        self.assertEqual((snap["leader"], snap["party"][0]["pos"]), ("Tav", [0.0, 0.0, 0.0]))

    def test_read_inventory(self):
        self.assertEqual(
            F.read_inventory(lambda c, ctx: json.dumps([{"ok": True, "result": INV}]), lambda ops: ""), INV
        )
        self.assertIsNone(F.read_inventory(lambda c, ctx: json.dumps([{"ok": False}]), lambda ops: ""))
        self.assertIsNone(F.read_inventory(lambda c, ctx: 1 / 0, lambda ops: ""))

    def test_ring_feed(self):
        ring = FakeRing()
        feed = F.RingFeed(ring, self.w, self.path.with_name("rolls.jsonl"), wall=lambda: 2000.0)
        self.w.mark("run_start", now=1000.0)
        self.assertEqual(feed.poll(), (0, 0))  # synced: older ring records aren't this run's
        self.assertEqual(self.w.referee_live, True)
        ring.ref.append({"seq": 4, "t": 9_000, "ev": "trade_end", "npc": "Arron", "sold": [], "gold_in": 5})
        ring.ref.append({"seq": 5, "t": 9_500, "ev": "gold", "gold": 40, "delta": 5, "holder": None})
        ring.rolls.append({"seq": 2, "t": 9_800, "roller": "Tav", "party": True, "success": True, "natural": 17})
        self.w.observe(READ, INV, now=2005.0)
        self.assertEqual(feed.poll(), (2, 1))
        # the poll diff no longer writes gold while the referee answers
        r = copy.deepcopy(READ)
        r["status"]["gold"] = 40
        self.assertEqual([x["ev"] for x in self.w.observe(r, INV, now=2010.0)], [])
        recs = self.records()
        ev = [x for x in recs if x.get("ev") in ("trade_end", "gold")]
        self.assertEqual([x["ev"] for x in ev], ["trade_end", "gold"])
        self.assertEqual(ev[0]["t"], 2005.0)  # older than the last record: kept in order
        self.assertEqual(ev[0]["at"], 1999.0)  # its own time (mod now 10 s, record 9 s)
        self.assertEqual(ev[0]["game_t"], 1005.0)
        self.assertNotIn("holder", ev[1])
        rolls = [json.loads(x) for x in self.path.with_name("rolls.jsonl").read_text().splitlines()]
        self.assertEqual(rolls, [{"v": 1, "t": 1999.8, "roller": "Tav", "party": True, "success": True, "natural": 17}])
        self.path.with_name("rolls.jsonl").unlink()
        ring.fail = True  # an old mod / a loading screen
        self.assertEqual(feed.poll(), (0, 0))
        self.assertFalse(self.w.referee_live)
        r["status"]["gold"] = 50
        self.assertEqual([x["ev"] for x in self.w.observe(r, INV, now=2100.0)], ["gold"])

    def down_feed(self):
        ring = FakeRing()
        feed = F.RingFeed(ring, self.w, self.path.with_name("rolls.jsonl"), wall=lambda: 2000.0)
        self.w.mark("run_start", now=1000.0)
        feed.poll()
        return ring, feed

    def down_read(self, **flags):
        """READ in a fight with the named members' flags, e.g. Tav={"downed": True, "hp": 0}."""
        r = copy.deepcopy(READ)
        r["status"]["in_combat"] = True
        for row in r["status"]["party"]:
            row.update(flags.get(row["name"], {}))
        return r

    def party_events(self):
        kinds = ("downed", "revived", "party_down")
        return [(x["ev"], x["name"]) for x in self.records() if x.get("ev") in kinds]

    def test_a_rings_party_down_is_written_and_changes_nothing_the_poll_reads(self):
        ring, feed = self.down_feed()
        self.w.observe(self.down_read(), INV, now=2000.0)
        ring.ref.append({"seq": 4, "t": 9_000, "ev": "party_down", "name": "Tav", "party": True, "uuid": "Tav_0000"})
        feed.poll()
        self.w.observe(self.down_read(), INV, now=2015.0)  # the read has Tav up: he stays up in the file
        snaps = [x for x in self.records() if x["kind"] == "snapshot"]
        self.assertEqual(self.party_events(), [("party_down", "Tav")])
        self.assertFalse(any(m["downed"] for s in snaps for m in s["party"]))

    def test_while_the_ring_answers_the_poll_still_writes_downed_and_revived(self):
        _ring, feed = self.down_feed()
        self.w.observe(self.down_read(), INV, now=2000.0)
        feed.poll()
        self.assertTrue(self.w.referee_live)
        self.w.observe(self.down_read(Tav={"downed": True, "hp": 0}), INV, now=2015.0)
        self.w.observe(self.down_read(), INV, now=2030.0)
        self.assertEqual(self.party_events(), [("downed", "Tav"), ("revived", "Tav")])

    def test_ring_feed_marks_its_outages_and_reports_its_health(self):
        # REVIEW-16 A1: a failing poll only flipped referee_live; facts.jsonl had no trace of the window in which
        # trade, theft, crime, kill, loot and approval events were missing
        ring = FakeRing()
        feed = F.RingFeed(ring, self.w, self.path.with_name("rolls.jsonl"), wall=lambda: 2000.0)
        self.w.mark("run_start", now=1000.0)
        feed.poll()
        ring.fail = True
        feed.poll()
        feed.poll()  # still down: one mark per change
        ring.fail = False
        feed.poll()
        feed.poll()
        marks = [(r["mark"], r.get("detail")) for r in self.records() if r["kind"] == "mark"]
        self.assertEqual(
            marks, [("run_start", None), ("referee_down", {"error": "OSError: no game"}), ("referee_up", None)]
        )
        # the ring dropped seq 4-9 before a poll read them; one listener never fired
        ring.ref = [{"seq": n, "t": 9_000, "ev": "crime", "type": "x"} for n in (10, 11)]
        ring.first = 10
        feed.poll()
        self.assertEqual(feed.health(), {"ring_lost": 6, "never_fired": ["Osiris:ShortRested"]})
        ring.fail = True
        self.assertEqual(feed.health(), {"ring_lost": 6, "never_fired": None})
        self.assertEqual(F.RingFeed(ring, self.w, self.path).health(), {"ring_lost": None, "never_fired": None})
        try:
            import jsonschema
        except ImportError:
            return
        v = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text()))
        for r in self.records():
            v.validate(r)

    def test_ring_feed_down_from_the_first_poll_is_marked(self):
        ring = FakeRing()
        ring.fail = True
        F.RingFeed(ring, self.w, self.path.with_name("rolls.jsonl")).poll()
        self.assertEqual([r["mark"] for r in self.records() if r["kind"] == "mark"], ["referee_down"])

    def test_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed (uv run --with jsonschema python -m unittest runner/test_facts.py)")
        self.play()
        self.w.ended = False  # play() wrote run_end (nothing is written after it); the kinds below are for the schema
        self.w.mark("settings", {"resolution": "1920x1080"}, now=1501.0)
        self.w.timed_events(
            [
                {
                    "t": 1400.0,
                    "ev": "choice",
                    "scene": "Shadowheart: Allow me.",
                    "options": [{"i": 1, "text": "Go on."}],
                    "picked": 1,
                    "reason": "trust her",
                }
            ]
        )
        self.w.observe(copy.deepcopy(READ) | {"ui": {"screen": "game_over"}}, INV, now=1600.0)
        self.assertIn("game_over", [r.get("ev") for r in self.records()])
        self.assertIn("pos", [r.get("ev") for r in self.records()])  # back to the Nautiloid: another region
        v = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text()))
        for r in self.records():
            v.validate(r)


if __name__ == "__main__":
    unittest.main()
