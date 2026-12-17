# pyright: basic
"""bg3bench.submission.validate P02 with suite.json `code` and `mod`: a code_sha1 or mod_sha1 other than the release's
pin counts only when listed under the run's suite with its exception (split from test_submission_validate.py for the
1000-line cap)."""

from __future__ import annotations

import json

import pytest

from bg3bench import suite
from bg3bench.submission import codes, release, validate

# the code_sha1 bench-v0.11's published runs cite (its release's pin until #136)
PUBLISHED_V011_CODE = "64be8d5f08a97375b1d9da55388936cc7c12a462"


def test_p02_takes_a_code_sha1_suite_json_lists_under_the_suite_with_its_exception(tmp_path, monkeypatch):
    # owner 2026-11-21 (D292): bench-v0.11's dev1 replays of 2026-11-21 play at W, the release's code with the
    # recorder's heat stop removed; suite.json `code` lists W's code_sha1 under bench-v0.11 with why, and P02 takes it
    # for that suite only
    game = {"game_build": "1", "bg3le_sha256": "b" * 64, "mod_sha1": "c" * 40}
    repo = {"commit": "abc", "dirty": False, "code_sha1": "d" * 40}
    man = {"pins": {"game_build": "1", "bg3le": {"sha256": "b" * 64}, "mod": {"sha1": "c" * 40}, "repo": repo}}
    rel = validate.Release("bench-v0.11", {}, {**game, "code_sha1": "e" * 40}, {}, {})
    why = "bench-v0.11's code with the recorder's heat stop removed, for the dev1 replays of 2026-11-21"

    def p02(code: dict, m: dict = man) -> validate.Outcome:
        path = tmp_path / "suite.json"
        path.write_text(json.dumps({"versions": {}, "code": code}))
        monkeypatch.setattr(suite, "PINS", path)
        return validate._guarded(validate.p02_pins, m, rel)

    for code in ({}, {"bench-v0.10": {"d" * 40: why}}, {"bench-v0.11": {"f" * 40: why}}):
        ok, detail = p02(code)
        assert not ok and "the code differs from the release's" in detail, code
    assert p02({"bench-v0.11": {"d" * 40: why}}) == (True, "")
    for bad, msg in (
        ({"d" * 40: " "}, "no exception"),
        ({"d" * 40: None}, "no exception"),
        ({"D" * 40: why}, "not a code_sha1"),
    ):
        ok, detail = p02({"bench-v0.11": bad})
        assert not ok and msg in detail, bad
    dirty = {**man, "pins": {**man["pins"], "repo": {**repo, "dirty": True}}}
    assert p02({"bench-v0.11": {"d" * 40: why}}, dirty) == (False, "the repo was dirty (or not recorded)")


def test_the_shipped_bench_v011_release_takes_the_code_its_published_runs_cite():
    # #136 (no GPU temperature limit) changed the harness code, so bench-v0.11's release pins a new code_sha1; the
    # published bench-v0.11 runs cite 64be8d5f, its pin until then, and the dev1 runs of 2026-11-21 cite 5ca81c59:
    # suite.json `code` keeps both valid, and any other code is still refused
    rel = validate.Release.from_json(json.loads(release.default_path("bench-v0.11").read_text(encoding="utf-8")))
    assert rel.suite == "bench-v0.11"
    pins = {"game_build": rel.pins["game_build"], "bg3le": {"sha256": rel.pins["bg3le_sha256"]}}
    pins["mod"] = {"sha1": rel.pins["mod_sha1"]}

    def p02(code: str) -> validate.Outcome:
        return validate.p02_pins({"pins": {**pins, "repo": {"commit": "abc", "dirty": False, "code_sha1": code}}}, rel)

    for code in (rel.pins["code_sha1"], PUBLISHED_V011_CODE, "5ca81c594bf058babae4b52496326e9dc8bae911"):
        assert p02(code) == (True, ""), code
    assert rel.pins["code_sha1"] != PUBLISHED_V011_CODE
    assert p02("f" * 40)[0] is False


# the mod_sha1 bench-v0.11's published runs cite (its release's pin until the long_rest Book-page refusal)
PUBLISHED_V011_MOD = "90fc1070a0b3ea1ddbf292fe0ec7881222d54bad"


def test_p02_takes_a_mod_sha1_suite_json_lists_under_the_suite_with_its_exception(tmp_path, monkeypatch):
    game = {"game_build": "1", "bg3le_sha256": "b" * 64, "code_sha1": "d" * 40}
    repo = {"commit": "abc", "dirty": False, "code_sha1": "d" * 40}
    man = {"pins": {"game_build": "1", "bg3le": {"sha256": "b" * 64}, "mod": {"sha1": "c" * 40}, "repo": repo}}
    rel = validate.Release("bench-v0.11", {}, {**game, "mod_sha1": "e" * 40}, {}, {})
    why = "bench-v0.11's mod as its runs played it"

    def p02(mod: dict) -> validate.Outcome:
        path = tmp_path / "suite.json"
        path.write_text(json.dumps({"versions": {}, "mod": mod}))
        monkeypatch.setattr(suite, "PINS", path)
        return validate._guarded(validate.p02_pins, man, rel)

    for mod in ({}, {"bench-v0.10": {"c" * 40: why}}, {"bench-v0.11": {"f" * 40: why}}):
        assert p02(mod) == (
            False,
            f"pins differ from the release: mod_sha1 (this run {'c' * 8}, the suite {'e' * 8})",
        ), mod
    assert p02({"bench-v0.11": {"c" * 40: why}}) == (True, "")
    ok, detail = p02({"bench-v0.11": {"c" * 40: " "}})
    assert not ok and "no exception" in detail


def test_the_shipped_bench_v011_release_takes_the_mod_its_published_runs_cite():
    # the long_rest Book-page refusal changed the mod, so bench-v0.11's release pins a new mod_sha1; the published
    # bench-v0.11 runs cite 90fc1070, its pin until then: suite.json `mod` keeps them valid, any other mod is refused
    rel = validate.Release.from_json(json.loads(release.default_path("bench-v0.11").read_text(encoding="utf-8")))
    assert rel.suite == "bench-v0.11"
    repo = {"commit": "abc", "dirty": False, "code_sha1": rel.pins["code_sha1"]}
    pins = {"game_build": rel.pins["game_build"], "bg3le": {"sha256": rel.pins["bg3le_sha256"]}, "repo": repo}

    def p02(mod: str) -> validate.Outcome:
        return validate.p02_pins({"pins": {**pins, "mod": {"sha1": mod}}}, rel)

    for mod in (rel.pins["mod_sha1"], PUBLISHED_V011_MOD):
        assert p02(mod) == (True, ""), mod
    assert rel.pins["mod_sha1"] != PUBLISHED_V011_MOD
    ok, detail = p02("f" * 40)
    assert not ok and detail.startswith(f"pins differ from the release: mod_sha1 (this run {'f' * 8}, the suite ")


def test_p02_names_both_values_of_each_pin_that_differs():
    """QA Q2-09: "pins differ from the release: game_build" named neither the suite's build nor the run's."""
    repo = {"commit": "abc", "dirty": False, "code_sha1": "d" * 40}
    man = {"pins": {"game_build": "25999999", "bg3le": {"sha256": "b" * 64}, "mod": {"sha1": "c" * 40}, "repo": repo}}
    rel = validate.Release("bench-v0.12", {}, {"game_build": "25605617", "bg3le_sha256": "b" * 64,
                                               "mod_sha1": "c" * 40, "code_sha1": "d" * 40}, {}, {})  # fmt: skip
    assert validate.p02_pins(man, rel) == (
        False, "pins differ from the release: game_build (this run 25999999, the suite 25605617)"
    )  # fmt: skip
    assert "game build" in codes.NEXT["P02"]


# bench-v0.12's code pins before this one: from c89f3a3c until the Windows new-user fixes (main from dce90c49 to
# da97fc0e), then from those until the pinned-code fixes (main from e4fd394e to 7d9ed0f3)
EARLIER_V012_CODES = ("d61932f9dc18c4a2435b78927f98a6460dcca1b0", "d27b20e60e4300907160d89e84d743547c568082")
# bench-v0.13's tag (and community-arena-v2's): its code pin until bench-v0.13.1 (#213, #214); bench-v0.13.1's tag
# (0ea3bb64): its code pin until bench-v0.13.2 (#220)
EARLIER_V013_CODES = ("a07b81eac349e8c8caeab9504de3fa278b968838", "09ad270a4eb934a502764665f4b45d747db491cf")


@pytest.mark.parametrize(("tag", "earlier"), [("bench-v0.12", EARLIER_V012_CODES), ("bench-v0.13", EARLIER_V013_CODES)])
def test_the_shipped_release_takes_the_code_earlier_clones_cite_on_windows_and_linux(tag: str, earlier: tuple):
    """P02 on Windows held repo.code_sha1 to platform_pins.windows only, so a Windows run from a clone of main at
    dce90c49..da97fc0e failed though suite.json `code` keeps d61932f9 valid for bench-v0.12, as Linux's P02 takes it.
    Any other code is still refused on both. bench-v0.13.1 and bench-v0.13.2 moved bench-v0.13's pin: a run from the tag
    bench-v0.13 (a07b81ea) or bench-v0.13.1 (09ad270a) still counts on both."""
    rel = validate.Release.from_json(json.loads(release.default_path(tag).read_text(encoding="utf-8")))
    win = (rel.platform_pins or {})["windows"]
    assert rel.suite == tag and not {*earlier} & {rel.pins["code_sha1"], win["code_sha1"]}
    linux = {"game_build": rel.pins["game_build"], "bg3le": {"sha256": rel.pins["bg3le_sha256"]}}
    linux["mod"] = {"sha1": rel.pins["mod_sha1"]}
    windows = {"game_build": win["game_build"], "mod": {"sha1": win["mod_sha1"]}}
    windows["platform"] = {
        "os": "windows",
        "extender": {"name": "bg3se", "version": "33", "digest": win["extender_digest"]},
        "game_exe": {"path": "bin/bg3.exe", "sha256": "e" * 64},
        "host": None,
    }

    def p02(pins: dict, code: str) -> validate.Outcome:
        return validate.p02_pins({"pins": {**pins, "repo": {"commit": "abc", "dirty": False, "code_sha1": code}}}, rel)

    for pins, pinned in ((linux, rel.pins["code_sha1"]), (windows, win["code_sha1"])):
        assert p02(pins, pinned) == (True, "")
        for code in earlier:
            assert p02(pins, code) == (True, ""), (code, pins.get("platform"))
        assert p02(pins, "f" * 40) == (False, f"the code differs from the release's (repo.code_sha1 {'f' * 40})")
