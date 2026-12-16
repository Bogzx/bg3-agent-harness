"""The Lua image the Python tests run Lua in (nickblah/lua:5.4, under Docker), and what a test does without it.

On a machine without docker or without the image the test skips, saying why and how to get it. On CI it fails instead:
CI puts the image in place by digest (tools/ci/lua_images.sh), so a missing image there is a broken CI, never a test
to leave out (2026-12-16: Docker Hub refused the runners' pulls and four of these tests failed at `docker run`).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

IMAGE = "nickblah/lua:5.4"
GET_IT = "bash tools/ci/lua_images.sh pulls it"


def on_ci(environ: Mapping[str, str] = os.environ) -> bool:
    """GitHub Actions sets both; any CI sets CI."""
    return bool(environ.get("GITHUB_ACTIONS") or environ.get("CI"))


def missing(
    image: str = IMAGE,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., Any] = subprocess.run,
) -> str | None:
    """Why Lua can't run in `image` here (no docker, or the image isn't in the local store), or None when it can."""
    if not which("docker"):
        return "no docker"
    try:
        r = run(["docker", "image", "inspect", image], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"docker image inspect {image} failed ({e})"
    if r.returncode != 0:
        return f"no {image} in docker's local store ({GET_IT})"
    return None


def skip_or_fail(test: Any, why: str, environ: Mapping[str, str] = os.environ) -> None:
    """A unittest.TestCase that can't run its Lua: skips with `why`, or fails on CI, where it must run."""
    if on_ci(environ):
        test.fail(f"{why}: CI must run this test ({GET_IT})")
    test.skipTest(why)


def require(test: Any, environ: Mapping[str, str] = os.environ, **probe: Any) -> None:
    """Skip (or, on CI, fail) `test` unless Lua can run in the image here. `probe`: missing()'s which and run."""
    if why := missing(**probe):
        skip_or_fail(test, why, environ)
