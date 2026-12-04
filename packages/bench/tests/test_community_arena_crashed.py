# pyright: basic
"""A crashed ticketed match (contract D-y): it took a ticket, then play.py ended without arena.json. It is packed as a
minimal invalid bundle (crashed: true, the ticket's fields, the streams its ticket's end covered, no grade.json, no
video), the release validator accepts it only when those streams recompute to the ticket's root and the server's end,
`bg3bench submit` uploads it without a video, and a crashed match 1 stops the pairing."""

import io
import json
import tarfile

import pytest
from test_community_arena import (  # pyright: ignore[reportMissingImports]
    FLASH,
    HAIKU,
    NONCE,
    REL,
    _rewrite,
    answer,
    checks,
    make_match,
    pairing_setup,
    server_ticket,
)
from test_community_arena_paths import deps_for, submit  # pyright: ignore[reportMissingImports]

from bg3bench import arena_play, tickets
from bg3bench.submission import arena_pack, arena_validate, bundle, pack, ticket_hash

STREAMS = {"facts.jsonl", "rolls.jsonl", "A.events.jsonl", "B.events.jsonl"}
TORN = b'{"v": 1, "kind": "ev'


def crash(d, a=FLASH, b=HAIKU, *, match=1, outcome="invalid", torn=True, reason="wipe"):
    """A match dir as a crash leaves it: the streams (a torn last line in facts), no arena.json, and the ticket's end
    as tickets.Beats.finish keeps it (over what tickets.Tail read)."""
    make_match(d, a, b, match=match, reason=reason)
    (d / "arena.json").unlink()
    if torn:
        with (d / "facts.jsonl").open("ab") as f:
            f.write(TORN)
    t = json.loads((d / "ticket.json").read_text())
    t["cell"]["digests"] = {"A": REL.players[a]["digest"], "B": REL.players[b]["digest"]}
    lines, root = tickets.Tail(d, NONCE, [], ticket_hash.is_arena_stream).read()
    t["end"] = {"seq": 3, "lines": lines, "root": root, "outcome": outcome, "reason": "harness_failure",
                "delivered": True}  # fmt: skip
    (d / "ticket.json").write_text(json.dumps(t))
    return d


def packed_crash(tmp_path, **kw):
    d = crash(tmp_path / "sessions" / "p~m1", **kw)
    return d, arena_pack.pack_match(d, tmp_path / "out", REL)


def test_a_crashed_match_packs_as_a_minimal_invalid_bundle(tmp_path):
    d, p = packed_crash(tmp_path)
    names = {x.name for x in p.bundle_dir.iterdir()}
    assert names == STREAMS | {"bundle.json"}  # no arena.json, grade.json, render, raw streams or side configs
    env = p.envelope
    assert env["crashed"] is True and env["result"] == arena_pack.CRASHED_RESULT
    assert (env["video"], env["video_url"]) == (None, None)
    assert (env["match"], env["seed"], env["pairing"]) == (
        1,
        2031,
        json.loads((d / "ticket.json").read_text())["pairing"],
    )
    assert env["players"] == {"A": FLASH, "B": HAIKU} and env["versions"]["code_sha1"] is None
    assert env["cost_usd"] == {"A": 0.001, "B": 0.001}  # each side's running total (side_costs), not a sum
    # the torn last line isn't packed: the ticket's end counted only complete lines
    assert not (p.bundle_dir / "facts.jsonl").read_bytes().endswith(TORN)
    end = json.loads((d / "ticket.json").read_text())["end"]
    assert env["ticket"]["root"] == end["root"] and env["ticket"]["lines"] == end["lines"]


def test_the_validator_accepts_a_crashed_match_as_invalid_and_the_job_against_the_servers_end(tmp_path):
    _, p = packed_crash(tmp_path)
    v = arena_validate.validate(p.bundle_dir, REL)  # submission=True: a crashed match has no video to ask for
    c = checks(v)
    assert v.accepted and v.as_json()["flags"] == ["invalid_match"], v.as_json()
    assert c["R08"] == (False, "the match crashed: harness_failure")
    assert c["R05"][0] is None and c["R07"][0] is None and c["R11"] == (None, "a crashed match has no video")
    job = arena_validate.validate(p.bundle_dir, REL, where="job", ticket=server_ticket(p.bundle_dir), duration_s=60.0)
    assert job.accepted and checks(job)["R10"] == (True, "")


def test_a_tampered_stream_of_a_crashed_match_is_rejected(tmp_path):
    _, p = packed_crash(tmp_path)
    good = server_ticket(p.bundle_dir)  # the server's beats and end, over the lines as played
    f = p.bundle_dir / "A.events.jsonl"
    _rewrite(p.bundle_dir, "A.events.jsonl", f.read_bytes().replace(b"side A 0", b"side A X"))
    v = arena_validate.validate(p.bundle_dir, REL, where="job", ticket=good)
    c = checks(v)
    assert not v.accepted and c["R01"][0] and c["R02"][0]
    assert c["R09"] == (False, "the root doesn't recompute from the files") and c["R10"][0] is False


def test_pack_refuses_a_crashed_match_whose_streams_changed_after_its_end(tmp_path):
    d = crash(tmp_path / "m")
    with (d / "B.events.jsonl").open("r+b") as f:
        f.write(b'{"v": 2')  # same length, another line: not what the end covered
    with pytest.raises(pack.PackError, match="aren't the lines its ticket's end covered"):
        arena_pack.pack_match(d, tmp_path / "out", REL)


def _edit_ticket(d, **kw):
    t = json.loads((d / "ticket.json").read_text())
    for k, v in kw.items():
        if k == "end":
            t["end"] = v if v is None else {**t["end"], **v}
        else:
            t["cell"][k] = v
    (d / "ticket.json").write_text(json.dumps(t))


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        ({"end": None}, "no invalid end: not a finished match"),
        ({"end": {"outcome": "valid"}}, "no invalid end"),
        ({"release": "community-arena-v9"}, "its ticket is for community-arena-v9"),
        ({"match": 3}, "or match 3 isn't one of the release's"),
        ({"digests": {"A": "0" * 64, "B": None}}, "side A: pi/deepseek-flash: the profile isn't the one"),
        ({"end": {"lines": {"S001.events.jsonl": 1}}}, "counted S001.events.jsonl, which isn't here"),
        ({"end": {"lines": {"facts.jsonl": 999}}}, "999 lines counted"),
    ],
)
def test_pack_refuses_a_crashed_match_its_ticket_doesnt_vouch_for(tmp_path, edit, why):
    d = crash(tmp_path / "m")
    _edit_ticket(d, **edit)
    with pytest.raises(pack.PackError, match=why):
        arena_pack.pack_match(d, tmp_path / "out", REL)


def test_pack_refuses_a_match_without_arena_json_or_a_ticket(tmp_path):
    d = crash(tmp_path / "m")
    (d / "ticket.json").unlink()
    with pytest.raises(pack.PackError, match="missing arena.json: not a finished match"):
        arena_pack.pack_match(d, tmp_path / "out", REL)
    assert "only ticketed matches" in str(arena_pack.crashed_refusal(None, REL, False))


def _set(bdir, **kw):
    env = json.loads((bdir / "bundle.json").read_bytes()) | kw
    (bdir / "bundle.json").write_bytes(bundle.canonical_bytes(env))


def test_the_validator_refuses_what_a_crashed_bundle_cant_hold_or_say(tmp_path):
    _, p = packed_crash(tmp_path)
    bdir = p.bundle_dir
    _rewrite(bdir, "grade.json", b"{}\n")
    env = json.loads((bdir / "bundle.json").read_bytes())
    env["files"].append({"name": "grade.json", "sha256": bundle.sha256_bytes(b"{}\n"), "bytes": 3})
    (bdir / "bundle.json").write_bytes(bundle.canonical_bytes(env))
    assert "not a crashed arena bundle's file: grade.json" in checks(arena_validate.validate(bdir, REL))["R01"][1]
    (bdir / "grade.json").unlink()
    _set(bdir, files=[f for f in env["files"] if f["name"] != "grade.json"])
    assert arena_validate.validate(bdir, REL).accepted
    _set(bdir, result={**arena_pack.CRASHED_RESULT, "valid": True})
    assert "must say invalid, harness_failure" in checks(arena_validate.validate(bdir, REL))["R02"][1]
    _set(bdir, result=arena_pack.CRASHED_RESULT, players={"A": "pi/not-a-player", "B": HAIKU})
    assert "pi/not-a-player is not a player" in checks(arena_validate.validate(bdir, REL))["R06"][1]


def test_a_crashed_match_over_the_cap_is_rejected_without_the_over_budget_exemption(tmp_path):
    d = crash(tmp_path / "m", torn=False, reason="over_budget")  # facts that end over_budget: no exemption still
    usage = {"v": 1, "seq": 99, "t": 120.0, "src": "client", "kind": "usage", "cost_usd": 0.7}
    with (d / "A.events.jsonl").open("a") as f:
        f.write(json.dumps(usage) + "\n")
    t = json.loads((d / "ticket.json").read_text())
    t["end"]["lines"], t["end"]["root"] = tickets.Tail(d, NONCE, [], ticket_hash.is_arena_stream).read()
    (d / "ticket.json").write_text(json.dumps(t))
    p = arena_pack.pack_match(d, tmp_path / "out", REL)
    ok, why = checks(arena_validate.validate(p.bundle_dir, REL))["R13"]
    assert ok is False and "didn't end over_budget" in why


def test_a_crashed_match_one_stops_the_pairing_and_packs_from_the_end_it_sent(tmp_path):
    t, site, run, x, y, runtime = pairing_setup(tmp_path, [(1, "wipe")], [answer(1)])

    def crashing(cmd, **kw):  # play.py raised after the game started: the streams, no arena.json
        rc = run(cmd, **kw)
        (runtime / "sessions" / cmd[cmd.index("--out") + 1] / "arena.json").unlink()
        return rc

    assert isinstance(t.run_one, arena_play.MatchRun)
    t.run_one.run = crashing
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 1
    assert len(run.cmds) == 1 and "match 2 isn't played" in said[-1] and "bg3bench submit" in said[-1]
    (end,) = [c[2] for c in site.calls if c[0] == "end"]
    assert (end["outcome"], end["reason"]) == ("invalid", "harness_failure") and end["lines"]
    p = arena_pack.pack_match(runtime / "sessions" / "p~m1", tmp_path / "out", REL)
    assert p.envelope["crashed"] is True and p.envelope["ticket"]["root"] == end["root"]


def test_submit_uploads_a_crashed_match_without_a_video(tmp_path):
    crash(tmp_path / "runtime" / "sessions" / "p~m1")
    sites, deps = deps_for(tmp_path)
    rc, out = submit(tmp_path, deps, tmp_path / "runtime" / "sessions" / "p~m1", "--dry-run")
    assert rc == 0 and "the match crashed (no arena.json)" in out and "dry run, nothing was uploaded" in out
    assert not sites
    rc, out = submit(tmp_path, deps, tmp_path / "runtime" / "sessions" / "p~m1")
    assert rc == 0 and "uploaded, submission sub-1" in out and "Upload it to YouTube" not in out, out
    (archive,) = sites["11111111-2222-4333-8444-555555555551"].posts
    with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
        assert set(tf.getnames()) == STREAMS | {"bundle.json"}
    rc, out = submit(tmp_path, deps, tmp_path / "runtime" / "sessions" / "p~m1")
    assert rc == 0 and "p~m1: submitted (sub-1)" in out
