"""No tracked file holds a TODO- placeholder: a value that only a later step can give (the live checks of a game build
move, docs/GAME-UPDATES.md "When a new build comes out") is written as TODO-<NAME> until then, and this test keeps the
branch red until every one is filled in, so none ships.

Round 2026-12-13 (review of pin/hotfix11-prep, H1): the provisional bench-v0.13 release passed as a final one, and
its unfilled values were listed only in the CHANGELOG.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = re.compile("TODO" + r"-[A-Z][A-Z0-9-]*")  # split so this file doesn't match itself


def markers(text: str) -> list[str]:
    return [m.group(0) for m in MARKER.finditer(text)]


def test_a_marker_is_todo_dash_and_an_upper_case_name():
    text = "pins TODO" + "-BG3LE-SHA256 and TODO" + "-DATE; a plain TODO, todo-x and TODO: are not markers"
    assert markers(text) == ["TODO" + "-BG3LE-SHA256", "TODO" + "-DATE"]


def test_no_tracked_file_holds_a_placeholder():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    left: list[str] = []
    for name in files:
        path = ROOT / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        left += [f"{name}: {m}" for m in markers(text)]
    assert not left, "placeholders left to fill in: " + "; ".join(left)
