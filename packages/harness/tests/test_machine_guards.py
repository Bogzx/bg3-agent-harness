"""bg3harness.machine_guards: this machine's opt-in RAM and heat guards from its guards file (owner 2026-12-17)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from bg3harness import machine_guards as M  # noqa: N812


@pytest.fixture
def guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "guards"
    monkeypatch.setenv(M.FILE_ENV, str(path))
    return path


def test_the_file_is_in_the_config_dir_unless_the_env_names_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(M.FILE_ENV, raising=False)
    monkeypatch.setenv("BG3AI_CONFIG_DIR", str(tmp_path))
    assert M.path() == tmp_path / "guards"
    monkeypatch.setenv(M.FILE_ENV, str(tmp_path / "x"))
    assert M.path() == tmp_path / "x"


def test_tests_never_read_the_machines_file():
    # bg3harness.testing.profile points it at the test's temp dir (the test machine has a real one)
    assert "bg3ai-test-profile-" in os.environ[M.FILE_ENV]


def test_only_its_keys_are_read_and_the_env_wins(guards: Path):
    guards.write_text(
        "# the test machine\nBG3AI_RAMWATCH_KILL=1\nexport BG3AI_HEAT_PAUSE_CPU_C=92\nBG3AI_GAME_MEMORY_MAX='10G'\n"
        "DEEPSEEK_API_KEY=sk-x\nPATH=/nowhere\n"
    )
    assert M.read() == {"BG3AI_RAMWATCH_KILL": "1", "BG3AI_HEAT_PAUSE_CPU_C": "92", "BG3AI_GAME_MEMORY_MAX": "10G"}
    env = {"BG3AI_HEAT_PAUSE_CPU_C": "80", "PATH": "/bin"}
    assert M.load(env) == {"BG3AI_RAMWATCH_KILL": "1", "BG3AI_GAME_MEMORY_MAX": "10G"}
    assert env == {"BG3AI_HEAT_PAUSE_CPU_C": "80", "PATH": "/bin", "BG3AI_RAMWATCH_KILL": "1",
                   "BG3AI_GAME_MEMORY_MAX": "10G"}  # fmt: skip


def test_no_file_no_guards(guards: Path):
    env: dict[str, str] = {}
    assert (M.read(), M.load(env), env) == ({}, {}, {})


def test_game_caps(guards: Path):
    assert M.game_caps({}) == ("", "")  # no cap unless one is set
    assert M.game_caps({"BG3AI_GAME_MEMORY_MAX": "8G"}) == ("8G", "4G")  # ramwatch.default_swap_max
    assert M.game_caps({"BG3AI_GAME_MEMORY_MAX": "8G", "BG3AI_GAME_SWAP_MAX": "1G"}) == ("8G", "1G")
    guards.write_text("BG3AI_GAME_MEMORY_MAX=10G\n")
    assert M.game_caps({}) == ("10G", "2G")
    assert M.game_caps({"BG3AI_GAME_MEMORY_MAX": "6G"}) == ("6G", "4G")  # the env wins
