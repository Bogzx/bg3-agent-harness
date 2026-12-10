"""Offline tests: background saves (saver.py). save_game returns at once, the menus run in a thread while
the next tool call waits for them, the write is confirmed on disk in the background (SAVED / SAVE FAILED on a
later result), and a save the game can't take now is queued for the next moment between tool calls.

Run: cd bridge && uv run python -m unittest discover -s tests
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from test_turn_macros import P1, Base  # (sets BG3AI_RUNTIME before importing server)

from bg3ai import saver  # noqa: E402
from bg3ai.tools import batch, queueing, saving, session  # noqa: E402

# Captured at import (test discovery, before any test runs). Other modules patch the global time.sleep to a
# no-op for speed; if one ever leaks that patch, these timing tests would see menus that take no time at all.
REAL_SLEEP = time.sleep


def real_time(case: unittest.TestCase) -> None:
    if time.sleep is not REAL_SLEEP:
        leaked = time.sleep
        time.sleep = REAL_SLEEP
        case.addCleanup(setattr, time, "sleep", leaked)


def write_save(root: Path, label: str, n: int = 1) -> Path:
    d = root / f"Claude-{n}__{label}"
    d.mkdir(exist_ok=True)
    (d / f"{label}.lsv").write_bytes(b"x" * 100)  # the game's layout: the .lsv is named after the label
    (d / f"{label}.WebP").write_bytes(b"x")
    return d


def wait_until(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Rig:
    """A fake game for the saver: menus take menu_s, then the save folder appears write_s later."""

    def __init__(self, menu_s=0.2, write_s=0.1, menu_ok=True, writes=True):
        self.dir = Path(tempfile.mkdtemp(prefix="bg3ai-saves-"))
        atexit.register(shutil.rmtree, self.dir, True)
        self.menu_s, self.write_s, self.menu_ok, self.writes = menu_s, write_s, menu_ok, writes
        self.can = True
        self.menus: list[str] = []
        self.n = 0

    def run_menu(self, label):
        self.menus.append(label)
        time.sleep(self.menu_s)
        if self.menu_ok and self.writes:
            self.n += 1
            n = self.n
            threading.Timer(self.write_s, lambda: write_save(self.dir, label or "QuickSave_1", n)).start()
        return self.menu_ok, "menus new=10 accept=300 done=600" if self.menu_ok else "save page did not open"

    def can_save(self):
        return (True, "") if self.can else (False, "dialogue on screen")

    def saver(self):
        return saver.Saver(self.run_menu, self.can_save, lambda: self.dir)


class HeldMenus:
    """run_menu for a Saver: the menus stay up until release(), then run as `rig`'s with no delay. Tests check the order
    of what happened (`order`) instead of wall-clock bounds, which a slow runner can break."""

    def __init__(self, rig: Rig):
        self.rig, self.hold, self.order = rig, threading.Event(), []

    def __call__(self, label):
        self.hold.wait(10)
        self.order.append("menus closed")
        self.rig.menu_s = 0
        return self.rig.run_menu(label)

    def release(self) -> None:
        self.hold.set()


class SaverTest(unittest.TestCase):
    def setUp(self):
        real_time(self)
        saved = (saver.DISK_WAIT_S, saver.DEFER_POLL_S, saver.STABLE_S)
        saver.DISK_WAIT_S, saver.DEFER_POLL_S, saver.STABLE_S = 2.0, 0.05, 0.05
        self.addCleanup(lambda: setattr(saver, "DISK_WAIT_S", saved[0]) or setattr(saver, "DEFER_POLL_S", saved[1])
                        or setattr(saver, "STABLE_S", saved[2]))

    def test_returns_at_once_and_the_next_call_waits_for_the_menus(self):
        saver.DISK_WAIT_S = 30.0  # the test writes the save itself, after the next tool ran
        rig = Rig(writes=False)
        menus = HeldMenus(rig)
        self.addCleanup(menus.release)
        s = saver.Saver(menus, rig.can_save, lambda: rig.dir)
        s.enter()  # inside the save_game tool
        out = s.save("S010-pre-kagha")
        menus.order.append("save returned")  # the menus are still up
        self.assertIn("saving 'S010-pre-kagha' in the background", out)
        s.leave()
        ran, busy = threading.Event(), []

        def next_tool():  # the agent's next tool
            s.enter(timeout=30)  # longer than ran.wait(10): a give-up after the timeout can't pass for the menus closing
            busy.append(s.ui_busy)
            menus.order.append("next tool ran")
            s.leave()
            ran.set()

        threading.Thread(target=next_tool, daemon=True).start()
        self.assertFalse(ran.wait(1.0))  # it waits for the menus (up to UI_WAIT_S)
        menus.release()
        self.assertTrue(ran.wait(10))
        self.assertEqual(menus.order, ["save returned", "menus closed", "next tool ran"])
        self.assertEqual(busy, [False])  # the menus had closed: not a give-up after UI_WAIT_S
        self.assertIsNotNone(s.pending)  # but it didn't wait for the write: nothing is on disk yet
        write_save(rig.dir, "S010-pre-kagha")
        self.assertTrue(wait_until(lambda: s.pending is None))
        self.assertIn("SAVED 'S010-pre-kagha'", s.take_notes())
        self.assertEqual(s.take_notes(), "")  # shown once

    def test_tools_after_the_menus_dont_wait_for_the_write(self):
        saver.DISK_WAIT_S = 30.0  # the test writes the save itself
        rig = Rig(menu_s=0, writes=False)
        s = rig.saver()
        s.save("x")
        with s.cv:  # the menus are done, the write isn't (nothing is on disk until the test writes it)
            self.assertTrue(s.cv.wait_for(lambda: not s.ui_busy, timeout=10))
        entered = threading.Event()
        threading.Thread(target=lambda: (s.enter(timeout=30), entered.set(), s.leave()), daemon=True).start()
        self.assertTrue(entered.wait(10))  # so a tool runs while nothing is on disk yet (no give-up: timeout 30)
        self.assertTrue(wait_until(lambda: "writing" in (s.status() or "")))
        write_save(rig.dir, "x")
        self.assertTrue(wait_until(lambda: s.pending is None))
        self.assertIn("SAVED 'x'", s.take_notes())

    def test_queued_until_the_game_can_save_and_no_tool_runs(self):
        rig = Rig(menu_s=0.05)
        rig.can = False
        s = rig.saver()
        out = s.save("S010-end")
        self.assertIn("queued 'S010-end'", out)
        self.assertIn("dialogue on screen", out)
        self.assertFalse(s.ui_busy)  # nothing on screen: tools run freely
        entered = threading.Event()
        threading.Thread(target=lambda: (s.enter(timeout=30), entered.set()), daemon=True).start()
        self.assertTrue(entered.wait(10))  # at once, not after a give-up (timeout 30)
        rig.can = True
        time.sleep(0.2)
        self.assertEqual(rig.menus, [])   # a tool is running: the save waits for the gap
        s.leave()
        self.assertTrue(wait_until(lambda: rig.menus == ["S010-end"]))
        self.assertTrue(wait_until(lambda: s.pending is None))
        self.assertIn("SAVED 'S010-end'", s.take_notes())

    def test_menu_failure_is_reported_and_frees_the_screen(self):
        rig = Rig(menu_ok=False)
        s = rig.saver()
        s.save("x")
        self.assertTrue(wait_until(lambda: s.pending is None))
        self.assertFalse(s.ui_busy)
        self.assertIn("SAVE FAILED 'x': save page did not open", s.take_notes())

    def test_a_conversation_during_the_menus_queues_it_once_more(self):
        # S067 #77: Orin died, the Emperor's conversation took the screen at the menus' accept step: SAVE FAILED
        rig = Rig(menu_s=0.05)
        real = rig.run_menu
        tries = []

        def run_menu(label):
            tries.append(label)
            if len(tries) == 1:
                rig.can = False                  # the conversation opens mid-menu
                return False, "in-game RETURN did not advance 'accept'"
            return real(label)
        s = saver.Saver(run_menu, rig.can_save, lambda: rig.dir)
        s.save("S067-orin-dead")
        self.assertTrue(wait_until(lambda: s.pending is not None and s.pending["phase"] == "queued"))
        self.assertIn("the save menus were interrupted (dialogue on screen); queued", s.take_notes())
        self.assertEqual(tries, ["S067-orin-dead"])
        rig.can = True                           # the conversation ended
        self.assertTrue(wait_until(lambda: s.pending is None))
        self.assertEqual(tries, ["S067-orin-dead"] * 2)
        self.assertIn("SAVED 'S067-orin-dead'", s.take_notes())

    def test_a_second_menu_failure_is_reported(self):
        rig = Rig(menu_ok=False)

        def run_menu(label):
            rig.can = False
            return False, "save page did not open"
        s = saver.Saver(run_menu, rig.can_save, lambda: rig.dir)
        s.save("x")
        self.assertTrue(wait_until(lambda: s.pending is not None and s.pending["phase"] == "queued"))
        rig.can = True
        self.assertTrue(wait_until(lambda: s.pending is None))
        self.assertIn("SAVE FAILED 'x': save page did not open", s.take_notes())

    def test_no_folder_on_disk_is_a_failure(self):
        saver.DISK_WAIT_S = 0.3
        rig = Rig(writes=False, menu_s=0.01)
        s = rig.saver()
        s.save("x")
        self.assertTrue(wait_until(lambda: s.pending is None))
        note = s.take_notes()
        self.assertIn("SAVE FAILED 'x': no save folder appeared", note)
        self.assertIn("On disk: no folder *__x in", note)

    def test_s017_folder_lsv_layout_counts_and_a_miss_says_what_is_there(self):
        # S017: 'Claude-25101260926__S017-pre-dror/S017-pre-dror.lsv' was on disk but the check looked for
        # '<folder>.lsv' and reported 4/4 saves lost
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        t = time.time()
        d = root / "Claude-25101260926__S017-pre-dror"
        d.mkdir()
        (d / "S017-pre-dror.lsv").write_bytes(b"x" * 100)
        (d / "S017-pre-dror.WebP").write_bytes(b"x")
        self.assertEqual(saver.written_save(root, "S017-pre-dror", t), d)
        seen = saver.on_disk(root, "S017-pre-dror", t + 50)
        self.assertIn("Claude-25101260926__S017-pre-dror: [S017-pre-dror.WebP 1B -50s, S017-pre-dror.lsv 100B -50s]", seen)
        self.assertIn("save dir missing", saver.on_disk(root / "nope", "x", t))

    def test_stray_save_under_the_default_name(self):
        # S052 05:21: 'S052-lab-fight2' was written as '…__Steel Watch Foundry - Lab Level - 16h 14m'
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        t = time.time()
        old = root / "Claude-1__S052-lab-fight"
        old.mkdir()
        (old / "S052-lab-fight.lsv").write_bytes(b"x")
        os.utime(old / "S052-lab-fight.lsv", (t - 100, t - 100))
        q = root / "Claude-2__QuickSave_1"
        q.mkdir()
        (q / "QuickSave_1.lsv").write_bytes(b"x")
        self.assertIsNone(saver.stray_save(root, "S052-lab-fight2", t))   # older saves and quicksaves don't count
        d = root / "Claude-21111262918__Steel Watch Foundry - Lab Level - 16h 14m"
        d.mkdir()
        (d / "Steel Watch Foundry - Lab Level - 16h 14m.lsv").write_bytes(b"x" * 10)
        self.assertEqual(saver.stray_save(root, "S052-lab-fight2", t), d)
        self.assertIsNone(saver.stray_save(root, "", t))

    def test_overwrite_of_an_existing_save_is_named(self):
        # audit UI-6: with a save row selected the game wrote over that save; this was reported as a good save
        # "under another name"
        saver.DISK_WAIT_S = 0.4
        rig = Rig(writes=False, menu_s=0.01)
        old = rig.dir / "Claude-7__S010-pre-kagha"
        old.mkdir()
        (old / "S010-pre-kagha.lsv").write_bytes(b"x")
        os.utime(old / "S010-pre-kagha.lsv", (time.time() - 500, time.time() - 500))

        def overwrite(label):
            rig.menus.append(label)
            (old / "S010-pre-kagha.lsv").write_bytes(b"y" * 50)  # the game rewrites the selected save's folder
            return True, "menus new=10 accept=300 done=600"
        rig.run_menu = overwrite
        logged = []
        s = saver.Saver(rig.run_menu, rig.can_save, lambda: rig.dir, logged.append)
        s.save("S100-new")
        self.assertTrue(wait_until(lambda: s.pending is None, 5))
        note = s.take_notes()
        self.assertIn("OVERWROTE AN EXISTING SAVE", note)
        self.assertIn("'S010-pre-kagha'", note)
        self.assertNotIn("good save", note)
        self.assertTrue(any(r.get("overwrote") == old.name for r in logged), logged)

    def test_one_save_at_a_time(self):
        rig = Rig(menu_s=0.3)
        s = rig.saver()
        s.save("a")
        self.assertIn("already being saved", s.save("a"))
        self.assertIn("is still being saved (menu); another save is refused until it says SAVED", s.save("b"))  # D630
        self.assertTrue(wait_until(lambda: s.pending is None))

    def test_settle_drops_a_queued_save(self):
        rig = Rig()
        rig.can = False
        s = rig.saver()
        s.save("x")
        s.enter()  # load_game runs inside a tool
        note = s.settle(timeout=10)
        s.leave()
        assert s.thread is not None
        self.assertFalse(s.thread.is_alive())  # the dropped save's thread ended: settle didn't wait out its timeout
        self.assertIn("dropped", note)
        self.assertIsNone(s.pending)
        self.assertEqual(rig.menus, [])

    def test_sync_save_waits_for_the_disk(self):
        rig = Rig(menu_s=0.05, write_s=0.1)
        s = rig.saver()
        out = s.save("S010-end", sync=True)
        self.assertIn("SAVED 'S010-end'", out)
        self.assertIsNone(s.pending)

    def test_written_save_matches_label_quicksave_and_time(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        old = write_save(root, "S009-end", 1)
        os.utime(old / "S009-end.lsv", (time.time() - 100, time.time() - 100))
        t = time.time()
        self.assertIsNone(saver.written_save(root, "S009-end", t))  # the old one doesn't count
        new = write_save(root, "S009-end", 2)
        self.assertEqual(saver.written_save(root, "S009-end", t), new)
        self.assertIsNone(saver.written_save(root, "end", t))
        q = write_save(root, "QuickSave_3", 3)
        self.assertEqual(saver.written_save(root, "", t), q)


class ServerSave(Base):
    def setUp(self):
        super().setUp()
        real_time(self)
        self.rig = Rig(menu_s=0.2)
        saved = (saving.SAVER, saving._enable_save_gates, saver.STABLE_S)
        saving.SAVER = self.rig.saver()
        saving._enable_save_gates = lambda: None
        saver.STABLE_S = 0.05
        self.addCleanup(self._undo, saved)

    def _undo(self, saved):
        saving.SAVER.settle(3)
        saving.SAVER, saving._enable_save_gates, saver.STABLE_S = saved

    def test_save_game_returns_at_once_and_a_later_result_says_saved(self):
        menus = HeldMenus(self.rig)
        self.addCleanup(menus.release)
        saving.SAVER = saver.Saver(menus, self.rig.can_save, lambda: self.rig.dir)
        out = saving.save_game("S010-pre.kagha!")
        menus.order.append("save_game returned")  # the menus are still up
        self.assertIn("saving 'S010-prekagha' in the background", out)  # the mod's name filter, no dots
        gate = unittest.mock.patch.object(saving.SAVER, "enter", wraps=saving.SAVER.enter)
        with gate as entered:
            session.session_clock()  # ungated: doesn't wait for the menus
        self.assertEqual(entered.call_count, 0)
        menus.release()
        self.assertTrue(wait_until(lambda: saving.SAVER.pending is None))
        self.assertEqual(menus.order, ["save_game returned", "menus closed"])
        later = batch.wait_for("idle", timeout_s=0.1)
        self.assertIn("SAVED 'S010-prekagha'", later)

    def test_an_empty_label_is_named_after_the_session(self):
        # S070 21:14:32: save_game(label="") made a quicksave where a named save was meant
        with unittest.mock.patch.dict(os.environ, {"BG3AI_SESSION": "S070"}):
            out = saving.save_game("")
        self.assertRegex(out, r"saving 'S070-\d{4}' in the background")
        saving.SAVER.settle(3)
        with unittest.mock.patch.dict(os.environ, {"BG3AI_SESSION": ""}):
            out = saving.save_game("  ")
        self.assertIn("save_game: REFUSED — no label", out)
        out = saving.save_game("QuickSave")
        self.assertIn("saving 'quicksave' in the background", out)

    def test_a17_a_save_during_a_walk_waits_for_it(self):
        """S078: save_game during a queued travel_to failed at the menus ("in-game RETURN did not advance 'new'");
        the retry standing still worked. The save is queued while a queue or async job runs, says so, and runs once
        the walk is over."""
        class Q:
            walking = True

            def busy(self, who=None):
                return self.walking

            def status(self):
                return [{"who": P1, "running": "travel_to o1", "waiting": []}] if self.walking else []
        q = Q()
        saved = (queueing._queues, queueing._running_jobs, saver.DEFER_POLL_S)
        queueing._queues, queueing._running_jobs, saver.DEFER_POLL_S = (lambda: q), list, 0.05
        self.addCleanup(lambda: (setattr(queueing, "_queues", saved[0]), setattr(queueing, "_running_jobs", saved[1]),
                                 setattr(saver, "DEFER_POLL_S", saved[2])))
        ok, why = saving._can_save()
        self.assertFalse(ok)
        self.assertIn("a walk/action is running (queue e4 Claude: travel_to o1)", why)
        rig = self.rig
        saving.SAVER = saver.Saver(rig.run_menu, saving._can_save, lambda: rig.dir)
        out = saving.save_game("S078-start")
        self.assertIn("queued 'S078-start': the game can't save right now (a walk/action is running", out)
        time.sleep(0.3)
        self.assertEqual(rig.menus, [])            # no menus while it walks
        q.walking = False
        real = self.g.try_rpc
        self.g.try_rpc = lambda op, *a, **kw: {"can": True} if op == "ui.menu" else real(op, *a, **kw)
        self.assertTrue(wait_until(lambda: rig.menus == ["S078-start"]), self.g.calls[-5:])

    def requeue_behind_a_conversation(self, note_before_result: bool) -> tuple[str, str]:
        """S096 11:36:2x: the save's menus failed ("in-game RETURN did not advance 'new'") as the Emperor's
        conversation started; its window wasn't up yet, so ui.state read "game" and the save was dropped (SAVE
        FAILED). The server's dialogue flag counts: the save is queued once more and saves after the talk.
        The requeue note goes to the first result that reads the notes: save_game's own when the saver thread gets
        there before save_game's result is finished (note_before_result), else the next one. Both orders are forced:
        #64 CI read the notes after save_game's result had taken them. Returns (save_game's result, the notes
        read at the requeue)."""
        rig = self.rig
        real_menu, real_rpc = rig.run_menu, self.g.try_rpc
        tries: list[str] = []
        menu_go = threading.Event()   # the first menu run starts once the test lets it
        self.addCleanup(menu_go.set)

        def run_menu(label):
            tries.append(label)
            if len(tries) == 1:
                menu_go.wait(30)
                self.g.watch["dialogue"] = True   # dialogue_started; the UI still reads "game"
                return False, "in-game RETURN did not advance 'new'"
            return real_menu(label)
        self.g.try_rpc = lambda op, *a, **kw: {"can": True} if op == "ui.menu" else real_rpc(op, *a, **kw)
        saved = saver.DEFER_POLL_S
        saver.DEFER_POLL_S = 0.01
        self.addCleanup(setattr, saver, "DEFER_POLL_S", saved)
        # The saver thread stops at its requeue log line until the test has read the state: a reader there (#57 CI:
        # phase "queued" read before the note was added) sees the phase and the note together.
        at_log, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def log(rec):
            if rec.get("requeued"):
                at_log.set()
                go.wait(30)
        saving.SAVER = saver.Saver(run_menu, saving._can_save, lambda: rig.dir, log=log)
        real_save = saving.SAVER.save

        def save(label, sync=False):
            line = real_save(label, sync)   # the saver thread is started
            if note_before_result:
                menu_go.set()
                self.assertTrue(at_log.wait(30))   # it requeued before save_game's result reads the notes
            return line
        saving.SAVER.save = save
        out = saving.save_game("S096-victory")
        menu_go.set()
        self.assertTrue(at_log.wait(30))
        self.assertEqual(saving.SAVER.pending["phase"], "queued")
        notes = saving.SAVER.take_notes()
        go.set()
        self.g.watch["dialogue"] = False          # the conversation ended
        saving.SAVER.thread.join(30)
        self.assertFalse(saving.SAVER.thread.is_alive())
        self.assertIsNone(saving.SAVER.pending)
        self.assertEqual(tries, ["S096-victory"] * 2)
        self.assertIn("SAVED 'S096-victory'", saving.SAVER.take_notes())
        return out, notes

    def test_a_conversation_starting_behind_a_failed_save_queues_it_once_more(self):
        out, notes = self.requeue_behind_a_conversation(note_before_result=False)
        self.assertIn("saving 'S096-victory' in the background", out)
        self.assertIn("the save menus were interrupted (a conversation is running or starting); queued", notes)

    def test_a_requeue_before_save_games_result_is_in_that_result(self):
        out, notes = self.requeue_behind_a_conversation(note_before_result=True)
        self.assertIn("the save menus were interrupted (a conversation is running or starting); queued", out)
        self.assertEqual(notes, "")   # shown once

    def test_a_gated_tool_waits_for_the_menus(self):
        # Order, not wall time: the menus stay up until the test lets them close, so the gated tool can only return
        # after them (a wall-clock bound raced the saver thread's start on the Windows runner: 0.07 s measured).
        rig, hold, order = self.rig, threading.Event(), []

        def held_menu(label):
            hold.wait(5)
            order.append("menus closed")
            rig.menu_s = 0
            return rig.run_menu(label)

        saving.SAVER = saver.Saver(held_menu, rig.can_save, lambda: rig.dir)
        saving.save_game("x")
        returned = threading.Event()

        def tool():
            batch.wait_for("idle", timeout_s=0.1)
            order.append("tool returned")
            returned.set()

        t = threading.Thread(target=tool, daemon=True)
        t.start()
        self.assertFalse(returned.wait(1.0))  # held at the gate while the menus are up (it waits up to UI_WAIT_S)
        hold.set()
        t.join(10)
        self.assertEqual(order, ["menus closed", "tool returned"])
        self.assertEqual(rig.menus, ["x"])


class SaveMenusNoShim(unittest.TestCase):
    def test_no_input_shim_says_why_with_no_call(self):
        # REVIEW-17b G2 / REVIEW-18b NOTE 1: the fact only (what the shim was needed for), no other route to take
        from bg3ai.game import JobResult
        from bg3ai.tools import core, world_tools

        game = unittest.mock.Mock()
        with unittest.mock.patch.object(core, "game", game), unittest.mock.patch.object(world_tools, "_inp", lambda: None):
            game.run_job.return_value = JobResult("done", {"needs_text": True})
            ok, detail = saving._save_menus("S001-start")
            self.assertFalse(ok)
            self.assertEqual(detail, "the save menus need the input shim to type the save's name")
            game.run_job.return_value = JobResult("failed", {"needs_key": "RETURN"}, "the key didn't land")
            ok, detail = saving._save_menus("S001-start")
            self.assertFalse(ok)
            self.assertEqual(detail, "the save menus need the input shim to press RETURN (the key didn't land)")


if __name__ == "__main__":
    unittest.main()

