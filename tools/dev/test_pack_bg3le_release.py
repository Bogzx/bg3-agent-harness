#!/usr/bin/env python3
"""tools/dev/pack_bg3le_release.py on a fake build: the package `fetch` installs carries every licence text.

Run: uv run pytest tools/dev/test_pack_bg3le_release.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_bg3le_release as rel
from bg3harness import bg3le_prebuilt as pb

LIB = b"\x7fELF a fake libbg3le"
WANT = hashlib.sha256(LIB).hexdigest()


@pytest.fixture
def build(tmp_path: Path) -> Path:
    """A build folder `pack` takes (this checkout's patches) and, beside it, the licence folder."""
    dist, sdl = tmp_path / "build" / "bg3le" / "dist", tmp_path / "build" / "bg3sdl"
    dist.mkdir(parents=True)
    sdl.mkdir()
    (dist / "libbg3le.so").write_bytes(LIB)
    (dist / "bg3lua").write_bytes(b"#!/bin/sh\n")
    (sdl / "libbg3sdl.so").write_bytes(b"\x7fELF a fake shim")
    patches = [f"patch: {p['name']} {p['sha256'][:16]}" for p in pb.patch_list(pb.bg3le_buildinfo.PATCHES)]
    (dist / "BUILDINFO").write_text("\n".join(["bg3le commit: 3728a68ef4a9", *patches, f"sha256: {WANT}"]) + "\n")
    (tmp_path / "lic").mkdir()
    for name in rel.LICENSES:
        (tmp_path / "lic" / name).write_text(f"the licence of {name}\n")
    return tmp_path


def run(tmp: Path, out: str = "out", want: str = WANT) -> int:
    argv = ["--licenses", str(tmp / "lic"), "--want", want, "--build", str(tmp / "build"), "--out", str(tmp / out)]
    return rel.main(argv)


def test_fetch_installs_the_package_with_every_licence_and_two_packs_are_the_same_bytes(build: Path):
    assert (run(build), run(build, "again")) == (0, 0)
    (a,), (b,) = (build / "out").iterdir(), (build / "again").iterdir()
    assert a.name == b.name and a.read_bytes() == b.read_bytes()
    dist, sha = build / "clone" / "build" / "bg3le" / "dist", hashlib.sha256(a.read_bytes()).hexdigest()
    pb.fetch(a.as_uri(), sha, dist, pb.bg3le_buildinfo.PATCHES)
    assert pb.verify(dist, pb.bg3le_buildinfo.PATCHES) == []
    installed = json.loads((dist / pb.MANIFEST).read_text())["licenses"]
    assert installed == {n: f"the licence of {n}\n" for n in rel.LICENSES}


def test_what_would_not_count_or_not_be_licensed_or_names_a_home_folder_is_refused(build: Path, capsys):
    assert run(build, want="0" * 64) == 1 and "its runs would not count" in capsys.readouterr().err
    zstd = build / "lic" / "zstd.txt"
    zstd.write_text(" \n")
    assert run(build) == 1 and "empty licence file: zstd.txt" in capsys.readouterr().err
    zstd.unlink()
    assert run(build) == 1 and "zstd.txt" in capsys.readouterr().err
    zstd.write_text("BSD\n")
    (build / "build" / "bg3sdl" / "libbg3sdl.so").write_bytes(b"\x7fELF /home/" + b"someone/src\0")
    assert run(build) == 1 and "libbg3sdl.so names a home folder" in capsys.readouterr().err
    assert not (build / "out").exists()
