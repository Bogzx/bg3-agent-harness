"""The trees the pins hash as working-tree bytes check out with LF on every OS (.gitattributes), whatever the user's
core.autocrlf says: mod/ (pins.mod.sha1, codewatch.mod_tree_hashes) and the bench suite's files (suite.json's
digest, bg3bench.suite.digest). With Git for Windows' default core.autocrlf=true they came out CRLF there, so a
Windows run pinned another mod_sha1 than Linux for the same commit."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

from bg3bench import suite

ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str, stdin: str | None = None) -> str:
    try:
        p = subprocess.run(["git", "-C", str(ROOT), *args], input=stdin, capture_output=True, text=True,
                           encoding="utf-8", timeout=60, check=False)  # fmt: skip
    except OSError as e:
        raise unittest.SkipTest(f"no git: {e}") from e
    if p.returncode:
        raise unittest.SkipTest(f"not a git checkout: {p.stderr.strip()}")
    return p.stdout


def test_the_hashed_trees_check_out_with_lf() -> None:
    bench = suite.PACKAGE_ROOT.relative_to(ROOT).as_posix()
    files = _git("ls-files", "-z", "--", "mod", *(f"{bench}/{rel}" for rel in (suite.SCENARIO_DIR, *suite.SUITE_FILES)))
    paths = [p for p in files.split("\0") if p]
    assert len(paths) > 50, paths  # mod/ alone has ~70 files
    attrs = _git("check-attr", "-z", "--stdin", "eol", stdin="\0".join(paths) + "\0").split("\0")
    eol = {attrs[i]: attrs[i + 2] for i in range(0, len(attrs) - 2, 3)}
    assert {p for p in paths if eol.get(p) != "lf"} == set()
