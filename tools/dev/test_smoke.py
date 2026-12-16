"""tools/dev/smoke.py without a game: its output on a console that isn't UTF-8."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke


class Output(unittest.TestCase):
    def test_a_cp1252_console_gets_the_marks_without_pythonutf8(self) -> None:
        # Windows walk 1216: smoke's check marks raised UnicodeEncodeError on a cp1252 console unless PYTHONUTF8=1
        tools = {name: (lambda **_kw: "ok") for name, _ in smoke.READ_ONLY}
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252")
        with (
            mock.patch.object(smoke, "S", SimpleNamespace(**tools)),
            mock.patch.object(sys, "argv", ["smoke.py", "get_status"]),
            mock.patch.object(sys, "stdout", console),
        ):
            code = smoke.main()
            console.flush()
            printed = raw.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("✓ get_status".encode(), printed)


if __name__ == "__main__":
    unittest.main()
