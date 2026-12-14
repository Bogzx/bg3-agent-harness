# pyright: basic
# ruff: noqa: F811  (the tests take test_panel_server's server and app fixtures by name)
"""The panel and a token saved for another site than its own (review-201 F1, F2): New run and Start use the matrix's
rule (tickets.OtherSite), and a token pasted in Settings is saved for the panel's site, as `bg3bench login` does."""

from __future__ import annotations

from pathlib import Path

from test_panel_server import (  # noqa: F401  # pyright: ignore[reportMissingImports]
    FORM,
    SHA,
    app,
    get,
    login,
    post,
    server,
    tree,
    use_tickets,
    web,
)

from bg3bench import tickets
from bg3bench.serve import server as server_mod
from bg3bench.serve import video
from bg3bench.serve.server import App


def test_a_token_saved_for_another_site_makes_new_run_say_start_refuses_and_start_refuses(server: App, tmp_path):
    """review-201 F1: New run said Start gives tickets (a token and a site), the matrix then played without them.
    The panel uses the matrix's rule (tickets.OtherSite): a token `bg3bench login` saved for B, the panel's --site A."""
    use_tickets(server, tmp_path, None)
    login(tmp_path / "config", "https://b.example", "bgb_tokenB")
    _, plan = post(server, "/api/v1/plan", FORM)
    other = (
        f"the token in {tmp_path / 'config' / tickets.SITE_TOKEN} is for https://b.example, not https://bench.example;"
        " next: run `bg3bench login --site https://bench.example`, or drop --site and $BG3BENCH_SITE to use"
        " https://b.example"
    )
    assert plan["ticket"] == {"required": True, "token": True, "site": True, "will": False, "other_site": other}
    code, r = post(server, "/api/v1/run/start", FORM)
    assert code == 400 and r["error"] == f"refusing: {other}"
    assert server.runner.started == []  # type: ignore[attr-defined]


def test_a_token_pasted_in_settings_is_saved_for_the_panels_site(server: App, tmp_path):
    """review-201 F2, rev's example: an earlier `bg3bench login --site B`, the panel runs with --site A and the user
    pastes A's token in Settings. It was judged by login's site B, so the matrix took no ticket; Settings now saves
    the panel's site with it, as login does."""
    use_tickets(server, tmp_path, None)
    cfg = tmp_path / "config"
    login(cfg, "https://b.example", "bgb_tokenB")
    code, _ = post(server, "/api/v1/settings/site-token", {"value": "bgb_tokenA"})
    assert code == 200 and (cfg / tickets.SITE_FILE).read_text() == "https://bench.example\n"
    _, plan = post(server, "/api/v1/plan", FORM)
    assert plan["ticket"]["will"] and plan["ticket"]["other_site"] is None
    env = {tickets.CONFIG_ENV: str(cfg), tickets.SITE_ENV: "https://bench.example"}
    assert tickets.saved_login(env) == ("https://bench.example", "bgb_tokenA")  # what its matrix reads


def ready_to_upload(server: App) -> str:
    """test_submit_flow_over_the_endpoints up to a bundle with its video: what Upload sends. Its sha256."""
    post(server, "/api/v1/submit/prepare", {"run": "s1"})
    post(server, "/api/v1/render", {"run": "s1"})
    server.renderer.rc = 0  # type: ignore[attr-defined]
    server.runner = None
    server.housekeep()
    prepared = get(server, "/api/v1/submissions")[1]["submissions"]["s1"]["prepared"]
    mp4 = Path(prepared["render"]["dir"]) / video.VIDEO
    mp4.parent.mkdir()
    mp4.write_bytes(b"mp4")
    yt = "https://youtu.be/dQw4w9WgXcQ"
    code, r = post(server, "/api/v1/submit/video", {"run": "s1", "bundle_sha256": "ef" * 32, "youtube_url": yt})
    assert code == 200
    return r["bundle_sha256"]


def test_upload_status_and_resend_end_never_send_a_token_saved_for_another_site(server: App, tmp_path, monkeypatch):
    """#201's rule on the panel's older paths: the panel's --site A, then `bg3bench login --site B`. Upload, Status and
    resend_end sent B's token to A; they refuse (resend_end sends nothing) naming both sites and the fix."""
    server.settings.set_site_token("bgb_tokenA", server.site)  # saved for the panel's site, as Settings does
    sha = ready_to_upload(server)
    login(tmp_path / "config", "https://b.example", "bgb_tokenB")
    other = (
        f"refusing: the token in {tmp_path / 'config' / tickets.SITE_TOKEN} is for https://b.example, not"
        " https://bench.example; next: run `bg3bench login --site https://bench.example`, or drop --site and"
        " $BG3BENCH_SITE to use https://b.example"
    )
    for path, body in (
        ("/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha}),
        ("/api/v1/submit/status", {"run": "s1"}),
    ):
        code, r = post(server, path, body)
        assert (code, r["error"]) == (400, other)
    sent: list = []
    monkeypatch.setattr(server_mod.tickets, "deliver_end", lambda run_dir, client, token, *a, **k: sent.append(token))
    server.resend_end("s1")
    assert server.fake_site.calls == [] and sent == []  # type: ignore[attr-defined]
    login(tmp_path / "config", "https://bench.example", "bgb_tokenA2")  # logged in to the panel's site again
    server.resend_end("s1")
    code, r = post(server, "/api/v1/submit/upload", {"run": "s1", "bundle_sha256": sha})
    assert code == 200 and sent and set(sent) == {"bgb_tokenA2"}  # resend_end, and Upload's own resend
    assert [c[:2] for c in server.fake_site.calls] == [("post", "bgb_tokenA2")]  # type: ignore[attr-defined]
