"""Soak test of the bridge's client ops on bg3se (REVIEW-mod S2/S3): a UI-heavy loop of read-only client ops (and
with --act, the map opened and closed by its commands) through bg3ai.game.Game, which on bg3se runs each one inside
the mod's Ext.UI.Defer. Pass: the game answers for the whole run (no crash, no "game did not answer" streak).

Run it on the Windows box against a game in a save (not at the main menu), the window drawn:

    uv run python tools/dev/soak_ui_defer.py --minutes 12 [--act] [--log soak.jsonl]

Prints one line per minute (ops, op errors, median and p95 ms) and exits 0 when the game answered to the end, 1 when
it stopped answering for --dead-s seconds (a crash or a hang), 2 when it never answered at the start. Each op's
latency and error go to --log as JSON lines.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bridge" / "src"))

from bg3ai.game import Game, GameError, NotReady

READS: list[tuple[str, dict]] = [
    ("ui.state", {}),
    ("ui.dump", {}),  # the whole visible tree: the heaviest read
    ("ui.widgets", {}),
    ("ui.selected", {}),
    ("ui.box_open", {}),
    ("ui.reactions", {}),
    ("ui.cast_state", {}),
    ("ui.rest_info", {}),
    ("ui.waypoints", {}),
    ("ui.level_up_available", {}),
    ("autoskip.status", {}),
]
ACTS: list[tuple[str, dict]] = [("ui.map_show", {}), ("ui.state", {}), ("ui.map_close", {})]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, default=12.0)
    ap.add_argument("--port", type=int, default=9998)
    ap.add_argument("--act", action="store_true", help="also open and close the map each round (presses)")
    ap.add_argument("--dead-s", type=float, default=30.0, help="no answer for this long = the game died or hung")
    ap.add_argument("--log", type=Path, default=Path("soak_ui_defer.jsonl"))
    a = ap.parse_args(argv)
    g = Game(port=a.port)
    try:
        g.rpc("ui.state", context="client")
    except GameError as e:
        print(f"the game doesn't answer at the start: {e}")
        return 2
    plan = READS + (ACTS if a.act else [])
    end = time.monotonic() + a.minutes * 60
    last_ok = time.monotonic()
    minute: list[float] = []
    errors = 0
    total = 0
    next_print = time.monotonic() + 60
    with a.log.open("a", encoding="utf-8") as log:
        while time.monotonic() < end:
            for op, args in [*plan, ("multi", {})]:
                t0 = time.monotonic()
                err = None
                try:
                    if op == "multi":
                        g.multi([("ui.state", {}), ("ui.selected", {}), ("ui.box_open", {})], context="client")
                    else:
                        g.rpc(op, args, context="client")
                except NotReady as e:
                    err = f"not ready: {e}"
                except GameError as e:  # the op refused (nothing to read here): the game answered
                    err = f"refused: {e}"
                    last_ok = time.monotonic()
                else:
                    last_ok = time.monotonic()
                ms = (time.monotonic() - t0) * 1000
                total += 1
                errors += err is not None
                minute.append(ms)
                log.write(json.dumps({"t": time.time(), "op": op, "ms": round(ms, 2), "error": err}) + "\n")
                if time.monotonic() - last_ok > a.dead_s:
                    print(f"FAIL: no answer for {a.dead_s:g} s (last error: {err}); {total} ops")
                    return 1
            if time.monotonic() >= next_print and minute:
                q = statistics.quantiles(minute, n=20)[-1] if len(minute) >= 20 else max(minute)
                print(f"{total} ops, {errors} op errors; last minute median {statistics.median(minute):.1f} ms, "
                      f"p95 {q:.1f} ms")  # fmt: skip
                minute, next_print = [], time.monotonic() + 60
    g.close()
    print(f"PASS: the game answered for {a.minutes:g} min ({total} ops, {errors} op errors)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
