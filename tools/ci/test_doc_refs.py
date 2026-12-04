"""The shipped Markdown cites no research/ovh note: those notes stay local, so every such path is a dead reference.

QA round 1 Q4-23 (2026-12-04): the bench README, docs/QUICKSTART.md and six other docs pointed readers at
research/ovh/*.md, which is not in the public repo. CHANGELOG files are left out: they are the record of what was
written when.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def shipped_markdown() -> list[str]:
    out = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [p for p in out.splitlines() if not p.startswith("research/") and Path(p).name != "CHANGELOG.md"]


def test_shipped_markdown_cites_no_local_research_ovh_note():
    hits = [
        f"{path}:{n}"
        for path in shipped_markdown()
        for n, line in enumerate((ROOT / path).read_text(encoding="utf-8").splitlines(), 1)
        if "research/ovh/" in line
    ]
    assert hits == []
