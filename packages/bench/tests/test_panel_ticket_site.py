# pyright: basic
# ruff: noqa: F811  (the tests take test_panel_server's server and app fixtures by name)
"""The panel and a token saved for another site than its own (review-201 F1, F2): New run and Start use the matrix's
rule (tickets.OtherSite), and a token pasted in Settings is saved for the panel's site, as `bg3bench login` does."""

from __future__ import annotations

from test_panel_server import FORM, app, login, post, server, tree, use_tickets, web  # noqa: F401  # pyright: ignore[reportMissingImports]

from bg3bench import tickets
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
