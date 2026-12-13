# pyright: basic
# ruff: noqa: F811  (the tests take test_panel_server's server and app fixtures by name)
"""The panel's guided submit (bg3bench submit's, #180) over its endpoints: YouTube's upload page, the video's folder,
and the video link check with the site's rule (submit.video_check: youtube_check and validate.video_rule), which the
panel's upload runs again just before it sends. Fakes for YouTube and the folder; the server and its fakes are
test_panel_server's."""

import json
from pathlib import Path

import pytest
from test_panel_server import SHA, app, get, post, server, tree, web  # noqa: F401  # pyright: ignore[reportMissingImports]

from bg3bench import guided
from bg3bench.serve import settings as settings_mod
from bg3bench.serve import video

YT = "https://youtu.be/dQw4w9WgXcQ"


class FakeYouTube:
    """youtube_check.Get: the oEmbed answers in order, or an OSError (no answer); the URLs asked."""

    def __init__(self, *answers) -> None:
        self.answers, self.urls = list(answers), []

    def __call__(self, url, timeout):
        self.urls.append(url)
        ans = self.answers.pop(0)
        if isinstance(ans, Exception):
            raise ans
        status, title = ans
        return status, json.dumps({"title": title}).encode() if title is not None else b""


def linked(server) -> str:
    """s1 validated, rendered and linked to YT, with a site token: the bundle hash Upload names."""
    server.settings.set_site_token("bgb_" + "0" * 40)
    post(server, "/api/v1/submit/prepare", {"run": "s1"})
    post(server, "/api/v1/render", {"run": "s1"})
    server.renderer.rc = 0
    server.runner = None
    server.housekeep()
    prepared = get(server, "/api/v1/submissions")[1]["submissions"]["s1"]["prepared"]
    mp4 = Path(prepared["render"]["dir"]) / video.VIDEO
    mp4.parent.mkdir()
    mp4.write_bytes(b"mp4")
    code, r = post(server, "/api/v1/submit/video", {"run": "s1", "bundle_sha256": "ef" * 32, "youtube_url": YT})
    assert code == 200
    return r["bundle_sha256"]


def test_check_asks_youtube_with_the_sites_rule_and_sends_nothing(server):
    sha = linked(server)
    server.youtube = FakeYouTube((200, "BG3 Bench s1-r001"), (200, "my run"), (403, None), OSError("offline"))
    code, r = post(server, "/api/v1/submit/check", {"run": "s1", "bundle_sha256": sha})
    assert code == 200 and r["ok"] is True and r["refused"] is None
    assert r["lines"] == ["YouTube: the video is there, can be embedded, and its title holds s1-r001."]
    assert server.youtube.urls == [
        "https://www.youtube.com/oembed?format=json&url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DdQw4w9WgXcQ"
    ]
    code, r = post(server, "/api/v1/submit/check", {"run": "s1", "bundle_sha256": sha})
    assert code == 200 and r["ok"] is False
    assert r["lines"] == [
        "Nothing was sent: with this video the site holds the run for review or rejects it, depending on the account."
    ]
    assert r["refused"] == [
        "the video's title on YouTube is 'my run': it doesn't contain the run id s1-r001",
        "in YouTube Studio, change the video's title to exactly: BG3 Bench s1-r001, then press Check link, then Upload",
    ]
    code, r = post(server, "/api/v1/submit/check", {"run": "s1", "bundle_sha256": sha})
    assert r["ok"] is False and "can't be embedded" in r["refused"][0] and "Allow embedding" in r["refused"][1]
    code, r = post(server, "/api/v1/submit/check", {"run": "s1", "bundle_sha256": sha})
    assert code == 200 and r["ok"] is None and r["refused"] is None
    assert r["lines"] == [
        "The video link could not be checked here (no answer from YouTube: offline): going on, the site checks it."
    ]
    assert server.fake_site.calls == []


def test_check_needs_the_bundle_the_user_saw_with_its_video(server):
    server.youtube = FakeYouTube()
    post(server, "/api/v1/submit/prepare", {"run": "s1"})
    code, r = post(server, "/api/v1/submit/check", {"run": "s1", "bundle_sha256": SHA})
    assert code == 400 and "add the YouTube link" in r["error"]
    code, r = post(server, "/api/v1/submit/check", {"run": "s1", "bundle_sha256": "ef" * 32})
    assert code == 400 and "the bundle changed since you saw it" in r["error"]
    assert server.youtube.urls == []


def test_upload_checks_the_video_first_and_a_failed_check_stops_it_unless_send_anyway(server):
    sha = linked(server)
    server.youtube = FakeYouTube((200, "my run"), (200, "my run"))
    code, r = post(server, "/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha})
    assert code == 400 and server.fake_site.calls == []
    assert r["error"] == (
        "Nothing was sent: with this video the site holds the run for review or rejects it, depending on the account."
        " The video's title on YouTube is 'my run': it doesn't contain the run id s1-r001."
        " Next: in YouTube Studio, change the video's title to exactly: BG3 Bench s1-r001, then press Check link,"
        " then Upload."
    )
    code, r = post(server, "/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha, "send_anyway": True})
    assert code == 200 and r["id"] == "sub1" and [c[0] for c in server.fake_site.calls] == ["post"]
    assert r["video_check"] == [
        (
            "--send-anyway: sending it although the video's title on YouTube is 'my run': it doesn't contain the run"
            " id s1-r001; the site holds the run for review or rejects it, depending on the account."
        )
    ]


@pytest.mark.parametrize(("answer", "said"), [
    ((200, "BG3 Bench s1-r001"), "YouTube: the video is there"),
    (OSError("offline"), "could not be checked here"),
])  # fmt: skip
def test_upload_goes_on_when_the_video_passes_or_cant_be_checked(server, answer, said):
    sha = linked(server)
    server.youtube = FakeYouTube(answer)
    code, r = post(server, "/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha})
    assert code == 200 and r["id"] == "sub1" and said in r["video_check"][0]
    assert len(server.fake_site.calls) == 1 and len(server.youtube.urls) == 1


def test_upload_asks_youtube_only_after_the_local_refusals(server):
    sha = linked(server)
    (server.settings.config_dir / settings_mod.SITE_TOKEN).unlink()  # no token: refused before the check
    server.youtube = FakeYouTube()
    code, r = post(server, "/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha})
    assert code == 400 and "no site token" in r["error"] and server.youtube.urls == []


def test_folder_opens_the_rendered_videos_folder(server):
    opened: list[Path] = []
    server.open_folder = opened.append
    assert "no rendered evidence video" in post(server, "/api/v1/submit/folder", {"run": "s1"})[1]["error"]
    assert post(server, "/api/v1/submit/folder", {})[0] == 400
    linked(server)
    mp4 = Path(get(server, "/api/v1/submissions")[1]["submissions"]["s1"]["prepared"]["render"]["dir"]) / video.VIDEO
    code, r = post(server, "/api/v1/submit/folder", {"run": "s1"})
    assert code == 200 and r == {"v": 1, "folder": str(mp4.parent)} and opened == [mp4.parent]

    def no_display(folder):
        raise OSError("no display")

    server.open_folder = no_display
    code, r = post(server, "/api/v1/submit/folder", {"run": "s1"})
    assert code == 400 and r["error"] == f"couldn't open the folder (no display): the video is {mp4}"


def test_videos_names_youtubes_upload_page(server):
    assert get(server, "/api/v1/videos")[1]["upload_page"] == guided.UPLOAD_PAGE == "https://www.youtube.com/upload"


def test_the_panel_by_default_uses_the_guided_submits_helpers(app, monkeypatch, tmp_path):
    asked, opened = [], []
    monkeypatch.setattr("bg3bench.youtube_check.http_get", lambda url, t: asked.append(url) or (404, b""))
    monkeypatch.setattr(guided, "open_folder", opened.append)
    app.youtube(guided.UPLOAD_PAGE, 1.0)
    app.open_folder(tmp_path)
    assert asked == [guided.UPLOAD_PAGE] and opened == [tmp_path]


@pytest.mark.parametrize(
    "path", ["/api/v1/submit/video", "/api/v1/submit/upload", "/api/v1/submit/status", "/api/v1/submit/check"]
)
@pytest.mark.parametrize("run", [None, 7, ["s1"]])
def test_a_write_without_a_run_name_is_refused_400(server, path, run):
    body = {"bundle_sha256": SHA} if run is None else {"run": run, "bundle_sha256": SHA}
    code, r = post(server, path, body)
    assert code == 400 and r["error"] == f"bad run {run!r}"


@pytest.mark.parametrize("anyway", ["yes", "true", 1, [True], {"v": True}])
def test_only_json_true_counts_as_send_anyway(server, anyway):
    sha = linked(server)
    server.youtube = FakeYouTube((200, "my run"))
    code, r = post(server, "/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha, "send_anyway": anyway})
    assert code == 400 and r["error"].startswith("Nothing was sent:") and server.fake_site.calls == []
