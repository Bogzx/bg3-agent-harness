# pyright: basic
"""bg3bench: the submitter's command line (packages/bench/docs/SUBMIT.md; CONTRACT.md revisions 2 and 3).

    bg3bench start                               a guided walk from a fresh clone to a submitted run (bg3bench.start)
    bg3bench login [--site URL]                  save the site token (pasted once, never shown) and the site's URL
    bg3bench submit RUN_DIR                      pack, validate, render the evidence video; print its YouTube text
                                                 (in a terminal, unless --no-open: open YouTube's upload page and
                                                 the video's folder, copy the title, ask for the URL, go on as --video)
    bg3bench submit RUN_DIR --video URL [--dry-run] [--model-name N] [--base-model M] [--model-link URL] [--yes]
                                                 name the video, check it on YouTube as the site will (a failed
                                                 check stops the upload unless --send-anyway), validate, show what
                                                 leaves the machine, upload
    bg3bench submit RUN_DIR --repack             pack and render the run again (its prepared bundle was changed)
    bg3bench ticket-code RUN_DIR                 the run's ticket video code (shown on the video's id line)
    bg3bench saves install ZIP|DIR ...           check downloaded start-save zips against saves.json and unzip each
                                                 into the game's Story save folder (a DIR: every .zip in it)
    bg3bench reference build RESULTS_JSON [-o F] X07's reference file from a release's results.json (the site's job)
    bg3bench near-copy entry BUNDLE --id ID [--index F]   D02's index entry of a bundle (the site's job)

`submit` is the panel's Submit, step by step (bg3bench.serve.submit: prepare, add_render, add_video, upload, poll),
with its state in <runtime>/submissions/<run>/ as the panel keeps it, so the panel and this command see the same
bundle. Run it again after any step: it goes on from where the run is. The site token is read from its file (the
panel's, `--token-file`) and never printed; the .env values and the token are scrubbed out of the bundle.

Every error ends with a line saying what to do next. Exit codes: 0 done (or a dry run), 1 refused (a RUN_DIR
that isn't a finished run under a runtime's sessions/ too), 2 bad arguments (or an input file `reference` or
`near-copy` can't read).
"""

from __future__ import annotations

import argparse
import getpass as getpass_mod
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

from bg3harness import pins as harness_pins
from bg3harness import steam_paths
from bg3harness.client_setup import SetupRefused, read_dotenv

from bg3bench import (
    __version__,
    accepted,
    arena_play,
    arena_submit,
    bg3le_pin,
    community_arena,
    costcap,
    guided,
    manifest,
    saves,
    suite,
    tickets,
    youtube_check,
)
from bg3bench.adapters import legacy_cli
from bg3bench.serve import panel, security, settings, submit, video
from bg3bench.serve.panel import PanelError
from bg3bench.submission import arena_pack, codes, lookups, pack, platform_checks, ticket_hash

Json = dict[str, Any]


class Refused(Exception):
    """A step that can't go on: `message`, and `next` the one line saying what to do about it."""

    def __init__(self, message: str, next_step: str):
        super().__init__(message)
        self.next_step = next_step


def render_process(job: video.Job) -> None:
    """Render the evidence video in this process's foreground (bg3harness.video), its output in <out>/render.log."""
    if not (job.run_dir / video.RECORDING_INDEX).is_file():
        raise PanelError(f"{job.run_id} has no recording ({video.RECORDING_INDEX} in its run dir)")
    job.out.mkdir(parents=True, exist_ok=True)
    with (job.out / video.LOG).open("ab") as log:
        rc = subprocess.run(
            video.command(sys.executable, job),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        ).returncode
    if rc != 0 or not (job.out / video.VIDEO).is_file():
        raise PanelError(f"the render failed (exit {rc}): see {job.out / video.LOG}")


def read_secret(prompt: str) -> str:
    """A pasted secret, unseen: getpass on a terminal; a line from stdin when stdin isn't one (a pipe). Windows'
    getpass reads the console, not stdin, so a piped token waited there for a key press that never came."""
    if not sys.stdin.isatty():
        return sys.stdin.readline()
    return getpass_mod.getpass(prompt)


@dataclass
class Deps:
    """What the commands reach outside this process; tests swap them."""

    render: Callable[[video.Job], None] = render_process
    site: Callable[[str], submit.Site] = submit.HttpSite
    arena_site: Callable[[str, str], submit.Site] = lambda base, ticket_id: arena_submit.ArenaSite(
        base, ticket_id=ticket_id
    )
    ticket_site: Callable[[str, Mapping[str, str]], tickets.Site] = tickets.http_site
    getpass: Callable[[str], str] = read_secret
    interactive: Callable[[], bool] = lambda: sys.stdin.isatty()  # read_secret uses getpass (a terminal)
    ask: Callable[[str], str] = lambda prompt: guided.ask_line(prompt, sys.stdout)  # a line typed at the terminal
    now: Callable[[], float] = time.time
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    code_digest: Callable[[Path], str | None] = harness_pins.code_digest  # this checkout's code (bg3harness.pins)
    guide: guided.Guide = field(default_factory=guided.Guide)  # the guided submit's browser, folder, clipboard, prompt
    youtube: youtube_check.Get = field(default_factory=lambda: youtube_check.http_get)  # the video link's oEmbed check


# ------------------------------------------------------------------------------------------------------- login


# The submission id login asks the site for: a token the site knows gets 404 (no such submission on the account), one
# it doesn't 401. The site has no token route that names the account yet.
LOGIN_PROBE = "login-check"


def login(a: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    base = _site(a.site, deps.environ)
    if base is None:
        raise Refused(
            "no site URL: no --site was given and this computer isn't logged in to a site",
            tickets.LOGIN_STEP,
        )
    cfg = tickets.config_dir(deps.environ)
    print(  # before the token is asked for (QA Q6-14)
        "While this computer is logged in, every run of a suite that takes tickets reports to the site while it plays"
        " (its start, a heartbeat every minute, its end), also a run you never submit.",
        file=out,
    )
    print(f"Open {base}/account, sign in with GitHub, create a token, and paste it here (it isn't shown).", file=out)
    # live-19 G: Enter at the prompt asks again on a terminal (a pipe's empty line is refused below: nothing more comes)
    while not (pasted := deps.getpass("site token: ").strip()) and deps.interactive():
        print("Nothing pasted: paste the token (Ctrl-C stops).", file=out)
    try:
        token = settings.check_secret(pasted)
    except settings.SettingsError as e:
        raise Refused(f"that isn't a token: {e}", "copy the whole token from the site's Account page and try again")
    _check_token(deps.site(base), base, token)
    print("The site accepts this token.", file=out)
    security.write_private(cfg / tickets.SITE_TOKEN, token + "\n")
    security.write_private(cfg / tickets.SITE_FILE, base + "\n")
    print(f"Saved: the token in {cfg / tickets.SITE_TOKEN} (only you can read it), the site {base}.", file=out)
    return 0


def _check_token(site: submit.Site, base: str, token: str) -> None:
    try:
        status, body = site.get_submission(token, LOGIN_PROBE)
    except PanelError as e:
        raise _unreachable(
            e, base, "check your network and the site's address, then run `uv run bg3bench login` again"
        ) from None
    if status == 401:  # unknown, expired or revoked: the site's message says which
        raise Refused(
            f"the site doesn't accept this token: {submit.site_error(status, body)}",
            f"create a new token on {base}/account and run `uv run bg3bench login` again",
        )
    if status == 403:
        raise Refused(
            f"the site doesn't accept this account: {submit.site_error(status, body)}",
            "the message says why; a new token won't change it",
        )
    if status != 404:
        raise Refused(submit.site_error(status, body), "try `uv run bg3bench login` again later")


def _unreachable(e: PanelError, base: str | None, next_step: str) -> Refused:
    """The site didn't answer at all (no HTTP status): say so in plain words instead of the socket's error text."""
    why = str(e).removeprefix(submit.NO_ANSWER).strip(": ")
    return Refused(f"couldn't reach {base or 'the site'} ({why})", next_step)


def _token(base: str | None, token_file: Path | None, environ: Mapping[str, str]) -> str | None:
    """The token sent to `base`: --token-file's as given, else the saved one read with the site `bg3bench login` saved
    it for, refused naming both sites when that is another site than `base` (tickets.OtherSite, #201's rule for the
    matrix). With no saved site, or no site known, the saved token, as before."""
    if token_file:
        return tickets.read_token(token_file)
    if base:
        try:
            return tickets.saved_login({**environ, tickets.SITE_ENV: base})[1]
        except tickets.OtherSite as e:
            raise Refused(f"{e}; nothing was sent", e.fix) from None
    return tickets.read_token(tickets.config_dir(environ) / tickets.SITE_TOKEN)


def _site(given: str | None, environ: Mapping[str, str]) -> str | None:
    """The site's base URL: --site, else $BG3BENCH_SITE, else the one `bg3bench login` saved; None when none is known.
    A bad one is refused naming where it came from. QA Q6 (pR): the refusals printed `https://<the site>`, which names
    no site."""
    saved = tickets.config_dir(environ) / tickets.SITE_FILE
    for url, where in (
        (given, "--site"),
        (environ.get(tickets.SITE_ENV), f"${tickets.SITE_ENV}"),
        (tickets.read_token(saved), f"the site bg3bench login saved in {saved}"),
    ):
        if url:
            try:
                return tickets.base_url(url)
            except ValueError as e:
                raise Refused(
                    f"{e}, from {where}", f"pass --site with the site's https:// address{tickets.GIVE_SITE}"
                ) from None
    return None


# ----------------------------------------------------------------------------------------------------- tickets


def ticket_code(a: argparse.Namespace, out: TextIO) -> int:
    run_dir = _run_dir(a.run_dir)
    t = pack.run_ticket(run_dir)
    if t is None:
        print(
            f"{run_dir.name} played without a ticket: it can still be submitted, the site reviews it by hand.", file=out
        )
        return 0
    code = ticket_hash.ticket_video_code(t["nonce"])
    print(f"video code: {code}", file=out)
    print("The evidence video shows it on its id line and the bundle carries it: nothing to type.", file=out)
    return 0


# ------------------------------------------------------------------------------------------------------ submit


@dataclass
class Submitting:
    run_dir: Path
    root: Path  # <runtime>/submissions
    runtime: Path
    bundler: submit.BenchSubmission
    literals: list[str]
    token: str | None
    base: str | None  # the site, when one is known
    deps: Deps
    out: TextIO

    @property
    def run(self) -> str:
        return self.run_dir.name

    def say(self, *lines: str) -> None:
        for ln in lines:
            print(ln, file=self.out)

    def resend_end(self, run: str) -> None:
        """A ticketed run's end the site never got: one more try, never in the way."""
        if self.base:
            site = self.deps.ticket_site(self.base, self.deps.environ)
            tickets.deliver_end(self.runtime / "sessions" / run, site, self.token, self.literals, self.deps.now)


def _run_dir(p: Path) -> Path:
    d = p.resolve()
    if not ((d / "manifest.json").is_file() and (d / "result.json").is_file()):
        raise Refused(f"{p} is not a finished run (no manifest.json and result.json)", "pass runtime/sessions/<run>")
    return d


def submit_cmd(a: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    if arena_submit.is_arena(a.run_dir.resolve()):  # a community arena pairing or match (arena_submit)
        return arena_submit.submit_cmd(a, deps, out)
    if a.video and len(a.video) > 1:
        raise Refused("a run takes one --video", "pass the run's one YouTube URL")
    a.video = a.video[0] if a.video else None
    run_dir = _run_dir(a.run_dir)
    runtime = a.runtime or (run_dir.parent.parent if run_dir.parent.name == "sessions" else None)
    if runtime is None:
        raise Refused(f"{run_dir} is not under a runtime's sessions/", "pass --runtime <the dir holding sessions/>")
    token_path = a.token_file or tickets.config_dir(deps.environ) / tickets.SITE_TOKEN
    base = _site(a.site, deps.environ)
    token = _token(base, a.token_file, deps.environ)
    s = Submitting(
        run_dir=run_dir,
        root=Path(runtime) / submit.SUBMISSIONS,
        runtime=Path(runtime),
        bundler=submit.BenchSubmission(a.release, __version__),
        literals=tickets.literals(Path(a.repo) / ".env", token),
        token=token,
        base=base,
        deps=deps,
        out=out,
    )
    st = submit.state(s.root, s.run)
    if st["submission"]:
        if ignored := [f for f, given in _changing_flags(a, st["submission"]) if given]:
            s.say(
                f"This run is submitted already, so {_and(ignored)} change{'s' if len(ignored) == 1 else ''} nothing: "
                "a submitted run can't be changed or sent again (its status page can withdraw it)."
            )
        return _status(s)
    _refuse_untick_suite(a.release)
    _refuse_held_run_id(s)
    prepared = st["prepared"]
    final = isinstance(prepared, dict) and prepared.get("final") and "added" in (prepared.get("render") or {})
    if a.repack or not final:
        prepared = _pack_and_render(s)
    declared = {k: v for k, v in (("name", a.model_name), ("base_model", a.base_model), ("link", a.model_link)) if v}
    if declared:
        prepared = _declare(s, prepared, declared)
    again = "run the same command again"
    if not a.video:
        mp4, title = _video_todo(s, prepared)
        if not deps.guide.wanted(a):
            return 0
        prompt = "YouTube URL of the uploaded video (Enter alone stops here; come back with --video): "
        if (url := deps.guide.url(out, mp4, title, prompt)) is None:
            return 0
        a.video, again = url, f"run it again with --video {shlex.quote(url)}"
    try:
        prepared = submit.add_video(
            s.root, s.run, s.bundler, bundle_sha256=prepared["bundle_sha256"], youtube_url=a.video, literals=s.literals
        )
    except PanelError as e:
        raise Refused(str(e), "pass the video's YouTube URL (youtube.com/watch?v=..., youtu.be/...)") from None
    stop = None if a.yes else _model_stop(prepared)
    env = json.loads((Path(prepared["bundle_dir"]) / submit.ENVELOPE).read_text(encoding="utf-8"))
    run_id = str(env["run_id"])
    checked = submit.link_check(env, deps.youtube, deps.environ)
    video_stop = checked.ok is False and not a.send_anyway
    _show(s, prepared, sending=not (a.dry_run or stop or video_stop))
    if not prepared["verdict"].get("accepted"):
        raise Refused("the local validation rejects this bundle; the site would too", _fix_hint(prepared["verdict"]))
    if refused := youtube_check.gate(
        checked, s.say, needle=run_id, send_anyway=a.send_anyway, again=again, site_then=submit.SITE_THEN
    ):
        raise Refused(*refused)
    if a.dry_run:
        if stop:
            fix = "with --base-model corrected, or with --yes added" if _declared_base(prepared) else "with --yes added"
            s.say(
                f"Without --yes the upload stops here: {stop}.",
                f"Dry run: nothing was uploaded. To send it, run the same command without --dry-run and {fix}.",
            )
        else:
            s.say("Dry run: nothing was uploaded. Run the same command without --dry-run to send it.")
        return 0
    if stop:
        s.say("Nothing was sent.")
        raise Refused(stop, _model_stop_next(prepared))
    if not s.token:
        raise Refused(f"no site token in {token_path}", "run `uv run bg3bench login` once, then submit again")
    if not s.base:
        raise Refused(
            "no site URL: this computer isn't logged in to a site and no --site was given",
            f"{tickets.LOGIN_STEP}, then submit again",
        )
    try:
        doc = submit.upload(
            s.root,
            s.run,
            bundle_sha256=prepared["bundle_sha256"],
            token=s.token,
            site=deps.site(s.base),
            resend_end=s.resend_end,
        )
    except PanelError as e:
        if str(e).startswith(submit.NO_ANSWER):
            again = "check your network and the site's address, then run the same command again (nothing is lost)"
            raise _unreachable(e, s.base, again) from None
        raise Refused(str(e), "fix what the site names, or try again later (the bundle stays prepared)") from None
    s.say(f"Uploaded: submission {doc['id']}.")
    return _status(s)


def _changing_flags(a: argparse.Namespace, submitted: Mapping[str, Any]) -> list[tuple[str, bool]]:
    """The submit flags that would change what is sent, and whether each was given: --video only for another video
    than the submitted one (a status check repeats the upload's command, vrev-154 S1)."""
    return [
        ("--video", bool(a.video) and _video_id(a.video) != submitted.get("youtube_id")),
        ("--model-name", bool(a.model_name)),
        ("--base-model", bool(a.base_model)),
        ("--model-link", bool(a.model_link)),
        ("--repack", a.repack),
        ("--yes", a.yes),
        ("--send-anyway", a.send_anyway),
    ]


def _video_id(url: str) -> str | None:
    try:
        return pack.youtube_id(url)
    except pack.PackError:
        return None


def _and(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _refuse_untick_suite(release: Path) -> None:
    """The site takes runs only of suites whose release has `tickets` (SUBMIT.md): refuse the rest before any render.
    An unreadable release file is left to pack, which refuses it with its own message."""
    try:
        doc: Any = json.loads(Path(release).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(doc, dict) and doc.get("tickets") is None:
        raise Refused(
            f"{doc.get('suite') or release} doesn't use tickets, so the site takes none of its runs",
            "submit a run of a suite whose release has `tickets` (packages/bench/docs/SUBMIT.md, Tickets)",
        )


def _refuse_held_run_id(s: Submitting) -> None:
    """Pin-15 (2026-12-16): two machines logged in to one account played the same cell before either submitted, both
    took <series>-r001, and the site refused the second upload (D01) after its render and its video upload. Before
    any render or upload, every step asks the site for the account's highest run number of the run's series
    (tickets.site_highest): this run's own number means the account holds this run id, and the site would refuse the
    run. A higher number says nothing about this one (a checkout may send r001 after r002), so submit goes on, as it
    does on a machine that isn't logged in and when the site can't say: D01 is still the site's check."""
    if not (s.token and s.base):
        return
    try:
        man = json.loads((s.run_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return  # pack refuses a manifest it can't read, with its own message
    if not isinstance(man, dict):
        return
    name, n, run_id = man.get("series"), man.get("run"), man.get("run_id")
    if not isinstance(name, str) or type(n) is not int or run_id != manifest.run_id(name, n):
        return  # not a bench series run: pack refuses what it can't pack
    then = "submit goes on, and the site checks the run id when it gets the run"
    if tickets.site_highest(s.deps.ticket_site(s.base, s.deps.environ), s.token, name, s.say, then) == n:
        raise Refused(
            f"your account already has {run_id} on the site (played on another machine, or in another checkout, "
            "too?), and the site refuses a second run with that id (D01); nothing was sent",
            "play the cell again under a new matrix name: copy the matrix file, change its `name =` line, play the "
            "copy and submit that run (packages/bench/docs/SUBMIT.md, the run ids under The four steps); play a "
            "job on one machine at a time",
        )


def _pack_and_render(s: Submitting) -> Json:
    if refused := accepted.refused(s.run_dir, s.runtime / "matrix"):
        raise Refused(*refused)
    rows = panel.results(s.run_dir.parent)
    try:
        n, unsubmitted = submit.attempt(rows, s.run, lambda d: submit.submitted(s.root, d))
        prepared = submit.prepare(
            s.run_dir, s.root, s.bundler, attempt_n=n, unsubmitted_valid=unsubmitted, literals=s.literals,
            resend_end=s.resend_end,
        )  # fmt: skip
    except PanelError as e:
        raise Refused(str(e), "only a valid, finished run of a released suite can be submitted") from None
    s.say(f"Packed and validated {s.run} (attempt {n} in its cell).")
    if not prepared["verdict"].get("accepted"):
        _show(s, prepared)
        raise Refused("the local validation rejects this run", _fix_hint(prepared["verdict"]))
    bdir = Path(prepared["bundle_dir"])
    man, res = (json.loads((s.run_dir / f).read_text(encoding="utf-8")) for f in ("manifest.json", "result.json"))
    sc = panel.load_scenarios(suite.PACKAGE_ROOT / "scenarios").get(str((man.get("scenario") or {}).get("name")))
    job = video.job_for(
        s.run_dir, man, res, sc, source=bdir, out=video.out_dir(bdir), run_hash=video.run_hash(bdir), site=s.base
    )
    s.say("Rendering the evidence video (this takes a few minutes per hour of run)...")
    try:
        s.deps.render(job)
    except PanelError as e:
        raise Refused(str(e), "a run needs its recording (play it with recording on) and ffmpeg on PATH") from None
    prepared = submit.add_render(
        s.root, s.run, s.bundler, bundle_dir=bdir, render_dir=job.out, literals=s.literals, now=s.deps.now()
    )
    if err := (prepared.get("render") or {}).get("error"):
        raise Refused(err, "render again: bg3bench submit runs every step from the start when the render is missing")
    return prepared


def _declare(s: Submitting, prepared: Json, declared: Mapping[str, str]) -> Json:
    bdir = Path(prepared["bundle_dir"])
    env = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8"))
    if env.get("declared") == dict(declared):
        return prepared
    if "model_identity" not in env:
        raise Refused(
            "this suite's bundles carry no model block", "leave out --model-name/--base-model/--model-link for this run"
        )
    try:
        p = pack.add_declared(bdir.parent, declared, s.literals)
    except pack.PackError as e:
        raise Refused(str(e), "--model-link takes an https:// URL; names are at most 120 characters") from None
    view = {
        **prepared,
        "bundle_sha256": p.bundle_sha256,
        "files": submit.bundle_listing(bdir),
        "verdict": s.bundler.validate(bdir, literals=s.literals, submission=True),
    }
    submit.save_prepared(s.root, s.run, view)
    return view


def _video_todo(s: Submitting, prepared: Json) -> tuple[Path, str]:
    bdir = Path(prepared["bundle_dir"])
    env = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8"))
    mp4 = Path(prepared["render"]["dir"]) / video.VIDEO
    title, description = submit.video_text(env)
    s.say(
        f"Evidence video: {mp4}",
        "Upload it to YouTube (unlisted or public, embedding allowed) with exactly this title and description:",
        f"  title:       {title}",
        f"  description: {description}",
        f"Then: bg3bench submit {s.run_dir} --video <its YouTube URL>",
    )
    return mp4, title


def _show(s: Submitting, prepared: Json, *, sending: bool = True) -> None:
    """The verdict, the ticket and model lines, and exactly what leaves the machine (`sending`: this command sends it;
    else, a dry run or an upload that stops first, what would leave)."""
    v, bdir = prepared["verdict"], Path(prepared["bundle_dir"])
    env = json.loads((bdir / submit.ENVELOPE).read_text(encoding="utf-8"))
    flags = f", flags: {', '.join(v.get('flags') or [])}" if v.get("flags") else ""
    s.say(f"Local validation: {'accepted' if v.get('accepted') else 'REJECTED'}{flags}")
    for c in v.get("checks") or []:
        if c.get("ok") is False:
            s.say(*_check_lines(prepared, c))
    unrun = [c["code"] for c in v.get("checks") or [] if c.get("ok") is None]
    if unrun:
        s.say(f"  not checked here (the site runs them, or the run lacks their data): {', '.join(unrun)}")
    if "ticket" in env:
        s.say(f"Ticket: yes, video code {env.get('video_code')} (shown on the video's id line).")
    else:
        s.say("Ticket: none. The site takes the run into review, without the ticketed badge.")
    mi = env.get("model_identity")
    if isinstance(mi, dict):
        ids = ", ".join(f"{k} x{n}" for k, n in (mi.get("model_ids") or {}).items()) or "none"
        s.say(f"Model, from the client's log ({mi.get('source')}): {ids}")
    if env.get("declared"):
        s.say(f"Model, declared by you: {json.dumps(env['declared'], sort_keys=True)}")
    if not v.get("accepted"):
        s.say("Nothing was sent.")
        return
    files = prepared["files"]
    archive = bdir.parent / submit.ARCHIVE
    leave = "leave" if sending else "would leave"
    s.say(f"These {len(files)} files {leave} this machine, as {archive.name} ({_size(archive)}):")
    for f in files:
        s.say(f"  {f['name']:<32} {f['bytes']:>12,} bytes")
    s.say("with your site token (your GitHub account) to " + (f"{s.base}/api/submissions" if s.base else "the site"))


def _model_stop(prepared: Json) -> str | None:
    """Why the upload stops when the local check flags M01 (QA Q2-28: once sent, the run can't be changed), or None."""
    if not any(c.get("code") == "M01" and c.get("ok") is False for c in prepared["verdict"].get("checks") or []):
        return None
    names = "this submission names" if _declared_base(prepared) else "its manifest names"
    return f"the run's log doesn't show the model {names} (M01): the site would hold it for review, and a submitted run can't be changed"


_M01_NEXT_UNDECLARED = (
    "Add --yes to send the run as it is (the site holds it for review): its model can't change after it played."
)


def _model_stop_next(prepared: Json) -> str:
    """M01's next step, the same on its row and on the stop (QA Q2r2-01): codes.NEXT's when a base model was declared,
    else one that doesn't name --base-model (Q2-12)."""
    return codes.NEXT["M01"] if _declared_base(prepared) else _M01_NEXT_UNDECLARED


def _declared_base(prepared: Json) -> bool:
    """Whether the submitter declared a base model (--base-model) in the prepared bundle."""
    env = json.loads((Path(prepared["bundle_dir"]) / submit.ENVELOPE).read_text(encoding="utf-8"))
    declared = env.get("declared")
    return isinstance(declared, dict) and bool(declared.get("base_model"))


def _size(p: Path) -> str:
    return f"{p.stat().st_size:,} bytes" if p.is_file() else "not written yet"


def _check_lines(prepared: Json, c: Json) -> tuple[str, ...]:
    """A check that didn't pass: '<code> failed' and its next step, or for a flag check, which doesn't stop the run,
    '<code> (flag)' and what follows from it, no step to fix (QA Q7-27). M01 is a flag that stops the upload until
    --yes, so it reads as failed with the stop's own step."""
    code, v = c["code"], prepared["verdict"]
    if c.get("severity") == "flag" and code != "M01":
        return f"  {code} (flag): {c.get('detail')}", *([f"    {codes.NEXT[code]}"] if code in codes.NEXT else [])
    step = _model_stop_next(prepared) if code == "M01" else codes.NEXT.get(code, _fix_hint(v))
    return f"  {code} failed: {c.get('detail')}", f"    next: {step}"


def _fix_hint(verdict: Mapping[str, Any]) -> str:
    """The failed checks' next step when they share one (codes.NEXT), else a pointer to each check's own: one line that
    never contradicts the lines above it."""
    failed = [c["code"] for c in verdict.get("checks") or [] if c.get("ok") is False]
    steps = {codes.NEXT.get(c) for c in failed}
    if len(steps) == 1 and None not in steps:
        return steps.pop() or ""
    return "do what each failed check's next line above says, then run bg3bench submit again"


# The site's status page in words (site public/js/status.js statusView and nextSteps): the CLI says what the page says.
PENDING = frozenset({"received", "queued", "validating", "error"})
NOTHING_TO_DO = "Nothing to do"


def status_view(doc: Mapping[str, Any], run_dir: object = "<run_dir>") -> tuple[str, str]:
    """(the status page's title, its line) for a submission's status from the API; `run_dir` for the command that
    shows the status again."""
    status, reason = doc.get("status"), doc.get("status_reason")
    raw = doc.get("flags")
    flags: list[Any] = raw if isinstance(raw, list) else []
    if status in PENDING:
        if isinstance(reason, str) and reason.strip():  # the site says why it waits (status.js shows it too)
            return "Pending", f"{reason.strip()} Run bg3bench submit {run_dir} again to see the result."
        return (
            "Pending",
            f"We are checking the run. That usually takes a few minutes: run bg3bench submit {run_dir} again to see the result.",
        )
    if status == "accepted" and "quarantined" in flags:
        return (
            "In review",
            f"{f'{reason} ' if reason else ''}The run stays off the board until the admin has looked at it.",
        )
    if status == "accepted" and "evidence_missing" in flags:
        return "Off the board", (
            "Its evidence video is gone or private on YouTube, so the run is off the board. Make the video public or "
            "unlisted again, with embedding allowed: it is checked about once a week, and the run is back once it is."
        )
    if status == "accepted":
        return "On the board", "The run is on the board."  # the tier is said once, in tier_line under it
    if status == "rejected":
        return "Rejected", reason or "A check failed: see the status page."
    if status == "withdrawn":
        return "Withdrawn", "You took this run back."
    if status == "removed":
        return "Removed", "The admin took this run off the board." + (f" Reason: {reason}" if reason else "")
    return "Pending", f"Status: {status}."


# status.js VERIFIED_STATEMENT and NOT_VERIFIED_LINE (fo-community fix/qa1-pages 69372fd5)
VERIFIED_STATEMENT = (
    "A community run the admin checks by hand is marked verified and counts in its model's numbers, but gets no place: "
    "places come only from the release's ranking of our own runs. The submitter doesn't need to do anything for it: "
    "the admin decides which runs to check."
)
NOT_VERIFIED_LINE = (
    "Community, not verified: the submitter played it on their own computer, and it reached the board through our "
    f"automatic checks or the admin's review. The admin hasn't verified it by hand. {VERIFIED_STATEMENT}"
)


def tier_line(doc: Mapping[str, Any]) -> str:
    """What the run's tier means, under the line for a run on the board (status.js tierLine): the status API's
    run.tier, `run` being null before the bundle is read."""
    if (doc.get("run") or {}).get("tier") != "verified":
        return NOT_VERIFIED_LINE
    raw = doc.get("flags")
    flags: list[Any] = raw if isinstance(raw, list) else []
    if any(f in ("admin_verified", "reproduced") for f in flags):
        return (
            "Verified: the admin checked this community run by hand. It counts in its model's numbers but gets no "
            "place: places come only from the release's ranking of our own runs."
        )
    return "Verified: played by the benchmark itself."


def next_steps(doc: Mapping[str, Any]) -> list[str]:
    """What to do next, one line per step: a review's steps that ask something of the submitter (codes sharing a step
    on one line), else the API's one `next` line. None while pending or on the board."""
    title = status_view(doc)[0]
    if title not in ("In review", "Rejected"):
        return []
    steps: dict[str, list[str]] = {}
    for r in doc.get("review") or [] if title == "In review" else []:
        if (
            isinstance(r, dict)
            and isinstance(r.get("next"), str)
            and r["next"]
            and not r["next"].startswith(NOTHING_TO_DO)
        ):
            steps.setdefault(r["next"], []).append(str(r.get("code")))
    if steps:
        return [f"{', '.join(cs)}: {step}" for step, cs in steps.items()]
    return [doc["next"]] if isinstance(doc.get("next"), str) and doc["next"] else []


def _status(s: Submitting) -> int:
    if not s.token or not s.base:
        doc = submit.state(s.root, s.run)["submission"] or {}
        s.say(f"Submitted already: {doc.get('id')}, last seen: {status_view(doc)[0]}.")
        return 0
    try:
        doc = submit.poll(s.root, s.run, token=s.token, site=s.deps.site(s.base))
    except PanelError as e:
        if str(e).startswith(submit.NO_ANSWER):
            raise _unreachable(e, s.base, "check your network, then run the same command again") from None
        raise Refused(str(e), "try again later: bg3bench submit <run_dir> shows the status") from None
    title, line = status_view(doc, s.run_dir)
    lines = line.splitlines() or [""]  # a rejection's reason is the site's sentence, then the stored reason
    if title == "On the board":
        lines.append(tier_line(doc))
    s.say(f"Status of {doc['id']}: {title}", *(f"  {ln}" for ln in lines), *(f"  next: {st}" for st in next_steps(doc)))
    if doc.get("run_url"):
        s.say(f"Run page: {doc['run_url']}")
    # the site's status page for this submission: pending, in review, accepted or rejected, with the checks
    s.say(f"Status page: {s.base}/submission?id={quote(str(doc['id']), safe='')} (or run this command again)")
    return 0


# ------------------------------------------------------------------------------------------------------- arena


def arena_cmd(a: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """bg3bench arena --pair X Y: one pairing of the community arena, each match ticketed (arena_play)."""
    repo = Path(a.repo)
    runtime = Path(a.runtime or repo / "runtime")
    try:
        rel = community_arena.load(a.arena_release)
        x, y = (arena_play.seat(ref, rel, repo, plumbing=a.plumbing) for ref in a.pair)
    except (community_arena.ArenaReleaseError, arena_play.ArenaPlayError) as e:
        raise Refused(str(e), "play two of the release's players (docs/SUBMIT-ARENA.md)") from None
    base = _site(a.site, deps.environ)
    if not base:
        raise Refused("no site URL: a community arena match needs a ticket from the site", tickets.LOGIN_STEP)
    # read once with its site, for the whole pairing: a login while it plays never sends a new token to this site
    token = _token(base, a.token_file, deps.environ)
    # before the first ticket: an open ticket counts as started on the site, and either problem ends the pairing
    # after one (each match reads .env for the scrub; R05 holds the code to the release's pin exactly)
    read_dotenv(repo / ".env")
    code = deps.code_digest(repo)
    pin = rel.pins.get("code_sha1")
    if code is None or not platform_checks.code_check(code, pin, arena_pack.release_pins_view(rel))[0]:
        raise Refused(
            f"this checkout's code ({code or 'not a git checkout'}) is not {rel.name}'s code pin ({pin}): its matches "
            "would fail the pin check (R05)",
            f"play from the release's tag: git checkout {rel.name}, then run bg3bench arena again",
        )
    want = rel.pins.get("bg3le_sha256")
    if (why := bg3le_pin.mismatch(repo, deps.environ, want, rel.name, "R05")) is not None:
        nxt = bg3le_pin.next_step(want) or "play the pairing once its release is published"
        raise Refused(f"{why}; no match played, no ticket was taken", nxt)
    cap = _arena_cap(a, deps, rel, (x, y), runtime, out)
    out_name = a.out or f"arena-{rel.name}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(deps.now()))}"
    run = arena_play.MatchRun(rel, repo, runtime, runtime / "sessions" / out_name, environ=deps.environ)
    site = replace(deps.ticket_site(base, deps.environ), prefix=arena_play.TICKETS_PREFIX)
    ticketed = arena_play.ArenaTicketed(
        run, site, token=lambda: token, values=lambda t: tickets.literals(repo / ".env", t),
        now=deps.now, held=True,
    )  # fmt: skip
    try:
        return arena_play.play_pairing(
            ticketed, x, y, out_name, say=lambda m: print(m, file=out), now=deps.now, cap=cap
        )
    except arena_play.ArenaPlayError as e:
        raise Refused(str(e), "fix it, then run bg3bench arena again") from None


def _arena_cap(a: argparse.Namespace, deps: Deps, rel: Any, seats: Sequence[Any], runtime: Path, out: TextIO) -> Any:
    """The pairing's cap (arena_play.match_cap): --cap X Y, else asked per side at a terminal (costcap.ask, as bg3bench
    start asks a run's); None for a release with its own cap per match, which takes no --cap."""
    if rel.max_cost_per_match is not None:
        if a.cap:
            raise Refused(f"{rel.name} fixes the cap at ${rel.max_cost_per_match:g} a match", "leave --cap out")
        return None
    given = a.cap
    if not given:
        if not deps.interactive():
            raise Refused(f"{rel.name} plays with your own cost cap per side", "pass --cap X_USD Y_USD (or none)")
        print("Each side's cost cap: a match stops when both sides together reach the two caps' sum, and a match "
              "stopped there isn't counted. For a model we measured, the suggestion is the lowest cap allowed.",
              file=out)  # fmt: skip
        given = [costcap.ask(deps.ask, lambda m: print(m, file=out), f"Cap for {s.player}", _side_default(s), s.floor)
                 for s in seats]  # fmt: skip
    try:
        return arena_play.match_cap(rel, seats, given, runtime)
    except arena_play.ArenaPlayError as e:
        raise Refused(
            str(e), "give each side a cap of at least its floor (a measured model's suggestion), or none"
        ) from None


def _side_default(seat: Any) -> Any:
    """The Enter default of a side's cap question: its suggestion, none when its profile is priced all zero."""
    return seat.suggestion.default if seat.suggestion else None


# ------------------------------------------------------------------------------------------------------- saves


INSTALLED_SAVES = "installed-saves.json"  # in the config dir: the saves this command put into Story (saves.Record)


@dataclass(frozen=True)
class ZipFiles:
    """saves.Store over downloaded zips: {storage key: the zip's path}."""

    files: Mapping[str, Path]

    def get(self, key: str) -> bytes:
        return self.files[key].read_bytes()


def saves_install(a: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """Install each zip (a DIR: every .zip in it) with saves.Saves.install: its name, size and sha256 must be the
    suite's (saves.json), its entries plain files in the one save folder, its .lsv the scenario's; a folder already in
    Story is never overwritten (the same .lsv: already installed, no error). QA Q6-04: the installer had no command,
    and no doc said where a save goes. QA Q7-10: a path that isn't there is named as such, with its own next: line."""
    zips = sorted(z for p in a.zips for z in (p.glob("*.zip") if p.is_dir() else [p]))
    if not zips:
        raise Refused("no .zip files given", "pass the start-save zips you downloaded, or the folder holding them")
    tag = suite.suite_version()
    story = steam_paths.saves_dir(deps.environ)
    # the community arena's start save too (community_arena.saves_index: the release's save_zip)
    index = {**saves.load().get(tag, {}), **community_arena.saves_index(community_arena.load())}
    s = saves.Saves(index, saves.DirStory(story), saves.FileRecord(tickets.config_dir(deps.environ) / INSTALLED_SAVES))
    print(f"Story save folder: {story}", file=out)
    failed, missing = [], []
    for z in zips:
        name = z.name.removesuffix(".zip")
        if not z.exists():
            missing.append(z)
            print(f"not installed: no such file or folder: {z}", file=out)
            continue
        try:
            if name not in index:
                raise saves.SavesError(f"{z.name} is not a published start save of {tag} or the community arena")
            if not z.is_file():
                raise saves.SavesError(f"{z} is not a file")
            done = s.install(name, ZipFiles({index[name].key: z}))
        except (saves.SavesError, OSError) as e:
            failed.append(name)
            print(f"not installed: {e}", file=out)
            continue
        if done == saves.ALREADY:
            print(f"already installed: {name} (its .lsv in Story has the published sha1)", file=out)
        else:
            print(f"installed: {name}", file=out)
    if failed and not story.is_dir():
        raise Refused(f"no Story save folder at {story}", saves.NO_STORY_STEP)
    if failed or missing:
        fixes = ["check the path: give the downloaded zip, or the folder holding the zips"] if missing else []
        if failed:
            fixes.append(
                "download a zip again from the site's Submit page if its sha256 differs; a save already in Story stays"
            )
        raise Refused(f"{len(failed) + len(missing)} of {len(zips)} zips not installed", "; ".join(fixes))
    return 0


# ------------------------------------------------------------------------------------------------------ parser


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="bg3bench", description="Submit a bench run to the site (docs/SUBMIT.md).")
    # the site's job commands (reference, near-copy) stay out of the help: a submitter never runs them
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="{start,login,arena,submit,ticket-code,saves}")
    sub.add_parser("start", help="a guided walk from a fresh clone to a submitted run: checks, model, key, budget, save,"
                   " login, plan, play, submit (run it again to go on)")  # fmt: skip
    lg = sub.add_parser("login", help="save the site token (pasted once) and the site's URL")
    lg.add_argument("--site", help=f"the site's URL (default ${tickets.SITE_ENV}, else the one saved)")
    sm = sub.add_parser("submit", help="pack, validate, render, and with --video upload a run")
    sm.add_argument("run_dir", type=Path, help="the run's folder, runtime/sessions/<run id>")
    sm.add_argument(
        "--video",
        action="append",
        help="the evidence video's YouTube URL (after uploading it); an arena pairing: m1=<URL> and m2=<URL>",
    )
    sm.add_argument("--site", help="the site's URL (default: the one bg3bench login saved)")
    sm.add_argument("--token-file", type=Path, help="the site token's file (default: the one bg3bench login saved)")
    sm.add_argument("--dry-run", action="store_true", help="validate and list what would leave; upload nothing")
    sm.add_argument("--model-name", help="declared by you: the model's name as you call it")
    sm.add_argument("--base-model", help="declared by you: the base model it was made from (checked against the log)")
    sm.add_argument("--model-link", help="declared by you: an https:// page about the model")
    sm.add_argument("--repack", action="store_true", help="pack the run and render its video again")
    sm.add_argument(
        "--yes", action="store_true", help="upload even when the run's log doesn't show the model you declared"
    )
    sm.add_argument(
        "--send-anyway",
        action="store_true",
        help="upload even when the video link fails the check the site makes (title, embedding)",
    )
    sm.add_argument(
        "--no-open",
        action="store_true",
        help="don't open the browser and the video's folder or ask for the URL: print the next step, as a script sees",
    )
    sm.add_argument("--runtime", type=Path, help="the dir holding sessions/ (default: the run dir's grandparent)")
    sm.add_argument("--repo", type=Path, default=legacy_cli.REPO, help="the checkout whose .env values are scrubbed")
    sm.add_argument(
        "--release",
        type=Path,
        default=suite.PACKAGE_ROOT / "releases" / f"{suite.suite_version()}.json",
        help="the suite's release file (default: the installed suite's)",
    )
    sm.add_argument("--plumbing", action="store_true", help="an arena plumbing test with a scripted side (staging)")
    sm.add_argument(
        "--arena-release",
        type=Path,
        help="the community arena's release file (default: the release the pairing's pairing.json or the match's"
        f" ticket.json names, else {community_arena.DEFAULT})",
    )
    ar = sub.add_parser("arena", help="play one pairing of the community arena (docs/SUBMIT-ARENA.md)")
    ar.add_argument("--pair", nargs=2, required=True, metavar=("X", "Y"), help="two client profiles (profiles/*.toml)")
    ar.add_argument("--out", help="the pairing's name under runtime/sessions/ (default arena-<release>-<time>)")
    ar.add_argument("--site", help="the site's URL (default: the one bg3bench login saved)")
    ar.add_argument("--token-file", type=Path, help="the site token's file (default: the one bg3bench login saved)")
    ar.add_argument("--repo", type=Path, default=legacy_cli.REPO, help="the checkout that plays (runner/play.py)")
    ar.add_argument("--runtime", type=Path, help="the dir holding sessions/ (default: <repo>/runtime)")
    ar.add_argument("--arena-release", type=Path, help="the community arena's release file (default: the shipped one)")
    ar.add_argument("--plumbing", action="store_true", help="allow `scripted` sides: a plumbing test, never rated")
    ar.add_argument(
        "--cap", nargs=2, metavar=("X_USD", "Y_USD"),
        help="each side's cost cap in US dollars, or none (community-arena-v3; asked at a terminal when left out)",
    )  # fmt: skip
    tc = sub.add_parser("ticket-code", help="the run's ticket video code")
    tc.add_argument("run_dir", type=Path)
    sv = sub.add_parser("saves", help="install the suite's start saves")
    sv_sub = sv.add_subparsers(dest="what", required=True)
    si = sv_sub.add_parser("install", help="check downloaded start-save zips and unzip them into the Story folder")
    si.add_argument("zips", type=Path, nargs="+", metavar="ZIP|DIR", help="the zips, or a folder holding them")
    ref = sub.add_parser("reference")  # X07's reference file (the site's validation job)
    ref_sub = ref.add_subparsers(dest="what", required=True)
    rb = ref_sub.add_parser("build", help="from a release's results.json")
    rb.add_argument("results", type=Path)
    rb.add_argument("-o", "--out", type=Path)
    nc = sub.add_parser("near-copy")  # D02's index (the site's validation job)
    nc_sub = nc.add_subparsers(dest="what", required=True)
    ne = nc_sub.add_parser("entry", help="a bundle's index entry")
    ne.add_argument("bundle_dir", type=Path)
    ne.add_argument("--id", required=True)
    ne.add_argument("--index", type=Path)
    return ap


def main(argv: Sequence[str] | None = None, *, deps: Deps | None = None, out: TextIO | None = None) -> int:
    a = parser().parse_args(argv)
    deps = deps or Deps()
    stream: TextIO = out or sys.stdout
    try:
        if a.cmd == "start":
            from bg3bench import start  # its steps call this module's login and submit

            return start.main()
        if a.cmd == "login":
            return login(a, deps, stream)
        if a.cmd == "ticket-code":
            return ticket_code(a, stream)
        if a.cmd == "submit":
            return submit_cmd(a, deps, stream)
        if a.cmd == "arena":
            return arena_cmd(a, deps, stream)
        if a.cmd == "saves":
            return saves_install(a, deps, stream)
        if a.cmd == "reference":
            return lookups.main(["reference", str(a.results), *(["-o", str(a.out)] if a.out else [])])
        return lookups.main(
            ["near-copy-entry", str(a.bundle_dir), "--id", a.id, *(["--index", str(a.index)] if a.index else [])]
        )
    except Refused as e:
        print(f"error: {e}\nnext: {e.next_step}", file=sys.stderr)
        return 1
    except SetupRefused as e:  # it says what to fix: a .env that isn't UTF-8 (submit's scrub reads it), ...
        print(f"error: {e}\nnext: fix it, then run bg3bench {a.cmd} again", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    # `python -m bg3bench.cli` runs this file as __main__, a second copy of the module: the other modules raise
    # bg3bench.cli's Refused, which only bg3bench.cli's main catches
    from bg3bench.cli import main as cli_main

    sys.exit(cli_main())
