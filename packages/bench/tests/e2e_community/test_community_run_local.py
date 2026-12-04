# pyright: basic
"""run_local.py, the script the website E2E calls, against the fake site: the same steps it takes against `wrangler
dev`, on a fake clock (so the 2-minute real-time playback takes no time) except where main() runs with --no-ticket."""

from __future__ import annotations

import io
import json
import tarfile

import community_fake_site as fs
import pytest
import run_local

from bg3bench.serve import security
from bg3bench.submission import bundle, ticket_hash

pytestmark = pytest.mark.integration

NOW = 1_800_000_000.0


@pytest.fixture
def site():
    s = fs.FakeSite(fs.FakeClock(NOW))
    with fs.serving(s) as url:
        yield s, url, s.add_user("alice")


def envelope_of(archive: bytes) -> dict:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = tar.extractfile(bundle.ENVELOPE)
        assert member is not None
        return json.loads(member.read())


def test_the_ticketed_happy_path_submits_a_bundle_naming_the_sites_ticket(site, tmp_path):
    s, url, token = site
    out = run_local.run(url, token, tmp_path / "work", clock=s.clock, stamp=1)
    doc = s.ticket_doc(out["ticket_id"])
    assert doc["status"] == "ended" and doc["outcome"] == "valid" and len(doc["beats"]) >= 2
    assert out["video_code"] == ticket_hash.ticket_video_code(doc["nonce"])
    assert out["status"] == "queued"
    assert out["youtube_title"] and out["run_id"] in out["youtube_title"]
    sub = s.submissions[out["submission_id"]]
    env = envelope_of(sub.archive)
    assert env["run_id"] == out["run_id"] and out["run_id"].endswith("-e2e1")
    assert env["ticket"]["id"] == out["ticket_id"] and env["video_code"] == out["video_code"]
    assert env["video"]["youtube_id"] == "dQw4w9WgXcQ"
    assert ("POST", "/api/submissions", 202) in s.requests
    config = tmp_path / "work" / "config"  # `bg3bench login` saved them; the matrix's ticket and submit read them
    assert (config / "site-token").read_text().strip() == token and (config / "site").read_text().strip() == url
    assert security.is_private(config / "site-token")


def test_an_unticketed_copy_and_a_second_try_are_not_duplicates(site, tmp_path):
    s, url, token = site
    a = run_local.run(url, token, tmp_path / "a", clock=s.clock, stamp=1)
    b = run_local.run(url, token, tmp_path / "b", clock=s.clock, stamp=2, ticket=False)
    assert b["ticket_id"] is None and b["video_code"] is None
    assert "ticket" not in envelope_of(s.submissions[b["submission_id"]].archive)
    assert a["run_id"] != b["run_id"] and a["archive_sha256"] != b["archive_sha256"]


def test_main_submits_an_unticketed_copy_with_the_token_from_its_file(site, tmp_path, capsys):
    s, url, token = site
    (tmp_path / "token").write_text(token + "\n")
    argv = ["--site", url, "--token-file", str(tmp_path / "token"), "--work", str(tmp_path / "w"), "--no-ticket"]
    assert run_local.main(argv) == 0
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert out["submission_id"] in s.submissions and out["status"] == "queued"
    assert token not in captured.out + captured.err


def test_a_token_the_site_does_not_know_stops_before_anything_is_uploaded(site, tmp_path):
    s, url, _ = site
    # QA Q2-04: bg3bench login checks the token with the site, so a token the site doesn't know stops at login
    with pytest.raises(SystemExit, match="bg3bench login failed"):
        run_local.run(url, "bgb_" + "0" * 40, tmp_path / "work", clock=s.clock, stamp=1)
    assert s.submissions == {} and s.tickets == {}
