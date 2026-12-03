"""The tools/ shims that launch_game.sh and people run with a bare python3 import with only the paths they add
themselves (-I -S: no PYTHONPATH, no site-packages, so no installed bg3ai): the harness modules behind them import
bg3ai (bg3ai.hostos), so each shim puts bridge/src on sys.path too."""

import subprocess
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent


class ShimPaths(unittest.TestCase):
    def test_each_shim_imports_with_its_own_paths_only(self):
        for name in ("steam_paths", "doctor", "game_fingerprint"):
            code = f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import {name}"
            r = subprocess.run([sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr[-1500:]}")


if __name__ == "__main__":
    unittest.main()
