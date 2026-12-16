# pyright: basic
"""What one run plays with: the game build, bg3le, the mod and the repo (moved from bg3bench.pins, which adds the
harness, bench and suite versions on top and re-exports these). The bench's LiveRunHost records them at every run's
start (runner/run_host.py machine_pins), so a matrix run's manifest carries the same pins as a legacy series run's.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bg3harness import platform_pin

# Repo paths whose working-tree state a run plays with (runtime/, playthroughs/ and docs are not code).
CODE_PATHS = (
    "runner",
    "bridge",
    "mod",
    "play",
    "tools",
    "patches",
    "memory-template",
    "packages/harness/src",
    "uv.lock",
)
# The code a run plays with besides the mod (pinned on its own): the bg3 tools, the runner and harness, the agent's
# text and knowledge files, the pi client and the locked Python deps, and the recorded game fingerprints a run's
# game_build is checked against (game_fingerprint.PINS: an edited copy would record another executable as the pinned
# build). Its tests are left out. code_sha1 hashes their committed blobs; a run whose tree differs from its commit is
# dirty (CODE_PATHS covers them all).
CODE_TREE = (
    "bridge/src",
    "runner",
    "packages/harness/src",
    "play",
    "tools/pi",
    "uv.lock",
    "tools/dev/game_fingerprints.json",
)


def _git(cwd: Path, *args: str) -> str | None:
    try:
        p = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def buildinfo(text: str) -> dict:
    """build/bg3le/dist/BUILDINFO (tools/build_bg3le.sh): the upstream commit, the binary's sha256, the patches."""
    out: dict = {"patches": []}
    for ln in text.splitlines():
        k, _, v = ln.partition(":")
        k, v = k.strip(), v.strip()
        if k == "bg3le commit":
            out["commit"] = v
        elif k == "sha256":
            out["sha256"] = v
        elif k == "patch":
            out["patches"].append(v)
    return out


def mod_version(meta_lsx: str) -> str | None:
    """The mod's meta.lsx Version64 as major.minor.revision.build (Larian's bit layout), or None."""
    m = re.search(r'id="Version64"[^>]*value="(\d+)"', meta_lsx)
    if not m:
        return None
    v = int(m.group(1))
    return f"{v >> 55}.{(v >> 47) & 0xFF}.{(v >> 31) & 0xFFFF}.{v & 0x7FFFFFFF}"


def tree_digest(hashes: dict[str, str]) -> str:
    """One sha1 over a {relative path: sha1} tree (play.py mod_tree_hashes)."""
    return hashlib.sha1("".join(f"{k}\0{v}\n" for k, v in sorted(hashes.items())).encode()).hexdigest()


def _is_test(path: str) -> bool:
    parts = path.split("/")
    return "tests" in parts[:-1] or parts[-1].startswith("test_")


def code_digest(repo: Path, git=_git) -> str | None:
    """tree_digest over CODE_TREE's files at HEAD (their git blob sha1s), tests left out; None without git."""
    out = git(repo, "ls-tree", "-r", "HEAD", "--", *CODE_TREE)
    if out is None:
        return None
    blobs = {}
    for line in out.splitlines():
        meta, _, path = line.partition("\t")
        kind_sha = meta.split()
        if len(kind_sha) == 3 and kind_sha[1] == "blob" and path and not _is_test(path):
            blobs[path] = kind_sha[2]
    return tree_digest(blobs) if blobs else None


def repo_pin(repo: Path, git=_git) -> dict:
    """The repo commit and whether the code paths differ from it (tracked edits or untracked files); diff: a sha1 of
    `git diff HEAD` plus the untracked names over CODE_PATHS, so two dirty trees with different edits differ;
    code_sha1: code_digest, what a release pins (bg3bench P02)."""
    head = (git(repo, "rev-parse", "HEAD") or "").strip() or None
    status = git(repo, "status", "--porcelain", "--", *CODE_PATHS)
    diff = git(repo, "diff", "HEAD", "--", *CODE_PATHS)
    dirty = bool(status and status.strip()) if status is not None else None
    untracked = "".join(ln for ln in (status or "").splitlines(True) if ln.startswith("??"))
    return {
        "commit": head,
        "dirty": dirty,
        "diff": hashlib.sha1(((diff or "") + untracked).encode()).hexdigest()[:16] if dirty else None,
        "code_sha1": code_digest(repo, git),
    }


def bg3le_pin(dist: Path, source: Path, git=_git, lib: Path | None = None) -> dict:
    """bg3le as the game loads it: the built binary's sha256 (of lib's bytes, default dist/libbg3le.so: never
    BUILDINFO's line, which a copied BUILDINFO beside another library would carry), BUILDINFO's upstream commit and
    the patches built in, and the source tree's `git describe --dirty` (third_party/bg3le carries local changes past
    its pinned tag: local_changes)."""
    try:
        info = buildinfo((dist / "BUILDINFO").read_text(errors="replace", encoding="utf-8"))
    except OSError:
        info = {"patches": []}
    try:
        sha = hashlib.sha256((lib or dist / "libbg3le.so").read_bytes()).hexdigest()
    except OSError:
        sha = None
    desc = (git(source, "describe", "--tags", "--dirty", "--always") or "").strip() or None
    return {
        "source": desc,
        "local_changes": desc.endswith("-dirty") if desc else None,
        "commit": info.get("commit"),
        "sha256": sha,
        "patches": len(info["patches"]),
    }


def run_pins(
    repo: Path,
    game_build: str,
    dist: Path,
    mod_meta: Path,
    mod_hashes: dict[str, str],
    git: Callable[..., str | None] = _git,
    game: Path | None = None,
    lib: Path | None = None,
) -> dict[str, Any]:
    """The BG3 Steam buildid, bg3le, the mod (version + tree sha1) and the repo; no versions (the bench adds them:
    bg3bench.pins.version_pins). With the game dir, also the platform (bg3harness.platform_pin.describe: OS, extender,
    game executable, host id)."""
    try:
        ver = mod_version(mod_meta.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        ver = None
    bg3le = bg3le_pin(dist, repo / "third_party" / "bg3le", git, lib)
    out: dict[str, Any] = {
        "game_build": game_build or None,
        "bg3le": bg3le,
        "mod": {"version": ver, "sha1": tree_digest(mod_hashes) if mod_hashes else None},
        "repo": repo_pin(repo, git),
    }
    if game is not None:
        out["platform"] = platform_pin.describe(game, bg3le)
    return out
