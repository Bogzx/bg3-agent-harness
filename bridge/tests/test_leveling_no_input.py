"""Offline test: level_up with no input (Windows session 0) says why it didn't click the spell picks.

Split from test_leveling.py (the 1000-line cap). Run: cd bridge && uv run python -m unittest discover -s tests
"""

from __future__ import annotations

import unittest

from bg3ai import leveling as LV  # noqa: N812


class NoInput(unittest.TestCase):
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
