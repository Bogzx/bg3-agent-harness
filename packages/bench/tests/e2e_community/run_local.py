"""The community happy path, bench side, against a real local copy of the site (`wrangler dev`), for the website E2E to
call. A test tool: the run is a committed v0.11 fixture played back under a real ticket (community_replay), never a
way to submit a run that wasn't played.

    python packages/bench/tests/e2e_community/run_local.py --site http://127.0.0.1:8787 --token-file TOKEN \\
        [--work DIR] [--no-ticket] [--video URL] [--wait-s N]

with bench importable: `uv run python ...` from the repo root, or the repo's Python with PYTHONPATH naming
packages/{bench,harness,playthrough}/src and bridge/src.

Steps, each printed as it goes, then one JSON line on stdout with what the website E2E checks next:
1. token: the site token from --token-file (made on the local site's token page or by `bg3bench login`; never
   printed). The site needs TICKET_SUITES containing bench-v0.11 and SUBMIT_MODE that lets the token's user submit.
2. ticketed replay (skipped with --no-ticket): a ticket from the site, the fixture's times moved to now and its lines
   played back in real time (about 2 minutes: the run is 103 s, the site takes a beat at most every 50 s).
3. pack: bench's pack with the ticket (a ticketed suite), the renderer's outputs made without a recording
   (community_replay.fake_render), add_render, add_video with --video; then bench's own validator, panel side, and
   the bundle is refused here if that verdict isn't accepted.
4. submit: the panel's upload client (bg3bench.serve.submit.HttpSite: POST /api/submissions, the archive's sha256
   in X-Archive-Sha256), then poll GET /api/submissions/<id> for up to --wait-s seconds (0: once).

Each call gets its own run id (`<run_id>-e2e<unix time>` in manifest.json and result.json), so a ticketed and an
unticketed copy, or a second try, aren't one another's duplicates (D01).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import community_replay as cr
from community_fake_site import RealClock

from bg3bench import tickets
from bg3bench.serve import submit
from bg3bench.submission import pack, validate

Json = dict[str, Any]
DEFAULT_VIDEO = "https://youtu.be/dQw4w9WgXcQ"
PENDING = ("received", "queued", "validating")
POLL_S = 10


def say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def rename_run(run_dir: Path, suffix: str) -> str:
    """Give the copy its own run id: `run_id` in manifest.json and result.json, the only files that hold it."""
    old = json.loads((run_dir / "manifest.json").read_bytes())["run_id"]
    new = f"{old}{suffix}"
    for name in ("manifest.json", "result.json"):
        p = run_dir / name
        data = p.read_bytes()
        p.write_bytes(data.replace(f'"run_id": "{old}"'.encode(), f'"run_id": "{new}"'.encode()))
    return new


def ticketed_release() -> validate.Release:
    doc = json.loads((pack.RELEASES / "bench-v0.11.json").read_text(encoding="utf-8"))
    return validate.Release.from_json(doc | {"tickets": {"version": 1}})


def run(
    site_url: str,
    token: str,
    work: Path,
    *,
    ticket: bool = True,
    video: str = DEFAULT_VIDEO,
    wait_s: float = 0,
    clock: cr.Clock | None = None,
    stamp: int | None = None,
) -> Json:
    """The steps in the module docstring; returns the summary printed at the end."""
    clock = clock or RealClock()
    base = tickets.base_url(site_url)
    stamp = int(clock.now()) if stamp is None else stamp
    work.mkdir(parents=True, exist_ok=True)
    src = cr.unpack_fixture(work / "fixture")
    run_id = rename_run(src, f"-e2e{stamp}")
    out: Json = {"run_id": run_id, "ticket_id": None, "video_code": None}
    run_dir, local_end = src, None
    if ticket:
        say(f"replaying {run_id} under a ticket from {base} (about 2 minutes)")
        cr.shift_to(src, clock.now() + cr.LEAD_S)
        r = cr.replay(src, work / "run", tickets.http_site(base, {}), token, clock)
        end: Any = r.ticket.get("end") if r.ticket else None
        if not isinstance(end, dict) or not cast(Json, end).get("delivered"):
            raise SystemExit(f"no ticketed run: {r.result.invalid_reason or 'the end was not delivered'}")
        run_dir, local_end, out["ticket_id"] = r.run_dir, cast(Json, end), cast(Json, r.ticket)["id"]
    say("packing")
    p = pack.pack(run_dir, work / "out", attempt=pack.Attempt(1), ticket_required=True)
    render = cr.fake_render(p.bundle_dir, work / "render")
    pack.add_render(render, work / "out")
    p = pack.add_video(render, work / "out", video)
    out["video_code"] = p.envelope.get("video_code")
    verdict = validate.validate(p.bundle_dir, ticketed_release(), where="panel", local_end=local_end)
    if not verdict.accepted:
        raise SystemExit(f"bench's own validator refuses the bundle: {verdict.failed}")
    say(f"submitting {p.archive} ({p.archive.stat().st_size} bytes)")
    site = submit.HttpSite(base)
    status, body = site.post_submission(token, p.archive.read_bytes())
    if status != 202:
        raise SystemExit(f"the site answered HTTP {status}: {body.get('error')}")
    out |= {"submission_id": body["id"], "bundle_sha256": p.bundle_sha256, "archive_sha256": body["archive_sha256"]}
    deadline = clock.now() + wait_s
    while True:
        status, body = site.get_submission(token, out["submission_id"])
        out |= {"status": body.get("status"), "flags": body.get("flags")}
        if status != 200 or body.get("status") not in PENDING or clock.now() >= deadline:
            break
        clock.sleep(POLL_S)
    out["status_http"] = status
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--site", required=True, help="the local site, e.g. http://127.0.0.1:8787")
    ap.add_argument("--token-file", type=Path, required=True, help="a file holding the site token (never printed)")
    ap.add_argument("--work", type=Path, help="a new dir for the copies (default: a new one under /tmp)")
    ap.add_argument("--no-ticket", action="store_true", help="submit an unticketed copy (the site sends it to review)")
    ap.add_argument("--video", default=DEFAULT_VIDEO, help="the YouTube URL bundle.json names (default: %(default)s)")
    ap.add_argument("--wait-s", type=float, default=0, help="poll the submission's status this long (default: once)")
    a = ap.parse_args(argv)
    token = tickets.read_token(a.token_file)
    if not token:
        ap.error(f"no token in {a.token_file}")
    work = a.work or Path(tempfile.mkdtemp(prefix="bg3bench-e2e-"))
    say(f"copies in {work}")
    print(json.dumps(run(a.site, token, work, ticket=not a.no_ticket, video=a.video, wait_s=a.wait_s)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
