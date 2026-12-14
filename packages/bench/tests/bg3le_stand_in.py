"""A test can't hold the release's bg3le (57 MB, and a run hashes the library's own bytes), so a library whose bytes
are RELEASED + <sha256> (test_matrix_cli.fake_game writes them) reads as that sha256; any other library is hashed.
conftest.py puts installed in place of bg3bench.bg3le_pin.installed for every bench test."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from bg3bench import bg3le_pin

RELEASED = b"test stand-in for the release's bg3le of sha256 "
_real = bg3le_pin.installed


def installed(repo: Path, environ: Mapping[str, str]) -> tuple[Path, str | None]:
    lib, sha = _real(repo, environ)
    if lib.is_file() and (data := lib.read_bytes()).startswith(RELEASED):
        return lib, data.removeprefix(RELEASED).decode()
    return lib, sha
