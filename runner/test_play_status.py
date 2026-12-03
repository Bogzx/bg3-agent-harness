#!/usr/bin/env python3
"""runner/play.py status: whether the runner named in runtime/runner.status.json still runs. Never launches claude or
the game.

    python3 runner/test_play_status.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)

os.environ.setdefault("BG3AI_RUNTIME", tempfile.mkdtemp(prefix="bg3ai-test-runtime-"))
import legacy_cli as lcli
from bg3harness.runner import env as renv


class StatusOnWindows(unittest.TestCase):
    def test_the_runner_check_asks_windows_not_os_kill(self):
        # os.kill(pid, 0) on Windows is CTRL_C_EVENT: a Ctrl-C to every process on the console
        rt = Path(tempfile.mkdtemp(prefix="bg3ai-status-"))
        (rt / "runner.status.json").write_text(json.dumps({"runner_pid": 42}), encoding="utf-8")
        for alive, want in ((True, "running (pid 42)"), (False, "not running")):
            buf = io.StringIO()
            with (
                mock.patch.object(renv, "RUNTIME", rt),
                mock.patch.object(lcli.hostos, "WINDOWS", True),
                mock.patch.object(lcli.os, "kill", side_effect=AssertionError("os.kill(pid, 0) on Windows")),
                mock.patch.object(lcli.hostos, "process_alive", lambda pid, a=alive: a and pid == 42),
                mock.patch.object(lcli.game, "port_open", lambda: False),
                mock.patch.object(lcli.ramwatch, "last_thermal", lambda p: None),
                contextlib.redirect_stdout(buf),
            ):
                self.assertEqual(lcli.cmd_status(types.SimpleNamespace(playthrough=None)), 0)
            self.assertIn(f"runner:   {want}", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
