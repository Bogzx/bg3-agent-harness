# pyright: basic
"""Pack a finished run into a submission bundle: <out>/bundle/ (the files + bundle.json) and <out>/bundle.tar.gz.

The bundle holds what the graders, the luck number and the checks read (BUNDLE_FILES, every play process's
normalized events log and its fight log when it has one, and the renderer's render.json and frames.tar once they
exist), each through the scrub. It
leaves out the raw client streams (the only files with hidden reasoning), the client's session files, logs, triage,
metrics, screenshots, memory and saves. The archive is deterministic (sorted, fixed times and owners).

Refused (PackError): a pilot run, an invalid run, a holdout or unknown scenario, a suite version that is not
released, a run without its manifest, result, facts or events, and a bundle over the size caps. The CLI (and the
panel's prepare) also refuses a matrix attempt its queue didn't accept (accepted.refusal: one run per job, the
queue's; a superseded attempt never counts, even one whose result.json says valid).

A run of a suite whose release has `tickets` that played with a ticket (its run dir's ticket.json, bg3bench.tickets):
bundle.json's `ticket` names it, with root and lines recomputed from the scrubbed files (ticket_hash), its
`video_code` is the ticket's (ticket_hash.ticket_video_code: the code the evidence video's id line shows), and a copy
of ticket.json goes beside the bundle dir for the panel's T03. Tickets are optional (CONTRACT.md revision 2): a run
without one, or with a ticket.json that isn't a ticket, is packed without them and the site sends it to review. Any
other suite's bundle has neither key, whatever the run dir holds: a validator from before tickets, at that suite's own
commit, would reject them (F03). The same suites' bundles carry `model_identity`, which model played as the client's own
log names it (model_identity.extract, CONTRACT.md revision 3), and, once `add_declared` sets it, the submitter's
`declared` block (name, base model, link: shown as "declared by submitter").

A maximise run's score is graded again from its packed facts by this grader (`rescored`), so a run recorded with an
older one (before the score started at the published start state) is submitted with the score G01 computes; the
run dir's result.json is left as it is.

The evidence video is rendered from the packed bundle (its record files are scrubbed, and its run_hash is in
bundle.json), then add_render puts the renderer's render.json and its frames/<n>.jpg (tarred into frames.tar) into
the bundle: they are not record files, so the run_hash stays; bundle.json's files[] and the archive are rewritten.
Once the video is on YouTube, add_video sets bundle.json's `video` (the YouTube id, the MP4's duration from its own
header and its sha256) from the renderer's evidence.mp4; the run_hash stays and bundle.json and the archive are
rewritten.

    python -m bg3bench.submission.pack RUN_DIR OUT_DIR --attempt N [--unsubmitted-valid K] [--matrices DIR]
    python -m bg3bench.submission.pack --add-render RENDER_DIR OUT_DIR    # RENDER_DIR: render.json, frames/
    python -m bg3bench.submission.pack --add-video RENDER_DIR OUT_DIR --youtube URL_OR_ID   # + evidence.mp4
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import struct
import sys
import tarfile
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jsonschema

from bg3bench import accepted, graders, saves, scenario, suite, validity
from bg3bench.submission import bundle, model_identity, scrub, ticket_hash

Json = dict[str, Any]

REQUIRED = ("manifest.json", "result.json", "facts.jsonl")  # rolls.jsonl only when the mod logged rolls
OPTIONAL = ("rolls.jsonl", "bg3-tools.json", "bg3-instructions.txt", "pi-system.txt", "render.json", bundle.FRAMES_TAR)
EVENTS = bundle.EVENTS
BUNDLE_DIR = "bundle"
ARCHIVE = "bundle.tar.gz"
SCENARIO_DIR = suite.PACKAGE_ROOT / "scenarios"
VIDEO = "evidence.mp4"  # the renderer's (bg3harness.video.render)
RELEASES = suite.PACKAGE_ROOT / "releases"  # <suite>.json: `tickets` says its runs need a ticket
TICKET = "ticket.json"  # bg3bench.tickets: in the run dir, and copied beside the bundle dir; never in the bundle
MATRICES = Path("runtime/matrix")  # the CLI's: a matrix attempt its queue didn't accept is refused (accepted.py)
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


class PackError(ValueError):
    pass


@dataclass(frozen=True)
class Attempt:
    n: int  # this run's number in its cell on this install
    unsubmitted_valid: int = 0  # earlier valid runs of the cell not submitted


@dataclass(frozen=True)
class Packed:
    envelope: Json
    bundle_sha256: str
    bundle_dir: Path
    archive: Path


def bundle_files(run_dir: Path) -> list[str]:
    """The run dir's files that go into a bundle, sorted."""
    names = [n for n in (*REQUIRED, *OPTIONAL) if (run_dir / n).is_file()]
    names += [p.name for p in run_dir.iterdir() if p.is_file() and EVENTS.fullmatch(p.name)]
    names += [p.name for p in run_dir.iterdir() if p.is_file() and bundle.FIGHTS.fullmatch(p.name)]
    return sorted(names)


VALIDITY = "validity.json"


def validity_summary(run_dir: Path, files: Mapping[str, bytes]) -> bytes | None:
    """validity.json for the bundle (bg3bench.validity.summarize: the fights' party turns, from the game samples that
    aren't packed), or None: no samples, or a render.json already made for the run_hash without it (its video shows
    that hash, so the bundle keeps it; V01 then reports not run). A record file: the run_hash covers it."""
    if not any(validity.METRICS.fullmatch(p.name) for p in run_dir.iterdir() if p.is_file()):  # summarize's own
        return None
    if "render.json" in files:
        try:
            rendered = json.loads(files["render.json"]).get("run_hash")
        except (ValueError, AttributeError):
            rendered = None
        if rendered == bundle.run_hash(files):
            return None
    return (json.dumps(validity.summarize(run_dir), indent=1, sort_keys=True) + "\n").encode()


def load_scenarios(root: Path = SCENARIO_DIR) -> dict[str, Json]:
    """The suite's scenario v2 files by name."""
    return {p.stem: scenario.load(p) for p in sorted(root.glob("*.json"))}


def cost_kind(manifest: Json, events: Iterable[Json]) -> str:
    """notional for a subscription client (Claude Code reports its own figure), billed when the endpoint reported the
    cost of every priced call, else estimated."""
    if (manifest.get("client") or {}).get("name") == "claude":
        return "notional"
    usage = [e for e in events if e.get("kind") == "usage"]
    return "billed" if usage and all(e.get("cost_usd") is not None for e in usage) else "estimated"


def refusal(man: Json, res: Json, scenarios: Mapping[str, Json], released: Collection[str]) -> str | None:
    """Why this run can't be submitted, or None."""
    if res.get("pilot"):
        return f"a pilot run: {'; '.join(map(str, res['pilot']))}"
    if res.get("valid") is not True or res.get("invalid_reason"):
        return f"an invalid run ({res.get('invalid_reason')})"
    name = (man.get("scenario") or {}).get("name")
    if not isinstance(name, str) or name not in scenarios:
        return f"scenario {name!r} is not in the suite"
    if scenarios[name].get("holdout"):
        return f"scenario {name!r} is a holdout"
    tag = (man.get("versions") or {}).get("suite")
    if tag not in released:
        return f"suite {tag!r} is not released"
    if not (man.get("scenario") or {}).get("digest"):
        return "the manifest has no scenario digest"
    return None


def rescored(sc: Json, timeline: list[Json], fingerprint: Json | None) -> Json | None:
    """A maximise run's score graded again from its facts by this grader (graders.measure from the published start
    state, `fingerprint`); None for a goal scenario."""
    if (fact := scenario.maximised(sc)) is None:
        return None
    m = graders.measure(fact, timeline, start_state=graders.start_value(fact, fingerprint))
    return {k: m[k] for k in graders.SCORE_KEYS}


def requires_ticket(tag: str, releases: Path | None = None) -> bool:
    """Whether a suite's shipped release file has `tickets`: its runs take one when they can (no such file: no)."""
    try:
        doc = json.loads(((releases or RELEASES) / f"{tag}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("tickets") is not None


def run_ticket(run_dir: Path) -> Json | None:
    """The ticket a run played with (its ticket.json), or None: no file, or one that isn't a ticket."""
    try:
        ticket = json.loads((run_dir / TICKET).read_bytes())
    except (OSError, ValueError):
        return None
    ok = isinstance(ticket, dict) and isinstance(ticket.get("id"), str) and isinstance(ticket.get("nonce"), str)
    return ticket if ok else None


def ticket_field(ticket: Json, files: Mapping[str, bytes]) -> Json:
    """bundle.json's `ticket`: the run's ticket, root and lines recomputed from the scrubbed files."""
    lines = ticket_hash.counts(files)
    nonce = ticket["nonce"]
    return {"id": ticket["id"], "nonce": nonce, "root": ticket_hash.root_at(nonce, files, lines), "lines": lines}


def _jsonl(data: bytes) -> list[Json]:
    return [json.loads(ln) for ln in data.decode().splitlines() if ln.strip()]


def envelope(
    man: Json,
    res: Json,
    files: Mapping[str, bytes],
    *,
    attempt: Attempt,
    replacements: int,
    bundle_id: str,
    packed: float,
    panel_version: str | None = None,
    video: Json | None = None,
    recording: Json | None = None,
    kind: str | None = None,
    ticket: Json | None = None,
    identity: Json | None = None,
) -> Json:
    model, client, sc = man["model"], man["client"], man["scenario"]
    events = [e for n, d in files.items() if EVENTS.fullmatch(n) for e in _jsonl(d)]
    return {
        "schema": bundle.SCHEMA,
        "bundle_id": bundle_id,
        "run_id": man["run_id"],
        "suite": man["versions"]["suite"],
        "scenario": sc["name"],
        "scenario_digest": sc["digest"],
        "condition": man["condition"],
        "model": {k: model.get(k) for k in ("slug", "provider_requested", "reasoning_effort")},
        "client": {"name": client["name"], "version": client.get("version")},
        "versions": {
            "harness": man["versions"].get("harness"),
            "bench": man["versions"]["bench"],
            "panel": panel_version,
        },
        "attempt": {
            "n": attempt.n,
            "unsubmitted_valid": attempt.unsubmitted_valid,
            "cell": f"{sc['name']}/{model['slug']}/{man['condition']}",
        },
        "cost": {"usd": res.get("cost_usd"), "kind": kind or cost_kind(man, events)},
        "run_hash": bundle.run_hash(files),
        "files": [{"name": n, "sha256": bundle.sha256_bytes(d), "bytes": len(d)} for n, d in sorted(files.items())],
        "video": video,
        "recording": recording,
        "scrub": {"version": scrub.VERSION, "replacements": replacements},
        "packed": packed,
    } | (
        ({"ticket": ticket, "video_code": ticket_hash.ticket_video_code(ticket["nonce"])} if ticket else {})
        | ({"model_identity": identity} if identity is not None else {})
    )


def size_problems(files: Mapping[str, bytes]) -> list[str]:
    """The size caps a bundle's files (bundle.json included) break."""
    out = [
        f"{n}: {len(d)} bytes over {bundle.MAX_FILE_BYTES}" for n, d in files.items() if len(d) > bundle.MAX_FILE_BYTES
    ]
    if len(files.get(bundle.FRAMES_TAR, b"")) > bundle.MAX_FRAMES_BYTES:
        out.append(f"{bundle.FRAMES_TAR} over {bundle.MAX_FRAMES_BYTES} bytes")
    if (total := sum(map(len, files.values()))) > bundle.MAX_TOTAL_BYTES:
        out.append(f"{total} bytes in all, over {bundle.MAX_TOTAL_BYTES}")
    if len(files) - (bundle.ENVELOPE in files) > bundle.MAX_FILES:
        out.append(f"{len(files)} files, over {bundle.MAX_FILES}")
    return out


def frames_tar(frames_dir: Path) -> bytes:
    """The renderer's frames/<n>.jpg as one uncompressed tar (members frames/<n>.jpg in frame order, mtime 0, owner 0,
    mode 644); refuses any other entry in the folder."""
    entries = sorted(frames_dir.iterdir(), key=lambda p: (len(p.name), p.name))
    bad = [
        p.name
        for p in entries
        if not p.is_file() or p.is_symlink() or not bundle.FRAMES_MEMBER.fullmatch(f"frames/{p.name}")
    ]
    if bad:
        raise PackError(f"{frames_dir}: not frames/<n>.jpg: {bad[:3]}")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for p in entries:
            info = tarfile.TarInfo(f"frames/{p.name}")
            info.size, info.mtime, info.mode = p.stat().st_size, 0, 0o644
            tar.addfile(info, io.BytesIO(p.read_bytes()))
    return raw.getvalue()


def archive_bytes(files: Mapping[str, bytes]) -> bytes:
    """A deterministic .tar.gz of the files: sorted, mtime 0, owner 0, mode 644."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(files[name]), 0, 0o644
            tar.addfile(info, io.BytesIO(files[name]))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def pack(
    run_dir: str | Path,
    out_dir: str | Path,
    *,
    attempt: Attempt,
    scenarios: Mapping[str, Json] | None = None,
    released: Collection[str] | None = None,
    literals: Iterable[str] = (),
    panel_version: str | None = None,
    video: Json | None = None,
    recording: Json | None = None,
    kind: str | None = None,
    new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
    now: Callable[[], float] = time.time,
    ticket_required: bool | None = None,
) -> Packed:
    """Pack run_dir into out_dir (bundle/ and bundle.tar.gz; out_dir must not hold a bundle yet). `scenarios` and
    `released` default to the installed suite's scenario files and pinned suite versions; `literals` are values
    to scrub verbatim (the submitter's .env values); `ticket_required` defaults to what the run's suite's shipped
    release file says (requires_ticket): the run's ticket goes into the bundle when it has one."""
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    if not run_dir.is_dir():
        raise PackError(f"{run_dir}: not a run dir")
    names = bundle_files(run_dir)
    missing = [n for n in REQUIRED if n not in names]
    if missing or not any(EVENTS.fullmatch(n) for n in names):
        raise PackError(f"{run_dir}: missing {', '.join(missing) or 'the events log'}")
    man = json.loads((run_dir / "manifest.json").read_bytes())
    res = json.loads((run_dir / "result.json").read_bytes())
    scenarios = load_scenarios() if scenarios is None else scenarios
    released = suite.load_pins().keys() if released is None else released
    if why := refusal(man, res, scenarios, released):
        raise PackError(f"{run_dir.name}: refused, {why}")
    ticket: Json | None = None
    identity: Json | None = None
    if requires_ticket(man["versions"]["suite"]) if ticket_required is None else ticket_required:
        ticket = run_ticket(run_dir)
        identity = model_identity.extract(run_dir)
    scrubber = scrub.Scrubber(literals)
    files = {n: scrubber.file(n, (run_dir / n).read_bytes()) for n in names}
    if (summary := validity_summary(run_dir, files)) is not None:
        files[VALIDITY] = scrubber.file(VALIDITY, summary)
    identity = None if identity is None else scrubber.value(identity)  # read from the raw run dir, like the files
    man = json.loads(files["manifest.json"])  # scrubbed
    sc = scenarios[man["scenario"]["name"]]
    fp = saves.start_fingerprint(sc, man["versions"]["suite"])
    score = rescored(sc, _jsonl(files["facts.jsonl"]), fp)
    if score is not None and score != res.get("score"):
        res = {**res, "score": score}
        packed_res = json.loads(files["result.json"]) | {"score": score}
        files["result.json"] = (json.dumps(packed_res, indent=1, sort_keys=True) + "\n").encode()
    env = envelope(
        man,
        res,
        files,
        attempt=attempt,
        replacements=scrubber.replacements,
        bundle_id=new_id(),
        packed=round(now(), 3),
        panel_version=panel_version,
        video=video,
        recording=recording,
        kind=kind,
        ticket=ticket_field(ticket, files) if ticket else None,
        identity=identity,
    )
    files[bundle.ENVELOPE] = bundle.canonical_bytes(env)
    if problems := size_problems(files):
        raise PackError(f"{run_dir.name}: refused, {'; '.join(problems)}")
    bdir, arch = out_dir / BUNDLE_DIR, out_dir / ARCHIVE
    if bdir.exists() or arch.exists():
        raise PackError(f"{out_dir} already holds a bundle")
    bdir.mkdir(parents=True)
    for n, d in files.items():
        (bdir / n).write_bytes(d)
    arch.write_bytes(archive_bytes(files))
    if ticket:
        (out_dir / TICKET).write_bytes((run_dir / TICKET).read_bytes())
    return Packed(env, bundle.sha256_bytes(files[bundle.ENVELOPE]), bdir, arch)


def add_render(render_dir: str | Path, out_dir: str | Path, literals: Iterable[str] = ()) -> Packed:
    """Put the renderer's render.json and frames/ (as frames.tar) from render_dir into the bundle packed in out_dir.
    Refuses a bundle that already has them, a render.json made for another run_hash, and the size caps."""
    render_dir, bdir = Path(render_dir), Path(out_dir) / BUNDLE_DIR
    files = {p.name: p.read_bytes() for p in sorted(bdir.iterdir()) if p.is_file()}
    env = json.loads(files.pop(bundle.ENVELOPE))
    if "render.json" in files or bundle.FRAMES_TAR in files:
        raise PackError(f"{bdir} already holds a render")
    scrubber = scrub.Scrubber(literals)
    render = scrubber.file("render.json", (render_dir / "render.json").read_bytes())
    if json.loads(render).get("run_hash") != env["run_hash"]:
        raise PackError(f"{render_dir}/render.json was rendered for another run_hash")
    new = {"render.json": render}
    if (render_dir / "frames").is_dir():
        new[bundle.FRAMES_TAR] = frames_tar(render_dir / "frames")
    files |= new
    env["files"] = [{"name": n, "sha256": bundle.sha256_bytes(d), "bytes": len(d)} for n, d in sorted(files.items())]
    env["scrub"]["replacements"] += scrubber.replacements
    files[bundle.ENVELOPE] = bundle.canonical_bytes(env)
    if problems := size_problems(files):
        raise PackError(f"{bdir}: refused, {'; '.join(problems)}")
    for n in (*new, bundle.ENVELOPE):
        (bdir / n).write_bytes(files[n])
    arch = Path(out_dir) / ARCHIVE
    arch.write_bytes(archive_bytes(files))
    return Packed(env, bundle.sha256_bytes(files[bundle.ENVELOPE]), bdir, arch)


def youtube_id(ref: str) -> str:
    """The 11-character id of a YouTube video: the id itself, or a youtube.com/watch?v=, youtu.be/,
    youtube.com/shorts/ or YouTube Studio (studio.youtube.com/video/<id>/..., the address after an upload) URL of it."""
    ref = ref.strip()
    if YOUTUBE_ID.fullmatch(ref):
        return ref
    u = urlparse(ref)
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    vid = ""
    if u.scheme in ("http", "https") and host == "youtu.be":
        vid = u.path.lstrip("/")
    elif u.scheme in ("http", "https") and host == "youtube.com" and u.path == "/watch":
        vid = (parse_qs(u.query).get("v") or [""])[0]
    elif u.scheme in ("http", "https") and host == "youtube.com" and u.path.startswith("/shorts/"):
        vid = u.path.removeprefix("/shorts/")
    elif u.scheme in ("http", "https") and host == "studio.youtube.com" and u.path.startswith("/video/"):
        vid = u.path.removeprefix("/video/").split("/")[0]
    if not YOUTUBE_ID.fullmatch(vid):
        raise PackError(
            f"{ref!r} is not a YouTube video id or a youtube.com/watch?v=, youtu.be/, shorts or YouTube Studio URL"
        )
    return vid


def _boxes(f: Any, start: int, end: int) -> Iterable[tuple[bytes, int, int]]:
    """The ISO-BMFF boxes between start and end: (type, payload start, box end)."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            (size,) = struct.unpack(">Q", f.read(8))
            head = 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            raise PackError(f"a broken MP4 box {kind!r} at {pos}")
        yield kind, pos + head, pos + size
        pos += size


def mp4_duration(path: Path) -> float:
    """An MP4's duration in seconds, from its movie header (moov/mvhd: duration / timescale)."""
    with path.open("rb") as f:
        end = f.seek(0, 2)
        for kind, body, box_end in _boxes(f, 0, end):
            if kind != b"moov":
                continue
            for sub, mvhd, _ in _boxes(f, body, box_end):
                if sub == b"mvhd":
                    f.seek(mvhd)
                    version = f.read(1)[0]
                    f.seek(mvhd + (20 if version == 1 else 12))
                    scale, dur = struct.unpack(">IQ" if version == 1 else ">II", f.read(12 if version == 1 else 8))
                    if not scale:
                        raise PackError(f"{path}: an MP4 with timescale 0")
                    return round(dur / scale, 3)
    raise PackError(f"{path}: not an MP4 (no moov/mvhd)")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_video(render_dir: str | Path, out_dir: str | Path, youtube: str) -> Packed:
    """Set bundle.json's video in out_dir from the renderer's evidence.mp4 in render_dir and its YouTube id or URL
    (youtube_id): {youtube_id, duration_s (mp4_duration), mp4_sha256}. Refuses a render_dir rendered for another
    run_hash; a video already set is replaced (a re-upload). The record files and the run_hash stay."""
    render_dir, bdir = Path(render_dir), Path(out_dir) / BUNDLE_DIR
    vid = youtube_id(youtube)
    env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
    if json.loads((render_dir / "render.json").read_bytes()).get("run_hash") != env["run_hash"]:
        raise PackError(f"{render_dir}/render.json was rendered for another run_hash")
    mp4 = render_dir / VIDEO
    env["video"] = {"youtube_id": vid, "duration_s": mp4_duration(mp4), "mp4_sha256": file_sha256(mp4)}
    return _rewrite_envelope(Path(out_dir), env)


def add_declared(out_dir: str | Path, declared: Mapping[str, str], literals: Iterable[str] = ()) -> Packed:
    """Set bundle.json's `declared` in out_dir: what the submitter says the model is ({name, base_model, link}, each
    optional; the site shows it as "declared by submitter", M01 holds base_model to the logged ids), scrubbed like the
    record files (`literals`: the .env's values). Empty: the block goes. PackError for a block the schema refuses. The
    record files and the run_hash stay."""
    bdir = Path(out_dir) / BUNDLE_DIR
    env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
    want = model_identity.BUNDLE_SCHEMA_PROPERTIES["declared"]
    if errs := [e.message for e in jsonschema.Draft202012Validator(want).iter_errors(dict(declared))]:
        raise PackError(f"declared model: {errs[0]}"[:300])
    env.pop("declared", None)
    if declared:
        env["declared"] = scrub.Scrubber(literals).value(dict(declared))  # not counted: adding it again is a no-op
    return _rewrite_envelope(Path(out_dir), env)


def _rewrite_envelope(out_dir: Path, env: Json) -> Packed:
    """Write a changed bundle.json into out_dir's bundle and its archive (only the envelope changed)."""
    bdir = out_dir / BUNDLE_DIR
    files = {p.name: p.read_bytes() for p in sorted(bdir.iterdir()) if p.is_file()}
    files[bundle.ENVELOPE] = bundle.canonical_bytes(env)
    (bdir / bundle.ENVELOPE).write_bytes(files[bundle.ENVELOPE])
    arch = out_dir / ARCHIVE
    arch.write_bytes(archive_bytes(files))
    return Packed(env, bundle.sha256_bytes(files[bundle.ENVELOPE]), bdir, arch)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bg3bench.submission.pack", description=(__doc__ or "").splitlines()[0])
    ap.add_argument("run_dir", type=Path, help="the run dir (--add-render, --add-video: the renderer's output dir)")
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--attempt", type=int, help="this run's number in its cell on this install")
    ap.add_argument("--unsubmitted-valid", type=int, default=0, help="earlier valid runs of the cell not submitted")
    ap.add_argument("--add-render", action="store_true", help="add render.json and frames/ to the bundle in OUT_DIR")
    ap.add_argument("--add-video", action="store_true", help="set bundle.json's video from evidence.mp4 (--youtube)")
    ap.add_argument("--youtube", help="--add-video: the uploaded video's YouTube URL or id")
    ap.add_argument("--matrices", type=Path, default=MATRICES, help="the matrix queues (default: %(default)s)")
    a = ap.parse_args(argv)
    if not (a.add_render or a.add_video) and a.attempt is None:
        ap.error("--attempt is required")
    if a.add_video and not a.youtube:
        ap.error("--add-video needs --youtube")
    try:
        if a.add_video:
            p = add_video(a.run_dir, a.out_dir, a.youtube)
        elif a.add_render:
            p = add_render(a.run_dir, a.out_dir)
        else:
            if why := accepted.refusal(a.run_dir, a.matrices):
                raise PackError(f"{a.run_dir.name}: refused, {why}")
            p = pack(a.run_dir, a.out_dir, attempt=Attempt(a.attempt, a.unsubmitted_valid))
    except PackError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"bundle {p.bundle_sha256}  {p.archive}  ({p.envelope['scrub']['replacements']} scrubbed)")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
