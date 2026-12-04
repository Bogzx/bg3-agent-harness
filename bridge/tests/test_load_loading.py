"""load_game right after a launch, with the loading screen still up (live window #1, 2026-10-16 18:34: "could not
open the load page: no command 'OpenLoadGameDialog' on ls.LoadingScreen"). The mod's load job now waits for the
loading screen without pressing anything and fails with loading=true when it stays up; the bridge runs the job once
more then (nothing was pressed or loaded)."""

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import test_se_tools as T
from bg3ai import hostos
from bg3ai.game import JobResult
from bg3ai.tools import core, saving

STUCK = JobResult(status="failed", result={"stage": "open", "loading": True,
                                           "error": "a loading screen stayed up 25 s: the load page can't open"})


class LoadDuringLoadingScreen(unittest.TestCase):
    run_load = T.LoadVerified.run_load   # its fake game; run_job is swapped for the results below
    g: Any                               # set by run_load

    def _run(self, jobs, states, screens=("game",), escape_to=None, escapes=None):
        jobs = list(jobs)
        real_init = T.Fake.__init__
        closes = escapes or ({"save_load": escape_to} if escape_to is not None else {})  # screen -> after an ESCAPE

        def init(g, *a, **kw):
            real_init(g, *a, **kw)
            if closes:
                rpc = g.rpc

                def rpc2(op, args=None, context="server", timeout=12.0):
                    if op == "ui.key" and (args or {}).get("key") == "ESCAPE" and g.screens[-1] in closes:
                        g.keys.append("ESCAPE")
                        g.screens = [closes[g.screens[-1]]]
                        return {}
                    return rpc(op, args, context, timeout)
                g.rpc = g.try_rpc = rpc2

            def run_job(op, args, context="server", wait_s=25.0, **kw2):
                g.presses = getattr(g, "presses", 0) + 1
                return jobs.pop(0) if jobs else JobResult(status="done", result={"pressed": "Load"})
            g.run_job = run_job
        with mock.patch.object(T.Fake, "__init__", init):
            return self.run_load(["a", "b"], list(screens), states)

    def test_loading_screen_then_loaded(self):
        # 1st job: the loading screen stayed up 25 s (no press); 2nd job: pressed, the load happens
        out = self._run([STUCK, JobResult(status="done", result={"pressed": "Load"})], states=["Running", "LoadSession"])
        self.assertIn("load_game: done", out)
        self.assertEqual(self.g.presses, 2)
        self.assertEqual(self.g.keys, [])        # nothing to close: no page was opened

    def test_loading_screen_never_goes(self):
        out = self._run([STUCK, STUCK], states=["Running"])
        self.assertIn("loading screen stayed up", out)
        self.assertEqual(self.g.presses, 1 + saving.LOAD_RETRIES)

    def test_other_failures_are_final(self):
        bad = JobResult(status="failed", result={"stage": "select"}, error="no playthrough named 'Claude' on the load page")
        out = self._run([bad], states=["Running"])
        self.assertIn("no playthrough", out)
        self.assertEqual(self.g.presses, 1)
        self.assertEqual(self.g.keys, [])        # no page up: nothing pressed

    def test_a_final_failure_closes_the_load_page(self):
        # live 2026-12-04 01:37 (Windows): load_game failed "the info pane did not show the selected save" and the
        # Load page stayed open over the game; only the retry path closed it. Same code on Linux.
        bad = JobResult(status="failed", result={"stage": "verify"},
                        error="the info pane did not show the selected save 'LIVETEST-se'")
        out = self._run([bad], states=["Running"], screens=["save_load"], escape_to="game")
        self.assertIn("info pane did not show", out)
        self.assertEqual(self.g.presses, 1)
        self.assertEqual(self.g.keys, ["ESCAPE"])

    def test_a_job_still_running_keeps_its_load_page(self):
        # REVIEW-mod S7: the mod's job still selecting after 40 s (a long Load page) comes back still_running; an
        # ESCAPE then closes the page under the running job, which fails "the load page closed" while the tool says
        # it is still running. Only a failed load closes the page.
        busy = JobResult(status="still_running", result={"job": 7})
        out = self._run([busy], states=["Running"], screens=["save_load"], escape_to="game")
        self.assertEqual(self.g.presses, 1)
        self.assertEqual(self.g.keys, [], out)

    def test_a_job_that_ended_timeout_closes_its_load_page(self):
        # REVIEW-integrator part 4 should-fix 1: the mod's load job has its own 30 s deadline (A.LOAD_JOB_MS), shorter
        # than the bridge's 40 s wait, so a stalled select comes back finished as "timeout" (or "interrupted"): no job
        # works the page any more, so it is closed.
        for status in ("timeout", "interrupted"):
            with self.subTest(status=status):
                ended = JobResult(status=status, result={"stage": "select"}, error="job timed out")
                self._run([ended], states=["Running"], screens=["save_load"], escape_to="game")
                self.assertEqual(self.g.keys, ["ESCAPE"])

    def test_linux_a_load_that_ends_without_loading_closes_the_load_page_and_the_menu(self):
        # Q5-05, the one load_game change Linux sees (shared bridge code): failed, timeout or interrupted all leave the
        # game view, the Load page and the game menu under it closed by one ESCAPE each, and the tool says it failed
        for status in ("failed", "timeout", "interrupted"):
            with self.subTest(status=status), mock.patch.object(hostos, "WINDOWS", False):
                ended = JobResult(status=status, result={"stage": "select"}, error=f"the load ended {status}")
                out = self._run([ended], states=["Running"], screens=["save_load"],
                                escapes={"save_load": "game_menu", "game_menu": "game"})
                self.assertEqual(self.g.keys, ["ESCAPE", "ESCAPE"], out)
                self.assertEqual(self.g.screens, ["game"])
                self.assertIn(f"the load ended {status}", out)
                self.assertNotIn("load_game: done", out)

    def test_a_final_failure_at_the_main_menu_closes_only_the_load_page(self):
        bad = JobResult(status="failed", result={"stage": "select"},
                        error="no save titled 'LIVETEST-se' in the load page's list (12 saves)")
        out = self._run([bad], states=["Menu"], screens=["save_load"], escape_to="main_menu")
        self.assertIn("no save titled", out)
        self.assertEqual(self.g.keys, ["ESCAPE"])   # no second ESCAPE on the main menu


class LoadOfASaveNotOnThePage(unittest.TestCase):
    def test_a_save_gone_from_the_save_dir_is_refused_without_a_press(self):
        # load_args gives no row and no date for a folder that isn't there (deleted since list_saves: the autosave
        # rotation); the mod would then load the playthrough's row 1 without its date check, maybe another save
        class Game:
            def __init__(self):
                self.jobs = []

            def run_job(self, op, args, **kw):
                self.jobs.append(args)
                return JobResult(status="done", result={"loading": True})

        g = Game()
        with tempfile.TemporaryDirectory() as td, mock.patch.object(core, "SAVE_DIR", Path(td)), \
                mock.patch.object(core, "game", g):
            r, retry = saving._load_once("Claude-1__AutoSave_3", None, None)
        self.assertEqual((r.status, r.error, retry), ("failed", "Claude-1__AutoSave_3: not on the Load page (gone or unknown)", False))
        self.assertEqual(g.jobs, [])

    def test_a_save_with_an_identical_copy_is_refused_without_a_press(self):
        # live 2026-12-04 02:03 (Windows): with a copy of the save in another folder the game exited during the load
        from test_saves import at, make_save, meta_lsf

        class Game:
            def __init__(self):
                self.jobs = []

            def run_job(self, op, args, **kw):
                self.jobs.append(args)
                return JobResult(status="failed", error="stub: pressed")   # ends right after the press

        def load(windows: bool):
            g = Game()
            with tempfile.TemporaryDirectory() as td, mock.patch.object(core, "SAVE_DIR", Path(td)), \
                    mock.patch.object(core, "game", g), mock.patch.object(saving.hostos, "WINDOWS", windows):
                m = meta_lsf("Claude", at(2026, 12, 4, 1, 7), "sess-1")
                make_save(Path(td), "Claude-7__AutoSave_0", at(2026, 12, 4, 1, 7), m)
                make_save(Path(td), "Claude-7__AutoSave_0dup", at(2026, 12, 4, 2, 2), m)
                r, retry = saving._load_once("Claude-7__AutoSave_0", None, None)
            return g, r, retry

        g, r, retry = load(windows=True)    # bg3se: refused before any press
        self.assertEqual((r.status, retry, g.jobs), ("failed", False, []))
        self.assertIn("identical copy", str(r.error))
        self.assertIn("Claude-7__AutoSave_0dup", str(r.error))
        self.assertNotIn("2026", str(r.error))   # agent-facing: no evidence dates (they live in the comments)
        g, r, retry = load(windows=False)   # bg3le: loads as before (the PROBE- copies loaded there)
        self.assertEqual(len(g.jobs), 1)
        self.assertNotIn("copies", g.jobs[0])
        self.assertEqual(r.error, "stub: pressed")

    def test_a_same_meta_save_with_other_bytes_loads_on_windows(self):
        # W003 (2026-12-03 23:46) loaded a start save from the menu with same-meta LSLib copies beside it and won;
        # the refusal is for byte-identical copies only (the game exited with one, 2026-12-04 02:11).
        from bg3ai import lspk
        from test_saves import at, make_save, meta_lsf

        class Game:
            def __init__(self):
                self.jobs = []

            def run_job(self, op, args, **kw):
                self.jobs.append(args)
                return JobResult(status="failed", error="stub: pressed")

        g = Game()
        with tempfile.TemporaryDirectory() as td, mock.patch.object(core, "SAVE_DIR", Path(td)), \
                mock.patch.object(core, "game", g), mock.patch.object(saving.hostos, "WINDOWS", True):
            m = meta_lsf("Tav", at(2026, 12, 3, 19, 44), "sess-1")
            make_save(Path(td), "Tav-1__SCN-grove", at(2026, 12, 3, 19, 44), m)
            lsv = make_save(Path(td), "Tav-1__SCNM-grove", at(2026, 12, 3, 20, 33), m) / "SCNM-grove.lsv"
            lsv.write_bytes(lspk.build([("StorySave.bin", b"\1" * 4096, "none"), ("meta.lsf", m, "none")]))
            r, _retry = saving._load_once("Tav-1__SCN-grove", None, None)
        self.assertEqual(len(g.jobs), 1)            # pressed: not refused
        self.assertNotIn("copies", g.jobs[0])
        self.assertEqual(r.error, "stub: pressed")


if __name__ == "__main__":
    unittest.main()
