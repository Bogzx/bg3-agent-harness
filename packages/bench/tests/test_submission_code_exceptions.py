# pyright: basic
"""bg3bench.submission.validate P02 with suite.json `code`: a code_sha1 other than the release's pin counts only when
listed under the run's suite with its exception (split from test_submission_validate.py for the 1000-line cap)."""

from __future__ import annotations

import json

from bg3bench import suite
from bg3bench.submission import validate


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
