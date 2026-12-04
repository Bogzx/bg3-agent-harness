# pyright: basic
"""bg3bench.submission.pack and .scrub: a run dir -> a scrubbed, size-capped, deterministic bundle; refusals."""

from __future__ import annotations

import io
import json
import re
import tarfile
from pathlib import Path

import jsonschema
import pytest

from bg3bench import validity
from bg3bench.submission import bundle, pack, scrub

SCHEMA = Path(__file__).resolve().parents[1] / "schema"
FIXTURE = Path(__file__).parent / "fixtures" / "submission" / "fight_act2_balthazar.bundle.tar.gz"
GOLD = FIXTURE.with_name("act3_gold_max.bundle.tar.gz")
PILOT = Path("/data/Repos/ovh-e2e/runtime/sessions")  # the 2026-10-25 pilot's run dirs, where present
PILOT_RUNS = sorted(PILOT.glob("diverse-2026-10-25-*")) if PILOT.is_dir() else []
ID = "00000000-0000-4000-8000-000000000001"
# Personal-data shapes, built at run time so this file holds none (tools/ci/scrub.py scans the tree).
WIN, MAIL, STEAM, KEY = "C:" + "\\Users\\bob", "bob" + "@corp.io", "7656119" + "8000000042", "sk-" + "a" * 24


def run_dir(tmp_path: Path, fixture: Path = FIXTURE) -> Path:
    """The fixture bundle's files as a run dir (bundle.json dropped), plus files a run dir has that a bundle doesn't."""
    d = tmp_path / "run"
    d.mkdir()
    with tarfile.open(fixture) as tar:
        for m in tar.getmembers():
            f = tar.extractfile(m)
            if f is not None and m.name != bundle.ENVELOPE:
                (d / m.name).write_bytes(f.read())
    (d / "S001.jsonl").write_text('{"type":"thinking","text":"hidden"}\n')
    (d / "S001.log").write_text("log /home/someone/x\n")
    (d / "S001.pi").mkdir()
    (d / "saves").mkdir()
    return d


def do_pack(d: Path, out: Path, **kw) -> pack.Packed:
    return pack.pack(d, out, attempt=pack.Attempt(2, 1), new_id=lambda: ID, now=lambda: 1793000000.0, **kw)


def edit_json(path: Path, **changes) -> None:
    doc = json.loads(path.read_text())
    doc.update(changes)
    path.write_text(json.dumps(doc))


def test_pack_fixture_run(tmp_path):
    d = run_dir(tmp_path)
    p = do_pack(d, tmp_path / "out")
    env = p.envelope
    jsonschema.Draft202012Validator(bundle.schema()).validate(env)
    names = [f["name"] for f in env["files"]]
    assert names == sorted(names)
    assert set(names) == {
        "S001.events.jsonl", "bg3-instructions.txt", "bg3-tools.json", "facts.jsonl", "manifest.json",
        "pi-system.txt", "result.json", "rolls.jsonl",
    }  # fmt: skip
    for f in env["files"]:
        data = (p.bundle_dir / f["name"]).read_bytes()
        assert (bundle.sha256_bytes(data), len(data)) == (f["sha256"], f["bytes"])
    raw = (p.bundle_dir / bundle.ENVELOPE).read_bytes()
    assert bundle.is_canonical(raw) and p.bundle_sha256 == bundle.sha256_bytes(raw)
    assert env["attempt"] == {"n": 2, "unsubmitted_valid": 1, "cell": "fight_act2_balthazar/deepseek-flash/rules"}
    assert env["cost"]["kind"] == "billed" and env["scrub"] == {"version": 1, "replacements": 0}
    assert (env["bundle_id"], env["packed"], env["video"], env["versions"]["panel"]) == (ID, 1793000000.0, None, None)
    with tarfile.open(p.archive) as tar:
        assert sorted(tar.getnames()) == sorted([*names, bundle.ENVELOPE])


def test_a_maximise_run_is_packed_with_its_score_graded_again_from_the_start_state(tmp_path):
    """launch-v1 Sonnet x act3_gold_max was graded from its first snapshot (428 gold, after it sold junk) instead of
    the save's published 410: pack scores it again from the packed facts; the run dir's result.json stays."""
    d = run_dir(tmp_path, GOLD)
    rows = [json.loads(ln) for ln in (d / "facts.jsonl").read_text().splitlines()]
    first = next(r for r in rows if r["kind"] == "snapshot")
    first["gold"] = 428
    (d / "facts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    res = json.loads((d / "result.json").read_text())
    end = res["score"]["end"]
    old = {"fact": "gold", "start": 428, "end": end, "gain": end - 428, "peak": res["score"]["peak"]}
    edit_json(d / "result.json", score=old)
    kept = (d / "result.json").read_bytes()
    p = do_pack(d, tmp_path / "out")
    packed = json.loads((p.bundle_dir / "result.json").read_text())
    assert packed["score"] == {**old, "start": 410, "gain": end - 410, "start_from": "start_state"}
    assert {k: v for k, v in packed.items() if k != "score"} == {k: v for k, v in res.items() if k != "score"}
    assert (d / "result.json").read_bytes() == kept
    again = do_pack(p.bundle_dir, tmp_path / "again")  # already scored: packed as it is
    assert (again.bundle_dir / "result.json").read_bytes() == (p.bundle_dir / "result.json").read_bytes()


def test_pack_is_deterministic_and_refuses_a_used_out_dir(tmp_path):
    d = run_dir(tmp_path)
    a, b = do_pack(d, tmp_path / "a"), do_pack(d, tmp_path / "b")
    assert a.archive.read_bytes() == b.archive.read_bytes()
    with pytest.raises(pack.PackError, match="already holds"):
        do_pack(d, tmp_path / "a")


def test_render_and_frames_go_in_when_present(tmp_path):
    d = run_dir(tmp_path)
    (d / "render.json").write_text('{"video_start": 1, "video_end": 2, "fps": 15, "events": []}')
    (d / bundle.FRAMES_TAR).write_bytes(b"\0" * 1024)
    names = [f["name"] for f in do_pack(d, tmp_path / "out").envelope["files"]]
    assert {"render.json", bundle.FRAMES_TAR} <= set(names)


@pytest.mark.parametrize(
    ("file", "changes", "why"),
    [
        ("result.json", {"pilot": ["claude reads play/CLAUDE.md"]}, "a pilot run"),
        ("result.json", {"valid": False, "invalid_reason": "harness_failure"}, "an invalid run"),
        ("manifest.json", {"versions": {"bench": "0.99.0", "harness": "0.1.0", "suite": "bench-v0.99"}}, "released"),
        ("manifest.json", {"scenario": {"name": "nope", "digest": "0" * 16}}, "not in the suite"),
    ],
)
def test_refusals(tmp_path, file, changes, why):
    d = run_dir(tmp_path)
    edit_json(d / file, **changes)
    with pytest.raises(pack.PackError, match=why):
        do_pack(d, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_holdout_refused(tmp_path):
    d = run_dir(tmp_path)
    scenarios = pack.load_scenarios()
    scenarios["fight_act2_balthazar"] = scenarios["fight_act2_balthazar"] | {"holdout": True}
    with pytest.raises(pack.PackError, match="holdout"):
        do_pack(d, tmp_path / "out", scenarios=scenarios)


def test_missing_facts_refused(tmp_path):
    d = run_dir(tmp_path)
    (d / "facts.jsonl").unlink()
    with pytest.raises(pack.PackError, match=r"missing facts\.jsonl"):
        do_pack(d, tmp_path / "out")


def test_size_caps(tmp_path, monkeypatch):
    d = run_dir(tmp_path)
    monkeypatch.setattr(bundle, "MAX_FILE_BYTES", 50_000)
    with pytest.raises(pack.PackError, match="over 50000"):
        do_pack(d, tmp_path / "out")
    assert pack.size_problems({bundle.FRAMES_TAR: b"\0" * (bundle.MAX_FRAMES_BYTES + 1)})
    assert pack.size_problems({f"{i}.json": b"" for i in range(bundle.MAX_FILES + 1)})


def test_scrub_reaches_every_file(tmp_path):
    d = run_dir(tmp_path)
    lines = [
        {
            "v": 1,
            "seq": 0,
            "t": 1.0,
            "kind": "tool_result",
            "text": "[Image: source: /home/someone/.claude/a/shot.jpg]",
        },
        {
            "v": 1,
            "seq": 1,
            "t": 2.0,
            "kind": "text",
            "text": f"saved to {WIN}\\AppData\\x.lsv, mail {MAIL}",
        },
        {"v": 1, "seq": 2, "t": 3.0, "kind": "text", "text": f"steam {STEAM} key {KEY}"},
        {"v": 1, "seq": 3, "t": 4.0, "kind": "text", "text": "my secret is hunter2hunter2"},
    ]
    (d / "S001-c1.events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    edit_json(d / "manifest.json", profile={"name": "/home/someone/bg3/profiles/p.toml", "sha256": "0" * 64})
    p = do_pack(d, tmp_path / "out", literals=["hunter2hunter2", "short"])
    assert p.envelope["scrub"]["replacements"] == 7
    for f in p.envelope["files"]:
        assert scrub.file_hits(f["name"], (p.bundle_dir / f["name"]).read_bytes(), ["hunter2hunter2"]) == []
    ev = (p.bundle_dir / "S001-c1.events.jsonl").read_text()
    assert "[Image: source: <path>/shot.jpg]" in ev and "<path>/x.lsv" in ev and "<email>" in ev
    assert "<steam_id>" in ev and "<key>" in ev and "<env>" in ev
    assert json.loads((p.bundle_dir / "manifest.json").read_text())["profile"]["name"] == "<path>/p.toml"
    # the untouched files keep their bytes
    assert (p.bundle_dir / "facts.jsonl").read_bytes() == (d / "facts.jsonl").read_bytes()


def test_the_platform_pin_and_its_host_hash_are_packed_unscrubbed(tmp_path):
    """The owner's "Turn the hash on" (2026-12-04): pins.platform.host is published with the run, so the scrub keeps
    it, and the platform pin holds nothing else of the machine (the executable's path is relative to the game dir)."""
    d = run_dir(tmp_path)
    platform = {"os": "windows", "extender": {"name": "bg3se", "version": "33.0.0.0", "digest": "d" * 64},
                "game_exe": {"path": "bin/bg3_dx11.exe", "sha256": "e" * 64}, "host": "0123456789abcdef"}  # fmt: skip
    pins = json.loads((d / "manifest.json").read_text())["pins"]
    edit_json(d / "manifest.json", pins={**pins, "platform": platform})
    p = do_pack(d, tmp_path / "out")
    assert p.envelope["scrub"]["replacements"] == 0
    assert json.loads((p.bundle_dir / "manifest.json").read_text())["pins"]["platform"] == platform
    assert scrub.file_hits("manifest.json", (p.bundle_dir / "manifest.json").read_bytes()) == []


def test_scrub_keeps_noreply_and_references():
    s = scrub.Scrubber()
    text = "noreply@github.com x@users.noreply.github.com API_KEY=OPENROUTER_API_KEY http://example.org/a/b"
    assert s.text(text) == text and s.replacements == 0
    assert scrub.text_hits("/home/" + "bob/x") == ["path"]


def test_cost_kind():
    assert pack.cost_kind({"client": {"name": "claude"}}, []) == "notional"
    assert pack.cost_kind({"client": {"name": "pi"}}, [{"kind": "usage", "cost_usd": 0.1}]) == "billed"
    assert pack.cost_kind({"client": {"name": "pi"}}, [{"kind": "usage", "cost_usd": None}]) == "estimated"


def test_archive_bytes_are_stable():
    files = {"b.json": b"{}", "a.txt": b"x"}
    assert pack.archive_bytes(files) == pack.archive_bytes(dict(reversed(files.items())))
    with tarfile.open(fileobj=io.BytesIO(pack.archive_bytes(files))) as tar:
        assert [(m.name, m.mtime, m.uid) for m in tar.getmembers()] == [("a.txt", 0, 0), ("b.json", 0, 0)]


@pytest.mark.skipif(not PILOT_RUNS, reason="the pilot's run dirs are on the dev machine only")
def test_pilot_run_dirs(tmp_path):
    packed = refused = 0
    for i, d in enumerate(PILOT_RUNS):
        if not (d / "manifest.json").is_file():
            continue
        try:
            p = pack.pack(d, tmp_path / str(i), attempt=pack.Attempt(1))
        except pack.PackError as e:
            assert "pilot" in str(e) or "invalid" in str(e)
            refused += 1
            continue
        packed += 1
        assert p.archive.stat().st_size <= 2_000_000
        for f in p.envelope["files"]:
            assert scrub.file_hits(f["name"], (p.bundle_dir / f["name"]).read_bytes()) == []
    assert packed >= 5 and refused >= 20


def test_refusal_needs_a_scenario_digest(tmp_path):
    d = run_dir(tmp_path)
    man, res = json.loads((d / "manifest.json").read_text()), json.loads((d / "result.json").read_text())
    man["scenario"]["digest"] = None
    assert (
        pack.refusal(man, res, pack.load_scenarios(), [man["versions"]["suite"]])
        == "the manifest has no scenario digest"
    )


def test_size_problems_count_the_total(monkeypatch):
    monkeypatch.setattr(bundle, "MAX_TOTAL_BYTES", 10)
    assert pack.size_problems({"a": b"x" * 11}) == ["11 bytes in all, over 10"]


def render_dir(tmp_path: Path, run_hash: str, frames: int = 0) -> Path:
    r = tmp_path / "render"
    r.mkdir()
    (r / "render.json").write_text(
        json.dumps({"schema": 1, "run_hash": run_hash, "video_start": 0, "video_end": 1, "fps": 15, "events": []})
    )
    if frames:
        (r / "frames").mkdir()
        for i in range(frames):
            (r / "frames" / f"{i}.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    return r


def test_add_render_without_frames(tmp_path):
    p = do_pack(run_dir(tmp_path), tmp_path / "out")
    q = pack.add_render(render_dir(tmp_path, p.envelope["run_hash"]), tmp_path / "out")
    names = {f["name"] for f in q.envelope["files"]}
    assert "render.json" in names and bundle.FRAMES_TAR not in names


def test_add_render_over_the_caps(tmp_path, monkeypatch):
    p = do_pack(run_dir(tmp_path), tmp_path / "out")
    monkeypatch.setattr(bundle, "MAX_TOTAL_BYTES", sum(f.stat().st_size for f in p.bundle_dir.iterdir()) + 1)
    with pytest.raises(pack.PackError, match="refused"):
        pack.add_render(render_dir(tmp_path, p.envelope["run_hash"]), tmp_path / "out")
    assert not (p.bundle_dir / "render.json").exists()


def test_cli(tmp_path, capsys):
    d = run_dir(tmp_path)
    assert pack.main([str(d), str(tmp_path / "out"), "--attempt", "1"]) == 0
    env = json.loads((tmp_path / "out" / "bundle" / bundle.ENVELOPE).read_text())
    assert "bundle " in capsys.readouterr().out
    assert pack.main([str(d), str(tmp_path / "out"), "--attempt", "1"]) == 1  # the out dir holds a bundle
    assert "already holds" in capsys.readouterr().err
    r = render_dir(tmp_path, env["run_hash"], frames=2)
    assert pack.main([str(r), str(tmp_path / "out"), "--add-render"]) == 0
    with tarfile.open(tmp_path / "out" / "bundle" / bundle.FRAMES_TAR) as tar:
        assert tar.getnames() == ["frames/0.jpg", "frames/1.jpg"]
    with pytest.raises(SystemExit):
        pack.main([str(d), str(tmp_path / "x")])  # --attempt is required to pack
    assert pack.main([str(tmp_path / "nothing"), str(tmp_path / "y"), "--attempt", "1"]) == 1
    assert "not a run dir" in capsys.readouterr().err


def test_scrub_replaces_a_secret_and_reads_tars():
    s = scrub.Scrubber()
    assert s.text("API_KEY=" + "x" * 20 + " rest") == "API_KEY=<secret> rest"
    assert scrub.file_hits("x.bin", b"API_KEY=" + b"x" * 20) == []  # an unknown binary: not text
    assert scrub.file_hits("x.json", b"{broken API_KEY=" + b"x" * 20 + b" ") == ["secret"]  # scanned as text
    assert scrub.tar_texts(b"not a tar" * 100) == []
    quant = b"\xff\xdb\x00\x04ab"  # a quantisation table: no text in it
    comment = b"\xff\xfe\x00\x07hello"
    assert scrub.jpeg_texts(b"\xff\xd8" + quant + comment + b"\xff\xda\x00\x02") == ["hello"]


def test_the_total_cap_is_the_sites_8_mib():
    cap = 8 * 1024 * 1024
    assert bundle.MAX_TOTAL_BYTES == cap
    assert pack.size_problems({"bundle.json": b"{}", "facts.jsonl": b"x" * (cap - 2)}) == []
    assert pack.size_problems({"bundle.json": b"{}", "facts.jsonl": b"x" * (cap - 1)}) == [
        f"{cap + 1} bytes in all, over {cap}"
    ]


def box(kind: bytes, payload: bytes, large: bool = False) -> bytes:
    if large:  # size 1: the 64-bit size follows the type
        return (1).to_bytes(4, "big") + kind + (16 + len(payload)).to_bytes(8, "big") + payload
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def mp4(seconds: float, version: int = 0, large: bool = False) -> bytes:
    """A minimal MP4: ftyp, an mdat, then moov with its mvhd (timescale 1000), as ffmpeg writes it (moov last)."""
    dur = round(seconds * 1000)
    if version == 1:
        mvhd = bytes([1, 0, 0, 0]) + bytes(16) + (1000).to_bytes(4, "big") + dur.to_bytes(8, "big") + bytes(80)
    else:
        mvhd = bytes(4) + bytes(8) + (1000).to_bytes(4, "big") + dur.to_bytes(4, "big") + bytes(80)
    moov = box(b"moov", box(b"trak", b"") + box(b"mvhd", mvhd))
    return box(b"ftyp", b"isom\0\0\2\0") + box(b"mdat", b"\0" * 64, large) + moov


def test_mp4_duration_reads_the_movie_header(tmp_path):
    f = tmp_path / "v.mp4"
    for version, large in ((0, False), (1, False), (0, True)):
        f.write_bytes(mp4(513.7, version, large))
        assert pack.mp4_duration(f) == 513.7
    for broken in (b"not a video", box(b"ftyp", b"isom"), box(b"moov", box(b"trak", b"")), b"\0\0\0\x40moov"):
        f.write_bytes(broken)
        with pytest.raises(pack.PackError):
            pack.mp4_duration(f)


def test_youtube_id_takes_the_id_or_a_video_url():
    vid = "dQw4w9WgXcQ"
    for ref in (vid, f" https://youtu.be/{vid} ", f"https://www.youtube.com/watch?v={vid}&t=3"):
        assert pack.youtube_id(ref) == vid
    assert pack.youtube_id(f"https://m.youtube.com/shorts/{vid}") == vid
    for bad in ("short", f"https://example.com/watch?v={vid}", f"ftp://youtu.be/{vid}", "https://youtu.be/x"):
        with pytest.raises(pack.PackError, match="not a YouTube video"):
            pack.youtube_id(bad)


def test_add_video_sets_the_envelopes_video_and_keeps_the_run_hash(tmp_path, capsys):
    """bench live S2: bundle.json's video stayed null after the render, so the site's intake refused every upload
    (E01 "bundle.json has no video"). add_video sets it from evidence.mp4 and the uploaded video's id."""
    p = do_pack(run_dir(tmp_path), tmp_path / "out")
    assert p.envelope["video"] is None
    r = render_dir(tmp_path, p.envelope["run_hash"])
    (r / pack.VIDEO).write_bytes(mp4(1.0))
    q = pack.add_video(r, tmp_path / "out", "https://youtu.be/dQw4w9WgXcQ")
    sha = bundle.sha256_bytes((r / pack.VIDEO).read_bytes())
    assert q.envelope["video"] == {"youtube_id": "dQw4w9WgXcQ", "duration_s": 1.0, "mp4_sha256": sha}
    assert q.envelope["run_hash"] == p.envelope["run_hash"] and q.envelope["files"] == p.envelope["files"]
    raw = (q.bundle_dir / bundle.ENVELOPE).read_bytes()
    assert raw == bundle.canonical_bytes(q.envelope) and q.bundle_sha256 == bundle.sha256_bytes(raw)
    jsonschema.validate(q.envelope, bundle.schema())
    with tarfile.open(q.archive) as tar:
        assert (tar.extractfile(bundle.ENVELOPE) or io.BytesIO()).read() == raw
    assert pack.add_video(r, tmp_path / "out", "aaaaaaaaaaa").envelope["video"]["youtube_id"] == "aaaaaaaaaaa"
    edit_json(r / "render.json", run_hash="0" * 64)
    with pytest.raises(pack.PackError, match="another run_hash"):
        pack.add_video(r, tmp_path / "out", "dQw4w9WgXcQ")
    edit_json(r / "render.json", run_hash=p.envelope["run_hash"])
    out = str(tmp_path / "out")
    assert pack.main([str(r), out, "--add-video", "--youtube", "https://youtu.be/bbbbbbbbbbb"]) == 0
    assert json.loads((q.bundle_dir / bundle.ENVELOPE).read_text())["video"]["youtube_id"] == "bbbbbbbbbbb"
    assert pack.main([str(r), out, "--add-video", "--youtube", "nope"]) == 1
    assert "not a YouTube video" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        pack.main([str(r), out, "--add-video"])  # --youtube is required


def test_fight_logs_are_packed_scrubbed_and_not_record_files(tmp_path):
    d = run_dir(tmp_path)
    plain = do_pack(d, tmp_path / "plain").envelope
    (d / "S001.fights.jsonl").write_text(json.dumps({"v": 3, "note": "/home/someone/x.lsv"}) + "\n")
    (d / "S001-fix.fights.jsonl").write_text('{"v": 3}\n')  # not a play process's
    p = do_pack(d, tmp_path / "out")
    names = {f["name"] for f in p.envelope["files"]}
    assert names - {f["name"] for f in plain["files"]} == {"S001.fights.jsonl"}
    assert "<path>/x.lsv" in (p.bundle_dir / "S001.fights.jsonl").read_text()
    assert p.envelope["run_hash"] == plain["run_hash"]


def samples(d: Path, name: str = "S001.metrics.jsonl") -> None:
    """A play process's game samples (S*.metrics.jsonl, not packed): a fight with one party turn, 10.0-14.0 s."""
    rows = [{"type": "sample", "t": 1793000010.0 + i, "combat": True, "pturn": 10 <= 10 + i < 14} for i in range(8)] + [
        {"type": "tool", "tool": "get_status", "t0": 1793000011.0, "t1": 1793000011.1}
    ]
    (d / name).write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_a_run_with_game_samples_is_packed_with_its_validity_summary_under_the_run_hash(tmp_path):
    d = run_dir(tmp_path)
    samples(d)
    p = do_pack(d, tmp_path / "out")
    names = [f["name"] for f in p.envelope["files"]]
    assert "validity.json" in names and "S001.metrics.jsonl" not in names
    doc = json.loads((p.bundle_dir / "validity.json").read_bytes())
    assert doc == validity.summarize(d) and doc["party_turns"]
    jsonschema.Draft202012Validator(json.loads((SCHEMA / "validity.v1.schema.json").read_text())).validate(doc)
    files = {n: (p.bundle_dir / n).read_bytes() for n in names}
    assert p.envelope["run_hash"] == bundle.run_hash(files) != bundle.run_hash(files | {"validity.json": b""})


def test_pack_and_the_summary_read_the_same_metrics_files_resumed_sessions_too(tmp_path, monkeypatch):
    """One pattern for both (review A4): a resumed session's samples (S001-r1) are read into the summary, and pack
    decides with validity's own pattern (a stand-in pattern that matches nothing gives no validity.json)."""
    d = run_dir(tmp_path)
    samples(d, "S001-r1.metrics.jsonl")
    p = do_pack(d, tmp_path / "out")
    doc = json.loads((p.bundle_dir / "validity.json").read_bytes())
    assert doc["party_turns"] and "S001-r1.metrics.jsonl" in doc["sources"]
    monkeypatch.setattr(validity, "METRICS", re.compile(r"none\.metrics\.jsonl"))
    p2 = do_pack(d, tmp_path / "out2")
    assert "validity.json" not in [f["name"] for f in p2.envelope["files"]]


def test_a_run_rendered_before_packing_keeps_the_run_hash_its_video_shows(tmp_path):
    """A run dir whose render.json was made without the summary (packed by an older panel's flow): no validity.json,
    so the run_hash stays the one in render.json and the video (V01 then reports not run)."""
    d = run_dir(tmp_path)
    samples(d)
    hashed = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file() and bundle.is_record_file(p.name)}
    old = bundle.run_hash(hashed)
    (d / "render.json").write_text(
        json.dumps({"run_hash": old, "video_start": 1, "video_end": 2, "fps": 15, "events": []})
    )
    p = do_pack(d, tmp_path / "out")
    assert "validity.json" not in [f["name"] for f in p.envelope["files"]] and p.envelope["run_hash"] == old
