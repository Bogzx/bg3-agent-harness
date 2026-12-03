"""tools/ci/windows_lint.py against fake pyright reports (the real run is the CI step itself)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import windows_lint as W  # noqa: N812


def diag(file: str, line: int, msg: str, rule: str = "reportAttributeAccessIssue", severity: str = "error"):
    return {"file": str(W.ROOT / file), "severity": severity, "message": msg, "rule": rule,
            "range": {"start": {"line": line - 1, "character": 0}}}  # fmt: skip


SHARED = diag("bridge/src/bg3ai/game.py", 10, "an error on both platforms")
KILLPG = diag("packages/harness/src/bg3harness/sandbox.py", 259, '"killpg" is not a known attribute of module "os"')
FCNTL = diag("bridge/src/bg3ai/skipper.py", 77, '"flock" is not a known attribute of module "fcntl"')


class Config(unittest.TestCase):
    def test_the_tracked_config_per_platform_without_its_ignore_list(self):
        base = {"include": ["packages"], "exclude": ["third_party"], "ignore": ["bridge/src/bg3ai/game.py"],
                "strict": ["packages"], "typeCheckingMode": "basic"}  # fmt: skip
        cfg = W.lint_config(base, "Windows")
        self.assertNotIn("ignore", cfg)
        self.assertEqual((cfg["pythonPlatform"], cfg["include"], cfg["strict"]), ("Windows", W.SOURCES, ["packages"]))
        self.assertEqual(cfg["exclude"], ["third_party", *W.TEST_GLOBS])
        self.assertIn("ignore", base)  # the tracked config itself is untouched

    def test_errors_only_repo_relative(self):
        report = {"generalDiagnostics": [KILLPG, diag("x.py", 1, "w", severity="warning"),
                                         {**SHARED, "file": "/elsewhere/site.py"}]}  # fmt: skip
        self.assertEqual(
            W.errors(report),
            {("packages/harness/src/bg3harness/sandbox.py", 259, "reportAttributeAccessIssue",
              '"killpg" is not a known attribute of module "os"')},
        )  # fmt: skip


class Check(unittest.TestCase):
    def run_main(self, linux: list[dict[str, Any]], windows: list[dict[str, Any]], allow: str) -> tuple[int, str]:
        reports = {"Linux": {"generalDiagnostics": linux}, "Windows": {"generalDiagnostics": windows}}
        out: list[str] = []
        with (
            mock.patch.object(W.Path, "read_text", side_effect=[W.json.dumps({"exclude": []}), allow]),
            mock.patch("builtins.print", side_effect=out.append),
        ):
            code = W.main(run=lambda cfg: reports[cfg["pythonPlatform"]])
        return code, "\n".join(out)

    def test_a_windows_only_error_fails_unless_its_file_is_listed(self):
        code, out = self.run_main([SHARED], [SHARED, FCNTL], "")
        self.assertEqual(code, 1)
        self.assertIn('bridge/src/bg3ai/skipper.py:77: "flock" is not a known attribute of module "fcntl"', out)
        self.assertNotIn("game.py", out)  # on both platforms: not a portability error
        code, _ = self.run_main([SHARED], [SHARED, FCNTL], "bridge/src/bg3ai/skipper.py  # not ported\n")
        self.assertEqual(code, 0)

    def test_a_listed_file_without_windows_errors_must_leave_the_list(self):
        code, out = self.run_main([], [KILLPG], "packages/harness/src/bg3harness/sandbox.py  # docker\n"
                                                "bridge/src/bg3ai/skipper.py  # ported now\n")  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("bridge/src/bg3ai/skipper.py: listed in windows_lint_allowlist.txt but has no Windows-only", out)

    def test_allowlist_lines_need_a_reason_and_appear_once(self):
        with self.assertRaisesRegex(ValueError, "needs a reason"):
            W.parse_allowlist("a.py\n")
        with self.assertRaisesRegex(ValueError, "listed twice"):
            W.parse_allowlist("a.py  # x\na.py  # y\n")
        self.assertEqual(W.parse_allowlist("# comment\n\na.py  # why\n"), {"a.py": "why"})

    def test_the_allowlist_in_the_tree_parses(self):
        self.assertTrue(W.parse_allowlist(W.ALLOWLIST.read_text()))


if __name__ == "__main__":
    unittest.main()
