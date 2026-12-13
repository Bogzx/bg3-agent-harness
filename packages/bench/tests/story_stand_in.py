"""A test can't hold a published start save (its .lsv is megabytes of game data), so a Story folder's .lsv whose bytes
are PUBLISHED + <sha1> (test_matrix_cli.ready writes them) reads as that sha1; any other .lsv is hashed. conftest.py
puts lsv_sha1 in place of saves.DirStory.lsv_sha1 for every bench test."""

from __future__ import annotations

from bg3bench import saves

PUBLISHED = b"test stand-in for the published .lsv of sha1 "
_real = saves.DirStory.lsv_sha1


def lsv_sha1(self: saves.DirStory, folder: str) -> str | None:
    found = [p for p in (self.root / folder).glob("*.lsv") if p.is_file()]
    if len(found) == 1 and (data := found[0].read_bytes()).startswith(PUBLISHED):
        return data.removeprefix(PUBLISHED).decode()
    return _real(self, folder)
