# pyright: basic
"""bg3bench submit's run-number check (pin-15, 2026-12-16): before any render or upload, a logged-in submit asks the
site for the account's highest run number of the run's series (GET /api/me/runs) and stops when the account holds this
run's own number. Against test_cli's site on 127.0.0.1, no network."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_cli import TOKEN, VIDEO_URL, Env, Site, runs_path  # pyright: ignore[reportMissingImports]

from bg3bench import tickets


def runs_site(tmp_path: Path, offset: int | None) -> tuple[Site, Env]:
    """A logged-in machine and a site whose highest run of the machine's series is the run's number + offset (None:
    the account has none)."""
    env = Env(tmp_path, "http://unused")
    path, n, _ = runs_path(env)
    site = Site(
        paths={path: (200, {"series": path.split("=", 1)[1], "highest": None if offset is None else n + offset})}
    )
    (env.config / tickets.SITE_FILE).write_text(site.url + "\n")
    return site, env


def test_a_run_id_the_account_has_on_the_site_is_refused_before_any_render_or_upload(tmp_path, capsys):
    """Pin-15 (2026-12-16): two machines logged in to one account played the same cell before either submitted, both
    took <series>-r001, and the site refused the second upload (D01) after its render and its video upload. submit
    asks the site for the account's highest run of the series first: this run's number means the id is taken."""
    site, env = runs_site(tmp_path, 0)
    with site:
        path, _n, run_id = runs_path(env)
        for flags in ((), ("--video", VIDEO_URL), ("--video", VIDEO_URL, "--dry-run")):
            code, _ = env.submit(*flags)
            err = capsys.readouterr().err
            assert code == 1 and f"your account already has {run_id} on the site" in err, (flags, err)
            assert "nothing was sent" in err and "\nnext: play the cell again under a new matrix name" in err
        assert env.renders == [] and site.posts("/api/submissions") == []
        assert [r["path"] for r in site.requests] == [path] * 3
        assert all(r["headers"]["Authorization"] == f"Bearer {TOKEN}" for r in site.requests)


@pytest.mark.parametrize("highest", [None, -1, 1])
def test_a_run_number_the_account_does_not_hold_goes_on(tmp_path, capsys, highest):
    """None: the account has no run of the series; -1: only lower numbers; 1: a higher one, which says nothing about
    this number (a checkout may send r001 after r002), so the site's own D01 check decides."""
    site, env = runs_site(tmp_path, highest)
    with site:
        assert env.submit()[0] == 0, capsys.readouterr().err
        code, out = env.submit("--video", VIDEO_URL)
        assert code == 0, capsys.readouterr().err
        assert len(env.renders) == 1 and len(site.posts("/api/submissions")) == 1 and "run numbers:" not in out


def test_a_site_that_cannot_say_the_run_number_leaves_the_check_to_the_site(tmp_path, capsys):
    """The status route's answer is no run-number answer: one line, and submit goes on (D01 is still the site's)."""
    with Site() as site:
        env = Env(tmp_path, site.url)
        code, out = env.submit()
        assert code == 0, capsys.readouterr().err
        series = runs_path(env)[0].split("=", 1)[1]
        assert (f"run numbers: the site's highest run of {series} is unknown (a bad answer): submit goes on, and the "
                "site checks the run id when it gets the run") in out  # fmt: skip
        assert len(env.renders) == 1


def test_a_machine_that_is_not_logged_in_asks_nothing_before_the_upload(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url, logged_in=False)
        assert env.submit()[0] == 0 and site.requests == []
