# pyright: basic
"""The community path, bench side, end to end on a real bench-v0.11 run (fixtures/luna-windmill.run.tar.gz): a ticket
from a site (community_fake_site, real HTTP on 127.0.0.1), the run's recorded lines played back under it by bench's
own ticket client (community_replay), then the real command lines: `python -m bg3bench.submission.pack` (pack,
--add-render, --add-video) and `python -m bg3bench.submission.validate` (--where job --ticket <the site's document>).

The release is the shipped bench-v0.11.json with `tickets` added (a ticketed suite: CONTRACT.md revision 2), served
from a tmp releases dir, so pack takes the ticket and writes model_identity as it will for a ticketed suite.

What only the website can check (T02: the ticket's owner and its reuse by a second submission; sign-in, bans, rate
limits, the board) is the website E2E's; tests here say where the bench's part ends.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
from pathlib import Path

import community_fake_site as fs
import community_replay as cr
import pytest

from bg3bench import tickets
from bg3bench.submission import bundle, model_identity, pack, ticket_hash, validate

pytestmark = pytest.mark.integration

SHIPPED = pack.RELEASES / "bench-v0.11.json"
YOUTUBE = "https://youtu.be/dQw4w9WgXcQ"
TICKET_CODES = ("T01", "T02", "T03", "T04", "T05", "T06", "T07")


@dataclasses.dataclass
class World:
    tmp: Path
    clock: fs.FakeClock
    site: fs.FakeSite
    url: str
    token: str
    release_file: Path

    def replay(self, src: Path, name: str, *, optional: bool = False) -> cr.Replayed:
        self.clock.t = cr.run_start(src) - 3  # a ticket taken a moment before the game starts
        site = tickets.http_site(self.url, {})
        return cr.replay(src, self.tmp / name, site, self.token, self.clock, optional=optional)


@pytest.fixture
def world(tmp_path, monkeypatch):
    doc = json.loads(SHIPPED.read_text(encoding="utf-8")) | {"tickets": {"version": 1}}
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / SHIPPED.name).write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(pack, "RELEASES", releases)  # requires_ticket reads the suite's release from here
    clock = fs.FakeClock(0)
    site = fs.FakeSite(clock)
    with fs.serving(site) as url:
        yield World(tmp_path, clock, site, url, site.add_user("alice"), releases / SHIPPED.name)


def fixture_run(world: World, name: str) -> Path:
    return cr.unpack_fixture(world.tmp / name)


def pack_cli(run_dir: Path, out: Path, capsys) -> Path:
    """pack, the renderer's outputs (fake_render), --add-render and --add-video, each through pack's command line."""
    assert pack.main([str(run_dir), str(out), "--attempt", "1", "--matrices", str(out.parent / "no-matrices")]) == 0
    render = cr.fake_render(out / pack.BUNDLE_DIR, out.parent / f"{out.name}-render")
    assert pack.main([str(render), str(out), "--add-render"]) == 0
    assert pack.main([str(render), str(out), "--add-video", "--youtube", YOUTUBE]) == 0
    capsys.readouterr()
    return out / pack.BUNDLE_DIR


def validate_cli(world: World, bdir: Path, ticket: dict | None, capsys) -> tuple[int, dict]:
    argv = [str(bdir), "--release", str(world.release_file), "--where", "job"]
    if ticket is not None:
        path = bdir.parent / "site-ticket.json"
        path.write_text(json.dumps(ticket), encoding="utf-8")
        argv += ["--ticket", str(path)]
    rc = validate.main(argv)
    return rc, json.loads(capsys.readouterr().out)


def oks(verdict: dict) -> dict[str, bool | None]:
    return {c["code"]: c["ok"] for c in verdict["checks"]}


def detail(verdict: dict, code: str) -> str:
    return next(c["detail"] for c in verdict["checks"] if c["code"] == code)


def release(world: World) -> validate.Release:
    return validate.Release.from_json(json.loads(world.release_file.read_text(encoding="utf-8")))


def job_with_youtube(world: World, bdir: Path, ticket: dict | None) -> validate.Verdict:
    """The validator job's verdict with its YouTube lookups answered (oEmbed title holds the run id, the duration is
    the MP4's): what the site's validator/job.py injects."""
    env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
    ctx = validate.Context(
        duplicate=lambda sha, run_id: None,
        near_copy=lambda seq: None,
        reference=lambda cell: None,
        oembed=lambda vid: {"title": f"bg3bench · {env['run_id']}"},
        duration=lambda vid: env["video"]["duration_s"],
    )
    return validate.validate(bdir, release(world), where="job", ctx=ctx, ticket=ticket)


def flip_byte(path: Path, line: int) -> None:
    """Change one byte of a stream: the last digit of line `line`'s time (a hundredth of a second, still valid JSON,
    nothing but the hashes notices)."""
    data = bytearray(path.read_bytes())
    start = 0
    for _ in range(line):
        start = data.index(b"\n", start) + 1
    i = data.index(b'"t":', start) + 4
    while chr(data[i + 1]).isdigit() or data[i + 1] == ord("."):
        i += 1
    data[i] = ord("1") if data[i] != ord("1") else ord("2")
    path.write_bytes(bytes(data))


# ------------------------------------------------------------------------------------------------ the replay


def test_the_replay_beats_like_a_live_run(world):
    src = fixture_run(world, "src")
    r = world.replay(src, "run")
    assert r.result.valid and r.result.passed
    assert r.ticket and r.ticket["end"]["delivered"] is True and r.ticket["end"]["outcome"] == "valid"
    doc = world.site.ticket_doc(r.ticket["id"])
    assert doc["status"] == "ended" and doc["outcome"] == "valid"
    regular, end = doc["beats"][:-1], doc["beats"][-1]
    assert regular and end.get("e") == 1
    times = [b["a"] for b in doc["beats"]]
    assert all(y - x >= fs.BEAT_MIN_SPACING_S for x, y in itertools.pairwise(times))
    # the end commits every line of the run, which the replayed dir now holds byte for byte
    raw = {p.name: p.read_bytes() for p in sorted(r.run_dir.iterdir()) if ticket_hash.is_stream(p.name)}
    assert raw == {p.name: p.read_bytes() for p in sorted(src.iterdir()) if ticket_hash.is_stream(p.name)}
    assert end["l"] == ticket_hash.counts(raw)
    assert end["r"] == ticket_hash.root_at(doc["nonce"], raw, end["l"])
    # a regular beat commits only what was written by its time, not the whole run
    assert sum(regular[0]["l"].values()) < sum(end["l"].values())


@pytest.mark.parametrize("optional", [False, True])
def test_a_suite_the_site_does_not_ticket(world, optional):
    """The matrix's automatic tickets are optional (CONTRACT.md revision 2): a site that won't ticket the suite gets a
    run without a ticket. A required ticket refuses the start and nothing plays."""
    world.site.ticket_suites = set()
    r = world.replay(fixture_run(world, "src"), "run", optional=optional)
    assert r.ticket is None and world.site.tickets == {}
    assert r.result.refused is not optional
    assert any(ticket_hash.is_stream(p.name) for p in r.run_dir.iterdir()) is optional


# ------------------------------------------------------------------------------------------------ happy path


def test_a_ticketed_replay_is_accepted_by_the_validator_cli(world, capsys):
    r = world.replay(fixture_run(world, "src"), "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
    assert env["ticket"]["id"] == r.ticket["id"] and env["video"]["youtube_id"] == "dQw4w9WgXcQ"
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(r.ticket["id"]), capsys)
    assert rc == 0 and v["accepted"], [c for c in v["checks"] if c["ok"] is False]
    got = oks(v)
    assert [got[c] for c in TICKET_CODES] == [True, None, True, True, True, True, True]  # T02 is the Worker's
    assert got["M01"] is True
    # the command line has no YouTube lookup: E01 and E02 are unrun there (the site sends an unrun check to review)
    assert got["E01"] is None and got["E02"] is None


def test_with_the_jobs_youtube_lookups_only_the_sites_own_checks_stay_unrun(world, capsys):
    r = world.replay(fixture_run(world, "src"), "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    v = job_with_youtube(world, bdir, world.site.ticket_doc(r.ticket["id"]))
    assert v.accepted and v.flags == []
    assert {c.code for c in v.checks if c.ok is not True} == {"T02", "X07"}  # X07: no verified reference passed


def test_the_bundles_video_code_is_the_tickets(world, capsys):
    r = world.replay(fixture_run(world, "src"), "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
    nonce = world.site.ticket_doc(r.ticket["id"])["nonce"]
    assert env["video_code"] == ticket_hash.ticket_video_code(nonce)
    assert ticket_hash.ticket_video_code("0" * 32) == "T-hhgrrqk6"  # the vector the site's TS asserts too


def test_a_run_moved_to_another_time_replays_and_validates(world, capsys):
    """run_local.py's path against a real site: the copy's times moved to "now" (shift_times), then played back on
    that clock. Here "now" is a fixed time, so the test is deterministic."""
    src = fixture_run(world, "src")
    before = cr.run_start(src)
    delta = cr.shift_to(src, 1_800_000_000.0)
    assert delta > 0 and cr.run_start(src) == pytest.approx(before + delta)
    r = world.replay(src, "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(r.ticket["id"]), capsys)
    assert rc == 0 and oks(v)["T05"] is True, [c for c in v["checks"] if c["ok"] is False]


# ------------------------------------------------------------------------------------------------ negatives


def test_one_byte_changed_in_a_packed_stream_is_rejected(world, capsys):
    r = world.replay(fixture_run(world, "src"), "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    flip_byte(bdir / ticket_hash.FACTS, 10)
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(r.ticket["id"]), capsys)
    assert rc == 1 and not v["accepted"]
    assert oks(v)["F02"] is False, [c for c in v["checks"] if c["ok"] is False]


def test_one_byte_changed_in_the_run_dir_before_pack_fails_the_beats(world, capsys):
    """An edit made before packing (after the run): pack signs the edited files, so the bundle is self-consistent,
    but the site's beats were sent over the lines as played. The job rejects it; so does the panel, from the end the
    run's own ticket.json kept (T03)."""
    r = world.replay(fixture_run(world, "src"), "run")
    flip_byte(r.run_dir / ticket_hash.FACTS, 10)
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(r.ticket["id"]), capsys)
    assert rc == 1 and oks(v)["T04"] is False
    panel = validate.validate(bdir, release(world), where="panel", local_end=r.ticket["end"])
    assert not panel.accepted and "T03" in panel.failed


def test_the_ticket_of_another_run_is_rejected(world, capsys):
    """Run B's ticket.json put beside run A: pack signs A under B's nonce, but the site's beats are B's lines."""
    other = fixture_run(world, "other-src")
    cr.shift_times(other, 3600)  # another run of the same cell an hour later: other bytes, other times
    b = world.replay(other, "other")
    a = fixture_run(world, "a")
    (a / tickets.TICKET_FILE).write_bytes((b.run_dir / tickets.TICKET_FILE).read_bytes())
    bdir = pack_cli(a, world.tmp / "out", capsys)
    assert json.loads((bdir / bundle.ENVELOPE).read_bytes())["ticket"]["id"] == b.ticket["id"]
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(b.ticket["id"]), capsys)
    assert rc == 1 and oks(v)["T04"] is False
    panel = validate.validate(bdir, release(world), where="panel", local_end=b.ticket["end"])
    assert "T03" in panel.failed  # the end B reported is not A's files


def test_a_reused_ticket_is_the_sites_to_catch_unless_the_run_differs(world, capsys):
    """One ticket, two submissions. The same run packed twice gives two bundles the validator accepts alike (it holds
    no state): reuse across submissions is T02, the Worker's ("no other reserving submission holds it"), and the same
    archive twice is the site's 409. The ticket reused on any other run fails T04 here."""
    r = world.replay(fixture_run(world, "src"), "run")
    doc = world.site.ticket_doc(r.ticket["id"])
    first = pack_cli(r.run_dir, world.tmp / "out1", capsys)
    second = pack_cli(r.run_dir, world.tmp / "out2", capsys)
    for bdir in (first, second):
        rc, v = validate_cli(world, bdir, doc, capsys)
        assert rc == 0 and oks(v)["T02"] is None
        assert detail(v, "T02") == "the site checks this at the verdict"
    rerun = fixture_run(world, "rerun")
    cr.shift_times(rerun, 7200)
    (rerun / tickets.TICKET_FILE).write_bytes((r.run_dir / tickets.TICKET_FILE).read_bytes())
    rc, v = validate_cli(world, pack_cli(rerun, world.tmp / "out3", capsys), doc, capsys)
    assert rc == 1 and oks(v)["T04"] is False


def test_no_ticket_goes_to_review_not_reject(world, capsys):
    bdir = pack_cli(fixture_run(world, "plain"), world.tmp / "out", capsys)
    env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
    assert "ticket" not in env and "video_code" not in env
    rc, v = validate_cli(world, bdir, None, capsys)
    assert rc == 0 and v["accepted"]
    assert [oks(v)[c] for c in TICKET_CODES] == [None] * 7  # every null sends the submission to review
    assert detail(v, "T01") == validate.NO_TICKET


@pytest.mark.parametrize(("base_model", "ok"), [("claude-opus-5-5", False), ("gpt-6-luna", True)])
def test_a_declared_base_model_the_log_does_not_show_flags_m01(world, capsys, base_model, ok):
    r = world.replay(fixture_run(world, "src"), "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    pack.add_declared(bdir.parent, {"name": "My tuned Luna", "base_model": base_model, "link": "https://example.org/m"})
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(r.ticket["id"]), capsys)
    assert rc == 0 and v["accepted"]  # a flag: the site sends it to review, it is not rejected
    assert oks(v)["M01"] is ok
    assert ("model_mismatch" in v["flags"]) is not ok
    if not ok:
        assert detail(v, "M01").endswith("Next: submit the run as it was logged, or correct --base-model.")


def test_a_run_whose_log_names_two_models_is_shown_mixed(world, capsys):
    src = fixture_run(world, "src")
    session = next((src / "pi-sessions").glob("*.jsonl"))
    rows = [json.loads(line) for line in session.read_text(encoding="utf-8").splitlines()]
    answers = [r for r in rows if r.get("type") == "message"]
    for r in answers[::3]:
        r["message"]["model"] = "gpt-6-1-sol"
    session.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    r = world.replay(src, "run")
    bdir = pack_cli(r.run_dir, world.tmp / "out", capsys)
    ident = json.loads((bdir / bundle.ENVELOPE).read_bytes())["model_identity"]
    n_sol = len(answers[::3])
    assert ident["mixed"] is True and ident["model_ids"] == {"gpt-6-1-sol": n_sol, "gpt-6-luna": len(answers) - n_sol}
    assert ident == model_identity.extract(r.run_dir)
    rc, v = validate_cli(world, bdir, world.site.ticket_doc(r.ticket["id"]), capsys)
    assert rc == 0 and oks(v)["M01"] is True  # mixed is shown, not rejected
    assert detail(v, "M01").startswith("mixed: ")
