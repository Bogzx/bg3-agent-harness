#!/usr/bin/env python3
"""The runner's play settings before a session (game_side.apply_play_settings): what the mod refused is logged.
Never launches claude or the game.

    python3 runner/test_play_settings.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)

os.environ.setdefault("BG3AI_RUNTIME", tempfile.mkdtemp(prefix="bg3ai-test-runtime-"))  # never the real runner.log
import play  # noqa: F401, I001  (play puts packages/harness/src on sys.path)
import legacy_playthrough as lpt
from bg3harness.game import io as gio
from bg3harness.runner import env as renv
from bg3harness.runner import state as rstate


class PlaySettings(unittest.TestCase):
    def setUp(self):
        saved = (gio.rpc, gio.lua_eval, gio.take_input, renv.log)

        def restore():
            gio.rpc, gio.lua_eval, gio.take_input, renv.log = saved

        self.addCleanup(restore)

    def test_settings_the_mod_refused_are_logged(self):
        """ui.settings answers ok with the switches it could not set in `errors` (UISettings.lua); QA Q7-24's run log
        could not tell whether show_tutorials was applied, as only a raised call was logged."""
        r = lpt.Runner.__new__(lpt.Runner)
        r.opt = rstate.Options("pt", None, 60, "opus", save_owner="Claude")
        r.state = mock.create_autospec(rstate.RunnerState, instance=True)
        r.new_game = False
        logs = []
        renv.log = logs.append
        gio.take_input = lambda: "input shim: agent mode on"
        gio.lua_eval = lambda *a, **k: "Claude"

        def rpc(op, args=None, context="server", timeout=0):
            return {"settings": {}, "errors": ["global switches unavailable"]} if op == "ui.settings" else {}

        gio.rpc = rpc
        r.apply_play_settings()
        self.assertIn("play settings: ui.settings {'show_tutorials': False} failed: global switches unavailable", logs)
        self.assertEqual(len([m for m in logs if m.startswith("play settings:")]), 1)  # ui.config, ui.dismiss: ok


if __name__ == "__main__":
    unittest.main()
