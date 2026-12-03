# pyright: basic
"""bg3bench.submission.validate: good bundles are accepted; each tampered copy is rejected by its own check code.

The good bundles are the committed pilot fixtures repacked as a run of the fixed harness would write them: full
pins, the start save's sha1, deaths from the facts (the pilot's harness wrote 0), a video, render.json and the
contact sheet. A tampered copy is re-hashed like a careful forger would (bundle.json lists the edited files), so
each tamper reaches the check meant to catch it.
"""

from __future__ import annotations

import dataclasses
import io
import json
import re
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest
from test_submission_pack import mp4

from bg3bench import behaviour, facts, saves
from bg3bench.submission import bundle, codes, consistency, pack, validate
from bg3bench.submission.release import defs_digest

FIXTURES = Path(__file__).parent / "fixtures" / "submission"
GOLD, FIGHT = "act3_gold_max", "fight_act2_balthazar"
PINS = {"game_build": "20981537", "bg3le_sha256": "a" * 64, "mod_sha1": "b" * 40}
# The bg3 tools a rules run was served: the server's list minus the memory, session, reload and wiki tools.
OFF = {
    *("memory_list", "memory_read", "memory_search", "memory_write", "memory_edit", "memory_append"),
    *("note", "recall", "session_start", "end_session", "load_game", "wiki_search", "wiki_page"),
}
HOME = "/home/" + "someone/.claude/shot.jpg"  # built at run time: tools/ci/scrub.py scans this file


def jsonl(data: str) -> list[dict]:
    return [json.loads(ln) for ln in data.splitlines() if ln.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0" + b"\0" * 64 + b"\xff\xd9"


def frames_tar(n: int) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for i in range(n):
            info = tarfile.TarInfo(f"frames/{i}.jpg")
            info.size = len(jpeg())
            tar.addfile(info, io.BytesIO(jpeg()))
    return out.getvalue()


def good_run(tmp: Path, name: str, start_snapshot: bool = True) -> Path:
    """A run dir as the fixed harness and the renderer would leave it, from a committed fixture bundle: a snapshot at
    the run's start (the fixtures' first one came 15.8 s in; `start_snapshot` False keeps that) and a maximise run's
    score from the published start state."""
    d = tmp / f"run-{name}"
    d.mkdir()
    with tarfile.open(FIXTURES / f"{name}.bundle.tar.gz") as tar:
        tar.extractall(d, filter="data")
    (d / bundle.ENVELOPE).unlink()
    man, res = json.loads((d / "manifest.json").read_text()), json.loads((d / "result.json").read_text())
    sc = pack.load_scenarios()[man["scenario"]["name"]]
    man["pins"] |= {
        "game_build": PINS["game_build"],
        "bg3le": {"sha256": PINS["bg3le_sha256"]},
        "mod": {"sha1": PINS["mod_sha1"]},
        "repo": {"commit": "c" * 40, "dirty": False, "diff": None},
    }
    man["scenario"]["start_save_sha1"] = sc["start"]["save_sha1"]
    # the fixtures are DeepSeek runs whose profile said "medium" while pi served "high" (its thinking_level_map has no
    # medium for this model): a run that declares what it was served, as C04 requires
    man["model"]["reasoning_effort"] = "high"
    if start_snapshot:
        rows = jsonl((d / "facts.jsonl").read_text())
        i = next(i for i, r in enumerate(rows) if r["kind"] == "snapshot")
        settings = next(r for r in rows if r.get("mark") == "settings")
        write_jsonl(d / "facts.jsonl", [*rows[:i], {**rows[i], "t": settings["t"] + 0.3, "game_t": 0.5}, *rows[i:]])
    timeline = facts.load(d / "facts.jsonl")
    fp = saves.start_fingerprint(sc, man["versions"]["suite"])
    if (score := pack.rescored(sc, timeline, fp)) is not None:
        res["score"] = score
    losses = facts.party_losses(timeline)
    res["deaths"] = {k: int(losses.get(k) or 0) for k in ("fights", "downs", "deaths", "wipes")}
    (d / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True))
    (d / "result.json").write_text(json.dumps(res, indent=1, sort_keys=True))
    evs = [(p.name, e) for p in sorted(d.glob("*.events.jsonl")) for e in jsonl(p.read_text())]
    span, t0 = res["wall_s"], evs[0][1]["t"]
    marks = [{"file": n, "seq": e["seq"], "at_s": round(e["t"] - t0, 2)} for n, e in evs[:20]]
    run_hash = bundle.run_hash({p.name: p.read_bytes() for p in d.iterdir() if p.is_file()})
    render = {"schema": 1, "run_hash": run_hash, "video_start": t0, "video_end": t0 + span, "fps": 15, "events": marks}
    (d / "render.json").write_text(json.dumps(render))
    (d / bundle.FRAMES_TAR).write_bytes(frames_tar(round(span / validate.FRAME_EVERY_S)))
    return d


def release_for(d: Path) -> validate.Release:
    man = json.loads((d / "manifest.json").read_text())
    tools = json.loads((d / "bg3-tools.json").read_text())
    names = sorted({t["name"] for t in tools} - OFF)
    sc = pack.load_scenarios()[man["scenario"]["name"]]
    return validate.Release(
        suite=man["versions"]["suite"],
        versions={"harness": man["versions"]["harness"], "bench": man["versions"]["bench"]},
        pins=PINS,
        scenarios={
            sc["name"]: {
                "digest": man["scenario"]["digest"],  # the suite the pilot played (files edited since)
                "save": sc["start"]["save"],
                "save_sha1": sc["start"]["save_sha1"],
                "fingerprint": consistency.fingerprint(facts.load(d / "facts.jsonl")),
            }
        },
        conditions={
            "rules": {
                "tools": {
                    "allowlist_sha256": man["tools"]["allowlist_sha256"],
                    "names": names,
                    "defs_sha256": defs_digest(tools, names),
                },
                "prompts": {"pi": {"sha256": man["prompt"]["sha256"]}},
            }
        },
    )


VIDEO = {"youtube_id": "dQw4w9WgXcQ", "duration_s": 0, "mp4_sha256": None}
TICKET_CODES = ("T01", "T02", "T03", "T04", "T05", "T06", "T07")
NOT_TICKET_CODES = [c.code for c in codes.CHECKS if c.code not in TICKET_CODES]


def ctx_for(env: dict, duplicate: str | None = None) -> validate.Context:
    return validate.Context(
        duplicate=lambda sha, run_id: duplicate,
        near_copy=lambda seq: None,
        reference=lambda cell: None,
        oembed=lambda vid: {"title": f"{env['scenario']} · {env['model']['slug']} · {env['run_id']}"},
        duration=lambda vid: env["video"]["duration_s"],
    )


@pytest.fixture(params=[GOLD, FIGHT])
def good(request, tmp_path) -> tuple[Path, validate.Release]:
    d = good_run(tmp_path, request.param)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    p = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall})
    return p.bundle_dir, release_for(d)


def env_of(bdir: Path) -> dict:
    return json.loads((bdir / bundle.ENVELOPE).read_text())


def run(bdir: Path, release: validate.Release, duplicate: str | None = None) -> validate.Verdict:
    return validate.validate(bdir, release, where="job", ctx=ctx_for(env_of(bdir), duplicate))


def test_good_bundles_are_accepted(good):
    bdir, release = good
    v = run(bdir, release)
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is not True]
    not_run = {r.code for r in v.checks if r.ok is None}
    # no verified cell for the fixtures; packed before the validity summary, so no party turns for V01
    assert not_run == {"X07", "V01"}
    assert [r.code for r in v.checks] == [c.code for c in codes.CHECKS if c.code in {r.code for r in v.checks}]
    assert v.bundle_sha256 == bundle.sha256_bytes((bdir / bundle.ENVELOPE).read_bytes())
    doc = v.as_json()
    assert doc["accepted"] and doc["flags"] == [] and len(doc["checks"]) == len(NOT_TICKET_CODES)


def test_a_run_whose_first_snapshot_came_late_is_accepted_with_x01_not_checkable(tmp_path):
    """Runs recorded before the harness took a snapshot at the start (their first one a poll in, 15.8 s): X01 can't
    say what the start state was, so it is null, not a pass; G01 still scores from the published start state."""
    d = good_run(tmp_path, GOLD, start_snapshot=False)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    v = run(bdir, release_for(d))
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is not True]
    x01 = next(r for r in v.checks if r.code == "X01")
    assert (x01.ok, x01.detail) == (None, "not checkable: first snapshot at 15.8 s")


def test_panel_runs_its_checks_offline(good):
    bdir, release = good
    v = validate.validate(bdir, release, where="panel")
    assert v.accepted
    codes_run = {r.code for r in v.checks}
    assert codes_run == {c.code for c in codes.CHECKS if "panel" in c.where} - set(TICKET_CODES)
    assert {r.code for r in v.checks if r.ok is None} == {"E01", "V01"}  # no YouTube lookup injected; no summary


def test_draft_bundle_before_rendering(tmp_path):
    d = good_run(tmp_path, FIGHT)
    (d / "render.json").unlink()
    (d / bundle.FRAMES_TAR).unlink()
    p = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1))
    v = validate.validate(p.bundle_dir, release_for(d), where="panel", submission=False)
    assert v.accepted and {r.code for r in v.checks if r.ok is None} == {"E01", "E03", "E04", "V01"}
    v = validate.validate(p.bundle_dir, release_for(d), where="panel")
    assert not v.accepted and {"E01", "E03", "E04"} <= set(v.failed)


def test_render_from_the_packed_bundle_then_added(tmp_path):
    """The order the panel runs: pack, render from the packed bundle with its run_hash, add render.json and the
    frames (tarred by pack), then the whole bundle validates."""
    d = good_run(tmp_path, FIGHT)
    render = json.loads((d / "render.json").read_text())
    (d / "render.json").unlink()
    (d / bundle.FRAMES_TAR).unlink()
    p = pack.pack(
        d,
        tmp_path / "out",
        attempt=pack.Attempt(1),
        video=VIDEO | {"duration_s": render["video_end"] - render["video_start"]},
    )
    rdir = tmp_path / "render"
    (rdir / "frames").mkdir(parents=True)
    (rdir / "render.json").write_text(json.dumps(render | {"run_hash": p.envelope["run_hash"]}))
    n = round((render["video_end"] - render["video_start"]) / validate.FRAME_EVERY_S)
    for i in range(n):
        (rdir / "frames" / f"{i}.jpg").write_bytes(jpeg())
    q = pack.add_render(rdir, tmp_path / "out")
    assert q.envelope["run_hash"] == p.envelope["run_hash"] and q.bundle_sha256 != p.bundle_sha256
    with tarfile.open(q.bundle_dir / bundle.FRAMES_TAR) as tar:
        assert tar.getnames() == [f"frames/{i}.jpg" for i in range(n)]
    with tarfile.open(q.archive) as tar:
        assert sorted(tar.getnames()) == sorted(x.name for x in q.bundle_dir.iterdir())
    v = run(q.bundle_dir, release_for(d))
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is False]
    with pytest.raises(pack.PackError, match="already holds a render"):
        pack.add_render(rdir, tmp_path / "out")


def test_a_bundle_packed_without_its_video_is_accepted_once_add_video_sets_it(tmp_path):
    """The panel packs before the upload to YouTube (video null: E01 rejects at the site), then sets the video."""
    d = good_run(tmp_path, FIGHT)
    render = json.loads((d / "render.json").read_text())
    p = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1))
    assert "E01" in run(p.bundle_dir, release_for(d)).failed
    (d / pack.VIDEO).write_bytes(mp4(render["video_end"] - render["video_start"]))
    q = pack.add_video(d, tmp_path / "out", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert q.envelope["run_hash"] == p.envelope["run_hash"]
    v = run(q.bundle_dir, release_for(d))
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is False]


def test_add_render_refuses_another_runs_render(tmp_path):
    d = good_run(tmp_path, FIGHT)
    render = json.loads((d / "render.json").read_text())
    (d / "render.json").unlink()
    (d / bundle.FRAMES_TAR).unlink()
    pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1))
    rdir = tmp_path / "render"
    (rdir / "frames").mkdir(parents=True)
    (rdir / "render.json").write_text(json.dumps(render | {"run_hash": "0" * 64}))
    with pytest.raises(pack.PackError, match="another run_hash"):
        pack.add_render(rdir, tmp_path / "out")
    (rdir / "render.json").write_text(json.dumps(render))
    (rdir / "frames" / "cover.png").write_bytes(b"x")
    with pytest.raises(pack.PackError, match="not frames"):
        pack.add_render(rdir, tmp_path / "out")


def rehash(bdir: Path, render: bool = True) -> None:
    """bundle.json made to list the files as they are now, with render.json's run_hash to match (a forger's
    re-hash; the video's strip would still show the old run hash)."""
    env = env_of(bdir)
    files = {p.name: p.read_bytes() for p in bdir.iterdir() if p.name != bundle.ENVELOPE}
    if render and "render.json" in files:
        edit_json(bdir, "render.json", lambda r: r.update(run_hash=bundle.run_hash(files)))
    env["files"] = [
        {"name": p.name, "sha256": bundle.sha256_bytes(p.read_bytes()), "bytes": p.stat().st_size}
        for p in sorted(bdir.iterdir())
        if p.name != bundle.ENVELOPE
    ]
    env["run_hash"] = bundle.run_hash({p.name: p.read_bytes() for p in bdir.iterdir() if p.name != bundle.ENVELOPE})
    (bdir / bundle.ENVELOPE).write_bytes(bundle.canonical_bytes(env))


def edit_json(bdir: Path, name: str, fn: Callable[[dict], None]) -> None:
    doc = json.loads((bdir / name).read_text())
    fn(doc)
    (bdir / name).write_text(json.dumps(doc, indent=1, sort_keys=True))


def declare(bdir: Path, **model) -> None:
    """Change the declared model fields in the manifest and bundle.json alike (F03 checks they agree)."""
    edit_json(bdir, "manifest.json", lambda m: m["model"].update(model))
    edit_json(bdir, bundle.ENVELOPE, lambda e: e["model"].update(model))
    if "slug" in model:  # the cell names the slug too (F03)
        edit_json(bdir, bundle.ENVELOPE, lambda e: e["attempt"].update(cell=_with_slug(e, model["slug"])))


def _with_slug(env: dict, slug: str) -> str:
    sc, _, cond = env["attempt"]["cell"].split("/")
    return f"{sc}/{slug}/{cond}"


def edit_facts(bdir: Path, fn: Callable[[list[dict]], None]) -> None:
    rows = jsonl((bdir / "facts.jsonl").read_text())
    fn(rows)
    write_jsonl(bdir / "facts.jsonl", rows)


def add_event(bdir: Path, **ev) -> None:
    rows = jsonl((bdir / "S001.events.jsonl").read_text())
    last = rows[-2]  # before session_end
    rows.insert(-1, {"v": 1, "seq": last["seq"], "t": last["t"], "src": "client"} | ev)
    for i, r in enumerate(rows):
        r["seq"] = i
    write_jsonl(bdir / "S001.events.jsonl", rows)


def more_gold(rows: list[dict]) -> None:
    for snap in [r for r in rows if r["kind"] == "snapshot"][1:]:  # the start state stays as published
        snap["gold"] += 5000


def bad_start(rows: list[dict]) -> None:
    snap = next(r for r in rows if r["kind"] == "snapshot")
    snap["party"][0]["level"] += 1


def foreign_start(rows: list[dict]) -> None:
    # REVIEW-4 2.5: foreign_save was the runner's own flag; the facts' first load mark names the save that was loaded
    next(r for r in rows if r.get("mark") == "load")["detail"] = "Tav-1__SCN-another_run"


def pins(m: dict) -> None:
    m["pins"]["game_build"] = "1"


def prompt(m: dict) -> None:
    m["prompt"]["sha256"] = "0" * 64


def schema(r: dict) -> None:
    del r["valid"]


def oversize(bdir: Path) -> None:
    with (bdir / "rolls.jsonl").open("a") as f:
        f.write(" " * (bundle.MAX_FILE_BYTES + 1))


TAMPERS: dict[str, tuple[str, Callable[[Path], None]]] = {
    "edited gold": ("G01", lambda b: edit_facts(b, more_gold)),
    "missing file": ("F01", lambda b: (b / "facts.jsonl").unlink()),
    "home path": ("S01", lambda b: add_event(b, kind="text", text=f"[Image: source: {HOME}]")),
    "wrong pins": ("P02", lambda b: edit_json(b, "manifest.json", pins)),
    "wrong prompt hash": ("C01", lambda b: edit_json(b, "manifest.json", prompt)),
    "duplicate run id": ("D01", lambda b: None),
    "bad start snapshot": ("X01", lambda b: edit_facts(b, bad_start)),
    "foreign start save": ("X03", lambda b: edit_facts(b, foreign_start)),
    "extra tool": ("A02", lambda b: add_event(b, kind="tool_call", tool="teleport", args={}, call_id="x")),
    "reload without the condition": ("A02", lambda b: add_event(b, kind="tool_call", tool="load_game", args={})),
    "hidden reasoning": ("S02", lambda b: add_event(b, kind="thinking", text="secret plan")),
    "undeclared effort": ("C04", lambda b: declare(b, reasoning_effort="low")),
    "another model": ("C04", lambda b: declare(b, slug="deepseek-v4-pro")),
    "oversize": ("F01", oversize),
    "bad schema": ("F03", lambda b: edit_json(b, "result.json", schema)),
}


@pytest.mark.parametrize("what", sorted(TAMPERS))
def test_tampered_copies_are_rejected_by_their_code(tmp_path, what):
    d = good_run(tmp_path, GOLD)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    code, tamper = TAMPERS[what]
    tamper(bdir)
    if what != "missing file":
        rehash(bdir)
    v = run(bdir, release_for(d), duplicate="an accepted submission has this run id" if code == "D01" else None)
    assert not v.accepted
    assert code in v.failed, v.failed
    if what in (
        "edited gold",
        "wrong pins",
        "duplicate run id",
        "bad start snapshot",
        "extra tool",
        "undeclared effort",
        "foreign start save",
    ):
        assert v.failed == [code]


def test_attempt_cell_of_another_cell_fails_f03(good):
    """X07 picks its reference set by attempt.cell, so a cell naming another scenario/model/condition is refused."""
    bdir, release = good
    edit_json(bdir, bundle.ENVELOPE, lambda e: e["attempt"].update(cell="act1_gold_1000/deepseek-v4-pro/default"))
    rehash(bdir)
    v = run(bdir, release)
    assert v.failed == ["F03"]
    assert "attempt.cell" in next(r.detail for r in v.checks if r.code == "F03")


def test_render_for_another_run_fails_e03(good):
    bdir, release = good
    edit_json(bdir, "render.json", lambda r: r.update(run_hash="0" * 64))
    rehash(bdir, render=False)
    assert run(bdir, release).failed == ["E03"]


def test_render_event_names_its_log(good):
    bdir, release = good
    edit_json(bdir, "render.json", lambda r: r["events"][0].update(file="S001-c9.events.jsonl"))
    rehash(bdir)
    assert run(bdir, release).failed == ["E03"]


def test_stale_run_hash_fails_f02(good):
    bdir, release = good
    env = env_of(bdir)
    env["run_hash"] = "0" * 64
    (bdir / bundle.ENVELOPE).write_bytes(bundle.canonical_bytes(env))
    assert run(bdir, release).failed == ["F02"]


def test_unhashed_edit_fails_f02(good):
    bdir, release = good
    (bdir / "result.json").write_text((bdir / "result.json").read_text().replace('"valid": true', '"valid": true '))
    env = env_of(bdir)
    for f in env["files"]:
        if f["name"] == "result.json":
            f["bytes"] = (bdir / "result.json").stat().st_size
    (bdir / bundle.ENVELOPE).write_bytes(bundle.canonical_bytes(env))
    assert run(bdir, release).failed == ["F02"]


def test_non_canonical_envelope_fails_f02(good):
    bdir, release = good
    (bdir / bundle.ENVELOPE).write_text(json.dumps(env_of(bdir), indent=1))
    assert run(bdir, release).failed == ["F02"]


def test_extra_file_fails_f01(good):
    bdir, release = good
    (bdir / "S001.jsonl").write_text("{}\n")
    v = run(bdir, release)
    assert v.failed == ["F01"] and all(r.ok is None for r in v.checks if r.code != "F01")


def test_frames_tar_with_other_paths_fails_e04(good):
    bdir, release = good
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        info = tarfile.TarInfo("../evil.sh")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    (bdir / bundle.FRAMES_TAR).write_bytes(out.getvalue())
    rehash(bdir)
    assert run(bdir, release).failed == ["E04"]


def test_flags_accept_with_a_flag(good):
    bdir, release = good
    edit_json(bdir, "result.json", lambda r: r.update(cost_usd=r["cost_usd"] * 2))
    rehash(bdir)
    v = run(bdir, release)
    assert "X05" in v.failed and v.flags == ["cost_mismatch"]


def test_pilot_bundle_reports_missing_pins(tmp_path):
    """A bundle of the pilot as written (no pins, no start save sha1, deaths 0) fails P01/P02 and G02, not F*."""
    d = tmp_path / "b"
    d.mkdir()
    with tarfile.open(FIXTURES / f"{FIGHT}.bundle.tar.gz") as tar:
        tar.extractall(d, filter="data")
    v = validate.validate(d, release_for(d), where="panel", submission=False)
    failed = set(v.failed)
    assert {"P01", "P02", "G02"} <= failed and not any(c.startswith("F") for c in failed)
    assert "missing pins" in next(r.detail for r in v.checks if r.code == "P02")


def first(rows: list[dict], kind: str, **match) -> dict:
    return next(r for r in rows if r["kind"] == kind and all(r.get(k) == v for k, v in match.items()))


def edit_events(bdir: Path, fn: Callable[[list[dict]], None]) -> None:
    rows = jsonl((bdir / "S001.events.jsonl").read_text())
    fn(rows)
    write_jsonl(bdir / "S001.events.jsonl", rows)


def insert_fact(rows: list[dict], at: int, **rec) -> None:
    rows.insert(at + 1, {"v": 1, "kind": "event", "t": rows[at]["t"]} | rec)


# Records that are valid JSON and pass the old F03 (version, kind, time order) but break what later checks read:
# each is rejected with a code, never a crash.
MALFORMED: dict[str, tuple[str, Callable[[Path], None]]] = {
    "party not a list": ("F03", lambda b: edit_facts(b, lambda rows: first(rows, "snapshot").update(party="x"))),
    "level a string": (
        "F03",
        lambda b: edit_facts(b, lambda rows: first(rows, "snapshot")["party"][0].update(level="9")),
    ),
    "gold a string": ("F03", lambda b: edit_facts(b, lambda rows: first(rows, "snapshot").update(gold="x"))),
    "snapshot without party": ("F03", lambda b: edit_facts(b, lambda rows: first(rows, "snapshot").pop("party"))),
    "event without ev": ("F03", lambda b: edit_facts(b, lambda rows: first(rows, "event").pop("ev"))),
    "mark name a list": ("F03", lambda b: edit_facts(b, lambda rows: first(rows, "mark").update(mark=["run_start"]))),
    "tokens a string": ("F03", lambda b: edit_events(b, lambda rows: first(rows, "usage").update(tokens="x"))),
    "token count a string": (
        "F03",
        lambda b: edit_events(b, lambda rows: first(rows, "usage").update(tokens={"input": "1"})),
    ),
    "cost a dict": ("F03", lambda b: edit_events(b, lambda rows: first(rows, "usage").update(cost_usd={}))),
    "tool a list": ("F03", lambda b: edit_events(b, lambda rows: first(rows, "tool_call").update(tool=["a"]))),
    "session detail a list": (
        "F03",
        lambda b: edit_events(b, lambda rows: first(rows, "session_start").update(detail=[1])),
    ),
    "NaN args": ("F03", lambda b: edit_events(b, lambda rows: first(rows, "tool_call").update(args=float("nan")))),
    "session id a list": (
        "X06",
        lambda b: edit_events(b, lambda rows: first(rows, "session_start")["detail"].update(session=["S001"])),
    ),
}


@pytest.mark.parametrize("what", sorted(MALFORMED))
def test_malformed_records_are_rejected_by_a_code(tmp_path, what):
    d = good_run(tmp_path, FIGHT)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    code, tamper = MALFORMED[what]
    tamper(bdir)
    rehash(bdir)
    v = run(bdir, release_for(d))
    assert not v.accepted and v.failed == [code], [(r.code, r.detail) for r in v.checks if r.ok is False]


def test_a_check_that_cannot_read_its_input_fails_its_code():
    def broken(b):
        return b["missing"]

    ok, detail = validate._guarded(broken, {})
    assert ok is False and detail.startswith("malformed input: KeyError")


def loaded(facts_rows: list[dict], events: list[dict]) -> validate.Loaded:
    return validate.Loaded(Path("."), {}, {}, {}, {}, facts_rows, None, {"S001.events.jsonl": events}, {}, {}, {})


def call(t: float, tool: str) -> dict:
    return {"v": 1, "kind": "tool_call", "t": t, "tool": tool, "args": {}}


def ev(t: float, name: str, **kw) -> dict:
    return {"v": 1, "kind": "event", "t": t, "ev": name} | kw


def test_x03_trades_follow_a_trade_or_dialogue_call():
    assert consistency.x03_events_vs_facts(loaded([ev(110, "trade_open")], [call(100, "trade")])) == (True, "")
    assert consistency.x03_events_vs_facts(loaded([ev(150, "trade_open")], [call(100, "choose_dialogue")]))[0]
    for calls in ([call(100, "get_status")], [call(30, "trade")], [call(120, "trade")]):
        ok, detail = consistency.x03_events_vs_facts(loaded([ev(110, "trade_open")], calls))
        assert ok is False and "trades opened" in detail
    assert consistency.x03_events_vs_facts(loaded([], [call(100, "trade")])) == (True, "")  # a failed trade call


def test_x03_party_kills_follow_a_tool_call():
    kill = ev(200, "kill", victim="Goblin", by_party=True)
    assert consistency.x03_events_vs_facts(loaded([kill], [call(100, "combat_turn")])) == (True, "")
    ok, detail = consistency.x03_events_vs_facts(loaded([kill], [call(50, "combat_turn")]))
    assert ok is False and "kills by the party" in detail
    other = ev(200, "kill", victim="Goblin", by_party=False)  # an ally's or a trap's: no call needed
    assert consistency.x03_events_vs_facts(loaded([other], [])) == (True, "")


def test_inserted_party_kill_fails_x03(tmp_path):
    d = good_run(tmp_path, GOLD)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    edit_facts(bdir, lambda rows: insert_fact(rows, 0, ev="kill", victim="Someone", by_party=True))  # before any call
    rehash(bdir)
    v = run(bdir, release_for(d))  # G01 fails too: the scenario's goal forbids kills
    assert "X03" in v.failed and "kills by the party" in next(r.detail for r in v.checks if r.code == "X03")


def test_a_run_with_a_profiles_tools_off_is_checked_against_the_variant(good):
    """A pi model without image input is served the condition minus the screenshot tools: the release lists that as
    a variant, and the run's manifest allowlist picks it."""
    bdir, release = good
    rules = release.conditions["rules"]
    other = {
        "tools": {"allowlist_sha256": "0" * 64, "count": 1, "names": ["x"]},
        "prompts": {"pi": {"sha256": "1" * 64}},
    }
    without = validate.Release(release.suite, release.versions, release.pins, release.scenarios, {"rules": other})
    assert {"C01", "C02"} <= set(run(bdir, without).failed)
    variant = validate.Release(
        release.suite,
        release.versions,
        release.pins,
        release.scenarios,
        {"rules": other | {"variants": {"screenshots": rules}}},
    )
    v = run(bdir, variant)
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is False]


def jpeg_with(marker: int, text: str) -> bytes:
    body = text.encode()
    return b"\xff\xd8" + bytes([0xFF, marker]) + (len(body) + 2).to_bytes(2, "big") + body + jpeg()[2:]


@pytest.mark.parametrize("marker", [0xFE, 0xE1])  # a JPEG comment, an EXIF segment
def test_job_s01_scans_the_frames_text_segments(good, marker):
    bdir, release = good
    with tarfile.open(bdir / bundle.FRAMES_TAR) as old:
        n = len(old.getnames())
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for i in range(n):
            data = jpeg_with(marker, f"rendered from {HOME}") if i == 1 else jpeg()
            info = tarfile.TarInfo(f"frames/{i}.jpg")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    (bdir / bundle.FRAMES_TAR).write_bytes(out.getvalue())
    rehash(bdir)
    v = validate.validate(bdir, release, where="job", ctx=ctx_for(env_of(bdir)))
    assert v.failed == ["S01"] and "frames.tar" in next(r.detail for r in v.checks if r.code == "S01")


def edit_env(bdir: Path, fn: Callable[[dict], None]) -> None:
    env = env_of(bdir)
    fn(env)
    (bdir / bundle.ENVELOPE).write_bytes(bundle.canonical_bytes(env))


def settings(rows: list[dict]) -> dict:
    return first(rows, "mark", mark="settings")["detail"]


def frames(bdir: Path, jpegs: list[bytes]) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for i, data in enumerate(jpegs):
            info = tarfile.TarInfo(f"frames/{i}.jpg")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    (bdir / bundle.FRAMES_TAR).write_bytes(out.getvalue())


def frame_count(bdir: Path) -> int:
    with tarfile.open(bdir / bundle.FRAMES_TAR) as tar:
        return len(tar.getnames())


def nested(depth: int) -> object:
    return [nested(depth - 1)] if depth else 0


def bad_gold(rows: list[dict]) -> None:
    for r in rows:
        if r["kind"] == "snapshot":
            r["gold"] = "x"


def replace_dir(bdir: Path, name: str) -> None:
    (bdir / name).unlink()
    (bdir / name).mkdir()


def rel(**kw) -> Callable[[validate.Release], validate.Release]:
    return lambda r: dataclasses.replace(r, **{k: (v(r) if callable(v) else v) for k, v in kw.items()})


def cond(fn: Callable[[dict], dict]) -> Callable[[validate.Release], dict]:
    return lambda r: {"rules": fn(dict(r.conditions["rules"]))}


def edit_tool(bdir: Path, key: str, value: object) -> None:
    """One served tool's definition changed in bg3-tools.json (the first allowed one: names stay the same)."""
    tools = json.loads((bdir / "bg3-tools.json").read_text())
    tool = next(t for t in tools if t["name"] not in OFF)
    tool[key] = value
    (bdir / "bg3-tools.json").write_text(json.dumps(tools))


def test_a_release_without_defs_sha256_does_not_check_the_definitions(tmp_path):
    """bench-v0.8/v0.9's releases pin names only: their bundles re-validate unchanged, an edited description too."""
    d = good_run(tmp_path, FIGHT)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    edit_tool(bdir, "description", "a description of another build")
    rehash(bdir)
    names_only = cond(lambda c: {**c, "tools": {k: v for k, v in c["tools"].items() if k != "defs_sha256"}})
    release = rel(conditions=names_only)(release_for(d))
    v = validate.validate(bdir, release, where="job", ctx=ctx_for(env_of(bdir)))
    assert "C02" not in v.failed, [(r.code, r.detail) for r in v.checks if r.ok is False]


def unlinked(name: str) -> Callable[[Path], None]:
    return lambda b: (b / name).unlink()


# (code, tamper, rehash it, the release changed, the context's lookups changed): one failure branch each.
ERRORS: dict[str, tuple] = {
    "unreadable bundle.json": ("F01", lambda b: (b / bundle.ENVELOPE).write_bytes(b"{"), False, None, {}),
    "a listed name is a folder": ("F01", lambda b: replace_dir(b, "rolls.jsonl"), False, None, {}),
    "a size differs": (
        "F01",
        lambda b: (b / "facts.jsonl").write_bytes((b / "facts.jsonl").read_bytes() + b"\n"),
        False,
        None,
        {},
    ),
    "many schema errors": (
        "F03",
        lambda b: edit_facts(b, bad_gold),
        True,
        None,
        {},
    ),
    "manifest missing": ("F03", unlinked("manifest.json"), True, None, {}),
    "deep JSON": (
        "F03",
        lambda b: (b / "bg3-tools.json").write_text(json.dumps([{"name": "deep", "x": nested(40)}])),
        True,
        None,
        {},
    ),
    "facts back in time": ("F03", lambda b: edit_facts(b, lambda rows: rows[-1].update(t=0)), True, None, {}),
    "no events log": ("F03", unlinked("S001.events.jsonl"), True, None, {}),
    "events out of order": (
        "F03",
        lambda b: edit_events(b, lambda rows: rows[2].update(seq=rows[1]["seq"])),
        True,
        None,
        {},
    ),
    "model differs": ("F03", lambda b: edit_env(b, lambda e: e["model"].update(slug="x")), False, None, {}),
    "client differs": ("F03", lambda b: edit_env(b, lambda e: e["client"].update(version="0")), False, None, {}),
    "invalid run": (
        "F04",
        lambda b: edit_json(b, "result.json", lambda r: r.update(valid=False, invalid_reason="operator")),
        True,
        None,
        {},
    ),
    "another suite": ("P01", None, False, rel(suite="bench-v9.9"), {}),
    "another harness": ("P01", None, False, rel(versions=lambda r: {**r.versions, "harness": "0.0.0"}), {}),
    "scenario not released": ("P01", None, False, rel(scenarios={}), {}),
    "scenario digest": (
        "P01",
        None,
        False,
        rel(scenarios=lambda r: {n: {**s, "digest": "0" * 16} for n, s in r.scenarios.items()}),
        {},
    ),
    "dirty repo": (
        "P02",
        lambda b: edit_json(b, "manifest.json", lambda m: m["pins"]["repo"].update(dirty=True)),
        True,
        None,
        {},
    ),
    "condition not released": ("C01", None, False, rel(conditions={}), {}),
    "no prompt for the client": (
        "C01",
        None,
        False,
        rel(conditions=cond(lambda c: {**c, "prompts": {"claude": {"sha256": "0" * 64}}})),
        {},
    ),
    "allowlist differs": (
        "C01",
        None,
        False,
        rel(conditions=cond(lambda c: {**c, "tools": {**c["tools"], "allowlist_sha256": "0" * 64}})),
        {},
    ),
    "tool list missing": ("C02", unlinked("bg3-tools.json"), True, None, {}),
    "a tool not served": (
        "C02",
        lambda b: (b / "bg3-tools.json").write_text(json.dumps(json.loads((b / "bg3-tools.json").read_text())[1:])),
        True,
        None,
        {},
    ),
    "a tool's description edited": (
        "C02",
        lambda b: edit_tool(b, "description", "a description of another build"),
        True,
        None,
        {},
    ),
    "a tool's parameters edited": ("C02", lambda b: edit_tool(b, "inputSchema", {"type": "object"}), True, None, {}),
    "a tool's client hint edited": ("C02", lambda b: edit_tool(b, "_meta", {}), True, None, {}),
    "instructions missing": ("C02", unlinked("bg3-instructions.txt"), True, None, {}),
    "instructions edited": ("C02", lambda b: (b / "bg3-instructions.txt").write_text("other"), True, None, {}),
    "caps differ": (
        "C03",
        lambda b: edit_json(b, "manifest.json", lambda m: m["caps"].update(run_hours=9)),
        True,
        None,
        {},
    ),
    "seed differs": ("C03", lambda b: edit_json(b, "manifest.json", lambda m: m.update(seed=1)), True, None, {}),
    "seed not applied": (
        "C03",
        lambda b: edit_facts(b, lambda rows: settings(rows)["seed"]["applied"].update(base_seed=1)),
        True,
        None,
        {},
    ),
    "difficulty differs": (
        "C03",
        lambda b: edit_facts(b, lambda rows: settings(rows).update(difficulty="Tactician")),
        True,
        None,
        {},
    ),
    "video doesn't resolve": ("E01", None, False, None, {"oembed": lambda vid: None}),
    "video of another run": ("E01", None, False, None, {"oembed": lambda vid: {"title": "something else"}}),
    "video too long": ("E02", None, False, None, {"duration": lambda vid: 99999.0}),
    "render out of order": (
        "E03",
        lambda b: edit_json(b, "render.json", lambda r: r["events"].reverse()),
        True,
        None,
        {},
    ),
    "rolls missing": ("X04", unlinked("rolls.jsonl"), True, None, {}),  # result.luck stays
    "frames unreadable": ("E04", lambda b: (b / bundle.FRAMES_TAR).write_bytes(b"x" * 1024), True, None, {}),
    "a frame not a JPEG": ("E04", lambda b: frames(b, [b"GIF89a"] * frame_count(b)), True, None, {}),
    "too few frames": ("E04", lambda b: frames(b, [jpeg()]), True, None, {}),
}


@pytest.mark.parametrize("what", sorted(ERRORS))
def test_each_failure_branch_names_its_code(tmp_path, what):
    code, tamper, reseal, change, lookups = ERRORS[what]
    d = good_run(tmp_path, FIGHT)
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    bdir = pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir
    if tamper is not None:
        tamper(bdir)
    if reseal:
        rehash(bdir)
    release = release_for(d)
    if change is not None:
        release = change(release)
    base = ctx_for({} if what == "unreadable bundle.json" else env_of(bdir))  # its lookups read env when called
    ctx = dataclasses.replace(base, **lookups)
    v = validate.validate(bdir, release, where="job", ctx=ctx)
    assert code in v.failed, [(r.code, r.detail) for r in v.checks if r.ok is False]
    assert not v.accepted


def test_lookups_that_cannot_answer_leave_e02_open(good):
    bdir, release = good
    for ctx in (validate.Context(), dataclasses.replace(ctx_for(env_of(bdir)), duration=lambda vid: None)):
        e02 = next(r for r in validate.validate(bdir, release, where="job", ctx=ctx).checks if r.code == "E02")
        assert e02.ok is None


def test_validate_cli_prints_the_verdict(good, tmp_path, capsys):
    bdir, release = good
    doc = {
        "schema": 1,
        "kind": "bg3bench.release",
        "about": "test",
        "suite": release.suite,
        "versions": release.versions,
        "pins": release.pins,
        "scenarios": {n: {**s, "save": None} for n, s in release.scenarios.items()},
        "saves": [],
        "conditions": {
            c: {
                **e,
                "tools": {**e["tools"], "count": len(e["tools"]["names"])},
                "prompts": {k: {**p, "condition": "rules"} for k, p in e["prompts"].items()},
            }
            for c, e in release.conditions.items()
        },
    }
    (tmp_path / "release.json").write_text(json.dumps(doc))
    code = validate.main([str(bdir), "--release", str(tmp_path / "release.json"), "--draft"])
    out = json.loads(capsys.readouterr().out)
    assert code == (0 if out["accepted"] else 1) and out["checks"]


def test_worker_scope_runs_only_the_workers_checks(good):
    bdir, release = good
    v = validate.validate(bdir, release, where="worker")
    assert {r.code for r in v.checks} == {c.code for c in codes.CHECKS if "worker" in c.where} - set(TICKET_CODES)


def test_f01_holds_the_total_to_8_mib(tmp_path):
    cap = 8 * 1024 * 1024
    (tmp_path / bundle.ENVELOPE).write_bytes(b"{}")
    for n, ok in ((cap - 2, True), (cap - 1, False)):
        (tmp_path / "facts.jsonl").write_bytes(b"x" * n)
        got = validate.f01_files(tmp_path, {"files": [{"name": "facts.jsonl", "bytes": n}]})
        assert got[0] is ok, got


FIGHT_REC = {
    "v": 3,
    "session": "S001",
    "end": "combat_ended",
    "party": [{"name": "Tav", "hp": 10, "max_hp": 20, "downed": 0, "died": False}],
    "friendly": [{"caster": "Gale", "target": "Tav", "dmg": 4, "ally": False}],
    "consumables": {"used": ["Potion of Healing"], "unused": []},
    "position": ["our_high_ground"],
}


def packed_with_fights(tmp_path: Path, rows: list, name: str = "S001.fights.jsonl") -> tuple[Path, Path]:
    d = good_run(tmp_path, FIGHT)
    (d / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
    wall = json.loads((d / "result.json").read_text())["wall_s"]
    return d, pack.pack(d, tmp_path / "out", attempt=pack.Attempt(1), video=VIDEO | {"duration_s": wall}).bundle_dir


def test_a_fight_log_is_packed_accepted_and_read_by_the_run_card(tmp_path):
    d, bdir = packed_with_fights(tmp_path, [FIGHT_REC])
    env = env_of(bdir)
    assert "S001.fights.jsonl" in [f["name"] for f in env["files"]]
    files = {p.name: p.read_bytes() for p in bdir.iterdir() if p.name != bundle.ENVELOPE}
    assert env["run_hash"] == bundle.run_hash({n: b for n, b in files.items() if n != "S001.fights.jsonl"})
    v = run(bdir, release_for(d))  # render.json was made before the fight log was there: not a record file
    assert v.accepted, [(r.code, r.detail) for r in v.checks if r.ok is False]
    beh = behaviour.run_card(bdir)["beh"]
    assert (beh["fights"], beh["ends"], beh["hp_end"]) == (1, {"combat_ended": 1}, [0.5])
    assert (beh["friendly_hits"], beh["friendly_dmg"], beh["consumables_used"], beh["high_ground"]) == (1, 4, 1, 1)


@pytest.mark.parametrize(
    "rows, name",
    [
        ([FIGHT_REC], "S001-c1.fights.jsonl"),  # no S001-c1.events.jsonl in the bundle
        ([FIGHT_REC | {"party": "x"}], "S001.fights.jsonl"),
        ([{k: v for k, v in FIGHT_REC.items() if k != "v"}], "S001.fights.jsonl"),
        ([FIGHT_REC | {"friendly": [{"dmg": "4"}]}], "S001.fights.jsonl"),
        ([[1, 2]], "S001.fights.jsonl"),
    ],
)
def test_a_bad_fight_log_fails_f03(tmp_path, rows, name):
    d, bdir = packed_with_fights(tmp_path, rows, name)
    v = run(bdir, release_for(d))
    assert not v.accepted and v.failed == ["F03"], [(r.code, r.detail) for r in v.checks if r.ok is False]


def test_p02_holds_a_run_to_the_releases_code_pin():
    # REVIEW-4 2.1: a committed local bridge patch kept the repo clean and passed P02; from bench-v0.10 the release
    # pins the code (code_sha1) and the run's repo pin must cite it
    game = {"game_build": "1", "bg3le_sha256": "b" * 64, "mod_sha1": "c" * 40}
    man = {
        "pins": {
            "game_build": "1",
            "bg3le": {"sha256": "b" * 64},
            "mod": {"sha1": "c" * 40},
            "repo": {"commit": "abc", "dirty": False, "code_sha1": "d" * 40},
        }
    }

    def rel(pins: dict) -> validate.Release:
        return validate.Release("bench-v0.10", {}, pins, {}, {})

    assert validate.p02_pins(man, rel({**game, "code_sha1": "d" * 40})) == (True, "")
    ok, why = validate.p02_pins(man, rel({**game, "code_sha1": "e" * 40}))
    assert not ok and "the code differs from the release's" in why
    old = {**man, "pins": {**man["pins"], "repo": {"commit": "abc", "dirty": False}}}
    assert not validate.p02_pins(old, rel({**game, "code_sha1": "d" * 40}))[0]  # a run that cites no code pin
    assert validate.p02_pins(old, rel(game)) == (True, "")  # bench-v0.8/v0.9 releases have no code pin


def test_c04_names_the_model_or_effort_the_events_contradict(good):
    # REVIEW-4 2.2: nothing compared the declared model and effort with what the events say played. launch-v1's 36
    # DeepSeek runs declared reasoning_effort "medium" and pi served "high" in every one (profiles/deepseek-flash.toml
    # thinking_level_map: medium = false)
    bdir, release = good
    assert "C04" not in run(bdir, release).failed
    declare(bdir, reasoning_effort="medium")
    rehash(bdir)
    v = run(bdir, release)
    assert v.failed == ["C04"]
    assert next(r.detail for r in v.checks if r.code == "C04") == "served effort high, declared medium"


# --- validity checks V01-V05 (bg3bench.validity): wiring only, the detectors have their own tests (test_validity.py)

V_CODES = ("V01", "V02", "V03", "V04", "V05")


@dataclasses.dataclass(frozen=True)
class FakeCheck:
    check: str
    verdict: str
    cost_s: float = 0.0
    cost_pct: float | None = 0.0
    detail: str = ""

    def as_json(self) -> dict:
        return dataclasses.asdict(self) | {"evidence": [{"file": "S001.events.jsonl", "line": 3, "text": self.detail}]}


def fake_run(verdicts: dict[str, str], detail: str = "", seen: list | None = None):
    def check_run(events, facts_rows, manifest, summary, **kw):
        if seen is not None:
            seen.append(summary)
        return [FakeCheck(c, v, 30.0, 1.1, detail) for c, v in verdicts.items()]

    return check_run


def v_entries(v: validate.Verdict) -> dict[str, validate.Result]:
    return {r.code: r for r in v.checks if r.code.startswith("V")}


def test_validity_results_are_flag_entries_with_scrubbed_evidence(good, monkeypatch):
    bdir, release = good
    secret_path = HOME  # a home path in a tool result's text, quoted as evidence
    run_ = fake_run({"V01": "ok", "V02": "suspected", "V03": "ok", "V04": "not_run", "V05": "ok"}, secret_path)
    monkeypatch.setattr(validate.validity, "check_run", run_, raising=False)
    v = run(bdir, release)
    got = v_entries(v)
    assert [c for c in got] == list(V_CODES)
    assert {c: r.ok for c, r in got.items()} == {"V01": True, "V02": False, "V03": True, "V04": None, "V05": True}
    # a suspected harness fault flags the run for review; it never rejects it
    assert v.accepted and v.flags == ["harness_fault_suspected"]
    doc = json.dumps(v.as_json())
    assert secret_path not in doc and "someone" not in doc
    entry = next(c for c in v.as_json()["checks"] if c["code"] == "V02")
    assert entry["data"]["verdict"] == "suspected" and entry["data"]["evidence"][0]["file"] == "S001.events.jsonl"
    # the other checks' entries keep their shape: no data key
    assert all("data" not in c for c in v.as_json()["checks"] if not c["code"].startswith("V"))


@pytest.mark.parametrize(
    "verdicts",
    [
        {"V01": "ok", "V02": "ok", "V03": "ok", "V04": "ok"},  # one missing
        {"V01": "ok", "V02": "ok", "V03": "ok", "V04": "ok", "V05": "ok", "V06": "suspected"},  # an unknown one
        {"V01": "ok", "V02": "ok", "V03": "ok", "V04": "ok", "lost_party_turn": "suspected"},  # not a code
    ],
)
def test_a_validity_result_set_that_does_not_name_each_code_once_is_refused(good, monkeypatch, verdicts):
    bdir, release = good
    monkeypatch.setattr(validate.validity, "check_run", fake_run(verdicts), raising=False)
    v = run(bdir, release)
    got = v_entries(v)
    assert list(got) == list(V_CODES) and all(r.ok is None for r in got.values())
    assert all("not run" in r.detail for r in got.values()) and v.flags == [] and v.accepted


def test_a_detector_crash_leaves_the_v_checks_not_run(good, monkeypatch):
    bdir, release = good

    def boom(*a, **kw):
        raise ValueError("bad row")

    monkeypatch.setattr(validate.validity, "check_run", boom, raising=False)
    v = run(bdir, release)
    assert all(r.ok is None and "bad row" in r.detail for r in v_entries(v).values()) and v.flags == []


@pytest.mark.parametrize(
    "exc", [AssertionError("a detector's assert"), RecursionError("deep"), re.error("bad pattern")]
)
def test_any_detector_error_leaves_the_v_checks_not_run(good, monkeypatch, exc):
    """Not only the usual data errors: an assert, a recursion limit or a bad regex in a detector is a bug of ours too,
    so validate neither crashes nor flags the run (review A6)."""
    bdir, release = good

    def boom(*a, **kw):
        raise exc

    monkeypatch.setattr(validate.validity, "check_run", boom, raising=False)
    v = run(bdir, release)
    got = v_entries(v)
    assert sorted(got) == list(V_CODES) and v.flags == []
    assert all(r.ok is None and type(exc).__name__ in r.detail for r in got.values())


def test_a_bundle_without_validity_json_validates_as_before(good, monkeypatch):
    """Bundles packed before the validity checks: same run_hash, and the same Verdict apart from the new V entries."""
    bdir, release = good
    assert not (bdir / "validity.json").exists()
    files = {p.name: p.read_bytes() for p in bdir.iterdir() if p.name != bundle.ENVELOPE}
    assert bundle.run_hash(files) == env_of(bdir)["run_hash"]
    seen: list = []
    monkeypatch.setattr(
        validate.validity, "check_run", fake_run(dict.fromkeys(V_CODES, "ok"), seen=seen), raising=False
    )
    with_v = run(bdir, release).as_json()
    monkeypatch.setattr(validate, "validity_checks", lambda b, literals: [])
    without = run(bdir, release).as_json()
    assert seen == [None]  # no summary in the bundle
    assert [c for c in with_v["checks"] if not c["code"].startswith("V")] == without["checks"]
    assert {k: with_v[k] for k in with_v if k != "checks"} == {k: without[k] for k in without if k != "checks"}


def test_validity_json_is_schema_checked_and_handed_to_the_checks(good, monkeypatch):
    bdir, release = good
    summary = {
        "schema": "validity.v1",
        "party_turns": [{"t0": 1.0, "t1": 7.5, "who": "Tav", "src": "S001.metrics.jsonl:3"}],
    }
    (bdir / "validity.json").write_text(json.dumps(summary))
    rehash(bdir)
    seen: list = []
    monkeypatch.setattr(
        validate.validity, "check_run", fake_run(dict.fromkeys(V_CODES, "ok"), seen=seen), raising=False
    )
    v = run(bdir, release)
    assert v.accepted and seen == [summary]
    (bdir / "validity.json").write_text(json.dumps(summary | {"verdict": "ok"}))  # a summary holds no verdict
    rehash(bdir)
    assert "F03" in run(bdir, release).failed
