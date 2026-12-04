"""Offline tests: LEVEL UP line, nudge, stored level-up plans (bg3ai.leveling) and the server wiring.

Run: cd bridge && uv run python -m unittest discover -s tests
"""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from bg3ai import leveling as LV

# state.status as the mod returns it now (live 2026-10-10: Gale EocLevel 1, AvailableLevel 2)
ST = {"in_combat": False, "party": [
    {"uuid": "u-claude", "name": "Claude", "level": 2},
    {"uuid": "u-sh", "name": "Shadowheart", "level": 2},
    {"uuid": "u-gale", "name": "Gale", "level": 1, "level_up": 2},
    {"uuid": "u-dead", "name": "Ghost", "level": 1, "level_up": 2, "dead": True},
]}
BUILD = """# Party build
<!-- - Example L2: {"subclass": "x"} -->
## Level-up plans
- Gale L2: {"subclass": "Evocation", "spells": ["Magic Missile", "Shield"]}
- Claude L4: {"feat": "Ability Improvement", "abilities": {"Strength": 2}}
* Shadowheart Level 3: {"spells": ["Spiritual Weapon"]}
- Broken L5: {not json}
"""


def label(u: str) -> str:
    return {"u-gale": "e3 Gale"}.get(u, u)


class Leveling(unittest.TestCase):
    def setUp(self):
        self.mem = Path(tempfile.mkdtemp(prefix="bg3lv-"))
        self.addCleanup(shutil.rmtree, self.mem, True)
        (self.mem / "party-build.md").write_text(BUILD)

    def test_pending(self):
        self.assertEqual(LV.pending(ST), [{"uuid": "u-gale", "name": "Gale", "to": 2}])
        self.assertEqual(LV.pending(None), [])

    def test_plans(self):
        plans = LV.load_plans(BUILD)
        self.assertEqual(plans[("gale", 2)]["subclass"], "Evocation")
        self.assertEqual(plans[("claude", 4)]["abilities"], {"Strength": 2})
        self.assertIn(("shadowheart", 3), plans)
        self.assertNotIn(("example", 2), plans)        # inside a comment
        self.assertNotIn(("broken", 5), plans)
        self.assertEqual(LV.plan_for(self.mem, "Gale", 2)["spells"], ["Magic Missile", "Shield"])
        self.assertIsNone(LV.plan_for(self.mem, "Gale", 3))
        self.assertIsNone(LV.plan_for(self.mem / "nope", "Gale", 2))

    def test_line(self):
        line = LV.line(ST, label, self.mem)
        self.assertTrue(line.startswith("LEVEL UP: e3 Gale (2) (level_up(who) levels one member per call)"), line)
        self.assertNotIn("has no plan", line)
        (self.mem / "party-build.md").write_text("")
        self.assertIn("memory/party-build.md has no plan for Gale L2", LV.line(ST, label, self.mem))
        self.assertEqual(LV.line(dict(ST, in_combat=True), label, self.mem), "")   # not in combat
        self.assertEqual(LV.line({"party": [{"uuid": "a", "name": "A", "level": 3}]}, label), "")
        camp = LV.line({"party": [], "camp": [{"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}]}, label)
        self.assertTrue(camp.startswith("LEVEL UP: ") and "(4, at camp)" in camp, camp)  # level_up swaps them in

    def test_nudge(self):
        n = LV.Nudge(every_s=300)
        n.observe(ST)
        self.assertEqual(n.text(now=1000), "LEVEL UP pending: Gale (2).")  # D630: no 'Do it now ...'
        self.assertEqual(n.text(now=1100), "")                  # at most every 5 min
        self.assertIn("Gale", n.text(now=1301))
        n.text(now=1400, shown=True)                            # get_status printed it: timer restarts
        self.assertEqual(n.text(now=1600), "")
        n.observe(dict(ST, in_combat=True))
        self.assertEqual(n.text(now=5000), "")                  # never in combat
        n.observe(dict(ST, in_dialogue=True))
        self.assertEqual(n.text(now=5000), "")
        n.observe(ST)
        n.done("u-gale")
        self.assertEqual(n.text(now=9000), "")

    def test_new_level_up_said_at_once(self):
        # S010: Gale's L3 came 4 min after Wyll's was shown; it must not wait out the 5-min timer
        n = LV.Nudge(every_s=300)
        n.observe({"party": [{"uuid": "u-w", "name": "Wyll", "level": 2, "level_up": 3}]})
        n.text(now=1000, shown=True)
        n.observe({"party": [{"uuid": "u-w", "name": "Wyll", "level": 2, "level_up": 3},
                             {"uuid": "u-gale", "name": "Gale", "level": 2, "level_up": 3}]})
        self.assertIn("Gale (3)", n.text(now=1010))
        self.assertEqual(n.text(now=1020), "")

    def test_stale(self):
        n = LV.Nudge(refresh_s=60)
        self.assertTrue(n.stale(now=100))
        n.observe(ST, now=100)
        self.assertFalse(n.stale(now=150))
        self.assertTrue(n.stale(now=161))


RUN2 = {"party": [   # claude-run-2 after S010: no rogue, no plan lines, no composition section
    {"uuid": "e1", "name": "Wyll", "level": 3, "classes": [{"class": "Warlock", "level": 3, "subclass": "The Fiend"}]},
    {"uuid": "e2", "name": "Gale", "level": 3, "classes": [{"class": "Wizard", "level": 3}]},
    {"uuid": "e3", "name": "Shadowheart", "level": 3, "classes": [{"class": "Cleric", "level": 3}]},
    {"uuid": "e4", "name": "Claude", "level": 3, "classes": [{"class": "Paladin", "level": 3}]},
]}


class PlanHint(unittest.TestCase):
    def setUp(self):
        self.mem = Path(tempfile.mkdtemp(prefix="bg3lv-"))
        self.addCleanup(shutil.rmtree, self.mem, True)
        (self.mem / "party-build.md").write_text("# Party build\n## Gale\n- Wizard, Evocation\n")

    def test_composition(self):
        self.assertEqual(LV.composition_gaps(RUN2["party"]), ["skills"])
        self.assertEqual(LV.composition_gaps([{"name": "X", "level": 1}]), [])   # classes unknown: no claim

    def test_hint(self):
        n = LV.Nudge()
        n.observe(RUN2)
        h = n.plan_hint(self.mem, now=1000)
        self.assertTrue(h.startswith("PARTY PLAN"), h)
        for want in ("Wyll L4", "Gale L5", "Claude L4"):
            self.assertIn(want, h)
        self.assertTrue(h.endswith("no ## Party composition section, and the party has no skills (bard/ranger/rogue)"), h)
        self.assertNotIn("write", h)  # D630: facts about the file, no 'write ... lines' / 'note who fills it'
        self.assertEqual(n.plan_hint(self.mem, now=1100), "")      # at most every HINT_S
        lines = "".join(f'- {m["name"]} L{lv}: {{}}\n' for m in RUN2["party"] for lv in (4, 5))
        (self.mem / "party-build.md").write_text("## Party composition\n- skills: Astarion next\n"
                                                 "## Level-up plans\n" + lines)
        self.assertEqual(n.plan_hint(self.mem, now=5000), "")      # all written: silent
        n.observe(dict(RUN2, in_combat=True))
        self.assertEqual(LV.Nudge().plan_hint(self.mem, now=0), "")  # nothing observed yet

    def test_level_12_cap(self):
        n = LV.Nudge()
        n.observe({"party": [{"uuid": "a", "name": "A", "level": 12, "classes": [{"class": "Rogue"}]}]})
        self.assertNotIn("A L13", n.plan_hint(self.mem, now=0))


class FakeSpellPage:
    """The level-up spell grid as ui.level_up_spell_probe and the input shim see it: `names` in order, 8 columns
    of 44 px buttons (1920x1080) whose first centre is at `origin`; a click on a button picks its spell."""

    def __init__(self, names, origin=(326.0, 475.0), cell=44.0, cols=8, open_slots=2, switch_frames=1,
                 rows_visible=None, near_margin=None):
        self.names, self.origin, self.cell, self.cols = list(names), origin, cell, cols
        self.picked: list[str] = []
        self.open = open_slots
        self.cursor = (0, 0)
        self.switch = switch_frames   # probes that answer "switched" first (the sub-tab appears)
        self.moves = 0
        self.rows_visible = rows_visible   # a scroll viewer showing this many rows (None: all)
        self.scroll = 0.0                  # px scrolled down
        self.near_margin = near_margin     # px around the list where the probe says `near` (None: never)
        self.wheels: list[int] = []
        self.intro = False                 # the "Level Up!" intro is up: panels off-screen, nothing hoverable
        self.intro_clicks: list[tuple[int, int]] = []
        self.intro_sticky = False          # clicks don't end the intro (live: Wyll L4 after swap_party)
        self.intro_forced: list[str] = []

    def wheel(self, notches, x=None, y=None, sync=True):
        self.wheels.append(notches)
        if self.rows_visible is None:
            return
        rows = -(-len(self.visible()) // self.cols)
        top = max(0.0, (rows - self.rows_visible) * self.cell)
        self.scroll = min(top, max(0.0, self.scroll - notches * self.cell * 0.75))

    # input shim
    def window_size(self):
        return 1920, 1080

    def move(self, x, y, sync=True):
        self.cursor = (x, y)
        self.moves += 1

    def wait_frames(self, n, sync=True):
        pass

    def click(self, x, y, button="L", count=1, sync=True):
        self.cursor = (x, y)
        if self.intro:
            self.intro = self.intro_sticky
            self.intro_clicks.append((x, y))
            return
        k = self.under()
        if k and self.open > 0:
            self.picked.append(self.visible()[k - 1])
            self.open -= 1

    # page
    def visible(self):
        return [n for n in self.names if n not in self.picked]

    def under(self):
        if self.intro:
            return None
        x, y = self.cursor
        top = self.origin[1] - self.cell / 2
        if self.rows_visible is not None and not (top <= y < top + self.rows_visible * self.cell):
            return None
        col = (x - (self.origin[0] - self.cell / 2)) // self.cell
        row = (y + self.scroll - top) // self.cell
        if col < 0 or col >= self.cols or row < 0:
            return None
        k = int(row * self.cols + col) + 1
        return k if k <= len(self.visible()) else None

    def rpc(self, op, args):
        assert op == "ui.level_up_spell_probe"
        name = args["name"]
        if args.get("intro"):
            self.intro_forced.append(args["intro"])
            self.intro = False          # hit-testable now (the step itself stays Started)
            self.frozen_step = True
            return {"hit_set": True, "step": "Started"}
        if name in self.picked:
            return {"placed": True}
        if name not in self.names:
            raise RuntimeError(f"spell {name}: not offered")
        if self.switch > 0:
            self.switch -= 1
            return {"switched": True}
        idx = self.visible().index(name) + 1
        h = self.under()
        out = {"index": idx, "n": len(self.visible()), "cols": self.cols, "cell": {"w": 88.0, "h": 88.0},
               "over": h == idx, "hovered": h, "enabled": self.open > 0, "open": self.open,
               "step": "Intro" if self.intro or getattr(self, "frozen_step", False) else "IntroComplete"}
        if self.near_margin is not None:
            m, (x, y) = self.near_margin, self.cursor
            rows = self.rows_visible or -(-len(self.visible()) // self.cols)
            x0, y0 = self.origin[0] - self.cell / 2, self.origin[1] - self.cell / 2
            if x0 - m <= x < x0 + self.cols * self.cell + m and y0 - m <= y < y0 + rows * self.cell + m:
                out["near"] = 3
        return out


class FakeOwnPicks(FakeSpellPage):
    """A selector's Additions as the probe's remove = true sees them: `names` are the picks, a click takes one off."""

    stuck = False   # the click lands and nothing moves

    def click(self, x, y, button="L", count=1, sync=True):
        self.cursor = (x, y)
        k = self.under()
        if k and not self.stuck:
            self.names.pop(k - 1)

    def rpc(self, op, args):
        assert args["remove"] is True
        if args["name"] not in self.names:
            return {"placed": True}
        return super().rpc(op, args)


NAMES = ["Burning Hands", "Charm Person", "Chromatic Orb", "Colour Spray", "Disguise Self", "Expeditious Retreat",
         "False Life", "Feather Fall", "Find Familiar", "Ice Knife", "Enhance Leap", "Longstrider", "Magic Missile",
         "Protection from Evil and Good", "Ray of Sickness", "Shield", "Tasha's Hideous Laughter"]


class SpellClicks(unittest.TestCase):
    """click_spells: hover-search the grid, measure one button, click each pick (hover-checked), confirm it took."""

    def setUp(self):
        self._memo = LV.MEMO
        LV.MEMO = None
        LV._last_hit.clear()

    def tearDown(self):
        LV.MEMO = self._memo
        LV._last_hit.clear()

    def test_intro_skipped_before_search(self):
        # S021: the page sat on its "Level Up!" intro, so 226-365 probes never hovered a button
        page = FakeSpellPage(NAMES, switch_frames=0)
        page.intro = True
        r = LV.click_spells(page.rpc, page, [{"name": "Shield"}, {"name": "Magic Missile"}])
        self.assertEqual(r["failed"], {})
        self.assertEqual(sorted(r["picked"]), ["Magic Missile", "Shield"])
        self.assertEqual(page.intro_clicks, [(960, 918)])

    def test_frozen_intro_made_clickable_and_centre_swept(self):
        # live 2026-10-10: Wyll's L4 page opened during a screen fade, sat at step Started (clicks ignored, nothing
        # hit-testable) with its list centred at y 0.44, which the 176-px coarse steps from (0.25, 0.47) missed
        LV._last_hit.clear()
        page = FakeSpellPage(NAMES, origin=(802.0, 475.0), cols=8, switch_frames=0)
        page.intro, page.intro_sticky = True, True
        r = LV.click_spells(page.rpc, page, [{"name": "Shield"}])
        self.assertEqual((r["failed"], r["picked"]), ({}, ["Shield"]))
        self.assertEqual(len(page.intro_clicks), LV.INTRO_SKIP_TRIES)
        self.assertEqual(page.intro_forced, ["hit"])
        self.assertLess(r["probes"], 60)

    def test_far_list_found_through_near(self):
        # S018: the list far from where Gale's L2 page had it. `near` (over the list's scroll viewer) lets the
        # coarse search take big steps; without it the fine search alone would need hundreds of probes.
        pg = FakeSpellPage(NAMES[:6], origin=(1500.0, 260.0), cols=6, near_margin=120)
        r = LV.click_spells(pg.rpc, pg, [{"name": NAMES[3], "cantrips": True}])
        self.assertEqual(r["failed"], {})
        self.assertLess(r["probes"], 120)

    def test_scrolled_out_of_view(self):
        # a long list in a scroll viewer showing 3 rows: the target on row 5 is wheeled into view
        names = [f"Spell {i}" for i in range(1, 31)]
        pg = FakeSpellPage(names, cols=6, rows_visible=3)
        r = LV.click_spells(pg.rpc, pg, [{"name": "Spell 27"}])
        self.assertEqual((r["failed"], pg.picked), ({}, ["Spell 27"]))
        self.assertTrue(pg.wheels and all(n < 0 for n in pg.wheels))

    def test_out_of_time(self):
        # nothing hoverable: it gives up at the budget, not after 400+ probes (S018: 110 s, the MCP timeout)
        pg = FakeSpellPage(NAMES, origin=(-500.0, -500.0))
        t = [0.0]

        def clock():
            t[0] += 0.28   # one probe's worth of time per look at the clock
            return t[0]
        c = LV.SpellClicker(pg.rpc, pg, budget_s=10.0, clock=clock)
        with self.assertRaises(LV.SpellClickError) as e:
            c.pick({"name": "Shield"})
        self.assertIn("out of time", str(e.exception))
        self.assertLess(c.probes, 60)

    def test_last_hit_remembered(self):
        pg = FakeSpellPage(NAMES, origin=(1200.0, 800.0))
        r1 = LV.click_spells(pg.rpc, pg, [{"name": "Shield"}])
        pg2 = FakeSpellPage(NAMES, origin=(1200.0, 800.0))
        r2 = LV.click_spells(pg2.rpc, pg2, [{"name": "Shield"}])
        self.assertEqual((r1["failed"], r2["failed"]), ({}, {}))
        self.assertLess(r2["probes"], r1["probes"])

    def test_memo_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            LV.MEMO = Path(d) / "levelup_clicks.json"
            pg = FakeSpellPage(NAMES, origin=(1200.0, 800.0))
            LV.click_spells(pg.rpc, pg, [{"name": "Shield"}])
            self.assertTrue(LV.MEMO.exists())
            LV._last_hit.clear()
            pg2 = FakeSpellPage(NAMES, origin=(1200.0, 800.0))
            r2 = LV.click_spells(pg2.rpc, pg2, [{"name": "Shield"}])
            self.assertEqual(r2["failed"], {})
            self.assertLess(r2["probes"], 30)

    def test_two_picks(self):
        pg = FakeSpellPage(NAMES)
        r = LV.click_spells(pg.rpc, pg, [{"name": "Magic Missile", "cantrips": False}, {"name": "Shield"}])
        self.assertEqual(r["failed"], {})
        self.assertEqual(pg.picked, ["Magic Missile", "Shield"])
        self.assertLess(r["probes"], 40)

    def test_own_picks_come_off(self):
        pg = FakeOwnPicks(["Sleep", "Shield", "Grease"])
        needs = [{"name": "Sleep", "cantrips": False, "remove": True}, {"name": "Grease", "remove": True}]
        r = LV.click_spells(pg.rpc, pg, needs)
        self.assertEqual((r["failed"], r["picked"], pg.names), ({}, ["Sleep", "Grease"], ["Shield"]))
        self.assertIn("picks", LV._last_hit)
        self.assertNotIn("spells", LV._last_hit)

    def test_a_pick_that_stays_is_named(self):
        pg = FakeOwnPicks(["Sleep"])
        pg.stuck = True
        r = LV.click_spells(pg.rpc, pg, [{"name": "Sleep", "remove": True}])
        self.assertIn("still picked", r["failed"]["Sleep"])

    def test_grid_elsewhere(self):
        # the list further left and lower than the search start, at a fractional offset
        pg = FakeSpellPage(NAMES, origin=(180.5, 700.25))
        r = LV.click_spells(pg.rpc, pg, [{"name": "Shield"}])
        self.assertEqual((r["failed"], pg.picked), ({}, ["Shield"]))

    def test_already_placed_and_unknown(self):
        pg = FakeSpellPage(NAMES)
        pg.picked = ["Shield"]
        r = LV.click_spells(pg.rpc, pg, [{"name": "Shield"}, {"name": "Fireball"}])
        self.assertEqual(r["picked"], ["Shield"])
        self.assertIn("not offered", r["failed"]["Fireball"])

    def test_no_open_slot(self):
        pg = FakeSpellPage(NAMES, open_slots=0)
        r = LV.click_spells(pg.rpc, pg, [{"name": "Shield"}])
        self.assertIn("disabled", r["failed"]["Shield"])

    def test_nothing_under_the_cursor(self):
        pg = FakeSpellPage(NAMES, origin=(-500.0, -500.0))   # never hoverable
        r = LV.click_spells(pg.rpc, pg, [{"name": "Shield"}])
        self.assertIn("no spell button found", r["failed"]["Shield"])
        self.assertEqual(pg.picked, [])

    def test_spiral(self):
        pts = LV.spiral(100, 100, 10, 1920, 1080, limit=9)
        self.assertEqual(pts[0], (100, 100))
        self.assertEqual(len(set(pts)), 9)
        self.assertTrue(all(abs(x - 100) <= 10 and abs(y - 100) <= 10 for x, y in pts))


class ServerWiring(unittest.TestCase):
    """level_up() with no plan sends the stored plan; get_status shows the LEVEL UP line."""

    def test_level_up_uses_stored_plan(self):
        from bg3ai.tools import core, overview, plumbing, progression

        mem = Path(tempfile.mkdtemp(prefix="bg3lv-"))
        self.addCleanup(shutil.rmtree, mem, True)
        (mem / "party-build.md").write_text(BUILD)
        sent = {}

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return ST if op == "state.status" else default

        def fake_act(tool, op, args, wait_s=25.0, context="server", wait=True, note=""):
            sent.update(op=op, args=args, note=note)
            return "level_up: done"

        saved = (core.game, plumbing._act, core.MEMORY, plumbing._who)
        core.game, plumbing._act, core.MEMORY, plumbing._who = G(), fake_act, mem, (lambda ref: "u-gale")
        try:
            overview._LEVEL_NUDGE.observe(ST)
            out = progression.level_up("Gale")
            self.assertEqual(out, "level_up: done")
            self.assertEqual(sent["op"], "ui.level_up")
            self.assertEqual(sent["args"], {"uuid": "u-gale", "plan": {"subclass": "Evocation",
                                                                       "spells": ["Magic Missile", "Shield"]}})
            self.assertIn("Gale L2 from memory/party-build.md", sent["note"])
            self.assertEqual(overview._LEVEL_NUDGE.rows, [])            # done: no more nudging for Gale
            progression.level_up("Gale", plan='{"subclass": "Divination"}')  # an explicit plan wins
            self.assertEqual(sent["args"]["plan"], {"subclass": "Divination"})
            self.assertTrue(overview._level_up_line(ST).startswith("LEVEL UP: u-gale (2) (level_up(who)"))
        finally:
            core.game, plumbing._act, core.MEMORY, plumbing._who = saved

    def test_camp_member_is_swapped_in_levelled_and_swapped_back(self):
        from bg3ai.tools import core, plumbing, progression, travel
        wyll = {"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}
        party = [{"uuid": f"u-{n}", "name": n.title(), "level": 5} for n in ("claude", "gale", "karlach", "sh")]
        party[0]["avatar"] = True
        state = {"in_combat": False, "party": list(party), "camp": [wyll]}
        swaps, levels, jobs = [], [], []

        def fake_swap(into, out="", leave_camp=True):
            swaps.append((into, out, leave_camp))
            if into == "Wyll":
                state["party"] = [r for r in state["party"] if r["name"] != out] + [dict(wyll)]
            else:
                state["party"] = [r for r in state["party"] if r["name"] != "Wyll"] + [p for p in party if p["name"] == into]
            return "swap_party: done — joined"

        def fake_level(uuid, plan):
            levels.append((uuid, plan))
            w = next(r for r in state["party"] if r["uuid"] == "u-wyll")
            w["level_up"] = 5 if w.get("level_up") == 4 else 0   # two levels waiting
            return "level_up: done"

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                if op == "state.status":
                    return state
                return {"region": "Shadow-Cursed Lands"} if op == "ui.state" else default

            def run_job(self, op, args=None, wait_s=0, context="server"):
                jobs.append(op)
                return type("R", (), {"status": "done"})()

        saved = (core.game, progression._level_up, plumbing._who, travel.swap_party)
        core.game, progression._level_up, plumbing._who, travel.swap_party = G(), fake_level, (lambda ref: "u-wyll"), fake_swap
        try:
            out = progression.level_up("Wyll", out="Gale")
        finally:
            core.game, progression._level_up, plumbing._who, travel.swap_party = saved
        self.assertTrue(out.startswith("level_up: done — Wyll (camp member)"), out)
        self.assertEqual(swaps, [("Wyll", "Gale", False), ("Gale", "Wyll", False)])
        self.assertEqual(len(levels), 2)
        self.assertIn("L4: level_up: done", out)
        self.assertIn("L5: level_up: done", out)
        self.assertEqual(jobs, ["act.leave_camp"])     # was away from camp: leaves again

    def test_camp_member_second_level_fails_says_partly_done(self):
        """Live 12:4x: Wyll L4 went through, L5 failed on the closing page: not a bare FAILED."""
        from bg3ai.tools import core, plumbing, progression, travel
        wyll = {"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}
        party = [{"uuid": f"u-{n}", "name": n.title(), "level": 5} for n in ("claude", "gale", "karlach", "sh")]
        state = {"in_combat": False, "party": list(party), "camp": [wyll]}

        def fake_swap(into, out="", leave_camp=True):
            if into == "Wyll":
                state["party"] = [r for r in state["party"] if r["name"] != out] + [dict(wyll)]
            return "swap_party: done — joined"

        def fake_level(uuid, plan):
            w = next(r for r in state["party"] if r["uuid"] == "u-wyll")
            if w.get("level_up") == 4:
                w["level_up"] = 5
                return "level_up: done"
            return "level_up: FAILED — the ability +/- buttons did nothing"

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return state if op == "state.status" else ({"region": "Campsite"} if op == "ui.state" else default)

            def run_job(self, op, args=None, wait_s=0, context="server"):
                return type("R", (), {"status": "done"})()

        saved = (core.game, progression._level_up, plumbing._who, travel.swap_party)
        core.game, progression._level_up, plumbing._who, travel.swap_party = G(), fake_level, (lambda ref: "u-wyll"), fake_swap
        try:
            out = progression.level_up("Wyll", out="Gale")
        finally:
            core.game, progression._level_up, plumbing._who, travel.swap_party = saved
        self.assertTrue(out.startswith("level_up: partly done (1 of 2 levels) — Wyll (camp member)"), out)

    def test_camp_member_second_level_needs_picks_says_partly_done(self):
        """Live 12:2x: Wyll L4 done, L5's stored plan lacked an invocation + a spell: he stays in with the page
        open (no swap back), and the headline still says a level went through."""
        from bg3ai.tools import core, plumbing, progression, travel
        wyll = {"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}
        party = [{"uuid": f"u-{n}", "name": n.title(), "level": 5} for n in ("claude", "gale", "karlach", "sh")]
        state = {"in_combat": False, "party": list(party), "camp": [wyll]}
        swaps = []

        def fake_swap(into, out="", leave_camp=True):
            swaps.append(into)
            if into == "Wyll":
                state["party"] = [r for r in state["party"] if r["name"] != out] + [dict(wyll)]
            return "swap_party: done — joined"

        def fake_level(uuid, plan):
            w = next(r for r in state["party"] if r["uuid"] == "u-wyll")
            if w.get("level_up") == 4:
                w["level_up"] = 5
                return "level_up: done"
            return "level_up: FAILED — finish: spell choice 'spells' needs 1 more spell in plan.spells; can pick: Fear"

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return state if op == "state.status" else ({"region": "Campsite"} if op == "ui.state" else default)

        saved = (core.game, progression._level_up, plumbing._who, travel.swap_party)
        core.game, progression._level_up, plumbing._who, travel.swap_party = G(), fake_level, (lambda ref: "u-wyll"), fake_swap
        try:
            out = progression.level_up("Wyll", out="Gale")
        finally:
            core.game, progression._level_up, plumbing._who, travel.swap_party = saved
        self.assertTrue(out.startswith("level_up: partly done (1 of 2 levels) — Wyll (camp member)"), out)
        self.assertIn("stays in the party", out)
        self.assertEqual(swaps, ["Wyll"])

    def test_party_name_resolves_on_a_fresh_bridge(self):
        """Live 12:3x: pickpocket(who="Shadowheart") as a fresh bridge's first call: "unknown target"."""
        from bg3ai.render import Handles
        from bg3ai.tools import core, plumbing
        su = "c774d764-4a17-48dc-b470-32ace9ce4471"
        reads = []

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                reads.append(op)
                return {"party": [{"uuid": su, "name": "Shadowheart"}]} if op == "state.status" else default
        saved = (core.game, core.H)
        core.game, core.H = G(), Handles()
        try:
            self.assertEqual(plumbing._uuid("Shadowheart"), su)
            self.assertEqual(reads, ["state.status"])
            self.assertEqual(plumbing._uuid("shadowheart"), su)          # known now: no second read
            self.assertEqual(reads, ["state.status"])
            with self.assertRaises(ValueError):
                plumbing._uuid("e99")                                   # a stale handle never triggers a read
            self.assertEqual(reads, ["state.status"])
            with self.assertRaises(ValueError):
                plumbing._uuid("Nobody")
        finally:
            core.game, core.H = saved

    def test_who_prefers_the_party_member_over_a_namesake(self):
        """S035 19:32/19:38: a hostile copy named 'Karlach' made use_ability(who="Karlach") / set_party(who=
        "Shadowheart") fail "is ambiguous"; a `who` is always ours. A target name stays ambiguous."""
        from bg3ai.render import Handles
        from bg3ai.tools import core, plumbing
        ka, foe = "aaaaaaaa-2222-3333-4444-555555555555", "bbbbbbbb-2222-3333-4444-555555555555"

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return {"party": [{"uuid": ka, "name": "Karlach"}]} if op == "state.status" else default
        saved = (core.game, core.H)
        core.game, core.H = G(), Handles()
        try:
            core.H.get(ka, "Karlach"); core.H.get(foe, "Karlach")
            self.assertEqual(plumbing._who("Karlach"), ka)
            self.assertEqual(plumbing._who_uuid("karlach"), ka)
            with self.assertRaises(ValueError):
                plumbing._uuid("Karlach")                               # as a target: still ask
        finally:
            core.game, core.H = saved

    def test_who_two_summons_one_name_takes_the_one_in_the_fight(self):
        """S034 19:17:15: 'Spiritual Weapon' is ambiguous: e328 (an earlier cast's, gone), e612 (now)."""
        from bg3ai.render import Handles
        from bg3ai.tools import core, plumbing
        old, new = "aaaaaaaa-0000-0000-0000-000000000328", "aaaaaaaa-0000-0000-0000-000000000612"
        order = [{"uuid": new, "summon": True, "relation": "party"}]

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                if op == "state.combat":
                    return {"active": True, "current": new, "order": order}
                return {"party": []} if op == "state.status" else default
        saved = (core.game, core.H)
        core.game, core.H = G(), Handles()
        try:
            core.H.get(old, "Spiritual Weapon"); core.H.get(new, "Spiritual Weapon")
            self.assertEqual(plumbing._who_uuid("Spiritual Weapon"), new)
            order.append({"uuid": old, "summon": True, "relation": "party"})   # both in the fight: the acting one
            self.assertEqual(plumbing._who_uuid("Spiritual Weapon"), new)
            order[0]["dead"] = True
            self.assertEqual(plumbing._who_uuid("Spiritual Weapon"), old)
        finally:
            core.game, core.H = saved

    def test_react_by_name_maps_to_the_option_number(self):
        """S034 19:03:14: react(which="Shield") → "no reaction option Shield (3 shown)"; options had no names."""
        from bg3ai.tools import dialogue
        r = {"prompt": "Justiciar Soulhunter used Ranged Attack on Gale. They rolled 17. | Choose how to react. | "
                       "76/81 | Shield | II | Shield | II | III | Shield | III | Do Not React",
             "options": [{"i": 1, "decision": "Undecided"}, {"i": 2}, {"i": 3}]}
        self.assertEqual(dialogue._reaction_index(r, "Shield"), 1)
        r2 = {"prompt": "Choose how to react. | Counterspell | III | Shield | I", "options": [{"i": 1}, {"i": 2}]}
        self.assertEqual(dialogue._reaction_index(r2, "shield"), 2)
        self.assertEqual(dialogue._reaction_index({"options": [{"i": 1, "name": "Divine Smite"}, {"i": 2, "name": "Shield"}]},
                                           "Shield"), 2)
        why = dialogue._reaction_index(r2, "Hellish Rebuke")
        self.assertIn("1=Counterspell, 2=Shield", why)
        self.assertIn("no reaction prompt", dialogue._reaction_index(None, "Shield"))

    def test_s088_react_by_name_with_a_portrait_hp_token_and_upcast_rows(self):
        """S088 06:16:18: react(which="Shield") → "no reaction option 'Shield' on this prompt (6 options: 1=+1/1,
        2=Shield, … 7=Shield)": Gale's temporary HP (+1/1) read as a name, the rows (Shield at levels I-VI) nameless."""
        from bg3ai.tools import dialogue
        prompt = ("Inquisitor of the Absolute used Arrow of Arcane Interference on Gale. Inquisitor of the Absolute "
                  "needs 15 to hit. They rolled 16. | Choose how to react. | 177/177 | +1/1 | Shield | II | Shield | "
                  "II | III | Shield | III | IV | Shield | IV | V | Shield | V | VI | Shield | VI | Do Not React")
        old = {"prompt": prompt, "options": [{"i": k, "decision": "Undecided"} for k in range(1, 7)]}
        self.assertEqual(dialogue._reaction_index(old, "Shield"), 1)   # an old mod's nameless rows: the prompt's names
        # the rows as shown (UIState.reactionRows): name and level, display order
        rows = {"prompt": prompt, "options": [{"i": 1, "who": "Gale", "name": "Shield"}] +
                [{"i": k, "who": "Gale", "name": "Shield", "level": k} for k in range(2, 7)]}
        self.assertEqual(dialogue._reaction_index(rows, "Shield"), 1)
        self.assertEqual(dialogue._reaction_index(rows, "Shield 3"), 3)
        self.assertEqual(dialogue._reaction_index(rows, "shield III"), 3)
        self.assertEqual(dialogue._reaction_index(rows, "Shield (level 6)"), 6)
        self.assertEqual(dialogue._reaction_index(rows, "Shield L1"), 1)
        why = dialogue._reaction_index(rows, "Shield 7")
        self.assertIn("6=Shield (level 6)", why)
        cs = {"prompt": "Adept of the Absolute cast Guiding Bolt on Claude. | Choose how to react. | 179/179 | "
                        "+17/17 | V | Counterspell | V | Do Not React",
              "options": [{"i": 1, "who": "Gale", "name": "Counterspell", "level": 5}]}
        self.assertEqual(dialogue._reaction_index(cs, "Counterspell"), 1)
        self.assertEqual(dialogue._reaction_index({**cs, "options": [{"i": 1, "decision": "Undecided"}]}, "Counterspell"), 1)

    def test_name_by_a_whole_word_and_an_ally_in_the_fight(self):
        """S045 00:15 look_at("Aylin") for "Dame Aylin"; S043 23:15 talk_to("Jaheira"), an ally only in the turn
        order: both "unknown target"."""
        from bg3ai.render import Handles
        from bg3ai.tools import core, plumbing
        ay, ja = "aaaaaaaa-0000-0000-0000-00000000a71e", "aaaaaaaa-0000-0000-0000-00000000da01"

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                if op == "state.combat":
                    return {"active": True, "order": [{"uuid": ja, "name": "Jaheira", "relation": "ally"}]}
                return {"party": []} if op == "state.status" else ({"characters": []} if op == "state.nearby" else default)
        saved = (core.game, core.H)
        core.game, core.H = G(), Handles()
        try:
            core.H.get(ay, "Dame Aylin")
            self.assertEqual(plumbing._uuid("Aylin"), ay)
            zt = "aaaaaaaa-0000-0000-0000-00000000c0de"
            core.H.get(zt, "Gondian Zanner Toobin")   # S055 06:41 who='Zanner Toobin'
            self.assertEqual(plumbing._uuid("Zanner Toobin"), zt)
            self.assertEqual(plumbing._uuid("Jaheira"), ja)
        finally:
            core.game, core.H = saved

    def test_npc_in_view_resolves_on_a_fresh_bridge(self):
        """S029 16:04: talk_to(npc="Wulbren") as the session's first call failed "unknown target" with him in view."""
        from bg3ai.render import Handles
        from bg3ai.tools import core, plumbing
        wu = "11111111-2222-3333-4444-555555555555"
        reads = []

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                reads.append(op)
                if op == "state.nearby":
                    return {"characters": [{"uuid": wu, "name": "Wulbren Bongle"}], "items": []}
                return {"party": []} if op == "state.status" else default
        saved = (core.game, core.H)
        core.game, core.H = G(), Handles()
        try:
            self.assertEqual(plumbing._uuid("Wulbren"), wu)
            self.assertEqual(reads, ["state.status", "state.nearby"])
            with self.assertRaises(ValueError):
                plumbing._uuid("Nobody")
        finally:
            core.game, core.H = saved

    def test_camp_member_named_on_a_fresh_bridge(self):
        """Live 12:3x: level_up(who="Wyll") as a fresh bridge's first call failed "unknown target 'Wyll'" (only
        party names were known); the earlier tests stubbed _who and hid it."""
        from bg3ai.render import Handles
        from bg3ai.tools import core, progression
        wu = "c774d764-4a17-48dc-b470-32ace9ce447d"
        state = {"in_combat": False, "active": "11111111-2222-3333-4444-555555555555",
                 "party": [{"uuid": "11111111-2222-3333-4444-555555555555", "name": "Claude", "level": 5}],
                 "camp": [{"uuid": wu, "name": "Wyll", "level": 4}]}

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return state if op == "state.status" else default

            def rpc(self, op, *a, **k):
                return state
        saved = (core.game, core.H)
        core.game, core.H = G(), Handles()
        try:
            out = progression.level_up("Wyll")
        finally:
            core.game, core.H = saved
        self.assertEqual(out, "level_up: nothing to do — Wyll (camp) has no level up waiting")

    def test_camp_member_missing_picks_stays_in_with_the_page_open(self):
        """Live 11:14: Wyll L4 needed a cantrip + a spell the stored plan lacked; the swap back then failed."""
        from bg3ai.tools import core, plumbing, progression, travel
        wyll = {"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}
        party = [{"uuid": f"u-{n}", "name": n.title(), "level": 5} for n in ("claude", "gale", "karlach", "sh")]
        party[0]["avatar"] = True
        state = {"in_combat": False, "party": list(party), "camp": [wyll]}
        swaps, jobs = [], []

        def fake_swap(into, out="", leave_camp=True):
            swaps.append((into, out))
            state["party"] = [r for r in state["party"] if r["name"] != out] + [dict(wyll)]
            return "swap_party: done — joined"

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                if op == "state.status":
                    return state
                return {"region": "Shadow-Cursed Lands"} if op == "ui.state" else default

            def run_job(self, op, args=None, wait_s=0, context="server"):
                jobs.append(op)
                return type("R", (), {"status": "done"})()

        need = ("level_up: FAILED — finish: level up is not complete, not finishing: spell choice 'cantrips' needs 1 "
                "more cantrip in plan.cantrips; can pick: Booming Blade")
        saved = (core.game, progression._level_up, plumbing._who, travel.swap_party)
        core.game, progression._level_up, plumbing._who, travel.swap_party = G(), (lambda u, p: need), (lambda ref: "u-wyll"), fake_swap
        try:
            out = progression.level_up("Wyll", out="Gale")
        finally:
            core.game, progression._level_up, plumbing._who, travel.swap_party = saved
        self.assertEqual(swaps, [("Wyll", "Gale")])  # no swap back
        self.assertEqual(jobs, [])                   # no leave camp with the page up
        self.assertIn("Wyll stays in the party (Gale at camp) with the level-up page open", out)
        self.assertNotIn('swap_party(into="Gale", out="Wyll")', out)
        self.assertIn("can pick: Booming Blade", out)

    def test_camp_member_swap_failure_is_reported(self):
        from bg3ai.tools import core, plumbing, progression, travel
        st = dict(ST, camp=[{"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}])

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return st if op == "state.status" else {"region": "Campsite"}

        saved = (core.game, plumbing._who, travel.swap_party)
        core.game, plumbing._who = G(), (lambda ref: "u-wyll")
        travel.swap_party = lambda **k: "swap_party: FAILED to talk to Wyll"
        try:
            out = progression.level_up("Wyll")
        finally:
            core.game, plumbing._who, travel.swap_party = saved
        self.assertIn("level_up: FAILED — Wyll is in camp and the swap-in did not finish", out)

    def test_camp_member_with_no_room_says_why_with_no_call(self):
        # REVIEW-17b G2: 'nobody can make room: level_up(who="Wyll", out=<companion>)' named the next call
        from bg3ai.tools import core, plumbing, progression
        party = [{"uuid": "u-claude", "name": "Claude", "level": 5, "avatar": True}] + [
            {"uuid": f"u-{n}", "name": n.title(), "level": 5, "dead": True} for n in ("gale", "karlach", "sh")]
        st = {"in_combat": False, "party": party, "camp": [{"uuid": "u-wyll", "name": "Wyll", "level": 3, "level_up": 4}]}

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                return st if op == "state.status" else {"region": "Campsite"}

        saved = (core.game, plumbing._who)
        core.game, plumbing._who = G(), (lambda ref: "u-wyll")
        try:
            out = progression.level_up("Wyll")
            named = progression.level_up("Wyll", out="Halsin")
        finally:
            core.game, plumbing._who = saved
        self.assertEqual(out, "level_up: FAILED — Wyll is in camp and nobody can make room: the party is full and no "
                              "member but the avatar is alive")
        self.assertEqual(named, "level_up: FAILED — Wyll is in camp and nobody can make room: 'Halsin' is not in the "
                                "party")

    def test_level_up_clicks_spells_then_reruns(self):
        from bg3ai.tools import plumbing, progression, reporting, world_tools

        calls = []

        def fake_act(tool, op, args, wait_s=25.0, context="server", wait=True, note=""):
            calls.append(note)
            if len(calls) == 1:
                reporting._batch["result"] = {"needs_clicks": [{"name": "Hex", "cantrips": False}]}
                return "level_up: FAILED — finish: spell picks need mouse clicks (Hex)"
            reporting._batch["result"] = {"finished": True}
            return "level_up: done — finished"

        clicked = {}

        def fake_click(rpc, inp, needs, log=None):
            clicked["needs"] = needs
            return {"picked": ["Hex"], "failed": {}, "probes": 12}

        saved = (plumbing._act, plumbing._who, world_tools._inp, LV.click_spells)
        plumbing._act, plumbing._who, world_tools._inp, LV.click_spells = fake_act, (lambda ref: "u-wyll"), (lambda: object()), fake_click
        try:
            out = progression.level_up("Wyll", plan='{"spells": ["Hex"], "passives": ["Agonizing Blast"]}')
            self.assertEqual(out, "level_up: done — finished")
            self.assertEqual(clicked["needs"], [{"name": "Hex", "cantrips": False}])
            self.assertEqual(len(calls), 2)
            self.assertIn("clicked spells: Hex", calls[1])
        finally:
            plumbing._act, plumbing._who, world_tools._inp, LV.click_spells = saved

    def test_level_up_in_session_0_says_why_the_spell_picks_werent_clicked(self):
        # review of 56c99741 (QA Q1-27's own case): with no input the picks were skipped silently, and the mod's text
        # says "the level_up tool clicks these itself"
        from unittest import mock

        from bg3ai import hostos, input_win
        from bg3ai.tools import plumbing, progression, reporting, world_tools

        def fake_act(tool, op, args, wait_s=25.0, context="server", wait=True, note=""):
            reporting._batch["result"] = {"needs_clicks": [{"name": "Magic Missile"}, {"name": "Shield"}]}
            return "level_up: FAILED — spell picks pending (Magic Missile, Shield)"

        saved = (plumbing._act, plumbing._who, world_tools._inp, LV.click_spells)
        plumbing._act, plumbing._who, world_tools._inp = fake_act, (lambda ref: "u-gale"), (lambda: None)
        LV.click_spells = lambda *a, **k: self.fail("clicked without input")
        try:
            with mock.patch.object(hostos, "WINDOWS", True), \
                    mock.patch.object(hostos, "off_desktop", lambda session_id=None: True):  # fmt: skip
                out = progression.level_up("Gale", plan='{"spells": ["Magic Missile", "Shield"]}')
        finally:
            plumbing._act, plumbing._who, world_tools._inp, LV.click_spells = saved
        self.assertTrue(out.startswith("level_up: FAILED — spell picks pending"), out)
        self.assertIn(input_win.OFF_DESKTOP, out)


if __name__ == "__main__":
    unittest.main()


class ServerRetryAndRefresh(unittest.TestCase):
    def test_unrendered_subclass_labels_retry_once(self):
        from bg3ai.tools import plumbing, progression, reporting

        calls = []

        def fake_act(tool, op, args, wait_s=25.0, context="server", wait=True, note=""):
            calls.append(op)
            reporting._batch["result"] = {}
            if len(calls) == 1:
                return "level_up: FAILED — subclass: no 'Evocation'; choices: #1, #2, #3 — stage=subclass"
            return "level_up: done — finished complete"

        saved = (plumbing._act, plumbing._who)
        plumbing._act, plumbing._who = fake_act, (lambda ref: "u-gale")
        try:
            out = progression.level_up("Gale", plan='{"subclass": "Evocation", "spells": ["Sleep"]}')
            self.assertEqual((out, len(calls)), ("level_up: done — finished complete", 2))
        finally:
            plumbing._act, plumbing._who = saved

    def test_ambiguous_portrait_selects_the_member_and_retries(self):
        # S042 23:11: "cannot tell this character's portrait apart; select it first (act.select)" ×2 (Shadowheart).
        from bg3ai.tools import core, plumbing, progression, reporting

        calls, selects = [], []

        def fake_act(tool, op, args, wait_s=25.0, context="server", wait=True, note=""):
            calls.append(op)
            reporting._batch["result"] = {}
            if len(calls) == 1:
                return ("level_up: FAILED — open: cannot tell this character's portrait apart; select it first "
                        "(act.select) and retry")
            return "level_up: done — finished complete"

        class G:
            def run_job(self, op, args, wait_s=5):
                selects.append((op, args["char"]))

            def try_rpc(self, *a, **k):
                return None

        saved = (plumbing._act, plumbing._who, plumbing._active, core.game)
        plumbing._act, plumbing._who, plumbing._active, core.game = fake_act, (lambda ref: "u-sh"), (lambda: "u-claude"), G()
        try:
            out = progression.level_up("Shadowheart", plan='{"spells": ["Bless"]}')
            self.assertEqual((out, len(calls)), ("level_up: done — finished complete", 2))
            # selected up front, once more on the ambiguity, then the control given back
            self.assertEqual(selects, [("act.select", "u-sh"), ("act.select", "u-sh"), ("act.select", "u-claude")])
        finally:
            plumbing._act, plumbing._who, plumbing._active, core.game = saved

    def test_member_selected_before_the_page_opens(self):
        # S062 10:17-10:23: Shadowheart and Wyll level_up unselected: open waited 25 s ("closed_page=another
        # character's page"), spell clicks found no button ×4; worked at once after a hand select. Now the tool
        # selects first; a FAILED keeps the member selected (the retry's page), the active member needs no select.
        from bg3ai.tools import core, plumbing, progression, reporting, uitools, world_tools

        selects, order, results = [], [], ["level_up: FAILED — finish: spell picks pending (Light)",
                                           "level_up: done — finished complete"]

        def fake_act(tool, op, args, wait_s=25.0, context="server", wait=True, note=""):
            order.append("act")
            reporting._batch["result"] = {}
            return results.pop(0)

        class G:
            def run_job(self, op, args, wait_s=5):
                selects.append(args["char"])
                order.append("select")

            def try_rpc(self, *a, **k):
                return None

        saved = (plumbing._act, plumbing._who, plumbing._active, core.game, world_tools._inp, uitools._hud_has)
        plumbing._act, plumbing._who, plumbing._active, core.game, world_tools._inp = fake_act, (lambda ref: "u-sh"), (lambda: "u-claude"), G(), (lambda: None)
        uitools._hud_has = lambda u: u == "u-claude"  # the HUD has Claude (A16: the select reads the client)
        try:
            out = progression.level_up("Shadowheart", plan='{"cantrips": ["Light"]}')
            self.assertTrue(out.startswith("level_up: FAILED"))
            self.assertEqual((selects, order), (["u-sh"], ["select", "act"]))   # no give-back after a failure
            out = progression.level_up("Shadowheart", plan='{"cantrips": ["Light"]}')
            self.assertEqual(out, "level_up: done — finished complete")
            self.assertEqual(selects, ["u-sh", "u-sh", "u-claude"])
            selects.clear()
            results.append("level_up: done — finished complete")
            plumbing._who = lambda ref: "u-claude"
            progression.level_up("Claude", plan="{}")
            self.assertEqual(selects, [])   # already the active member
        finally:
            plumbing._act, plumbing._who, plumbing._active, core.game, world_tools._inp, uitools._hud_has = saved

    def test_finish_refreshes_status_for_a_new_level_up(self):
        from bg3ai.tools import core, overview, reporting

        reads = []

        class G:
            def try_rpc(self, op, args=None, context="server", default=None):
                reads.append(op)
                return ST if op == "state.status" else default

        saved = (core.game, overview._LEVEL_NUDGE)
        core.game, overview._LEVEL_NUDGE = G(), LV.Nudge()
        try:
            out = reporting._finish("save_game", {}, "save_game: done", time.monotonic(), events=False)
            self.assertIn("LEVEL UP pending: Gale (2)", out)
            n = reads.count("state.status")
            reporting._finish("save_game", {}, "save_game: done", time.monotonic(), events=False)
            self.assertEqual(reads.count("state.status"), n)    # fresh: no second read within REFRESH_S
        finally:
            core.game, overview._LEVEL_NUDGE = saved

    def test_rerun_after_spell_clicks_keeps_the_page(self):
        """S032 17:28: the rerun after the spell clicks closed this character's frozen (Started) page and lost the
        pick, 4x. The rerun now passes keep_page; the first call never does."""
        from bg3ai.tools import plumbing, progression, reporting, world_tools

        calls = []

        def fake_act(tool, op, args, **kw):
            calls.append(dict(args))
            if len(calls) == 1:
                reporting._batch["result"] = {"needs_clicks": [{"name": "Fireball"}]}
                return "level_up: FAILED — finish: spell picks pending (Fireball)"
            return "level_up: done — finished complete"

        saved = (plumbing._act, world_tools._inp, LV.click_spells)
        plumbing._act, world_tools._inp = fake_act, (lambda: object())
        LV.click_spells = lambda rpc, inp, needs, **kw: {"picked": ["Fireball"], "failed": {}}
        try:
            out = progression._level_up("u-wyll", '{"spells": ["Fireball"]}')
            self.assertTrue(out.startswith("level_up: done"))
            self.assertNotIn("keep_page", calls[0])
            self.assertTrue(calls[1]["keep_page"])
        finally:
            plumbing._act, world_tools._inp, LV.click_spells = saved
