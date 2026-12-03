"""create_character types the name and finishes (RUN-1), save identity and load_game("latest") (RUN-5),
the runner's save-gate decision (UI-2): the MCP tools against a fake game, a fake naming page and save folders.

Run: cd bridge && uv run python -m unittest discover -s tests -p 'test_cc_saves.py'
"""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from unittest import mock

from test_naming import FakeInput, FakePage
from test_saves import make_save, meta_lsf
from test_turn_macros import Base, FakeGame  # sets BG3AI_RUNTIME before importing server

from bg3ai import hostos, naming, settings
from bg3ai.tools import core, reporting, world_tools, newgame, saving, session
from bg3ai.game import GameError, JobResult, NotReady


class CCGame(FakeGame):
    """Character creation: ui.cc_apply (a job), the naming page (FakePage), then the world's party names."""

    def __init__(self, page: FakePage, world_name: str | None = "Ilse") -> None:
        super().__init__()
        self.page, self.world_name = page, world_name
        self.applied: list[dict] = []
        self.config: list[dict] = []
        self.waits: list[float] = []
        self.owner_seen: list[str] = []
        self.cc_open = True
        self.cc_scene_reads = 0   # state.status reads after "Venture forth" that still see the CC scene (SYS_CC_I)
        self.world_screen = "game"
        self.in_dialogue = False
        # After "Venture forth": reads that still see the world before the load (live 01:13, bg3se, origin Lae'zel:
        # client Running, screen game, the origin's pre-placed entity in WLD_Main_A), then the load's game states.
        self.pre_load_reads = 0
        self.pre_load_world = False
        self.load_states = ["LoadLevel"]

    def run_job(self, op, args, context="server", wait_s=25.0, poll_s=0.01, on_start=None):
        if op == "ui.cc_apply":
            self.applied.append(json.loads(json.dumps(args)))
            self.waits.append(wait_s)
            if not self.cc_open or self.page.finished:
                return JobResult("failed", None, "character creation is not open (pages: )")
            return JobResult("done", {"set": {"race": "Elf"}, "complete": True})
        return super().run_job(op, args, context, wait_s, poll_s, on_start)

    def game_state(self):
        self.owner_seen.append(saving.SAVE_OWNER)
        if self.page.finished and self.pre_load_reads > 0:
            self.pre_load_reads -= 1     # polls before the load starts: the old world still reads
            return "Running"
        if self.page.finished and self.load_states:
            self.pre_load_world = False
            st = self.load_states.pop(0)
            if st == "NotReady":   # bg3se: the client's scripts restart during the load
                raise NotReady("the game is still loading")
            return st
        return "Running"

    def rpc(self, op, args=None, context="server", timeout=12.0):
        if op in ("ui.cc_name", "ui.cc_finish", "ui.confirm_probe", "ui.box_open"):
            return self.page.rpc(op, args or {})
        if op == "ui.config":
            self.config.append(dict(args or {}))
            return {"gates": {}}
        if op == "ui.state":
            return {"screen": self.world_screen if self.page.finished or not self.cc_open else "character_creation"}
        if op == "state.status":
            if not self.page.finished or self.world_name is None:
                raise GameError("server not ready")
            if self.pre_load_world:
                return {"level": "WLD_Main_A", "region": "Wilderness",
                        "party": [{"uuid": "p9", "name": self.world_name}]}
            if self.cc_scene_reads > 0:   # live: screen=game, the page's dummy already carries the typed name
                self.cc_scene_reads -= 1
                return {"level": "SYS_CC_I", "region": "Character creation",
                        "party": [{"uuid": "p0", "name": self.world_name}]}
            return {"level": "TUT_Avernus_C", "region": "Nautiloid", "in_dialogue": self.in_dialogue,
                    "party": [{"uuid": "p1", "name": self.world_name}]}
        return super().rpc(op, args, context, timeout)


class NewGameGame(FakeGame):
    """ui.new_game as a job that takes `load_s` and ends `status`; ui.cc_options answers once it is done."""

    def __init__(self, load_s: float = 0.3, status: str = "done") -> None:
        super().__init__()
        self.load_s, self.status = load_s, status
        self.loaded = threading.Event()
        self.ops: list[str] = []

    def run_job(self, op, args, context="server", wait_s=25.0, poll_s=0.01, on_start=None):
        self.ops.append(op)
        if op == "ui.new_game":
            time.sleep(self.load_s)
            if self.status == "done":
                self.loaded.set()
                return JobResult("done", {"screen": "character_creation"})
            return JobResult("failed", None, "not at the main menu")
        return super().run_job(op, args, context, wait_s, poll_s, on_start)

    def rpc(self, op, args=None, context="server", timeout=12.0):
        self.ops.append(op)
        if op == "ui.cc_options":
            return {"open": self.loaded.is_set(), "races": ["Elf"]}
        return super().rpc(op, args, context, timeout)


class NewGameAsync(Base):
    """vis's proposal: new_game returns at once (BG3AI_NEW_GAME_ASYNC=1), memory tools run during the load, the next
    game tool waits for it."""

    def setUp(self) -> None:
        super().setUp()
        p = mock.patch.object(saving, "PLAYTHROUGH", "pt-new")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(newgame._new_game.update, thread=None, result=None)

    def test_returns_at_once_and_the_next_game_tool_waits(self):
        core.game = g = NewGameGame(load_s=0.6)
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", True):
            t = time.monotonic()
            out = newgame.new_game("Explorer")
            self.assertLess(time.monotonic() - t, 0.4)
            self.assertIn("loading character creation in the background", out)
            session.session_clock()                              # no game screen: runs during the load
            self.assertFalse(g.loaded.is_set())
            opts = newgame.character_creation_options()          # waits for the load
        self.assertTrue(g.loaded.is_set())
        self.assertIn("(new_game's load finished; waited", opts)
        self.assertLess(opts.index("Elf"), opts.index("waited"))  # the call's own outcome first (tool_classes.failed)
        self.assertIsNone(newgame._new_game["thread"])

    def test_a_failed_load_is_reported_by_the_next_game_tool(self):
        core.game = NewGameGame(load_s=0.05, status="failed")
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", True):
            newgame.new_game("Explorer")
            opts = newgame.character_creation_options()
        self.assertIn("new_game did NOT open character creation", opts)
        self.assertIn("not at the main menu", opts)

    def test_switch_off_blocks_as_before(self):
        core.game = g = NewGameGame(load_s=0.05)
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", False):
            newgame.new_game("Explorer")
        self.assertTrue(g.loaded.is_set())                      # returned only after the load
        self.assertIsNone(newgame._new_game["thread"])


class NewGameRestartGame(FakeGame):
    """bg3se: the client scripts restart while the new game loads, so polling ui.new_game's job raises "no such job 1"
    (live 00:17) or meets the load itself, NotReady (live 00:48, 00:50); started=False: the start call itself raised
    (no job, no new game). Character creation shows its origins after `open_after` reads (None: never)."""

    def __init__(self, open_after: int | None = 2, error: Exception | None = None, started: bool = True) -> None:
        super().__init__()
        self.open_after, self.reads, self.started = open_after, 0, started
        self.error = error or GameError("no such job 1")
        self.ops: list[str] = []

    def run_job(self, op, args, context="server", wait_s=25.0, poll_s=0.01, on_start=None):
        self.ops.append(op)
        if op == "ui.new_game":
            if self.started and on_start is not None:
                on_start(context, 1)
            raise self.error
        return super().run_job(op, args, context, wait_s, poll_s, on_start)

    def rpc(self, op, args=None, context="server", timeout=12.0):
        self.ops.append(op)
        if op == "ui.cc_options":
            self.reads += 1
            if self.open_after is None or self.reads <= self.open_after:
                raise GameError("character creation is not open (pages: LoadingScreen)")
            return {"origins": [{"i": 1, "name": "Custom"}], "races": ["Elf"]}
        return super().rpc(op, args, context, timeout)


@mock.patch.object(newgame, "RESTART_POLL_S", 0.01)
class NewGameScriptsRestart(Base):
    """new_game on bg3se: the job dies with the client scripts during the load; the screen says how it went."""

    def setUp(self) -> None:
        super().setUp()
        p = mock.patch.object(saving, "PLAYTHROUGH", "pt-new")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(newgame._new_game.update, thread=None, result=None)

    def test_character_creation_open_after_the_restart_is_done(self):
        core.game = g = NewGameRestartGame(open_after=2)
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", False):
            out = newgame.new_game("Explorer")
        self.assertNotIn("FAILED", out)
        self.assertNotIn("no such job", out)
        self.assertIn("character_creation", out)
        self.assertEqual(g.reads, 3)

    def test_character_creation_never_opening_fails_saying_why(self):
        core.game = NewGameRestartGame(open_after=None)
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", False), mock.patch.object(newgame, "NEW_GAME_WAIT_S", 0.05):
            out = newgame.new_game("Explorer")
        self.assertIn("FAILED", out)
        self.assertIn("client scripts restarted during the load and character creation didn't open", out)

    def test_the_poll_meeting_the_load_reads_the_screen_too(self):
        core.game = NewGameRestartGame(open_after=1, error=NotReady("EVAL_ENGINE_NOT_READY"))
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", False):
            out = newgame.new_game("Explorer")
        self.assertNotIn("NOT READY", out)
        self.assertIn("character_creation", out)

    def test_not_ready_before_the_job_started_is_reported_as_before(self):
        core.game = g = NewGameRestartGame(error=NotReady("EVAL_ENGINE_NOT_READY"), started=False)
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", False):
            out = newgame.new_game("Explorer")
        self.assertIn("NOT READY", out)
        self.assertNotIn("ui.cc_options", g.ops)

    def test_another_error_is_reported_as_before(self):
        core.game = g = NewGameRestartGame(error=GameError("not at the main menu"))
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", False):
            out = newgame.new_game("Explorer")
        self.assertIn("not at the main menu", out)
        self.assertNotIn("ui.cc_options", g.ops)

    def test_async_the_next_game_tool_sees_the_load_done(self):
        core.game = NewGameRestartGame(open_after=1)
        with mock.patch.object(newgame, "NEW_GAME_ASYNC", True):
            newgame.new_game("Explorer")
            opts = newgame.character_creation_options()
        self.assertNotIn("did NOT open character creation", opts)
        self.assertIn("Elf", opts)


@mock.patch.object(naming.time, "sleep", lambda s: None)
class CreateCharacter(Base):
    def setUp(self) -> None:
        super().setUp()
        for mod, k, v in ((saving, "PLAYTHROUGH", "pt-new"), (saving, "SAVE_OWNER", ""), (saving, "SAVE_PREFIX", ""),
                          (newgame, "CC_BUDGET_S", 0.3), (newgame, "CC_NAMING_S", 0.1),
                          (hostos, "WINDOWS", False)):  # the SendInput naming route (Windows: by key)
            p = mock.patch.object(mod, k, v)
            p.start()
            self.addCleanup(p.stop)

    def use(self, page: FakePage, world_name: str | None = "Ilse") -> tuple[CCGame, FakeInput]:
        g, inp = CCGame(page, world_name), FakeInput(page)
        core.game = g  # Base restores it
        p = mock.patch.object(world_tools, "_inp", lambda: inp)
        p.start()
        self.addCleanup(p.stop)
        return g, inp

    def test_name_typed_finished_checked_and_owner_set(self):
        g, inp = self.use(FakePage())
        out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertIn("character created and finished: 'Ilse' (name checked in game)", out)
        self.assertEqual(g.applied[0]["finish"], False)  # cc_apply never presses "Venture forth" itself
        self.assertEqual(g.applied[0]["plan"]["name"], "Ilse")
        self.assertIn("Ilse", inp.typed)
        self.assertTrue(g.page.finished)
        self.assertEqual([op for op, _ in g.page.calls][-1], "ui.cc_finish")
        self.assertEqual((saving.SAVE_OWNER, saving.SAVE_PREFIX), ("Ilse", "Ilse-"))  # I3

    def test_first_look_and_first_save_ride_on_the_result(self):
        # naut2: 12-14 s idle after creation in every run (get_status, save_game, memory_edit, note, look,
        # get_frontier...). The result now has the first look and queues Sxxx-start itself.
        self.use(FakePage())
        saved: list[str] = []
        fake_save = mock.patch.object(saving.SAVER, "save",
                                      lambda label, sync=False: saved.append(label) or f"save_game: queued '{label}'")
        with mock.patch.dict(os.environ, {"BG3AI_SESSION": "S001"}), fake_save:
            out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertEqual(saved, ["S001-start"])
        self.assertLess(out.index("FIRST LOOK"), out.index("first save (no save_game needed)"))
        self.assertIn("FIRST LOOK (this is get_status + look):\n", out)  # D630: no "don't read again"
        self.assertIn("PARTY e", out)                          # look(full=True)'s status block
        self.assertNotIn("NEXT", out)  # D630: no 'NEXT: issue the first move now; write PLAYTHROUGH.md ...'
        # nested: the look's own metric record is marked nested (not a separate agent read)
        self.assertFalse(reporting._batch["active"])

    def test_first_look_and_save_failures_say_what_failed_with_no_call(self):
        # night 2026-11-04: '; call look' and ': save_game(label="S001-start")' pointed at the next call
        self.use(FakePage())

        def boom(*a, **k):
            raise RuntimeError("down")

        with mock.patch.dict(os.environ, {"BG3AI_SESSION": "S001"}), mock.patch.object(saving.SAVER, "save", boom), \
                mock.patch.object(newgame.overview, "look", boom):
            out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertIn("FIRST LOOK (this is get_status + look):\n(first look failed: RuntimeError: down)\n", out)
        self.assertIn("first save not started (RuntimeError: down): no 'S001-start' save was made", out)
        self.assertNotIn("call look", out)
        self.assertNotIn("save_game(", out)

    def test_first_look_waits_out_the_cc_scene(self):
        # naut3 (3/3 runs): right after "Venture forth" the CC scene reads as screen=game with the dummy named; the
        # name was "checked" there and the FIRST LOOK said "WHERE Character creation", so the agent read again
        # 10-15 s later. Now the check waits for the real level.
        g, _ = self.use(FakePage())
        g.cc_scene_reads = 3
        with mock.patch.object(newgame, "CC_WORLD_POLL_S", 0.01):
            out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertEqual(g.cc_scene_reads, 0)
        self.assertIn("(name checked in game)", out)
        self.assertIn("WHERE Nautiloid", out)
        self.assertNotIn("Character creation", out)
        self.assertNotIn("NEXT", out)  # D630: no 'NEXT: issue the first move now; write PLAYTHROUGH.md ...'

    def test_world_before_the_load_is_not_checked(self):
        # live 01:13 (bg3se, origin Lae'zel): 2.8 s after "Venture forth" the client still said Running on screen
        # game and the server read the origin's pre-placed entity (WLD_Main_A, 12/12): "name checked in game" and a
        # FIRST LOOK of "WHERE Wilderness ... Nothing visible", taken while the loading screen showed. The world
        # counts once the load has been seen.
        for load in (["LoadLevel"], ["NotReady", "LoadLevel"], ["NotReady"]):
            with self.subTest(load=load):
                saving.SAVE_OWNER, saving.SAVE_PREFIX = "", ""   # the previous subtest adopted Lae'zel
                g, _ = self.use(FakePage(can_edit=False), world_name="Lae'zel")
                g.pre_load_reads, g.pre_load_world, g.load_states = 2, True, list(load)
                with mock.patch.object(newgame, "CC_WORLD_POLL_S", 0.01):
                    out = newgame.create_character(json.dumps({"origin": "Lae'zel"}))
                self.assertIn("'Lae'zel' (name checked in game)", out)
                self.assertIn("WHERE Nautiloid", out)
                self.assertNotIn("Wilderness", out)

    def test_no_load_seen_is_not_the_world(self):
        g, _ = self.use(FakePage(can_edit=False), world_name="Lae'zel")
        g.load_states = []          # Running throughout: the load never showed within the budget
        newgame.CC_BUDGET_S = 0.5
        with mock.patch.object(newgame, "CC_WORLD_POLL_S", 0.01):
            out = newgame.create_character(json.dumps({"origin": "Lae'zel"}))
        self.assertIn("hadn't loaded yet", out)
        self.assertNotIn("FIRST LOOK", out)

    def test_first_look_in_the_opening_dialogue_says_advance_first(self):
        g, _ = self.use(FakePage())
        g.world_screen, g.in_dialogue = "dialogue", True
        out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertIn("(name checked in game)", out)
        self.assertIn("DIALOGUE", out)  # the first look shows the opening conversation; no NEXT line (D630)
        self.assertNotIn("NEXT", out)

    def test_loading_screen_is_not_the_world(self):
        g, _ = self.use(FakePage())
        g.world_screen = "loading"
        out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertIn("hadn't loaded yet to check it; get_status shows the name once it has)", out)  # D630: no "don't call"
        self.assertNotIn("FIRST LOOK", out)

    def test_first_look_switch_off(self):
        self.use(FakePage())
        saved: list[str] = []
        with mock.patch.object(newgame, "CC_FIRST_LOOK", False), mock.patch.dict(os.environ, {"BG3AI_SESSION": "S001"}), \
                mock.patch.object(saving.SAVER, "save", lambda label, sync=False: saved.append(label) or ""):
            out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertNotIn("FIRST LOOK", out)
        self.assertEqual(saved, [])

    def test_no_first_look_when_the_world_was_not_checked(self):
        self.use(FakePage(), world_name=None)
        out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertIn("hadn't loaded yet", out)
        self.assertNotIn("FIRST LOOK", out)

    def test_owner_is_the_default_name(self):
        saving.SAVE_OWNER, saving.SAVE_PREFIX = "Claude", "Claude-"
        g, inp = self.use(FakePage(), world_name="Claude")
        out = newgame.create_character(json.dumps({"class": "Paladin"}))
        self.assertIn("'Claude' (name checked in game)", out)
        self.assertIn("Claude", inp.typed)
        self.assertEqual(saving.SAVE_PREFIX, "Claude-")

    def test_wrong_name_in_the_world_is_an_error(self):
        g, _ = self.use(FakePage(), world_name="Tav")
        out = newgame.create_character(json.dumps({"class": "Wizard", "name": "Ilse"}))
        self.assertTrue(out.startswith("FAILED: character creation finished, but the character in the world is "
                                       "called 'Tav', not 'Ilse'"), out)
        self.assertEqual(saving.SAVE_PREFIX, "")  # not adopted

    def test_no_name_and_no_owner_is_refused(self):
        g, _ = self.use(FakePage())
        out = newgame.create_character(json.dumps({"class": "Wizard"}))
        self.assertIn("put the character's name in the plan", out)
        self.assertEqual(g.applied, [])
        self.assertFalse(g.page.finished)

    def test_name_other_than_the_owner_is_refused(self):
        saving.SAVE_OWNER = "Claude"
        g, _ = self.use(FakePage())
        out = newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertIn("saves belong to 'Claude'", out)
        self.assertEqual(g.applied, [])

    def test_naming_failure_never_finishes(self):
        g, _ = self.use(FakePage(focus_on_click=False))
        out = newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertIn("didn't focus", out)
        self.assertIn("NOT finished", out)
        self.assertFalse(g.page.finished)
        self.assertEqual(saving.SAVE_OWNER, "")

    def test_bad_name_refused_before_applying(self):
        g, _ = self.use(FakePage())
        out = newgame.create_character(json.dumps({"name": "x" * 21}))
        self.assertIn("longer than the page allows", out)
        self.assertEqual(g.applied, [])

    def test_unreadable_world_still_sets_the_owner_and_says_so(self):
        g, _ = self.use(FakePage(), world_name=None)
        out = newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertIn("hadn't loaded yet", out)
        self.assertEqual(saving.SAVE_OWNER, "Ilse")

    def test_slow_world_returns_within_the_budget_with_the_owner_already_set(self):
        newgame.CC_BUDGET_S, newgame.CC_NAMING_S = 1.0, 0.4
        g, _ = self.use(FakePage(), world_name=None)  # the load never ends
        t0 = time.monotonic()
        out = newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertLessEqual(g.waits[0], 0.6)  # cc_apply's wait leaves room for naming
        self.assertIn("hadn't loaded yet", out)
        self.assertIn("Ilse", g.owner_seen)  # adopted before the read-back wait
        self.assertEqual(saving.SAVE_PREFIX, "Ilse-")

    def test_second_call_after_a_finished_cc_says_so(self):
        g, _ = self.use(FakePage())
        newgame.create_character(json.dumps({"name": "Ilse"}))
        out = newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertIn("REFUSED: character creation isn't open: the character is already created ('Ilse'", out)
        self.assertNotIn("Don't call", out)  # D630

    def test_no_cc_and_no_world_points_to_new_game(self):
        g, _ = self.use(FakePage(), world_name=None)
        g.cc_open = False
        out = newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertIn("REFUSED: character creation isn't open (new_game opens it from the main menu)", out)

    def test_origin_without_name_takes_the_world_name(self):
        g, inp = self.use(FakePage(can_edit=False), world_name="Lae'zel")
        out = newgame.create_character(json.dumps({"origin": "Lae'zel"}))
        self.assertIn("'Lae'zel' (name checked in game)", out)
        self.assertEqual(inp.typed, [])
        self.assertEqual(saving.SAVE_PREFIX, "Lae'zel-")

    def _timing(self) -> list[dict]:
        f = core.RUNTIME / "stage_ms.jsonl"
        if not f.exists():
            return []
        return [r for r in map(json.loads, f.read_text().splitlines()) if r.get("op") == "create_character"]

    def test_timing_record_per_attempt(self):
        # SESSION-WATCH "create_character time + attempts" reads these: one record per call, ok or not
        n0 = len(self._timing())
        self.use(FakePage(focus_on_click=False))
        newgame.create_character(json.dumps({"name": "Ilse"}))
        g, _ = self.use(FakePage(popup=True))
        self.assertIn("name checked in game", newgame.create_character(json.dumps({"name": "Ilse"})))
        recs = self._timing()[n0:]
        self.assertEqual([r["ok"] for r in recs], [False, True])
        self.assertIn("didn't focus", recs[0]["error"])
        ok = recs[1]
        self.assertEqual((ok["pacing"], ok["via"], ok["popups"]), ("state", "typed", 1))
        # naut3: vis's cc-naming check wants how the name went in; the record had only via/how (typed=-)
        self.assertEqual(ok["typed"], "over_selection")
        for k in ("apply_ms", "naming_ms", "world_ms", "total_ms", "first_look_ms"):
            self.assertIsInstance(ok[k], int, k)
        self.assertNotIn("first_look_ms", recs[0])   # no world, no first look
        self.assertEqual(set(ok["naming_stages"]), {"page", "popup", "locate", "focus", "type"})
        self.assertTrue(any("Reset Tutorials" in m for m in ok["notes"]), ok["notes"])
        self.assertNotIn("paced", g.applied[0])  # cc_apply's state waits (the mod's default)

    def test_paced_switch_reaches_cc_apply_and_the_world_poll(self):
        sleeps: list[float] = []
        with mock.patch.dict(os.environ, {"BG3AI_CC_PACED": "1"}), \
                mock.patch.object(naming.time, "sleep", sleeps.append):
            newgame.CC_BUDGET_S = 2.5
            g, _ = self.use(FakePage(), world_name=None)
            newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertTrue(g.applied[0]["paced"])
        self.assertIn(2.0, sleeps)              # the old world poll
        self.assertEqual(self._timing()[-1]["pacing"], "fixed")

    def test_world_poll_is_quick_by_default(self):
        sleeps: list[float] = []
        with mock.patch.object(naming.time, "sleep", sleeps.append):
            newgame.CC_BUDGET_S = 0.5
            self.use(FakePage(), world_name=None)
            newgame.create_character(json.dumps({"name": "Ilse"}))
        self.assertIn(newgame.CC_WORLD_POLL_S, sleeps)
        self.assertNotIn(2.0, sleeps)

    def test_only_in_a_playthrough(self):
        saving.PLAYTHROUGH = ""
        self.use(FakePage())
        self.assertIn("only available in an AI playthrough", newgame.create_character(json.dumps({"name": "Ilse"})))


class Saves(Base):
    def setUp(self) -> None:
        super().setUp()
        self.dir = self.tmp / "Story"
        self.dir.mkdir()
        for mod, k, v in ((core, "SAVE_DIR", self.dir), (saving, "SAVE_PREFIX", "Claude-"),
                          (saving, "PLAYTHROUGH", "claude-run-3"), (core, "RUNTIME", self.tmp / "rt"),
                          (saving, "SAVE_GATES", None)):
            p = mock.patch.object(mod, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.loaded: list[str] = []
        for k, v in (("_enable_save_gates", lambda: None), ("_game_process_alive", lambda: True),
                     ("_server_boot", lambda: "b"),
                     ("_load_once", lambda save, *a: (self.loaded.append(save) or JobResult("done", {}), False))):
            p = mock.patch.object(saving, k, v)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(saving.SAVER, "settle", lambda: "")
        p.start()
        self.addCleanup(p.stop)
        self.t = time.time() - 1000

    def save(self, name: str, age: int, saved_age: int | None = None) -> None:
        """A save written at t + age, saved (its meta.lsf SaveTime) at t + saved_age (default: age)."""
        when = self.t + age
        d = make_save(self.dir, name, when, meta_lsf("Claude", self.t + (age if saved_age is None else saved_age)))
        os.utime(d, (when, when))

    def test_latest_skips_test_saves_autosaves_and_other_characters(self):
        self.save("Claude-1__S003-pre-boss", 10)
        self.save("Claude-2__S004-end", 20)                   # this playthrough's newest Sxxx- save
        self.save("Claude-3__LIVETEST-dimension-door", 30)    # a worker's live test
        self.save("Claude-4__AutoSave_7", 40)                 # the game's autosave
        self.save("Claude-5__QuickSave_3", 50)                # nobody recorded it
        self.save("Claude-Two-6__S009-end", 60)               # another character whose name starts the same
        self.save("Tav-7__S010-end", 70)                      # another playthrough
        saving.load_game("latest")
        self.assertEqual(self.loaded, ["Claude-2__S004-end"])
        listed = saving.list_saves()
        self.assertIn("[Claude-2__S004-end]  <- latest", listed)
        self.assertNotIn("Claude-Two", listed)
        self.assertNotIn("Tav-7", listed)
        self.assertIn("LIVETEST", listed)  # listed (loadable by name), just never "latest"

    def test_our_own_quicksave_counts(self):
        self.save("Claude-1__S004-end", 10)
        self.save("Claude-2__QuickSave_3", 20)
        saving._save_log({"save": "quicksave", "ok": True, "folder": "Claude-2__QuickSave_3"})
        saving.load_game("latest")
        self.assertEqual(self.loaded, ["Claude-2__QuickSave_3"])

    def test_named_load_still_takes_any_of_ours(self):
        self.save("Claude-1__S004-end", 10)
        self.save("Claude-3__LIVETEST-x", 30)
        saving.load_game("LIVETEST-x")
        self.assertEqual(self.loaded, ["Claude-3__LIVETEST-x"])
        self.assertIn("not one of this playthrough's saves", saving.load_game("S010-end"))

    def test_a_series_run_never_sees_an_earlier_runs_saves(self):
        # run --runs: every run's character may be "Claude"; BG3AI_SAVES_AFTER (the run's start) keeps run 1's out
        self.save("Claude-1__S004-end", 10)                   # run 1
        with mock.patch.object(saving, "SAVES_AFTER", self.t + 50):
            self.assertIn("no Sxxx- save", saving.load_game("latest"))
            self.assertNotIn("S004-end", saving.list_saves())
            self.save("Claude-2__S001-start", 60)             # run 2's own
            saving.load_game("latest")
        self.assertEqual(self.loaded, ["Claude-2__S001-start"])

    def test_a_restored_copy_of_an_earlier_runs_save_stays_hidden(self):
        # bench B3: Steam's local cloud restores the saves earlier runs moved aside at each launch, mtime = the launch
        self.save("Claude-1__S004-end", 60, saved_age=10)     # run 1's, restored in run 2
        with mock.patch.object(saving, "SAVES_AFTER", self.t + 50):
            self.assertNotIn("S004-end", saving.list_saves())
            self.assertIn("not one of this playthrough's saves", saving.load_game("S004-end"))
            self.assertIn("no Sxxx- save", saving.load_game("latest"))
        self.assertEqual(self.loaded, [])

    def test_latest_is_the_newest_save_time_not_the_newest_folder_mtime(self):
        # app audit 2026-10-27: Steam's local cloud restores an old save at each launch with mtime = the launch; with
        # no SAVES_AFTER (a playthrough) load_game("latest") took that copy over the newest save by folder mtime
        self.save("Claude-1__S004-end", 60, saved_age=10)     # restored at this launch: newest mtime, oldest save
        self.save("Claude-2__S005-end", 30)                   # the playthrough's newest save
        make_save(self.dir, "Claude-3__S006-broken", self.t + 90)  # no readable meta: after every timed save
        saving.load_game("latest")
        self.assertEqual(self.loaded, ["Claude-2__S005-end"])
        listed = saving.list_saves().splitlines()
        self.assertEqual([ln.split("[", 1)[1].split("]", 1)[0] for ln in listed if "[" in ln],
                         ["Claude-2__S005-end", "Claude-1__S004-end", "Claude-3__S006-broken"])
        shown = time.strftime("%m-%d %H:%M", time.localtime(self.t + 10))  # the save's own time, not the mtime
        self.assertTrue(listed[1].startswith(f"{shown}  S004-end"), listed[1])
        self.assertTrue(listed[2].startswith("time unknown  S006-broken"), listed[2])
        with mock.patch.object(saving, "PLAYTHROUGH", ""), mock.patch.object(saving, "SAVE_PREFIX", ""):
            hand = [ln.split("[", 1)[1].split("]", 1)[0] for ln in saving.list_saves().splitlines() if "[" in ln]
        self.assertEqual(hand[:2], ["Claude-2__S005-end", "Claude-1__S004-end"])  # a hand-run server: same order

    def test_saves_in_the_same_second_go_newest_mtime_first(self):
        # PR #21 review: SaveTime has whole seconds, so two saves made in the same second tied on it
        self.save("Claude-1__S004-a", 10, saved_age=50)
        self.save("Claude-2__S004-b", 20, saved_age=50)
        a, b = self.dir / "Claude-1__S004-a", self.dir / "Claude-2__S004-b"
        self.assertEqual(saving._newest_first([a, b]), [b, a])
        self.assertEqual(saving._newest_first([b, a]), [b, a])

    def test_a_scenario_run_lists_only_its_start_save_and_its_own_saves(self):
        # B3 job 10: c1's list_saves showed "S001-all-level3 [Tav-502512612935__S001-all-level3] <- latest", another
        # run's save that Steam restored at the launch, beside the run's own AutoSave_179
        self.save("Claude-1__SCN-grove", 5)                   # the scenario's start save
        self.save("Claude-2__S001-all-level3", 70, saved_age=20)  # an earlier run's, restored at this launch
        self.save("Claude-3__AutoSave_179", 80)               # this run's
        with mock.patch.object(saving, "SAVES_AFTER", self.t + 50), \
                mock.patch.object(saving, "START_SAVE", "Claude-1__SCN-grove"):
            listed = [ln.split("[", 1)[1].split("]", 1)[0] for ln in saving.list_saves().splitlines() if "[" in ln]
        self.assertEqual(listed, ["Claude-3__AutoSave_179", "Claude-1__SCN-grove"])

    def test_another_playthroughs_saves_of_the_same_name_are_hidden(self):
        # claude-run-2's resume: replay-hoh saved S028-lastlight-prep as "Claude" after claude-run-2's S065-end
        self.save("Claude-1__S065-end", 10)
        self.save("Claude-2__S028-lastlight-prep", 20)
        with mock.patch.object(saving, "SAVES_EXCLUDE", frozenset({"Claude-2__S028-lastlight-prep"})):
            self.assertNotIn("S028-lastlight-prep", saving.list_saves())
            self.assertIn("not one of this playthrough's saves", saving.load_game("S028-lastlight-prep"))
            saving.load_game("latest")
        self.assertEqual(self.loaded, ["Claude-1__S065-end"])

    def test_a_scenario_run_keeps_its_start_save(self):
        # run --scenario: the start save predates the run (SAVES_AFTER) but stays loadable by name
        self.save("Claude-1__SCN-grove", 10)
        self.save("Claude-1__S004-end", 20)                   # an earlier run's: still hidden
        with mock.patch.object(saving, "SAVES_AFTER", self.t + 50), \
                mock.patch.object(saving, "START_SAVE", "Claude-1__SCN-grove"):
            self.assertIn("SCN-grove", saving.list_saves())
            self.assertNotIn("S004-end", saving.list_saves())
            saving.load_game("SCN-grove")
        self.assertEqual(self.loaded, ["Claude-1__SCN-grove"])

    def test_prefix_from_the_owner(self):
        self.assertEqual(settings.save_identity({"BG3AI_SAVE_OWNER": "Ilse"}).prefix, "Ilse-")
        self.assertEqual(settings.save_identity({"BG3AI_SAVE_OWNER": "Ilse", "BG3AI_SAVE_PREFIX": "Ilse-4"}).prefix,
                         "Ilse-4")
        self.assertEqual(settings.save_identity({}).prefix, "")
        saving.SAVE_PREFIX = ""
        self.assertIn("isn't known", saving.load_game("latest"))
        self.assertIn("isn't known yet", saving.list_saves())


class Gates(Base):
    def setUp(self) -> None:
        super().setUp()
        self.sent: list[dict] = []
        orig = self.g.rpc
        self.g.rpc = lambda op, args=None, context="server", timeout=12.0: (
            self.sent.append(dict(args)) or {} if op == "ui.config" else orig(op, args, context, timeout))
        p = mock.patch.object(saving, "PLAYTHROUGH", "pt")
        p.start()
        self.addCleanup(p.stop)

    def test_runner_closed_gates_refuse_and_never_open(self):
        with mock.patch.object(saving, "SAVE_GATES", "0"):
            with self.assertRaisesRegex(GameError, "runner closed the gates"):
                saving._enable_save_gates()
        self.assertNotIn(True, [a.get("save_enabled") for a in self.sent])

    def test_runner_opened_or_hand_run_open(self):
        for v in ("1", None):
            self.sent.clear()
            with mock.patch.object(saving, "SAVE_GATES", v):
                saving._enable_save_gates()
            self.assertEqual(self.sent, [{"save_enabled": True, "load_enabled": True}])


if __name__ == "__main__":
    unittest.main()
