# pyright: basic
"""bg3bench.submission.validate: the validity checks V01-V05 (bg3bench.validity) as validate runs them. Wiring only:
the detectors have their own tests (test_validity.py). Same good bundles as test_submission_validate.py."""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest
from test_submission_validate import FIGHT, GOLD, HOME, env_of, good_bundle, rehash, run

from bg3bench.submission import bundle, validate


@pytest.fixture(params=[GOLD, FIGHT])
def good(request, tmp_path) -> tuple[Path, validate.Release]:
    return good_bundle(tmp_path, request.param)


V_CODES = ("V01", "V02", "V03", "V04", "V05")


@dataclasses.dataclass(frozen=True)
class FakeCheck:
    check: str
    verdict: str
    cost_s: float = 0.0
    cost_pct: float | None = 0.0
    detail: str = ""

    def as_json(self) -> dict:
        return dataclasses.asdict(self) | {"evidence": [{"file": "S001.events.jsonl", "line": 3, "text": self.detail}]}


def fake_run(verdicts: dict[str, str], detail: str = "", seen: list | None = None):
    def check_run(events, facts_rows, manifest, summary, **kw):
        if seen is not None:
            seen.append(summary)
        return [FakeCheck(c, v, 30.0, 1.1, detail) for c, v in verdicts.items()]

    return check_run


def v_entries(v: validate.Verdict) -> dict[str, validate.Result]:
    return {r.code: r for r in v.checks if r.code.startswith("V")}


def test_validity_results_are_flag_entries_with_scrubbed_evidence(good, monkeypatch):
    bdir, release = good
    secret_path = HOME  # a home path in a tool result's text, quoted as evidence
    run_ = fake_run({"V01": "ok", "V02": "suspected", "V03": "ok", "V04": "not_run", "V05": "ok"}, secret_path)
    monkeypatch.setattr(validate.validity, "check_run", run_, raising=False)
    v = run(bdir, release)
    got = v_entries(v)
    assert [c for c in got] == list(V_CODES)
    assert {c: r.ok for c, r in got.items()} == {"V01": True, "V02": False, "V03": True, "V04": None, "V05": True}
    # a suspected harness fault flags the run for review; it never rejects it
    assert v.accepted and v.flags == ["harness_fault_suspected"]
    doc = json.dumps(v.as_json())
    assert secret_path not in doc and "someone" not in doc
    entry = next(c for c in v.as_json()["checks"] if c["code"] == "V02")
    assert entry["data"]["verdict"] == "suspected" and entry["data"]["evidence"][0]["file"] == "S001.events.jsonl"
    # the other checks' entries keep their shape: no data key
    assert all("data" not in c for c in v.as_json()["checks"] if not c["code"].startswith("V"))


@pytest.mark.parametrize(
    "verdicts",
    [
        {"V01": "ok", "V02": "ok", "V03": "ok", "V04": "ok"},  # one missing
        {"V01": "ok", "V02": "ok", "V03": "ok", "V04": "ok", "V05": "ok", "V06": "suspected"},  # an unknown one
        {"V01": "ok", "V02": "ok", "V03": "ok", "V04": "ok", "lost_party_turn": "suspected"},  # not a code
    ],
)
def test_a_validity_result_set_that_does_not_name_each_code_once_is_refused(good, monkeypatch, verdicts):
    bdir, release = good
    monkeypatch.setattr(validate.validity, "check_run", fake_run(verdicts), raising=False)
    v = run(bdir, release)
    got = v_entries(v)
    assert list(got) == list(V_CODES) and all(r.ok is None for r in got.values())
    assert all("not run" in r.detail for r in got.values()) and v.flags == [] and v.accepted


def test_a_detector_crash_leaves_the_v_checks_not_run(good, monkeypatch):
    bdir, release = good

    def boom(*a, **kw):
        raise ValueError("bad row")

    monkeypatch.setattr(validate.validity, "check_run", boom, raising=False)
    v = run(bdir, release)
    assert all(r.ok is None and "bad row" in r.detail for r in v_entries(v).values()) and v.flags == []


@pytest.mark.parametrize(
    "exc", [AssertionError("a detector's assert"), RecursionError("deep"), re.error("bad pattern")]
)
def test_any_detector_error_leaves_the_v_checks_not_run(good, monkeypatch, exc):
    """Not only the usual data errors: an assert, a recursion limit or a bad regex in a detector is a bug of ours too,
    so validate neither crashes nor flags the run (review A6)."""
    bdir, release = good

    def boom(*a, **kw):
        raise exc

    monkeypatch.setattr(validate.validity, "check_run", boom, raising=False)
    v = run(bdir, release)
    got = v_entries(v)
    assert sorted(got) == list(V_CODES) and v.flags == []
    assert all(r.ok is None and type(exc).__name__ in r.detail for r in got.values())


def test_a_bundle_without_validity_json_validates_as_before(good, monkeypatch):
    """Bundles packed before the validity checks: same run_hash, and the same Verdict apart from the new V entries."""
    bdir, release = good
    assert not (bdir / "validity.json").exists()
    files = {p.name: p.read_bytes() for p in bdir.iterdir() if p.name != bundle.ENVELOPE}
    assert bundle.run_hash(files) == env_of(bdir)["run_hash"]
    seen: list = []
    monkeypatch.setattr(
        validate.validity, "check_run", fake_run(dict.fromkeys(V_CODES, "ok"), seen=seen), raising=False
    )
    with_v = run(bdir, release).as_json()
    monkeypatch.setattr(validate, "validity_checks", lambda b, literals: [])
    without = run(bdir, release).as_json()
    assert seen == [None]  # no summary in the bundle
    assert [c for c in with_v["checks"] if not c["code"].startswith("V")] == without["checks"]
    assert {k: with_v[k] for k in with_v if k != "checks"} == {k: without[k] for k in without if k != "checks"}


def test_validity_json_is_schema_checked_and_handed_to_the_checks(good, monkeypatch):
    bdir, release = good
    summary = {
        "schema": "validity.v1",
        "party_turns": [{"t0": 1.0, "t1": 7.5, "who": "Tav", "src": "S001.metrics.jsonl:3"}],
    }
    (bdir / "validity.json").write_text(json.dumps(summary))
    rehash(bdir)
    seen: list = []
    monkeypatch.setattr(
        validate.validity, "check_run", fake_run(dict.fromkeys(V_CODES, "ok"), seen=seen), raising=False
    )
    v = run(bdir, release)
    assert v.accepted and seen == [summary]
    (bdir / "validity.json").write_text(json.dumps(summary | {"verdict": "ok"}))  # a summary holds no verdict
    rehash(bdir)
    assert "F03" in run(bdir, release).failed
