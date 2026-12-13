# pyright: basic
"""The community arena's refusal and error paths: the release file's checks, seats, budget and play.py exits, the
pack's and the validator's refusals (each check R01-R11 failing on its own), and `bg3bench arena` / `bg3bench submit`
when a step can't go on. Offline, on the synthetic matches of test_community_arena."""

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_community_arena import (  # pyright: ignore[reportMissingImports]
    FLASH,
    HAIKU,
    PAIRING,
    REL,
    REPO,
    SEED,
    FakeArenaSite,
    answer,
    checks,
    fake_render,
    make_match,
    minimal_mp4,
    packed,
    pairing_setup,
    server_ticket,
)

from bg3bench import arena_play, arena_submit, cli, community_arena, matrix, tickets
from bg3bench.serve.panel import PanelError
from bg3bench.submission import arena_pack, arena_validate, bundle, pack, validate

# ------------------------------------------------------------------------------------------------------ release


def test_an_edited_arena_file_is_not_the_released_one(tmp_path):
    shutil.copy(REL.arena_path(), tmp_path / REL.arena_path().name)
    (tmp_path / REL.arena_path().name).write_text(REL.arena_path().read_text() + " ")
    with pytest.raises(community_arena.ArenaReleaseError, match="sha256 differs"):
        REL.arena(tmp_path)
    with pytest.raises(community_arena.ArenaReleaseError, match="is not one of"):
        REL.arena_for_seed(REL.seeds().stop)


def test_load_refuses_a_missing_or_unreadable_file(tmp_path):
    with pytest.raises(community_arena.ArenaReleaseError):
        community_arena.load(tmp_path / "none.json")
    (tmp_path / "bad.json").write_text("{")
    with pytest.raises(community_arena.ArenaReleaseError):
        community_arena.load(tmp_path / "bad.json")
    (tmp_path / "run.json").write_text(json.dumps({"kind": "bg3bench.release"}))
    with pytest.raises(community_arena.ArenaReleaseError, match="community true"):
        community_arena.load(tmp_path / "run.json")


def _edited(**kw):
    doc = json.loads(json.dumps(REL.doc))
    for k, v in kw.items():
        doc[k] = v
    return doc


@pytest.mark.parametrize(
    ("doc", "why"),
    [
        ([], "not a JSON object"),
        (_edited(arena="other"), "arenas has no other"),
        (_edited(pins={**REL.pins, "code_sha1": None}), "pins.code_sha1 missing"),
        (_edited(seeds={"base": 1, "count": 0}), "seeds needs"),
        (_edited(players={FLASH: {"digest": "d", "sides": {"A": {}}}}), f"players.{FLASH} needs"),
        (_edited(max_cost_per_match=0), "max_cost_per_match must be > 0"),
    ],
)
def test_errors_names_what_a_release_file_lacks(doc, why):
    assert any(why in e for e in community_arena.errors(doc)), community_arena.errors(doc)
    assert community_arena.errors(REL.doc) == []
    no_players = {k: v for k, v in REL.doc.items() if k != "players"}
    assert community_arena.errors(no_players) == ["no players"]


def test_side_served_refuses_a_side_the_client_setup_couldnt_serve(monkeypatch):
    monkeypatch.setattr("bg3harness.client_setup.run_files", lambda *a, **k: {"manifest": {"error": "no tools"}})
    with pytest.raises(community_arena.ArenaReleaseError, match="side A: no tools"):
        community_arena.side_served(REL.arena(), "A", REPO / "profiles/deepseek-flash.toml", REPO, {}, None)


def test_digests_are_this_checkouts_profiles_and_the_base_env_has_no_bg3ai_vars(monkeypatch, capsys):
    """The release's digests are the profiles' as this checkout has them (a re-pin recomputes them with `digests`)."""
    seen = []

    def served(arena_doc, s, path, repo, environ, dump):
        seen.append(dict(environ))
        return {"side": s}

    monkeypatch.setattr(community_arena, "side_served", served)
    got = community_arena.digests(REL, REPO, {"BG3AI_RUNTIME": "x", "PATH": "/bin"})
    assert {p: e["digest"] for p, e in got.items()} == {p: e["digest"] for p, e in REL.players.items()}
    assert got[FLASH]["sides"] == {"A": {"side": "A"}, "B": {"side": "B"}}
    assert all(env == {"PATH": "/bin"} for env in seen)
    monkeypatch.setattr(community_arena, "digests", lambda rel, repo, environ: {"p": 1})
    assert community_arena.main(["digests"]) == 0 and json.loads(capsys.readouterr().out) == {"p": 1}


def test_digests_command_says_why_a_release_file_wont_load(tmp_path, capsys):
    assert community_arena.main(["digests", "--release", str(tmp_path / "none.json")]) == 1
    assert "none.json" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------- seats, play


def test_seat_refuses_an_unreadable_profile_and_names_one_outside_the_repo_by_its_path(tmp_path):
    (tmp_path / "bad.toml").write_text("not = [toml")
    with pytest.raises(arena_play.ArenaPlayError, match="bad.toml"):
        arena_play.seat(str(tmp_path / "bad.toml"), REL, REPO)
    outside = tmp_path / "deepseek-flash.toml"
    shutil.copy(REPO / "profiles/deepseek-flash.toml", outside)
    s = arena_play.seat(str(outside), REL, REPO)
    assert s.player == FLASH and s.profile == str(outside)


def test_the_budget_rule_reads_runtime_budget_json(tmp_path):
    scripted = arena_play.seat("scripted", REL, REPO, plumbing=True)
    flash = arena_play.seat("profiles/deepseek-flash.toml", REL, REPO)
    assert arena_play.budget_refusal((scripted, scripted), 0.6, tmp_path) is None
    assert arena_play.budget_refusal((scripted, flash), 0.6, tmp_path) == (
        f"a paid side needs a global budget with $1.20 left (a pairing's two matches, 2 x $0.6): write "
        f'{{"cap": 1.20, "spent": 0}} to {tmp_path / "budget.json"}'
    )
    (tmp_path / "budget.json").write_text("{")
    assert arena_play.budget_refusal((flash, scripted), 0.6, tmp_path)


def test_a_scripted_pairing_passes_no_money_cap(tmp_path):
    scripted = arena_play.seat("scripted", REL, REPO, plumbing=True)
    mr = arena_play.MatchRun(REL, REPO, tmp_path, tmp_path / "p", environ={})
    cmd = mr.command({"A": scripted, "B": scripted, "name": "p~m1"}, tmp_path / "a.json")
    assert "--max-cost" not in cmd and cmd[cmd.index("--a") + 1] == "scripted"


def test_result_of_play_py_exits(tmp_path):
    assert arena_play.result_of(2, tmp_path).refused
    gone = arena_play.result_of(1, tmp_path)
    assert not gone.valid and str(gone.invalid_reason).startswith("harness_failure")
    (tmp_path / "arena.json").write_text(json.dumps({"costs": {"A": 0.1, "B": None}, "end": None}))
    r = arena_play.result_of(1, tmp_path)
    assert r.invalid_reason == "harness_failure: the match has no end" and r.cost_usd == 0.1


def test_end_reasons_of_a_refused_or_unexplained_match():
    assert arena_play.arena_reason(arena_play.result_of(2, Path("/nonexistent"))) == "refused"
    assert arena_play.arena_reason(matrix.RunResult("m", False, False, 0.0, "", True)) == "error"


def test_an_answer_that_isnt_a_ticket_and_a_pairing_dir_in_use(tmp_path):
    t, _, _, x, y, runtime = pairing_setup(tmp_path, [], [])
    assert t.accept({"id": "nope"}, {}) == "the site's answer isn't a ticket"
    (runtime / "sessions" / "p").mkdir()
    (runtime / "sessions" / "p" / "pairing.json").write_text("{}")
    with pytest.raises(arena_play.ArenaPlayError, match="holds a pairing already"):
        arena_play.play_pairing(t, x, y, "p", say=lambda m: None)


# ---------------------------------------------------------------------------------------------------------- pack


def test_pack_refuses_what_isnt_a_finished_match_or_a_second_bundle(tmp_path):
    with pytest.raises(pack.PackError, match="not a match dir"):
        arena_pack.pack_match(tmp_path / "none", tmp_path / "o", REL)
    (tmp_path / "empty").mkdir()
    with pytest.raises(pack.PackError, match="not a finished match"):
        arena_pack.pack_match(tmp_path / "empty", tmp_path / "o", REL)
    m, _ = packed(tmp_path)
    with pytest.raises(pack.PackError, match="already holds a bundle"):
        arena_pack.pack_match(m, tmp_path / "out", REL)


def test_pack_refuses_another_arena_and_sides_other_than_the_tickets(tmp_path):
    m = make_match(tmp_path / "m")
    doc = json.loads((m / "arena.json").read_text())
    (m / "arena.json").write_text(json.dumps({**doc, "arena": "other"}))
    with pytest.raises(pack.PackError, match="arena 'other' is not"):
        arena_pack.pack_match(m, tmp_path / "o1", REL)
    (m / "arena.json").write_text(json.dumps(doc))
    t = json.loads((m / "ticket.json").read_text())
    t["cell"]["side_b"] = FLASH
    (m / "ticket.json").write_text(json.dumps(t))
    with pytest.raises(pack.PackError, match="aren't the ticket's"):
        arena_pack.pack_match(m, tmp_path / "o2", REL)


def test_pack_and_render_refuse_the_size_caps(tmp_path, monkeypatch):
    m = make_match(tmp_path / "m")
    monkeypatch.setattr(pack, "size_problems", lambda files: ["too big"])
    with pytest.raises(pack.PackError, match="too big"):
        arena_pack.pack_match(m, tmp_path / "o", REL)
    monkeypatch.undo()
    p = arena_pack.pack_match(m, tmp_path / "o", REL)
    rdir = tmp_path / "r"
    rdir.mkdir()
    (rdir / "render.json").write_text(json.dumps({"run_hash": "0" * 64}))
    with pytest.raises(pack.PackError, match="another run_hash"):
        arena_pack.add_render(rdir, tmp_path / "o")
    (rdir / "render.json").write_text(json.dumps({"run_hash": p.envelope["run_hash"]}))
    monkeypatch.setattr(pack, "size_problems", lambda files: ["too big"])
    with pytest.raises(pack.PackError, match="too big"):
        arena_pack.add_render(rdir, tmp_path / "o")
    monkeypatch.undo()
    arena_pack.add_render(rdir, tmp_path / "o")
    with pytest.raises(pack.PackError, match="already holds a render"):
        arena_pack.add_render(rdir, tmp_path / "o")


def test_a_plumbing_side_is_not_checked_for_the_releases_prompt(tmp_path):
    m = make_match(tmp_path / "m", "scripted/none", FLASH)
    p = arena_pack.pack_match(m, tmp_path / "o", REL, plumbing=True)
    assert p.envelope["plumbing"] is True and p.envelope["players"]["A"] == "scripted/none"


# ----------------------------------------------------------------------------------------------------- validate


def full(tmp_path, **kw):
    """A packed match with its render and video: what the job gets. Returns (bundle dir, the site's ticket)."""
    _, p = packed(tmp_path, **kw)
    rdir = tmp_path / "render"
    rdir.mkdir()
    (rdir / "render.json").write_text(json.dumps({"run_hash": p.envelope["run_hash"], "video_start": 0,
        "video_end": 60.0, "events": [{"file": "A.events.jsonl", "seq": 0, "at_s": 10.0}]}))  # fmt: skip
    (rdir / "evidence.mp4").write_bytes(minimal_mp4(60))
    arena_pack.add_render(rdir, tmp_path / "out")
    p = arena_pack.add_video(rdir, tmp_path / "out", "https://youtu.be/abcdefghijk")
    return p.bundle_dir, server_ticket(p.bundle_dir)


def job(bdir, ticket, **kw):
    v = arena_validate.validate(bdir, REL, where="job", ticket=ticket, duration_s=60.0, **kw)
    return checks(v), v


def set_env(bdir, **kw):
    env = json.loads((bdir / "bundle.json").read_bytes()) | kw
    (bdir / "bundle.json").write_bytes(bundle.canonical_bytes(env))


def relist(bdir):
    env = json.loads((bdir / "bundle.json").read_bytes())
    names = [p.name for p in sorted(bdir.iterdir()) if p.name != "bundle.json"]
    env["files"] = [{"name": n, "sha256": bundle.sha256_bytes((bdir / n).read_bytes()),
                     "bytes": len((bdir / n).read_bytes())} for n in names]  # fmt: skip
    env["run_hash"] = arena_pack.run_hash({p.name: p.read_bytes() for p in bdir.iterdir()})
    (bdir / "bundle.json").write_bytes(bundle.canonical_bytes(env))


def test_a_full_bundle_passes_every_check_in_the_job(tmp_path):
    bdir, ticket = full(tmp_path)
    c, v = job(bdir, ticket)
    assert v.accepted and all(c[f"R{i:02d}"][0] for i in range(1, 12)), c


def test_r01_the_listing_sizes_and_required_files(tmp_path, monkeypatch):
    bdir, ticket = full(tmp_path)
    env = json.loads((bdir / "bundle.json").read_bytes())
    set_env(bdir, files=env["files"][1:])
    assert job(bdir, ticket)[0]["R01"] == (False, "the files differ from bundle.json's list")
    set_env(bdir, files=[{**f, "bytes": f["bytes"] + 1} for f in env["files"]])
    assert "size or sha256 differs" in job(bdir, ticket)[0]["R01"][1]
    set_env(bdir, files=env["files"])
    monkeypatch.setattr(pack, "size_problems", lambda files: ["too big"])
    assert job(bdir, ticket)[0]["R01"] == (False, "too big")
    monkeypatch.undo()
    (bdir / "grade.json").unlink()
    relist(bdir)
    assert job(bdir, ticket)[0]["R01"] == (False, "missing grade.json")


def test_r01_without_a_readable_bundle_json(tmp_path):
    bdir, ticket = full(tmp_path)
    (bdir / "bundle.json").write_text("[]")
    c, v = job(bdir, ticket)
    assert c["R01"] == (False, "no readable bundle.json") and not v.accepted


def test_r02_canonical_form_schema_and_run_hash(tmp_path):
    bdir, ticket = full(tmp_path)
    env = json.loads((bdir / "bundle.json").read_bytes())
    (bdir / "bundle.json").write_text(json.dumps(env, indent=2))
    assert job(bdir, ticket)[0]["R02"] == (False, "bundle.json isn't in canonical form")
    set_env(bdir, run_hash="0" * 64)
    assert job(bdir, ticket)[0]["R02"] == (False, "run_hash doesn't recompute from the record files")
    set_env(bdir, run_hash=env["run_hash"], match=3)
    assert job(bdir, ticket)[0]["R02"][1].startswith("bundle.json: ")


def test_r03_finds_a_literal_left_in_a_file(tmp_path):
    bdir, ticket = full(tmp_path)
    assert job(bdir, ticket, literals=["side A 0"])[0]["R03"][0] is False


def test_r04_release_arena_and_seed(tmp_path):
    bdir, ticket = full(tmp_path)
    env = json.loads((bdir / "bundle.json").read_bytes())
    set_env(bdir, arena_sha256="0" * 64)
    assert job(bdir, ticket)[0]["R04"] == (False, "arena_sha256 is not the release's")
    set_env(bdir, arena_sha256=env["arena_sha256"], seed=REL.seeds().stop)
    assert "is not one of the release's" in job(bdir, ticket)[0]["R04"][1]
    set_env(bdir, seed=SEED + 1)
    assert job(bdir, ticket)[0]["R04"] == (False, "arena.json's arena or seed differs from bundle.json's")
    set_env(bdir, seed=SEED, release="community-arena-v9")
    assert "is not community-arena-v1" in job(bdir, ticket)[0]["R04"][1]


def test_r05_r06_pins_versions_and_players(tmp_path):
    bdir, ticket = full(tmp_path)
    env = json.loads((bdir / "bundle.json").read_bytes())
    set_env(bdir, versions={**env["versions"], "code_sha1": "0" * 40})
    assert job(bdir, ticket)[0]["R05"] == (False, "bundle.json's versions differ from arena.json's pins")
    set_env(bdir, versions=env["versions"], players={"A": HAIKU, "B": FLASH})
    c = job(bdir, ticket)[0]
    assert c["R06"] == (False, "arena.json's players differ from bundle.json's") and c["R07"][0] is False
    set_env(bdir, players=env["players"])
    doc = json.loads((bdir / "arena.json").read_bytes())
    doc["pins"]["mod"]["sha1"] = "0" * 40
    doc["sides"]["B"]["digest"] = "0" * 64
    (bdir / "arena.json").write_text(json.dumps(doc))
    relist(bdir)
    c = job(bdir, ticket)[0]
    assert c["R05"][0] is False and "profile digest differs" in c["R06"][1]


def test_r09_torn_lines_counts_root_and_ticket_id(tmp_path):
    bdir, ticket = full(tmp_path)
    env = json.loads((bdir / "bundle.json").read_bytes())
    t = env["ticket"]
    set_env(bdir, ticket={**t, "lines": {**t["lines"], "facts.jsonl": 1}})
    assert job(bdir, ticket)[0]["R09"] == (False, "the ticket's line counts differ from the files")
    set_env(bdir, ticket={**t, "root": "0" * 64})
    assert job(bdir, ticket)[0]["R09"] == (False, "the root doesn't recompute from the files")
    set_env(bdir, ticket=t, ticket_id="00000000-0000-4000-8000-000000000000")
    assert job(bdir, ticket)[0]["R09"] == (False, "ticket_id or video_code isn't the ticket's")
    set_env(bdir, ticket_id=env["ticket_id"])
    (bdir / "rolls.jsonl").write_bytes(b'{"torn": 1}')
    relist(bdir)
    assert job(bdir, ticket)[0]["R09"] == (False, "bytes after the last complete line of rolls.jsonl")


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (lambda t: None, "the site holds no such ticket"),
        (lambda t: t | {"nonce": "cd" * 32}, "the nonce isn't the server's"),
        (lambda t: t | {"pairing": "00000000-0000-4000-8000-000000000000"}, "another pairing"),
        (lambda t: t | {"side_a": HAIKU}, "the server's ticket names other players"),
        (lambda t: t | {"beats": []}, "the server holds no beats for this ticket"),
        (lambda t: t | {"beats": [{**t["beats"][0], "l": {"A.jsonl": 1}}]}, "isn't an arena stream: A.jsonl"),
        (lambda t: t | {"beats": [{**t["beats"][0], "l": {"facts.jsonl": 10_000}}]}, ""),
        (lambda t: t | {"beats": [t["beats"][1], t["beats"][0]]}, "the line count fell"),
        (lambda t: t | {"beats": [{**t["beats"][0], "r": "0" * 64}, t["beats"][1]]}, "the root doesn't recompute"),
        (lambda t: t | {"beats": [{**t["beats"][0], "e": True}]}, "the end's root isn't the bundle's"),
        (lambda t: t | {"beats": [t["beats"][0]]}, "the server holds no end for this ticket"),
    ],
)
def test_r10_the_servers_ticket_against_the_files(tmp_path, edit, why):
    bdir, ticket = full(tmp_path)
    ok, detail = job(bdir, edit(ticket))[0]["R10"]
    assert ok is False and why in detail


def test_r11_render_missing_another_run_and_unknown_events(tmp_path):
    bdir, ticket = full(tmp_path)
    render = json.loads((bdir / "render.json").read_bytes())
    (bdir / "render.json").write_text(json.dumps({**render, "events": [{"file": "A.events.jsonl", "seq": 99}]}))
    relist(bdir)
    assert job(bdir, ticket)[0]["R11"] == (False, "1 render events not in the events logs")
    (bdir / "render.json").write_text(json.dumps({**render, "run_hash": "0" * 64}))
    relist(bdir)
    env = json.loads((bdir / "bundle.json").read_bytes())
    assert job(bdir, ticket)[0]["R11"] == (False, "render.json was made for another run (run_hash)")
    (bdir / "render.json").unlink()
    relist(bdir)
    assert job(bdir, ticket)[0]["R11"] == (False, "render.json missing")
    assert env["video"]["youtube_id"] == "abcdefghijk"


def test_a_check_that_crashes_on_a_malformed_bundle_fails_and_names_why(tmp_path, monkeypatch):
    bdir, ticket = full(tmp_path)

    def boom(*a):
        raise KeyError("x")

    monkeypatch.setattr(arena_validate, "r04_release", boom)
    assert job(bdir, ticket)[0]["R04"] == (False, "unreadable: KeyError: 'x'")


def test_the_validator_command_runs_in_process_and_refuses_an_unusable_release(tmp_path, capsys):
    bdir, ticket = full(tmp_path)
    t = tmp_path / "server-ticket.json"
    t.write_text(json.dumps(ticket))
    argv = [str(bdir), "--where", "job", "--ticket", str(t), "--video-duration-s", "60"]
    assert validate.main([*argv, "--release", str(community_arena.release_path())]) == 0
    assert json.loads(capsys.readouterr().out)["accepted"] is True
    assert validate.main([*argv, "--release", str(tmp_path / "none.json")]) == 2
    assert "no usable arena release file" in capsys.readouterr().err
    set_env(bdir, seed=SEED + 1)
    assert validate.main([*argv, "--release", str(community_arena.release_path())]) == 1


def test_kind_of_a_dir_without_a_readable_bundle_json(tmp_path):
    assert validate._kind(tmp_path) is None
    (tmp_path / "bundle.json").write_text("[1]")
    assert validate._kind(tmp_path) is None


# -------------------------------------------------------------------------------------------------------- submit


def test_the_bundler_turns_pack_errors_into_panel_errors(tmp_path):
    b = arena_submit.ArenaSubmission(REL)
    with pytest.raises(PanelError):
        b.pack(tmp_path / "none", tmp_path / "o", attempt=0, unsubmitted_valid=0, literals=[])
    (tmp_path / "out" / "bundle").mkdir(parents=True)
    (tmp_path / "out" / "bundle" / "bundle.json").write_text("{}")
    (tmp_path / "out" / "bundle" / "render.json").write_text("{}")
    with pytest.raises(PanelError):
        b.add_render(tmp_path, tmp_path / "out", literals=[])
    _, p = packed(tmp_path / "m")
    rdir = tmp_path / "r"
    rdir.mkdir()
    (rdir / "render.json").write_text(json.dumps({"run_hash": p.envelope["run_hash"]}))
    (rdir / "evidence.mp4").write_bytes(minimal_mp4(60))
    b.add_render(rdir, tmp_path / "m" / "out", literals=[])
    with pytest.raises(PanelError):
        b.add_video(rdir, tmp_path / "m" / "out", youtube="not a video")


def test_the_arena_site_reads_a_submissions_status_and_refuses_a_bad_id():
    sent = []

    class R:
        status = 200

        def __init__(self):
            self.headers = {}

        def read(self):
            return b'{"status": "queued"}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    site = arena_submit.ArenaSite("https://x.example", urlopen=lambda req, timeout=None: sent.append(req) or R())
    assert site.get_submission("tok", "sub-1") == (200, {"status": "queued"})
    assert sent[0].full_url == "https://x.example/api/community-arena/submissions/sub-1"
    with pytest.raises(PanelError, match="bad submission id"):
        site.get_submission("tok", "../x")


def test_videos_refuse_a_match_that_isnt_there_and_plain_urls_for_a_pairing(tmp_path):
    one = [tmp_path / "p~m1"]
    two = [tmp_path / "p~m1", tmp_path / "p~m2"]
    assert arena_submit.videos(["u"], one) == {one[0]: "u"}
    with pytest.raises(ValueError, match="no match m2 here"):
        arena_submit.videos(["m2=u"], one)
    with pytest.raises(ValueError, match="takes --video m1="):
        arena_submit.videos(["u"], two)


def pairing_dir(tmp_path, played=(1, 2)):
    sessions = tmp_path / "runtime" / "sessions"
    for i in played:
        a, b = (FLASH, HAIKU) if i == 1 else (HAIKU, FLASH)
        make_match(sessions / f"p~m{i}", a, b, match=i)
    (sessions / "p").mkdir(parents=True)
    (sessions / "p" / "pairing.json").write_text(json.dumps({"schema": arena_play.PAIRING_SCHEMA, "release": REL.name,
        "pairing": PAIRING, "seed": SEED, "players": {"X": FLASH, "Y": HAIKU}, "matches": {"m1": "p~m1", "m2": "p~m2"}}))  # fmt: skip
    return sessions


def deps_for(tmp_path, *, token=True, site: str | None = "http://127.0.0.1:8787", render=fake_render, arena_site=None):
    cfg = tmp_path / "cfg"
    cfg.mkdir(exist_ok=True)
    if token:
        (cfg / "site-token").write_text("tok")
    env = {"BG3BENCH_CONFIG_DIR": str(cfg)} | ({"BG3BENCH_SITE": site} if site else {})
    sites = {}
    return sites, cli.Deps(
        render=render,
        arena_site=arena_site or (lambda base, tid: sites.setdefault(tid, FakeArenaSite(tid))),
        environ=env,
        ticket_site=lambda base, env: tickets.Site(base, urlopen=lambda *a, **k: (_ for _ in ()).throw(OSError())),
    )


def submit(tmp_path, deps, *args):
    out = io.StringIO()
    rc = cli.main(["submit", *map(str, args), "--repo", str(tmp_path)], deps=deps, out=out)
    return rc, out.getvalue()


URL1, URL2 = "m1=https://youtu.be/abcdefghijk", "m2=https://youtu.be/bbcdefghijk"


def test_submit_one_match_says_submit_the_other_then_shows_the_status(tmp_path):
    sessions = pairing_dir(tmp_path)
    sites, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 0
    rc, out = submit(tmp_path, deps, sessions / "p", "--video", URL1)
    assert rc == 0 and "Submit the other match too" in out and len(sites) == 1
    rc, out = submit(tmp_path, deps, sessions / "p~m1")
    assert rc == 0 and "p~m1: submitted (sub-1)" in out


def test_submit_dry_run_and_without_a_token(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))
    sites, deps = deps_for(tmp_path, token=False, site=None)
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    rc, out = submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk", "--dry-run")
    assert rc == 0 and "dry run, nothing was uploaded" in out and "files would leave this machine" in out
    rc, _ = submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")
    assert rc == 1 and "no site token or site URL" in capsys.readouterr().err and not sites


def test_python_m_bg3bench_cli_prints_an_arena_refusal_without_a_traceback(tmp_path):
    """`python -m bg3bench.cli` runs cli.py as __main__, a second copy of the module: arena_submit raised the
    imported bg3bench.cli's Refused, which __main__'s main didn't catch, so every arena refusal was a traceback."""
    sessions = pairing_dir(tmp_path, played=())
    src = str(Path(cli.__file__).resolve().parents[1])  # this checkout's bg3bench, not an installed one
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([src, *filter(None, [os.environ.get("PYTHONPATH")])])}
    env[tickets.CONFIG_ENV] = str(tmp_path / "cfg")
    out = subprocess.run(
        [sys.executable, "-m", "bg3bench.cli", "submit", str(sessions / "p")],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    assert (out.returncode, out.stdout) == (1, "")
    assert out.stderr == f"error: {sessions / 'p'} has no played match\nnext: play one with bg3bench arena --pair\n"


def test_submit_refusals(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=())
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    assert "has no played match" in capsys.readouterr().err
    sessions = pairing_dir(tmp_path / "b")
    assert submit(tmp_path, deps, sessions / "p", "--video", "https://youtu.be/abcdefghijk")[0] == 1
    assert "a pairing takes --video m1=" in capsys.readouterr().err
    (sessions / "p~m1" / "ticket.json").unlink()
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 1
    assert "only ticketed matches are submitted" in capsys.readouterr().err


V1 = arena_play.PAIRING_SCHEMA
PAIRING_TEXT = json.dumps({"schema": V1, "matches": {"m1": "p~m1", "m2": "p~m2"}})


@pytest.mark.parametrize(
    "text, found",
    [
        (json.dumps({"schema": "bg3bench.arena_pairing.v0", "matches": {}}), "a 'bg3bench.arena_pairing.v0' file"),
        (json.dumps({"matches": {}}), "a JSON object with no schema"),
        (PAIRING_TEXT[:30], "not JSON (Unterminated string"),
        ("not json", "not JSON (Expecting value"),
        ("", "not JSON (Expecting value"),
        (json.dumps(["p~m1", "p~m2"]), "a JSON array, not an object"),
        (json.dumps({"schema": V1}), f"a {V1} file without its matches"),
        (json.dumps({"schema": V1, "matches": ["p~m1"]}), f"a {V1} file without its matches"),
        (json.dumps({"schema": V1, "matches": {"m1": 1}}), f"a {V1} file without its matches"),
    ],
)
def test_submit_refuses_a_pairing_json_it_cant_read_and_says_what_it_found(tmp_path, capsys, text, found):
    sessions = pairing_dir(tmp_path)
    (sessions / "p" / "pairing.json").write_text(text, encoding="utf-8")
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    err = capsys.readouterr().err
    assert err.startswith(f"error: {sessions / 'p' / 'pairing.json'} is {found}")
    assert f"bg3bench submit reads a {V1} pairing.json, as bg3bench arena --pair writes it" in err
    assert "\nnext: submit one played match folder instead (p~m1, p~m2 beside it)" in err
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0  # the next: step works without the pairing.json


def test_submit_refuses_a_pairing_json_that_isnt_utf8(tmp_path, capsys):
    sessions = pairing_dir(tmp_path)
    (sessions / "p" / "pairing.json").write_bytes(b"\xff\xfe{}")
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    assert "pairing.json is not JSON (" in capsys.readouterr().err


def test_submit_says_a_pairing_json_it_cant_open_is_not_readable(tmp_path, capsys, monkeypatch):
    # review-191 F2: a file it can't open (permissions) was reported as "not JSON"
    sessions = pairing_dir(tmp_path)
    real = Path.read_text

    def denied(self, *a, **k):
        if self.name == "pairing.json":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", denied)
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    err = capsys.readouterr().err
    assert "pairing.json is not readable ([Errno 13] Permission denied" in err
    assert "not JSON" not in err


def test_the_next_step_names_only_the_match_folders_beside_it(tmp_path, capsys):
    # review-191 F3: next: named p~m2 when only p~m1 was played
    sessions = pairing_dir(tmp_path, played=(1,))
    (sessions / "p" / "pairing.json").write_text("not json", encoding="utf-8")
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    assert "\nnext: submit one played match folder instead (p~m1 beside it)" in capsys.readouterr().err
    (sessions / "p~m1").rename(sessions / "q~m1")
    assert submit(tmp_path, deps, sessions / "p")[0] == 1
    err = capsys.readouterr().err
    assert "\nnext: play the pairing again from the arena release's tag (no p~m* match folder is beside it)" in err


def test_submit_when_the_render_or_the_video_fails(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))

    def no_ffmpeg(job):
        raise PanelError("ffmpeg not found")

    _, deps = deps_for(tmp_path, render=no_ffmpeg)
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 1
    assert "ffmpeg not found" in capsys.readouterr().err

    def other_run(job):
        fake_render(job)
        (job.out / "render.json").write_text(json.dumps({"run_hash": "0" * 64}))

    _, deps = deps_for(tmp_path, render=other_run)
    assert submit(tmp_path, deps, sessions / "p~m1", "--repack")[0] == 1
    assert "another run_hash" in capsys.readouterr().err
    _, deps = deps_for(tmp_path)
    assert submit(tmp_path, deps, sessions / "p~m1", "--repack")[0] == 0
    assert submit(tmp_path, deps, sessions / "p~m1", "--video", "  ")[0] == 1
    assert "youtube_url must be" in capsys.readouterr().err


def test_submit_when_the_site_refuses_the_upload(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))

    class Refusing(FakeArenaSite):
        def post_submission(self, token, archive):
            return 409, {"error": {"code": "ticket_submitted", "message": "submitted already"}}

    _, deps = deps_for(tmp_path, arena_site=lambda base, tid: Refusing(tid))
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 0
    assert submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")[0] == 1
    assert "409" in capsys.readouterr().err or "submitted already" in capsys.readouterr().err


def test_submit_shows_a_local_rejection_and_the_checks_left_to_the_site(tmp_path, monkeypatch, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))
    _, deps = deps_for(tmp_path)
    no = {"accepted": False, "checks": [{"code": "R05", "ok": False, "severity": "reject", "detail": "pins"},
                                        {"code": "R12", "ok": False, "severity": "flag", "detail": "plumbing"},
                                        {"code": "R10", "ok": None, "detail": "no server data"}]}  # fmt: skip
    monkeypatch.setattr(arena_submit.ArenaSubmission, "validate", lambda self, *a, **k: no)
    rc, out = submit(tmp_path, deps, sessions / "p~m1")
    assert (
        rc == 1
        and "R05 failed: pins" in out
        and "R12 flag: plumbing" in out
        and "(the site's job runs them): R10" in out
    )
    assert "the local validation rejects this match" in capsys.readouterr().err
    monkeypatch.undo()
    assert submit(tmp_path, deps, sessions / "p~m1", "--repack")[0] == 0
    monkeypatch.setattr(arena_submit.ArenaSubmission, "validate", lambda self, *a, **k: no)
    assert submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")[0] == 1


def test_a_run_dir_takes_one_video(tmp_path, capsys):
    run = tmp_path / "run"
    run.mkdir()
    (run / "manifest.json").write_text("{}")
    out = io.StringIO()
    assert cli.main(["submit", str(run), "--video", "u1", "--video", "u2"], deps=cli.Deps(environ={}), out=out) == 1
    assert "a run takes one --video" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------------------- arena


def arena(tmp_path, *args, environ=None, repo=REPO, code=REL.pins["code_sha1"], urlopen=None):
    """bg3bench arena from `repo` whose code digest is `code` (default: the release's, as at its tag)."""
    out = io.StringIO()
    unreachable = urlopen or (lambda *a, **k: (_ for _ in ()).throw(OSError()))
    deps = cli.Deps(
        environ=environ if environ is not None else {"BG3BENCH_SITE": "http://127.0.0.1:1"},
        ticket_site=lambda base, env: tickets.Site(base, urlopen=unreachable),
        code_digest=lambda _repo: code,
    )
    rc = cli.main(["arena", "--repo", str(repo), "--runtime", str(tmp_path), *args], deps=deps, out=out)
    return rc, out.getvalue()


PAIR = ["--pair", "profiles/deepseek-flash.toml", "profiles/deepseek-v4-pro.toml"]


def test_arena_refuses_a_player_the_release_doesnt_allow_and_no_site(tmp_path, capsys):
    assert arena(tmp_path, "--pair", "profiles/deepseek-flash.toml", "scripted")[0] == 1
    assert "plumbing" in capsys.readouterr().err
    assert arena(tmp_path, *PAIR, environ={})[0] == 1
    err = capsys.readouterr().err
    assert "error: no site URL: a community arena match needs a ticket from the site\n" in err
    assert (
        "next: run `bg3bench login --site <address>`, <address> being the site's https:// address, the address your "
        "browser shows on the site\n"
    ) in err


def test_arena_without_a_budget_takes_no_ticket_and_an_unreachable_site_plays_nothing(tmp_path, capsys):
    assert arena(tmp_path, *PAIR, "--out", "p")[0] == 1
    assert "needs a global budget" in capsys.readouterr().err
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    rc, out = arena(tmp_path, *PAIR, "--out", "p")
    assert rc == 2 and "refused, nothing played" in out
    assert not (tmp_path / "sessions" / "p~m1" / "arena.json").exists()


def test_a_dotenv_that_isnt_utf8_and_code_off_the_pin_are_refused_before_the_first_ticket(tmp_path, capsys):
    """Review of #170 (findings 2, 3): both refused the pairing only after its match-1 ticket was taken (each match
    reads .env for the scrub; R05 holds a match's code to the release's pin exactly), and the site counts an open
    ticket as started. Now neither takes a ticket."""
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.2, "spent": 0}))
    (tmp_path / "sessions").mkdir()
    asked = []

    def site(*a, **k):
        asked.append(a)
        raise OSError("no site here")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "profiles").symlink_to(REPO / "profiles")
    (repo / ".env").write_bytes("DEEPSEEK_API_KEY=sk-not-a-real-key\r\n".encode("utf-16"))  # PowerShell 5.1's >
    rc, _ = arena(tmp_path, *PAIR, "--out", "p", repo=repo, urlopen=site)
    err = capsys.readouterr().err
    assert rc == 1 and f"error: {repo / '.env'} is not UTF-8 text" in err and asked == []
    (repo / ".env").unlink()
    rc, _ = arena(tmp_path, *PAIR, "--out", "p", repo=repo, urlopen=site, code="f" * 40)
    err = capsys.readouterr().err
    assert rc == 1 and asked == []
    assert (
        f"error: this checkout's code ({'f' * 40}) is not community-arena-v1's code pin ({REL.pins['code_sha1']})"
        in err
    )
    assert "next: play from the release's tag: git checkout community-arena-v1, then run bg3bench arena again" in err


def test_pack_refuses_a_side_served_other_tools(tmp_path):
    m = make_match(tmp_path / "m")
    doc = json.loads((m / "arena.json").read_text())
    doc["sides"]["A"]["manifest"]["tools"] = {"allowlist_sha256": "0" * 64, "count": 1}
    (m / "arena.json").write_text(json.dumps(doc))
    with pytest.raises(pack.PackError, match="side A: pi/deepseek-flash was served other tools"):
        arena_pack.pack_match(m, tmp_path / "o", REL)


def test_a_submitted_match_shows_its_status_offline_and_says_when_the_site_cant_tell(tmp_path, capsys):
    sessions = pairing_dir(tmp_path, played=(1,))
    _, deps = deps_for(tmp_path)
    submit(tmp_path, deps, sessions / "p~m1")
    assert submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")[0] == 0
    (tmp_path / "cfg" / "site-token").unlink()
    rc, out = submit(tmp_path, deps, sessions / "p~m1")
    assert rc == 0 and "p~m1: submitted (sub-1)" in out

    class Down(FakeArenaSite):
        def get_submission(self, token, sid):
            return 503, {"error": {"code": "down", "message": "the site is down"}}

    _, deps = deps_for(tmp_path, arena_site=lambda base, tid: Down(tid))
    assert submit(tmp_path, deps, sessions / "p~m1")[0] == 1
    assert "try again later" in capsys.readouterr().err


def test_an_accepted_or_errored_match_is_said_as_the_arena_site_has_it_not_as_a_run(tmp_path):
    """AB-13: an accepted arena match is listed on /community-arena, not "On the board", and its pairing counts only
    when both matches are accepted and valid (a plumbing match's never counts); an arena submission's error is final
    (no verdict), not pending."""
    sessions = pairing_dir(tmp_path, played=(1,))
    _, deps = deps_for(tmp_path)
    submit(tmp_path, deps, sessions / "p~m1")
    assert submit(tmp_path, deps, sessions / "p~m1", "--video", "https://youtu.be/abcdefghijk")[0] == 0

    def site_saying(body, at=tmp_path):
        class Said(FakeArenaSite):
            def get_submission(self, token, sid):
                return 200, {"id": sid, "kind": "arena", **body}

        return deps_for(at, arena_site=lambda base, tid: Said(tid))[1]

    rc, out = submit(tmp_path, site_saying({"status": "accepted", "state": "accepted"}), sessions / "p~m1")
    assert rc == 0 and "On the board" not in out
    assert (
        "p~m1: submitted (sub-1), accepted: listed on http://127.0.0.1:8787/community-arena, and its pairing counts "
        "only when both of its matches are accepted and valid." in out
    )
    why = "no verdict after 3 tries"
    rc, out = submit(
        tmp_path, site_saying({"status": "error", "state": "error", "status_reason": why}), sessions / "p~m1"
    )
    assert rc == 0 and f"p~m1: submitted (sub-1), error: the site's check gave no verdict ({why})." in out
    # the site always sends status_reason (null: none, website src/arena/submissions.ts), so an older one doesn't stay
    waiting = {"status": "validating", "state": "pending", "status_reason": None}
    rc, out = submit(tmp_path, site_saying(waiting), sessions / "p~m1")
    assert rc == 0 and "p~m1: submitted (sub-1), Pending." in out  # the other statuses read as before

    # a plumbing match (scripted sides, sent with --plumbing): its bundle says so, also when the status is asked for
    # again without --plumbing
    sessions = tmp_path / "q" / "runtime" / "sessions"
    make_match(sessions / "q~m1", community_arena.SCRIPTED_PLAYER, community_arena.SCRIPTED_PLAYER)
    _, deps = deps_for(tmp_path / "q")
    submit(tmp_path, deps, sessions / "q~m1", "--plumbing")
    rc, out = submit(tmp_path, deps, sessions / "q~m1", "--plumbing", "--video", "https://youtu.be/abcdefghijk")
    assert rc == 0, out
    rc, out = submit(tmp_path, site_saying({"status": "accepted"}, at=tmp_path / "q"), sessions / "q~m1")
    assert rc == 0 and (
        "q~m1: submitted (sub-1), accepted: listed on http://127.0.0.1:8787/community-arena as a plumbing test, never "
        "counted." in out
    )


def test_a_rejection_with_every_check_run_lists_no_unchecked_codes(tmp_path, monkeypatch):
    sessions = pairing_dir(tmp_path, played=(1,))
    _, deps = deps_for(tmp_path)
    no = {"accepted": False, "checks": [{"code": "R05", "ok": False, "severity": "reject", "detail": "pins"}]}
    monkeypatch.setattr(arena_submit.ArenaSubmission, "validate", lambda self, *a, **k: no)
    rc, out = submit(tmp_path, deps, sessions / "p~m1")
    assert rc == 1 and "R05 failed: pins" in out and "not checked here" not in out


# ------------------------------------------------------------------------------------- D-v: seeds, cost, budget, Windows


def test_pack_refuses_a_seed_outside_the_releases_range_even_when_the_ticket_names_it(tmp_path):
    m = make_match(tmp_path / "m", seed=REL.seeds().stop)
    with pytest.raises(pack.PackError, match=f"seed {REL.seeds().stop} is not"):
        arena_pack.pack_match(m, tmp_path / "o", REL)


def _usage(s, cost_usd):
    return {"v": 1, "seq": 99, "t": 120.0, "src": "client", "kind": "usage", "cost_usd": cost_usd,
            "tokens": {"input": 10, "output": 5, "cache_read": 0, "cache_write": 0}}  # fmt: skip


def _costly(tmp_path, *, costs=None, logged=None, reason="wipe"):
    m = make_match(tmp_path / "m", reason=reason)
    if costs is not None:
        doc = json.loads((m / "arena.json").read_text())
        (m / "arena.json").write_text(json.dumps({**doc, "costs": costs}))
    if logged is not None:
        with (m / "B.events.jsonl").open("a") as f:
            f.write(json.dumps(_usage("B", logged)) + "\n")
    p = arena_pack.pack_match(m, tmp_path / "o", REL)
    return checks(arena_validate.validate(p.bundle_dir, REL, submission=False))


def test_r13_rejects_a_valid_match_whose_two_sides_cost_more_than_the_releases_cap(tmp_path):
    """D-v: the cap is per match for both sides ($0.60); arena.json says so, or the events logs (which the ticket covers)."""
    assert _costly(tmp_path / "ok", costs={"A": 0.1, "B": 0.5})["R13"] == (True, "")
    c = _costly(tmp_path / "told", costs={"A": 1.29, "B": 0.5})
    assert c["R13"][0] is False and "$1.7900, over the release's $0.6 per match" in c["R13"][1]
    assert _costly(tmp_path / "logged", logged=0.75)["R13"][0] is False
    # play.py stops a match after the call that crossed the cap: an over_budget end is over it and accepted invalid
    c = _costly(tmp_path / "capped", costs={"A": 0.1, "B": 0.52}, reason="over_budget")
    assert c["R13"] == (True, "") and c["R08"][0] is False


def _running(tmp_path, name, sides):
    """A match whose events logs hold usage cost_usd as pi writes it: each session's running total."""
    m = make_match(tmp_path / name)
    doc = json.loads((m / "arena.json").read_text())
    (m / "arena.json").write_text(json.dumps({**doc, "costs": {"A": 0.01, "B": 0.01}}))
    for s, sessions in sides.items():
        rows = [_usage(s, c) | {"session_id": sid} for sid, totals in sessions.items() for c in totals]
        (m / f"{s}.events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    p = arena_pack.pack_match(m, tmp_path / f"o-{name}", REL)
    return checks(arena_validate.validate(p.bundle_dir, REL, submission=False))["R13"], p


def test_r13_reads_each_sessions_running_total_and_adds_the_sessions(tmp_path):
    """A usage event's cost_usd is its session's running total: $0.55 here, not the $1.15 its figures add up to; a side
    that restarted adds its sessions' totals ($0.65)."""
    ok, p = _running(tmp_path, "one", {"A": {"a1": [0.2, 0.4, 0.5]}, "B": {"b1": [0.05]}})
    assert ok == (True, "") and arena_pack.side_costs(
        {n: (p.bundle_dir / n).read_bytes() for n in ("A.events.jsonl", "B.events.jsonl")}
    ) == {"A": 0.5, "B": 0.05}
    over, _ = _running(tmp_path, "two", {"A": {"a1": [0.1, 0.25]}, "B": {"b1": [0.1, 0.2], "b2": [0.05, 0.2]}})
    assert over[0] is False and "$0.6500" in over[1]


def test_a_pairing_needs_both_matches_caps_in_the_budget_before_a_ticket(tmp_path):
    """D-v: with one match's cap left, match 1 would play and match 2 be refused: a pairing that never counts."""
    flash = arena_play.seat("profiles/deepseek-flash.toml", REL, REPO)
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.19, "spent": 0}))
    assert arena_play.budget_refusal((flash, flash), REL.max_cost_per_match, tmp_path) == (
        f"the global budget in {tmp_path / 'budget.json'} has $1.19 left, less than the $1.20 a pairing's two matches "
        "need (2 x $0.6): raise its cap by $0.01"
    )
    (tmp_path / "budget.json").write_text(json.dumps({"cap": 1.5, "spent": 0.3}))
    assert arena_play.budget_refusal((flash, flash), REL.max_cost_per_match, tmp_path) is None
    # review-194 S1: a shortfall under half a cent printed "$1.20 left, less than the $1.20 ...: raise its cap by $0.00"
    for cap, spent, left in ((1.2, 0.004, "1.19"), (1.5, 0.3049, "1.19"), (0.6, 0.31, "0.29")):
        (tmp_path / "budget.json").write_text(json.dumps({"cap": cap, "spent": spent}))
        got = arena_play.budget_refusal((flash, flash), REL.max_cost_per_match, tmp_path) or ""
        assert f"has ${left} left, less than the $1.20" in got, got
        assert got.endswith(f"raise its cap by ${1.2 - float(left):.2f}"), got


def _windows_pins(**over):
    w = REL.doc["platform_pins"]["windows"]
    ext = {"name": "bg3se", "version": "x", "digest": w["extender_digest"]} | over.pop("extender", {})
    return {
        "game_build": w["game_build"],
        "mod": {"sha1": w["mod_sha1"]},
        "repo": {"code_sha1": w["code_sha1"], "dirty": False, "commit": "0" * 40},
        "platform": {"os": "windows", "extender": ext, "game_exe": {"sha256": "e" * 64}},
    } | over


def test_a_windows_match_packs_and_validates_against_the_releases_windows_pins(tmp_path, monkeypatch):
    """C5: the arena's only platform branch is P02's, through the release's platform_pins.windows; on a simulated
    Windows host the play command is the same as on Linux (sys.executable runner/play.py arena)."""
    from bg3ai import hostos

    monkeypatch.setattr(hostos, "WINDOWS", True)
    mr = arena_play.MatchRun(REL, REPO, tmp_path, tmp_path / "p", environ={})
    flash = arena_play.seat("profiles/deepseek-flash.toml", REL, REPO)
    cmd = mr.command({"A": flash, "B": flash, "name": "p~m1"}, tmp_path / "a.json")
    assert (
        cmd[1:3] == [str(REPO / "runner" / "play.py"), "arena"]
        and cmd[cmd.index("--a") + 1] == "profiles/deepseek-flash.toml"
    )
    m = make_match(tmp_path / "m", pins=_windows_pins())
    p = arena_pack.pack_match(m, tmp_path / "o", REL)
    assert checks(arena_validate.validate(p.bundle_dir, REL, submission=False))["R05"] == (True, "")
    other = make_match(tmp_path / "m2", pins=_windows_pins(extender={"digest": "0" * 64}))
    with pytest.raises(pack.PackError, match="Windows pins differ from the release: extender_digest"):
        arena_pack.pack_match(other, tmp_path / "o2", REL)
    code = make_match(tmp_path / "m3", pins=_windows_pins(repo={"code_sha1": "0" * 40, "dirty": False}))
    with pytest.raises(pack.PackError, match="the code differs from the release's"):
        arena_pack.pack_match(code, tmp_path / "o3", REL)
    doc = json.loads((p.bundle_dir / "arena.json").read_text())
    doc["pins"]["platform"]["extender"]["digest"] = "0" * 64
    (p.bundle_dir / "arena.json").write_text(json.dumps(doc))
    relist(p.bundle_dir)
    assert checks(arena_validate.validate(p.bundle_dir, REL, submission=False))["R05"][0] is False


# ------------------------------------------------------------------- unverified profiles (pR's blocker on #164)


def test_only_an_allowlisted_unverified_seat_gets_allow_unverified(tmp_path):
    """profiles/deepseek-v4-pro.toml is status offline, an arena allowlist entry (verified false): play.py arena loads
    it only with --allow-unverified (matrix_cli.load_profile). Two verified seats never get the flag."""
    mr = arena_play.MatchRun(REL, REPO, tmp_path, tmp_path / "p", environ={})
    flash = arena_play.seat("profiles/deepseek-flash.toml", REL, REPO)
    pro = arena_play.seat("profiles/deepseek-v4-pro.toml", REL, REPO)
    haiku = arena_play.seat("profiles/claude-haiku-5-5.toml", REL, REPO)
    assert pro.unverified and not flash.unverified and not haiku.unverified
    for a, b in ((flash, pro), (pro, flash)):
        assert "--allow-unverified" in mr.command({"A": a, "B": b, "name": "p~m1"}, tmp_path / "a.json")
    assert "--allow-unverified" not in mr.command({"A": flash, "B": haiku, "name": "p~m1"}, tmp_path / "a.json")


def test_an_unverified_profile_the_release_doesnt_allowlist_is_refused_before_any_ticket(tmp_path, capsys):
    # not a player of the release at all (an offline profile of another model)
    with pytest.raises(arena_play.ArenaPlayError, match="is not a player"):
        arena_play.seat("profiles/deepseek-v4.1-flash-pi.toml", REL, REPO)
    # the release's verified player with its profile's status set to offline: same digest (status isn't in it)
    offline = tmp_path / "deepseek-flash.toml"
    offline.write_text(
        (REPO / "profiles/deepseek-flash.toml").read_text().replace('status = "verified"', 'status = "offline"')
    )
    with pytest.raises(arena_play.ArenaPlayError, match="plays pi/deepseek-flash only verified"):
        arena_play.seat(str(offline), REL, REPO)
    unsupported = tmp_path / "deepseek-v4-pro.toml"
    unsupported.write_text(
        (REPO / "profiles/deepseek-v4-pro.toml").read_text().replace('status = "offline"', 'status = "unsupported"')
    )
    with pytest.raises(arena_play.ArenaPlayError, match="'unsupported'"):
        arena_play.seat(str(unsupported), REL, REPO)
    asked = []

    def site(*a, **k):
        asked.append(a)
        raise OSError("no site here")

    (tmp_path / "budget.json").write_text(json.dumps({"cap": 5, "spent": 0}))
    deps = cli.Deps(environ={"BG3BENCH_SITE": "http://127.0.0.1:1"},
                    ticket_site=lambda base, env: tickets.Site(base, urlopen=site))  # fmt: skip
    rc = cli.main(["arena", "--repo", str(REPO), "--runtime", str(tmp_path), "--pair", str(offline),
                   "profiles/deepseek-v4-pro.toml"], deps=deps, out=io.StringIO())  # fmt: skip
    assert rc == 1 and asked == [] and "only verified" in capsys.readouterr().err


def test_a_match_play_py_refuses_after_its_ticket_ends_not_played_with_no_beat(tmp_path):
    """D-v: a refusal after the ticket was taken (play.py exits 2 before the game) ends the ticket not_played, and the
    beat timer firing meanwhile sends nothing (no record line yet), so the site never counts it as started."""
    t, site, run, x, y, _ = pairing_setup(tmp_path, [(2, "")], [answer(1)])
    t.start_beats = lambda tick, s: (tick(), lambda: None)[1]
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 2
    assert [c[0] for c in site.calls] == ["issue", "end"]
    end = site.calls[1][2]
    assert (end["outcome"], end["reason"], end["seq"]) == ("not_played", "refused", 0) and not any(
        end["lines"].values()
    )
    assert "refused, nothing played" in said[-1] and len(run.cmds) == 1
