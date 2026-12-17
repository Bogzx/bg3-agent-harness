"""This machine's opt-in RAM and heat guards, from its guards file (owner 2026-12-17: no RAM or temperature limit on
a player's machine; the test machine keeps its own).

The file is `guards` in the bg3ai config dir ($BG3AI_CONFIG_DIR, else ~/.config/bg3ai; on Windows
%LOCALAPPDATA%\\bg3ai), or $BG3AI_GUARDS_FILE: KEY=VALUE lines as in a .env file. Only KEYS are read, and a variable
the environment sets wins over the file. load() puts them into the environment at the start of play.py, the
playthrough app, the doctor, the bench preflight and a standalone ramwatch, so every process those start (the game's
launch_game.sh, the ramwatch thread, the recorder) sees them whatever shell started the run. docs/SETUP.md lists
what each one turns on.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path

from bg3harness import steam_paths
from bg3harness.client_setup import read_dotenv

FILE_ENV = "BG3AI_GUARDS_FILE"
KEYS = (
    "BG3AI_RAMWATCH_KILL",
    "BG3AI_HEAT_KILL_CPU_C",
    "BG3AI_HEAT_KILL_S",
    "BG3AI_HEAT_PAUSE_CPU_C",
    "BG3AI_HEAT_PAUSE_S",
    "BG3AI_RECORD_GUARD",
    "BG3AI_GAME_MEMORY_MAX",
    "BG3AI_GAME_SWAP_MAX",
)


def path() -> Path:
    """$BG3AI_GUARDS_FILE, else `guards` beside the machine's other bg3ai settings (steam_paths.offline_marker)."""
    named = os.environ.get(FILE_ENV)
    return Path(named) if named else steam_paths.offline_marker().with_name("guards")


def read() -> dict[str, str]:
    """The file's KEYS with a value ({} without the file)."""
    return {k: v for k, v in read_dotenv(path()).items() if k in KEYS and v}


def load(environ: MutableMapping[str, str] | None = None) -> dict[str, str]:
    """Sets each of the file's KEYS that environ (default os.environ) doesn't set; returns what it set."""
    env = os.environ if environ is None else environ
    added = {k: v for k, v in read().items() if not env.get(k)}
    env.update(added)
    return added


def game_caps(environ: MutableMapping[str, str] | None = None) -> tuple[str, str]:
    """launch_game.sh's MemoryMax and MemorySwapMax for the game's scope: ('', '') unless BG3AI_GAME_MEMORY_MAX is set
    (in environ, default os.environ, or the file); the swap is BG3AI_GAME_SWAP_MAX, else ramwatch.default_swap_max."""
    from bg3harness.ramwatch import default_swap_max  # ramwatch imports the recorder: only launch_game.sh needs it

    env = dict(os.environ if environ is None else environ)
    load(env)
    mem = env.get("BG3AI_GAME_MEMORY_MAX", "")
    if not mem:
        return "", ""
    return mem, env.get("BG3AI_GAME_SWAP_MAX") or default_swap_max(mem)


if __name__ == "__main__":  # launch_game.sh: "<MemoryMax> <MemorySwapMax>", '-' for none
    print(*(v or "-" for v in game_caps()))
