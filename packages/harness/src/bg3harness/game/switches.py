"""The harness's launch switches as a file the mod reads (mod/.../Shared/Switches.lua).

bg3se (Windows) runs mod Lua without `os`, so the mod can't read the game's environment there. Before every Windows
launch (used(): the game runs on bg3se there; on Linux it runs on bg3le, which reads the environment) the controller
writes the switches that launch's environment carries to <Script Extender>/BG3AI/switches.json (an empty map
when it carries none), and removes the file once it has stopped the game, so a game started outside the harness finds
none: the mod then keeps every switch off. bg3le (Linux) reads the environment as before and never reads the file.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

NAMES = ("BG3AI_SCENARIO_SETUP", "BG3AI_ARENA", "BG3AI_STATUS_LOG")  # every switch the mod reads
FILE = "BG3AI/switches.json"  # under the Script Extender folder (steam_paths.se_dir), as the mod's Ext.IO path


def used() -> bool:
    """The game reads the file: Windows (bg3se). Linux (bg3le) never writes or removes it (its SE folder unchanged)."""
    return sys.platform == "win32"


def path(se_dir: Path) -> Path:
    return se_dir / FILE


def write(se_dir: Path, env: Mapping[str, str], stamp: str) -> dict[str, str]:
    """Write the switches env carries (the launch's whole environment) for the launch `stamp`; returns them."""
    found = {k: env[k] for k in NAMES if k in env}
    p = path(se_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"switches": found, "stamp": stamp}), encoding="utf-8")
    os.replace(tmp, p)  # the game never reads half a file
    return found


def clear(se_dir: Path) -> None:
    path(se_dir).unlink(missing_ok=True)
