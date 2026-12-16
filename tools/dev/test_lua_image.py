"""tools/dev/lua_image.py: a Lua test skips without docker or its image, with the reason, except on CI, where it fails.

Run: uv run pytest -q tools/dev/test_lua_image.py
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lua_image

LOCAL: dict[str, str] = {}
GITHUB = {"GITHUB_ACTIONS": "true", "CI": "true"}


def docker(_: str) -> str:
    return "/usr/bin/docker"


def no_docker(_: str) -> None:
    return None


def inspect(rc: int):
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, rc, "", "" if rc == 0 else "No such image")

    run.calls = calls  # type: ignore[attr-defined]
    return run


def hangs(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    raise subprocess.TimeoutExpired(argv, 60)


class Outcome(unittest.TestCase):
    """A test case whose require() result is read back: skipped (with its reason), failed (with its message) or ran."""

    def outcome(self, environ: dict[str, str], **probe: Any) -> tuple[str, str]:
        case = unittest.TestCase()
        try:
            lua_image.require(case, environ, **probe)
        except unittest.SkipTest as e:
            return "skip", str(e)
        except AssertionError as e:
            return "fail", str(e)
        return "run", ""


class TestMissing(Outcome):
    def test_with_docker_and_the_image_the_test_runs_locally_and_on_ci(self):
        run = inspect(0)
        self.assertIsNone(lua_image.missing(which=docker, run=run))
        self.assertEqual(run.calls, [["docker", "image", "inspect", "nickblah/lua:5.4"]])  # type: ignore[attr-defined]
        self.assertEqual(self.outcome(LOCAL, which=docker, run=inspect(0)), ("run", ""))
        self.assertEqual(self.outcome(GITHUB, which=docker, run=inspect(0)), ("run", ""))

    def test_without_docker_it_skips_locally_and_fails_on_ci(self):
        self.assertEqual(self.outcome(LOCAL, which=no_docker, run=inspect(0)), ("skip", "no docker"))
        verdict, why = self.outcome(GITHUB, which=no_docker, run=inspect(0))
        self.assertEqual(verdict, "fail")
        self.assertIn("no docker: CI must run this test (bash tools/ci/lua_images.sh pulls it)", why)

    def test_without_the_image_it_skips_naming_how_to_get_it_and_fails_on_ci(self):
        why = "no nickblah/lua:5.4 in docker's local store (bash tools/ci/lua_images.sh pulls it)"
        self.assertEqual(self.outcome(LOCAL, which=docker, run=inspect(1)), ("skip", why))
        self.assertEqual(self.outcome(GITHUB, which=docker, run=inspect(1))[0], "fail")
        self.assertEqual(self.outcome({"CI": "1"}, which=docker, run=inspect(1))[0], "fail")

    def test_a_docker_that_doesnt_answer_counts_as_missing(self):
        verdict, why = self.outcome(LOCAL, which=docker, run=hangs)
        self.assertEqual(verdict, "skip")
        self.assertIn("docker image inspect nickblah/lua:5.4 failed", why)

    def test_skip_or_fail_follows_the_environment(self):
        case = unittest.TestCase()
        with self.assertRaises(unittest.SkipTest):
            lua_image.skip_or_fail(case, "docker run failed", LOCAL)
        with self.assertRaises(AssertionError):
            lua_image.skip_or_fail(case, "docker run failed", GITHUB)


if __name__ == "__main__":
    unittest.main()
