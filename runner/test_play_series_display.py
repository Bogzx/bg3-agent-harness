#!/usr/bin/env python3
"""runner/play.py run --plan and the game's display env: X/Wayland on Linux, none on Windows (split from
test_play_series.py, whose SeriesRuns fixture these tests share). Never launches claude or the game.

    python3 runner/test_play_series_display.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_play_series as series  # its imports set up the test env before play


class PlanDisplayEnv(unittest.TestCase):
    setUp = series.SeriesRuns.setUp
    _plan = series.SeriesRuns._plan

    @unittest.skipIf(sys.platform == "win32", "the X/Wayland display env is Linux-only")
    def test_plan_fills_the_display_env_from_xwayland(self):
        # a multiplexer pane has no DISPLAY/XAUTHORITY: the runner finds them itself (no exports in the start command)
        out = self._plan(
            "--playthrough",
            "np",
            unset=("DISPLAY", "XAUTHORITY"),
            xwayland="9 /usr/bin/Xwayland :1 -rootless -auth /run/user/1000/xauth_Ab -listenfd 4\n",
        )
        self.assertIn("display:        DISPLAY=:1 XAUTHORITY=/run/user/1000/xauth_Ab", out)
        self.assertNotIn("NO XAUTHORITY", out)
        with tempfile.TemporaryDirectory() as home:  # no ~/.Xauthority either
            out = self._plan("--playthrough", "np", unset=("DISPLAY", "XAUTHORITY"), xwayland="", env={"HOME": home})
        self.assertIn("display:        DISPLAY=:1 XAUTHORITY=unset", out)
        self.assertIn("NO XAUTHORITY", out)
        self.assertIn("THE RUNNER WOULD REFUSE TO LAUNCH: ", out)  # no X socket :1, or no auth file
        with tempfile.NamedTemporaryFile() as x:
            out = self._plan(
                "--playthrough",
                "np",
                env={"DISPLAY": ":7", "XAUTHORITY": x.name},
                xwayland="9 /usr/bin/Xwayland :1 -auth /run/user/1000/xauth_Ab\n",
            )
        self.assertIn(f"display:        DISPLAY=:7 XAUTHORITY={x.name}", out)  # inherited values win
        # naut3: an exported value from before Xwayland restarted (the file is gone) is replaced
        out = self._plan(
            "--playthrough",
            "np",
            env={"DISPLAY": ":7", "XAUTHORITY": "/run/user/1000/xauth_old"},
            xwayland="9 /usr/bin/Xwayland :1 -auth /run/user/1000/xauth_Ab\n",
        )
        self.assertIn("display:        DISPLAY=:7 XAUTHORITY=/run/user/1000/xauth_Ab", out)
        out = self._plan(
            "--playthrough", "np", env={"DISPLAY": ":7", "XAUTHORITY": "/run/user/1000/xauth_old"}, xwayland=""
        )
        self.assertIn("XAUTHORITY=unset", out)
        self.assertIn("NO XAUTHORITY", out)

    def test_plan_on_windows_reads_no_display_env(self):
        # os.getuid in display_env.fill crashed `play.py run` on Windows, where the game needs no X/Wayland env
        from unittest import mock

        with (
            mock.patch.object(series.lcli.hostos, "WINDOWS", True),
            mock.patch.object(
                series.lcli.display_env, "fill", side_effect=AssertionError("display_env.fill on Windows")
            ),
        ):
            out = self._plan("--playthrough", "np")
        self.assertNotIn("display:", out)
        self.assertNotIn("bg3le:", out)


if __name__ == "__main__":
    unittest.main()
