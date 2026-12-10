"""The community happy path, bench side, against a real local copy of the site (`wrangler dev`), for the website E2E to
call. A test tool: the run is a committed v0.11 fixture played back under a real ticket (community_replay), never a
way to submit a run that wasn't played.

    python packages/bench/tests/e2e_community/run_local.py --site http://127.0.0.1:8787 --token-file TOKEN \\
        [--work DIR] [--no-ticket] [--video URL] [--wait-s N]

with bench importable: `uv run python ...` from the repo root, or the repo's Python with PYTHONPATH naming
packages/{bench,harness,playthrough}/src and bridge/src (the `bg3bench` subprocesses inherit it).

The submitter's steps (SUBMIT.md) run through the REAL command, `python -m bg3bench.cli` (the `bg3bench` console
script's module) in subprocesses, with its config in <work>/config (BG3BENCH_CONFIG_DIR), each step printed as it
goes, then one JSON line on stdout with what the website E2E checks next:
1. `bg3bench login --site S`: the token from --token-file on its stdin (never printed). The site needs TICKET_SUITES
   containing bench-v0.11 and SUBMIT_MODE that lets the token's user submit.
2. the run (skipped with --no-ticket): a ticket from the site with the token login saved, as a matrix takes it, the
   fixture's times moved to now and its lines played back in real time into <work>/runtime/sessions/<run id> (about
   2 minutes: the run is 103 s, the site takes a beat at most every 50 s).
3. the render, which `bg3bench submit` would run from the game's recording: these copies have none, so this step is
   the command's own (bg3bench.serve.submit.prepare + add_render, the state `bg3bench submit` resumes from) with the
   renderer's outputs made without a recording (community_replay.fake_render).
4. `bg3bench submit RUN` (prints the YouTube title), `bg3bench submit RUN --video URL` (validates, uploads, shows the
   status), then `bg3bench submit RUN` again (the status) until it isn't pending or --wait-s has passed.
All `bg3bench submit` calls get --release <bench-v0.11 + tickets> (a ticketed suite) and --repo <an empty checkout>.

Each call gets its own run id (`<run_id>-e2e<unix time>` in manifest.json and result.json), so a ticketed and an
unticketed copy, or a second try, aren't one another's duplicates (submissions are UNIQUE(user_id, run_id)).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import community_replay as cr
from community_fake_site import RealClock

from bg3bench import __version__, tickets, youtube_check
from bg3bench.serve import submit, video
from bg3bench.submission import pack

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


def write_release(path: Path) -> Path:
    """The shipped bench-v0.11.json with `tickets` added: a ticketed suite, as the site's TICKET_SUITES says."""
    doc = json.loads((pack.RELEASES / "bench-v0.11.json").read_text(encoding="utf-8"))
    path.write_text(json.dumps(doc | {"tickets": {"version": 1}}), encoding="utf-8")
    return path


class Bg3bench:
    """`bg3bench` (python -m bg3bench.cli) in a subprocess with its own config dir. A new session, so `login`'s getpass
    has no terminal to open and reads the token from stdin."""

    def __init__(self, config: Path) -> None:
        self.env = {k: v for k, v in os.environ.items() if k != tickets.SITE_ENV} | {
            tickets.CONFIG_ENV: str(config),
            youtube_check.SKIP_ENV: "1",  # the stand-in video isn't asked about on YouTube, as the local site skips it
        }

    def __call__(self, *args: str, stdin: str | None = None, ok: bool = True) -> subprocess.CompletedProcess[str]:
        p = subprocess.run(
            [sys.executable, "-m", "bg3bench.cli", *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            env=self.env,
            start_new_session=True,
            timeout=600,
            check=False,
        )
        say(f"$ bg3bench {' '.join(args[:2])} ... -> exit {p.returncode}")
        for line in (p.stdout + p.stderr).splitlines():
            say(f"  | {line}")
        if ok and p.returncode != 0:
            raise SystemExit(f"bg3bench {args[0]} failed (exit {p.returncode})")
        return p


def run(
    site_url: str,
    token: str,
    work: Path,
    *,
    ticket: bool = True,
    video_url: str = DEFAULT_VIDEO,
    wait_s: float = 0,
    clock: cr.Clock | None = None,
    stamp: int | None = None,
) -> Json:
    """The steps in the module docstring; returns the summary printed at the end."""
    clock = clock or RealClock()
    base = tickets.base_url(site_url)
    stamp = int(clock.now()) if stamp is None else stamp
    work.mkdir(parents=True, exist_ok=True)
    (work / "checkout").mkdir()
    config, sessions = work / "config", work / "runtime" / "sessions"
    sessions.mkdir(parents=True)
    release = write_release(work / "release.json")
    bg3bench = Bg3bench(config)

    bg3bench("login", "--site", base, stdin=token + "\n")
    saved = tickets.read_token(config / tickets.SITE_TOKEN)  # what a matrix on this machine now uses

    src = cr.unpack_fixture(work / "fixture")
    run_id = rename_run(src, f"-e2e{stamp}")
    out: Json = {"run_id": run_id, "ticket_id": None, "video_code": None}
    run_dir = sessions / run_id
    if ticket:
        say(f"playing {run_id} back under a ticket from {base} (about 2 minutes)")
        cr.shift_to(src, clock.now() + cr.LEAD_S)
        r = cr.replay(src, run_dir, tickets.http_site(base, {}), saved, clock)
        end: Any = r.ticket.get("end") if r.ticket else None
        if not isinstance(end, dict) or not cast(Json, end).get("delivered"):
            raise SystemExit(f"no ticketed run: {r.result.invalid_reason or 'the end was not delivered'}")
        out["ticket_id"] = cast(Json, r.ticket)["id"]
    else:
        src.rename(run_dir)

    say("rendering without a recording (the step bg3bench submit runs from the game's recording)")
    root, literals = sessions.parent / submit.SUBMISSIONS, tickets.literals(work / "checkout" / ".env", saved)
    bundler = submit.BenchSubmission(release, __version__)
    prepared = submit.prepare(run_dir, root, bundler, attempt_n=1, unsubmitted_valid=0, literals=literals)
    bdir = Path(prepared["bundle_dir"])
    render = cr.fake_render(bdir, video.out_dir(bdir))
    prepared = submit.add_render(
        root, run_dir.name, bundler, bundle_dir=bdir, render_dir=render, literals=literals, now=clock.now()
    )
    if "added" not in (prepared.get("render") or {}):  # the verdict waits for --video (E01): the CLI checks it then
        raise SystemExit(f"the render wasn't added: {prepared.get('render')}")

    common = ("--release", str(release), "--repo", str(work / "checkout"))
    title = re.search(r"title:\s+(.+)", bg3bench("submit", str(run_dir), *common).stdout)
    out["youtube_title"] = title[1].strip() if title else None
    bg3bench("submit", str(run_dir), "--video", video_url, *common)
    env = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8"))
    deadline = clock.now() + wait_s
    while True:
        doc = cast(Json, submit.state(root, run_dir.name)["submission"] or {})
        if doc.get("status") not in PENDING or clock.now() >= deadline:
            break
        clock.sleep(POLL_S)
        bg3bench("submit", str(run_dir), *common)
    return out | {
        "video_code": env.get("video_code"),
        "submission_id": doc.get("id"),
        "bundle_sha256": doc.get("bundle_sha256"),
        "archive_sha256": doc.get("archive_sha256"),
        "status": doc.get("status"),
        "flags": doc.get("flags"),
    }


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
    print(json.dumps(run(a.site, token, work, ticket=not a.no_ticket, video_url=a.video, wait_s=a.wait_s)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
