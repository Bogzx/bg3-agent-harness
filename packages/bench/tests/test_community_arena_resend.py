# pyright: basic
"""A community arena match whose submission the site ended in error is uploaded again by `bg3bench submit` (website
#55: when YouTube doesn't answer R53's lookup on its last try the match ends in error, "upload the match again to have
it checked", and the site's submit route takes its ticket and bundle again once no queued, validating or accepted
submission holds them). Any other status is never sent again. The new submission.json keeps the earlier ids."""

from __future__ import annotations

import json

import pytest
from test_community_arena import make_match  # pyright: ignore[reportMissingImports]
from test_community_arena_crashed import crash  # pyright: ignore[reportMissingImports]
from test_community_arena_paths import deps_for, submit  # pyright: ignore[reportMissingImports]

from bg3bench import arena_submit

URL = "https://youtu.be/abcdefghijk"
WHY = "The site's sentence on why its check gave no verdict."


class Site:
    """The arena site for one ticket: each upload gets a new id; the status it answers is `status` (with WHY)."""

    def __init__(self, status="queued", post=202):
        self.status, self.post, self.posts, self.n = status, post, [], 0

    def post_submission(self, token, archive):
        self.posts.append(archive)
        if self.post != 202:
            return self.post, {"error": {"code": "busy", "message": "try later"}}
        self.n += 1
        return 202, {"id": f"sub-{self.n}", "status": "queued"}

    def get_submission(self, token, sid):
        return 200, {"id": sid, "status": self.status, "status_reason": WHY if self.status == "error" else None}


def sent(tmp_path, site, *, crashed=False):
    """A match uploaded once (sub-1); its submission.json and the deps whose site is `site`."""
    d = tmp_path / "runtime" / "sessions" / "p~m1"
    (crash if crashed else make_match)(d)
    deps = deps_for(tmp_path, arena_site=lambda base, tid: site)[1]
    assert submit(tmp_path, deps, d)[0] == 0
    if not crashed:
        assert submit(tmp_path, deps, d, "--video", URL)[0] == 0
    assert len(site.posts) == 1
    return d, tmp_path / "runtime" / "submissions" / "p~m1" / "submission.json", deps


def test_a_match_in_error_is_uploaded_again_and_its_record_keeps_the_earlier_id(tmp_path):
    site = Site()
    d, record, deps = sent(tmp_path, site)
    site.status = "error"
    rc, out = submit(tmp_path, deps, d)
    assert rc == 0, out
    assert f"p~m1: submitted (sub-1), error: the site's check gave no verdict ({WHY})." in out
    assert "p~m1: uploaded, submission sub-2." in out and len(site.posts) == 2
    assert site.posts[1] == site.posts[0]  # the same bundle: the site takes it again after an error
    doc = json.loads(record.read_text())
    assert (doc["id"], doc["earlier"]) == ("sub-2", ["sub-1"])
    assert not (record.parent / arena_submit.RESEND).exists()
    site.status = "error"  # the second one ends in error too: both ids stay
    rc, out = submit(tmp_path, deps, d)
    assert rc == 0 and json.loads(record.read_text())["earlier"] == ["sub-1", "sub-2"]
    site.status = "queued"
    rc, out = submit(tmp_path, deps, d)
    assert rc == 0 and "p~m1: submitted (sub-3), Pending." in out and len(site.posts) == 3


@pytest.mark.parametrize("status", ["queued", "validating", "accepted", "rejected", "withdrawn", "removed"])
def test_a_match_in_any_other_status_is_never_sent_again(tmp_path, status):
    site = Site()
    d, record, deps = sent(tmp_path, site)
    site.status = status
    for flags in ((), ("--repack",), ("--video", URL)):
        rc, _ = submit(tmp_path, deps, d, *flags)
        assert rc == 0 and len(site.posts) == 1 and json.loads(record.read_text())["id"] == "sub-1"


def test_a_crashed_match_in_error_goes_again_without_a_video(tmp_path):
    site = Site()
    d, record, deps = sent(tmp_path, site, crashed=True)
    site.status = "error"
    rc, out = submit(tmp_path, deps, d)
    assert rc == 0 and "p~m1: uploaded, submission sub-2." in out and len(site.posts) == 2, out
    assert json.loads(record.read_text())["earlier"] == ["sub-1"]


def test_a_dry_run_or_no_login_sends_nothing_and_keeps_the_record(tmp_path):
    site = Site()
    d, record, deps = sent(tmp_path, site)
    site.status = "error"
    rc, out = submit(tmp_path, deps, d, "--dry-run")
    assert rc == 0 and "p~m1: dry run, nothing was uploaded." in out and len(site.posts) == 1
    assert json.loads(record.read_text())["id"] == "sub-1"
    (tmp_path / "cfg" / "site-token").unlink()
    rc, out = submit(tmp_path, deps, d)
    assert rc == 0 and len(site.posts) == 1 and json.loads(record.read_text())["id"] == "sub-1"


def test_an_upload_again_that_the_site_refuses_keeps_the_record_as_it_was(tmp_path, capsys):
    site = Site()
    d, record, deps = sent(tmp_path, site)
    before = json.loads(record.read_text())
    site.status, site.post = "error", 503
    rc, _ = submit(tmp_path, deps, d)
    assert rc == 1 and "try later" in capsys.readouterr().err and len(site.posts) == 2
    after = json.loads(record.read_text())
    assert after["id"] == "sub-1" and after["status"] == "error" and "earlier" not in after
    assert {k: v for k, v in after.items() if k not in ("status", "status_reason")} == {
        k: v for k, v in before.items() if k not in ("status", "status_reason")
    }
    assert not (record.parent / arena_submit.RESEND).exists()
    site.post = 202  # the next run goes again
    rc, _ = submit(tmp_path, deps, d)
    assert rc == 0 and json.loads(record.read_text())["earlier"] == ["sub-1"]
