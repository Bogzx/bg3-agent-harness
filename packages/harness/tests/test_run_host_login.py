# pyright: basic
# ruff: noqa: F811  (the test takes test_run_host's rig fixture by name)
"""bg3harness.runner.run_host: a bench run with a logged-out client (QA Q1-20) or a client that can't start (QA Q7-19)
is refused before the game is touched; a play process whose start raised OSError is kept as the run's start_error.

Split from test_run_host.py (the 1000-line cap)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from bg3harness.game.io import ClientCannotStart, ClientNotLoggedIn, LaunchBlocked
from bg3harness.runner import run_host as H  # noqa: N812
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


def test_a_client_that_cant_start_is_refused_before_the_game_is_touched(rig: Rig):
    # QA Q7-19: pi's npm shim failed with WinError 193 only at the agent's start, after the game launched and loaded
    seen: list[tuple[str, str | None]] = []

    def start_check(client: str, env: Mapping[str, str]) -> str | None:
        seen.append((client, env.get("BG3AI_MEMORY_DIR")))  # the job's env, after its setup
        return "pi can't start (tools/pi/node_modules/.bin/pi): [WinError 193] %1 is not a valid Win32 application"

    def login(client: str, env: Mapping[str, str]) -> str | None:
        raise AssertionError("the login is asked only of a client that can start")

    rig.h.start_check, rig.h.login = start_check, login
    with pytest.raises(ClientCannotStart, match="WinError 193"):
        rig.h.start(JOB, SAVE_SC, run_dir("m-grove"))
    assert rig.calls == [] and rig.runners == [] and rig.h.runs == {}  # no runner, no game
    assert seen == [("claude", str(run_dir("m-grove") / "memory"))]
    assert se_names() == ["nav_aa.json", "nav_guard_aa.json", "other.json"]
    assert issubclass(ClientCannotStart, LaunchBlocked)  # bg3bench's REFUSALS: no attempt, the matrix stops

    def fine(client: str, env: Mapping[str, str]) -> str | None:
        return None

    rig.h.start_check = rig.h.login = fine
    rig.h.start(JOB, SAVE_SC, run_dir("m-grove-r2"))
    assert list(rig.h.runs) == [run_dir("m-grove-r2")]


def test_only_an_oserror_at_the_play_process_start_is_the_runs_start_error():
    # QA Q7-19: an OSError starting the client (WinError 193) repeats on every rerun; a RuntimeError (a leftover agent
    # that survived SIGKILL) may not
    class Inner:
        raises: Exception = OSError(8, "Exec format error")

        def run_agent(self, *a: Any) -> Any:
            raise self.raises

        def now(self) -> float:
            return 1234.0

    inner = Inner()
    hooks = H.BenchHooks(inner, lambda kind, **f: None)  # pyright: ignore[reportArgumentType]
    res = hooks.run_agent("KICKOFF", 30, "c-1", False, "")
    assert res.reason == "setup_failed" and hooks.start_error == res.detail == "OSError: [Errno 8] Exec format error"
    inner.raises = RuntimeError("a leftover agent survived SIGKILL")
    hooks = H.BenchHooks(inner, lambda kind, **f: None)  # pyright: ignore[reportArgumentType]
    assert hooks.run_agent("KICKOFF", 30, "c-1", False, "").reason == "setup_failed"
    assert hooks.start_error is None
