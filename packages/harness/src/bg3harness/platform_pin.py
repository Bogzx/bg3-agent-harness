"""The platform a run plays on, for its pins (`pins.platform`, bg3harness.pins.run_pins): the OS, the script extender,
the game executable, and a host field that is always null. Read-only, stdlib only.

    {"os": "linux" | "windows",
     "extender": {"name": "bg3le" | "bg3se", "version": str | None, "digest": str | None},
     "game_exe": {"path": "bin/bg3", "sha256": str} | None,
     "host": None}

- extender: Linux plays on bg3le (version = the source's `git describe`, digest = the built binary's sha256, the
  same values as pins.bg3le). Windows plays on Norbyte's bg3se, pinned through the updater's config in the game's
  bin/ (ScriptExtenderUpdaterConfig.json: TargetVersion, TargetResourceDigest); an unpinned updater gives nulls.
- game_exe: the executable the launcher starts (Linux bin/bg3; Windows the one $BG3AI_RENDERER picks, as the Windows
  launcher does: vulkan (the default) bin/bg3.exe, dx11 bin/bg3_dx11.exe); None when it isn't there.
- host: always null. No machine id is written until the owner decides whether one may go into published data
  (2026-12-04); the manifest schema keeps the field, required and nullable.
A manifest without `pins.platform` was written before 2026-12-03 on Linux: bg3bench.pins.platform_of reads it as
linux + bg3le.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

OS_NAMES = {"linux": "linux", "win32": "windows"}
EXES = {"linux": "bin/bg3", "windows": "bin/bg3.exe"}
# The Windows launcher's renderer -> executable (bg3harness.game.winlaunch EXES; $BG3AI_RENDERER, default vulkan)
WINDOWS_RENDERER_EXES = {"vulkan": "bin/bg3.exe", "dx11": "bin/bg3_dx11.exe"}
EXTENDERS = {"linux": "bg3le", "windows": "bg3se"}
SE_UPDATER_CONFIG = "bin/ScriptExtenderUpdaterConfig.json"


def os_name(platform: str = sys.platform) -> str:
    """linux / windows (an unknown platform passes through as itself)."""
    return OS_NAMES.get(platform, platform)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def game_exe(game: Path, osn: str, env: Mapping[str, str] = os.environ) -> dict[str, str] | None:
    # Windows: an unknown renderer gives None (the launcher refuses it, so nothing ran)
    rel = WINDOWS_RENDERER_EXES.get(env.get("BG3AI_RENDERER") or "vulkan") if osn == "windows" else EXES.get(osn)
    if not rel:
        return None
    try:
        return {"path": rel, "sha256": _sha256_file(game / rel)}
    except OSError:
        return None


def bg3se_pin(game: Path) -> dict[str, Any]:
    """bg3se as the updater in the game's bin/ fetches it: its pinned version and resource digest (nulls when the
    config is missing, unreadable or doesn't pin them)."""
    try:
        cfg = json.loads((game / SE_UPDATER_CONFIG).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        cfg = {}
    conf: dict[str, Any] = cast(dict[str, Any], cfg) if isinstance(cfg, dict) else {}
    version, digest = conf.get("TargetVersion"), conf.get("TargetResourceDigest")
    return {
        "name": "bg3se",
        "version": version if isinstance(version, str) and version else None,
        "digest": digest.lower() if isinstance(digest, str) and digest else None,
    }


def describe(
    game: Path,
    bg3le: Mapping[str, Any],
    platform: str = sys.platform,
    env: Mapping[str, str] = os.environ,
) -> dict[str, Any]:
    """pins.platform for a run of the game in `game`; bg3le: pins.bg3le (the Linux extender's values)."""
    osn = os_name(platform)
    if osn == "windows":
        extender = bg3se_pin(game)
    else:
        extender = {"name": EXTENDERS.get(osn, "bg3le"), "version": bg3le.get("source"), "digest": bg3le.get("sha256")}
    return {"os": osn, "extender": extender, "game_exe": game_exe(game, osn, env), "host": None}
