#!/usr/bin/env python3
"""LaunchWatch's crash signs, read from fakes (no real processes or ports). Moved from test_crash.py, which is at the
1000-line cap."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)
from bg3harness.game import io as G  # noqa: N812
from bg3harness.runner import game_side as rgame
from test_crash import home


class Watch(unittest.TestCase):
    """LaunchWatch: each crash sign, read from fakes (no real processes or ports)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bg3ai-watch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved = {n: getattr(home(n), n) for n in ("pids_of_game", "crash_reporter_pids", "port_open")}
        self.pids, self.reporters, self.port = [], [], False
        G.pids_of_game = lambda: list(self.pids)
        G.crash_reporter_pids = lambda: list(self.reporters)
        G.port_open = lambda *a, **k: self.port
        self.w = rgame.LaunchWatch("20261010-020143", self.tmp, started=100.0)

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(home(n), n, v)

    def test_crash_line_in_this_launchs_bg3le_log(self):
        main = self.tmp / "bg3le-20261010-020143.log.379707"
        (self.tmp / "bg3le-20261009-222233.log.124451").write_text("[ 1.0] crash: signal 11 (an older launch)\n")
        main.write_text("[ 1.0] bg3le loaded\n[ 2.0] Lua debugger listening\n[ 3.0] cra")  # partial last line
        self.assertIsNone(self.w.check(now=101))
        with open(main, "a") as f:
            f.write("sh: signal 11 at (nil) on tid 379801\n[ 3.0] crash:   pc bg3+0x55cf2e6\n")
        self.assertEqual(self.w.check(now=102), "bg3le logged crash: signal 11 at (nil) on tid 379801")

    def test_crash_reporter_log_and_process(self):
        (self.tmp / "bg3le-20261010-020143.log.383698").write_text(
            "[ 1.0] bg3le loaded\n[ 1.0] host is LinuxCrashReporter, not bg3 -- bg3le stays inactive\n"
        )
        self.assertIn("LinuxCrashReporter started", self.w.check(now=101) or "")
        w = rgame.LaunchWatch("other", self.tmp, started=100.0)
        self.reporters = [4242]
        self.assertEqual(w.check(now=101), "LinuxCrashReporter is running (pid 4242)")

    def test_bg3_gone_after_it_was_up(self):
        self.assertIsNone(self.w.check(now=101))  # not up yet: still launching
        self.pids, self.port = [7], True
        self.assertIsNone(self.w.check(now=105))
        self.pids = []
        self.assertEqual(self.w.check(now=110), "the bg3 process is gone")

    def test_port_refused_too_long_with_bg3_up(self):
        self.pids = [7]
        self.assertIsNone(self.w.check(now=110))
        self.assertIsNone(self.w.check(now=169))
        self.assertIn("refused for 61 s", self.w.check(now=171) or "")
        w = rgame.LaunchWatch("x", self.tmp, started=100.0)  # open, then closed: counted from the last open
        self.port = True
        self.assertIsNone(w.check(now=110))
        self.port = False
        self.assertIsNone(w.check(now=169))
        self.assertIn("refused for 61 s", w.check(now=171) or "")


if __name__ == "__main__":
    unittest.main()
