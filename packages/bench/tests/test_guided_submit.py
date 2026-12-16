# pyright: basic
"""The guided `bg3bench submit` (bg3bench.guided) and the video link's check on YouTube before the upload
(bg3bench.youtube_check): fake browser, folder, clipboard, prompt and oEmbed answers; nothing leaves the machine."""

from __future__ import annotations

import io
import json
import shlex
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from test_cli import VIDEO_URL, Env, Site, runs_path  # pyright: ignore[reportMissingImports]
from test_community_arena_paths import URL1, URL2, deps_for, pairing_dir, submit  # pyright: ignore[reportMissingImports]

from bg3bench import guided, youtube_check
from bg3bench.serve import submit as serve_submit
from bg3bench.submission import arena_pack

VIDEO_ID = "dQw4w9WgXcQ"  # test_cli.VIDEO_URL's
REAL_HTTP_GET = youtube_check.http_get  # conftest swaps it out for every test


class YouTube:
    """oEmbed's answer, by video id: (status, body) or an exception; records each URL asked for."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.asked.append((url, timeout))
        a: Any = self.answer(url.rsplit("%3D", 1)[1]) if callable(self.answer) else self.answer
        if isinstance(a, BaseException):
            raise a
        return a


def titled(title: str) -> tuple[int, bytes]:
    return 200, json.dumps({"title": title, "author_name": "me", "type": "video"}).encode()


class Helpers:
    """The guide's browser, folder, clipboard and prompt, recorded; `fail` names the helpers that raise."""

    def __init__(self, answers=(), clipboard: str | None = "xclip", fail=()):
        self.answers, self.clipboard, self.fail = list(answers), clipboard, set(fail)
        self.pages, self.folders, self.copied, self.prompts = [], [], [], []

    def guide(self, tty: bool = True) -> guided.Guide:
        return guided.Guide(isatty=lambda: tty, ask=self.ask, open_page=self.page, open_folder=self.folder,
                            copy=self.copy)  # fmt: skip

    def _maybe_fail(self, what):
        if what in self.fail:
            raise OSError(f"{what} broke")

    def page(self, url):
        self.pages.append(url)
        self._maybe_fail("page")

    def folder(self, p):
        self.folders.append(p)
        self._maybe_fail("folder")

    def copy(self, text):
        self.copied.append(text)
        self._maybe_fail("copy")
        return self.clipboard

    def ask(self, prompt, out):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""


def run_id(env: Env) -> str:
    return json.loads((env.run_dir / "manifest.json").read_text())["run_id"]


def bench(tmp_path, site, youtube=None, helpers: Helpers | None = None, tty=True) -> Env:
    env = Env(tmp_path, site.url)
    env.deps.youtube = youtube or YouTube(lambda vid: titled(f"BG3 Bench {run_id(env)}"))
    env.deps.guide = (helpers or Helpers()).guide(tty)
    return env


# ------------------------------------------------------------------------------------------------ guided, bench


def test_in_a_terminal_submit_opens_the_upload_page_and_folder_copies_the_title_and_asks_for_the_url(tmp_path, capsys):
    with Site() as site:
        h = Helpers(answers=[f"  {VIDEO_URL}\n"])
        env = bench(tmp_path, site, helpers=h)
        code, out = env.submit()
        assert code == 0, capsys.readouterr().err
        mp4 = Path(serve_submit.state(env.run_dir.parent.parent / "submissions", env.run_dir.name)["prepared"]["render"]["dir"]) / "evidence.mp4"  # fmt: skip
        assert f"Evidence video: {mp4}" in out and f"title:       BG3 Bench {run_id(env)}" in out  # today's text first
        assert (
            h.pages == [guided.UPLOAD_PAGE] and h.folders == [mp4.parent] and h.copied == [f"BG3 Bench {run_id(env)}"]
        )
        assert (
            "Opened YouTube's upload page in the browser." in out and "Opening the folder holding evidence.mp4." in out
        )
        assert "The title is on the clipboard (xclip): paste it as the video's title." in out
        assert len(h.prompts) == 1 and "Enter alone stops here; come back with --video" in h.prompts[0]
        # then exactly as --video: the link checked, validated, uploaded
        assert f"YouTube: the video is there, can be embedded, and its title holds {run_id(env)}." in out
        assert len(site.posts("/api/submissions")) == 1 and "Uploaded: submission sub1." in out


def test_enter_alone_stops_after_todays_text_and_sends_nothing(tmp_path, capsys):
    with Site() as site:
        yt = YouTube(AssertionError("not asked"))
        h = Helpers(answers=["\n"])
        env = bench(tmp_path, site, youtube=yt, helpers=h)
        code, out = env.submit()
        assert code == 0 and len(h.prompts) == 1
        assert out.rstrip().endswith("The title is on the clipboard (xclip): paste it as the video's title.")
        assert f"Then: bg3bench submit {env.run_dir} --video <its YouTube URL>" in out
        assert [r["path"] for r in site.requests] == [runs_path(env)[0]] and yt.asked == []  # the run number only


@pytest.mark.parametrize("why", ["no terminal", "--no-open", "--dry-run"])
def test_no_terminal_no_open_or_dry_run_print_todays_text_and_never_ask(tmp_path, capsys, why):
    with Site() as site:
        quiet = Helpers()
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        env = bench(tmp_path / "a", site, helpers=quiet, tty=why != "no terminal")
        code, out = env.submit(*([why] if why.startswith("--") else []))
        assert code == 0
        assert quiet.pages == quiet.folders == quiet.copied == quiet.prompts == []
        # today's text, byte for byte: the same run with the guide never there
        ref = bench(tmp_path / "b", site, tty=False)
        _, ref_out = ref.submit(*(["--dry-run"] if why == "--dry-run" else []))
        assert out.replace(str(tmp_path / "a"), "T") == ref_out.replace(str(tmp_path / "b"), "T")
        assert out.rstrip().endswith(f"Then: bg3bench submit {env.run_dir} --video <its YouTube URL>")


def test_a_helper_that_fails_is_one_line_and_the_submit_goes_on(tmp_path, capsys):
    with Site() as site:
        h = Helpers(answers=[VIDEO_URL], fail={"page", "folder", "copy"})
        env = bench(tmp_path, site, helpers=h)
        code, out = env.submit()
        assert code == 0, capsys.readouterr().err
        assert f"Couldn't open the browser (page broke): go to {guided.UPLOAD_PAGE}." in out
        assert "Couldn't open the folder (folder broke): the video is " in out
        assert "Couldn't put the title on the clipboard (copy broke): type the title above exactly." in out
        assert len(site.posts("/api/submissions")) == 1


def test_no_clipboard_tool_says_so_and_the_title_stays_printed(tmp_path, capsys):
    with Site() as site:
        h = Helpers(answers=[""], clipboard=None)
        env = bench(tmp_path, site, helpers=h)
        code, out = env.submit()
        assert code == 0
        assert "No clipboard tool found (wl-copy, xclip, xsel, clip.exe): type the title above exactly." in out


def test_copy_text_uses_the_first_tool_on_path_and_none_without_one(monkeypatch):
    ran = []
    monkeypatch.setattr(guided.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(guided.subprocess, "run", lambda argv, **k: ran.append((argv, k["input"], k.get("timeout"))))
    monkeypatch.setattr(guided.shutil, "which", lambda name: "/usr/bin/xsel" if name == "xsel" else None)
    assert guided.copy_text("BG3 Bench r1") == "xsel"
    assert ran == [(["xsel", "--clipboard", "--input"], b"BG3 Bench r1", guided.COPY_TIMEOUT_S)]  # a hung tool: 5 s
    monkeypatch.setattr(guided.shutil, "which", lambda name: None)
    assert guided.copy_text("x") is None


@pytest.mark.parametrize("platform", ["linux", "freebsd14"])
def test_without_a_display_no_browser_or_file_manager_is_started_and_the_url_is_printed(
    tmp_path, monkeypatch, platform
):
    """SSH or a headless box: webbrowser would run lynx/w3m/$BROWSER in this terminal and wait for it to quit."""
    opened, started = [], []
    monkeypatch.setattr(guided.sys, "platform", platform)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(guided.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setattr(guided.subprocess, "Popen", lambda argv, **k: started.append(argv))
    h = Helpers(answers=[""])
    guide = guided.Guide(isatty=lambda: True, ask=h.ask, copy=h.copy)  # the real open_page and open_folder
    out = io.StringIO()
    assert guide.url(out, tmp_path / "evidence.mp4", "BG3 Bench r1", "URL: ") is None
    assert opened == started == []
    assert f"Couldn't open the browser (no display): go to {guided.UPLOAD_PAGE}." in out.getvalue()
    assert f"Couldn't open the folder (no display): the video is {tmp_path / 'evidence.mp4'}." in out.getvalue()
    for var in ("DISPLAY", "WAYLAND_DISPLAY"):
        with monkeypatch.context() as m:
            m.setenv(var, ":1" if var == "DISPLAY" else "wayland-0")
            guided.open_page(guided.UPLOAD_PAGE)
            guided.open_folder(tmp_path)
    assert opened == [guided.UPLOAD_PAGE] * 2 and started == [["xdg-open", str(tmp_path)]] * 2


# ---------------------------------------------------------------------------------------------- the link, bench


def test_the_check_asks_youtube_only_for_the_video_link(tmp_path, capsys):
    with Site() as site:
        env = bench(tmp_path, site, tty=False)
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", VIDEO_URL)
        assert code == 0, capsys.readouterr().err
        link = f"https://www.youtube.com/watch?v={VIDEO_ID}"
        assert env.deps.youtube.asked == [(youtube_check.OEMBED + quote(link, safe=""), youtube_check.TIMEOUT_S)]
        assert youtube_check.OEMBED.startswith("https://www.youtube.com/oembed?")


FAILS = {
    "missing": ((404, b""), "YouTube finds no public or unlisted video https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "check the link, and in YouTube Studio set the video's visibility to Unlisted or Public"),
    "not embeddable": ((401, b""), "can't be embedded (it is private, or embedding is off)",
                       "set the video's visibility to Unlisted or Public and tick Allow embedding"),
    "title without the id": (titled("my run"), "the video's title on YouTube is 'my run': it doesn't contain the run id",
                             "in YouTube Studio, change the video's title to exactly: BG3 Bench "),
}  # fmt: skip


@pytest.mark.parametrize("case", sorted(FAILS))
def test_a_link_the_site_wouldnt_take_stops_the_upload_with_what_to_change(tmp_path, capsys, case):
    answer, problem, fix = FAILS[case]
    with Site() as site:
        env = bench(tmp_path, site, youtube=YouTube(answer), tty=False)
        assert env.submit()[0] == 0
        code, out = env.submit("--video", VIDEO_URL)
        err = capsys.readouterr().err
        assert code == 1 and site.posts("/api/submissions") == []
        assert (
            err.startswith("error: ")
            and problem in err
            and fix in err.split("next: ", 1)[1]
            and err.rstrip().endswith(", then run the same command again")
        )
        assert (
            "Nothing was sent: with this video the site holds the run for review or rejects it, depending on the"
            " account." in out
        )
        assert "files leave this machine" not in out  # the listing says what would leave, not what leaves
        code, out = env.submit("--video", VIDEO_URL, "--dry-run")
        assert code == 1 and site.posts("/api/submissions") == []


def test_send_anyway_uploads_a_failed_link_and_says_what_the_site_will_do(tmp_path, capsys):
    with Site() as site:
        env = bench(tmp_path, site, youtube=YouTube((403, b"")), tty=False)
        assert env.submit()[0] == 0
        code, out = env.submit("--video", VIDEO_URL, "--send-anyway")
        assert code == 0, capsys.readouterr().err
        assert len(site.posts("/api/submissions")) == 1
        assert (
            "--send-anyway: sending it although YouTube says the video https://www.youtube.com/watch?v=dQw4w9WgXcQ"
            " can't be embedded (it is private, or embedding is off); the site holds the run for review or rejects it,"
            " depending on the account." in out
        )


UNCHECKED = {
    "unreachable": (OSError("timed out"), "no answer from YouTube: timed out"),
    "garbage": ((200, b"<html>"), "YouTube's answer isn't the video's oEmbed data"),
    "no title": ((200, b'{"type": "video"}'), "YouTube's answer isn't the video's oEmbed data"),
    "another status": ((500, b""), "YouTube answered HTTP 500"),
    "a redirect": ((302, b""), "YouTube answered HTTP 302"),
}


@pytest.mark.parametrize("case", sorted(UNCHECKED))
def test_a_check_that_cannot_run_is_one_line_and_the_upload_goes_on(tmp_path, capsys, case):
    answer, why = UNCHECKED[case]
    with Site() as site:
        env = bench(tmp_path, site, youtube=YouTube(answer), tty=False)
        assert env.submit()[0] == 0
        code, out = env.submit("--video", VIDEO_URL)
        assert code == 0, capsys.readouterr().err
        assert f"The video link could not be checked here ({why}): going on, the site checks it." in out
        assert len(site.posts("/api/submissions")) == 1


@pytest.mark.parametrize("url", [VIDEO_URL, f"https://www.youtube.com/watch?v={VIDEO_ID}&t=5s"])
def test_a_pasted_link_that_fails_stops_too_and_says_to_come_back_with_it(tmp_path, capsys, url):
    with Site() as site:
        env = bench(tmp_path, site, youtube=YouTube(titled("other")), helpers=Helpers(answers=[url]))
        code, _ = env.submit()
        err = capsys.readouterr().err
        assert code == 1 and site.posts("/api/submissions") == []
        assert "it doesn't contain the run id" in err  # not the guide again (a second upload tab): the URL is known
        again = err.rstrip().rsplit(", then run it again with ", 1)[1]
        assert again == f"--video {shlex.quote(url)}" and shlex.split(again) == ["--video", url]  # review N1: & quoted


def test_a_title_one_character_short_of_the_run_id_stops_the_upload(tmp_path, capsys):
    with Site() as site:
        env = bench(tmp_path, site, tty=False)
        env.deps.youtube = YouTube(lambda vid: titled(f"BG3 Bench {run_id(env)[:-1]}"))
        assert env.submit()[0] == 0
        code, _ = env.submit("--video", VIDEO_URL)
        assert code == 1 and site.posts("/api/submissions") == []
        assert "it doesn't contain the run id" in capsys.readouterr().err


def test_the_real_http_get_does_not_follow_a_redirect():
    """A local server answers 302 to elsewhere on itself: http_get returns the 302 and never asks the Location."""
    paths = []

    class Redirecting(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(302 if self.path == "/oembed" else 200)
            self.send_header("Location", "/followed")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert REAL_HTTP_GET(f"http://127.0.0.1:{server.server_port}/oembed", 5.0) == (302, b"")
    finally:
        server.shutdown()
        server.server_close()
    assert paths == ["/oembed"]


# --------------------------------------------------------------------------------------------------------- arena


def title_of(sessions: Path, name: str) -> str:
    prepared = serve_submit.state(sessions.parent / "submissions", name)["prepared"]
    env = json.loads((Path(prepared["bundle_dir"]) / "bundle.json").read_text())
    return arena_pack.video_text(env)[0]


MATCH_OF = {"abcdefghijk": "p~m1", "bbcdefghijk": "p~m2"}  # URL1's and URL2's video ids


def own_titles(sessions: Path) -> YouTube:
    """YouTube holding each match's video under the title bg3bench printed for it (read when asked: after the render)."""
    return YouTube(lambda vid: titled(title_of(sessions, MATCH_OF[vid])))


def arena_deps(tmp_path, youtube, helpers: Helpers | None = None, tty=False):
    sites, deps = deps_for(tmp_path)
    deps.youtube, deps.guide = youtube, (helpers or Helpers()).guide(tty)
    return sites, deps


def test_a_pairing_in_a_terminal_asks_one_url_per_match_in_order_and_uploads_both(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    h = Helpers(answers=["https://youtu.be/abcdefghijk", "https://youtu.be/bbcdefghijk"])
    sites, deps = arena_deps(tmp_path, own_titles(sessions), h, tty=True)
    rc, out = submit(tmp_path, deps, sessions / "p")
    assert rc == 0, capsys.readouterr().err
    assert [p.split(":")[0] for p in h.prompts] == ["p~m1", "p~m2"] and "match 1's" in h.prompts[0]
    assert h.pages == [guided.UPLOAD_PAGE]  # once per command
    assert h.copied == [title_of(sessions, "p~m1"), title_of(sessions, "p~m2")]
    assert sorted(len(s.posts) for s in sites.values()) == [1, 1]
    assert "p~m1: uploaded" in out and "p~m2: uploaded" in out
    assert "p~m1: YouTube: the video is there, can be embedded, and its title holds " in out


def test_enter_alone_on_match_1_leaves_match_2_unasked_and_sends_nothing(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    h = Helpers(answers=["\n", "https://youtu.be/bbcdefghijk"])
    sites, deps = arena_deps(tmp_path, own_titles(sessions), h, tty=True)
    rc, out = submit(tmp_path, deps, sessions / "p")
    assert rc == 0, capsys.readouterr().err
    assert [p.split(":")[0] for p in h.prompts] == ["p~m1"] and h.copied == [title_of(sessions, "p~m1")]
    assert "Then pass --video m2=<its YouTube URL>" in out  # match 2 waits for --video, as without a terminal
    assert not any(s.posts for s in sites.values())


def test_a_pasted_match_1_link_that_fails_names_both_matches_links_for_the_next_run(tmp_path, capsys):
    """review-180-183 N2: both links are asked before either is checked, so the next step can name both: a re-run with
    --video isn't guided, and naming only m1= left match 2 for a third run. A shell-breaking link is quoted (N1)."""
    sessions = pairing_dir(tmp_path)
    m1 = "https://www.youtube.com/watch?v=abcdefghijk&t=5s"
    h = Helpers(answers=[m1, "https://youtu.be/bbcdefghijk"])
    sites, deps = arena_deps(tmp_path, YouTube(titled("wrong")), h, tty=True)
    rc, _ = submit(tmp_path, deps, sessions / "p")
    err = capsys.readouterr().err
    assert rc == 1 and not any(s.posts for s in sites.values())
    assert [p.split(":")[0] for p in h.prompts] == ["p~m1", "p~m2"]
    again = "run it again with --video 'm1=https://www.youtube.com/watch?v=abcdefghijk&t=5s' --video m2=https://youtu.be/bbcdefghijk"
    assert err.rstrip().endswith(f", then {again}")
    assert shlex.split(again)[-4:] == ["--video", f"m1={m1}", "--video", "m2=https://youtu.be/bbcdefghijk"]


def test_a_pasted_match_2_link_that_fails_after_match_1_was_sent_names_match_2_s_link_only(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    h = Helpers(answers=["https://youtu.be/abcdefghijk", "https://youtu.be/bbcdefghijk"])
    own = own_titles(sessions)
    yt = YouTube(lambda vid: own.answer(vid) if vid == "abcdefghijk" else titled("wrong"))
    sites, deps = arena_deps(tmp_path, yt, h, tty=True)
    rc, out = submit(tmp_path, deps, sessions / "p")
    err = capsys.readouterr().err
    assert rc == 1 and "p~m1: uploaded" in out and sorted(len(s.posts) for s in sites.values()) == [1]
    assert err.startswith("error: p~m2: ")
    assert err.rstrip().endswith(", then run it again with --video m2=https://youtu.be/bbcdefghijk")


def test_a_pairing_with_two_video_flags_checks_each_link(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    yt = own_titles(sessions)
    sites, deps = arena_deps(tmp_path, yt)
    assert submit(tmp_path, deps, sessions / "p")[0] == 0
    rc, _ = submit(tmp_path, deps, sessions / "p", "--video", URL1, "--video", URL2)
    assert rc == 0, capsys.readouterr().err
    assert len(yt.asked) == 2 and sorted(len(s.posts) for s in sites.values()) == [1, 1]


ARENA_FAILS = {
    "missing": ((404, b""), "YouTube finds no public or unlisted video"),
    "not embeddable": ((403, b""), "can't be embedded"),
    "title without the code": (titled("BG3 Bench r1"), "it doesn't contain the ticket's video code"),
}


@pytest.mark.parametrize("case", sorted(ARENA_FAILS))
def test_an_arena_link_the_site_would_reject_stops_before_the_upload(tmp_path, capsys, case):
    answer, problem = ARENA_FAILS[case]
    sessions = pairing_dir(tmp_path, played=(1,))
    sites, deps = arena_deps(tmp_path, YouTube(answer))
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    rc, out = submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")
    err = capsys.readouterr().err
    assert rc == 1 and not any(s.posts for s in sites.values())
    assert (
        err.startswith("error: p~m1: ")
        and problem in err
        and err.rstrip().endswith(", then run the same command again")
    )
    assert "p~m1: Nothing was sent: with this video the site rejects the match." in out
    if case == "title without the code":
        assert f"change the video's title to exactly: {title_of(sessions, 'p~m1')}" in err


def test_an_arena_link_with_send_anyway_uploads_and_says_the_site_rejects_it(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))
    sites, deps = arena_deps(tmp_path, YouTube(titled("wrong")))
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    rc, out = submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk", "--send-anyway")
    assert rc == 0, capsys.readouterr().err
    assert sum(len(s.posts) for s in sites.values()) == 1
    assert "; the site rejects the match." in out and "p~m1: --send-anyway: sending it although" in out


@pytest.mark.parametrize("case", sorted(UNCHECKED))
def test_an_arena_check_that_cannot_run_uploads(tmp_path, capsys, case):
    answer, why = UNCHECKED[case]
    sessions = pairing_dir(tmp_path, played=(1,))
    sites, deps = arena_deps(tmp_path, YouTube(answer))
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    rc, out = submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")
    assert rc == 0, capsys.readouterr().err
    assert f"p~m1: The video link could not be checked here ({why})" in out
    assert sum(len(s.posts) for s in sites.values()) == 1


def test_an_arena_link_that_passes_uploads(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))
    sites, deps = arena_deps(tmp_path, own_titles(sessions))
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    rc, _ = submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")
    assert rc == 0, capsys.readouterr().err
    assert sum(len(s.posts) for s in sites.values()) == 1


def test_the_test_tools_switch_asks_youtube_nothing_and_the_upload_goes_on(tmp_path, capsys):
    """BG3BENCH_SKIP_OEMBED=1 (run_local.py's stand-in video against a local site, as the site's SKIP_OEMBED)."""
    with Site() as site:
        yt = YouTube(AssertionError("not asked"))
        (tmp_path / "bench").mkdir()
        env = bench(tmp_path / "bench", site, youtube=yt, tty=False)
        env.deps.environ = {**env.deps.environ, youtube_check.SKIP_ENV: "1"}
        assert env.submit()[0] == 0
        code, out = env.submit("--video", VIDEO_URL)
        assert code == 0, capsys.readouterr().err
        assert "could not be checked here (BG3BENCH_SKIP_OEMBED=1: YouTube wasn't asked)" in out
        assert yt.asked == [] and len(site.posts("/api/submissions")) == 1
    sessions = pairing_dir(tmp_path / "arena", played=(1,))
    sites, deps = arena_deps(tmp_path / "arena", yt)
    deps.environ = {**deps.environ, youtube_check.SKIP_ENV: "1"}
    assert submit(tmp_path / "arena", deps, sessions / "p~m1")[0] == 0
    rc, out = submit(tmp_path / "arena", deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")
    assert rc == 0 and "p~m1: The video link could not be checked here (BG3BENCH_SKIP_OEMBED=1" in out
    assert yt.asked == [] and sum(len(s.posts) for s in sites.values()) == 1
