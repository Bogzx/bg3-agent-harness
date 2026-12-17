# pyright: basic
"""The community arena (bg3bench.community_arena, arena_play, arena_submit, submission.arena_pack/arena_validate):
the release, a pairing's tickets and matches, one bundle per match, its validator and `bg3bench submit` for it.
Offline: synthetic matches on builds-l5-4v4-v1, a fake site, play.py replaced by a function."""

import io
import json
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import jsonschema
import pytest
from bg3harness import profiles

from bg3bench import arena, arena_play, arena_submit, cli, community_arena, facts, matrix, saves, suite, tickets
from bg3bench.submission import arena_pack, arena_validate, bundle, pack, ticket_hash

HERE = Path(__file__).resolve().parent
PKG = HERE.parent
REPO = PKG.parents[1]
# community-arena-v2: the release with a fixed cap per match (v3, the current one, takes the submitter's caps:
# test_community_arena_v3.py)
REL = community_arena.load(community_arena.release_path("community-arena-v2"))
V1 = community_arena.load(community_arena.release_path("community-arena-v1"))  # closed, as released
FLASH, HAIKU, PRO = "pi/deepseek-flash", "pi/claude-haiku-5-5", "pi/deepseek-v4-pro"
PAIRING = "99999999-8888-4777-8666-555555555555"
NONCE = "ab" * 32
SEED = 2031


def ev(t, name, **kw):
    return {"v": 1, "kind": "event", "t": float(t), "ev": name, **kw}


def match_facts(sides, seed=SEED, winner="A", reason="wipe"):
    teams = arena.team_names(REL.arena())
    recs = [{"v": 1, "kind": "mark", "t": 100.0, "mark": "run_start", "detail": None}]
    recs.append(ev(101, "arena_start", arena=REL.arena_name, seed=seed, teams=teams, sides=sides))
    for i, (s, who, rnd) in enumerate([("A", teams["A"][0], 1), ("B", teams["B"][0], 1), ("A", teams["A"][1], 2)]):
        recs.append(ev(110 + i, "arena_turn", side=s, character=who, round=rnd, members=[who], names=[who], phase=1,
                       group="g1", shared=True))  # fmt: skip
    end = {"winner": winner, "rounds": 2, "hp_left_A": 0.5, "hp_left_B": 0.0, "reason": reason}
    if reason == "client_fault":
        end |= {"winner": None, "failed": "B", "cause": "api_error"}
    if reason == "over_budget":
        end |= {"winner": None, "capped": ["B"]}
    recs.append(ev(150, "arena_end", **end))
    recs.append({"v": 1, "kind": "mark", "t": 160.0, "mark": "run_end", "detail": None})
    return facts.check(recs)


def side(player, s):
    if player == community_arena.SCRIPTED_PLAYER:
        return {"player": player, "profile": "scripted", "client": "scripted", "model": "none"}
    e = REL.players[player]
    want = e["sides"][s]
    return {
        "player": player,
        "profile": e["profile"],
        "digest": e["digest"],
        "model": player.split("/")[1],
        "tools_expected": want["tools"]["count"],
        "manifest": {"seed": SEED, "prompt": {"sha256": want["prompt_sha256"], "parts": []}, "tools": want["tools"]},
    }


def events(s, n=3):
    out = []
    for i in range(n):
        out.append({"v": 1, "seq": 2 * i, "t": 110.0 + i, "src": "client", "kind": "text", "text": f"side {s} {i}"})
        out.append({"v": 1, "seq": 2 * i + 1, "t": 110.5 + i, "src": "client", "kind": "usage", "cost_usd": 0.001,
                    "tokens": {"input": 10, "output": 5, "cache_read": 100, "cache_write": 0}})  # fmt: skip
    return out


def jsonl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def make_match(
    d: Path, a=FLASH, b=HAIKU, *, seed=SEED, match=1, ticket=True, reason="wipe", pins=None, release=REL
) -> Path:
    """A finished match dir of `release` as play.py arena leaves it, with its ticket.json and the sides' other files."""
    d.mkdir(parents=True)
    doc = {
        "arena": release.arena_name,
        "save": {"name": release.arena_entry["save"], "sha1": release.arena_entry["save_sha1"]},
        "seed": seed,
        "max_cost": 0.6,
        "side_caps": None,
        "sides": {"A": side(a, "A"), "B": side(b, "B")},
        "pins": pins
        or {
            "game_build": release.pins["game_build"],
            "bg3le": {"sha256": release.pins["bg3le_sha256"]},
            "mod": {"sha1": release.pins["mod_sha1"]},
            "repo": {"code_sha1": release.pins["code_sha1"], "dirty": False, "commit": "0" * 40},
        },
        "end": {"winner": "A", "reason": reason, "rounds": 2, "hp_left_A": 0.5, "hp_left_B": 0.0},
        "invalid": None if reason == "wipe" else f"{reason}: side B's client failed",
        "costs": {"A": 0.003, "B": 0.003},
        "exits": {},
    }
    (d / "arena.json").write_text(json.dumps(doc, indent=1) + "\n")
    (d / "facts.jsonl").write_text(jsonl(match_facts({"A": a, "B": b}, seed, reason=reason)))
    (d / "rolls.jsonl").write_text("")
    for s in "AB":
        (d / f"{s}.events.jsonl").write_text(jsonl(events(s)))
        (d / f"{s}.jsonl").write_text('{"hidden": "reasoning"}\n')  # the raw stream: never bundled
        (d / f"{s}.pi").mkdir()
        (d / f"{s}.pi" / "auth.json").write_text('{"key": "x"}')  # a side's config: never bundled
    if ticket:
        cell = {"kind": "arena", "release": release.name, "arena": release.arena_name, "match": match, "side_a": a,
                "side_b": b, "digests": {"A": None, "B": None}}  # fmt: skip
        t = {"id": "11111111-2222-4333-8444-55555555555" + str(match), "nonce": NONCE, "issued_at": 90,
             "expires_at": 9000, "beat_s": 60, "pairing": PAIRING, "seed": seed, "site": "http://127.0.0.1:1",
             "cell": cell}  # fmt: skip
        (d / "ticket.json").write_text(json.dumps(t))
    return d


def packed(tmp_path, **kw):
    m = make_match(tmp_path / "sessions" / "p~m1", **kw)
    return m, arena_pack.pack_match(m, tmp_path / "out", REL, plumbing=kw.get("a") == "scripted/none")


def checks(v):
    return {c["code"]: (c["ok"], c["detail"]) for c in v.as_json()["checks"]}


# ------------------------------------------------------------------------------------------------------ release


# the CODE_TREE digest at the release's tag community-arena-v1 (14e61c9f), bench-v0.12's code pin then
ARENA_V1_CODE = "d27b20e60e4300907160d89e84d743547c568082"
# the CODE_TREE digest at the release's tag community-arena-v2 (d4d08e37), bench-v0.13's code pin until bench-v0.13.1
ARENA_V2_CODE = "a07b81eac349e8c8caeab9504de3fa278b968838"


def test_v1_pins_its_tags_code_and_bench_v012s_game_and_mod():
    """D-r: the release's code_sha1 is the CODE_TREE digest of its tag. The pinned-code fixes moved bench-v0.12's code
    pin past it and left this file as released: its pins stay exact (a match from later code fails R05; players play
    from the tag, SUBMIT-ARENA.md), and bench-v0.12 still counts runs of that code (suite.json `code`)."""
    assert V1.pins["code_sha1"] == ARENA_V1_CODE == V1.doc["platform_pins"]["windows"]["code_sha1"]
    assert ARENA_V1_CODE in suite.code_exceptions("bench-v0.12")
    v012 = json.loads((PKG / "releases" / "bench-v0.12.json").read_text())
    assert {k: V1.pins[k] for k in ("game_build", "bg3le_sha256", "mod_sha1")} == {
        k: v012["pins"][k] for k in ("game_build", "bg3le_sha256", "mod_sha1")
    }
    assert V1.doc["platform_pins"]["windows"]["mod_sha1"] == V1.pins["mod_sha1"]


def test_v2_is_v1_on_bench_v013s_pins():
    """Round 2026-12-16 (owner: "make sure both scenarios and arena is tested"): v1 pins Hotfix 10, so on Hotfix 11 no
    community arena match can count. community-arena-v2 is v1's arena, players, seeds, cap and start save on
    bench-v0.13's pins: its game, bg3le and mod pins, and its code pin is the CODE_TREE digest of its tag (d4d08e37,
    bench-v0.13's then). bench-v0.13.1 moved bench-v0.13's code pin past it (#213, #214) and left this file as
    released, as v1 was (D-r): its pins stay exact, players play from the tag, and bench-v0.13 still counts runs of that
    code (suite.json `code`). bench-v0.13's Windows game pins are v2's too: a Windows match is checked against them."""
    v013 = json.loads((PKG / "releases" / "bench-v0.13.json").read_text())
    assert REL.name == "community-arena-v2" != community_arena.DEFAULT  # community-arena-v3 is the current one
    game = ("game_build", "bg3le_sha256", "mod_sha1")
    assert {k: REL.pins[k] for k in game} == {k: v013["pins"][k] for k in game}
    assert REL.pins["code_sha1"] == ARENA_V2_CODE == REL.doc["platform_pins"]["windows"]["code_sha1"]
    assert ARENA_V2_CODE in suite.code_exceptions("bench-v0.13")
    assert REL.pins["game_build"] == "27290467" and REL.doc["versions"] == v013["versions"]
    win = ("game_build", "extender_digest", "mod_sha1", "parity")
    assert {k: REL.doc["platform_pins"]["windows"][k] for k in win} == {
        k: v013["platform_pins"]["windows"][k] for k in win
    }
    assert set(REL.doc["platform_pins"]) == set(v013["platform_pins"]) == {"windows"}
    same = {"schema", "kind", "community", "arena", "arenas", "seeds", "max_cost_per_match", "expected_cost_per_side",
            "players", "bench_commit", "tickets"}  # fmt: skip
    assert {k: REL.doc[k] for k in same} == {k: V1.doc[k] for k in same}
    assert REL.doc["about"] == V1.doc["about"].replace("(bench-v0.12's)", "(bench-v0.13's)") != V1.doc["about"]
    z1, z2 = V1.doc["save_zip"], REL.doc["save_zip"]
    assert z2 == {**z1, "key": "saves/community-arena-v2/" + z1["zip"]}


def test_the_release_names_the_arena_file_its_save_and_its_zip():
    a = REL.arena()  # checks the file's sha256
    assert (a["name"], a["save"]) == (
        REL.arena_name,
        {"name": REL.arena_entry["save"], "sha1": REL.arena_entry["save_sha1"]},
    )
    s = community_arena.saves_index(REL)[REL.arena_entry["save"]]
    assert s.key == f"saves/{REL.name}/{s.zip}" and s.save_sha1 == REL.arena_entry["save_sha1"] and s.sha256


def test_every_player_is_its_profile_file_today_and_only_v4_pro_is_unverified():
    for player, e in REL.players.items():
        p = profiles.load(REPO / e["profile"])
        assert (f"{p.client}/{p.model}", profiles.digest(p)) == (player, e["digest"])
        assert e["verified"] == (p.status == "verified")
    assert [p for p, e in REL.players.items() if not e["verified"]] == [PRO]
    assert "without being a verified bench profile" in REL.players[PRO]["note"]


def test_the_seed_range_and_a_seed_only_changes_the_seed():
    assert list(REL.seeds())[:1] == [REL.arena()["seed"]] and len(REL.seeds()) == 100
    assert REL.arena_for_seed(SEED) == {**REL.arena(), "seed": SEED}
    with pytest.raises(community_arena.ArenaReleaseError):
        REL.arena_for_seed(REL.seeds().stop)


def test_the_cap_and_the_split_it_was_sized_for():
    assert REL.max_cost_per_match == 0.6
    assert REL.doc["expected_cost_per_side"] == {FLASH: 0.1, PRO: 0.5}


def test_side_served_works_the_prompt_out_as_a_match_does(monkeypatch):
    """side_served = live.side_env over the base env + client_setup.run_files, its manifest's prompt and tools."""
    seen = {}

    def run_files(d, client, seed, timing, repo, log, dump=None, version=None, environ=None):
        seen.update(environ or {})
        return {"manifest": {"prompt": {"sha256": "p" * 64}, "tools": {"allowlist_sha256": "t" * 64, "count": 3}}}

    monkeypatch.setattr("bg3harness.client_setup.run_files", run_files)
    got = community_arena.side_served(REL.arena(), "B", REPO / "profiles/deepseek-flash.toml", REPO, {"X": "1"}, None)
    assert got == {"prompt_sha256": "p" * 64, "tools": {"allowlist_sha256": "t" * 64, "count": 3}}
    assert seen["BG3AI_SIDE"] == "B" and seen["BG3AI_TOOLS_OFF"].startswith("arena-v1") and seen["X"] == "1"


# ------------------------------------------------------------------------------------------------------ pack


def test_a_match_packs_into_one_flat_bundle_without_raw_streams_or_side_configs(tmp_path):
    _, p = packed(tmp_path)
    names = sorted(x.name for x in p.bundle_dir.iterdir())
    assert names == ["A.events.jsonl", "B.events.jsonl", "arena.json", "bundle.json", "facts.jsonl", "grade.json",
                     "rolls.jsonl"]  # fmt: skip
    with tarfile.open(p.archive) as tar:
        assert sorted(tar.getnames()) == names
    env = p.envelope
    schema = json.loads(arena_validate.SCHEMA_PATH.read_text())
    jsonschema.Draft202012Validator(schema).validate(env)
    assert (env["kind"], env["pairing"], env["match"], env["seed"]) == ("arena", PAIRING, 1, SEED)
    assert env["players"] == {"A": FLASH, "B": HAIKU} and env["ticket_id"].endswith("1")
    assert env["video_code"] == ticket_hash.ticket_video_code(NONCE) and env["cost_kind"] == "billed"
    assert (tmp_path / "out" / "ticket.json").is_file()  # beside the bundle, not in it


def test_grade_json_is_arena_grade_verbatim_plus_the_pairing_and_match(tmp_path):
    m, p = packed(tmp_path)
    g = json.loads((p.bundle_dir / "grade.json").read_text())
    rows = [json.loads(x) for x in (m / "facts.jsonl").read_text().splitlines()]
    want = arena.grade(rows, REL.arena_for_seed(SEED), rolls=[])
    assert g == json.loads(json.dumps(want | {"pairing": PAIRING, "match": 1}))
    assert g["sides"] == {"A": FLASH, "B": HAIKU}


def test_the_ticket_root_covers_both_sides_events(tmp_path):
    _, p = packed(tmp_path)
    assert set(p.envelope["ticket"]["lines"]) == {"facts.jsonl", "rolls.jsonl", "A.events.jsonl", "B.events.jsonl"}
    assert p.envelope["ticket_hash"] == p.envelope["ticket"]["root"]


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"ticket": False}, "no ticket"),
        ({"a": "scripted/none"}, "plumbing"),
        ({"pins": {"game_build": "1", "bg3le": {"sha256": "x"}, "mod": {"sha1": "y"}, "repo": {"dirty": False}}},
         "pins differ"),
    ],
)  # fmt: skip
def test_pack_refuses(tmp_path, kw, why):
    m = make_match(tmp_path / "m", **kw)
    with pytest.raises(pack.PackError, match=why):
        arena_pack.pack_match(m, tmp_path / "out", REL)


def test_pack_refuses_a_player_the_release_doesnt_name(tmp_path):
    m = make_match(tmp_path / "m")
    doc = json.loads((m / "arena.json").read_text())
    doc["sides"]["A"]["player"] = "pi/gpt-x"
    (m / "arena.json").write_text(json.dumps(doc))
    t = json.loads((m / "ticket.json").read_text())
    t["cell"]["side_a"] = "pi/gpt-x"
    (m / "ticket.json").write_text(json.dumps(t))
    with pytest.raises(pack.PackError, match="not a player"):
        arena_pack.pack_match(m, tmp_path / "out", REL)


def test_pack_refuses_another_seed_than_the_tickets_and_another_prompt(tmp_path):
    m = make_match(tmp_path / "m")
    t = json.loads((m / "ticket.json").read_text())
    (m / "ticket.json").write_text(json.dumps({**t, "seed": SEED + 1}))
    with pytest.raises(pack.PackError, match="seed"):
        arena_pack.pack_match(m, tmp_path / "o1", REL)
    (m / "ticket.json").write_text(json.dumps(t))
    doc = json.loads((m / "arena.json").read_text())
    doc["sides"]["B"]["manifest"]["prompt"]["sha256"] = "f" * 64
    (m / "arena.json").write_text(json.dumps(doc))
    with pytest.raises(pack.PackError, match="another prompt"):
        arena_pack.pack_match(m, tmp_path / "o2", REL)


def test_a_plumbing_match_packs_only_with_plumbing_and_says_so(tmp_path):
    m = make_match(tmp_path / "m", a="scripted/none", b="scripted/none")
    p = arena_pack.pack_match(m, tmp_path / "out", REL, plumbing=True)
    assert p.envelope["plumbing"] is True and p.envelope["players"]["A"] == "scripted/none"
    v = arena_validate.validate(p.bundle_dir, REL, submission=False)
    assert checks(v)["R12"] == (False, "plumbing test") and v.accepted
    assert v.as_json()["flags"] == ["invalid_match", "plumbing"]  # the grader never rates a scripted side


@pytest.mark.parametrize("reason", ["client_fault", "over_budget"])
def test_an_invalid_match_is_packed_and_accepted_with_valid_false(tmp_path, reason):
    """D-e/D-l/D-u: every ticketed match is submitted; an invalid one is accepted, flagged, its grade says why."""
    _, p = packed(tmp_path, reason=reason)
    v = arena_validate.validate(p.bundle_dir, REL, submission=False)
    assert v.accepted and v.as_json()["flags"] == ["invalid_match"]
    assert {c for c, (ok, _) in checks(v).items() if ok is False} == {"R08"}
    g = json.loads((p.bundle_dir / "grade.json").read_text())
    assert (g["valid"], g["invalid_reason"]) == (False, reason) and p.envelope["result"]["valid"] is False


# ------------------------------------------------------------------------------------------------------ validate


def test_a_packed_match_validates(tmp_path):
    _, p = packed(tmp_path)
    v = arena_validate.validate(p.bundle_dir, REL, submission=False)
    assert v.accepted, v.as_json()
    assert checks(v)["R10"][0] is None and checks(v)["R11"][0] is None


def _rewrite(bdir: Path, name: str, data: bytes) -> None:
    """Change one file and keep bundle.json's list right, so R01/R02 pass and the later checks see the change."""
    (bdir / name).write_bytes(data)
    env = json.loads((bdir / "bundle.json").read_bytes())
    env["files"] = [{"name": n, "sha256": bundle.sha256_bytes((bdir / n).read_bytes()),
                     "bytes": len((bdir / n).read_bytes())} for n in sorted(f["name"] for f in env["files"])]  # fmt: skip
    env["run_hash"] = arena_pack.run_hash({p.name: p.read_bytes() for p in bdir.iterdir()})
    (bdir / "bundle.json").write_bytes(bundle.canonical_bytes(env))


def test_an_edited_file_fails_r01_and_an_edit_that_keeps_the_list_fails_the_ticket_and_grade(tmp_path):
    _, p = packed(tmp_path)
    facts_path = p.bundle_dir / "facts.jsonl"
    edited = facts_path.read_bytes().replace(b'"winner": "A"', b'"winner": "B"')
    facts_path.write_bytes(edited)
    assert checks(arena_validate.validate(p.bundle_dir, REL, submission=False))["R01"][0] is False
    _rewrite(p.bundle_dir, "facts.jsonl", edited)
    c = checks(arena_validate.validate(p.bundle_dir, REL, submission=False))
    assert c["R01"][0] and c["R02"][0] and c["R07"][0] is False and c["R09"][0] is False


def test_r01_refuses_a_side_config_dir_and_a_raw_stream(tmp_path):
    _, p = packed(tmp_path)
    (p.bundle_dir / "A.pi").mkdir()
    assert checks(arena_validate.validate(p.bundle_dir, REL, submission=False))["R01"][0] is False
    (p.bundle_dir / "A.pi").rmdir()
    _rewrite(p.bundle_dir, "A.jsonl", b"{}\n")
    env = json.loads((p.bundle_dir / "bundle.json").read_bytes())
    env["files"].append({"name": "A.jsonl", "sha256": bundle.sha256_bytes(b"{}\n"), "bytes": 3})
    (p.bundle_dir / "bundle.json").write_bytes(bundle.canonical_bytes(env))
    assert "not an arena bundle's file: A.jsonl" in checks(arena_validate.validate(p.bundle_dir, REL))["R01"][1]


def server_ticket(bdir: Path, **kw):
    """What the site stores for the bundle's ticket: one beat over the first lines, then the end over all of them."""
    raw = {p.name: p.read_bytes() for p in bdir.iterdir()}
    lines = ticket_hash.counts(raw, ticket_hash.is_arena_stream)
    first = {n: min(c, 1) for n, c in lines.items()}
    return {"nonce": NONCE, "pairing": PAIRING, "match": 1, "seed": SEED, "side_a": FLASH, "side_b": HAIKU,
            "beats": [{"s": 0, "l": first, "r": ticket_hash.root_at(NONCE, raw, first), "a": 120},
                      {"s": 1, "l": lines, "r": ticket_hash.root_at(NONCE, raw, lines), "a": 170, "e": True}]} | kw  # fmt: skip


def test_r10_checks_the_servers_beats_and_fields(tmp_path):
    _, p = packed(tmp_path)
    good = server_ticket(p.bundle_dir)
    assert checks(arena_validate.validate(p.bundle_dir, REL, where="job", submission=False, ticket=good))["R10"] == (
        True,
        "",
    )
    for bad, why in [
        (None, "holds no such ticket"),
        ({**good, "match": 2}, "another match"),
        ({**good, "side_b": PRO}, "other players"),
        ({**good, "beats": good["beats"][:1]}, "no end"),
        ({**good, "beats": [{**good["beats"][0], "r": "0" * 64}, good["beats"][1]]}, "doesn't recompute"),
    ]:
        got = checks(arena_validate.validate(p.bundle_dir, REL, where="job", submission=False, ticket=bad))["R10"]
        assert got[0] is False and why in got[1]


def test_r11_needs_the_video_and_a_render_of_this_match(tmp_path):
    _, p = packed(tmp_path)
    rdir = tmp_path / "render"
    rdir.mkdir()
    render = {"run_hash": p.envelope["run_hash"], "video_start": 0, "video_end": 60.0,
              "events": [{"file": "A.events.jsonl", "seq": 0, "at_s": 10.0}]}  # fmt: skip
    (rdir / "render.json").write_text(json.dumps(render))
    arena_pack.add_render(rdir, tmp_path / "out")
    assert checks(arena_validate.validate(p.bundle_dir, REL))["R11"] == (False, "no video")
    env = json.loads((p.bundle_dir / "bundle.json").read_bytes()) | {
        "video": {"youtube_id": "abcdefghijk", "duration_s": 60.0, "mp4_sha256": "c" * 64},
        "video_url": "https://www.youtube.com/watch?v=abcdefghijk",
    }
    (p.bundle_dir / "bundle.json").write_bytes(bundle.canonical_bytes(env))
    v = arena_validate.validate(p.bundle_dir, REL, duration_s=61.0)
    assert v.accepted and checks(v)["R11"][0] is True
    assert checks(arena_validate.validate(p.bundle_dir, REL, duration_s=90.0))["R11"][0] is False
    assert "frames.tar" not in {x.name for x in p.bundle_dir.iterdir()}


def test_the_validator_cli_dispatches_on_kind_arena(tmp_path):
    """D-o: the job runs `python -m bg3bench.submission.validate BUNDLE --release FILE --where job --ticket T`."""
    _, p = packed(tmp_path)
    t = tmp_path / "ticket.json"
    t.write_text(json.dumps(server_ticket(p.bundle_dir)))
    out = subprocess.run(
        [sys.executable, "-m", "bg3bench.submission.validate", str(p.bundle_dir), "--release",
         str(community_arena.release_path(REL.name)), "--where", "job", "--ticket", str(t), "--draft"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    doc = json.loads(out.stdout)
    assert out.returncode == 0 and doc["accepted"] and doc["kind"] == "arena"
    assert [c["code"] for c in doc["checks"]] == [f"R{i:02d}" for i in range(1, 14)]
    assert {c["code"]: c["ok"] for c in doc["checks"]}["R10"] is True


# ------------------------------------------------------------------------------------------------------ tickets


class FakeSite:
    def __init__(self, base="http://127.0.0.1:1", answers=None):
        self.base, self.calls, self.answers = base, [], list(answers or [])

    def issue(self, token, cell):
        self.calls.append(("issue", cell))
        return self.answers.pop(0)

    def beat(self, token, tid, doc):
        self.calls.append(("beat", tid, doc))
        return 204

    def end(self, token, tid, doc):
        self.calls.append(("end", tid, doc))
        return 200


def answer(i, pairing=PAIRING, seed=SEED):
    return 201, {"id": f"11111111-2222-4333-8444-55555555555{i}", "nonce": NONCE, "issued_at": int(time.time()),
                 "expires_at": int(time.time()) + 7200, "beat_s": 60, "pairing": pairing, "seed": seed}  # fmt: skip


def test_the_ticket_routes_and_streams_stay_the_runs_by_default():
    assert tickets.Site("https://x").prefix == "/api/tickets"
    assert tickets.Ticketed.streams("S001.events.jsonl") and not tickets.Ticketed.streams("A.events.jsonl")
    assert arena_play.ArenaTicketed.streams("A.events.jsonl") and arena_play.ArenaTicketed.streams("facts.jsonl")
    assert not arena_play.ArenaTicketed.streams("S001.events.jsonl")


def test_a_tickets_end_reason_is_the_sites_arena_list():
    r = lambda why: matrix.RunResult("m", False, False, 0.1, why, True)
    assert arena_play.arena_reason(r("client_fault: side B")) == "client_fault"
    assert arena_play.arena_reason(r("over_budget")) == "over_budget"
    assert arena_play.arena_reason(r("fault: the game process is gone")) == "harness_failure"
    assert arena_play.arena_reason(r("tool_faults")) == "error"
    # a scripted side's match (plumbing) ends invalid by design: no failure, and the site's list has no word for it,
    # so its ticket ends invalid with no reason rather than "error" (AB-10)
    assert arena_play.arena_reason(r(SCRIPTED_END)) is None
    assert arena_play.arena_reason(matrix.RunResult("m", True, None, 0.1, None, True)) is None


class FakeRun:
    """play.py arena: writes the match dir (or exits 2), records the command. A result is (exit code, the mod's end
    reason) or (exit code, end reason, arena.json's `invalid` in place of the one the end reason makes)."""

    def __init__(self, runtime, results):
        self.runtime, self.results, self.cmds = runtime, list(results), []

    def __call__(self, cmd, cwd=None, env=None, check=False):
        self.cmds.append((cmd, env))
        rc, reason, *invalid = self.results.pop(0)
        if rc != 2:
            name = cmd[cmd.index("--out") + 1]
            d = self.runtime / "sessions" / name
            ticket = json.loads((d / "ticket.json").read_text())
            a, b = ticket["cell"]["side_a"], ticket["cell"]["side_b"]
            tmp = make_match(self.runtime / "tmp" / name, a, b, seed=ticket["seed"], reason=reason, ticket=False)
            if invalid:
                doc = json.loads((tmp / "arena.json").read_text())
                (tmp / "arena.json").write_text(json.dumps({**doc, "invalid": invalid[0]}))
            for f in tmp.iterdir():
                shutil.move(str(f), d / f.name)
        return subprocess.CompletedProcess(cmd, rc)


def pairing_setup(tmp_path, results, answers, budget=5.0, **kw):
    runtime = tmp_path / "runtime"
    (runtime / "sessions").mkdir(parents=True)
    (runtime / "budget.json").write_text(json.dumps({"cap": budget, "spent": 0}))
    run = FakeRun(runtime, results)
    mr = arena_play.MatchRun(REL, REPO, runtime, runtime / "sessions" / "p", run=run, environ={})
    site = FakeSite(answers=answers)
    t = arena_play.ArenaTicketed(
        mr,
        site,  # pyright: ignore[reportArgumentType]
        token=lambda: "tok",
        values=lambda t: [],
        start_beats=lambda tick, s: lambda: None,
        **kw,
    )
    x = arena_play.seat("profiles/deepseek-flash.toml", REL, REPO)
    y = arena_play.seat("profiles/deepseek-v4-pro.toml", REL, REPO)
    return t, site, run, x, y, runtime


def test_a_pairing_takes_a_ticket_per_match_and_plays_both_seeds_swapped(tmp_path):
    t, site, run, x, y, runtime = pairing_setup(tmp_path, [(0, "wipe"), (0, "wipe")], [answer(1), answer(2)])
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 0
    issues = [c[1] for c in site.calls if c[0] == "issue"]
    assert [(i["match"], i["side_a"], i["side_b"], i.get("pairing")) for i in issues] == [
        (1, FLASH, PRO, None),
        (2, PRO, FLASH, PAIRING),
    ]
    assert issues[0]["digests"] == {"A": x.digest, "B": y.digest} and issues[0]["kind"] == "arena"
    pairing = json.loads((runtime / "sessions" / "p" / "pairing.json").read_text())
    assert pairing | {"created": 0} == {"schema": arena_play.PAIRING_SCHEMA, "release": REL.name, "pairing": PAIRING,
        "seed": SEED, "players": {"X": FLASH, "Y": PRO}, "matches": {"m1": "p~m1", "m2": "p~m2"}, "created": 0}  # fmt: skip
    cmd, env = run.cmds[0]
    assert cmd[1:3] == [str(REPO / "runner" / "play.py"), "arena"] and cmd[cmd.index("--max-cost") + 1] == "0.6"
    played = json.loads(Path(cmd[cmd.index("--arena") + 1]).read_text())
    assert played == {**json.loads(REL.arena_path().read_text()), "seed": SEED}
    assert Path(cmd[cmd.index("--arena") + 1]).name == f"{REL.arena_name}.json"
    assert (cmd[cmd.index("--a") + 1], cmd[cmd.index("--b") + 1]) == ("profiles/deepseek-flash.toml",
                                                                      "profiles/deepseek-v4-pro.toml")  # fmt: skip
    assert env["BG3AI_RUNTIME"] == str(runtime)
    ends = [c[2] for c in site.calls if c[0] == "end"]
    assert [e["outcome"] for e in ends] == ["valid", "valid"]
    # the end message names the submit deadline: match 1's ticket (the earlier one) expired + the site's 48 h (Q10-04)
    m1 = json.loads((runtime / "sessions" / "p~m1" / "ticket.json").read_text())["expires_at"]
    assert said[-1].endswith(f"by {arena_play.submit_by(m1)}: a started match's ticket still unsubmitted 48 hours "
                             "after it expired keeps you out of the community ratings.")  # fmt: skip
    assert "A.events.jsonl" in ends[0]["lines"] and "B.events.jsonl" in ends[0]["lines"]


def test_an_invalid_match_one_ends_the_pairing(tmp_path):
    t, site, run, x, y, _ = pairing_setup(tmp_path, [(1, "client_fault")], [answer(1)])
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 1
    assert len(run.cmds) == 1 and "match 2 isn't played" in said[-1]
    expires = json.loads((tmp_path / "runtime" / "sessions" / "p~m1" / "ticket.json").read_text())["expires_at"]
    assert arena_play.submit_by(expires) in said[-1]  # the deadline of the ticket it took (Q10-04)
    assert [c[2]["reason"] for c in site.calls if c[0] == "end"] == ["client_fault"]


# what the harness writes into a scripted match's arena.json (bg3harness.arena.match: every scripted match is invalid)
SCRIPTED_END = "scripted: side A and B played the scripted client (a live check, never graded)"


def test_a_plumbing_pairing_plays_both_matches_and_ends_their_tickets_with_no_failure_reason(tmp_path):
    """AB-10: every scripted match ends invalid, so a --plumbing pairing used to stop after match 1 (and end its ticket
    as "error"); a scripted match's invalid is the plumbing test's expected end, so match 2 plays too."""
    scripted = [(0, "wipe", SCRIPTED_END), (0, "wipe", SCRIPTED_END)]
    t, site, run, _, _, runtime = pairing_setup(tmp_path, scripted, [answer(1), answer(2)])
    x = y = arena_play.seat("scripted", REL, REPO, plumbing=True)
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 0
    issues = [c[1] for c in site.calls if c[0] == "issue"]
    assert [(i["match"], i["side_a"], i["side_b"], i.get("pairing")) for i in issues] == [
        (1, "scripted/none", "scripted/none", None),
        (2, "scripted/none", "scripted/none", PAIRING),
    ]
    assert len(run.cmds) == 2 and all("--max-cost" not in cmd for cmd, _ in run.cmds)
    ends = [c[2] for c in site.calls if c[0] == "end"]
    assert [(e["outcome"], e["reason"]) for e in ends] == [("invalid", None), ("invalid", None)]
    assert said[1] == f"m1: ended as a plumbing test ({SCRIPTED_END}), never graded"
    assert said[3] == f"m2: ended as a plumbing test ({SCRIPTED_END}), never graded"
    assert said[-1].startswith(
        f"Pairing {PAIRING} played, a plumbing test that is never counted. "
        f"Next: bg3bench submit {runtime / 'sessions' / 'p'} --plumbing, by "
    )


def test_a_plumbing_pairing_still_stops_after_a_match_one_that_failed(tmp_path):
    # only the scripted end is a plumbing test's expected end: a fault in match 1 stops the pairing as in a real one
    t, site, run, _, _, _ = pairing_setup(tmp_path, [(1, "fault")], [answer(1)])
    x = y = arena_play.seat("scripted", REL, REPO, plumbing=True)
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 1
    assert len(run.cmds) == 1 and "match 2 isn't played" in said[-1]
    assert [c[2]["reason"] for c in site.calls if c[0] == "end"] == ["harness_failure"]


def test_a_real_pairing_stops_after_an_invalid_match_one_whatever_its_reason_says(tmp_path):
    # D-e: with model players on both sides, an invalid match 1 ends the pairing, even one whose arena.json starts
    # with the scripted word (no scripted seat played it, so it isn't a plumbing test)
    t, _site, run, x, y, _ = pairing_setup(tmp_path, [(1, "wipe", SCRIPTED_END)], [answer(1)])
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 1
    assert len(run.cmds) == 1 and "match 2 isn't played" in said[-1]


def test_a_refused_match_two_still_names_match_ones_submit_deadline(tmp_path):
    refused = (403, {"error": {"code": "terms_not_accepted"}})
    t, _site, run, x, y, runtime = pairing_setup(tmp_path, [(0, "wipe")], [answer(1), refused])
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 2 and len(run.cmds) == 1
    m1 = json.loads((runtime / "sessions" / "p~m1" / "ticket.json").read_text())["expires_at"]
    assert said[-1].startswith("m2: refused, nothing played: ")
    assert f"bg3bench submit {runtime / 'sessions' / 'p'}, by {arena_play.submit_by(m1)}: " in said[-1]


def test_match_one_refused_after_its_ticket_names_no_deadline(tmp_path):
    # play.py refuses match 1 after its ticket was taken: nothing played, the ticket ends not_played, which the site
    # doesn't count as started, so there is nothing to submit and no deadline (R168-5)
    t, site, run, x, y, runtime = pairing_setup(tmp_path, [(2, None)], [answer(1)])
    said = []
    assert arena_play.play_pairing(t, x, y, "p", say=said.append) == 2 and len(run.cmds) == 1
    assert (runtime / "sessions" / "p~m1" / "ticket.json").is_file()  # the ticket was taken
    assert [c[2]["outcome"] for c in site.calls if c[0] == "end"] == ["not_played"]
    assert said[-1].startswith("m1: refused, nothing played: ") and "bg3bench submit" not in said[-1]


def test_submit_by_is_48_hours_after_the_expiry_in_utc():
    assert arena_play.submit_by(1_800_000_000) == "2027-01-17 08:00 UTC"  # 1_800_000_000 + 48 h, as the site's GRACE_S


def test_a_refused_ticket_starts_nothing_and_a_short_budget_takes_no_ticket(tmp_path):
    t, site, run, x, y, _ = pairing_setup(tmp_path, [], [(403, {"error": {"code": "terms_not_accepted"}})])
    assert arena_play.play_pairing(t, x, y, "p", say=lambda m: None) == 2 and run.cmds == []
    t, site, run, x, y, _ = pairing_setup(tmp_path / "b", [], [], budget=0.5)
    with pytest.raises(arena_play.ArenaPlayError, match="a pairing's two matches need"):
        arena_play.play_pairing(t, x, y, "p", say=lambda m: None)
    assert site.calls == []


def test_an_answer_without_the_pairing_or_with_another_is_no_ticket(tmp_path):
    t, *_ = pairing_setup(tmp_path, [], [])
    cell = t.cell({"match": 2, "A": arena_play.Seat("x", FLASH, "d", "pi"), "B": arena_play.Seat("y", PRO, "e", "pi"),
                   "pairing": PAIRING})  # fmt: skip
    ok = answer(2)[1]
    assert isinstance(t.accept(ok, cell), dict)
    assert t.accept({**ok, "pairing": "99999999-8888-4777-8666-000000000000"}, cell) == (
        "the site's answer names another pairing"
    )
    assert "no seed" in t.accept({**ok, "seed": REL.seeds().stop}, cell)


def test_seat_refuses_what_the_release_doesnt_allow(tmp_path):
    with pytest.raises(arena_play.ArenaPlayError, match="plumbing"):
        arena_play.seat("scripted", REL, REPO)
    assert arena_play.seat("scripted", REL, REPO, plumbing=True).player == "scripted/none"
    with pytest.raises(arena_play.ArenaPlayError, match="not a player"):
        arena_play.seat("profiles/deepseek-v4.1-flash-pi.toml", REL, REPO)
    edited = tmp_path / "deepseek-flash.toml"
    edited.write_text((REPO / "profiles/deepseek-flash.toml").read_text().replace('effort = "high"', 'effort = "low"'))
    with pytest.raises(arena_play.ArenaPlayError, match="digest differs"):
        arena_play.seat(str(edited), REL, REPO)


# ------------------------------------------------------------------------------------------------------ submit


class FakeArenaSite:
    def __init__(self, ticket_id):
        self.ticket_id = ticket_id
        self.posts = []

    def post_submission(self, token, archive):
        self.posts.append(archive)
        return 202, {"id": f"sub-{self.ticket_id[-1]}", "status": "queued"}

    def get_submission(self, token, sid):
        return 200, {"status": "queued"}


def fake_render(job):
    job.out.mkdir(parents=True, exist_ok=True)
    env = json.loads((job.source / "bundle.json").read_text())
    (job.out / "render.json").write_text(json.dumps({"run_hash": env["run_hash"], "video_start": 0, "video_end": 60,
                                                    "events": []}))  # fmt: skip
    mp4 = HERE / "fixtures" / "video" / "tiny.mp4"
    (job.out / "evidence.mp4").write_bytes(mp4.read_bytes() if mp4.is_file() else minimal_mp4(60))


def minimal_mp4(seconds: int) -> bytes:
    """An MP4 header pack.mp4_duration reads: moov/mvhd (version 0) with timescale 1000."""
    import struct

    mvhd_body = bytes(4) + bytes(8) + struct.pack(">II", 1000, seconds * 1000) + bytes(80)
    mvhd = struct.pack(">I4s", 8 + len(mvhd_body), b"mvhd") + mvhd_body
    return struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd


def test_submit_a_pairing_dir_renders_asks_for_both_videos_then_uploads_each_with_its_ticket(tmp_path):
    runtime = tmp_path / "runtime"
    sessions = runtime / "sessions"
    for i in (1, 2):
        a, b = (FLASH, HAIKU) if i == 1 else (HAIKU, FLASH)
        make_match(sessions / f"p~m{i}", a, b, match=i)
    (sessions / "p").mkdir()
    (sessions / "p" / "pairing.json").write_text(json.dumps({"schema": arena_play.PAIRING_SCHEMA, "release": REL.name,
        "pairing": PAIRING, "seed": SEED, "players": {"X": FLASH, "Y": HAIKU}, "matches": {"m1": "p~m1", "m2": "p~m2"}}))  # fmt: skip
    sites = {}
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "site-token").write_text("tok")
    deps = cli.Deps(
        render=fake_render,
        arena_site=lambda base, tid: sites.setdefault(tid, FakeArenaSite(tid)),
        environ={"BG3BENCH_CONFIG_DIR": str(cfg), "BG3BENCH_SITE": "http://127.0.0.1:8787"},
        ticket_site=lambda base, env: tickets.Site(base, urlopen=lambda *a, **k: (_ for _ in ()).throw(OSError())),
    )
    out = io.StringIO()
    assert cli.main(["submit", str(sessions / "p"), "--repo", str(tmp_path)], deps=deps, out=out) == 0
    text = out.getvalue()
    assert (
        text.count("Upload it to YouTube") == 2
        and f"BG3 community arena {ticket_hash.ticket_video_code(NONCE)} match 1" in text
    )
    assert not sites
    out = io.StringIO()
    rc = cli.main(["submit", str(sessions / "p"), "--repo", str(tmp_path), "--video", "m1=https://youtu.be/abcdefghijk",
                   "--video", "m2=https://youtu.be/bbcdefghijk"], deps=deps, out=out)  # fmt: skip
    assert rc == 0, out.getvalue()
    assert sorted(sites) == ["11111111-2222-4333-8444-555555555551", "11111111-2222-4333-8444-555555555552"]
    assert "uploaded, submission sub-1" in out.getvalue() and "uploaded, submission sub-2" in out.getvalue()
    for s in sites.values():
        (archive,) = s.posts
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            names = tf.getnames()
        assert "render.json" in names and "frames.tar" not in names and "A.jsonl" not in names


def test_a_run_still_takes_one_video():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["submit"])
    a = cli.parser().parse_args(["submit", "x", "--video", "u1", "--video", "u2"])
    assert a.video == ["u1", "u2"]


def test_the_arena_site_names_the_ticket_in_x_arena_ticket():
    sent = []

    class R:
        status = 202

        def read(self):
            return b'{"id": "s"}'

        def __init__(self):
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        sent.append(req)
        return R()

    site = arena_submit.ArenaSite("https://x.example", urlopen=urlopen, headers={}, ticket_id="t-1")
    assert site.post_submission("tok", b"data")[0] == 202
    assert sent[0].full_url == "https://x.example/api/community-arena/submissions"
    assert sent[0].get_header("X-arena-ticket") == "t-1"


# ------------------------------------------------------------------------------------------------------ saves


def test_saves_install_takes_the_arena_save(tmp_path):
    story = tmp_path / "Story"
    story.mkdir()
    z = tmp_path / f"{REL.arena_entry['save']}.zip"
    z.write_bytes(b"not the published zip")
    out = io.StringIO()
    deps = cli.Deps(environ={"BG3AI_SAVE_DIR": str(story), "BG3BENCH_CONFIG_DIR": str(tmp_path / "cfg")})
    assert cli.main(["saves", "install", str(z)], deps=deps, out=out) == 1
    assert "differs from saves.json" in out.getvalue() and "not a published" not in out.getvalue()
    assert isinstance(community_arena.saves_index(REL)[REL.arena_entry["save"]], saves.Save)


@pytest.mark.parametrize(
    ("reason", "result", "ending"),
    [("wipe", "A", "A WON: WIPE"), ("forfeit", "B", "B WON: FORFEIT"), ("round_cap", "draw", "DRAW: ROUND CAP"),
     ("wall_cap", "A", "TIME CAP"), ("over_budget", None, "COST CAP"), ("client_fault", None, "")],
)  # fmt: skip
def test_a_match_video_ends_on_who_won_and_how(tmp_path: Path, reason: str, result: str | None, ending: str):
    """e2e-v2-linux~m2 (2026-12-16): A won by a wipe, and the evidence video's chip said "GOAL: NOT YET" to its last
    frame: a match decided by a wipe or a forfeit had no ending to show."""
    bdir = tmp_path / "1" / "bundle"
    bdir.mkdir(parents=True)
    env = {"players": {"A": "deepseek-v4-pro", "B": "deepseek-flash"}, "pairing": "e835504b-fdd3", "match": 2,
           "run_hash": "ab" * 32, "arena": "builds-l5-4v4-v1", "seed": 2099, "cost_kind": "billed",
           "video_code": "T-2v4b2zyg"}  # fmt: skip
    (bdir / "bundle.json").write_text(json.dumps(env), encoding="utf-8")
    (bdir / arena_pack.GRADE).write_text(json.dumps({"reason": reason, "result": result}), encoding="utf-8")
    assert arena_submit.render_job(tmp_path / "match", bdir, None, REL).ending == ending
