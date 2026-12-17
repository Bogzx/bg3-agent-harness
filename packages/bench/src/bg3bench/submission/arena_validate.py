# pyright: basic
"""Validate a community arena match bundle (bg3bench.arena_bundle.v1, arena_pack) against its release.

The release's checks are R01-R39 (the site's job adds R40-R43, the site R50-R53: the ticket's owner and fields, a second
live submission of a ticket, plumbing, the video's oEmbed). They reject only an integrity fault: a file missing or
altered, the ticket, the pins, the players. R08, R12 and R14 are flags: an invalid match (its grade's `valid` false)
is accepted, and the site counts no pairing with it and shows why from grade.json (R14: the model unconfirmed). A check that can't run where it runs
(no server ticket on the panel, no video duration) reports ok null.

    R01 files       exactly the files bundle.json lists (flat, only the arena bundle's names), hashes, size caps
    R02 envelope    bundle.json canonical, its schema (schema/arena-bundle.v1.schema.json)
    R03 scrub       no secret, path or e-mail left in any file (scrub.file_hits; the panel adds the .env values)
    R04 release     the release, the arena (by sha256) and a seed of the release; arena.json's arena and seed agree
    R05 pins        arena.json's pins are the release's exactly (platform_checks.p02_pins; Windows: platform_pins)
    R06 players     the players are the release's, by profile digest, each side served the release's prompt and tools;
                    a scripted side only in a plumbing bundle; with open_players, any pi model too, by its own profile
                    (digest recorded: arena.json's side names that model) and served open_players' prompt and tools
    R07 grade       bg3bench.arena.grade of the packed facts and rolls on the release's arena with the bundle's seed
                    equals grade.json, and its sides are the bundle's players
    R08 valid       flag: the match is invalid by that grade (accepted: its pairing doesn't count)
    R09 ticket      the ticket's lines and root recompute from the packed streams (facts, rolls, A/B events)
    R10 beats       (job) every beat the server stored recomputes from the packed streams under the server's nonce, line
                    counts never fall, an end is stored and its root is the bundle's; the server's ticket names the
                    bundle's pairing, match, seed and players when it carries them
    R11 video       (submission) bundle.json's video, render.json made for this run_hash with events in the logs; the
                    job's --video-duration-s within 5 s of the render's span
    R12 plumbing    flag: a plumbing bundle (a scripted side's test), never counted
    R13 cost        both sides together cost at most the release's max_cost_per_match, unless the match ended
                    over_budget (play.py stops a match only after the call that crossed the cap, so that end is a little
                    over it and is accepted invalid); the cost is the larger of arena.json's `costs` and the events
                    logs' (each play process's largest usage cost_usd, a running total, added over the processes; the
                    ticket's root covers the logs, not arena.json). A release without its own cap (community-arena-v3:
                    the submitter's) checks against the server ticket's `max_cost` (job only; the panel reports ok
                    null), and the facts' arena_end `max_cost` must be that cap: the match played with its ticket's cap
    R14 model       flag (a release with open_players): each pi side's client log names its player's model (bench M01's
                    rule on bundle.json model_identity's block for the side: model_identity.m01_model); a side with no
                    model log is ok null for a listed player (its profile digest pins the model) and flagged for any
                    other, whose log is the only check of its model
    R15 requested   (a release with open_players) each side's block names, as requested, the model its events log's
                    init rows name (bench M02: a block edited after packing is rejected)

A crashed match's bundle (bundle.json `crashed: true`, D-y: no arena.json, no grade.json, no video) is checked the same
way where it can be: R01 allows only the record streams and bundle.json, R04 checks bundle.json alone, R06 its players
by name, R09/R10 its streams against the ticket and the server's beats (the end's root is the bundle's), R13 the logs'
cost with no exemption; R05, R07 and R11 report ok null (no pins, nothing to grade, no video) and R08 flags it
invalid (harness_failure).

    python -m bg3bench.submission.validate BUNDLE_DIR --release RELEASE --where job --ticket TICKET.json
        [--video-duration-s S]    # dispatches here on bundle.json kind "arena"
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

from bg3bench import __version__
from bg3bench.community_arena import SCRIPTED_PLAYER, SIDES, CommunityRelease
from bg3bench.submission import arena_pack, bundle, model_identity, pack, scrub, ticket_hash

Json = dict[str, Any]
Outcome = tuple[bool | None, str]

SCHEMA_PATH = bundle.SCHEMA_PATH.parent / "arena-bundle.v1.schema.json"
VIDEO_SLACK_S = 5.0
FLAGS = {"R08": "invalid_match", "R12": "plumbing", "R14": "model_unconfirmed"}
SUMMARY = {
    "R01": "the files are exactly bundle.json's, flat, hashes and sizes match, within the caps",
    "R02": "bundle.json is canonical and an arena bundle",
    "R03": "no secret, path or e-mail in any file",
    "R04": "the release's arena and a seed of the release",
    "R05": "the release's pins exactly",
    "R06": "the release's players, profiles, prompts and tools",
    "R07": "the grade recomputes from the facts and rolls",
    "R08": "the match is valid (flag)",
    "R09": "the ticket's lines and root recompute from the streams",
    "R10": "the server's beats recompute from the streams",
    "R11": "the evidence video and its render",
    "R12": "a plumbing test (flag)",
    "R13": "both sides' cost within the match's cap (the release's, or the ticket's)",
    "R14": "each side's client log names its player's model (flag)",
    "R15": "each side's logged block names the model its events log asked for",
}


@dataclass
class Verdict:
    """The verdict in the run validator's JSON shape (validate.Verdict.as_json)."""

    bundle_sha256: str | None
    checks: list[tuple[str, bool | None, str]] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return not any(ok is False and code not in FLAGS for code, ok, _ in self.checks)

    def as_json(self) -> Json:
        return {
            "validator_version": __version__,
            "kind": arena_pack.KIND,
            "bundle_sha256": self.bundle_sha256,
            "accepted": self.accepted,
            "flags": sorted(FLAGS[c] for c, ok, _ in self.checks if ok is False and c in FLAGS),
            "checks": [
                {"code": c, "ok": ok, "severity": "flag" if c in FLAGS else "reject", "detail": d}
                for c, ok, d in self.checks
            ],
        }


def _jsonl(data: bytes) -> list[Json]:
    return [json.loads(ln) for ln in data.decode().splitlines() if ln.strip()]


def crashed(env: Json) -> bool:
    return env.get("crashed") is True


def r01_files(d: Path, raw: dict[str, bytes], env: Json) -> Outcome:
    allowed, required = (
        (arena_pack.CRASHED_ALLOWED, ())
        if crashed(env)
        else (arena_pack.ALLOWED, (*arena_pack.REQUIRED, arena_pack.GRADE))
    )
    if dirs := sorted(p.name for p in d.iterdir() if not p.is_file() or p.is_symlink()):
        return False, f"not plain files: {', '.join(dirs[:3])}"
    if bad := sorted(set(raw) - allowed):
        return False, f"not {'a crashed' if crashed(env) else 'an'} arena bundle's file: {', '.join(bad[:5])}"
    listed = {f["name"]: f for f in env.get("files") or []}
    if set(listed) != set(raw) - {bundle.ENVELOPE}:
        return False, "the files differ from bundle.json's list"
    for n, f in listed.items():
        if f.get("bytes") != len(raw[n]) or f.get("sha256") != bundle.sha256_bytes(raw[n]):
            return False, f"{n}: size or sha256 differs from bundle.json"
    if missing := [n for n in required if n not in raw]:
        return False, f"missing {', '.join(missing)}"
    if problems := pack.size_problems(raw):
        return False, "; ".join(problems)
    return True, ""


def r02_envelope(raw: dict[str, bytes], env: Json) -> Outcome:
    if not bundle.is_canonical(raw[bundle.ENVELOPE]):
        return False, "bundle.json isn't in canonical form"
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    if errs := [e.message for e in jsonschema.Draft202012Validator(schema).iter_errors(env)]:
        return False, f"bundle.json: {errs[0]}"[:300]
    if env["run_hash"] != arena_pack.run_hash(raw):
        return False, "run_hash doesn't recompute from the record files"
    if crashed(env) and (env["result"], env["video"]) != (arena_pack.CRASHED_RESULT, None):
        return False, "a crashed match's bundle.json must say invalid, harness_failure, and name no video"
    return True, ""


def r03_scrub(raw: dict[str, bytes], literals: Sequence[str]) -> Outcome:
    hits = [f"{n}: {h}" for n, d in sorted(raw.items()) for h in scrub.file_hits(n, d, literals)]
    return (False, f"{len(hits)} unscrubbed values, first in {hits[0].split(':')[0]}") if hits else (True, "")


def r04_release(env: Json, doc: Json | None, rel: CommunityRelease) -> Outcome:
    if env["release"] != rel.name or env["arena"] != rel.arena_name:
        return False, f"{env['release']}/{env['arena']} is not {rel.name}/{rel.arena_name}"
    if env["arena_sha256"] != rel.arena_entry["sha256"]:
        return False, "arena_sha256 is not the release's"
    if env["seed"] not in rel.seeds():
        return False, f"seed {env['seed']} is not one of the release's"
    if doc is not None and (doc.get("arena"), doc.get("seed")) != (env["arena"], env["seed"]):
        return False, "arena.json's arena or seed differs from bundle.json's"
    return True, ""


def r05_pins(env: Json, doc: Json, rel: CommunityRelease) -> Outcome:
    if why := arena_pack.pins_problem(doc, rel):
        return False, why
    pins = doc.get("pins") or {}
    got = {"code_sha1": (pins.get("repo") or {}).get("code_sha1"), "mod_sha1": (pins.get("mod") or {}).get("sha1")}
    if any(env["versions"].get(k) != v for k, v in got.items()):
        return False, "bundle.json's versions differ from arena.json's pins"
    return True, ""


def r06_players(env: Json, doc: Json | None, rel: CommunityRelease) -> Outcome:
    if doc is None:  # crashed: no manifests; the pack checked the ticket's profile digests, the site the ticket's
        p = env["players"]
        why = [
            f"side {s}: {w}"
            for s in SIDES
            if (
                w := rel.player_problem(
                    p[s], (rel.players.get(p[s]) or {}).get("digest"), plumbing=bool(env["plumbing"])
                )
            )
        ]
        return (False, "; ".join(why)) if why else (True, "")
    played = {s: ((doc.get("sides") or {}).get(s) or {}).get("player") for s in SIDES}
    if played != env["players"]:
        return False, "arena.json's players differ from bundle.json's"
    if probs := arena_pack.side_problems(doc, rel, bool(env["plumbing"])):
        return False, "; ".join(probs)
    return True, ""


def match_cost(raw: dict[str, bytes], doc: Json) -> float:
    """Both sides' cost: the larger of arena.json's `costs` and the events logs' (arena_pack.side_costs: a usage
    event's cost_usd is its play process's running total, so never a sum of them)."""
    told = sum(float(v or 0.0) for v in (doc.get("costs") or {}).values())
    logged = sum(v or 0.0 for v in arena_pack.side_costs(raw).values())
    return round(max(told, logged), 6)


def r13_cost(raw: dict[str, bytes], env: Json, doc: Json, rel: CommunityRelease, server: Json | None = None) -> Outcome:
    cost, cap, whose = match_cost(raw, doc), rel.max_cost_per_match, "the release's"
    if cap is None:  # the submitter's cap, as the site stored it with the ticket
        if server is None:
            return None, "no server ticket here: the job checks the cost against the ticket's cap"
        cap, whose = server.get("max_cost"), "its ticket's"
        if not (isinstance(cap, int | float) and not isinstance(cap, bool) and cap > 0):
            return False, "the server's ticket names no max_cost"
        if not crashed(env):
            ends = [r for r in _jsonl(raw["facts.jsonl"]) if r.get("ev") == "arena_end"]
            played = ends[-1].get("max_cost") if ends else None
            same = isinstance(played, int | float) and abs(played - cap) < 1e-6
            if not (same or played is None and cost == 0):  # no cap at all only where no side spent (scripted)
                return False, f"the match played with a cap of {played}, not its ticket's ${cap:g}"
    if cost <= cap or not crashed(env) and regrade(raw, env, rel).get("reason") == "over_budget":
        return True, ""
    return False, f"both sides cost ${cost:.4f}, over {whose} ${cap:g} per match, and the match didn't end over_budget"


def _sides(env: Json) -> list[tuple[str, str, Json | None]]:
    """(side, player, its model_identity block) of each pi side (scripted sides left out)."""
    blocks = env.get("model_identity") or {}
    return [(s, p, blocks.get(s)) for s in SIDES if (p := env["players"][s]) != SCRIPTED_PLAYER]


def r14_model(env: Json, rel: CommunityRelease) -> Outcome:
    if "model_identity" not in env:
        return False, "bundle.json has no model_identity: pack the match with this release's bg3bench"
    bad, unknown = [], []
    for s, player, block in _sides(env):
        ok, why = model_identity.m01_model({"model_identity": block}, {"model": {"slug": player.split("/", 1)[1]}})
        if ok is False:
            bad.append(f"side {s}: {why}")
        elif ok is None:
            (unknown if rel.listed(player) else bad).append(f"side {s} ({player}): {why}")
    if bad:
        return False, "; ".join(bad)
    return (None, "; ".join(unknown)) if unknown else (True, "")


def r15_requested(raw: dict[str, bytes], env: Json) -> Outcome:
    bad = []
    for s, _, block in _sides(env):
        events = {f"{s}.events.jsonl": _jsonl(raw.get(f"{s}.events.jsonl", b""))}
        ok, why = model_identity.m02_requested({"model_identity": block}, events)
        if ok is False:
            bad.append(f"side {s}: {why}")
    return (False, "; ".join(bad)) if bad else (True, "")


def regrade(raw: dict[str, bytes], env: Json, rel: CommunityRelease) -> Json:
    return arena_pack.grade(raw, rel, env["seed"]) | {"pairing": env["pairing"], "match": env["match"]}


def r07_grade(raw: dict[str, bytes], env: Json, rel: CommunityRelease) -> Outcome:
    g = regrade(raw, env, rel)
    if json.loads(raw[arena_pack.GRADE]) != json.loads(json.dumps(g)):
        return False, "grade.json differs from the grade of the packed facts"
    if g["sides"] != env["players"]:
        return False, f"the facts' sides {g['sides']} are not bundle.json's players"
    return True, ""


def r08_valid(raw: dict[str, bytes], env: Json, rel: CommunityRelease) -> Outcome:
    g = regrade(raw, env, rel)
    return (True, "") if g["valid"] else (False, f"the match is invalid: {g['invalid_reason']}")


def r09_ticket(raw: dict[str, bytes], env: Json) -> Outcome:
    t = env["ticket"]
    streams = {n: d for n, d in raw.items() if ticket_hash.is_arena_stream(n)}
    if torn := sorted(n for n, d in streams.items() if d and not d.endswith(b"\n")):
        return False, f"bytes after the last complete line of {', '.join(torn)}"
    want = ticket_hash.counts(raw, ticket_hash.is_arena_stream)
    if t["lines"] != want:
        return False, "the ticket's line counts differ from the files"
    if ticket_hash.root_at(t["nonce"], raw, want) != t["root"] or env["ticket_hash"] != t["root"]:
        return False, "the root doesn't recompute from the files"
    if env["ticket_id"] != t["id"] or env["video_code"] != ticket_hash.ticket_video_code(t["nonce"]):
        return False, "ticket_id or video_code isn't the ticket's"
    return True, ""


def r10_beats(raw: dict[str, bytes], env: Json, server: Json | None) -> Outcome:
    """The server's stored beats ({"nonce", "beats": [{s, l, r, a, e?}], ...}, run tickets' shape) against the files."""
    if server is None:
        return False, "the site holds no such ticket"
    if server.get("nonce") != env["ticket"]["nonce"]:
        return False, "the nonce isn't the server's"
    for key, want in (("pairing", env["pairing"]), ("match", env["match"]), ("seed", env["seed"])):
        if key in server and server[key] != want:
            return False, f"the server's ticket names another {key}"
    if ("side_a" in server or "side_b" in server) and (server.get("side_a"), server.get("side_b")) != (
        env["players"]["A"],
        env["players"]["B"],
    ):
        return False, "the server's ticket names other players"
    beats = server.get("beats") or []
    if not beats:
        return False, "the server holds no beats for this ticket"
    wanted: dict[str, set[int]] = {}
    for beat in beats:
        for name, n in beat["l"].items():
            wanted.setdefault(name, set()).add(n)
    if bad := sorted(n for n in wanted if not ticket_hash.is_arena_stream(n)):
        return False, f"a beat names a file that isn't an arena stream: {bad[0]}"
    try:
        hashes = {n: ticket_hash.digests_at(server["nonce"], n, raw.get(n, b""), c) for n, c in wanted.items()}
    except ValueError as e:
        return False, str(e)
    last: dict[str, int] = {}
    for beat in beats:
        if fell := sorted(n for n, c in last.items() if beat["l"].get(n, 0) < c):
            return False, f"beat {beat.get('s')}: the line count fell in {', '.join(fell)}"
        last = beat["l"]
        if ticket_hash.root((n, c, hashes[n][c]) for n, c in beat["l"].items()) != beat["r"]:
            return False, f"beat {beat.get('s')}: the root doesn't recompute (a committed line differs)"
        if beat.get("e") and beat["r"] != env["ticket"]["root"]:
            return False, "the end's root isn't the bundle's"
    if not any(beat.get("e") for beat in beats):
        return False, "the server holds no end for this ticket"
    return True, ""


def r11_video(raw: dict[str, bytes], env: Json, duration_s: float | None) -> Outcome:
    video = env.get("video") or {}
    if not video.get("youtube_id"):
        return False, "no video"
    if arena_pack.RENDER not in raw:
        return False, "render.json missing"
    r = json.loads(raw[arena_pack.RENDER])
    if r.get("run_hash") != env["run_hash"]:
        return False, "render.json was made for another run (run_hash)"
    known = {(n, e.get("seq")) for n in ("A.events.jsonl", "B.events.jsonl") if n in raw for e in _jsonl(raw[n])}
    if unknown := [e for e in r.get("events") or [] if (e.get("file"), e.get("seq")) not in known]:
        return False, f"{len(unknown)} render events not in the events logs"
    span = float(r["video_end"]) - float(r["video_start"])
    if duration_s is not None and abs(duration_s - span) > VIDEO_SLACK_S:
        return False, f"video {duration_s:.0f} s, render span {span:.0f} s"
    return True, "" if duration_s is not None else "duration not checked here"


def _guarded(check: Callable[..., Outcome], *args: Any) -> Outcome:
    try:
        return check(*args)
    except Exception as e:  # noqa: BLE001 - a malformed bundle fails the check that read it
        return False, f"unreadable: {type(e).__name__}: {e}"[:300]


def validate(
    bundle_dir: str | Path,
    rel: CommunityRelease,
    *,
    where: str = "panel",
    submission: bool = True,
    literals: Sequence[str] = (),
    ticket: Json | None = None,
    duration_s: float | None = None,
) -> Verdict:
    """Check the arena bundle in bundle_dir against `rel`. `where` "job" runs R10 against `ticket` (the server's);
    `submission` False (before the render) leaves R11 out."""
    d = Path(bundle_dir)
    raw = {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file() and not p.is_symlink()}
    v = Verdict(bundle.sha256_bytes(raw[bundle.ENVELOPE]) if bundle.ENVELOPE in raw else None)
    try:
        env = json.loads(raw[bundle.ENVELOPE])
        assert isinstance(env, dict)
    except (KeyError, ValueError, AssertionError, UnicodeDecodeError):
        v.checks.append(("R01", False, "no readable bundle.json"))
        return v

    def add(code: str, out: Outcome) -> None:
        v.checks.append((code, out[0], out[1]))

    add("R01", _guarded(r01_files, d, raw, env))
    add("R02", _guarded(r02_envelope, raw, env))
    if not v.accepted:  # the rest reads files and fields these vouch for
        return v
    doc = None if crashed(env) else json.loads(raw[arena_pack.ARENA])
    add("R03", _guarded(r03_scrub, raw, literals))
    add("R04", _guarded(r04_release, env, doc, rel))
    if doc is None:
        add("R05", (None, "a crashed match: no arena.json, so no pins"))
        add("R06", _guarded(r06_players, env, doc, rel))
        add("R07", (None, "a crashed match: nothing to grade (the job grades it harness_failure)"))
        add("R08", (False, "the match crashed: harness_failure"))
    else:
        add("R05", _guarded(r05_pins, env, doc, rel))
        add("R06", _guarded(r06_players, env, doc, rel))
        add("R07", _guarded(r07_grade, raw, env, rel))
        add("R08", _guarded(r08_valid, raw, env, rel))
    add("R09", _guarded(r09_ticket, raw, env))
    add("R10", _guarded(r10_beats, raw, env, ticket) if where == "job" else (None, "no server data"))
    if doc is None:
        add("R11", (None, "a crashed match has no video"))
    else:
        add("R11", _guarded(r11_video, raw, env, duration_s) if submission else (None, "not rendered"))
    add("R12", (False, "plumbing test") if env.get("plumbing") else (True, ""))
    add("R13", _guarded(r13_cost, raw, env, doc or {}, rel, ticket if where == "job" else None))
    if rel.open_players is not None:  # v1, v2: no R14, R15 (their verdicts as released)
        add("R14", _guarded(r14_model, env, rel))
        add("R15", _guarded(r15_requested, raw, env))
    return v


def main_for(a: Any, ticket: Json | None) -> int:
    """validate.main's arena branch: the parsed arguments (bundle_dir, release, where, draft, video_duration_s)."""
    from bg3bench import community_arena

    try:
        rel = community_arena.load(a.release)
    except community_arena.ArenaReleaseError as e:
        print(f"no usable arena release file: {e}", file=__import__("sys").stderr)
        return 2
    v = validate(a.bundle_dir, rel, where=a.where, submission=not a.draft, ticket=ticket, duration_s=a.video_duration_s)
    print(json.dumps(v.as_json(), indent=1))
    return 0 if v.accepted else 1
