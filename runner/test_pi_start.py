#!/usr/bin/env python3
"""The pinned pi really starts the way a run starts it (QA Q7-17: on Windows no pi run could start, WinError 193):
pi_client.pi_program's argv through agent_side.client_argv, with `--version`. Needs tools/pi installed
(cd tools/pi && npm ci --ignore-scripts); without it the test skips, unless BG3AI_PI_INSTALLED=1 (CI's Windows job,
which installs it), where a missing install fails.

    python3 -m unittest runner/test_pi_start.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)
from bg3harness import pi_client
from bg3harness.runner.agent_side import client_argv

INSTALLED = (pi_client.PI_DIR / "node_modules" / pi_client.PI_PACKAGE / "package.json").is_file()
REQUIRED = os.environ.get("BG3AI_PI_INSTALLED") == "1"


class PiStart(unittest.TestCase):
    @unittest.skipUnless(INSTALLED or REQUIRED, "tools/pi not installed: cd tools/pi && npm ci --ignore-scripts")
    def test_the_pinned_pi_starts_as_a_run_starts_it(self):
        pinned = json.loads((pi_client.PI_DIR / "package.json").read_text(encoding="utf-8"))["dependencies"]
        env = dict(os.environ)
        argv = client_argv([*pi_client.pi_program(env), "--version"], env)
        out = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=120, env=env, check=False)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, pinned[pi_client.PI_PACKAGE]), (argv, out.stderr))


if __name__ == "__main__":
    unittest.main()
