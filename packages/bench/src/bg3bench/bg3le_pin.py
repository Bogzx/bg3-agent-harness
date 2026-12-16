"""Is this machine's bg3le the release's? A Linux run records the sha256 of the bg3le the launcher loads
(bg3harness.pins.bg3le_pin: the library's own bytes, never BUILDINFO's line), and the site rejects a run whose
sha256 isn't its release's (P02; R05 for an arena match). Up to bench-v0.12 a bg3le built on another machine had
another sha256 even from the same sources; from bench-v0.13 on a build at the release's tag gives the pin, and a build
of other code or patches still doesn't (research/next-2026-12/round-1213/counted-runs-report.md). So `bench run`, the
panel's Start and `bg3bench arena` compare the two before a run that would be submitted takes its first ticket or
calls a model.

Windows plays through Script Extender, not bg3le: its P02 compares the extender digest, and nothing here checks it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from bg3ai import hostos
from bg3harness.pins import bg3le_pin  # pyright: ignore[reportUnknownVariableType]

LIB_ENV = "BG3AI_BG3LE_LIB"  # the library the launcher loads (bg3harness.runner.run_host.machine_pins)
DIST = Path("build") / "bg3le" / "dist"
DOC = "docs/SETUP.md#which-bg3le-a-counted-run-needs"
# the build is reproducible from bench-v0.13 on, so the release's own tag builds its pin (an arena release reaches
# this check only from its tag's code, so the same holds there); said only for a real pin (next_step)
RELEASE_BUILD = f"tools/build_bg3le.sh at the release's tag builds the bg3le it pins ({DOC})"


def installed(repo: Path, environ: Mapping[str, str]) -> tuple[Path, str | None]:
    """The library a run loads ($BG3AI_BG3LE_LIB, else the repo's build/bg3le/dist/libbg3le.so) and the sha256 its
    run records, of that file's bytes (None: no such file)."""
    lib = Path(environ.get(LIB_ENV) or repo / DIST / "libbg3le.so")
    pin: dict[str, Any] = bg3le_pin(lib.parent, lib.parent, git=_no_git, lib=lib)  # pyright: ignore[reportUnknownVariableType]
    sha = pin["sha256"]
    return lib, sha if isinstance(sha, str) else None


def _no_git(*_args: object) -> None:  # the source's `git describe` isn't needed here
    return None


def release_sha256(path: Path) -> str | None:
    """A release file's pins.bg3le_sha256 (None: no such file or pin)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    pins = cast(dict[str, Any], doc).get("pins")
    sha = cast(dict[str, Any], pins).get("bg3le_sha256") if isinstance(pins, dict) else None
    return sha if isinstance(sha, str) and sha else None


def placeholder(want: str | None) -> bool:
    """A TODO- marker in place of the sha256: the release's live checks give the value (a pin move), so the release
    is not published yet."""
    return bool(want) and str(want).startswith("TODO-")


def next_step(want: str | None) -> str | None:
    """What gets this machine the release's bg3le: RELEASE_BUILD for a real pin; None for a placeholder, whose
    mismatch line says the release isn't published (review-hotfix11-prep 4th S2)."""
    return None if placeholder(want) else RELEASE_BUILD


def mismatch(repo: Path, environ: Mapping[str, str], want: str | None, release: str, check: str) -> str | None:
    """Why the site would reject a run played with this machine's bg3le (check: P02, or R05 for an arena match), or
    None: the same sha256, a release without the pin, no bg3le to hash (the launcher refuses that run), or Windows.
    A placeholder pin: the release isn't published, so no run of it counts, whatever the library."""
    if hostos.WINDOWS or not want:
        return None
    if placeholder(want):
        return f"{release}'s release doesn't pin a bg3le yet: it is not published, so the site takes no run of it"
    lib, got = installed(repo, environ)
    if got is None or got == want:
        return None
    return (
        f"this machine's bg3le ({lib}, sha256 {got}) is not the one {release} pins (sha256 {want}): the site would "
        f"reject a run played on it ({check}, pins differ from the release: bg3le_sha256)"
    )
