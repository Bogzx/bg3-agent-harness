# pyright: basic
"""Version pins: what one run plays with (game build, bg3le, the mod, the repo, the harness and benchmark versions),
and their drift within a series (moved from runner/runs.py; runs.py re-exports them). bg3harness.pins reads the game,
bg3le, mod and repo pins (the bench's live host records them too); this module re-exports them and adds the
versions. A series freezes its first run's pins in series.json and refuses a drifted later run unless
--allow-version-drift.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import bg3harness
from bg3harness.pins import CODE_PATHS, _git, bg3le_pin, buildinfo, mod_version, repo_pin, run_pins, tree_digest

import bg3bench
from bg3bench import suite

__all__ = [
    "CODE_PATHS",
    "DRIFT_KEYS",
    "bg3le_pin",
    "buildinfo",
    "mod_version",
    "pin_drift",
    "platform_of",
    "repo_pin",
    "tree_digest",
    "version_pins",
    "versions",
]

# The pins compared between the runs of a series (dotted paths into version_pins()).
DRIFT_KEYS = (
    "game_build",
    "bg3le.sha256",
    "bg3le.source",
    "mod.sha1",
    "repo.commit",
    "repo.dirty",
    "repo.diff",
    "versions.harness",
    "versions.suite",
)


def version_pins(
    repo: Path,
    game_build: str,
    dist: Path,
    mod_meta: Path,
    mod_hashes: dict[str, str],
    git=_git,
    game: Path | None = None,
    lib: Path | None = None,
) -> dict:
    """What one run plays with: the BG3 Steam buildid, bg3le (lib: the library the launcher preloads, default
    dist/libbg3le.so), the mod (version + tree sha1), the repo (bg3harness.pins.run_pins; with the game dir also the
    platform) and the versions (versions())."""
    return {**run_pins(repo, game_build, dist, mod_meta, mod_hashes, git, game=game, lib=lib), "versions": versions()}


def versions() -> dict[str, str]:
    """The harness, bg3bench and suite versions of the running code (CHANGELOG.md: every result cites them)."""
    return {
        "harness": bg3harness.__version__,
        "bench": bg3bench.__version__,
        "suite": suite.suite_version(bg3bench.__version__),
    }


def _dig(d: dict | None, dotted: str):
    for k in dotted.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


# A run's pins without a platform (written before 2026-12-03, all on Linux): Linux on bg3le (bg3harness.platform_pin).
LINUX = {"os": "linux", "extender": {"name": "bg3le", "version": None, "digest": None}, "game_exe": None, "host": None}


def platform_of(pins: dict[str, Any] | None) -> dict[str, Any]:
    """pins.platform, or LINUX for pins written before it existed."""
    p = (pins or {}).get("platform")
    return p if isinstance(p, dict) else LINUX


def _platform_drift(first: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """The OS and extender a series plays on; bg3se's digest too (bg3le's is pins.bg3le.sha256, a DRIFT_KEYS pin). A
    first run without a platform reads as Linux + bg3le, so a Linux series started before platforms doesn't drift."""
    a, b = platform_of(first), platform_of(now)
    out = [f"platform.{k}: {_dig(a, k)} → {_dig(b, k)}" for k in ("os", "extender.name") if _dig(a, k) != _dig(b, k)]
    if not out and _dig(b, "extender.name") == "bg3se" and _dig(a, "extender.digest") != _dig(b, "extender.digest"):
        out.append(f"platform.extender.digest: {_dig(a, 'extender.digest')} → {_dig(b, 'extender.digest')}")
    return out


def pin_drift(first: dict[str, Any] | None, now: dict[str, Any]) -> list[str]:
    """`key: first → now` for every DRIFT_KEYS pin that differs from the series' first run, and the platform's
    (_platform_drift) (none: no first pins)."""
    if not first:
        return []
    keys = [f"{k}: {_dig(first, k)} → {_dig(now, k)}" for k in DRIFT_KEYS if _dig(first, k) != _dig(now, k)]
    return keys + _platform_drift(first, now)
