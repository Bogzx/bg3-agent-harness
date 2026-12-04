# pyright: basic
"""bg3bench (cli.py): login, ticket-code and submit end to end against a site on this machine (an in-process HTTP
server, no network), from a committed fixture run, with the renderer faked (it needs ffmpeg and a recording)."""

from __future__ import annotations

import io
import json
import shutil
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_submission_pack import mp4
from test_submission_tickets import NONCE, run_with_ticket
from test_submission_validate import FIGHT, good_run, jpeg, release_for

from bg3bench import accepted, cli, tickets
from bg3bench.serve import submit, video
from bg3bench.submission import bundle, codes, ticket_hash

TOKEN = "bgb_" + "k" * 40
SECRET = "a-value-from-the-env-file"
VIDEO_URL = "https://youtu.be/dQw4w9WgXcQ"


class Site:
    """The site's submission and ticket routes on 127.0.0.1, recording what it was sent."""

    def __init__(self, post_status: int = 202, get_status: int = 200, get_body: dict | None = None):
        self.requests: list[dict] = []
        status_doc = get_body or {"status": "pending_review", "flags": ["first_submission"], "checks": []}
        seen = self.requests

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
                self.answer(get_status, status_doc)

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
        assert site.requests == []  # nothing left the machine yet

        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
        assert code == 0, capsys.readouterr().err
        assert "Local validation: accepted" in out and "Dry run: nothing was uploaded" in out
        assert f"Ticket: yes, video code {ticket_hash.ticket_video_code(NONCE)}" in out
        for f in json.loads((env.bundle_dir() / "bundle.json").read_text())["files"]:
            assert f"  {f['name']}" in out  # every file that would leave is listed
        assert site.requests == [] and len(env.renders) == 1  # a re-run goes on from where the run is

        code, out = env.submit("--video", VIDEO_URL)
        assert code == 0, capsys.readouterr().err
        post = site.posts("/api/submissions")
        assert len(post) == 1 and post[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
        archive = (env.bundle_dir().parent / submit.ARCHIVE).read_bytes()
        assert post[0]["body"] == archive
        assert "Uploaded: submission sub1, queued." in out and "Status of sub1: pending_review" in out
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
        assert code == 1 and "error: no site token" in err and "next: run `bg3bench login` once" in err
        assert site.posts("/api/submissions") == []


def test_a_refusal_from_the_site_is_shown_with_a_next_step(tmp_path, capsys):
    with Site(post_status=403) as site:
        env = Env(tmp_path, site.url)
        env.submit()
        code, _ = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and "the site refused it (HTTP 403): banned" in err and "\nnext: " in err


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


def test_login_saves_the_token_unseen_and_the_site(tmp_path):
    cfg = tmp_path / "config"
    asked: list[str] = []
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: asked.append(p) or f"  {TOKEN}\n")
    out = io.StringIO()
    assert cli.main(["login", "--site", "https://bench.example/"], deps=deps, out=out) == 0
    assert "Open https://bench.example/account" in out.getvalue() and TOKEN not in out.getvalue()
    assert asked == ["site token: "]
    token_file = cfg / tickets.SITE_TOKEN
    assert token_file.read_text() == TOKEN + "\n" and stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert tickets.site_url({tickets.CONFIG_ENV: str(cfg)}) == "https://bench.example"
    assert tickets.read_token(token_file) == TOKEN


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


@pytest.mark.parametrize(
    ("site", "pasted", "why"), [(None, TOKEN, "no site URL"), ("https://b.example", "a b", "isn't a token")]
)
def test_login_refuses_without_a_site_or_with_a_bad_paste(tmp_path, capsys, site, pasted, why):
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(tmp_path / "c")}, getpass=lambda p: pasted)
    assert cli.main(["login", *(["--site", site] if site else [])], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert why in err and "\nnext: " in err and not (tmp_path / "c" / tickets.SITE_TOKEN).exists()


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
        assert code == 1 and "next: pass the video's YouTube URL" in err and site.requests == []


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
        assert "the site would too" in err and "next: a personal value" in err
        code, _ = env.submit("--video", VIDEO_URL)
        assert code == 1 and site.posts("/api/submissions") == []


@pytest.mark.parametrize(
    ("code", "hint"),
    [
        ("S01", "a personal value is in the run's files"),
        ("P01", "play the run again with an unmodified checkout"),
        ("F03", "this run's files don't hold together"),
    ],
)
def test_a_rejected_run_ends_with_the_next_step_of_its_kind_of_failure(tmp_path, capsys, monkeypatch, code, hint):
    real = submit.BenchSubmission.validate

    def failing(self, bundle_dir, *, literals, submission):
        v = real(self, bundle_dir, literals=literals, submission=submission)
        return {**v, "accepted": False, "checks": [*v["checks"], {"code": code, "ok": False, "detail": "x"}]}

    monkeypatch.setattr(submit.BenchSubmission, "validate", failing)
    with Site() as site:
        assert Env(tmp_path, site.url).submit()[0] == 1
        assert f"\nnext: {hint}" in capsys.readouterr().err


def test_a_token_without_a_site_url_says_how_to_name_the_site(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url)
        (env.config / tickets.SITE_FILE).unlink()
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and "error: no site URL" in err and "next: run `bg3bench login --site" in err
        assert site.requests == []  # no site known: not even the ticket's end was resent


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
        assert code == 0 and "Status of sub1: accepted" in out and "Run page: https://b.example/run?id=1" in out
        (env.config / tickets.SITE_TOKEN).unlink()
        gets = len(s.requests)
        code, out = env.submit()
        assert code == 0 and "Submitted already: sub1, last seen accepted." in out and len(s.requests) == gets


def test_a_status_the_site_cannot_give_says_to_try_again_later(tmp_path, capsys):
    with Site(get_status=503, get_body={"error": {"message": "busy"}}) as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and "busy" in err and "next: try again later" in err
        assert len(site.posts("/api/submissions")) == 1  # the upload went; only the status failed
