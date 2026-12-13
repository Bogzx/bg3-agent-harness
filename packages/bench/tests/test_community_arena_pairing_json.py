# pyright: basic
"""`bg3bench submit` on a pairing dir whose pairing.json it can't read or isn't a v1 pairing: it refuses, says what the
file holds, and its next: step names the played match folders beside the dir (#191, review-191 F2 and F3)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_community_arena_paths import deps_for, pairing_dir, submit  # pyright: ignore[reportMissingImports]

from bg3bench import arena_play

V1 = arena_play.PAIRING_SCHEMA
PAIRING_TEXT = json.dumps({"schema": V1, "matches": {"m1": "p~m1", "m2": "p~m2"}})


@pytest.mark.parametrize(
    "text, found",
    [
        (json.dumps({"schema": "bg3bench.arena_pairing.v0", "matches": {}}), "a 'bg3bench.arena_pairing.v0' file"),
        (json.dumps({"matches": {}}), "a JSON object with no schema"),
        (PAIRING_TEXT[:30], "not JSON (Unterminated string"),
        ("not json", "not JSON (Expecting value"),
        ("", "not JSON (Expecting value"),
        (json.dumps(["p~m1", "p~m2"]), "a JSON array, not an object"),
        (json.dumps({"schema": V1}), f"a {V1} file without its matches"),
        (json.dumps({"schema": V1, "matches": ["p~m1"]}), f"a {V1} file without its matches"),
        (json.dumps({"schema": V1, "matches": {"m1": 1}}), f"a {V1} file without its matches"),
    ],
)
def test_submit_refuses_a_pairing_json_it_cant_read_and_says_what_it_found(tmp_path, capsys, text, found):
    sessions = pairing_dir(tmp_path)
    (sessions / "p" / "pairing.json").write_text(text, encoding="utf-8")
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    err = capsys.readouterr().err
    assert err.startswith(f"error: {sessions / 'p' / 'pairing.json'} is {found}")
    assert f"bg3bench submit reads a {V1} pairing.json, as bg3bench arena --pair writes it" in err
    assert "\nnext: submit one played match folder instead (p~m1, p~m2 beside it)" in err
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0  # the next: step works without the pairing.json


def test_submit_refuses_a_pairing_json_that_isnt_utf8(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    (sessions / "p" / "pairing.json").write_bytes(b"\xff\xfe{}")
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    assert "pairing.json is not JSON (" in capsys.readouterr().err


def test_submit_says_a_pairing_json_it_cant_open_is_not_readable(tmp_path, capsys, monkeypatch):
    # review-191 F2: a file it can't open (permissions) was reported as "not JSON"
    sessions = pairing_dir(tmp_path)
    real = Path.read_text

    def denied(self, *a, **k):
        if self.name == "pairing.json":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", denied)
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    err = capsys.readouterr().err
    assert "pairing.json is not readable ([Errno 13] Permission denied" in err
    assert "not JSON" not in err


def test_the_next_step_names_only_the_match_folders_beside_it(tmp_path, capsys):
    # review-191 F3: next: named p~m2 when only p~m1 was played
    sessions = pairing_dir(tmp_path, played=(1,))
    (sessions / "p" / "pairing.json").write_text("not json", encoding="utf-8")
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    assert "\nnext: submit one played match folder instead (p~m1 beside it)" in capsys.readouterr().err
    (sessions / "p~m1").rename(sessions / "q~m1")
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    err = capsys.readouterr().err
    assert "\nnext: play the pairing again from the arena release's tag (no p~m* match folder is beside it)" in err
