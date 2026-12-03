# pyright: basic
"""Review (site-board, 2026-12-03): X07 passes a run that beats a cell none of our verified runs ever passed.

The branch makes X07 run for the first time: lookups.build_reference turns a release's results.json into per-cell
STATS (`pass_rate`, `t_pass_min`, ...) and validate's --reference feeds them to consistency.x07_outlier. When our
verified runs of a cell (or, for a model we never ran, of the whole scenario/condition) never passed, `t_pass_min` is
null, and x07_outlier only compares t_pass_s with it, so a submitted pass returns ok True. The data X07 needs is
missing, and the check says "passed" anyway, with nothing in the detail. `pass_rate` (0.0 here, CONTRACT.md "per-cell
pass rate / ranges") is built but never read. Such a pass is the clearest outlier there is (a community model clears
what every model we ran failed), and with COMMUNITY_RANKING=merged it goes on the board without review.
Expected: X07 flags it (False) or at least reports it unchecked (None, review); never True.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from bg3bench.submission import consistency, lookups
from bg3bench.submission.validate import Loaded

SCENARIO, CONDITION = "act1_level_3", "rules"


def _run(model: str, passed: bool, t_pass_s: float | None) -> dict:
    return {"scenario": SCENARIO, "model": model, "condition": CONDITION, "valid": True, "passed": passed,
            "t_pass_s": t_pass_s, "score": None}  # fmt: skip


def _reference() -> dict:
    # our verified release: three valid runs of the cell, none passed
    runs = [_run("claude-haiku-5-5", False, None) for _ in range(3)]
    return lookups.build_reference({"schema": 1, "suite": "bench-v0.12", "bench_tag": "bench-v0.12", "runs": runs})


@pytest.mark.parametrize(
    "cell",
    [f"{SCENARIO}/claude-haiku-5-5/{CONDITION}", f"{SCENARIO}/some-community-model/{CONDITION}"],
    ids=["same cell", "a model we never ran: the scenario fallback"],
)
def test_a_pass_where_no_verified_run_passed_is_not_x07_ok(cell: str) -> None:
    ref = lookups.reference_lookup(_reference())(cell)
    assert ref is not None and ref["n"] == 3 and ref["pass_rate"] == 0.0 and ref["t_pass_min"] is None
    submitted = cast(Loaded, SimpleNamespace(result={"passed": True, "t_pass_s": 240.0, "score": None}))
    ok, detail = consistency.x07_outlier(submitted, ref)
    assert ok is False, f"X07 does not flag a pass in a cell our {ref['n']} verified runs never passed ({detail!r})"
    assert detail == "a pass where none of the 3 verified runs passed"


@pytest.mark.parametrize(
    ("result", "reference"),
    [
        ({"passed": None, "t_pass_s": None, "score": {"gain": 50}}, {"n": 3, "gain_max": 0}),
        ({"passed": None, "t_pass_s": None, "score": {"gain": 50}}, {"n": 3, "gain_max": None}),
        ({"passed": True, "t_pass_s": 240.0, "score": None}, {"n": 3, "n_passed": 2, "t_pass_min": None}),
    ],
    ids=["verified gains all 0", "no verified gain", "passes without a time"],
)
def test_reference_stats_the_outcome_needs_are_missing_is_review_not_ok(result: dict, reference: dict) -> None:
    submitted = cast(Loaded, SimpleNamespace(result=result))
    assert consistency.x07_outlier(submitted, reference)[0] is None
