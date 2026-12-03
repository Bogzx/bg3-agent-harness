"""The submission validator's check codes, as data (schema/checks.v1.json is this table written out for the site).

Codes are stable: they are stored with every verdict and shown on a run's page. `where` says which runner performs
the check: `worker` (the site's API, on upload), `job` (the full validation job with the graders), `panel` (the
local panel, before upload). `severity` `reject` rejects the bundle; `flag` accepts it with the named flag shown.

    python -m bg3bench.submission.codes > packages/bench/schema/checks.v1.json
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

Where = Literal["panel", "worker", "job"]
Severity = Literal["reject", "flag"]

SCHEMA = 1


@dataclass(frozen=True)
class Check:
    code: str
    where: tuple[Where, ...]
    severity: Severity
    summary: str
    flag: str | None = None  # the flag a `flag` check sets
    weekly: bool = False  # re-run on every listed run each week


_PW: tuple[Where, ...] = ("panel", "worker")
_PJ: tuple[Where, ...] = ("panel", "job")
# the Worker scans only the small files (CPU); the job's validate scans every file and is final
_PWJ: tuple[Where, ...] = ("panel", "worker", "job")

CHECKS: tuple[Check, ...] = (
    Check("F01", _PW, "reject", "the files are exactly those bundle.json lists, sizes match, within the size caps"),
    Check(
        "F02",
        _PW,
        "reject",
        "every file's sha256 equals bundle.json files[]; canonical bundle.json; run_hash recomputes",
    ),
    Check(
        "F03",
        _PW,
        "reject",
        "bundle, manifest, result and every facts/rolls/events/fights line match their schemas; bundle.json's"
        " fields and attempt.cell agree with the manifest; video_code is its ticket's",
    ),
    Check("F04", _PW, "reject", "not a pilot, valid, no invalid_reason, not a holdout scenario"),
    Check("P01", _PW, "reject", "released suite; harness/bench versions, scenario digest and start save match it"),
    Check(
        "P02",
        _PW,
        "reject",
        "game build, bg3le sha256, mod sha1 and (if pinned) the code's sha1 equal the suite's pins; repo not dirty",
    ),
    Check("C01", _PW, "reject", "prompt sha256 and tool allowlist sha256 equal the condition's"),
    Check(
        "C02",
        _PJ,
        "reject",
        "the tool list names equal the allowlist, its definitions the release's; served texts hash to prompt.parts",
    ),
    Check("C03", _PJ, "reject", "caps, seed (and seed applied) and difficulty equal the scenario's"),
    Check("C04", _PJ, "reject", "the events' model is the manifest's slug; the served effort is the declared one"),
    # Run only when the release has `tickets` (its bundles carry model_identity, pack.py). No per-response log: null.
    Check(
        "M01",
        _PJ,
        "flag",
        "the client's log names the manifest's model and any declared base model; a mixed run is shown, not flagged",
        flag="model_mismatch",
    ),
    Check("D01", ("worker",), "reject", "no submission with this bundle hash; no accepted one by this user and run id"),
    Check(
        "D02",
        ("job",),
        "flag",
        "the events are not a near-copy of another submission's",
        flag="duplicate_suspect",
    ),
    Check("X01", _PJ, "reject", "the first facts snapshot matches the scenario's start-state fingerprint"),
    Check("X02", _PJ, "reject", "run_start and run_end marks; wall_s equals their distance; events lie between"),
    Check("X03", _PJ, "reject", "loads match load_game calls; trades and party kills follow the agent's tool calls"),
    Check("X04", _PJ, "reject", "the rolls agree with the facts; luck recomputed equals result.luck"),
    Check(
        "X05", _PJ, "flag", "tokens equal the events' usage; cost within 25 % of the recomputed", flag="cost_mismatch"
    ),
    Check("X06", _PJ, "reject", "no resumed process counted twice; first_stop_s consistent with the events"),
    Check("X07", ("job",), "flag", "the outcome is not far outside the verified distribution", flag="outlier"),
    Check("G01", _PJ, "reject", "the graders over the submitted facts give the result's verdict, time and score"),
    Check("G02", _PJ, "reject", "deaths and reloads equal the facts' party losses and load marks"),
    Check("A01", _PJ, "reject", "the fairness audit over the tool results shows no leak and agrees with the result"),
    Check("A02", _PJ, "reject", "no tool outside the allowlist; no load_game without the reloads condition"),
    Check(
        "E01",
        ("panel", "worker"),
        "reject",
        "the YouTube video resolves, its title has the run id, embedding is allowed",
        flag="evidence_missing",
        weekly=True,
    ),
    Check("E02", ("job",), "reject", "the video's duration equals render.json's span, which equals wall_s"),
    Check(
        "E03", _PJ, "reject", "render.json is for this run_hash; its (file, seq) events exist, monotone, in the video"
    ),
    Check("E04", _PJ, "reject", "frames.tar holds only frames/<n>.jpg within its cap, one decodable frame per 30 s"),
    Check("S01", _PWJ, "reject", "no home path, e-mail, Steam ID, key shape or .env value in any file"),
    Check("S02", _PJ, "reject", "no hidden reasoning in the events"),
    # Run tickets: run only when the release has `tickets`. Without the server's data the panel reports T04-T07 null.
    Check(
        "T01",
        _PJ,
        "reject",
        "bundle.json names a ticket (F03 holds its id, nonce, root and lines to the schema); none: every T check is null",
    ),
    Check(
        "T02",
        ("worker",),
        "reject",
        "the ticket exists, is the submitter's, its cell equals the bundle's, the nonce is the server's, no other"
        " reserving submission holds it",
    ),
    Check(
        "T03",
        _PJ,
        "reject",
        "root and lines recompute from the bundle's files; every stream is named and ends in a complete line",
    ),
    Check(
        "T04",
        _PJ,
        "reject",
        "every stored beat's root recomputes at its line counts under the server's nonce; counts never fall or pass"
        " the file; every stream line has a time; each beat before run_end reaches every stream's lines over 240 s"
        " old and has facts at most 400 s behind; an end is stored and its root is the bundle's",
    ),
    Check(
        "T05",
        _PJ,
        "reject",
        "the lines' times fit the server's: clock offset, a start after issue, no stale beat, a watched wall_s, no"
        " line past expiry",
    ),
    Check("T06", _PJ, "reject", "at most half the run is outside beat range"),
    Check("T07", _PJ, "flag", "no gap between beats over 300 s", flag="beat_gaps"),
    # Validity (bg3bench.validity): faults on our side (harness, mod, bridge, recorder, runner), outcome-blind. A hit
    # means "harness fault suspected, goes to review", never a pass or fail of the scenario. Net costs, 10 % of the cap.
    Check(
        "V01",
        _PJ,
        "flag",
        "no party turn in a fight passed without the agent getting a chance to act",
        flag="harness_fault_suspected",
    ),
    Check(
        "V02",
        _PJ,
        "flag",
        "tool calls that failed, hung or timed out on our side cost at most 10 % of the cap; none open at the end",
        flag="harness_fault_suspected",
    ),
    Check(
        "V03",
        _PJ,
        "flag",
        "no stuck stretch (the same refusal repeated, first refusal to release) over 10 % of the cap or open at the end",
        flag="harness_fault_suspected",
    ),
    Check(
        "V04",
        _PJ,
        "flag",
        "game pauses (the game clock stood still) cost at most 10 % of the cap",
        flag="harness_fault_suspected",
    ),
    Check(
        "V05",
        _PJ,
        "flag",
        "the time lost to V02-V04 together, net, is at most 10 % of the cap",
        flag="harness_fault_suspected",
    ),
)

BY_CODE: dict[str, Check] = {c.code: c for c in CHECKS}


def as_json() -> dict[str, Any]:
    """The table as schema/checks.v1.json holds it."""
    return {
        "schema": SCHEMA,
        "checks": [
            {
                "code": c.code,
                "where": list(c.where),
                "severity": c.severity,
                "flag": c.flag,
                "weekly": c.weekly,
                "summary": c.summary,
            }
            for c in CHECKS
        ],
    }


def main() -> None:
    print(json.dumps(as_json(), indent=2, ensure_ascii=False))


if __name__ == "__main__":  # pragma: no cover
    main()
