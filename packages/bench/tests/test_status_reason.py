# pyright: basic
"""A run or match the site hasn't judged yet: when the status API gives a status_reason (the site's own sentence on why
it waits, as website src/checks/youtube.ts videoWaitReason when YouTube didn't answer the video lookup), `bg3bench
submit` prints that reason, as the status page does, instead of the generic Pending line. bg3bench keeps none of the
site's wording: the reasons below are stand-ins."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_cli import VIDEO_URL, Env, Site  # pyright: ignore[reportMissingImports]
from test_community_arena import make_match  # pyright: ignore[reportMissingImports]
from test_community_arena_paths import deps_for, submit  # pyright: ignore[reportMissingImports]

from bg3bench import arena_submit, cli

WHY = "The site's sentence on why this one waits (try 1 of 6)."


@pytest.mark.parametrize("status", ["received", "queued", "validating", "error"])
def test_a_waiting_run_shows_the_sites_reason_and_the_command_that_asks_again(status):
    assert cli.status_view({"status": status, "status_reason": WHY}, "R") == (
        "Pending",
        f"{WHY} Run bg3bench submit R again to see the result.",
    )


@pytest.mark.parametrize("reason", [None, "", "  ", 3])
def test_without_a_reason_the_waiting_line_is_the_generic_one(reason):
    title, line = cli.status_view({"status": "validating", "status_reason": reason}, "R")
    assert title == "Pending" and line.startswith("We are checking the run. That usually takes a few minutes")


def test_the_status_after_an_upload_prints_the_sites_reason(tmp_path, capsys):
    with Site(get_body={"status": "validating", "status_reason": WHY, "flags": [], "checks": []}) as site:
        env = Env(tmp_path, site.url)
        assert env.submit()[0] == 0 and env.submit("--video", VIDEO_URL)[0] == 0, capsys.readouterr().err
        code, out = env.submit()
        assert code == 0, capsys.readouterr().err
        assert f"Status of sub1: Pending\n  {WHY} Run bg3bench submit {env.run_dir} again to see the result." in out
        assert "We are checking the run" not in out


def test_a_waiting_match_shows_the_sites_reason(tmp_path):
    sessions = tmp_path / "runtime" / "sessions"
    make_match(sessions / "p~m1")

    def saying(body):
        class Said:
            def __init__(self, tid):
                self.posts = []

            def post_submission(self, token, archive):
                self.posts.append(archive)
                return 202, {"id": "sub-1", "status": "queued"}

            def get_submission(self, token, sid):
                return 200, {"id": sid, "kind": "arena", **body}

        return deps_for(tmp_path, arena_site=lambda base, tid: Said(tid))[1]

    deps = saying({"status": "validating", "status_reason": WHY})
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    assert submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")[0] == 0
    rc, out = submit(tmp_path, deps, sessions / "p~m1")
    assert rc == 0 and f"p~m1: submitted (sub-1), Pending: {WHY.removesuffix('.')}.\n" in out
    rc, out = submit(tmp_path, saying({"status": "queued", "status_reason": None}), sessions / "p~m1")
    assert rc == 0 and "p~m1: submitted (sub-1), Pending.\n" in out


@pytest.mark.parametrize("status", ["rejected", "accepted", "withdrawn", "removed"])
def test_a_match_with_a_reason_reads_pending_only_while_it_waits(status):
    """review-186 R1: the site writes status_reason with a verdict too (a rejection's reason): that isn't a wait."""
    line = arena_submit.arena_status({"status": status, "status_reason": WHY}, None, Path("p~m1"))
    assert not line.startswith("Pending")


@pytest.mark.parametrize("reason", [None, "", "  ", 3])
def test_a_waiting_match_without_a_reason_reads_pending_alone(reason):
    assert arena_submit.arena_status({"status": "queued", "status_reason": reason}, None, Path("p~m1")) == "Pending"
