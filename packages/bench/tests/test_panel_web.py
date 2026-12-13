# pyright: basic
"""The panel's built web app (packages/bench/web/dist) served by the real bg3bench-serve, in headless chromium.

    cd packages/bench/web && npm ci && npm run build; uv run pytest -m e2e packages/bench/tests/test_panel_web.py

Every screen renders without a console error (Doctor with a fake report); New run plans a job, shows the YouTube note
and starts it with Record and Submit when done (a fake runner), and the Queue stops it; the Queue shows a matrix the
panel didn't start (a fake runner.lock process) and stops it through runtime/STOP; Results disables Validate on a
pilot run, validates a run (a fake bundler), asks for its video's YouTube link once the render is in and uploads it
to a fake site; the guided submit there shows the title, copies it, links YouTube's upload page, opens the video's
folder (a fake) and checks the link against a faked YouTube answer (ok, wrong title, no answer) before Upload; Settings saves a key through the token the server put into index.html, and the page shows it masked.
"""

import json
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

from bg3bench import guided
from bg3bench.serve import launch, panel, submit
from bg3bench.serve.server import App, serve
from bg3bench.serve.settings import Settings

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[3]
WEB = REPO / "packages" / "bench" / "web"
SOURCES = ("src", "index.html", "package.json", "package-lock.json", "vite.config.ts", "svelte.config.js")
FIX = "run `npm ci && npm run build` in packages/bench/web"


def build_problem(web: Path) -> str | None:
    """Why web/dist can't be tested (None: it is built from the current sources)."""
    built = web / "dist" / "index.html"
    if not built.is_file():
        return f"no built web app at {built.parent}: {FIX}"
    files = [p for name in SOURCES for p in ([web / name] if (web / name).is_file() else (web / name).rglob("*"))]
    newest = max((p for p in files if p.is_file()), key=lambda p: p.stat().st_mtime, default=None)
    if newest is not None and newest.stat().st_mtime > built.stat().st_mtime:
        return f"the built web app is older than {newest.relative_to(web)}: {FIX}"
    return None


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    if why := build_problem(WEB):
        pytest.fail(why)
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


SHA = "ab" * 32


class FakeRunner:
    def __init__(self) -> None:
        self.st: dict | None = None

    def start(self, name, matrix_file, log, *, record):
        self.record = record
        self.st = {"name": name, "running": True, "stopping": False, "log": str(log)}

    def stop(self):
        assert self.st is not None
        self.st["stopping"] = True

    def state(self):
        return self.st

    def escalate(self):
        return False


def write_archive(b: Path) -> None:
    (b.parent / "bundle.tar.gz").write_bytes(b"tgz:" + (b / "bundle.json").read_bytes())


class FakeBundler:
    def pack(self, run_dir, out_dir, *, attempt, unsubmitted_valid, literals):
        b = out_dir / "bundle"
        b.mkdir(parents=True)
        (b / "result.json").write_text('{"valid": true}')
        (b / "bundle.json").write_text(json.dumps({"files": [{"name": "result.json"}], "run_id": "s1-r001"}))
        write_archive(b)
        return SHA, b

    def validate(self, bundle_dir, *, literals, submission):
        return {"accepted": True, "flags": [], "checks": [{"code": "E01", "ok": None, "detail": "no lookup"}]}

    def add_render(self, render_dir, out_dir, *, literals):
        b = out_dir / "bundle"
        (b / "render.json").write_text("{}")
        files = [{"name": "result.json"}, {"name": "render.json"}]
        (b / "bundle.json").write_text(json.dumps({"files": files, "run_id": "s1-r001"}))
        write_archive(b)
        return "ef" * 32, b

    def add_video(self, render_dir, out_dir, *, youtube):
        youtube_id = youtube.rsplit("/", 1)[-1]  # a youtu.be URL here
        b = out_dir / "bundle"
        env = json.loads((b / "bundle.json").read_text())
        (b / "bundle.json").write_text(json.dumps({**env, "video": {"youtube_id": youtube_id}}))
        write_archive(b)
        return "0a" * 32, b


class FakeSite:
    def __init__(self) -> None:
        self.posts: list[bytes] = []

    def post_submission(self, token, archive):
        self.posts.append(archive)
        return 202, {"id": "sub1", "status": "queued", "flags": []}

    def get_submission(self, token, submission_id):
        return 200, {"status": "accepted", "flags": []}


DOCTOR = {
    "ready": False, "fails": 1, "warns": 0,
    "checks": [
        {"name": "ffmpeg", "status": "PASS", "detail": "/usr/bin/ffmpeg with libx264", "fix": ""},
        {"name": "shim", "status": "FAIL", "detail": "no input shim", "fix": "native/bg3sdl/build.sh"},
    ],
}  # fmt: skip


@pytest.fixture
def app(tmp_path: Path) -> Iterator[App]:
    repo = tmp_path / "repo"
    (repo / "profiles").mkdir(parents=True)
    for name in ("deepseek-flash", "sonnet-5.5-claude-code"):
        shutil.copy(REPO / "profiles" / f"{name}.toml", repo / "profiles")
    (repo / "runtime").mkdir()
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    a = App(
        token="e2e-token",
        repo=repo,
        runtime=repo / "runtime",
        settings=Settings(repo / ".env", tmp_path / "config", lambda: a.key_names(), ignored=lambda _: True),
        saves=panel.StorySaves(tmp_path / "Story"),
        checks=lambda: [("PASS", "ffmpeg", "/usr/bin/ffmpeg")],
        web_dir=WEB / "dist",
        site="https://bench.example",
        runner=FakeRunner(),
        bundler=FakeBundler(),
        site_client=lambda base: site,
        now=lambda: 0.0,
        proc=lambda pid: a.procs.get(pid),  # type: ignore[attr-defined]
        doctor=lambda: DOCTOR,
    )
    a.procs = {}  # type: ignore[attr-defined] - pid -> (argv, cwd) of the fake /proc
    site = FakeSite()
    a.fake_site = site  # type: ignore[attr-defined]
    srv = serve(a, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield a
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def page(browser: Browser) -> Iterator[tuple[Page, list[str]]]:
    ctx = browser.new_context()
    pg = ctx.new_page()
    errors: list[str] = []
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg, errors
    ctx.close()


@pytest.mark.parametrize(
    ("screen", "text"),
    [
        ("preflight", "READY"),
        ("doctor", "Fix: native/bg3sdl/build.sh"),
        ("saves", "act1_get_item"),
        ("queue", "No matrix has run"),
        ("results", "No finished run"),
        ("settings", "DEEPSEEK_API_KEY"),
        ("about", "Not affiliated"),
    ],
)
def test_screens_render(app, page, screen, text):
    pg, errors = page
    pg.goto(f"http://127.0.0.1:{app.port}/#/{screen}")
    pg.get_by_text(text).first.wait_for(timeout=15000)
    assert errors == []


def test_new_run_plans_and_warns_about_youtube(app, page):
    pg, errors = page
    (app.repo / ".env").write_text("DEEPSEEK_API_KEY=fake-value-0123456789abcdef\n")
    pg.goto(f"http://127.0.0.1:{app.port}/#/new")
    pg.locator("label:has-text('deepseek-flash') input").check()
    assert pg.locator("label:has-text('sonnet-5.5-claude-code') input").is_disabled()
    pg.locator("label:has-text('act1_get_item') input").first.check()
    pg.locator("label:has-text('Max cost') input").fill("2")
    pg.get_by_role("button", name="Plan").click()
    plan = pg.locator("section[aria-label=Plan]")
    plan.wait_for(timeout=15000)
    assert "deepseek-flash~act1_get_item~rules~r1" in plan.inner_text()
    assert "15 minutes" in pg.get_by_role("alert").inner_text()
    record, submit = (
        pg.locator("label:has-text('Record the game window') input"),
        pg.locator("label:has-text('Submit when done') input"),
    )
    record.uncheck()
    assert submit.is_disabled()
    record.check()
    submit.check()
    pg.get_by_role("button", name="Start").click()
    name = launch.matrix_name(0.0)  # local time, as the panel names it
    pg.get_by_text(f"Started {name}").wait_for(timeout=15000)
    assert (app.runtime / "panel" / f"{name}.toml").is_file() and app.runner.record is True
    assert json.loads((app.runtime / "panel" / f"{name}.json").read_text())["submit_when_done"] is True
    pg.goto(f"http://127.0.0.1:{app.port}/#/queue")
    pg.get_by_text(f"Started here: {name}").wait_for(timeout=15000)
    pg.get_by_text("Record on · Submit when done on").wait_for(timeout=15000)
    pg.on("dialog", lambda d: d.accept())
    pg.get_by_role("button", name="Stop").click()
    pg.get_by_text("stopping: the run playing now ends").wait_for(timeout=15000)
    assert errors == []


def test_results_validate_and_upload(app, page):
    pg, errors = page
    run = app.runtime / "sessions" / "s1"
    run.mkdir(parents=True)
    man = {"run_id": "s1-r001", "created": 1792953630.85, "scenario": {"name": "act1_get_item"}}  # epoch seconds
    (run / "manifest.json").write_text(json.dumps(man))
    (run / "result.json").write_text(json.dumps({"run_id": "s1-r001", "valid": True, "passed": True}))
    pilot = app.runtime / "sessions" / "p1"
    pilot.mkdir()
    (pilot / "manifest.json").write_text(json.dumps({**man, "run_id": "p1-r001", "created": 1792953000.0}))
    (pilot / "result.json").write_text(json.dumps({"run_id": "p1-r001", "valid": True, "pilot": ["reads CLAUDE.md"]}))
    app.settings.set_site_token("bgb_" + "0" * 40)
    pg.goto(f"http://127.0.0.1:{app.port}/#/results")
    pg.get_by_text("a pilot run can't be submitted: reads CLAUDE.md").wait_for(timeout=15000)
    validate = pg.get_by_role("button", name="Validate")
    assert [b.is_disabled() for b in validate.all()] == [False, True]  # s1, then the older pilot p1
    validate.first.click()
    box = pg.locator("section[aria-label=Submit]")
    box.get_by_text("by the local validator").wait_for(timeout=15000)
    assert "result.json" in box.locator("table").inner_text()
    upload = box.get_by_role("button", name="Upload")
    assert upload.is_disabled()
    box.get_by_text("render the evidence video first").wait_for(timeout=15000)
    assert box.locator("input[type=url]").count() == 0  # no link to paste before the render
    # the render ended and the panel's ticker put it into the bundle (App.finish_render -> submit.add_render)
    bdir = Path(submit.state(app.submissions(), "s1")["prepared"]["bundle_dir"])
    render = bdir.parent / "render-1"
    render.mkdir()
    (render / "evidence.mp4").write_bytes(b"mp4")
    submit.add_render(app.submissions(), "s1", app.bundler, bundle_dir=bdir, render_dir=render, literals=[], now=1.0)
    box.get_by_text("ef" * 6).wait_for(timeout=15000)  # the page polls: the new bundle hash
    box.get_by_text(f"{render}/evidence.mp4").wait_for(timeout=15000)  # upload it to YouTube, with the run id
    assert "s1-r001" in box.locator("p.note").inner_text()
    box.get_by_text("add the YouTube link of the evidence video first").wait_for(timeout=15000)
    assert upload.is_disabled()
    add = box.get_by_role("button", name="Add video")
    assert add.is_disabled()
    box.locator("input[type=url]").fill("https://youtu.be/dQw4w9WgXcQ")
    add.click()
    box.get_by_text("is in bundle.json").wait_for(timeout=15000)
    box.get_by_text("0a" * 6).wait_for(timeout=15000)
    upload.click()
    box.get_by_text("Refresh status").wait_for(timeout=15000)
    (posted,) = app.fake_site.posts
    assert posted.startswith(b"tgz:") and b"dQw4w9WgXcQ" in posted  # the archive, with bundle.json's video
    box.get_by_role("button", name="Refresh status").click()
    box.get_by_text("accepted").wait_for(timeout=15000)
    assert errors == []


CLIPBOARD = "window.__copied = []; navigator.clipboard.writeText = async (t) => { window.__copied.push(t); };"


def title(t: str) -> tuple[int, bytes]:
    return 200, json.dumps({"title": t}).encode()


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        ([title("BG3 Bench s1-r001 (act1)")], "YouTube: the video is there, can be embedded"),
        ([title("my run"), title("my run, renamed")], "Nothing was sent: with this video the site holds the run"),
        ([OSError("offline")], "The video link could not be checked here (no answer from YouTube: offline)"),
    ],
    ids=["ok", "wrong-title", "no-answer"],
)
def test_results_guided_submit_checks_the_link(app, page, answers, said):
    pg, errors = page
    asked: list[str] = []

    def youtube(url, timeout):  # the answers in order, then the last one again
        asked.append(url)
        ans = answers[min(len(asked), len(answers)) - 1]
        if isinstance(ans, Exception):
            raise ans
        return ans

    opened: list[Path] = []
    app.youtube, app.open_folder = youtube, opened.append
    run = app.runtime / "sessions" / "s1"
    run.mkdir(parents=True)
    man = {"run_id": "s1-r001", "created": 1792953630.85, "scenario": {"name": "act1_get_item"}}
    (run / "manifest.json").write_text(json.dumps(man))
    (run / "result.json").write_text(json.dumps({"run_id": "s1-r001", "valid": True, "passed": True}))
    app.settings.set_site_token("bgb_" + "0" * 40)
    pg.add_init_script(CLIPBOARD)  # no real clipboard: the page's writeText records the text
    pg.goto(f"http://127.0.0.1:{app.port}/#/results")
    pg.get_by_role("button", name="Validate").first.click()
    box = pg.locator("section[aria-label=Submit]")
    box.get_by_text("by the local validator").wait_for(timeout=15000)
    bdir = Path(submit.state(app.submissions(), "s1")["prepared"]["bundle_dir"])
    render = bdir.parent / "render-1"
    render.mkdir()
    (render / "evidence.mp4").write_bytes(b"mp4")
    submit.add_render(app.submissions(), "s1", app.bundler, bundle_dir=bdir, render_dir=render, literals=[], now=1.0)
    box.get_by_text("BG3 Bench s1-r001", exact=True).wait_for(timeout=15000)  # the title to upload it with
    box.get_by_text("Description: BG3 Bench run s1-r001:").wait_for(timeout=15000)
    box.get_by_role("button", name="Copy title").click()
    box.get_by_text("copied: paste it as the video's title").wait_for(timeout=15000)
    assert pg.evaluate("window.__copied") == ["BG3 Bench s1-r001"]
    link = box.get_by_role("link", name="Open YouTube upload page")
    assert link.get_attribute("href") == guided.UPLOAD_PAGE and link.get_attribute("target") == "_blank"
    box.get_by_role("button", name="Open video folder").click()
    box.get_by_text(f"opened {render}").wait_for(timeout=15000)
    assert opened == [render]
    box.locator("input[type=url]").fill("https://youtu.be/dQw4w9WgXcQ")
    box.get_by_role("button", name="Add video").click()
    check = box.locator("[aria-label='Video check']")
    check.get_by_text(said).wait_for(timeout=15000)
    oembed = "https://www.youtube.com/oembed?format=json&url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DdQw4w9WgXcQ"
    assert asked == [oembed]
    upload = box.get_by_role("button", name="Upload")
    if len(answers) == 2:  # wrong title: Upload waits for a fix or Send anyway
        check.get_by_text("it doesn't contain the run id s1-r001. Next: in YouTube Studio").wait_for(timeout=15000)
        box.get_by_text("the video link fails the check: fix it, or tick Send anyway").wait_for(timeout=15000)
        assert upload.is_disabled() and app.fake_site.posts == []
        box.get_by_role("button", name="Check link").click()  # asks YouTube again: renamed, still without the id
        check.get_by_text("'my run, renamed'").wait_for(timeout=15000)
        assert upload.is_disabled()
        check.get_by_label("Send anyway").check()
    upload.click()
    box.get_by_text("Refresh status").wait_for(timeout=15000)
    (posted,) = app.fake_site.posts
    assert b"dQw4w9WgXcQ" in posted
    assert asked == [oembed] * (len(answers) + 1)  # Upload checked it once more before it sent
    if len(answers) == 2:
        box.get_by_text(
            "--send-anyway: sending it although the video's title on YouTube is 'my run, renamed'"
        ).wait_for(timeout=15000)
    assert errors == []


def test_settings_saves_a_key_with_the_served_token(app, page):
    pg, errors = page
    pg.goto(f"http://127.0.0.1:{app.port}/#/settings")
    row = pg.locator("label:has-text('DEEPSEEK_API_KEY')")
    row.locator("input").fill("fake-value-0123456789abcdef-LAST")
    row.get_by_role("button", name="Save").click()
    pg.get_by_text("…LAST").wait_for(timeout=15000)
    assert (app.repo / ".env").read_text() == "DEEPSEEK_API_KEY=fake-value-0123456789abcdef-LAST\n"
    assert "fake-value" not in pg.content()
    assert errors == []


def test_queue_finds_and_stops_a_matrix_it_didnt_start(app, page):
    pg, errors = page
    rt = app.runtime
    (rt / "night2.toml").write_text('name = "night2"\n')
    (rt / "runner.lock").write_text("31")
    app.procs[31] = (["python", "runner/play.py", "bench", "run", "--matrix", "runtime/night2.toml"], app.repo)
    pg.goto(f"http://127.0.0.1:{app.port}/#/queue")
    pg.get_by_text("Running: night2").wait_for(timeout=15000)
    pg.on("dialog", lambda d: d.accept())
    pg.get_by_role("button", name="Stop").click()
    pg.get_by_text("stopping: the run playing now ends").wait_for(timeout=15000)
    assert (rt / "STOP").is_file()
    assert errors == []
