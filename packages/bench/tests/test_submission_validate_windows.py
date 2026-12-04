# pyright: basic
# ruff: noqa: F811  (the tests take test_submission_validate's good fixture by name)
"""bg3bench.submission.validate on a run played on Windows (pins.platform os windows, bg3se): P02 holds it to the
release's platform_pins.windows, P03 flags it until parity is verified, and a Linux bundle's verdict is unchanged.
Split from test_submission_validate.py for the 1000-line cap; the bundles are its good fixtures.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from test_submission_validate import PINS, edit_json, good, rehash, run  # noqa: F401  # pyright: ignore[reportUnusedImport]

from bg3bench.submission import codes, validate

WIN_PINS = {"game_build": PINS["game_build"], "extender_digest": "d" * 64, "mod_sha1": PINS["mod_sha1"]}


def on_windows(bdir: Path, digest: str = "d" * 64) -> None:
    """The bundle's run as one played on Windows with bg3se (pins.platform), re-hashed."""
    plat = {
        "os": "windows",
        "extender": {"name": "bg3se", "version": "33", "digest": digest},
        "game_exe": {"path": "bin/bg3.exe", "sha256": "e" * 64},
        "host": None,
    }
    edit_json(bdir, "manifest.json", lambda m: m["pins"].update(platform=plat))
    rehash(bdir)


def row(v: validate.Verdict, code: str) -> validate.Result | None:
    return next((r for r in v.checks if r.code == code), None)


def test_a_linux_bundle_has_no_p03_row_and_the_same_verdict(good):
    """A Linux run (no pins.platform, or an explicit linux one): P03 isn't run, the verdict is as before it existed."""
    bdir, release = good
    v = run(bdir, release)
    assert v.accepted and row(v, "P03") is None and v.flags == []
    plat = {
        "os": "linux",
        "extender": {"name": "bg3le", "version": None, "digest": None},
        "game_exe": None,
        "host": None,
    }
    edit_json(bdir, "manifest.json", lambda m: m["pins"].update(platform=plat))
    rehash(bdir)
    w = run(bdir, dataclasses.replace(release, platform_pins={"windows": WIN_PINS | {"parity": "unchecked"}}))
    assert w.accepted and row(w, "P03") is None and [r.code for r in w.checks] == [r.code for r in v.checks]


def test_a_linux_bundle_that_stops_early_has_no_p03_skip_row(good):
    """REVIEW-parity S3: an early exit (here F01) lists the checks it skipped; P03 isn't one of them on Linux."""
    bdir, release = good
    (bdir / "facts.jsonl").unlink()
    v = run(bdir, release)
    f01, p02 = row(v, "F01"), row(v, "P02")
    assert not v.accepted and f01 is not None and not f01.ok
    assert p02 is not None and p02.ok is None  # the rest are skip rows
    assert row(v, "P03") is None


def test_a_windows_bundle_without_windows_pins_is_not_a_counted_run(good):
    bdir, release = good
    on_windows(bdir)
    for rel in (release, dataclasses.replace(release, platform_pins={"windows": None})):
        v = run(bdir, rel)
        p02 = row(v, "P02")
        assert not v.accepted and p02 is not None and p02.ok is False
        assert p02.detail == f"no Windows pins in {release.suite}: not a counted run"


def test_a_windows_bundle_with_unchecked_parity_is_listed_with_a_flag(good):
    bdir, release = good
    on_windows(bdir)
    v = run(bdir, dataclasses.replace(release, platform_pins={"windows": WIN_PINS | {"parity": "unchecked"}}))
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is not True]
    p02, p03 = row(v, "P02"), row(v, "P03")
    assert p02 is not None and p02.ok is True and p03 is not None and p03.ok is False
    assert v.flags == ["parity_unchecked"]
    assert [r.code for r in v.checks] == [c.code for c in codes.CHECKS if c.code in {r.code for r in v.checks}]


def test_a_windows_bundle_with_verified_parity_counts_like_linux(good):
    bdir, release = good
    on_windows(bdir)
    v = run(bdir, dataclasses.replace(release, platform_pins={"windows": WIN_PINS | {"parity": "verified"}}))
    p03 = row(v, "P03")
    assert v.accepted and p03 is not None and p03.ok is True and v.flags == []


def test_a_windows_bundle_on_another_bg3se_build_fails_p02(good):
    bdir, release = good
    on_windows(bdir, digest="f" * 64)
    v = run(bdir, dataclasses.replace(release, platform_pins={"windows": WIN_PINS | {"parity": "verified"}}))
    p02 = row(v, "P02")
    assert not v.accepted and p02 is not None and p02.detail == "Windows pins differ from the release: extender_digest"
    # a pinned executable must match too
    rel = dataclasses.replace(
        release, platform_pins={"windows": WIN_PINS | {"parity": "verified", "game_exe_sha256": "0" * 64}}
    )
    on_windows(bdir)
    p02 = row(run(bdir, rel), "P02")
    assert p02 is not None and p02.detail == "Windows pins differ from the release: game_exe_sha256"


def test_bench_v012s_windows_runs_pass_p02_with_either_renderers_exe():
    """Amendment 16:27 (FROM-main-10-exe-hashes.md): a Windows run pins the exe its renderer starts, bin/bg3.exe for
    Vulkan or bin/bg3_dx11.exe for DX11 (build 25605617, both read on the Windows machine). release.v1 holds one
    game_exe_sha256, so bench-v0.12 pins none; the game build and the bg3se digest pin the install."""
    import json

    from bg3bench.submission import platform_checks, release

    doc = json.loads((release.RELEASES / "bench-v0.12.json").read_text(encoding="utf-8"))
    rel = validate.Release.from_json(doc)
    win = doc["platform_pins"]["windows"]
    for exe, sha in (
        ("bin/bg3.exe", "e37dacd2fe5e9b781e44de7220266b9228f23f52c20f73099e9facb2e62ecda0"),
        ("bin/bg3_dx11.exe", "6fa3cd43e1ade63c49d7ab9d82231f6e60ff5fc906db62c1be76cd926f37af00"),
    ):
        man = {
            "pins": {
                "game_build": win["game_build"],
                "mod": {"sha1": win["mod_sha1"]},
                "repo": {"dirty": False, "code_sha1": win["code_sha1"]},
                "platform": {
                    "os": "windows",
                    "extender": {"name": "bg3se", "version": "33", "digest": win["extender_digest"]},
                    "game_exe": {"path": exe, "sha256": sha},
                    "host": None,
                },
            }
        }
        assert platform_checks.p02_platform(man, rel, "windows") == (True, ""), exe
