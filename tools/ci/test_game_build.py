"""Tests for tools/ci/game_build.py on fixture appmanifests (no Steam).

Run: uv run pytest tools/ci/test_game_build.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import game_build as gb
import pytest

ACF = """"AppState"
{{
\t"appid"\t\t"1086940"
\t"StateFlags"\t\t"{flags}"
\t"installdir"\t\t"Baldurs Gate 3"
\t"buildid"\t\t"{build}"
\t"TargetBuildID"\t\t"{target}"
}}
"""
PIN = "#!/usr/bin/env bash\nPORT=9998\nWANT_BUILD=25605617\nPORT_TIMEOUT=300\n"


def files(tmp: Path, build: str = "25605617", target: str = "0", flags: str = "4", pin: str = PIN) -> tuple[Path, Path]:
    m, p = tmp / "appmanifest_1086940.acf", tmp / "first_launch.sh"
    m.write_text(ACF.format(build=build, target=target, flags=flags))
    p.write_text(pin)
    return m, p


@pytest.mark.parametrize(
    ("kw", "code", "says"),
    [
        ({}, gb.SAME, "= the pin"),
        ({"target": "25605617"}, gb.SAME, "= the pin"),
        ({"target": ""}, gb.SAME, "= the pin"),
        ({"build": "26000000", "target": "26000000"}, gb.OTHER_BUILD, "26000000 is not the pinned 25605617"),
        ({"target": "26000000"}, gb.UPDATE_PENDING, "TargetBuildID 26000000"),
        ({"flags": "6"}, gb.UPDATE_PENDING, "StateFlags 6"),
        ({"build": ""}, gb.UNKNOWN, "no buildid"),
        ({"pin": "WANT_BUILD=$X\n"}, gb.UNKNOWN, "no WANT_BUILD"),
        ({"pin": "# WANT_BUILD=25605617\n"}, gb.UNKNOWN, "no WANT_BUILD"),
    ],
)
def test_check(tmp_path: Path, kw: dict[str, Any], code: int, says: str):
    v = gb.check(*files(tmp_path, **kw))
    assert v.code == code, v.line
    assert says in v.line


def test_other_build_wins_over_a_pending_update(tmp_path: Path):
    assert gb.check(*files(tmp_path, build="26000000", target="27000000", flags="6")).code == gb.OTHER_BUILD


def depot_copy(tmp: Path) -> tuple[Path, Path]:
    """A game dir with fake files and a fingerprints file that records them for the pinned build."""
    from bg3harness import game_fingerprint

    game = tmp / "game"
    (game / "bin").mkdir(parents=True)
    (game / "bin/bg3").write_bytes(b"exe")
    fps = tmp / "fingerprints.json"
    fps.write_text(json.dumps({"25605617": game_fingerprint.make(game, ["bin/bg3"])}))
    return game, fps


def test_a_depot_copy_with_the_pinned_files_is_the_pin(tmp_path: Path):
    game, fps = depot_copy(tmp_path)
    m, p = files(tmp_path, build="26000000", target="26000000")
    v = gb.check(m, p, game, fps)
    assert v.code == gb.SAME and "match the pinned build 25605617's fingerprint" in v.line, v.line
    assert gb.check(tmp_path / "nope.acf", p, game, fps).code == gb.SAME  # no Steam manifest at all
    (game / "bin/bg3").write_bytes(b"ex3")
    assert gb.check(m, p, game, fps).code == gb.OTHER_BUILD
    assert gb.check(tmp_path / "nope.acf", p, game, fps).code == gb.UNKNOWN


def test_a_manifest_naming_the_pin_over_another_builds_executable_is_another_build(tmp_path: Path):
    # review-hotfix11-prep 4th M4: Hotfix 10's files copied over an install Steam updated to the pin said SAME
    game, fps = depot_copy(tmp_path)
    m, p = files(tmp_path)
    assert gb.check(m, p, game, fps).code == gb.SAME
    (game / "bin/bg3").write_bytes(b"ex3")
    v = gb.check(m, p, game, fps)
    assert v.code == gb.OTHER_BUILD and "bin/bg3 is not the pinned build 25605617's" in v.line, v.line
    assert "let Steam verify the game's files" in v.line


def test_a_windows_depot_copy_is_compared_with_the_windows_fingerprint(tmp_path: Path):
    # review-187 F1: the launcher's check looked up the bare buildid, the Linux entry (bin/bg3), so a Windows copy
    # never matched; the run pins (game_fingerprint.installed_build) already used "<buildid>/windows"
    from bg3harness import game_fingerprint

    game = tmp_path / "game"
    (game / "bin").mkdir(parents=True)
    (game / "bin/bg3.exe").write_bytes(b"exe")
    (game / "Data").mkdir()
    (game / "Data/Game.pak").write_bytes(b"pak")
    linux = {"path": "bin/bg3", "bytes": 3, "sha256": "0" * 64}
    fps = tmp_path / "fingerprints.json"
    fps.write_text(json.dumps({
        "25605617": {"sha256": game_fingerprint.digest([linux]), "files": [linux]},
        "25605617/windows": game_fingerprint.make(game, ["bin/bg3.exe", "Data/Game.pak"]),
    }))  # fmt: skip
    m, p = files(tmp_path, build="27290467", target="27290467")
    v = gb.check(m, p, game, fps, "win32")
    assert v.code == gb.SAME and "match the pinned build 25605617's fingerprint" in v.line, v.line
    assert gb.check(m, p, game, fps, "linux").code == gb.OTHER_BUILD  # Linux keeps the bare buildid's entry


def test_missing_files_are_unknown(tmp_path: Path):
    m, p = files(tmp_path)
    assert gb.check(tmp_path / "nope.acf", p).code == gb.UNKNOWN
    assert gb.check(m, tmp_path / "nope.sh").code == gb.UNKNOWN


def test_the_repo_pin_is_readable():
    assert gb.read_pin(gb.PIN_FILE.read_text()) is not None


def test_cli_exit_codes(tmp_path: Path):
    script = Path(gb.__file__)

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, check=False)

    m, p = files(tmp_path, build="26000000")
    r = run("--manifest", str(m), "--pin-file", str(p))
    assert r.returncode == gb.OTHER_BUILD
    assert "not the pinned" in r.stdout
    assert run("--bogus").returncode == gb.USAGE
