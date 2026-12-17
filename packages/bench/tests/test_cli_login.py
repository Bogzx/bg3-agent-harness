# pyright: basic
"""bg3bench login (cli.py): the token pasted once and checked against the site before it is saved (moved from
test_cli.py, which is at its line cap)."""

from __future__ import annotations

import io

import pytest
from test_cli import TOKEN, Site  # pyright: ignore[reportMissingImports]

from bg3bench import cli, tickets
from bg3bench.serve import security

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


def test_login_with_a_site_error_saves_nothing_and_says_to_try_later(tmp_path, capsys):
    cfg = tmp_path / "config"
    deps = cli.Deps(environ={tickets.CONFIG_ENV: str(cfg)}, getpass=lambda p: TOKEN)
    with Site(paths={PROBE: (500, {"error": {"code": "internal", "message": "the database is down"}})}) as site:
        assert cli.main(["login", "--site", site.url], deps=deps, out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert "(HTTP 500): the database is down" in err and "next: try `uv run bg3bench login` again later" in err
    assert not (cfg / tickets.SITE_TOKEN).exists()
