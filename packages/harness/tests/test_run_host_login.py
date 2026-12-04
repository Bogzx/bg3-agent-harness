# pyright: basic
# ruff: noqa: F811  (the test takes test_run_host's rig fixture by name)
"""bg3harness.runner.run_host: a bench run with a logged-out client is refused before the game is touched (QA Q1-20).

Split from test_run_host.py (the 1000-line cap)."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from bg3harness.game.io import ClientNotLoggedIn
from test_run_host import JOB, SAVE_SC, Rig, rig, run_dir, se_names  # noqa: F401  (rig: fixture)


def test_a_logged_out_client_is_refused_before_the_game_is_touched(rig: Rig):
    # QA Q1-20: the agent exited "Not logged in" only after the game launched and loaded the save
    seen: list[tuple[str, str | None]] = []

    def login(client: str, env: Mapping[str, str]) -> str | None:
        seen.append((client, env.get("BG3AI_MEMORY_DIR")))  # the job's env, after its setup
        return "Claude Code is not logged in (/cfg): run `claude auth login` with that CLAUDE_CONFIG_DIR"

    rig.h.login = login
    with pytest.raises(ClientNotLoggedIn, match="not logged in"):
        rig.h.start(JOB, SAVE_SC, run_dir("m-grove"))
    assert rig.calls == [] and rig.runners == [] and rig.h.runs == {}  # no runner, no game
    assert seen == [("claude", str(run_dir("m-grove") / "memory"))]
    assert se_names() == ["nav_aa.json", "nav_guard_aa.json", "other.json"]

    def logged_in(client: str, env: Mapping[str, str]) -> str | None:
        return None

    rig.h.login = logged_in
    rig.h.start(JOB, SAVE_SC, run_dir("m-grove-r2"))
    assert list(rig.h.runs) == [run_dir("m-grove-r2")]
