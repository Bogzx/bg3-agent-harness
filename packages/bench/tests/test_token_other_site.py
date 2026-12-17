# pyright: basic
"""#201's rule on the older paths: `bg3bench submit` (a run and an arena pairing) and `bg3bench arena` never send a
token `bg3bench login` saved for another site than the one --site or $BG3BENCH_SITE names. They refuse naming both
sites and the fix. The arena reads the site and its token together once per pairing (review-200 R1's pattern)."""

from __future__ import annotations

import json

from test_cli import TOKEN, VIDEO_URL, Env, Site  # pyright: ignore[reportMissingImports]
from test_community_arena_paths import (  # pyright: ignore[reportMissingImports]
    PAIR,
    URL1,
    arena,
    deps_for,
    pairing_dir,
    submit,
)

from bg3bench import arena_play, tickets


def test_submit_never_sends_a_token_saved_for_another_site(tmp_path, capsys):
    """`bg3bench login --site B`, then `bg3bench submit --site A`: B's token went to A (the ticket's end, the upload,
    the status). Refused before anything is sent."""
    with Site() as a, Site() as b:
        env = Env(tmp_path, b.url)  # logged in to B: its token and its site
        for flags in ([], ["--video", VIDEO_URL]):
            code, _ = env.submit("--site", a.url, *flags)
            err = capsys.readouterr().err
            assert code == 1 and a.requests == [] and b.requests == []
            assert (
                f"error: the token in {env.config / tickets.SITE_TOKEN} is for {b.url}, not {a.url}; nothing was sent"
                in err
            )
            assert (
                f"next: run `uv run bg3bench login --site {a.url}`, or drop --site and $BG3BENCH_SITE to use {b.url}"
                in err
            )
        (env.config / tickets.SITE_FILE).unlink()  # no saved site: the token goes to the site in use, as before
        assert env.submit("--site", a.url)[0] == 0


def test_arena_submit_never_sends_a_token_saved_for_another_site(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    sites, deps = deps_for(tmp_path, site="https://a.example")
    (tmp_path / "cfg" / tickets.SITE_FILE).write_text("https://b.example\n")
    rc, _ = submit(tmp_path, deps, sessions / "p", "--video", URL1)
    err = capsys.readouterr().err
    assert rc == 1 and sites == {}
    assert "is for https://b.example, not https://a.example; nothing was sent" in err
    (tmp_path / "cfg" / tickets.SITE_FILE).write_text("https://A.example:443/\n")  # the same site
    assert submit(tmp_path, deps, sessions / "p")[0] == 0


def test_arena_refuses_a_token_saved_for_another_site_before_the_first_ticket(tmp_path, capsys):
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / tickets.SITE_TOKEN).write_text(TOKEN + "\n")
    (cfg / tickets.SITE_FILE).write_text("https://b.example\n")
    asked: list = []

    def site(req, timeout=None):
        asked.append(req)
        raise OSError("no site here")

    environ = {tickets.CONFIG_ENV: str(cfg), tickets.SITE_ENV: "http://127.0.0.1:1"}
    rc, _ = arena(tmp_path, *PAIR, "--out", "p", environ=environ, urlopen=site)
    err = capsys.readouterr().err
    assert rc == 1 and asked == []
    assert "is for https://b.example, not http://127.0.0.1:1; nothing was sent" in err


def test_arena_reads_the_site_and_its_token_once_per_pairing(tmp_path, monkeypatch):
    """review-200 R1 in `bg3bench arena`: the site was fixed at the pairing's start and the token read per match, so a
    `bg3bench login --site B` during match 1 sent B's token to A for match 2."""
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / tickets.SITE_TOKEN).write_text("bgb_tokenA\n")
    (cfg / tickets.SITE_FILE).write_text("http://127.0.0.1:1\n")
    seen: list = []

    def play_pairing(ticketed, x, y, out, say, now, cap=None):
        (cfg / tickets.SITE_TOKEN).write_text("bgb_tokenB\n")  # bg3bench login --site B: the token, then the site
        (cfg / tickets.SITE_FILE).write_text("https://b.example\n")
        seen.append((ticketed.site.base, ticketed.token()))
        return 0

    monkeypatch.setattr(arena_play, "play_pairing", play_pairing)
    rc, _ = arena(tmp_path, *PAIR, "--out", "p", environ={tickets.CONFIG_ENV: str(cfg)})
    assert rc == 0 and seen == [("http://127.0.0.1:1", "bgb_tokenA")]


def test_arena_holds_its_token_so_a_401_says_so_and_points_at_a_new_pairing(tmp_path, monkeypatch):
    """review-202 N2: the arena holds its token for the pairing, but a 401 at match 2 said "the site doesn't know the
    saved token" and "then the same command", which is untrue after a login during match 1 (the saved token is the new
    one) and, with the same --out, refused: "holds a pairing already"."""
    from test_community_arena import answer, pairing_setup  # pyright: ignore[reportMissingImports]

    revoked = (401, {"error": {"code": "token_revoked", "message": "revoked"}})
    t, _, run, x, y, _ = pairing_setup(tmp_path, [(0, "wipe")], [answer(1), revoked], held=True)
    said: list = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 2 and len(run.cmds) == 1
    assert (
        "m2: refused, nothing played: ticket refused: the site no longer accepts the token this pairing started with"
        " (HTTP 401 (token_revoked): revoked); nothing played: run `uv run bg3bench login` again if you haven't yet,"
        " then `uv run bg3bench arena` with another --out: a new pairing starts with the new login. Submit what was ticketed:"
    ) in said[-1]
    held: list = []
    monkeypatch.setattr(arena_play, "play_pairing", lambda ticketed, *a, **kw: held.append(ticketed.held) or 0)
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    environ = {tickets.CONFIG_ENV: str(tmp_path / "cfg"), tickets.SITE_ENV: "http://127.0.0.1:1"}
    assert arena(tmp_path, *PAIR, "--out", "p", environ=environ)[0] == 0 and held == [True]
