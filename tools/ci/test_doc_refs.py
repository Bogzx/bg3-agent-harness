"""The shipped Markdown cites no research/ path the repo doesn't track: those notes stay local, so such a path is a dead
reference for every reader.

QA round 1 Q4-23 (2026-12-04): the bench README, docs/QUICKSTART.md and other docs pointed readers at
research/ovh/*.md, research/arch/*.md and research/fix/*.md, which are not in the public repo. CHANGELOG files are
left out: they are the record of what was written when.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESEARCH_PATH = re.compile(r"research/[\w./{},-]*")


def tracked(pattern: str | None = None) -> list[str]:
    args = ["git", "ls-files"] + ([pattern] if pattern else [])
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()


def dead_research_refs(text: str, files: set[str]) -> list[str]:
    """The research/ paths in `text` that name no tracked file, nor (ending in "/") a directory holding one."""
    dead: list[str] = []
    for m in RESEARCH_PATH.finditer(text):
        path = m.group(0).rstrip(".,")
        is_dir = path.endswith("/") and any(f.startswith(path) for f in files)
        if path not in files and not is_dir:
            dead.append(path)
    return dead


def test_a_research_path_counts_only_when_the_repo_tracks_it():
    files = {"research/01-runtime.md"}
    text = "see research/01-runtime.md, `research/` and research/ovh/live6.md §2 or research/arch/{a,b}.md."
    assert dead_research_refs(text, files) == ["research/ovh/live6.md", "research/arch/{a,b}.md"]


def test_shipped_markdown_cites_no_untracked_research_path():
    files = set(tracked())
    shipped = [p for p in tracked("*.md") if not p.startswith("research/") and Path(p).name != "CHANGELOG.md"]
    hits = [
        f"{path}:{n}: {ref}"
        for path in shipped
        for n, line in enumerate((ROOT / path).read_text(encoding="utf-8").splitlines(), 1)
        for ref in dead_research_refs(line, files)
    ]
    assert hits == []
