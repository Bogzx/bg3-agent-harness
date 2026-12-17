#!/usr/bin/env python3
"""The fake game of test_crash boots like bg3: it answers only once this launch's bg3le log has its stats scan.

CI flake (run 50000649558 attempt 1, 2026-12-17; round-1213 review-192): test_three_load_crashes_stop_the_runner_loudly
refused its first launch with "bg3le logged no stats scan". The fake reported Running as soon as its stub process
existed, but the stub's `sh` writes the scan line a moment later. When the runner's first poll came before that write,
refuse_missing_stats read a log with no scan. Real bg3 logs its scan before the Menu state (LaunchWatch.stats_problem),
so the fake had an ordering the game never has. FAKE_GAME_SCAN_DELAY_S makes the late write certain here.

The crash_after thread of a test that ended early (LaunchGaveUp at its first launch, say) used to fire seconds later,
in a later test, at a runner whose game_proc was None (the AttributeError warning of the same CI run).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)
from bg3harness.runner import env as renv
from test_crash import FakeRunBase


class SlowScan(FakeRunBase):
    def test_a_late_stats_scan_line_is_waited_for(self):
        os.environ["FAKE_GAME_SCAN_DELAY_S"] = "1"  # far past the runner's first polls (MENU_POLL 0.05 s)
        self.addCleanup(os.environ.pop, "FAKE_GAME_SCAN_DELAY_S", None)
        os.environ["FAKE_CLAUDE_FIRST_S"] = "1"
        res = self.r.play_session(20, first=True)
        self.assertEqual(res.reason, "exited")
        self.assertEqual(len(self.claude_runs()), 1)
        self.assertEqual(self.g.loaded(), "Claude-2__S001-before-imps")

    def test_the_fake_counts_only_a_whole_scan_line(self):
        self.r.state["game"] = {"stamp": "20261217-000000"}
        log = renv.RUNTIME / "logs" / "bg3le-20261217-000000.log.0"
        log.parent.mkdir(parents=True)
        self.assertFalse(self.g.scanned())  # no log yet
        log.write_text("[ 1.0] stats: 15754 stats via the rarity run")  # a partial line: not yet
        self.assertFalse(self.g.scanned())
        log.write_text("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n")
        self.assertTrue(self.g.scanned())


class LeftoverFault(FakeRunBase):
    def test_a_scheduled_fault_never_outlives_its_test(self):
        crash = mock.Mock()
        self.g.crash = crash
        t = self.crash_after(0.2)
        self.stop_faults.set()  # what the test's cleanup does
        t.join(5)
        self.assertFalse(t.is_alive())
        crash.assert_not_called()


if __name__ == "__main__":
    import unittest

    unittest.main()
