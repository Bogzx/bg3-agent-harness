"""The submitter's cost cap, asked the same way for a bench run (bg3bench start) and an arena side (bg3bench arena).

A cap is US dollars > 0, or `none`: stop only at what runtime/budget.json has left (the matrix runner and `bg3bench
arena` turn it into a number when the run or pairing starts). Where a suggestion is known it is the Enter default;
for a model we measured it is also the lowest cap allowed (the floor, D269): a run or match stopped at its cap isn't
counted, so a cap under the suggestion would let the submitter choose which ones count.

A suggestion for any model (D276 b, `suggest`): the time cap in minutes x FACTOR x the model's own highest measured
$/min in bench-v0.11 (RATES `measured`, by player "<client>/<model>"), rounded up to $0.10, with a floor; a model we
never ran is priced instead: the highest $/min any measured run's token mix (RATES `mixes`, per minute) would cost at
the profile's rates (each rate the highest of its base and its prompt-length tiers), x FACTOR, with no floor. A profile
priced all zero gets no suggestion (the default is none). RATES is built from bench-v0.11's results by

    python -m bg3bench.costcap rates RESULTS.json > packages/bench/cost_rates.json
    python -m bg3bench.costcap floors [--release bench-v0.13]   # the floors per scenario and measured player (site)
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NONE = "none"
SLACK = 1e-9  # float slack for the floor: a cap equal to the suggestion is never refused
RATES = Path(__file__).resolve().parents[2] / "cost_rates.json"
FACTOR = 3  # the old x 1.5 on a measured cost, doubled (owner, D265)
TOKENS = ("input", "output", "cache_read", "cache_write")
MIN_WALL_S = 180  # a run shorter than this says little about a cost per minute

Cap = float | str  # USD, or NONE
Json = dict[str, Any]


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


def ask(
    ask_line: Callable[[str], str], say: Callable[[str], None], what: str, default: Cap | None,
    lowest: float | None = None,
) -> Cap:  # fmt: skip
    """One plain question: Enter takes `default` (the suggestion, or none), `none` stops only at the budget file, and a
    cap under `lowest` (the floor) is asked again."""
    if default is None:
        prompt = f"{what}, US dollars (or none): "
    elif default == NONE:
        prompt = f"{what}, US dollars (Enter for none): "
    else:
        prompt = f"{what}, US dollars (Enter for {float(default):.2f}, or none): "
    while True:
        a = ask_line(prompt).strip()
        if not a and default is not None:
            return default
        try:
            return parse(a, lowest)
        except CapError as e:
            say(f"  {e}")


def floor_cents(usd: float) -> float:
    """`usd` rounded down to the cent (a tiny float error never takes a cent away)."""
    return math.floor(round(max(usd, 0.0) * 100, 6)) / 100


# ------------------------------------------------------------------------------------------------- suggestions


@dataclass(frozen=True)
class Suggestion:
    """A cap's suggestion: `usd` (None: nothing to suggest, a profile priced all zero), `floor` when it is also the
    lowest cap allowed (a model we measured), `source` measured | priced | unpriced | release | a matrix file."""

    usd: float | None
    floor: bool
    source: str

    @property
    def lowest(self) -> float | None:
        return self.usd if self.floor else None

    @property
    def default(self) -> Cap:
        return NONE if self.usd is None else self.usd


def rates(path: Path = RATES) -> Json:
    return json.loads(path.read_text(encoding="utf-8"))


def measured(player: str, table: Mapping[str, Any] | None = None) -> bool:
    """Whether bench-v0.11 measured this player's cost (its suggestion is then a floor)."""
    return player in (table or rates())["measured"]


def per_minute(player: str, cost: Mapping[str, float], tiers: Sequence[Mapping[str, float]],
               table: Mapping[str, Any]) -> tuple[float, bool] | None:  # fmt: skip
    """(USD a minute, measured): the player's own highest measured, else the dearest measured mix at these rates (each
    rate the highest of the base and the tiers'); None when that is 0."""
    if (m := table["measured"].get(player)) is not None:
        return float(m["usd_per_min"]), True
    r = {k: max([float(cost.get(k, 0.0)), *(float(t.get(k, 0.0)) for t in tiers)]) for k in TOKENS}
    usd = max((sum(mix["per_min"][k] * r[k] for k in TOKENS) / 1e6 for mix in table["mixes"]), default=0.0)
    return (usd, False) if usd > 0 else None


def suggest(profile: Any, minutes: float, table: Mapping[str, Any] | None = None) -> Suggestion:
    """The suggestion for a bg3harness profile on `minutes` of play (a scenario's or arena's time cap)."""
    mi = profile.model_info
    pm = per_minute(
        f"{profile.client}/{profile.model}", mi.cost if mi else {}, mi.cost_tiers if mi else (), table or rates()
    )
    if pm is None:
        return Suggestion(None, False, "unpriced")
    usd = math.ceil(round(minutes * pm[0] * FACTOR * 10, 6)) / 10
    return Suggestion(usd, pm[1], "measured" if pm[1] else "priced")


def build_rates(results: Mapping[str, Any], name: str) -> Json:
    """RATES from a bench results file (bg3bench results' `runs`): valid runs of MIN_WALL_S or more with a cost and
    tokens. `measured`: each player's highest USD a minute; `mixes`: the runs' tokens a minute, only those no other
    run's mix is at least as high in every class (the rest can never be the dearest at any rates)."""
    runs: list[Mapping[str, Any]] = [
        r for r in results["runs"]
        if r.get("valid") and (r.get("wall_s") or 0) >= MIN_WALL_S and r.get("cost_usd") is not None
        and all(isinstance(dict(r.get("tokens") or {}).get(k), int) for k in TOKENS)
    ]  # fmt: skip
    top: dict[str, tuple[float, str]] = {}  # player -> (its highest USD a minute, that run)
    count: dict[str, int] = {}
    for r in runs:
        player, usd = f"{r['client']}/{r['model']}", float(r["cost_usd"]) / (float(r["wall_s"]) / 60)
        count[player] = count.get(player, 0) + 1
        if usd > top.get(player, (-1.0, ""))[0]:
            top[player] = (usd, str(r["run_id"]))
    measured_ = {p: {"usd_per_min": round(u, 6), "run": rid, "runs": count[p]} for p, (u, rid) in sorted(top.items())}
    mixes = [(str(r["run_id"]), tuple(r["tokens"][k] / (r["wall_s"] / 60) for k in TOKENS)) for r in runs]
    front = [
        a for a in mixes
        if not any(b[1] != a[1] and all(y >= x for x, y in zip(a[1], b[1], strict=True)) for b in mixes)
    ]  # fmt: skip
    return {
        "schema": 1,
        "source": f"{name}: {results.get('bench_tag')} ({results.get('suite')}) results, the valid runs of "
        f"{MIN_WALL_S // 60} minutes or more with a cost ({len(runs)} runs)",
        "measured": measured_,
        "mixes": [
            {"run": rid, "per_min": {k: round(v, 1) for k, v in zip(TOKENS, mix, strict=True)}}
            for rid, mix in sorted(front)
        ],
    }


def floors(repo: Path, release: str) -> Json:
    """{scenario: {player: USD}}: the lowest cap bg3bench start takes (start.suggestion) for each of the release's
    scenarios and each measured player with a profile in `repo`: what the site's LISTED rule holds an over_budget run
    of that cell to (D276 a). A model we never ran has no floor and is not listed."""
    from bg3harness import profiles

    from bg3bench import matrix_cli, start

    doc = json.loads((matrix_cli.RELEASES / f"{release}.json").read_text(encoding="utf-8"))
    table, paths = rates(), dict[str, str]()
    for p in sorted((repo / "profiles").glob("*.toml")):
        try:
            prof = profiles.load(p)
        except profiles.ProfileError:
            continue
        paths.setdefault(f"{prof.client}/{prof.model}", f"profiles/{p.name}")
    out: Json = {}
    for scen in sorted(doc["scenarios"]):
        for player, path in paths.items():
            if player in table["measured"]:
                out.setdefault(scen, {})[player] = start.suggestion(repo, path, scen)[0].usd
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bg3bench.costcap")
    sub = ap.add_subparsers(dest="what", required=True)
    r = sub.add_parser("rates", help="RATES from a bench results file")
    r.add_argument("results", type=Path, help="a bench results file (bg3bench results' JSON)")
    f = sub.add_parser("floors", help="the floor per scenario and measured player")
    f.add_argument("--release", default="bench-v0.13")
    f.add_argument("--repo", type=Path, default=RATES.parents[2])
    a = ap.parse_args(argv)
    if a.what == "rates":
        doc = build_rates(json.loads(a.results.read_text(encoding="utf-8")), a.results.name)
    else:
        doc = {"release": a.release, "rates": rates()["source"], "floors": floors(a.repo, a.release)}
    print(json.dumps(doc, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
