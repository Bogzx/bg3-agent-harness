"""A test can't hold the release's bg3le (57 MB, and a run hashes the library's own bytes), so a library whose bytes
are RELEASED + <sha256> (test_matrix_cli.fake_game writes them) reads as that sha256; any other library is hashed.
While a release's pin is a TODO- placeholder (bench-v0.13 until its live checks), no library can be its bg3le, so
release_sha256 gives PIN in its place. conftest.py puts both in place of bg3bench.bg3le_pin's for every bench test;
test_bg3le_pin.py's placeholder test and test_the_suite_pins_a_bg3le read the real ones."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from bg3bench import bg3le_pin

RELEASED = b"test stand-in for the release's bg3le of sha256 "
PIN = "5" * 64  # the stand-in for a placeholder pin
_real = bg3le_pin.installed
_real_release = bg3le_pin.release_sha256


def release_sha256(path: Path) -> str | None:
    sha = _real_release(path)
    return PIN if bg3le_pin.placeholder(sha) else sha


def installed(repo: Path, environ: Mapping[str, str]) -> tuple[Path, str | None]:
    lib, sha = _real(repo, environ)
    if lib.is_file() and (data := lib.read_bytes()).startswith(RELEASED):
        return lib, data.removeprefix(RELEASED).decode()
    return lib, sha
