"""The submitter's cost cap, asked the same way for a bench run (bg3bench start) and an arena side (bg3bench arena).

A cap is US dollars > 0, or `none`: stop only at what runtime/budget.json has left (the matrix runner and `bg3bench
arena` turn it into a number when the run or pairing starts). Where a suggestion is known it is the Enter default
and the lowest cap allowed (the floor, D269): a run or match stopped at its cap isn't counted, so a cap under the
suggestion would let the submitter choose which ones count.
"""

from __future__ import annotations

import math
from collections.abc import Callable

NONE = "none"
SLACK = 1e-9  # float slack for the floor: a cap equal to the suggestion is never refused

Cap = float | str  # USD, or NONE


class CapError(ValueError):
    pass


def parse(text: str | float, suggestion: float | None = None) -> Cap:
    """A typed cap: `none`, or US dollars > 0 (a leading $ allowed) at least `suggestion`; CapError says why not."""
    if isinstance(text, str) and text.strip().lower() == NONE:
        return NONE
    try:
        v = float(text.strip().lstrip("$")) if isinstance(text, str) else float(text)
    except ValueError:
        v = math.nan
    if not (math.isfinite(v) and v > 0):
        raise CapError(f"{text!r} is not a number of US dollars above 0, or none")
    if suggestion is not None and v + SLACK < suggestion:
        raise CapError(
            f"${v:.2f} is under the suggested ${suggestion:.2f}, the lowest cap allowed: give at least that, or none"
        )
    return v


def ask(ask_line: Callable[[str], str], say: Callable[[str], None], what: str, suggestion: float | None) -> Cap:
    """One plain question: Enter takes the suggestion (when there is one), `none` stops only at the budget file."""
    default = f"Enter for {suggestion:.2f}, " if suggestion is not None else ""
    while True:
        a = ask_line(f"{what}, US dollars ({default}or none): ").strip()
        if not a and suggestion is not None:
            return suggestion
        try:
            return parse(a, suggestion)
        except CapError as e:
            say(f"  {e}")


def floor_cents(usd: float) -> float:
    """`usd` rounded down to the cent (a tiny float error never takes a cent away)."""
    return math.floor(round(max(usd, 0.0) * 100, 6)) / 100
