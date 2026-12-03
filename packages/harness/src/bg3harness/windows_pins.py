"""What a release's `platform_pins.windows` holds (release.v1 schema), measured on the Windows machine:

    uv run --locked python -m bg3harness.windows_pins [--game DIR] [--out pins.json]

Each value comes from the same function a Windows run's manifest uses, so a release made from this output matches
the runs that machine plays (bg3bench validate P02 compares them):

- game_build: bg3harness.game_fingerprint.machine_build (the appmanifest's buildid when it is the pinned one, else
  the pinned build when the files match its "<build>/windows" fingerprint), as runner.run_host's pins.
- extender_digest: bg3harness.platform_pin.bg3se_pin (bin/ScriptExtenderUpdaterConfig.json TargetResourceDigest;
  its TargetVersion is printed beside it).
- game_exe_sha256: bg3harness.platform_pin.game_exe (bin/bg3.exe, or $BG3AI_GAME_EXE).
- mod_sha1: bg3harness.pins.tree_digest over the repo's mod/ hashed as runner.codewatch.mod_tree_hashes hashes
  runtime/mod-live (the runner's copy of mod/).
- code_sha1: bg3harness.pins.code_digest (git blobs at HEAD, so line ends in the checkout don't change it).
- parity: "unchecked" until the parity test passes (then a person sets "verified").

Also printed: the install's fingerprint under its game_fingerprints.json key (bg3harness.game_fingerprint.make), the
sha256 of the BG3AI.pak the game loads (<profile>/Mods/BG3AI.pak), and `problems`: anything that makes the pins
unusable (a value it couldn't read, mod/ files with CRLF line ends: a Windows checkout with core.autocrlf, whose
mod_sha1 is not the Linux checkout's). Exit 0 when there are none, 1 otherwise. Read-only; stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from bg3harness import game_fingerprint, platform_pin, steam_paths
from bg3harness import pins as hpins
from bg3harness.runner import codewatch

REPO = game_fingerprint.REPO
PAK = Path("Mods") / "BG3AI.pak"


def _sha256(path: Path) -> str | None:
    try:
        return platform_pin._sha256_file(path)  # pyright: ignore[reportPrivateUsage]
    except OSError:
        return None


def crlf_files(root: Path) -> list[str]:
    """The files under root with a CRLF line end (relative paths)."""
    hashes = codewatch.mod_tree_hashes(root)
    return [rel for rel in sorted(hashes) if b"\r\n" in (root / rel).read_bytes()]


def measure(
    repo: Path = REPO,
    env: Mapping[str, str] = os.environ,
    platform: str = sys.platform,
    git: Callable[..., str | None] = hpins._git,  # pyright: ignore[reportPrivateUsage]
) -> dict[str, Any]:
    """The pins, the fingerprint, the installed pak and the problems (see the module doc)."""
    game = steam_paths.game_dir(env)  # pyright: ignore[reportUnknownMemberType]
    build, how = game_fingerprint.machine_build(env, repo)
    ext = platform_pin.bg3se_pin(game)
    exe = platform_pin.game_exe(game, platform_pin.os_name(platform), env)
    mod = repo / "mod"
    mod_hashes = codewatch.mod_tree_hashes(mod)
    pins: dict[str, Any] = {
        "game_build": build or None,
        "extender_digest": ext["digest"],
        "game_exe_sha256": exe["sha256"] if exe else None,
        "mod_sha1": hpins.tree_digest(mod_hashes) if mod_hashes else None,
        "code_sha1": hpins.code_digest(repo, git),  # pyright: ignore[reportUnknownMemberType]
        "parity": "unchecked",
    }
    problems = [f"no {k} ({why})" for k, why in (
        ("game_build", f"appmanifest and fingerprint under {game}"),
        ("extender_digest", f"TargetResourceDigest in {game / platform_pin.SE_UPDATER_CONFIG}"),
        ("game_exe_sha256", str(game / (env.get("BG3AI_GAME_EXE") or platform_pin.EXES["windows"]))),
        ("mod_sha1", f"files under {mod}"),
        ("code_sha1", f"git in {repo}"),
    ) if pins[k] is None]  # fmt: skip
    if crlf := crlf_files(mod):
        problems.append(f"{len(crlf)} mod/ files have CRLF line ends (e.g. {crlf[0]}): this checkout's mod_sha1 is not "
                        "the Linux one; `git config core.autocrlf false`, then check mod/ out again")  # fmt: skip
    files = game_fingerprint.default_files(game, platform)
    try:
        fingerprint: dict[str, Any] | None = game_fingerprint.make(game, files)
    except OSError as e:
        fingerprint = None
        problems.append(f"no fingerprint: {e}")
    pak = steam_paths.profile_dir(env) / PAK
    return {
        "platform_pins": {"windows": {k: v for k, v in pins.items() if v is not None}},
        "game_build_by": how,
        "extender_version": ext["version"],
        "fingerprint": {game_fingerprint.pin_key(build, platform): fingerprint} if build and fingerprint else None,
        "mod_pak": {"path": str(pak), "sha256": _sha256(pak)},
        "problems": problems,
    }


def main(argv: list[str] | None = None, env: Mapping[str, str] = os.environ) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game", type=Path, help="the game dir (default: $BG3_DIR, else the Steam library's)")
    ap.add_argument("--repo", type=Path, default=REPO, help="the checkout whose mod/ and code are pinned")
    ap.add_argument("--out", type=Path, help="also write the JSON here")
    a = ap.parse_args(argv)
    env = {**env, "BG3_DIR": str(a.game)} if a.game else env
    got = measure(a.repo, env)
    text = json.dumps(got, indent=1)
    print(text)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    return 1 if got["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
