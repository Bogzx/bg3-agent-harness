# pyright: basic
"""R13 and a crashed bundle's cost on a resumed side (pR's review of #164 d72c8479): a resume is a new pi process in the
same conversation (session_id) whose running total starts at 0 again, after its own session_start line."""

import json
from pathlib import Path

from test_community_arena import make_match  # pyright: ignore[reportMissingImports]
from test_community_arena_paths import REL, _usage, checks  # pyright: ignore[reportMissingImports]

from bg3bench.submission import arena_pack, arena_validate

# side A of a real v011 builds-l5 match (r11 m1): 4 pi processes in one conversation; its arena.json said 0.016718
FIX = Path(__file__).parent / "fixtures" / "arena" / "v011-r11-m1-A.events.jsonl"


def start(sid):
    return {"v": 1, "seq": 1, "t": 1.0, "src": "harness", "kind": "session_start", "session_id": sid}


def test_a_real_resumed_side_costs_the_sum_of_its_processes():
    assert arena_pack.side_costs({"A.events.jsonl": FIX.read_bytes()})["A"] == 0.016718


def test_r13_counts_every_process_of_a_resumed_side(tmp_path):
    """$0.30 + $0.35 = $0.65 > $0.60, with an edited arena.json that claims $0.02 (the ticket's root doesn't cover it)."""
    m = make_match(tmp_path / "m")
    doc = json.loads((m / "arena.json").read_text())
    (m / "arena.json").write_text(json.dumps({**doc, "costs": {"A": 0.01, "B": 0.01}}))
    rows = [start("c1"), *(_usage("A", c) | {"session_id": "c1"} for c in (0.2, 0.3)),
            start("c1"), *(_usage("A", c) | {"session_id": "c1"} for c in (0.1, 0.35))]  # fmt: skip
    (m / "A.events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (m / "B.events.jsonl").write_text(json.dumps(_usage("B", 0.0) | {"session_id": "b"}) + "\n")
    p = arena_pack.pack_match(m, tmp_path / "o", REL)
    r13 = checks(arena_validate.validate(p.bundle_dir, REL, submission=False))["R13"]
    assert r13[0] is False and "$0.6500" in r13[1]
