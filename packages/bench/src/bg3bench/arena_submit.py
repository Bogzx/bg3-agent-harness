# pyright: basic
"""`bg3bench submit` for the community arena: a match dir (`<out>~m1/`) or a pairing dir (`<out>/`, both matches).

Each match is its own submission, step by step as a run's (bg3bench.serve.submit: prepare, add_render, add_video,
upload, poll, its state in <runtime>/submissions/<match dir name>/): pack and validate (arena_pack, arena_validate),
render the evidence video, print the YouTube title and description, and with the video's URL validate again and upload
the bundle to `POST /api/community-arena/submissions` with the header `X-Arena-Ticket: <ticket id>` (the site links the
ticket to the upload at once). A pairing dir's matches take `--video m1=URL --video m2=URL`; a match dir takes
`--video URL`. Before the upload the video link is checked on YouTube as the site checks it (R53, youtube_check): a
failed check stops the upload unless --send-anyway. In a terminal without --video, --dry-run or --no-open, each
match's URL is asked for after its render (bg3bench.guided). Run it again after any step: it goes on from where each
match is. A crashed match (no arena.json, its ticket ended invalid: D-y) is packed as a minimal invalid bundle and
uploaded with no video.
"""

from __future__ import annotations

import glob
import json
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TextIO
from urllib import request as urlrequest
from urllib.parse import urlparse

from bg3bench import __version__, arena_play, community_arena, guided, tickets, youtube_check
from bg3bench.serve import submit, video
from bg3bench.serve.panel import PanelError
from bg3bench.submission import arena_pack, arena_validate, pack, ticket_hash

Json = dict[str, Any]

SUBMISSIONS = "/api/community-arena/submissions"
TICKET_HEADER = "X-Arena-Ticket"
MATCH_VIDEO = re.compile(r"(m[12])=(.+)")
RESEND = "submission.resend.json"  # a submission in error's record while its match is uploaded again (resend)


class ArenaSubmission:
    """serve.submit's Bundler for an arena match: arena_pack and arena_validate against the community release."""

    def __init__(self, rel: community_arena.CommunityRelease, *, plumbing: bool = False):
        self.rel, self.plumbing = rel, plumbing

    def pack(
        self, run_dir: Path, out_dir: Path, *, attempt: int, unsubmitted_valid: int, literals: Sequence[str]
    ) -> tuple[str, Path]:
        try:
            p = arena_pack.pack_match(
                run_dir, out_dir, self.rel, literals=literals, plumbing=self.plumbing, panel_version=__version__
            )
        except pack.PackError as e:
            raise PanelError(str(e)) from None
        return p.bundle_sha256, p.bundle_dir

    def add_render(self, render_dir: Path, out_dir: Path, *, literals: Sequence[str]) -> tuple[str, Path]:
        try:
            p = arena_pack.add_render(render_dir, out_dir, literals)
        except pack.PackError as e:
            raise PanelError(str(e)) from None
        return p.bundle_sha256, p.bundle_dir

    def add_video(self, render_dir: Path, out_dir: Path, *, youtube: str) -> tuple[str, Path]:
        try:
            p = arena_pack.add_video(render_dir, out_dir, youtube)
        except pack.PackError as e:
            raise PanelError(str(e)) from None
        return p.bundle_sha256, p.bundle_dir

    def validate(self, bundle_dir: Path, *, literals: Sequence[str], submission: bool) -> dict[str, Any]:
        return arena_validate.validate(bundle_dir, self.rel, submission=submission, literals=literals).as_json()


@dataclass(frozen=True)
class ArenaSite(submit.HttpSite):
    """The site's community arena submission routes; the upload names its ticket in X-Arena-Ticket."""

    ticket_id: str = ""

    def post_submission(self, token: str, archive: bytes) -> tuple[int, dict[str, Any]]:
        import hashlib

        req = urlrequest.Request(
            f"{self.base}{SUBMISSIONS}",
            data=archive,
            method="POST",
            headers={
                **self.headers,
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/gzip",
                "X-Archive-Sha256": hashlib.sha256(archive).hexdigest(),
                TICKET_HEADER: self.ticket_id,
                "Accept": "application/json",
            },
        )
        return self._call(req)

    def get_submission(self, token: str, submission_id: str) -> tuple[int, dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", submission_id):
            raise PanelError(f"bad submission id {submission_id!r}")
        req = urlrequest.Request(
            f"{self.base}{SUBMISSIONS}/{submission_id}",
            headers={**self.headers, "Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        return self._call(req)


def is_arena(p: Path) -> bool:
    """A pairing dir or an arena match dir (not a run's)."""
    return (p / arena_play.PAIRING).is_file() or (arena_play.is_match_dir(p) and not (p / "manifest.json").is_file())


def match_dirs(p: Path) -> list[Path]:
    """The match dirs to submit: a pairing dir's played matches (sessions/<name>, beside it), or the match dir."""
    p = p.resolve()
    if not (p / arena_play.PAIRING).is_file():
        return [p]
    doc = pairing(p)
    return [p.parent / name for m, name in sorted(doc["matches"].items()) if (p.parent / name).is_dir()]


RELEASE_NAME = re.compile(r"community-arena-v[0-9]+")


def recorded_release(p: Path, dirs: Sequence[Path]) -> str | None:
    """The arena release a pairing (its pairing.json) or match (its ticket.json's cell) was played under, None when
    neither names one. A pairing played under community-arena-v1 is checked against v1 by a checkout whose default
    release is newer (SUBMIT-ARENA.md: players submit with main's bg3bench submit)."""
    from bg3bench.cli import Refused

    p = p.resolve()
    if (p / arena_play.PAIRING).is_file():
        name = pairing(p).get("release")
    else:
        try:
            name = json.loads((dirs[0] / tickets.TICKET_FILE).read_text(encoding="utf-8"))["cell"]["release"]
        except (OSError, ValueError, LookupError, TypeError):  # no ticket (a plumbing match) or not one: the default
            name = None
    if name is None:
        return None
    if not (isinstance(name, str) and RELEASE_NAME.fullmatch(name)):
        raise Refused(
            f"{p} names the arena release {name!r}, not a community arena release", "see bg3bench submit --help"
        )
    return name


JSON_TYPES = {list: "array", str: "string", int: "number", float: "number", bool: "boolean", type(None): "null"}


def pairing(p: Path) -> Json:
    """p's pairing.json as bg3bench arena --pair writes it; Refused naming what the file holds otherwise."""
    from bg3bench.cli import Refused

    f = p / arena_play.PAIRING
    v1 = arena_play.PAIRING_SCHEMA
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except OSError as e:
        found = f"not readable ({e})"
    except ValueError as e:  # UnicodeDecodeError is a ValueError
        found = f"not JSON ({e})"
    else:
        if not isinstance(doc, dict):
            found = f"a JSON {JSON_TYPES.get(type(doc), type(doc).__name__)}, not an object"
        elif "schema" not in doc:
            found = "a JSON object with no schema"
        elif doc["schema"] != v1:
            found = f"a {doc['schema']!r} file"
        elif not (isinstance(m := doc.get("matches"), dict) and all(isinstance(n, str) for n in m.values())):
            found = f"a {v1} file without its matches"
        else:
            return doc
    beside = sorted(d.name for d in p.parent.glob(f"{glob.escape(p.name)}~m*") if arena_play.is_match_dir(d))
    again = "play the pairing again from the arena release's tag"
    raise Refused(
        f"{f} is {found}: bg3bench submit reads a {v1} pairing.json, as bg3bench arena --pair writes it",
        f"submit one played match folder instead ({', '.join(beside)} beside it), or {again}"
        if beside
        else f"{again} (no {p.name}~m* match folder is beside it)",
    )


def videos(given: Sequence[str] | None, dirs: Sequence[Path]) -> dict[Path, str]:
    """--video values per match dir: `m1=URL`/`m2=URL` (a pairing), or one URL (one match). ValueError otherwise."""
    out: dict[Path, str] = {}
    for v in given or ():
        if m := MATCH_VIDEO.fullmatch(v):
            d = next((d for d in dirs if d.name.endswith(f"~{m.group(1)}")), None)
            if d is None:
                raise ValueError(f"--video {m.group(1)}=: no match {m.group(1)} here")
            out[d] = m.group(2)
        elif len(dirs) == 1 and not out:
            out[dirs[0]] = v
        else:
            raise ValueError("a pairing takes --video m1=<URL> --video m2=<URL>")
    return out


def render_job(match_dir: Path, bdir: Path, site_base: str | None, rel: community_arena.CommunityRelease) -> video.Job:
    """The renderer's inputs for a match: its title names the arena, the match and both players."""
    env = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8"))
    grade = json.loads((bdir / arena_pack.GRADE).read_text(encoding="utf-8"))
    p = env["players"]
    reason, winner = grade.get("reason"), grade.get("result")
    # the header's chip at the match's end (its arena_end second): e2e-v2-linux~m2 ended in a wipe that A won and
    # its video said "GOAL: NOT YET" to the last frame
    ending = {"wall_cap": "TIME CAP", "over_budget": "COST CAP"}.get(str(reason), "")
    if not ending and winner in ("A", "B", "draw") and reason:
        ending = f"{'DRAW' if winner == 'draw' else f'{winner} WON'}: {str(reason).replace('_', ' ').upper()}"
    return video.Job(
        run_dir=match_dir,
        source=bdir,
        out=video.out_dir(bdir),
        run_id=f"arena-{env['pairing'][:8]}-m{env['match']}",
        run_hash=env["run_hash"],
        title=f"Community arena · {env['arena']} · match {env['match']} · A {p['A']} vs B {p['B']}",
        task=f"Pairing {env['pairing']}, seed {env['seed']}. Both sides run by the submitter.",
        cap_min=float(rel.arena()["wall_cap_min"]),
        cost_kind=env["cost_kind"],
        site=(urlparse(site_base).hostname or "") if site_base else "",
        ending=ending,
        video_code=env["video_code"],
    )


@dataclass
class ArenaSubmitting:
    root: Path  # <runtime>/submissions
    rel: community_arena.CommunityRelease
    bundler: ArenaSubmission
    literals: list[str]
    token: str | None
    base: str | None
    render: Callable[[video.Job], None]
    now: Callable[[], float]
    ticket_site: Callable[[str, Mapping[str, str]], tickets.Site]
    environ: Mapping[str, str]
    site: Callable[[str, str], submit.Site]  # (base, ticket id)
    out: TextIO
    lines: list[str] = field(default_factory=list)
    youtube: youtube_check.Get = field(default_factory=lambda: youtube_check.http_get)
    send_anyway: bool = False

    def say(self, *lines: str) -> None:
        for ln in lines:
            print(ln, file=self.out)

    def resend_end(self, match_dir: Path) -> None:
        """A match's ticket end the site never got: one more try, never in the way."""
        if self.base:
            site = replace(self.ticket_site(self.base, self.environ), prefix=arena_play.TICKETS_PREFIX)
            tickets.deliver_end(
                match_dir, site, self.token, self.literals, self.now, streams=ticket_hash.is_arena_stream
            )


def arena_status(doc: Mapping[str, Any], base: str | None, d: Path, *, plumbing: bool = False) -> str:
    """A submitted match's status as the site has it (website src/arena/submissions.ts, counting.ts): an accepted match
    is listed on /community-arena, not on a run board (AB-13), a plumbing match as a plumbing test that never counts,
    an error is the site's check giving up, not pending, and a waiting match with a status_reason says the site's why;
    the other statuses read as a run's (cli.status_view)."""
    from bg3bench.cli import PENDING, status_view

    if doc.get("status") == "accepted":
        listed = f"accepted: listed on {base or 'the site'}/community-arena"
        if plumbing:
            return f"{listed} as a plumbing test, never counted"
        return f"{listed}, and its pairing counts only when both of its matches are accepted and valid"
    if doc.get("status") == "error":
        why = doc.get("status_reason")
        return "error: the site's check gave no verdict" + (f" ({why})" if why else "")
    if isinstance(why := doc.get("status_reason"), str) and why.strip() and doc.get("status") in PENDING:
        return f"Pending: {why.strip().removesuffix('.')}"  # the site says why the match waits (videoWaitReason)
    return status_view(doc, d)[0]


def _sent_plumbing(prepared: Any) -> bool:
    """The sent bundle says it is a plumbing match (bundle.json plumbing, arena_pack): the status poll doesn't keep it."""
    try:
        env = json.loads((Path(prepared["bundle_dir"]) / submit.ENVELOPE).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return isinstance(env, dict) and env.get("plumbing") is True


def submit_match(
    s: ArenaSubmitting,
    d: Path,
    url: str | None,
    *,
    dry_run: bool,
    repack: bool,
    again: str = "run the same command again",
) -> str:
    """One match through the steps; returns its state: "submitted", "video" (waits for its YouTube URL), "dry-run"."""
    from bg3bench.cli import Refused

    name = d.name
    st = submit.state(s.root, name)
    if st["submission"]:
        doc = st["submission"]
        if s.token and s.base:
            ticket = (pack.run_ticket(d) or {}).get("id", "")
            try:
                doc = submit.poll(s.root, name, token=s.token, site=s.site(s.base, ticket))
            except PanelError as e:
                raise Refused(str(e), "try again later: bg3bench submit shows the status") from None
        plumbing = s.bundler.plumbing or _sent_plumbing(st["prepared"])
        s.say(f"{name}: submitted ({doc.get('id')}), {arena_status(doc, s.base, d, plumbing=plumbing)}.")
        if doc.get("status") == "error" and s.token and s.base:
            return resend(s, d, name, st["prepared"], dry_run=dry_run)
        return "submitted"
    prepared = st["prepared"]
    final = isinstance(prepared, dict) and prepared.get("final") and "added" in (prepared.get("render") or {})
    if repack or not final:
        try:
            prepared = submit.prepare(
                d, s.root, s.bundler, attempt_n=0, unsubmitted_valid=0, literals=s.literals,
                resend_end=lambda _run: s.resend_end(d),
            )  # fmt: skip
        except PanelError as e:
            raise Refused(str(e), "submit a finished, ticketed match of the community arena (bg3bench arena)") from None
        if not prepared["verdict"].get("accepted"):
            show(s, name, prepared)
            raise Refused(f"{name}: the local validation rejects this match", "see the failed checks above")
        bdir = Path(prepared["bundle_dir"])
        if json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8")).get("crashed") is True:
            show(s, name, prepared)
            s.say(f"{name}: the match crashed (no arena.json): it goes as invalid, harness_failure, with no video.")
            return send(s, d, name, prepared, dry_run=dry_run, video=False)
        job = render_job(d, bdir, s.base, s.rel)
        s.say(f"{name}: rendering the evidence video (a few minutes per hour of match)...")
        try:
            s.render(job)
        except PanelError as e:
            raise Refused(str(e), "a match needs its recording (recording on) and ffmpeg on PATH") from None
        prepared = submit.add_render(
            s.root, name, s.bundler, bundle_dir=bdir, render_dir=job.out, literals=s.literals, now=s.now()
        )
        if err := (prepared.get("render") or {}).get("error"):
            raise Refused(err, "render again: bg3bench submit --repack")
    bdir = Path(prepared["bundle_dir"])
    if url is None:
        env = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8"))
        title, description = arena_pack.video_text(env)
        m = f"m{env['match']}="
        s.say(
            f"{name}: evidence video {Path(prepared['render']['dir']) / video.VIDEO}",
            "  Upload it to YouTube (unlisted or public, embedding allowed) with exactly this title and description:",
            f"    title:       {title}",
            f"    description: {description}",
            f"  Then pass --video {m}<its YouTube URL> (a match dir alone: --video <URL>).",
        )
        return "video"
    try:
        prepared = submit.add_video(
            s.root, name, s.bundler, bundle_sha256=prepared["bundle_sha256"], youtube_url=url, literals=s.literals
        )
    except PanelError as e:
        raise Refused(str(e), "pass the video's YouTube URL (youtube.com/watch?v=..., youtu.be/...)") from None
    show(s, name, prepared)
    if not prepared["verdict"].get("accepted"):
        raise Refused(f"{name}: the local validation rejects this match", "see the failed checks above")
    env = json.loads((Path(prepared["bundle_dir"]) / submit.ENVELOPE).read_text(encoding="utf-8"))
    code = str(env["video_code"])
    checked = youtube_check.check(
        env["video"]["youtube_id"], code, "the ticket's video code", arena_pack.video_text(env)[0], s.youtube,
        s.environ,
    )  # fmt: skip

    def say(*lines: str) -> None:
        s.say(*(f"{name}: {ln}" for ln in lines))

    if refused := youtube_check.gate(
        checked, say, needle=code, send_anyway=s.send_anyway, site_then="the site rejects the match", again=again
    ):
        raise Refused(f"{name}: {refused[0]}", refused[1])
    return send(s, d, name, prepared, dry_run=dry_run, video=True)


def video_hint(s: ArenaSubmitting, d: Path) -> tuple[Path, str, int]:
    """A rendered match's evidence.mp4, the title to upload it with, and its match number."""
    prepared = submit.state(s.root, d.name)["prepared"]
    env = json.loads((Path(prepared["bundle_dir"]) / submit.ENVELOPE).read_text(encoding="utf-8"))
    return Path(prepared["render"]["dir"]) / video.VIDEO, arena_pack.video_text(env)[0], int(env["match"])


def resend(s: ArenaSubmitting, d: Path, name: str, prepared: Json, *, dry_run: bool) -> str:
    """Upload again a match whose submission the site ended in error (its check gave no verdict, e.g. YouTube didn't
    answer R53's lookup on its last try: website src/arena/internal.ts videoUnanswered). The site's submit route takes
    the ticket and the same bundle again once no queued, validating or accepted submission holds them. The old
    submission.json waits aside (RESEND) until the upload is in, then its id joins the new one's "earlier"; a refused
    upload puts it back. Never for any other status."""
    s.say(f"{name}: the site checks a match whose check ended in error when it comes again: uploading it again.")
    bdir = Path(prepared["bundle_dir"])
    crashed = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8")).get("crashed") is True
    if dry_run:
        return send(s, d, name, prepared, dry_run=True, video=not crashed)
    record = s.root / name / submit.SUBMISSION
    record.replace(s.root / name / RESEND)
    try:
        return send(s, d, name, prepared, dry_run=False, video=not crashed)
    finally:
        if (aside := s.root / name / RESEND).is_file() and not record.is_file():
            aside.replace(record)


def send(s: ArenaSubmitting, d: Path, name: str, prepared: Json, *, dry_run: bool, video: bool) -> str:
    """Upload a match's accepted bundle with its ticket's id (dry_run: say so and stop)."""
    from bg3bench.cli import Refused

    if dry_run:
        s.say(f"{name}: dry run, nothing was uploaded.")
        return "dry-run"
    if not s.token or not s.base:
        raise Refused("no site token or site URL", tickets.LOGIN_STEP)
    ticket = pack.run_ticket(d) or {}
    try:
        doc = submit.upload(
            s.root, name, bundle_sha256=prepared["bundle_sha256"], token=s.token, site=s.site(s.base, ticket["id"]),
            resend_end=lambda _run: s.resend_end(d), video=video,
        )  # fmt: skip
    except (PanelError, KeyError) as e:
        raise Refused(str(e), "fix what the site names, or try again later (the bundle stays prepared)") from None
    if (aside := s.root / name / RESEND).is_file():  # an upload again (resend): the new record keeps the earlier ids
        old = json.loads(aside.read_text(encoding="utf-8"))
        doc = {**doc, "earlier": [*old.get("earlier", []), old["id"]]}
        (s.root / name / submit.SUBMISSION).write_text(
            json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        aside.unlink()
    s.say(f"{name}: uploaded, submission {doc['id']}.")
    return "submitted"


def show(s: ArenaSubmitting, name: str, prepared: Json) -> None:
    v = prepared["verdict"]
    s.say(f"{name}: local validation {'accepted' if v.get('accepted') else 'REJECTED'}")
    for c in v.get("checks") or []:
        if c.get("ok") is False:
            s.say(f"  {c['code']} {'flag' if c.get('severity') == 'flag' else 'failed'}: {c.get('detail')}")
    if unrun := [c["code"] for c in v.get("checks") or [] if c.get("ok") is None]:
        s.say(f"  not checked here (the site's job runs them): {', '.join(unrun)}")
    if v.get("accepted"):
        files = prepared["files"]
        s.say(f"  {len(files)} files would leave this machine to {s.base or 'the site'}{SUBMISSIONS}:")
        for f in files:
            s.say(f"    {f['name']:<20} {f['bytes']:>12,} bytes")


def submit_cmd(a: Any, deps: Any, out: TextIO) -> int:
    """`bg3bench submit` on a pairing or match dir."""
    from bg3bench.cli import Refused, _site, _token

    dirs = match_dirs(a.run_dir)
    if not dirs:
        raise Refused(f"{a.run_dir} has no played match", "play one with bg3bench arena --pair")
    runtime = a.runtime or dirs[0].parent.parent
    try:
        name = None if a.arena_release else recorded_release(Path(a.run_dir), dirs)
        rel = community_arena.load(a.arena_release or community_arena.release_path(name or community_arena.DEFAULT))
        urls = videos(a.video, dirs)
    except (community_arena.ArenaReleaseError, ValueError) as e:
        raise Refused(str(e), "see bg3bench submit --help") from None
    base = _site(a.site, deps.environ)
    token = _token(base, a.token_file, deps.environ)
    s = ArenaSubmitting(
        root=Path(runtime) / submit.SUBMISSIONS,
        rel=rel,
        bundler=ArenaSubmission(rel, plumbing=a.plumbing),
        literals=tickets.literals(Path(a.repo) / ".env", token),
        token=token,
        base=base,
        render=deps.render,
        now=deps.now,
        ticket_site=deps.ticket_site,
        environ=deps.environ,
        site=deps.arena_site,
        out=out,
        youtube=deps.youtube,
        send_anyway=a.send_anyway,
    )
    guide: guided.Guide | None = deps.guide if deps.guide.wanted(a) else None
    states: dict[Path, str] = {}
    pasted: dict[Path, tuple[str, str]] = {}  # each match's pasted URL and its --video value
    for d in dirs:
        states[d] = submit_match(s, d, urls.get(d), dry_run=a.dry_run, repack=a.repack)
        if states[d] == "video" and guide is not None:
            mp4, title, m = video_hint(s, d)
            prompt = f"{d.name}: YouTube URL of match {m}'s uploaded video (Enter alone stops here): "
            if (url := guide.url(out, mp4, title, prompt)) is None:
                guide = None  # stop asking: the rest wait for --video, as without a terminal
            else:
                pasted[d] = url, f"m{m}={url}" if len(dirs) == 2 else url
    # every link is asked before any is checked, so a link that fails names the --video of each match not sent yet: a
    # re-run with --video isn't guided, and the other match would wait for a third run
    for i, d in enumerate(dirs):
        if d in pasted:
            again = "run it again with " + " ".join(
                f"--video {shlex.quote(pasted[e][1])}" for e in dirs[i:] if e in pasted
            )
            states[d] = submit_match(s, d, pasted[d][0], dry_run=a.dry_run, repack=a.repack, again=again)
    if len(dirs) == 2 and list(states.values()).count("submitted") == 1:
        s.say("Submit the other match too: a pairing counts only when both of its matches are submitted.")
    return 0
