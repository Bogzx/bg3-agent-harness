# pyright: basic
"""bg3bench (cli.py): login, ticket-code and submit end to end against a site on this machine (an in-process HTTP
server, no network), from a committed fixture run, with the renderer faked (it needs ffmpeg and a recording)."""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_submission_pack import mp4
from test_submission_tickets import NONCE, run_with_ticket
from test_submission_validate import FIGHT, good_run, jpeg, release_for

from bg3bench import accepted, cli, tickets
from bg3bench.serve import security, submit, video
from bg3bench.submission import bundle, codes, pack, ticket_hash

TOKEN = "bgb_" + "k" * 40
SECRET = "a-value-from-the-env-file"
VIDEO_URL = "https://youtu.be/dQw4w9WgXcQ"


class Site:
    """The site's submission and ticket routes on 127.0.0.1, recording what it was sent."""

    def __init__(
        self,
        post_status: int = 202,
        get_status: int = 200,
        get_body: dict | None = None,
        paths: dict[str, tuple[int, dict]] | None = None,
    ):
        self.requests: list[dict] = []
        status_doc = get_body or {"status": "queued", "flags": ["first_submission"], "checks": []}
        seen = self.requests
        by_path = paths or {}

        class Handler(BaseHTTPRequestHandler):
            def answer(self, status: int, body: dict | None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append({"method": "POST", "path": self.path, "headers": dict(self.headers.items()), "body": body})
                if self.path == "/api/submissions":
                    ok = {"id": "sub1", "status": "queued", "archive_sha256": "cc" * 32, "flags": []}
                    self.answer(post_status, ok if post_status == 202 else {"error": {"message": "banned"}})
                else:
                    self.answer(204, None)

            def do_GET(self):
                seen.append({"method": "GET", "path": self.path, "headers": dict(self.headers.items())})
                self.answer(*by_path.get(self.path, (get_status, status_doc)))

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def posts(self, path: str) -> list[dict]:
        return [r for r in self.requests if r["method"] == "POST" and r["path"] == path]


def release_file(tmp_path: Path, d: Path, suite_tickets: bool = True) -> Path:
    release = release_for(d)
    doc = {
        "schema": 1, "kind": "bg3bench.release", "about": "test", "suite": release.suite,
        "versions": release.versions, "pins": release.pins,
        "scenarios": {n: {**s, "save": None} for n, s in release.scenarios.items()}, "saves": [],
        "conditions": {
            c: {
                **e,
                "tools": {**e["tools"], "count": len(e["tools"]["names"])},
                "prompts": {k: {**p, "condition": "rules"} for k, p in e["prompts"].items()},
            }
            for c, e in release.conditions.items()
        },
    } | ({"tickets": {"version": 1}} if suite_tickets else {})  # fmt: skip
    path = tmp_path / "release.json"
    path.write_text(json.dumps(doc))
    return path


class Env:
    """A submitter's machine: a run in runtime/sessions/, a repo with a .env, a config dir, the faked renderer."""

    def __init__(
        self, tmp_path: Path, site_url: str, ticket: bool = True, logged_in: bool = True, suite_tickets: bool = True
    ):
        d = run_with_ticket(tmp_path) if ticket else good_run(tmp_path, FIGHT)
        self.render_doc = json.loads((d / "render.json").read_text())
        (d / "render.json").unlink()
        (d / bundle.FRAMES_TAR).unlink()
        self.release = release_file(tmp_path, d, suite_tickets)
        self.run_dir = tmp_path / "runtime" / "sessions" / "fight-r1"
        self.run_dir.parent.mkdir(parents=True)
        shutil.move(d, self.run_dir)
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        (self.repo / ".env").write_text(f"SOME_KEY={SECRET}\n")
        self.config = tmp_path / "config"
        if logged_in:
            self.config.mkdir()
            (self.config / tickets.SITE_TOKEN).write_text(TOKEN + "\n")
            (self.config / tickets.SITE_FILE).write_text(site_url + "\n")
        self.renders: list = []
        self.deps = cli.Deps(render=self.render, environ={tickets.CONFIG_ENV: str(self.config)}, now=lambda: 1.0e9)

    def render(self, job):
        """What bg3harness.video leaves in job.out: render.json for the bundle's run_hash, frames, evidence.mp4."""
        self.renders.append(job)
        (job.out / "frames").mkdir(parents=True)
        span = self.render_doc["video_end"] - self.render_doc["video_start"]
        (job.out / "render.json").write_text(json.dumps(self.render_doc | {"run_hash": job.run_hash}))
        for i in range(round(span / 30)):
            (job.out / "frames" / f"{i}.jpg").write_bytes(jpeg())
        (job.out / "evidence.mp4").write_bytes(mp4(span))

    def submit(self, *flags: str) -> tuple[int, str]:
        out = io.StringIO()
        argv = ["submit", str(self.run_dir), "--repo", str(self.repo), "--release", str(self.release), *flags]
        return cli.main(argv, deps=self.deps, out=out), out.getvalue()

    def bundle_dir(self) -> Path:
        prepared = submit.state(self.run_dir.parent.parent / "submissions", self.run_dir.name)["prepared"]
        return Path(prepared["bundle_dir"])


def test_submit_renders_then_uploads_with_the_video_and_shows_what_leaves(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        code, out = env.submit()
        assert code == 0, capsys.readouterr().err
        run_id = json.loads((env.run_dir / "manifest.json").read_text())["run_id"]
        assert f"title:       BG3 Bench {run_id}" in out and f"BG3 Bench run {run_id}: " in out
        assert f"bg3bench submit {env.run_dir} --video" in out
        assert len(env.renders) == 1 and env.renders[0].video_code == ticket_hash.ticket_video_code(NONCE)
        # nothing left the machine yet but the series, asking for the account's run number (pin-15)
        assert [r["path"] for r in site.requests] == [runs_path(env)[0]]

        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
        assert code == 0, capsys.readouterr().err
        assert "Local validation: accepted" in out and "Dry run: nothing was uploaded" in out
        assert f"Ticket: yes, video code {ticket_hash.ticket_video_code(NONCE)}" in out
        for f in json.loads((env.bundle_dir() / "bundle.json").read_text())["files"]:
            assert f"  {f['name']}" in out  # every file that would leave is listed
        assert [r["path"] for r in site.requests] == [runs_path(env)[0]] * 2
        assert len(env.renders) == 1  # a re-run goes on from where the run is

        code, out = env.submit("--video", VIDEO_URL)
        assert code == 0, capsys.readouterr().err
        post = site.posts("/api/submissions")
        assert len(post) == 1 and post[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
        archive = (env.bundle_dir().parent / submit.ARCHIVE).read_bytes()
        assert post[0]["body"] == archive
        assert "Uploaded: submission sub1." in out and "Status of sub1: Pending" in out
        # the status link is the site's status page for this submission (site /submission?id=<id>)
        assert f"Status page: {site.url}/submission?id=sub1" in out
        assert TOKEN not in out and TOKEN not in capsys.readouterr().err
        for p in env.bundle_dir().iterdir():
            assert TOKEN.encode() not in p.read_bytes() and SECRET.encode() not in p.read_bytes()

        code, out = env.submit()  # submitted: it shows the status
        assert code == 0 and "Status of sub1" in out and len(site.posts("/api/submissions")) == 1
        assert f"Status page: {site.url}/submission?id=sub1" in out


def test_submit_writes_the_declared_model_block(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        flags = ["--model-name", "My tune", "--base-model", "deepseek-chat", "--model-link", "https://example.org/m"]
        code, out = env.submit("--video", VIDEO_URL, "--dry-run", *flags)
        assert code == 0, capsys.readouterr().err
        envelope = json.loads((env.bundle_dir() / "bundle.json").read_text())
        assert envelope["declared"] == {
            "name": "My tune",
            "base_model": "deepseek-chat",
            "link": "https://example.org/m",
        }
        assert "Model, declared by you" in out and "model_identity" in envelope
        code, _ = env.submit("--video", VIDEO_URL, "--dry-run", "--model-link", "http://plain.example")
        assert code == 1 and "next: --model-link takes an https:// URL" in capsys.readouterr().err


def test_a_run_without_a_ticket_still_submits_and_says_it_goes_to_review(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url, ticket=False)
        assert env.submit()[0] == 0, capsys.readouterr().err
        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
        assert code == 0, capsys.readouterr().err
        assert "Ticket: none. The site takes the run into review" in out
        assert env.renders[0].video_code == ""


def test_upload_without_a_token_says_to_log_in(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url, logged_in=False)
        assert env.submit("--site", site.url)[0] == 0
        code, _ = env.submit("--site", site.url, "--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and "error: no site token" in err and "next: run `uv run bg3bench login` once" in err
        assert site.posts("/api/submissions") == []


def test_a_refusal_from_the_site_is_shown_with_a_next_step(tmp_path, capsys):
    with Site(post_status=403) as site:
        env = Env(tmp_path, site.url)
        env.submit()
        code, _ = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and "the site refused it (HTTP 403): banned" in err and "\nnext: " in err


def test_a_dotenv_that_is_not_utf8_is_an_error_with_its_fix_not_a_traceback(tmp_path, capsys):
    # QA Q8-01: submit's scrub reads the repo's .env (tickets.literals); PowerShell 5.1's > wrote it UTF-16
    with Site() as site:
        env = Env(tmp_path, site.url)
        (env.repo / ".env").write_bytes(f"SOME_KEY={SECRET}\r\n".encode("utf-16"))
        code, _ = env.submit()
        err = capsys.readouterr().err
        assert code == 1 and f"error: {env.repo / '.env'} is not UTF-8 text" in err
        assert "next: fix it, then run bg3bench submit again" in err and SECRET not in err
        assert site.requests == [] and env.renders == []


def test_submit_refuses_what_is_not_a_run_dir(tmp_path, capsys):
    assert cli.main(["submit", str(tmp_path)], deps=cli.Deps(environ={}), out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "is not a finished run" in err and "next: pass runtime/sessions/<run>" in err


def test_a_run_without_a_recording_says_how_to_get_one(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        env.deps.render = cli.render_process  # the real one: the fixture run has no recording/index.json
        code, _ = env.submit()
        err = capsys.readouterr().err
        assert code == 1 and "has no recording" in err and "next: a run needs its recording" in err


PROBE = f"/api/submissions/{cli.LOGIN_PROBE}"
UNKNOWN_TOKEN = (401, {"error": {"code": "unauthenticated", "message": "log in or send a panel token"}})
NO_SUCH_SUBMISSION = (404, {"error": {"code": "not_found", "message": "no such submission"}})


def test_login_saves_the_token_unseen_and_the_site(tmp_path):
    cfg = tmp_path / "config"
    asked: list[str] = []
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: asked.append(p) or f"  {TOKEN}\n")
    out = io.StringIO()
    with Site(paths={PROBE: NO_SUCH_SUBMISSION}) as site:
        assert cli.main(["login", "--site", site.url + "/"], deps=deps, out=out) == 0
        # QA Q2-04: one GET with the token checks it before it is saved
        assert [r["path"] for r in site.requests] == [PROBE]
        assert site.requests[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert f"Open {site.url}/account" in out.getvalue() and TOKEN not in out.getvalue()
    assert "The site accepts this token." in out.getvalue()
    assert asked == ["site token: "]
    token_file = cfg / tickets.SITE_TOKEN
    assert token_file.read_bytes() == (TOKEN + "\n").encode() and security.is_private(token_file)
    assert tickets.site_url({tickets.CONFIG_ENV: str(cfg)}) == site.url
    assert tickets.read_token(token_file) == TOKEN


def test_login_asks_again_after_an_enter_on_a_terminal_only(tmp_path):
    """live-19 G: Enter at `site token:` ended login (and bg3bench start) with "that isn't a token"."""
    for tty, pasted, rc in ((True, ["", "  \n", TOKEN], 0), (False, ["\n", TOKEN], 1)):  # a pipe: nothing more comes
        cfg, out = tmp_path / str(tty), io.StringIO()
        deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p, a=pasted: a.pop(0),
                        interactive=lambda t=tty: t)  # fmt: skip
        with Site(paths={PROBE: NO_SUCH_SUBMISSION}) as site:
            assert cli.main(["login", "--site", site.url], deps=deps, out=out) == rc
        nagged = out.getvalue().count("Nothing pasted: paste the token (Ctrl-C stops).\n")
        assert (nagged, (cfg / tickets.SITE_TOKEN).exists(), len(pasted)) == ((2, True, 0) if tty else (0, False, 1))


def test_login_says_that_every_ticketed_run_reports_to_the_site_even_one_never_submitted(tmp_path):
    """REVIEW-v012-legal gap 7: login said only that runs now take tickets. A ticketed run reports its start, a beat a
    minute and its end while it plays (tickets.Ticketed), whether or not it is ever submitted: login says so. QA Q6-14:
    it said so only after it had saved the token; it says so before it asks for the token."""
    out = io.StringIO()
    before_prompt: list[str] = []
    deps = cli.Deps(
        environ={tickets.CONFIG_ENV: str(tmp_path / "config")},
        getpass=lambda p: before_prompt.append(out.getvalue()) or TOKEN,
    )
    with Site(paths={PROBE: NO_SUCH_SUBMISSION}) as site:
        assert cli.main(["login", "--site", site.url], deps=deps, out=out) == 0
    notice = (
        "While this computer is logged in, every run of a suite that takes tickets reports to the site while it plays"
        " (its start, a heartbeat every minute, its end), also a run you never submit."
    )
    assert len(before_prompt) == 1 and notice in before_prompt[0].splitlines()
    assert out.getvalue().count(notice) == 1


def test_login_refuses_a_token_the_site_does_not_know_and_saves_nothing(tmp_path, capsys):
    """QA Q2-04: any string used to be saved, and a run then played without a ticket."""
    cfg = tmp_path / "config"
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: "bgb_" + "z" * 40)
    with Site(paths={PROBE: UNKNOWN_TOKEN}) as site:
        assert cli.main(["login", "--site", site.url], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "the site doesn't accept this token: the site refused it (HTTP 401): log in or send a panel token" in err
    assert f"next: create a new token on {site.url}/account and run `uv run bg3bench login` again" in err
    assert not (cfg / tickets.SITE_TOKEN).exists() and not (cfg / tickets.SITE_FILE).exists()


def test_login_with_a_banned_account_says_why_and_not_to_try_later(tmp_path, capsys):
    """vrev-154 N2: a 403 got "try bg3bench login again later", which can't help."""
    cfg = tmp_path / "config"
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: TOKEN)
    with Site(paths={PROBE: (403, {"error": {"code": "banned", "message": "this account can't submit"}})}) as site:
        assert cli.main(["login", "--site", site.url], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "(HTTP 403): this account can't submit" in err and "later" not in err
    assert not (cfg / tickets.SITE_TOKEN).exists()


def test_login_with_a_site_that_does_not_answer_saves_nothing(tmp_path, capsys):
    cfg = tmp_path / "config"
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: TOKEN)
    with Site() as site:
        url = site.url
    assert cli.main(["login", "--site", url], deps=deps, out=io.StringIO()) == 1  # the server is gone
    err = capsys.readouterr().err
    assert f"couldn't reach {url}" in err
    assert "next: check your network and the site's address, then run `uv run bg3bench login` again\n" in err
    assert not (cfg / tickets.SITE_TOKEN).exists()


def test_login_reads_a_piped_token_from_stdin_without_getpass(monkeypatch):
    # Windows' getpass reads the console, not stdin: a token piped into `bg3bench login` hung there
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(f"{TOKEN}\nmore\n"))
    monkeypatch.setattr(cli.getpass_mod, "getpass", lambda p: pytest.fail("getpass on a pipe"))
    assert cli.Deps().getpass("site token: ") == f"{TOKEN}\n"


def test_login_asks_getpass_on_a_terminal(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(cli.sys, "stdin", Tty("not read\n"))
    monkeypatch.setattr(cli.getpass_mod, "getpass", lambda p: f"typed after {p}")
    assert cli.Deps().getpass("site token: ") == "typed after site token: "
    assert cli.Deps().interactive() is True  # login asks again after an Enter here, not on a pipe


@pytest.mark.parametrize(
    ("site", "pasted", "why"), [(None, TOKEN, "no site URL"), ("https://b.example", "a b", "isn't a token")]
)
def test_login_refuses_without_a_site_or_with_a_bad_paste(tmp_path, capsys, site, pasted, why):
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(tmp_path / "c")}, getpass=lambda p: pasted)
    assert cli.main(["login", *(["--site", site] if site else [])], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert why in err and "\nnext: " in err and not (tmp_path / "c" / tickets.SITE_TOKEN).exists()
    assert "panel" not in err  # QA Q2-05: a CLI user never started the panel


def test_ticket_code_prints_the_runs_code(tmp_path):
    d = run_with_ticket(tmp_path)
    out = io.StringIO()
    assert cli.main(["ticket-code", str(d)], out=out) == 0
    assert f"video code: {ticket_hash.ticket_video_code(NONCE)}" in out.getvalue()
    (d / "ticket.json").unlink()
    out = io.StringIO()
    assert cli.main(["ticket-code", str(d)], out=out) == 0 and "played without a ticket" in out.getvalue()


def test_reference_build_and_near_copy_entry_go_to_lookups(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps({"schema": 1, "runs": []}))
    assert cli.main(["reference", "build", str(tmp_path / "results.json"), "-o", str(tmp_path / "ref.json")]) == 0
    assert json.loads((tmp_path / "ref.json").read_text())["cells"] == {}
    d = good_run(tmp_path, FIGHT)
    assert cli.main(["near-copy", "entry", str(d), "--id", "x", "--index", str(tmp_path / "i.json")]) == 0
    assert json.loads((tmp_path / "i.json").read_text())["entries"][0]["id"] == "x"


def test_a_rejected_run_shows_each_failed_checks_next_step(tmp_path, capsys, monkeypatch):
    real = submit.BenchSubmission.validate

    def failing(self, bundle_dir, *, literals, submission):
        v = real(self, bundle_dir, literals=literals, submission=submission)
        checks = [c | {"ok": False, "detail": "edited"} if c["code"] == "F03" else c for c in v["checks"]]
        return {**v, "accepted": False, "checks": checks}

    monkeypatch.setattr(submit.BenchSubmission, "validate", failing)
    with Site() as site:
        env = Env(tmp_path, site.url)
        code, out = env.submit()
        assert code == 1 and "  F03 failed: edited" in out
        assert f"    next: {codes.NEXT['F03']}" in out
        assert "next: " in capsys.readouterr().err and env.renders == []


def test_a_flag_check_reads_as_a_flag_not_a_failure_with_a_next_step(tmp_path, capsys, monkeypatch):
    """QA Q7-27: a Windows run's expected P03 flag printed "P03 failed: ..." and "next: Nothing to do: ...", which
    reads like a problem to fix. A flag check reads "P03 (flag): ..." with no next step; M01, which stops the upload
    until --yes, and the failing checks keep "failed" and their next step."""
    real = submit.BenchSubmission.validate
    detail = "Windows runs of bench-v0.12 are not parity-checked yet: listed, marked not verified"

    def flagging(self, bundle_dir, *, literals, submission):
        v = real(self, bundle_dir, literals=literals, submission=submission)
        p03 = {"code": "P03", "ok": False, "severity": "flag", "detail": detail}
        return {**v, "checks": [*v["checks"], p03], "flags": [*(v.get("flags") or []), "parity_unchecked"]}

    monkeypatch.setattr(submit.BenchSubmission, "validate", flagging)
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
    assert code == 0 and f"  P03 (flag): {detail}\n    {codes.NEXT['P03']}\n" in out, out
    assert "P03 failed" not in out and "next: Nothing to do" not in out


def recorded_job(tmp_path: Path) -> video.Job:
    run_dir = tmp_path / "run"
    (run_dir / video.RECORDING_INDEX).parent.mkdir(parents=True)
    (run_dir / video.RECORDING_INDEX).write_text("{}")
    return video.Job(run_dir=run_dir, source=tmp_path / "bundle", out=tmp_path / "out", run_id="r", run_hash="0" * 64)


def test_render_process_runs_the_renderer_with_its_output_in_render_log(tmp_path, monkeypatch):
    job = recorded_job(tmp_path)
    script = f"import pathlib; print('encoding'); pathlib.Path({str(job.out / video.VIDEO)!r}).write_bytes(b'mp4')"
    monkeypatch.setattr(video, "command", lambda python, j: [python, "-c", script])
    cli.render_process(job)
    assert (job.out / video.VIDEO).read_bytes() == b"mp4" and "encoding" in (job.out / video.LOG).read_text()


@pytest.mark.parametrize(
    ("script", "rc"), [("import sys; sys.exit(3)", 3), ("pass", 0)], ids=["renderer fails", "no video written"]
)
def test_a_failed_render_names_its_log(tmp_path, monkeypatch, script, rc):
    job = recorded_job(tmp_path)
    monkeypatch.setattr(video, "command", lambda python, j: [python, "-c", script])
    with pytest.raises(cli.PanelError, match=rf"the render failed \(exit {rc}\): see .*render.log"):
        cli.render_process(job)


def test_a_run_dir_outside_a_runtime_needs_runtime(tmp_path, capsys):
    d = good_run(tmp_path, FIGHT)
    assert cli.main(["submit", str(d)], deps=cli.Deps(environ={}), out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "is not under a runtime's sessions/" in err and "next: pass --runtime" in err


def test_a_release_file_that_is_missing_is_refused_before_any_render(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        env.release = tmp_path / "no-such-release.json"
        code, _ = env.submit()
        err = capsys.readouterr().err
        assert code == 1 and "no release file of the suite" in err and "next: only a valid, finished run" in err
        assert env.renders == []


def test_a_superseded_matrix_attempt_is_refused(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        run_id = json.loads((env.run_dir / "manifest.json").read_text())["run_id"]
        q = tmp_path / "runtime" / "matrix" / "m1" / accepted.QUEUE
        q.parent.mkdir(parents=True)
        rows = [
            {"type": "start", "job": "j", "attempt": 1},
            {"type": "end", "job": "j", "attempt": 1, "result": {"run_id": run_id, "valid": True}},
            {"type": "start", "job": "j", "attempt": 2},
            {"type": "end", "job": "j", "attempt": 2, "result": {"run_id": run_id + "-b", "valid": True}},
        ]
        q.write_text("".join(json.dumps(r) + "\n" for r in rows))
        code, _ = env.submit()
        err = capsys.readouterr().err
        assert code == 1 and "a superseded attempt never counts" in err and "next: submit the run its matrix" in err
        assert env.renders == []


def test_a_render_the_bundle_refuses_says_to_render_again(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        real = env.render

        def wrong_hash(job):
            real(job)
            (job.out / "render.json").write_text(json.dumps(env.render_doc | {"run_hash": "0" * 64}))

        env.deps.render = wrong_hash
        code, _ = env.submit()
        err = capsys.readouterr().err
        assert code == 1 and "next: render again" in err
        assert submit.state(env.run_dir.parent.parent / "submissions", env.run_dir.name)["prepared"]["render"]["error"]


def test_a_bad_video_url_is_refused_with_the_urls_it_takes(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", "https://vimeo.com/123")
        err = capsys.readouterr().err
        assert code == 1 and "next: pass the video's YouTube URL" in err
        assert [r["path"] for r in site.requests] == [runs_path(env)[0]] * 2  # the run number only, no upload


def test_a_bundle_rejected_after_its_video_is_added_is_never_uploaded(tmp_path, capsys, monkeypatch):
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        real = submit.BenchSubmission.validate

        def rejecting(self, bundle_dir, *, literals, submission):
            v = real(self, bundle_dir, literals=literals, submission=submission)
            checks = [c | {"ok": False, "detail": "x"} if c["code"] == "S01" else c for c in v["checks"]]
            return {**v, "accepted": False, "checks": checks}

        monkeypatch.setattr(submit.BenchSubmission, "validate", rejecting)
        code, out = env.submit("--video", VIDEO_URL, "--dry-run")  # a dry run says so too, not "nothing uploaded"
        err = capsys.readouterr().err
        assert code == 1 and "Local validation: REJECTED" in out and "Dry run" not in out
        assert "the site would too" in err and f"next: {codes.NEXT['S01']}" in err
        code, _ = env.submit("--video", VIDEO_URL)
        assert code == 1 and site.posts("/api/submissions") == []


@pytest.mark.parametrize("code", ["S01", "P01", "F03"])
def test_a_rejected_run_ends_with_the_failed_checks_own_next_step(tmp_path, capsys, monkeypatch, code):
    """QA Q2-10: the last next line said "play it again (a re-pack can't fix the record)" under a check whose own next
    step was a re-pack; it is now the failed check's step, or with several steps a pointer to them."""
    real = submit.BenchSubmission.validate

    def failing(self, bundle_dir, *, literals, submission):
        v = real(self, bundle_dir, literals=literals, submission=submission)
        return {**v, "accepted": False, "checks": [*v["checks"], {"code": code, "ok": False, "detail": "x"}]}

    monkeypatch.setattr(submit.BenchSubmission, "validate", failing)
    with Site() as site:
        assert Env(tmp_path, site.url).submit()[0] == 1
        assert f"\nnext: {codes.NEXT[code]}" in capsys.readouterr().err


def test_a_token_without_a_site_url_says_how_to_name_the_site(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        (env.config / tickets.SITE_FILE).unlink()
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert (
            code == 1
            and "error: no site URL" in err
            and "next: run `uv run bg3bench login --site https://benchmark.bogdantruta.com`" in err
        )
        assert "your browser shows on the site, then submit again\n" in err
        assert "this computer isn't logged in to a site and no --site was given" in err and "<the site>" not in err
        assert site.requests == []  # no site known: not even the ticket's end was resent


def test_login_without_a_site_says_none_is_known_and_names_no_placeholder(tmp_path, capsys):
    """QA Q6 (pR): the refusals printed `https://<the site>`. With no --site, no $BG3BENCH_SITE and no saved site,
    login says that no site is known."""
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(tmp_path / "c")}, getpass=lambda p: TOKEN)
    assert cli.main(["login"], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "error: no site URL: no --site was given and this computer isn't logged in to a site" in err
    assert f"next: {tickets.LOGIN_STEP}\n" in err and "<the site>" not in err


@pytest.mark.parametrize("where", ["--site", "env", "saved"])
def test_a_bad_site_url_is_refused_naming_where_it_came_from(tmp_path, capsys, where):
    cfg = tmp_path / "c"
    environ = {tickets.CONFIG_ENV: str(cfg)}
    argv = ["login"]
    if where == "--site":
        argv += ["--site", "http://b.example"]
    elif where == "env":
        environ[tickets.SITE_ENV] = "http://b.example"
    else:
        cfg.mkdir()
        (cfg / tickets.SITE_FILE).write_text("http://b.example\n")
    deps = cli.Deps(environ=environ, getpass=lambda p: TOKEN)
    assert cli.main(argv, deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    named = {"--site": "--site", "env": f"${tickets.SITE_ENV}", "saved": "the site bg3bench login saved in"}[where]
    assert "error: bad site URL 'http://b.example': https://<host> only, from " + named in err
    assert "next: pass --site with the site's https:// address" in err and "<the site>" not in err


def test_submit_names_the_bad_site_it_was_given(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        code, _ = env.submit("--site", "ftp://b.example")
        err = capsys.readouterr().err
        assert code == 1 and "bad site URL 'ftp://b.example'" in err and "from --site" in err
        assert "<the site>" not in err


def test_the_same_declared_model_again_leaves_the_bundle_as_it_is(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        assert env.submit("--model-name", "My tune")[0] == 0
        archive = env.bundle_dir().parent / submit.ARCHIVE
        before = [(p, p.stat().st_mtime_ns) for p in (env.bundle_dir() / "bundle.json", archive)]
        assert env.submit("--model-name", "My tune")[0] == 0
        assert [(p, p.stat().st_mtime_ns) for p, _ in before] == before  # nothing re-packed


def test_a_suite_without_tickets_is_refused_at_every_step_even_a_dry_run(tmp_path, capsys):
    """The site takes no run of such a suite (SUBMIT.md): a bundle prepared earlier (the panel, another release
    file) goes no further, neither with its video, a dry run nor a declared model."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and len(env.renders) == 1
        env.release = release_file(tmp_path, env.run_dir, suite_tickets=False)
        capsys.readouterr()
        for flags in (("--video", VIDEO_URL, "--dry-run"), ("--video", VIDEO_URL), ("--model-name", "My tune")):
            code, out = env.submit(*flags)
            err = capsys.readouterr().err
            assert code == 1 and "doesn't use tickets" in err and "next: submit a run of a suite" in err, flags
            assert "Dry run" not in out and "YouTube" not in out
        assert len(env.renders) == 1 and site.posts("/api/submissions") == []


def test_status_shows_the_run_page_and_the_last_status_without_a_login(tmp_path, capsys):
    with Site(get_body={"status": "accepted", "flags": [], "checks": [], "run_url": "https://b.example/run?id=1"}) as s:
        env = Env(tmp_path, s.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0
        code, out = env.submit()
        assert code == 0 and "Status of sub1: On the board" in out and "Run page: https://b.example/run?id=1" in out
        (env.config / tickets.SITE_TOKEN).unlink()
        gets = len(s.requests)
        code, out = env.submit()
        assert code == 0 and "Submitted already: sub1, last seen: On the board." in out and len(s.requests) == gets


def test_a_status_the_site_cannot_give_says_to_try_again_later(tmp_path, capsys):
    with Site(get_status=503, get_body={"error": {"message": "busy"}}) as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and "busy" in err and "next: try again later" in err
        assert len(site.posts("/api/submissions")) == 1  # the upload went; only the status failed


# ------------------------------------------------------------------------------------------ QA round 1 (Q2), 2026-12-04

IN_REVIEW = {
    "status": "accepted",
    "flags": ["duplicate_suspect", "check_review", "quarantined"],
    "checks": [],
    "status_reason": None,
    "review": [{"code": "D02", "next": "Nothing to do: a reviewer compares it with the similar submission."}],
    "next": "Nothing to do: an admin looks at the run.",
}
RAW_WORDS = ("accepted", "quarantined", "duplicate_suspect", "check_review", "queued")


@pytest.mark.parametrize(
    ("doc", "title", "line", "steps"),
    [
        ({"status": "queued", "flags": []}, "Pending", "We are checking the run.", []),
        (IN_REVIEW, "In review", "The run stays off the board until the admin has looked at it.",
         ["next: Nothing to do: an admin looks at the run."]),
        ({**IN_REVIEW, "flags": ["duplicate_suspect"]}, "On the board", "The run is on the board.", []),
        ({"status": "rejected", "flags": ["quarantined"], "checks": [],
          "status_reason": "The run was rejected: The video shows another scenario, not this run.\nE01: no id line",
          "next": "If you think this is wrong, open an issue with the submission id."},
         "Rejected", "The video shows another scenario, not this run.",
         ["next: If you think this is wrong, open an issue with the submission id."]),
        ({**IN_REVIEW, "review": [{"code": "E01", "next": "Make the video public."},
                                  {"code": "E02", "next": "Make the video public."}]},
         "In review", "The run stays off the board", ["next: E01, E02: Make the video public."]),
    ],
)  # fmt: skip
def test_status_says_the_status_pages_word_and_what_to_do_never_the_raw_flags(
    tmp_path, capsys, doc, title, line, steps
):
    """QA Q2-06, Q2-14, Q2-27a: the CLI printed "accepted, flags duplicate_suspect, check_review, quarantined" for a
    run in review, a cleared flag after the admin released it, and no reason or next step for a rejection."""
    with Site(get_body=doc) as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0, capsys.readouterr().err
        code, out = env.submit()
    assert code == 0, capsys.readouterr().err
    assert f"Status of sub1: {title}\n" in out and line in out
    if doc.get("status_reason"):  # vrev-154 N3: every line of a two-line reason stays under the title
        assert "\n  E01: no id line\n" in out
    for step in steps:
        assert f"  {step}\n" in out
    if not steps:
        assert "next:" not in out
    assert not any(w in out.lower() for w in RAW_WORDS), out
    assert f"Status page: {site.url}/submission?id=sub1" in out


def m01_flagged(monkeypatch):
    real = submit.BenchSubmission.validate

    def flagging(self, bundle_dir, *, literals, submission):
        v = real(self, bundle_dir, literals=literals, submission=submission)
        detail = "declared base model 'claude-sonnet-5-5', the log gpt-6-luna (27 responses)"
        checks = [c | {"ok": False, "detail": detail} if c["code"] == "M01" else c for c in v["checks"]]
        return {**v, "checks": checks, "flags": [*(v.get("flags") or []), "model_mismatch"]}

    monkeypatch.setattr(submit.BenchSubmission, "validate", flagging)


def test_a_model_the_log_does_not_show_stops_before_the_upload_unless_yes(tmp_path, capsys, monkeypatch):
    """QA Q2-28: the local check flagged M01 and the same command uploaded anyway; afterwards it can't be fixed."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        m01_flagged(monkeypatch)
        code, out = env.submit("--video", VIDEO_URL, "--base-model", "claude-sonnet-5-5")
        err = capsys.readouterr().err
        assert code == 1 and site.posts("/api/submissions") == []
        assert "the run's log doesn't show the model this submission names" in err
        assert f"next: {codes.NEXT['M01']}" in err
        assert "Nothing was sent." in out
        assert "files would leave this machine" in out and "files leave this machine" not in out  # vrev-154 N1
        code, out = env.submit("--video", VIDEO_URL, "--base-model", "claude-sonnet-5-5", "--yes")
        assert code == 0 and len(site.posts("/api/submissions")) == 1, capsys.readouterr().err


def test_flags_given_for_a_run_submitted_already_are_named_as_ignored(tmp_path, capsys):
    """QA Q2-28: `submit RUN --base-model X --video URL` on a submitted run printed its status and nothing else."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0
        code, out = env.submit("--base-model", "gpt-6-luna", "--video", VIDEO_URL)
    assert code == 0 and len(site.posts("/api/submissions")) == 1
    # the submitted video again is no change (vrev-154 S1); the other flag is named
    assert "This run is submitted already, so --base-model changes nothing" in out
    assert "a submitted run can't be changed or sent again" in out


def test_a_prepared_bundle_whose_files_were_edited_is_repacked_with_repack(tmp_path, capsys):
    """QA Q2-10, Q2-11: the next step said "run bg3bench submit again to re-pack it", which only printed the same
    bundle's YouTube text; the summary line said a re-pack can't help; the rejection listed files as leaving."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        listed = json.loads((env.bundle_dir() / "bundle.json").read_text())["files"][0]["name"]
        with (env.bundle_dir() / listed).open("ab") as f:
            f.write(b" ")
        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
        err = capsys.readouterr().err
        assert code == 1 and "Local validation: REJECTED" in out
        assert "Nothing was sent." in out and "leave this machine" not in out
        assert f"next: {codes.NEXT['F02']}" in err and "--repack" in codes.NEXT["F02"]
        assert "can't fix" not in err and "play it again" not in err  # one next step, no contradiction
        code, out = env.submit("--repack")
        assert code == 0, capsys.readouterr().err
        assert len(env.renders) == 2 and f"Then: bg3bench submit {env.run_dir} --video" in out
        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
        assert code == 0 and "Local validation: accepted" in out, capsys.readouterr().err
        assert site.posts("/api/submissions") == []


def test_an_upload_to_a_site_that_does_not_answer_says_to_check_the_address(tmp_path, capsys):
    """QA Q2-13: "fix what the site names" when the site said nothing, and the errno text."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
    code, _ = env.submit("--video", VIDEO_URL)  # the server is gone
    err = capsys.readouterr().err
    assert code == 1 and f"couldn't reach {site.url}" in err
    assert "next: check your network and the site's address, then run the same command again (nothing is lost)" in err
    assert "fix what the site names" not in err


def test_the_help_shows_the_submitters_commands_only_without_check_codes():
    """QA Q2-33: the site's job commands were listed next to login/submit; run_dir had no help; M01 in a flag's help."""
    ap = cli.parser()
    top = ap.format_help()
    assert "login" in top and "submit" in top and "reference" not in top and "near-copy" not in top
    sub = next(a for a in ap._actions if isinstance(a, argparse._SubParsersAction))
    text = sub.choices["submit"].format_help()
    assert "runtime/sessions/<run id>" in text and "M01" not in text and "--repack" in text and "--yes" in text
    assert cli.main(["reference", "build", "/nonexistent.json"], out=io.StringIO()) != 0  # still there for the job


@pytest.mark.parametrize(
    "url",
    [
        "https://studio.youtube.com/video/dQw4w9WgXcQ/edit",
        "https://studio.youtube.com/video/dQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    ],
)
def test_a_youtube_studio_link_names_its_video(url):
    """QA Q2-25: the address bar after an upload is a Studio link."""
    assert pack.youtube_id(url) == "dQw4w9WgXcQ"


def test_without_a_declared_base_model_m01_gives_no_base_model_advice(tmp_path, capsys, monkeypatch):
    """QA Q2-12: "or correct --base-model" was printed to a submitter who passed no --base-model."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        m01_flagged(monkeypatch)
        code, out = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
    assert code == 1 and site.posts("/api/submissions") == []
    assert "--base-model" not in out + err
    assert (
        "the run's log doesn't show the model its manifest names" in err and f"next: {cli._M01_NEXT_UNDECLARED}" in err
    )


def test_checking_a_pending_run_again_with_its_own_video_url_warns_of_nothing(tmp_path, capsys):
    """vrev-154 S1: the Pending line said "run this command again"; re-running `submit RUN --video URL` then printed
    "--video changes nothing" on every check. The line names the command, and the submitted video isn't a change."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0
        for flags in (("--video", VIDEO_URL), ("--video", "dQw4w9WgXcQ", "--dry-run"), ()):
            code, out = env.submit(*flags)
            assert code == 0 and "submitted already" not in out, (flags, out)
            assert f"run bg3bench submit {env.run_dir} again to see the result" in out
        code, out = env.submit("--video", "https://youtu.be/aaaaaaaaaaa")  # another video is a change
        assert code == 0 and "This run is submitted already, so --video changes nothing" in out


HAND = (
    "Verified: the admin checked this community run by hand. It counts in its model's numbers but gets no place: "
    "places come only from the release's ranking of our own runs."
)
NOT_VERIFIED = (
    "Community, not verified: the submitter played it on their own computer, and it reached the board through our "
    "automatic checks or the admin's review. The admin hasn't verified it by hand. A community run the admin checks by "
    "hand is marked verified and counts in its model's numbers, but gets no place: places come only from the release's "
    "ranking of our own runs. The submitter doesn't need to do anything for it: the admin decides which runs to check."
)


@pytest.mark.parametrize(
    ("run", "flags", "tier"),
    [
        ({"tier": "verified"}, ["admin_verified"], HAND),
        ({"tier": "verified"}, ["reproduced"], HAND),
        ({"tier": "verified"}, [], "Verified: played by the benchmark itself."),
        ({"tier": "community"}, ["admin_verified"], NOT_VERIFIED),
        (None, [], NOT_VERIFIED),
    ],
)
def test_a_run_on_the_board_says_its_tier_once_under_the_line_as_the_status_page_does(
    tmp_path, capsys, run, flags, tier
):
    """The site's status page (status.js statusView + tierLine, fo-community fix/qa1-pages 69372fd5): "The run is on
    the board." for every tier, then the tier's paragraph; `run` is null before the bundle is read."""
    with Site(get_body={"status": "accepted", "flags": flags, "checks": [], "run": run}) as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0, capsys.readouterr().err
        code, out = env.submit()
    assert code == 0 and f"Status of sub1: On the board\n  The run is on the board.\n  {tier}\n" in out
    assert "on the board, marked" not in out  # the old line said the tier in it too


def test_the_m01_stop_offers_only_a_step_that_works(tmp_path, capsys, monkeypatch):
    """fo-community review B32: "correct --base-model (or leave it out)" was false for "leave it out": the prepared
    bundle keeps the declared base model, so a re-run without the flag stops again for the same model."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        m01_flagged(monkeypatch)
        assert env.submit("--video", VIDEO_URL, "--base-model", "claude-sonnet-5-5")[0] == 1
        first = capsys.readouterr().err
        assert "leave it out" not in first
        assert f"next: {codes.NEXT['M01']}" in first
        code, _ = env.submit("--video", VIDEO_URL)  # the flag left out: the declaration stays, so does the stop
        assert code == 1 and "the model this submission names" in capsys.readouterr().err
        assert site.posts("/api/submissions") == []


def m01_steps(out: str, err: str) -> tuple[str, str]:
    """The M01 row's next step (stdout) and the stop's next step (stderr)."""
    row = re.search(r"  M01 failed: .*\n    next: (.+)", out)
    stop = re.search(r"^next: (.+)", err, re.MULTILINE)
    assert row and stop, (out, err)
    return row[1], stop[1]


@pytest.mark.parametrize("declared", [("--base-model", "claude-sonnet-5-5"), ()])
def test_the_m01_row_names_the_step_that_works_as_the_stop_does(tmp_path, capsys, monkeypatch, declared):
    """QA Q2r2-01: the M01 row said "Submit the run as it was logged ...": the same command without --base-model
    stops again (the prepared bundle keeps the declaration), and without one the same command stops too. The row
    names the stop's own step, and that step sends the run."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        m01_flagged(monkeypatch)
        code, out = env.submit("--video", VIDEO_URL, *declared)
        row, stop = m01_steps(out, capsys.readouterr().err)
        assert code == 1 and row == stop and "as it was logged" not in out
        assert "--yes" in row and ("--base-model" in row) == bool(declared)
        code, _ = env.submit("--video", VIDEO_URL, *declared, "--yes")  # the step followed
        assert code == 0 and len(site.posts("/api/submissions")) == 1, capsys.readouterr().err


@pytest.mark.parametrize("declared", [("--base-model", "claude-sonnet-5-5"), ()])
def test_a_dry_run_that_would_stop_at_m01_names_what_sends_it(tmp_path, capsys, monkeypatch, declared):
    """QA Q2r2-02: a dry run the M01 stop would hold ended "Run the same command without --dry-run to send it.", and
    that command stopped (exit 1)."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        m01_flagged(monkeypatch)
        code, out = env.submit("--video", VIDEO_URL, *declared, "--dry-run")
        assert code == 0 and "Dry run: nothing was uploaded." in out
        assert "without --dry-run to send it" not in out
        fix = "with --base-model corrected, or with --yes added" if declared else "with --yes added"
        assert f"To send it, run the same command without --dry-run and {fix}." in out
        assert env.submit("--video", VIDEO_URL, *declared)[0] == 1  # without --dry-run alone: the stop
        code, _ = env.submit("--video", VIDEO_URL, *declared, "--yes")
        assert code == 0 and len(site.posts("/api/submissions")) == 1, capsys.readouterr().err


# ------------------------------------------------------------------- coverage of #154's lines (CI gate, 2026-12-04)


def test_login_with_a_site_error_saves_nothing_and_says_to_try_later(tmp_path, capsys):
    cfg = tmp_path / "config"
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: TOKEN)
    with Site(paths={PROBE: (500, {"error": {"code": "internal", "message": "the database is down"}})}) as site:
        assert cli.main(["login", "--site", site.url], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "(HTTP 500): the database is down" in err and "next: try `uv run bg3bench login` again later" in err
    assert not (cfg / tickets.SITE_TOKEN).exists()


@pytest.mark.parametrize(
    ("doc", "title", "line"),
    [
        (
            {"status": "accepted", "flags": ["evidence_missing"]},
            "Off the board",
            "Its evidence video is gone or private on YouTube, so the run is off the board.",
        ),
        ({"status": "rejected", "status_reason": "F01: the bundle changed"}, "Rejected", "F01: the bundle changed"),
        ({"status": "rejected"}, "Rejected", "A check failed: see the status page."),
        ({"status": "withdrawn"}, "Withdrawn", "You took this run back."),
        (
            {"status": "removed", "status_reason": "spam"},
            "Removed",
            "The admin took this run off the board. Reason: spam",
        ),
        ({"status": "removed"}, "Removed", "The admin took this run off the board."),
        ({"status": "paused"}, "Pending", "Status: paused."),
    ],
)
def test_each_status_reads_as_the_status_page_says_it(doc, title, line):
    got_title, got_line = cli.status_view(doc)
    assert got_title == title and got_line.startswith(line)
    if title == "Removed" and "status_reason" not in doc:
        assert "Reason" not in got_line


def test_failed_checks_with_different_next_steps_point_to_each_checks_own_line():
    one = {"checks": [{"code": "F01", "ok": False}, {"code": "F02", "ok": False}, {"code": "P02", "ok": True}]}
    assert cli._fix_hint(one) == codes.NEXT["F01"] == codes.NEXT["F02"]
    mixed = {"checks": [{"code": "F01", "ok": False}, {"code": "P02", "ok": False}]}
    assert codes.NEXT["F01"] != codes.NEXT["P02"]
    assert cli._fix_hint(mixed) == "do what each failed check's next line above says, then run bg3bench submit again"
    assert cli._fix_hint({"checks": [{"code": "no-such-check", "ok": False}]}).startswith("do what each")


def test_a_video_flag_that_is_no_youtube_link_counts_as_a_new_video():
    assert cli._video_id(VIDEO_URL) == "dQw4w9WgXcQ"
    assert cli._video_id("https://example.com/not-a-video") is None


def test_a_status_with_the_site_gone_says_it_could_not_reach_it(tmp_path, capsys):
    with Site(get_body={"status": "accepted", "flags": [], "checks": []}) as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0
    capsys.readouterr()
    code, _ = env.submit()  # the server is gone
    err = capsys.readouterr().err
    assert code == 1 and f"couldn't reach {site.url}" in err and "next: check your network, then run the same" in err


def runs_path(env: Env) -> tuple[str, int, str]:
    """The run-number route submit asks for env's run (GET /api/me/runs?series=<series>), its number and run id."""
    man = json.loads((env.run_dir / "manifest.json").read_text())
    return f"{tickets.RUNS_PATH}?series={man['series']}", man["run"], man["run_id"]
