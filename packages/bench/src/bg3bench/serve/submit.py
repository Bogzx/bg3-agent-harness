# pyright: basic
"""Submit from the panel: pack and validate a run locally, show the result and the exact files, upload, poll.

Four steps, each a request of its own so the user sees what goes out before it goes:

1. `prepare`: the run is packed (bg3bench.submission.pack, through a `Bundler`) into
   runtime/submissions/<run_id>/<k>/ (a new k each time: pack never overwrites) and validated there (the same
   validator the site runs). prepared.json keeps the bundle hash, the verdict and the file list.
2. `add_video`: once the evidence video is rendered (below) and the user has uploaded its evidence.mp4 to YouTube,
   the link they paste goes into bundle.json's `video` (bg3bench.submission.pack's video operation, through the
   `Bundler`), and the bundle is validated again.
3. `upload`: only the bundle the user saw last (the caller names its hash, so a re-pack in between is refused), only
   when bundle.json names its video and its verdict is accepted, with the site token from Settings: bundle.json, the
   bundle.tar.gz beside the bundle dir (the same files; the site reads the video from bundle.json) goes to the site
   (`Site`) as the body of one POST with its sha256 in X-Archive-Sha256. The site only queues it: its job runs every
   check, so the answer is "queued" and a bad bundle shows in `poll`, not at upload. submission.json keeps the id.
4. `poll`: the submission's status from the site, saved to submission.json.

Between 2 and 3, `check` asks YouTube about the linked video as `bg3bench submit` does (bg3bench.youtube_check, the
site's rule E01): the panel shows the same lines, and the panel's upload runs it again just before the POST, where a
failed check stops it unless the user ticks Send anyway (a check that can't run goes on).

Prepare validates the record only (the validator's submission=False: no render yet). Render video (video.py)
renders from the prepared bundle; once the render has ended well, `add_render` puts its render.json and frames into
that bundle (bg3bench.submission.pack's add_render), validates it again as a submission (render and frames required)
and rewrites prepared.json with the new bundle hash, file list and that verdict ("final": true). The run_hash, and so
the video's id line, stays the same. Upload takes only a final bundle with its video.

The site token and the .env values never appear in a response: the values are passed to the pack's scrub and the
validator's scrub check only.

A ticketed run whose end the site never got (bg3bench.tickets: offline as it finished) tries again at `prepare` and at
`upload`, through the `resend_end` the panel passes. Until it lands the site shows the run as "no result".
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib import error as urlerror
from urllib import request as urlrequest

from bg3bench import tickets, youtube_check
from bg3bench.serve.panel import PanelError
from bg3bench.serve.video import VIDEO

SUBMISSIONS = "submissions"  # runtime/submissions/<run_id>/
PREPARED = "prepared.json"
SUBMISSION = "submission.json"
ENVELOPE = "bundle.json"
ARCHIVE = "bundle.tar.gz"  # beside the bundle dir: what Upload sends
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
SITE_THEN = "the site holds the run for review or rejects it, depending on the account"  # a video that fails E01
PANEL_AGAIN = "press Check link, then Upload"  # the panel's step once the video is fixed (bg3bench submit: run again)
TIMEOUT_S = 60.0


class Bundler(Protocol):
    def pack(
        self, run_dir: Path, out_dir: Path, *, attempt: int, unsubmitted_valid: int, literals: Sequence[str]
    ) -> tuple[str, Path]:
        """Pack run_dir into out_dir: (bundle sha256, bundle dir). PanelError when the run can't be packed."""
        ...

    def validate(self, bundle_dir: Path, *, literals: Sequence[str], submission: bool) -> dict[str, Any]:
        """The validator's verdict as JSON: {"accepted", "flags", "checks": [{code, ok, severity, detail}], ...};
        submission=False leaves out the render's checks (before the render), True requires the render."""
        ...

    def add_render(self, render_dir: Path, out_dir: Path, *, literals: Sequence[str]) -> tuple[str, Path]:
        """Add render_dir's render.json and frames/ to the bundle packed in out_dir: (new bundle sha256, bundle dir).
        PanelError when it is refused (a render for another run_hash, one there already, the size caps)."""
        ...

    def add_video(self, render_dir: Path, out_dir: Path, *, youtube: str) -> tuple[str, Path]:
        """Name the YouTube upload of render_dir's evidence.mp4 (`youtube`: its id or a watch, youtu.be or shorts URL)
        in bundle.json's `video` of the bundle packed in out_dir: (new bundle sha256, bundle dir). PanelError when it
        is refused (not a YouTube video id or URL, a render for another run_hash)."""
        ...


class Site(Protocol):
    def post_submission(self, token: str, archive: bytes) -> tuple[int, dict[str, Any]]:
        """POST /api/submissions with the bundle.tar.gz bytes as the body: (HTTP status, JSON body)."""
        ...

    def get_submission(self, token: str, submission_id: str) -> tuple[int, dict[str, Any]]:
        """GET /api/submissions/<id>: (HTTP status, JSON body)."""
        ...


class BenchSubmission:
    """The real Bundler: bg3bench.submission's pack and validate against the suite's release file."""

    def __init__(self, release: Path | None, panel_version: str):
        self.release, self.panel_version = release, panel_version

    def _mod(self, name: str) -> Any:
        try:
            return importlib.import_module(f"bg3bench.submission.{name}")
        except ImportError:
            raise PanelError("this bench has no bg3bench.submission yet: it can't pack a run") from None

    def _release_doc(self) -> dict[str, Any] | None:
        doc = _read_json(self.release) if self.release else None
        return doc if isinstance(doc, dict) else None

    def pack(
        self, run_dir: Path, out_dir: Path, *, attempt: int, unsubmitted_valid: int, literals: Sequence[str]
    ) -> tuple[str, Path]:
        pack = self._mod("pack")
        doc = self._release_doc()
        try:
            p = pack.pack(
                run_dir,
                out_dir,
                attempt=pack.Attempt(attempt, unsubmitted_valid),
                literals=literals,
                panel_version=self.panel_version,
                ticket_required=None if doc is None else doc.get("tickets") is not None,
            )
        except pack.PackError as e:
            raise PanelError(str(e)) from None
        return p.bundle_sha256, p.bundle_dir

    def add_render(self, render_dir: Path, out_dir: Path, *, literals: Sequence[str]) -> tuple[str, Path]:
        pack = self._mod("pack")
        try:
            p = pack.add_render(render_dir, out_dir, literals)
        except pack.PackError as e:
            raise PanelError(str(e)) from None
        return p.bundle_sha256, p.bundle_dir

    def add_video(self, render_dir: Path, out_dir: Path, *, youtube: str) -> tuple[str, Path]:
        pack = self._mod("pack")
        try:
            p = pack.add_video(render_dir, out_dir, youtube)
        except pack.PackError as e:
            raise PanelError(str(e)) from None
        return p.bundle_sha256, p.bundle_dir

    def validate(self, bundle_dir: Path, *, literals: Sequence[str], submission: bool) -> dict[str, Any]:
        validate = self._mod("validate")
        if self.release is None or not self.release.is_file():
            raise PanelError(f"no release file of the suite to validate against ({self.release}): see --release")
        release = validate.Release.from_json(json.loads(self.release.read_text(encoding="utf-8")))
        ran = _read_json(bundle_dir.parent / tickets.TICKET_FILE)  # the pack's copy: what the run told the site
        end = ran.get("end") if isinstance(ran, dict) else None
        verdict = validate.validate(
            bundle_dir, release, where="panel", submission=submission, literals=literals, local_end=end
        )
        return verdict.as_json()


def site_url(url: str | None) -> str:
    """The site's base URL: https, or http on this machine only (a local copy of the site)."""
    try:
        return tickets.base_url(url)
    except ValueError as e:
        raise PanelError(str(e)) from None


Open = Callable[..., Any]
NO_ANSWER = "the site didn't answer"  # a PanelError's start when no HTTP status came back at all


@dataclass(frozen=True)
class HttpSite:
    """The real Site: the site's JSON API over HTTPS (standard library). `headers`: the Access service token from the
    environment, for a site behind Cloudflare Access (staging)."""

    base: str
    urlopen: Open = tickets.open_url
    headers: Mapping[str, str] = field(default_factory=lambda: tickets.access_headers(os.environ))

    def _call(self, req: urlrequest.Request) -> tuple[int, dict[str, Any]]:
        try:
            with self.urlopen(req, timeout=TIMEOUT_S) as r:
                status, raw, retry = r.status, r.read(), r.headers.get("Retry-After")
        except urlerror.HTTPError as e:
            status, raw, retry = e.code, e.read(), e.headers.get("Retry-After")
        except (urlerror.URLError, OSError) as e:
            raise PanelError(f"{NO_ANSWER}: {getattr(e, 'reason', e)}") from None
        try:
            body: Any = json.loads(raw) if raw else {}
        except ValueError:
            body = {"error": {"code": "not_json", "message": f"HTTP {status}, not JSON"}}
        body = body if isinstance(body, dict) else {"error": {"code": "not_json", "message": "not a JSON object"}}
        if retry is not None:
            body = {**body, "retry_after": retry}
        return status, body

    def post_submission(self, token: str, archive: bytes) -> tuple[int, dict[str, Any]]:
        req = urlrequest.Request(
            f"{self.base}/api/submissions",
            data=archive,
            method="POST",
            headers={
                **self.headers,
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/gzip",
                "X-Archive-Sha256": hashlib.sha256(archive).hexdigest(),
                "Accept": "application/json",
            },
        )
        return self._call(req)

    def get_submission(self, token: str, submission_id: str) -> tuple[int, dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", submission_id):
            raise PanelError(f"bad submission id {submission_id!r}")
        req = urlrequest.Request(
            f"{self.base}/api/submissions/{submission_id}",
            headers={**self.headers, "Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        return self._call(req)


def attempt(rows: Sequence[Mapping[str, Any]], run_dir: str, submitted: Callable[[str], bool]) -> tuple[int, int]:
    """(n, unsubmitted_valid) of a run in its cell (scenario, model, condition) on this install: n counts the cell's
    runs up to this one by creation time; unsubmitted_valid the earlier valid ones not submitted."""
    me = next((r for r in rows if r["dir"] == run_dir), None)
    if me is None:
        raise PanelError(f"no finished run {run_dir!r}")
    cell = [
        r for r in rows if (r["scenario"], r["model"], r["condition"]) == (me["scenario"], me["model"], me["condition"])
    ]
    cell.sort(key=lambda r: (r["created"] or 0.0, r["dir"]))
    i = cell.index(me)
    return i + 1, sum(1 for r in cell[:i] if r["valid"] and not submitted(r["dir"]))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, doc: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _safe_name(run_dir: Any) -> str:
    """A run dir's bare name from a request body: anything else (a missing "run", a number, a path) is refused."""
    if not isinstance(run_dir, str) or not re.fullmatch(r"[A-Za-z0-9_.+@~-]{1,200}", run_dir) or run_dir in (".", ".."):
        raise PanelError(f"bad run {run_dir!r}")
    return run_dir


def submitted(root: Path, run_dir: str) -> bool:
    return (root / run_dir / SUBMISSION).is_file()


def bundle_listing(bundle_dir: Path) -> list[dict[str, Any]]:
    """bundle.json and the files it lists, with their sizes: exactly what upload sends."""
    env = _read_json(bundle_dir / ENVELOPE)
    if not isinstance(env, dict) or not isinstance(env.get("files"), list):
        raise PanelError(f"{bundle_dir}: no readable {ENVELOPE}")
    names = [ENVELOPE] + [f["name"] for f in env["files"]]
    for n in names:
        if not isinstance(n, str) or "/" in n or n.startswith(".") or not (bundle_dir / n).is_file():
            raise PanelError(f"{bundle_dir}: bundle file {n!r} is missing or not a bare name")
    return [{"name": n, "bytes": (bundle_dir / n).stat().st_size} for n in names]


def prepare(
    run_dir: Path,
    root: Path,
    bundler: Bundler,
    *,
    attempt_n: int,
    unsubmitted_valid: int,
    literals: Sequence[str],
    resend_end: Callable[[str], object] = lambda run: None,
) -> dict[str, Any]:
    """Pack and validate run_dir into root/<run>/<k>/; returns what the Submit dialog shows."""
    base = root / run_dir.name
    if (base / SUBMISSION).is_file():
        raise PanelError(f"{run_dir.name} is submitted already")
    resend_end(run_dir.name)
    base.mkdir(parents=True, exist_ok=True)
    k = 1 + max((int(p.name) for p in base.iterdir() if p.is_dir() and p.name.isdigit()), default=0)
    sha, bdir = bundler.pack(
        run_dir, base / str(k), attempt=attempt_n, unsubmitted_valid=unsubmitted_valid, literals=literals
    )
    verdict = bundler.validate(bdir, literals=literals, submission=False)
    view = {
        "run": run_dir.name,
        "bundle_sha256": sha,
        "bundle_dir": str(bdir),
        "files": bundle_listing(bdir),
        "verdict": verdict,
        "attempt": {"n": attempt_n, "unsubmitted_valid": unsubmitted_valid},
        "final": False,  # validated without its render: Upload waits for the render (add_render)
    }
    _write_json(base / PREPARED, view)
    return view


def site_error(status: int, body: Mapping[str, Any]) -> str:
    raw = body.get("error")
    err: dict[str, Any] = raw if isinstance(raw, dict) else {}
    msg = f"the site refused it (HTTP {status}): {err.get('message') or err.get('code') or 'no reason given'}"
    if status == 429 and body.get("retry_after"):
        msg += f"; try again in {body['retry_after']} s"
    if failed := [c.get("code") for c in err.get("checks") or [] if isinstance(c, dict) and c.get("ok") is False]:
        msg += f"; failed checks: {', '.join(map(str, failed))}"
    return msg


def _prepared(base: Path, run: str, bundle_sha256: Any) -> dict[str, Any]:
    """The prepared view the user saw (they name its bundle hash) of a run not submitted yet."""
    prepared = _read_json(base / PREPARED)
    if not isinstance(prepared, dict):
        raise PanelError(f"{run}: validate it first (no prepared bundle)")
    if bundle_sha256 != prepared["bundle_sha256"]:
        raise PanelError(f"{run}: the bundle changed since you saw it: validate again")
    if (base / SUBMISSION).is_file():
        raise PanelError(f"{run} is submitted already")
    return prepared


def bundle_video(bundle_dir: Path) -> str | None:
    """The YouTube id bundle.json's `video` names, or None (not added yet)."""
    env = _read_json(bundle_dir / ENVELOPE)
    vid = (env.get("video") or {}).get("youtube_id") if isinstance(env, dict) else None
    return vid if isinstance(vid, str) and YOUTUBE_ID.fullmatch(vid) else None


def add_video(
    root: Path, run: str, bundler: Bundler, *, bundle_sha256: Any, youtube_url: Any, literals: Sequence[str]
) -> dict[str, Any]:
    """Name the user's YouTube upload of the rendered evidence.mp4 in the prepared bundle's bundle.json, validate it
    again as a submission and update prepared.json (bundle hash, files, verdict, "video": {"youtube_id"})."""
    base = root / _safe_name(run)
    prepared = _prepared(base, run, bundle_sha256)
    render: dict[str, Any] = prepared.get("render") or {}
    if not prepared.get("final") or "added" not in render:
        raise PanelError(f"{run}: render the evidence video first, then upload its {VIDEO} to YouTube")
    mp4 = Path(render["dir"]) / VIDEO
    if not mp4.is_file():
        raise PanelError(f"{run}: the rendered {mp4} is gone: render the video again")
    if not isinstance(youtube_url, str) or not youtube_url.strip():
        raise PanelError("youtube_url must be the YouTube video's URL or id")
    sha, bdir = bundler.add_video(mp4.parent, Path(prepared["bundle_dir"]).parent, youtube=youtube_url)
    vid = bundle_video(bdir)
    if vid is None:
        raise PanelError(f"{run}: the pack wrote no YouTube id into bundle.json")
    view = {
        **prepared,
        "bundle_sha256": sha,
        "files": bundle_listing(bdir),
        "verdict": bundler.validate(bdir, literals=literals, submission=True),
        "video": {"youtube_id": vid},
    }
    _write_json(base / PREPARED, view)
    return view


def videos_todo(root: Path) -> list[dict[str, Any]]:
    """Every rendered run (its bundle is final with the render added) that has no YouTube link and isn't submitted yet:
    the run, its bundle hash, the evidence.mp4 path and size, and the title and description to upload it with. The
    title holds the run id, which E01 checks against the video's YouTube title."""
    out: list[dict[str, Any]] = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        prepared = _read_json(d / PREPARED)
        if not isinstance(prepared, dict) or (d / SUBMISSION).is_file() or not prepared.get("final"):
            continue
        render = prepared.get("render")
        if not isinstance(render, dict) or "added" not in render or prepared.get("video"):
            continue
        bdir = Path(prepared["bundle_dir"])
        env = _read_json(bdir / ENVELOPE)
        mp4 = Path(render["dir"]) / VIDEO
        if not isinstance(env, dict) or not mp4.is_file() or bundle_video(bdir):
            continue
        title, description = video_text(env)
        out.append({
            "run": d.name,
            "run_id": str(env["run_id"]),
            "bundle_sha256": prepared["bundle_sha256"],
            "path": str(mp4),
            "bytes": mp4.stat().st_size,
            "title": title,
            "description": description,
        })  # fmt: skip
    return out


def video_text(env: Mapping[str, Any]) -> tuple[str, str]:
    """The YouTube title and description to upload a bundle's evidence.mp4 with (bundle.json `env`): the title holds the
    run id, which E01 checks against the video's YouTube title."""
    run_id, model = str(env["run_id"]), (env.get("model") or {}).get("slug")
    title = f"BG3 Bench {run_id}"
    return title, f"BG3 Bench run {run_id}: {env.get('scenario')}, {model}. Evidence video of the recorded run."


def link_check(env: Mapping[str, Any], get: youtube_check.Get, environ: Mapping[str, str]) -> youtube_check.Check:
    """The site's rule (E01) on the YouTube video bundle.json `env` names: its title must hold the run id."""
    run_id = str(env["run_id"])
    return youtube_check.check(env["video"]["youtube_id"], run_id, "the run id", video_text(env)[0], get, environ)


def video_check(
    bundle_dir: Path, get: youtube_check.Get, environ: Mapping[str, str], *, send_anyway: bool
) -> dict[str, Any]:
    """link_check and youtube_check.gate on a bundle with its video: {"ok" (None: it couldn't run), "lines" (what
    `bg3bench submit` says), "refused": [error, next step] when it stops the upload (failed, no send_anyway)}."""
    env = _read_json(bundle_dir / ENVELOPE)
    if not isinstance(env, dict) or bundle_video(bundle_dir) is None:
        raise PanelError(f"{bundle_dir}: add the YouTube link of its evidence video first")
    c, lines = link_check(env, get, environ), list[str]()
    refused = youtube_check.gate(
        c, lambda *ln: lines.extend(ln), needle=str(env["run_id"]), send_anyway=send_anyway, site_then=SITE_THEN,
        again=PANEL_AGAIN,
    )  # fmt: skip
    return {"ok": c.ok, "lines": lines, "refused": list(refused) if refused else None}


def check(
    root: Path, run: str, *, bundle_sha256: Any, get: youtube_check.Get, environ: Mapping[str, str]
) -> dict[str, Any]:
    """video_check on the prepared bundle the user saw last (they name its hash); nothing is sent to the site."""
    prepared = _prepared(root / _safe_name(run), run, bundle_sha256)
    return video_check(Path(prepared["bundle_dir"]), get, environ, send_anyway=False)


def refusal(checked: Mapping[str, Any]) -> str:
    """A video_check that stops the upload, as one message: what it said, what is wrong and what to do."""
    error, next_step = checked["refused"]
    return " ".join([*checked["lines"], f"{error[:1].upper()}{error[1:]}.", f"Next: {next_step}."])


def save_prepared(root: Path, run: str, view: Mapping[str, Any]) -> None:
    """Write a run's prepared view (what prepare, add_render and add_video keep) after another step changed it."""
    _write_json(root / _safe_name(run) / PREPARED, view)


def add_videos(root: Path, items: Any, bundler: Bundler, *, literals: Sequence[str]) -> list[dict[str, Any]]:
    """add_video for each {"run", "bundle_sha256", "youtube_url"} (the hash videos_todo listed, so a re-pack in
    between is refused): a result {"run", "ok": true, "video": {...}} or {"run", "ok": false, "error"} per item; one
    refusal doesn't stop the rest."""
    if not isinstance(items, list) or not items:
        raise PanelError("items must be a list of {run, bundle_sha256, youtube_url}")
    results: list[dict[str, Any]] = []
    for it in items:
        run = it.get("run") if isinstance(it, dict) else None
        try:
            if not isinstance(run, str):
                raise PanelError("each item needs a run")
            view = add_video(
                root, run, bundler, bundle_sha256=it.get("bundle_sha256"), youtube_url=it.get("youtube_url"),
                literals=literals,
            )  # fmt: skip
            results.append({"run": run, "ok": True, "video": view["video"]})
        except PanelError as e:
            results.append({"run": run, "ok": False, "error": str(e)})
    return results


def upload(
    root: Path,
    run: str,
    *,
    bundle_sha256: Any,
    token: str | None,
    site: Site,
    resend_end: Callable[[str], object] = lambda run: None,
    video: bool = True,
    before_send: Callable[[Path], object] = lambda bundle_dir: None,
) -> dict[str, Any]:
    """Send the prepared bundle; `video` False for a bundle that has none (a crashed arena match, D-y). `before_send`
    gets the bundle dir once every local refusal has passed, before the POST: a PanelError there stops the upload."""
    base = root / _safe_name(run)
    prepared = _prepared(base, run, bundle_sha256)
    resend_end(run)
    if video and not prepared.get("final"):
        raise PanelError(f"{run}: render the evidence video first: the site takes the bundle with its render")
    bdir = Path(prepared["bundle_dir"])
    vid = bundle_video(bdir)
    if video and vid is None:
        raise PanelError(f"{run}: add the YouTube link of its evidence video first: the site needs it in bundle.json")
    if not prepared["verdict"].get("accepted"):
        raise PanelError(f"{run}: the local validation rejects this bundle; the site would too")
    if not token:
        raise PanelError("no site token: create one on the site and save it in Settings")
    listing = bundle_listing(bdir)
    if listing != prepared["files"]:
        raise PanelError(f"{run}: the bundle's files changed since validation: validate again")
    archive = bdir.parent / ARCHIVE
    if not archive.is_file():
        raise PanelError(f"{run}: {archive} is missing: validate again")
    before_send(bdir)
    status, body = site.post_submission(token, archive.read_bytes())
    if status != 202 or not isinstance(body.get("id"), str):
        raise PanelError(site_error(status, body))
    doc = {
        "id": body["id"],
        "status": body.get("status", "queued"),
        "bundle_sha256": prepared["bundle_sha256"],
        "archive_sha256": body.get("archive_sha256"),
        "flags": body.get("flags", []),
        "youtube_id": vid,
    }
    _write_json(base / SUBMISSION, doc)
    return doc


def poll(root: Path, run: str, *, token: str | None, site: Site) -> dict[str, Any]:
    base = root / _safe_name(run)
    doc = _read_json(base / SUBMISSION)
    if not isinstance(doc, dict):
        raise PanelError(f"{run} is not submitted")
    if not token:
        raise PanelError("no site token: save it in Settings")
    status, body = site.get_submission(token, doc["id"])
    if status != 200:
        raise PanelError(site_error(status, body))
    # what the status page shows besides the status: the admin's reason and the next steps (bg3bench submit says them)
    keep = ("status", "flags", "checks", "run_url", "updated", "retry_after", "status_reason", "next", "review", "run")
    doc = {**doc, **{k: body[k] for k in keep if k in body}}
    _write_json(base / SUBMISSION, doc)
    return doc


def state(root: Path, run: str) -> dict[str, Any]:
    """What the Results screen knows of a run's submission: the prepared bundle and the site's last answer."""
    base = root / _safe_name(run)
    return {"prepared": _read_json(base / PREPARED), "submission": _read_json(base / SUBMISSION)}


def add_render(
    root: Path, run: str, bundler: Bundler, *, bundle_dir: Path, render_dir: Path, literals: Sequence[str], now: float
) -> dict[str, Any]:
    """Put a finished render of bundle_dir into it, validate it as a submission and update prepared.json (bundle hash,
    files, the verdict, "final", "render": {"dir", "added"}); a refusal goes into "render" as {"dir", "error"}. PanelError when bundle_dir is no longer the prepared
    bundle (validated again since) or the run is submitted already."""
    base = root / _safe_name(run)
    prepared = _read_json(base / PREPARED)
    if not isinstance(prepared, dict) or prepared.get("bundle_dir") != str(bundle_dir):
        raise PanelError(f"{run}: the render was made for a bundle that is no longer the prepared one: render again")
    if (base / SUBMISSION).is_file():
        raise PanelError(f"{run} is submitted already")
    try:
        sha, bdir = bundler.add_render(render_dir, bundle_dir.parent, literals=literals)
    except PanelError as e:
        view = {**prepared, "render": {"dir": str(render_dir), "error": str(e)}}
    else:
        view = {
            **prepared,
            "bundle_sha256": sha,
            "files": bundle_listing(bdir),
            "render": {"dir": str(render_dir), "added": now},
        }
        try:
            view["verdict"] = bundler.validate(bdir, literals=literals, submission=True)
            view["final"] = True
        except PanelError as e:
            view["render"]["error"] = f"the bundle with its render couldn't be validated: {e}"
    _write_json(base / PREPARED, view)
    return view
