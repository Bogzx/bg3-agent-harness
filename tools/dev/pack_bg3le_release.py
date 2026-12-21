#!/usr/bin/env python3
"""Pack the prebuilt bg3le a release publishes: tools/bg3le_prebuilt.py's package with every licence text inside.

    python3 tools/dev/pack_bg3le_release.py --licenses DIR --want SHA256 [--build DIR] [--out DIR]

libbg3le.so holds code of the projects in LICENSES, whose licences ask for their notice in every copy. The texts go in
PREBUILT.json as `licenses` ({name: text}), so `bg3le_prebuilt.py fetch` installs them beside the library; DIR holds
one file per name. --want is the release's bg3le_sha256 (packages/bench/releases/<suite>.json): a run played with
another library doesn't count. A file that names a home folder is refused: strip the shim's debug info first
(`strip -g build/bg3sdl/libbg3sdl.so`). Upload the package as a release asset and put its URL and the printed sha256
in patches/bg3le-prebuilt.toml (docs/RELEASING.md).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages" / "harness" / "src"))
from bg3harness import bg3le_prebuilt as pb

# What libbg3le.so is built from (third_party/bg3le/tools/package.sh's list, plus zstd) and the shim's SDL headers
LICENSES = (
    "bg3le.txt",
    "bg3se.txt",
    "abseil.txt",
    "glm.txt",
    "imgui.txt",
    "libcxx.txt",
    "libcxxabi.txt",
    "lua.txt",
    "lz4.txt",
    "optick.txt",
    "protobuf.txt",
    "rapidjson.txt",
    "sdl2.txt",
    "tinycrypt.txt",
    "vulkan-headers.md",
    "zstd.txt",
)
HOME = re.compile(rb"/(?:home|Users)/[^/\0]+/")


def add_licenses(package: bytes, licenses: dict[str, str]) -> bytes:
    """The package with `licenses` in its manifest, as reproducible as pack's own (sorted keys, mtime 0, uid 0)."""
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as src,
        gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as dst,
    ):
        for m in src.getmembers():
            f = src.extractfile(m)
            assert f is not None  # pack writes regular files only
            data = f.read()
            if m.name == pb.MANIFEST:
                doc = {**json.loads(data), "licenses": licenses}
                data = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode()
                m.size = len(data)
            dst.addfile(m, io.BytesIO(data))
    return out.getvalue()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--licenses", type=Path, required=True)
    ap.add_argument("--want", required=True)
    ap.add_argument("--build", type=Path, default=pb.bg3le_buildinfo.REPO / "build")
    ap.add_argument("--out", type=Path, default=None, help="default: the build folder's bg3le/")
    a = ap.parse_args(argv)
    dist = a.build / "bg3le" / "dist"
    try:
        texts = {n: (a.licenses / n).read_text(encoding="utf-8") for n in LICENSES}
        empty = [n for n, t in texts.items() if not t.strip()]
        if empty:
            raise pb.PrebuiltError(f"empty licence file: {', '.join(empty)}")
        got = pb.sha256_file(dist / "libbg3le.so")
        if got != a.want:
            raise pb.PrebuiltError(f"libbg3le.so is {got}, not the release's {a.want}: its runs would not count")
        named = [n for n in pb.FILES if HOME.search(pb.place(dist, n).read_bytes())]
        if named:
            raise pb.PrebuiltError(f"{', '.join(named)} names a home folder: strip its debug info (strip -g) first")
        path, _ = pb.pack(dist, pb.bg3le_buildinfo.PATCHES, a.out or a.build / "bg3le")
        path.write_bytes(add_licenses(path.read_bytes(), texts))
    except (pb.PrebuiltError, OSError) as e:
        print(f"pack_bg3le_release: {e}", file=sys.stderr)
        return 1
    print(f"{path}\nsha256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
