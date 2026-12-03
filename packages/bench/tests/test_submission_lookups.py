# pyright: basic
"""bg3bench.submission.lookups (X07's reference file, D02's near-copy index) and the validator CLI flags that feed
them, and E02's duration, to the checks: with the data given, D02, X07 and E02 run instead of reporting null."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_submission_validate import GOLD, VIDEO, env_of, good_run, release_for

from bg3bench.submission import lookups, pack, validate


def run(i: int, scenario: str = "s", model: str = "m", condition: str = "rules", **kw) -> dict:
    return {"run_id": f"r{i}", "scenario": scenario, "model": model, "condition": condition, "valid": True, **kw}


RESULTS = {
    "schema": 1,
    "suite": "bench-v0.11",
    "bench_tag": "bench-v0.11",
    "runs": [
        run(1, passed=True, t_pass_s=300.0),
        run(2, passed=True, t_pass_s=500.0),
        run(3, passed=False, t_pass_s=None),
        run(4, passed=True, t_pass_s=10.0, valid=False),  # an invalid run counts nowhere
        run(5, model="deepseek/deepseek-chat", passed=True, t_pass_s=200.0),
        run(6, scenario="gold", passed=None, score={"gain": 100}),
        run(7, scenario="gold", passed=None, score={"gain": 900}),
    ],
}


def test_build_reference_counts_valid_runs_per_cell_and_per_scenario():
    ref = lookups.build_reference(RESULTS, "ab" * 32)
    assert ref["schema"] == lookups.REFERENCE_SCHEMA and ref["suite"] == "bench-v0.11"
    assert ref["cells"]["s/m/rules"] == {
        "n": 3, "n_passed": 2, "pass_rate": 0.6667, "t_pass_min": 300.0, "t_pass_max": 500.0,
        "gain_min": None, "gain_max": None,
    }  # fmt: skip
    assert ref["scenarios"]["s/rules"]["n"] == 4 and ref["scenarios"]["s/rules"]["t_pass_min"] == 200.0
    gold = ref["cells"]["gold/m/rules"]
    assert gold["pass_rate"] is None and (gold["gain_min"], gold["gain_max"]) == (100.0, 900.0)


def test_build_reference_refuses_what_is_not_results_v1():
    with pytest.raises(ValueError, match="results.v1"):
        lookups.build_reference({"runs": []})


def test_reference_lookup_falls_back_to_the_scenario_for_a_model_we_never_ran():
    look = lookups.reference_lookup(lookups.build_reference(RESULTS))
    assert (look("s/deepseek/deepseek-chat/rules") or {}).get("n") == 1  # a slug with "/" still finds its cell
    assert (look("s/someones-finetune/rules") or {}).get("n") == 4  # scenario/condition over every verified model
    assert look("s/m/other") is None and look("nowhere/m/rules") is None
    with pytest.raises(ValueError):
        lookups.reference_lookup({"schema": "x"})


SEQ = [("move_to", json.dumps({"x": i, "y": i * 2})) for i in range(200)]


def test_fingerprints_find_a_copy_and_not_an_independent_run():
    fp = lookups.fingerprint(SEQ)
    assert fp is not None and len(fp) == lookups.HASHES
    assert lookups.fingerprint(list(SEQ)) == fp  # deterministic
    edited = lookups.fingerprint([*SEQ[:100], ("talk", "{}"), *SEQ[101:]])  # one call changed: still a copy
    other = lookups.fingerprint([("move_to", json.dumps({"x": i, "y": i * 3})) for i in range(200)])
    assert edited is not None and other is not None
    assert lookups.similarity(fp, edited) >= lookups.NEAR_COPY_AT
    assert lookups.similarity(fp, other) < 0.2
    assert lookups.fingerprint([]) is None and len(lookups.fingerprint(SEQ[:2]) or []) == lookups.HASHES


def test_near_copy_lookup_names_the_copied_entry():
    index = lookups.empty_index()
    index["entries"] = [
        {"id": "sub-a", "calls": 200, "minhash": lookups.fingerprint(SEQ)},
        {"id": "sub-none", "calls": 0, "minhash": None},
    ]
    look = lookups.near_copy_lookup(index)
    assert (look(SEQ) or "").startswith("a near-copy of submission sub-a (similarity 1.00)")
    assert look([("x", "{}")]) is None and look([]) is None
    with pytest.raises(ValueError):
        lookups.near_copy_lookup({**index, "k": 3})


@pytest.fixture
def gold(tmp_path) -> tuple[Path, validate.Release, Path]:
    d = good_run(tmp_path, GOLD)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    release = release_for(d)
    doc = {
        "schema": 1, "kind": "bg3bench.release", "about": "test", "suite": release.suite,
        "versions": release.versions, "pins": release.pins,
        "scenarios": {n: {**s, "save": None} for n, s in release.scenarios.items()}, "saves": [],
        "conditions": {
            c: {
                **e,
                "tools": {**e["tools"], "count": len(e["tools"]["names"])},
                "prompts": {k: {**p, "condition": "rules"} for k, p in e["prompts"].items()},
            }
            for c, e in release.conditions.items()
        },
    }  # fmt: skip
    (tmp_path / "release.json").write_text(json.dumps(doc))
    return bdir, release, tmp_path / "release.json"


def cli(bdir: Path, release_file: Path, capsys, *flags: str) -> tuple[int, dict]:
    code = validate.main([str(bdir), "--release", str(release_file), "--where", "job", *flags])
    return code, {c["code"]: c for c in json.loads(capsys.readouterr().out)["checks"]}


def test_the_validator_cli_runs_d02_x07_and_e02_when_given_their_data(gold, tmp_path, capsys):
    bdir, _, release_file = gold
    _, checks = cli(bdir, release_file, capsys)
    assert [checks[c]["ok"] for c in ("D02", "X07", "E02")] == [None, None, None]  # nothing given: today's nulls

    env = env_of(bdir)
    cell = env["attempt"]["cell"]
    ref = {"schema": lookups.REFERENCE_SCHEMA, "cells": {cell: {"t_pass_min": None, "gain_max": 1.0}}, "scenarios": {}}
    (tmp_path / "ref.json").write_text(json.dumps(ref))
    index = lookups.empty_index()
    index["entries"] = [lookups.near_copy_entry(bdir, "an-earlier-copy")]
    (tmp_path / "idx.json").write_text(json.dumps(index))
    span = json.loads((bdir / "render.json").read_text())
    span = span["video_end"] - span["video_start"]
    flags = ["--reference", str(tmp_path / "ref.json"), "--near-copy-index", str(tmp_path / "idx.json")]
    code, checks = cli(bdir, release_file, capsys, *flags, "--video-duration-s", str(span + 4))
    assert checks["X07"]["ok"] is False and "over twice the verified maximum" in checks["X07"]["detail"]
    assert checks["D02"]["ok"] is False and "an-earlier-copy" in checks["D02"]["detail"]
    assert checks["E02"]["ok"] is True
    assert code == 0  # D02 and X07 flag (review), they don't reject

    ref["cells"][cell]["gain_max"] = 1e9
    (tmp_path / "ref.json").write_text(json.dumps(ref))
    (tmp_path / "idx.json").write_text(json.dumps(lookups.empty_index()))
    _, checks = cli(bdir, release_file, capsys, *flags, "--video-duration-s", str(span))
    assert [checks[c]["ok"] for c in ("D02", "X07", "E02")] == [True, True, True]


@pytest.mark.parametrize(("off", "ok"), [(4.9, True), (-4.9, True), (5.1, False), (-15.0, False), (25.0, False)])
def test_e02_holds_the_youtube_duration_to_5_s_of_the_span(gold, capsys, off, ok):
    """CONTRACT.md: ±5 s (D22: YouTube durations are whole seconds; a share of the span would let a long video lose
    minutes). The GOLD fixture's span is 993 s."""
    bdir, _, release_file = gold
    r = json.loads((bdir / "render.json").read_text())
    span = r["video_end"] - r["video_start"]
    assert 990 < span < 1000
    code, checks = cli(bdir, release_file, capsys, "--video-duration-s", str(span + off))
    assert checks["E02"]["ok"] is ok and (code == 0) is ok


@pytest.mark.parametrize(("got", "ok"), [(7140.0, False), (7204.0, True), (7196.0, True), (7206.0, False)])
def test_e02_does_not_widen_its_5_s_with_a_long_span(got, ok):
    """A 2 h render: a video 60 s shorter isn't the whole upload (2 % of the span let 144 s go missing)."""
    render = json.dumps({"video_start": 100.0, "video_end": 7300.0}).encode()
    b = validate.Loaded(
        Path("."), {"video": {"youtube_id": "abcdefghijk"}}, {"render.json": render}, {}, {"wall_s": 7200}, [], None,
        {}, {}, {}, {},
    )  # fmt: skip
    assert validate.e02_duration(b, validate.Context(duration=lambda vid: got))[0] is ok


def test_the_validator_cli_refuses_unreadable_data_files(gold, tmp_path, capsys):
    bdir, _, release_file = gold
    (tmp_path / "bad.json").write_text('{"schema": "other"}')
    for flag in ("--reference", "--near-copy-index"):
        assert validate.main([str(bdir), "--release", str(release_file), flag, str(tmp_path / "bad.json")]) == 2
        assert "bad.json" in capsys.readouterr().err
    assert validate.main([str(bdir), "--release", str(release_file), "--video-duration-s", "-3"]) == 2


def test_the_tool_sequence_is_the_one_the_validator_passes_to_d02(gold):
    bdir, release, _ = gold
    seen: list = []
    ctx = validate.Context(near_copy=lambda seq: seen.append(seq) or None)
    validate.validate(bdir, release, where="job", ctx=ctx)
    files = {p.name: p.read_bytes() for p in bdir.iterdir()}
    assert seen == [lookups.tool_sequence(files)] and len(seen[0]) > 10


def test_the_lookups_cli_builds_a_reference_and_an_index(gold, tmp_path):
    bdir, _, _ = gold
    (tmp_path / "results.json").write_text(json.dumps(RESULTS))
    assert lookups.main(["reference", str(tmp_path / "results.json"), "-o", str(tmp_path / "ref.json")]) == 0
    ref = json.loads((tmp_path / "ref.json").read_text())
    assert ref["cells"]["s/m/rules"]["n"] == 3 and len(ref["source_sha256"]) == 64
    idx = tmp_path / "idx.json"
    assert lookups.main(["near-copy-entry", str(bdir), "--id", "a", "--index", str(idx)]) == 0
    assert lookups.main(["near-copy-entry", str(bdir), "--id", "b", "--index", str(idx)]) == 0
    assert lookups.main(["near-copy-entry", str(bdir), "--id", "a", "--index", str(idx)]) == 0  # replaced, not added
    assert [e["id"] for e in json.loads(idx.read_text())["entries"]] == ["b", "a"]


def test_the_lookups_cli_writes_to_stdout_without_a_file(gold, tmp_path, capsys):
    bdir, _, _ = gold
    (tmp_path / "results.json").write_text(json.dumps(RESULTS))
    assert lookups.main(["reference", str(tmp_path / "results.json")]) == 0
    assert json.loads(capsys.readouterr().out)["cells"]["s/m/rules"]["n"] == 3
    assert lookups.main(["near-copy-entry", str(bdir), "--id", "a"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "a"


def test_the_lookups_cli_refuses_bad_input_and_leaves_an_index_of_another_format_alone(gold, tmp_path, capsys):
    bdir, _, _ = gold
    (tmp_path / "results.json").write_text('{"schema": 2}')
    assert lookups.main(["reference", str(tmp_path / "results.json")]) == 2
    assert "reference: not a results.v1 document" in capsys.readouterr().err
    for index in ("[1, 2]", '{"schema": "other"}'):
        (tmp_path / "idx.json").write_text(index)
        assert lookups.main(["near-copy-entry", str(bdir), "--id", "a", "--index", str(tmp_path / "idx.json")]) == 2
        assert capsys.readouterr().err.startswith("near-copy-entry: ")
        assert (tmp_path / "idx.json").read_text() == index
