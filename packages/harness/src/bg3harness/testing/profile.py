"""A temp Larian profile for a test process, set before anything imports bg3harness.runner.env.

bg3harness.runner.env reads SAVE_DIR and SE_BG3AI_DIR (steam_paths: $BG3AI_SAVE_DIR / $BG3AI_SE_DIR, else the real
profile) once, at import: a test process that imports it first with the real ones runs every later test against
the live game's saves and Script Extender files (live5 §0.4, live6 §3). Every pytest run in a venv with bg3harness
loads bg3harness.testing.pytest_profile (a pytest11 entry point) first; runner/testenv.py does it for unittest. All
call temp_profile(), so whichever runs first picks the dir and the others reuse it ($BG3AI_TEST_PROFILE). A child
process inherits the env vars. Forced, not setdefault: a shell that exports the real folders must not leak them.
The runtime dir too ($BG3AI_RUNTIME, renv.RUNTIME, also read once at import): a harness test module collected first
imported bg3harness.runner.env with the repo's runtime/, and every later test that didn't patch renv.RUNTIME logged
to the real runtime/runner.log (runner/test_play_game.py KillGame, 2026-10-28).
And $BG3LE_DEBUG_PORT, to a port nothing listens on: the bridge's Game read the default 9998, the live game on the
test machine, in any test that didn't swap core.game for a fake (2026-11-02, test_batch_args SameText; the socket
guard for code that hard-codes 9998 is bg3harness.testing.liveport).
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Mapping, MutableMapping
from pathlib import Path

ENV = "BG3AI_TEST_PROFILE"
DIR_VARS = ("BG3AI_SAVE_DIR", "BG3AI_SE_DIR", "BG3AI_PROFILE_DIR")
RUNTIME_VAR = "BG3AI_RUNTIME"
GUARDS_VAR = "BG3AI_GUARDS_FILE"  # bg3harness.machine_guards.FILE_ENV
PORT_VAR = "BG3LE_DEBUG_PORT"
DEAD_PORT = "1"  # tcpmux: nothing listens, and an unprivileged fake can't bind it
SHELL_PORT_VAR = "BG3AI_TEST_SHELL_PORT"  # the port the shell named before it was replaced (liveport guards it)
SHIM_VAR = "BG3AI_INPUT_SOCKET"  # the input shim's socket name for gio.take_input (default bg3ai-input)
DEAD_SHIM = "bg3ai-input-dead"  # nothing listens on it


def temp_profile(environ: MutableMapping[str, str] = os.environ) -> Path:
    """The process's temp profile root (made on the first call); points the three profile env vars and the runtime
    dir into it, and the game's debug port and input shim socket at dead ones."""
    root = Path(environ.get(ENV) or tempfile.mkdtemp(prefix="bg3ai-test-profile-"))
    environ[ENV] = str(root)
    environ["BG3AI_SAVE_DIR"] = str(root / "saves")
    environ["BG3AI_SE_DIR"] = str(root / "se")
    environ["BG3AI_PROFILE_DIR"] = str(root / "profile")
    environ[RUNTIME_VAR] = str(root / "runtime")
    environ[GUARDS_VAR] = str(root / "guards")  # none there: never the machine's opt-in RAM and heat guards
    if environ.get(PORT_VAR) not in (None, "", DEAD_PORT):
        environ.setdefault(SHELL_PORT_VAR, environ[PORT_VAR])
    environ[PORT_VAR] = DEAD_PORT
    environ[SHIM_VAR] = DEAD_SHIM
    return root


def leaks(environ: Mapping[str, str] = os.environ, modules: Mapping[str, object] = sys.modules) -> list[str]:
    """The profile folders this test process would use that are not under the temp dir: the three env vars, and
    bg3harness.runner.env's SAVE_DIR, SE_BG3AI_DIR and RUNTIME once it is imported (a test may point them at its own
    tmp). $BG3AI_RUNTIME itself isn't checked: a test may unset it for a while (bg3play's option defaults); what its
    import froze into renv.RUNTIME is what the runner writes to."""
    tmp = Path(tempfile.gettempdir()).resolve()
    dirs = {var: environ.get(var, "") for var in DIR_VARS}
    renv = modules.get("bg3harness.runner.env")
    if renv is not None:
        dirs |= {f"renv.{n}": str(getattr(renv, n)) for n in ("SAVE_DIR", "SE_BG3AI_DIR", "RUNTIME")}
    return [f"{k}={v or '(unset)'}" for k, v in dirs.items() if not v or not Path(v).resolve().is_relative_to(tmp)]
