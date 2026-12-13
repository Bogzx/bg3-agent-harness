# pyright: basic
"""Arena players play from the tag community-arena-v1 (14e61c9f) and may submit with a later checkout's `bg3bench
submit` (SUBMIT-ARENA.md: main's submit guides the YouTube step). fixtures/arena/community-arena-v1-pairing.tar.gz is
a finished pairing as the tag's own code wrote it: `pairing_dir` of the tag's test_community_arena_paths.py, run in a
checkout of the tag (play.py arena's files as that tag's tests say it leaves them, with each match's ticket.json; not
a live game's). This checkout's submit must still pack, validate and send both of its matches."""

from __future__ import annotations

import tarfile
from pathlib import Path

from test_community_arena_paths import URL1, URL2, deps_for, submit  # pyright: ignore[reportMissingImports]

PAIRING = Path(__file__).resolve().parent / "fixtures" / "arena" / "community-arena-v1-pairing.tar.gz"
TICKETS = ["11111111-2222-4333-8444-555555555551", "11111111-2222-4333-8444-555555555552"]  # its ticket.json ids


def test_a_pairing_the_tags_code_recorded_is_packed_validated_and_sent_match_by_match(tmp_path):
    sessions = tmp_path / "runtime" / "sessions"
    with tarfile.open(PAIRING) as tf:
        tf.extractall(sessions, filter="data")
    sites, deps = deps_for(tmp_path)
    rc, out = submit(tmp_path, deps, sessions / "p")
    assert rc == 0 and "Then pass --video m1=" in out and "Then pass --video m2=" in out
    rc, out = submit(tmp_path, deps, sessions / "p", "--video", URL1, "--video", URL2)
    assert rc == 0, out
    assert out.count("local validation accepted") == 2
    assert "p~m1: uploaded, submission sub-1." in out and "p~m2: uploaded, submission sub-2." in out
    assert {t: len(s.posts) for t, s in sites.items()} == dict.fromkeys(TICKETS, 1)
