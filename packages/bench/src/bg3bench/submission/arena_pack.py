# pyright: basic
"""Pack one community arena match into a submission bundle (bg3bench.arena_bundle.v1): <out>/bundle/ and
<out>/bundle.tar.gz, as a run's bundle is packed (bg3bench.submission.pack), one bundle per match.

The bundle's files are flat: the match's record (RECORD: arena.json, facts.jsonl, rolls.jsonl when the mod logged
rolls, A.events.jsonl, B.events.jsonl), grade.json (bg3bench.arena.grade of the packed facts and rolls on the
release's arena with the match's seed: shown by the site, the validator grades again), render.json once the video is
rendered (no contact sheet), and bundle.json. Nothing else of the match dir goes in: no raw client streams (A.jsonl,
B.jsonl: the hidden reasoning), no per-side config dirs (A.pi/, B.pi/ hold auth.json), no recording, no ticket files.
Every file goes through the scrub.

bundle.json: {schema, kind "arena", bundle_id, release, arena, arena_sha256, pairing, match (1|2), seed, players
{A, B}, ticket_id, ticket_hash (the ticket's root over the packed streams), ticket {id, nonce, root, lines},
video_code, video ({youtube_id, duration_s, mp4_sha256}, add_video) and video_url, cost_usd {A, B}, cost_kind,
result {valid, winner, reason, rounds}, versions {bench, panel, code_sha1, mod_sha1}, plumbing, run_hash (over the
RECORD files: the renderer draws it), files, scrub, packed}; a release with open_players (v3) adds model_identity
{A, B}: each pi side's model as its client log names it (model_identity.extract_side; null for a scripted side).

A crashed match (D-y: it took a ticket and then play.py ended without writing arena.json, its ticket ended invalid) is
packed as a minimal invalid bundle: bundle.json with `crashed: true`, the release, arena, pairing, match, seed and players
its ticket names and result {valid false, reason harness_failure}, and of the record streams the first lines the
ticket's end covered (a torn last line left out); no arena.json, no grade.json, no render and no video. It is packed
only when those lines recompute to the end's root and the ticket names this release and its allowed players.

Refused (PackError): a dir that isn't a finished match (no facts or a side's events log), a match without
its ticket (ticket.json with the pairing and seed the site drew: there is no ticket-less community match), another
arena or seed than the release's and the ticket's, pins that aren't the release's (P02's rule, Windows through the
release's platform_pins), a player or profile the release doesn't allow or a side served other tools or another
prompt than the release names (a player the release doesn't list, where it plays any pi model: open_players' prompt
and tools, and a profile of that model with a digest), a scripted side without `plumbing`, and the size caps. An invalid match is packed: every
ticketed match is submitted, valid or not (its pairing then doesn't count).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from bg3bench import __version__
from bg3bench import arena as barena
from bg3bench.community_arena import SCRIPTED_PLAYER, SIDES, CommunityRelease
from bg3bench.submission import bundle, model_identity, pack, scrub, ticket_hash
from bg3bench.submission.pack import Packed, PackError

Json = dict[str, Any]

SCHEMA = "bg3bench.arena_bundle.v1"
KIND = "arena"
ARENA = "arena.json"
GRADE = "grade.json"
RENDER = "render.json"
RECORD = ("arena.json", "facts.jsonl", "rolls.jsonl", "A.events.jsonl", "B.events.jsonl")
REQUIRED = ("arena.json", "facts.jsonl", "A.events.jsonl", "B.events.jsonl")
ALLOWED = frozenset({*RECORD, GRADE, RENDER, bundle.ENVELOPE})
STREAMS = tuple(n for n in RECORD if ticket_hash.is_arena_stream(n))
CRASHED_ALLOWED = frozenset({*STREAMS, bundle.ENVELOPE})  # a crashed match's bundle (D-y)
CRASHED = {"valid": False, "result": None, "reason": "harness_failure", "rounds": None}
CRASHED_RESULT = {"valid": False, "winner": None, "reason": "harness_failure", "rounds": None}  # its bundle.json
PIN_KEYS = ("game_build", "bg3le_sha256", "mod_sha1", "code_sha1")


def run_hash(files: Mapping[str, bytes]) -> str:
    """The match's record hash (what its video's id line shows): bundle.run_hash's form over RECORD."""
    listed = [
        {"name": n, "sha256": bundle.sha256_bytes(files[n]), "bytes": len(files[n])}
        for n in sorted(files)
        if n in RECORD
    ]
    return hashlib.sha256(bundle.canonical_bytes(listed)).hexdigest()


def _jsonl(data: bytes) -> list[Json]:
    return [json.loads(ln) for ln in data.decode().splitlines() if ln.strip()]


def match_ticket(match_dir: Path) -> Json | None:
    """The match's ticket (ticket.json) when it names a pairing and a seed, else None."""
    t = pack.run_ticket(match_dir)
    return t if t is not None and isinstance(t.get("pairing"), str) and type(t.get("seed")) is int else None


def release_pins_view(rel: CommunityRelease) -> Any:
    """The release as platform_checks.p02_pins reads one (suite, pins, platform_pins): no suite.json exceptions are
    named for it, so the pins hold exactly."""
    from bg3bench.submission.validate import Release

    return Release(rel.name, rel.doc.get("versions") or {}, rel.pins, {}, {}, None, rel.doc.get("platform_pins"))


def pins_problem(doc: Json, rel: CommunityRelease) -> str | None:
    from bg3bench.submission.platform_checks import p02_pins

    ok, why = p02_pins({"pins": doc.get("pins") or {}}, release_pins_view(rel))
    return None if ok else why


def side_problems(doc: Json, rel: CommunityRelease, plumbing: bool) -> list[str]:
    """Each side's player against the release: allowed, its profile digest, the prompt and tools it was served."""
    out = []
    for s in SIDES:
        side = (doc.get("sides") or {}).get(s) or {}
        player = str(side.get("player"))
        if why := rel.player_problem(player, side.get("digest"), plumbing=plumbing):
            out.append(f"side {s}: {why}")
            continue
        if player == SCRIPTED_PLAYER:
            continue
        if not rel.listed(player) and (f"pi/{side.get('model')}" != player or not isinstance(side.get("digest"), str)):
            out.append(f"side {s}: {player} isn't the model its profile names, or no profile digest")
            continue
        want = rel.served(player, s)
        man = side.get("manifest") or {}
        if (man.get("prompt") or {}).get("sha256") != want["prompt_sha256"]:
            out.append(f"side {s}: {player} was served another prompt than the release's")
        if man.get("tools") != want["tools"]:
            out.append(f"side {s}: {player} was served other tools than the release's")
    return out


def refusal(doc: Json, ticket: Json | None, rel: CommunityRelease, plumbing: bool) -> str | None:
    """Why this match can't be submitted to `rel`, else None."""
    if ticket is None:
        return "the match has no ticket (ticket.json with its pairing and seed): only ticketed matches are submitted"
    if doc.get("arena") != rel.arena_name:
        return f"arena {doc.get('arena')!r} is not {rel.name}'s ({rel.arena_name})"
    if doc.get("seed") != ticket["seed"] or doc.get("seed") not in rel.seeds():
        return f"seed {doc.get('seed')} is not the ticket's ({ticket['seed']}) or not one of the release's"
    cell = ticket.get("cell") or {}
    players = {s: ((doc.get("sides") or {}).get(s) or {}).get("player") for s in SIDES}
    if (cell.get("side_a"), cell.get("side_b")) != (players["A"], players["B"]):
        return "the sides played aren't the ticket's"
    if why := pins_problem(doc, rel):
        return why
    if probs := side_problems(doc, rel, plumbing):
        return "; ".join(probs)
    return None


def grade(files: Mapping[str, bytes], rel: CommunityRelease, seed: int) -> Json:
    rolls = _jsonl(files["rolls.jsonl"]) if "rolls.jsonl" in files else None
    return barena.grade(_jsonl(files["facts.jsonl"]), rel.arena_for_seed(seed), rolls=rolls)


def side_costs(files: Mapping[str, bytes]) -> dict[str, float | None]:
    """Each side's cost from its events log (None: no usage cost in it). A usage event's cost_usd is its play process's
    running total (bg3harness.spend.ProcessCost, consistency.process_costs), and a resumed side is a new process in the
    same conversation (session_id) whose total starts at 0 again, after its own session_start line: so the largest
    figure per (process, session_id), added up."""
    out: dict[str, float | None] = {}
    for s in SIDES:
        top: dict[Any, float] = {}
        proc = 0  # a resume is a new process in the same conversation (session_id): its running total starts at 0
        for e in _jsonl(files.get(f"{s}.events.jsonl", b"")):
            if e.get("kind") == "session_start":
                proc += 1
            elif e.get("kind") == "usage" and e.get("cost_usd") is not None:
                k = (proc, e.get("session_id"))
                top[k] = max(top.get(k, 0.0), float(e["cost_usd"]))
        out[s] = round(sum(top.values()), 6) if top else None
    return out


def cost_kind(files: Mapping[str, bytes]) -> str:
    """billed when the endpoint reported the cost of every priced call of both sides, else estimated (pack.cost_kind)."""
    usage = [e for s in SIDES for e in _jsonl(files.get(f"{s}.events.jsonl", b"")) if e.get("kind") == "usage"]
    return "billed" if usage and all(e.get("cost_usd") is not None for e in usage) else "estimated"


def side_identities(match_dir: Path, players: Mapping[str, Any], rel: CommunityRelease) -> Json:
    """bundle.json `model_identity` {A, B} of a release with open_players (else {}): None for a scripted side."""
    if rel.open_players is None:
        return {}
    ids = {s: None if players[s] == SCRIPTED_PLAYER else model_identity.extract_side(match_dir, s) for s in SIDES}
    return {"model_identity": ids}


def envelope(
    doc: Json, g: Json, ticket: Json, files: Mapping[str, bytes], rel: CommunityRelease, *, plumbing: bool,
    replacements: int, bundle_id: str, packed: float, panel_version: str | None,
) -> Json:  # fmt: skip
    lines = ticket_hash.counts(files, ticket_hash.is_arena_stream)
    root = ticket_hash.root_at(ticket["nonce"], files, lines)
    pins: Json = doc.get("pins") or {}
    costs: Json = doc.get("costs") or {}
    return {
        "schema": SCHEMA,
        "kind": KIND,
        "bundle_id": bundle_id,
        "release": rel.name,
        "arena": rel.arena_name,
        "arena_sha256": rel.arena_entry["sha256"],
        "pairing": ticket["pairing"],
        "match": (ticket.get("cell") or {}).get("match"),
        "seed": ticket["seed"],
        "players": {s: ((doc.get("sides") or {}).get(s) or {}).get("player") for s in SIDES},
        "ticket_id": ticket["id"],
        "ticket_hash": root,
        "ticket": {"id": ticket["id"], "nonce": ticket["nonce"], "root": root, "lines": lines},
        "video_code": ticket_hash.ticket_video_code(ticket["nonce"]),
        "video": None,
        "video_url": None,
        "cost_usd": {s: costs.get(s) for s in SIDES},
        "cost_kind": cost_kind(files),
        "result": {"valid": g["valid"], "winner": g["result"], "reason": g["reason"], "rounds": g["rounds"]},
        "versions": {
            "bench": __version__,
            "panel": panel_version,
            "code_sha1": (pins.get("repo") or {}).get("code_sha1"),
            "mod_sha1": (pins.get("mod") or {}).get("sha1"),
        },
        "plumbing": plumbing,
        "run_hash": run_hash(files),
        "files": [{"name": n, "sha256": bundle.sha256_bytes(d), "bytes": len(d)} for n, d in sorted(files.items())],
        "scrub": {"version": scrub.VERSION, "replacements": replacements},
        "packed": packed,
    }


def pack_match(
    match_dir: str | Path,
    out_dir: str | Path,
    rel: CommunityRelease,
    *,
    literals: Iterable[str] = (),
    plumbing: bool = False,
    panel_version: str | None = None,
    new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
    now: Callable[[], float] = time.time,
) -> Packed:
    """Pack match_dir into out_dir (bundle/ and bundle.tar.gz; out_dir must not hold a bundle yet); a copy of its
    ticket.json goes beside (the panel's local check of the end it reported)."""
    match_dir, out_dir = Path(match_dir), Path(out_dir)
    if not match_dir.is_dir():
        raise PackError(f"{match_dir}: not a match dir")
    if not (match_dir / ARENA).is_file() and (match_dir / pack.TICKET).is_file():
        return pack_crashed(
            match_dir, out_dir, rel, literals=literals, plumbing=plumbing, panel_version=panel_version,
            new_id=new_id, now=now,
        )  # fmt: skip
    if missing := [n for n in REQUIRED if not (match_dir / n).is_file()]:
        raise PackError(f"{match_dir}: missing {', '.join(missing)}: not a finished match")
    doc = json.loads((match_dir / ARENA).read_bytes())
    ticket = match_ticket(match_dir)
    if why := refusal(doc, ticket, rel, plumbing):
        raise PackError(f"{match_dir.name}: refused, {why}")
    assert ticket is not None
    scrubber = scrub.Scrubber(literals)
    files = {n: scrubber.file(n, (match_dir / n).read_bytes()) for n in RECORD if (match_dir / n).is_file()}
    g = grade(files, rel, ticket["seed"]) | {
        "pairing": ticket["pairing"],
        "match": (ticket.get("cell") or {}).get("match"),
    }
    files[GRADE] = (json.dumps(g, indent=1, sort_keys=True) + "\n").encode()
    env = envelope(
        json.loads(files[ARENA]), g, ticket, files, rel, plumbing=plumbing, replacements=scrubber.replacements,
        bundle_id=new_id(), packed=round(now(), 3), panel_version=panel_version,
    ) | side_identities(match_dir, {s: doc["sides"][s]["player"] for s in SIDES}, rel)  # fmt: skip
    return _write(match_dir, out_dir, files, env)


def _write(match_dir: Path, out_dir: Path, files: dict[str, bytes], env: Json) -> Packed:
    files[bundle.ENVELOPE] = bundle.canonical_bytes(env)
    if problems := pack.size_problems(files):
        raise PackError(f"{match_dir.name}: refused, {'; '.join(problems)}")
    bdir, arch = out_dir / pack.BUNDLE_DIR, out_dir / pack.ARCHIVE
    if bdir.exists() or arch.exists():
        raise PackError(f"{out_dir} already holds a bundle")
    bdir.mkdir(parents=True)
    for n, d in files.items():
        (bdir / n).write_bytes(d)
    arch.write_bytes(pack.archive_bytes(files))
    (out_dir / pack.TICKET).write_bytes((match_dir / pack.TICKET).read_bytes())
    return Packed(env, bundle.sha256_bytes(files[bundle.ENVELOPE]), bdir, arch)


def crashed_refusal(ticket: Json | None, rel: CommunityRelease, plumbing: bool) -> str | None:
    """Why a match dir without arena.json can't be packed as a crashed match (D-y), else None."""
    if ticket is None:
        return "the match has no ticket (ticket.json with its pairing and seed): only ticketed matches are submitted"
    end = ticket.get("end")
    if not isinstance(end, dict) or end.get("outcome") != "invalid" or not isinstance(end.get("lines"), dict):
        return "it has no arena.json and its ticket no invalid end: not a finished match (still playing?)"
    cell = ticket.get("cell") or {}
    if (cell.get("release"), cell.get("arena")) != (rel.name, rel.arena_name):
        return f"its ticket is for {cell.get('release')}/{cell.get('arena')}, not {rel.name}/{rel.arena_name}"
    if ticket["seed"] not in rel.seeds() or cell.get("match") not in (1, 2):
        return f"its ticket's seed {ticket['seed']} or match {cell.get('match')} isn't one of the release's"
    digests = cell.get("digests") or {}
    probs = [
        f"side {s}: {why}"
        for s in SIDES
        if (why := rel.player_problem(str(cell.get(f"side_{s.lower()}")), digests.get(s), plumbing=plumbing))
    ]
    return "; ".join(probs) or None


def pack_crashed(
    match_dir: Path, out_dir: Path, rel: CommunityRelease, *, literals: Iterable[str], plumbing: bool,
    panel_version: str | None, new_id: Callable[[], str], now: Callable[[], float],
) -> Packed:  # fmt: skip
    """A crashed match's minimal invalid bundle (D-y): each stream's first lines as its ticket's end counted them."""
    ticket = match_ticket(match_dir)
    if why := crashed_refusal(ticket, rel, plumbing):
        raise PackError(f"{match_dir.name}: refused, {why}")
    assert ticket is not None
    end, cell = ticket["end"], ticket["cell"]
    if bad := sorted(n for n in end["lines"] if n not in STREAMS or not (match_dir / n).is_file()):
        raise PackError(f"{match_dir.name}: refused, its ticket's end counted {bad[0]}, which isn't here")
    scrubber = scrub.Scrubber(literals)
    files: dict[str, bytes] = {}
    for n, count in sorted(end["lines"].items()):
        lines = ticket_hash.complete_lines((match_dir / n).read_bytes())[:count]
        files[n] = scrubber.file(n, b"".join(ln + b"\n" for ln in lines))
    try:
        root = ticket_hash.root_at(ticket["nonce"], files, end["lines"])
    except ValueError as e:
        raise PackError(f"{match_dir.name}: refused, {e}") from None
    if root != end.get("root"):
        raise PackError(f"{match_dir.name}: refused, its streams aren't the lines its ticket's end covered")
    doc = {"sides": {s: {"player": cell[f"side_{s.lower()}"]} for s in SIDES}, "costs": side_costs(files), "pins": {}}
    env = envelope(
        doc, CRASHED, ticket, files, rel, plumbing=plumbing, replacements=scrubber.replacements,
        bundle_id=new_id(), packed=round(now(), 3), panel_version=panel_version,
    ) | {"crashed": True} | side_identities(match_dir, {s: cell[f"side_{s.lower()}"] for s in SIDES}, rel)  # fmt: skip
    return _write(match_dir, out_dir, files, env)


def add_render(render_dir: str | Path, out_dir: str | Path, literals: Iterable[str] = ()) -> Packed:
    """Put the renderer's render.json from render_dir into the bundle in out_dir (no frames: the arena bundle has no
    contact sheet). Refuses a bundle that has one, a render.json made for another run_hash, and the size caps."""
    render_dir, bdir = Path(render_dir), Path(out_dir) / pack.BUNDLE_DIR
    files = {p.name: p.read_bytes() for p in sorted(bdir.iterdir()) if p.is_file()}
    env = json.loads(files.pop(bundle.ENVELOPE))
    if RENDER in files:
        raise PackError(f"{bdir} already holds a render")
    scrubber = scrub.Scrubber(literals)
    render = scrubber.file(RENDER, (render_dir / RENDER).read_bytes())
    if json.loads(render).get("run_hash") != env["run_hash"]:
        raise PackError(f"{render_dir}/{RENDER} was rendered for another run_hash")
    files[RENDER] = render
    env["files"] = [{"name": n, "sha256": bundle.sha256_bytes(d), "bytes": len(d)} for n, d in sorted(files.items())]
    env["scrub"]["replacements"] += scrubber.replacements
    files[bundle.ENVELOPE] = bundle.canonical_bytes(env)
    if problems := pack.size_problems(files):
        raise PackError(f"{bdir}: refused, {'; '.join(problems)}")
    for n in (RENDER, bundle.ENVELOPE):
        (bdir / n).write_bytes(files[n])
    arch = Path(out_dir) / pack.ARCHIVE
    arch.write_bytes(pack.archive_bytes(files))
    return Packed(env, bundle.sha256_bytes(files[bundle.ENVELOPE]), bdir, arch)


def add_video(render_dir: str | Path, out_dir: str | Path, youtube: str) -> Packed:
    """bundle.json's `video` ({youtube_id, duration_s, mp4_sha256}, pack.add_video) and `video_url`."""
    p = pack.add_video(render_dir, out_dir, youtube)
    env = {**p.envelope, "video_url": f"https://www.youtube.com/watch?v={p.envelope['video']['youtube_id']}"}
    return pack._rewrite_envelope(Path(out_dir), env)


def video_text(env: Mapping[str, Any]) -> tuple[str, str]:
    """The YouTube title and description for a match's evidence.mp4: the title holds the ticket's video code."""
    m, players = env.get("match"), env.get("players") or {}
    title = f"BG3 community arena {env['video_code']} match {m}"
    return title, (
        f"BG3 community arena match {m} of pairing {env.get('pairing')} ({env.get('arena')}, seed {env.get('seed')}): "
        f"A {players.get('A')} vs B {players.get('B')}. Evidence video of the recorded match; both sides were run by "
        "the submitter."
    )
