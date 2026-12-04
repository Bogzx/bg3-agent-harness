# pyright: basic
"""The outside data the validation job injects (validate.Context), as files: X07's reference and D02's near-copy index.

Both are plain JSON. The site's job builds them and passes them to the validator:

    python -m bg3bench.submission.validate BUNDLE --where job --reference ref.json --near-copy-index idx.json \
        --video-duration-s 1834

Reference (X07: the outcome against our verified runs), built from a release's results.json by `build_reference`
(`bg3bench reference build results.json -o ref.json`):

    {"schema": "bg3bench.reference.v1", "suite": "bench-v0.11", "bench_tag": "bench-v0.11", "source_sha256": "<hex>",
     "cells": {"<scenario>/<model>/<condition>": STATS, ...},
     "scenarios": {"<scenario>/<condition>": STATS, ...}}
    STATS = {"n": valid runs, "n_passed": passed runs, "pass_rate": n_passed / n or null (maximise scenarios),
             "t_pass_min", "t_pass_max": seconds over the passed runs or null,
             "gain_min", "gain_max": a maximise scenario's score gain or null}

Only valid runs count. A bundle's cell (bundle.json attempt.cell) is looked up in `cells` first; a model we never ran
falls back to its scenario and condition over every verified model (`scenarios`), so a community model is still
compared with the best we measured. No entry: X07 reports null (the site sends the run to review).

Near-copy index (D02: the events are not a near-copy of another submission's): one entry per earlier submission,
made by `near_copy_entry(bundle_dir, id)` (`bg3bench near-copy entry BUNDLE --id ID`):

    {"schema": "bg3bench.near-copy.v1", "k": 5, "hashes": 64,
     "entries": [{"id": "<submission id>", "calls": <tool calls>, "minhash": [64 integers]}, ...]}

The fingerprint is a MinHash over the run's tool calls (tool name and canonical arguments, in the order the validator
reads them) taken K at a time. Two runs whose estimated Jaccard similarity is at least NEAR_COPY_AT are near-copies;
D02 is a flag (review), never a rejection. The index must not hold the submission being checked (the job leaves its
own entry out); a run with no tool call has no fingerprint and is never a near-copy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from bg3bench.submission import bundle

Json = dict[str, Any]

REFERENCE_SCHEMA = "bg3bench.reference.v1"
NEAR_COPY_SCHEMA = "bg3bench.near-copy.v1"
K = 5  # tool calls per shingle
HASHES = 64  # MinHash size
NEAR_COPY_AT = 0.9  # estimated Jaccard similarity from which two runs are near-copies
_P = (1 << 61) - 1  # a Mersenne prime: the permutations' modulus


# ------------------------------------------------------------------------------------------------------ reference


def _stats(runs: Sequence[Mapping[str, Any]]) -> Json:
    passed = [r for r in runs if r.get("passed") is True]
    graded = [r for r in runs if r.get("passed") is not None]
    times = [float(r["t_pass_s"]) for r in passed if isinstance(r.get("t_pass_s"), int | float)]
    gains = [float(g) for r in runs if isinstance(g := (r.get("score") or {}).get("gain"), int | float)]
    return {
        "n": len(runs),
        "n_passed": len(passed),
        "pass_rate": round(len(passed) / len(graded), 4) if graded else None,
        "t_pass_min": min(times, default=None),
        "t_pass_max": max(times, default=None),
        "gain_min": min(gains, default=None),
        "gain_max": max(gains, default=None),
    }


def build_reference(results: Mapping[str, Any], source_sha256: str | None = None) -> Json:
    """The reference file from a release's results.json (results.v1): per cell and per scenario/condition, over the
    valid runs only. ValueError when it isn't a results.v1 document."""
    runs = results.get("runs")
    if results.get("schema") != 1 or not isinstance(runs, list):
        raise ValueError("not a results.v1 document (schema 1 with runs)")
    valid = [r for r in runs if isinstance(r, dict) and r.get("valid") is True]
    cells: dict[str, list[Json]] = {}
    scenarios: dict[str, list[Json]] = {}
    for r in valid:
        cells.setdefault(f"{r['scenario']}/{r['model']}/{r['condition']}", []).append(r)
        scenarios.setdefault(f"{r['scenario']}/{r['condition']}", []).append(r)
    return {
        "schema": REFERENCE_SCHEMA,
        "suite": results.get("suite"),
        "bench_tag": results.get("bench_tag"),
        "source_sha256": source_sha256,
        "cells": {k: _stats(v) for k, v in sorted(cells.items())},
        "scenarios": {k: _stats(v) for k, v in sorted(scenarios.items())},
    }


def reference_lookup(doc: Mapping[str, Any]) -> Callable[[str], Json | None]:
    """Context.reference from a reference file: cell -> its stats, else its scenario/condition's, else None."""
    if doc.get("schema") != REFERENCE_SCHEMA or not isinstance(doc.get("cells"), dict):
        raise ValueError(f"not a {REFERENCE_SCHEMA} file")
    cells: Mapping[str, Json] = doc["cells"]
    scenarios: Mapping[str, Json] = doc.get("scenarios") or {}

    def look(cell: str) -> Json | None:
        if cell in cells:
            return cells[cell]
        scenario, _, rest = cell.partition("/")
        condition = rest.rpartition("/")[2]  # a model slug may hold "/" (deepseek/deepseek-chat)
        return scenarios.get(f"{scenario}/{condition}")

    return look


# ------------------------------------------------------------------------------------------------------ near-copy


def tool_sequence(files: Mapping[str, bytes]) -> list[tuple[str, str]]:
    """(tool, canonical args) of every tool_call in a bundle's events logs, in the validator's order (by file name,
    then line): what validate passes to Context.near_copy."""
    out: list[tuple[str, str]] = []
    for name in sorted(n for n in files if bundle.EVENTS.fullmatch(n)):
        for line in files[name].decode().splitlines():
            e = json.loads(line) if line.strip() else None
            if isinstance(e, dict) and e.get("kind") == "tool_call":
                out.append((str(e.get("tool")), json.dumps(e.get("args"), sort_keys=True)))
    return out


def _h(data: bytes) -> int:
    return int.from_bytes(hashlib.blake2b(data, digest_size=8).digest(), "big")


_PERMS = [(_h(f"a{i}".encode()) % (_P - 1) + 1, _h(f"b{i}".encode()) % _P) for i in range(HASHES)]


def fingerprint(seq: Sequence[tuple[str, str]], k: int = K) -> list[int] | None:
    """The MinHash of seq's k-shingles (the whole sequence when it is shorter); None for an empty sequence."""
    if not seq:
        return None
    width = min(k, len(seq))
    shingles = {
        _h("\x1e".join(f"{t}\x1f{a}" for t, a in seq[i : i + width]).encode()) for i in range(len(seq) - width + 1)
    }
    return [min((a * x + b) % _P for x in shingles) for a, b in _PERMS]


def similarity(x: Sequence[int], y: Sequence[int]) -> float:
    return sum(1 for a, b in zip(x, y, strict=True) if a == b) / len(x)


def near_copy_entry(bundle_dir: str | Path, entry_id: str) -> Json:
    """The index entry of a bundle (its events logs): {"id", "calls", "minhash"}; minhash null with no tool call."""
    d = Path(bundle_dir)
    seq = tool_sequence({p.name: p.read_bytes() for p in d.iterdir() if bundle.EVENTS.fullmatch(p.name)})
    return {"id": entry_id, "calls": len(seq), "minhash": fingerprint(seq)}


def empty_index() -> Json:
    return {"schema": NEAR_COPY_SCHEMA, "k": K, "hashes": HASHES, "entries": []}


def near_copy_lookup(doc: Mapping[str, Any], at: float = NEAR_COPY_AT) -> Callable[[list[tuple[str, str]]], str | None]:
    """Context.near_copy from an index file: the tool sequence -> which entry it nearly copies, or None."""
    if doc.get("schema") != NEAR_COPY_SCHEMA or doc.get("k") != K or doc.get("hashes") != HASHES:
        raise ValueError(f"not a {NEAR_COPY_SCHEMA} index with k {K} and {HASHES} hashes")
    entries: Iterable[Json] = [e for e in doc.get("entries") or [] if isinstance(e, dict)]
    known = [(str(e.get("id")), m) for e in entries if isinstance(m := e.get("minhash"), list) and len(m) == HASHES]

    def look(seq: list[tuple[str, str]]) -> str | None:
        mine = fingerprint(seq)
        if mine is None:
            return None
        best = max(((similarity(mine, m), i) for i, m in known), default=None)
        if best is None or best[0] < at:
            return None
        return f"a near-copy of submission {best[1]} (similarity {best[0]:.2f})"

    return look


# ---------------------------------------------------------------------------------------------------------- CLI


def read_json(path: Path) -> Json:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")  # noqa: TRY004 - bad input data, not a caller error
    return doc


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bg3bench.submission.lookups", description="X07 and D02 data files.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ref = sub.add_parser("reference", help="the X07 reference file from a release's results.json")
    ref.add_argument("results", type=Path)
    ref.add_argument("-o", "--out", type=Path, help="default: stdout")
    ent = sub.add_parser("near-copy-entry", help="a bundle's near-copy index entry, appended to --index if given")
    ent.add_argument("bundle_dir", type=Path)
    ent.add_argument("--id", required=True, help="the submission's id")
    ent.add_argument("--index", type=Path, help="append the entry to this index (made when missing)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "reference":
            raw = a.results.read_bytes()
            doc = build_reference(json.loads(raw), hashlib.sha256(raw).hexdigest())
            text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
            if a.out:
                a.out.write_text(text, encoding="utf-8")
            else:
                sys.stdout.write(text)
            return 0
        entry = near_copy_entry(a.bundle_dir, a.id)
        if a.index is None:
            print(json.dumps(entry))
            return 0
        index = read_json(a.index) if a.index.exists() else empty_index()
        near_copy_lookup(index)  # refuses an index of another format before writing to it
        index["entries"] = [e for e in index["entries"] if e.get("id") != a.id] + [entry]
        a.index.write_text(json.dumps(index) + "\n", encoding="utf-8")
        return 0
    except (OSError, ValueError, KeyError) as e:
        print(f"{a.cmd}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
