# pyright: basic
"""bg3bench.submission.release: the suite's release file, built offline from a server dump, against the hashes a
real run recorded (the committed pilot fixture), its schema, and its refusals."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
from pathlib import Path

import bg3harness as harness
import pytest
from bg3harness import pins as harness_pins
from bg3harness import run_manifest
from bg3harness.runner import codewatch

from bg3bench import pins, saves, suite
from bg3bench.submission import consistency, pack, release, validate

FIXTURE = Path(__file__).parent / "fixtures" / "submission" / "fight_act2_balthazar.bundle.tar.gz"
# The rules files that pilot run (bench-v0.8) was served, as they were then: its manifest's prompt parts hash them.
PILOT_RULES = FIXTURE.parent / "pilot-rules"
PINS = {"game_build": "20981537", "bg3le_sha256": "a" * 64, "mod_sha1": "b" * 40}
VERSIONS = {"harness": "1.2.3", "bench": "0.8.0"}
# Released suites' files, frozen: what their published results were checked against. A new suite gets a new file.
FROZEN = {
    "bench-v0.8.json": "292177f0a813b2f1c59a4e301f96d8fcb1ecf688e32ad875828d0bd602203e83",
    "bench-v0.9.json": "04762bdbb27d7cb991386cf63c8644f20fe9d6653cffd2423c7fa44ac91b5d06",
    "bench-v0.10.json": "904f43f778436f7c1e8c20a159bb8027af3bfca24c80f725d0106aaeade37c25",
    "bench-v0.11.json": "673bcbdfeb40407c61b2def27a1595cb8a9aa65c3d1f748ec31e4eea475ca07c",
    "bench-v0.12.json": "f6c4190990fd2cba2ba1f163afa1e71c61da4be37fe73de3b5018b87a5cfb452",
}


def fixture_files() -> dict[str, bytes]:
    with tarfile.open(FIXTURE) as tar:
        return {m.name: (tar.extractfile(m) or b"").read() for m in tar.getmembers()}  # type: ignore[union-attr]


def fake_dump(files: dict[str, bytes], tools: list[dict] | None = None):
    """The server dump a pilot run recorded (bg3-tools.json, bg3-instructions.txt, pi-system.txt)."""

    def dump(system: Path, tools_path: Path, instructions: Path, repo: Path) -> None:
        system.write_bytes(files["pi-system.txt"])
        tools_path.write_text(json.dumps(tools) if tools is not None else files["bg3-tools.json"].decode())
        instructions.write_bytes(files["bg3-instructions.txt"])

    return dump


@pytest.fixture(scope="module")
def served() -> release.Served:
    return release.serve("rules", ["pi", "claude"], Path("/nonexistent"), environ={}, dump=fake_dump(fixture_files()))


def pilot_prompts(tmp: Path) -> Path:
    """This tree's prompts with the rules files the pilot run was served (PILOT_RULES), each checked against the
    sha256 its manifest's prompt parts recorded: the inputs of that run's prompt hash, whatever the rules say now."""
    root = tmp / "prompts"
    shutil.copytree(Path(harness.prompts().HERE), root)
    recorded = {p["file"]: p["sha256"] for p in json.loads(fixture_files()["manifest.json"])["prompt"]["parts"]}
    rules = sorted(p for p in PILOT_RULES.rglob("*.md"))
    for f in rules:
        rel = f.relative_to(PILOT_RULES).as_posix()
        assert hashlib.sha256(f.read_bytes()).hexdigest() == recorded[rel], f"{rel} is not what the pilot was served"
        shutil.copyfile(f, root / rel)
    assert {f.relative_to(PILOT_RULES).as_posix() for f in rules} == {k for k in recorded if k.startswith("rules/")}
    return root


def v08_scenarios() -> dict:
    """Today's scenarios less those that got a save after bench-v0.8's frozen release shipped them without one: its
    saves.json entries don't list them. A scenario that still has no save stays, so build keeps seeing one."""
    shipped = json.loads((release.RELEASES / "bench-v0.8.json").read_text(encoding="utf-8"))["scenarios"]
    return {
        n: sc
        for n, sc in pack.load_scenarios().items()
        if n not in shipped or shipped[n]["save"] or not sc["start"].get("save")
    }


def test_served_matches_what_the_pilot_run_recorded(tmp_path, monkeypatch):
    """The release tool hashes what a real run hashed: the bench-v0.8 pilot's server dump and the rules it was
    served (not this tree's, which a later suite may change) build its manifest's tools and prompt hash, and so
    does bench-v0.8's frozen release, the one it ran on."""
    root = pilot_prompts(tmp_path)
    real = run_manifest.assemble
    monkeypatch.setattr(run_manifest, "assemble", lambda c, client="mcp", **kw: real(c, client, root=root, **kw))
    served = release.serve("rules", ["pi", "claude"], Path("/nonexistent"), environ={}, dump=fake_dump(fixture_files()))
    man = json.loads(fixture_files()["manifest.json"])
    assert man["client"]["name"] == "pi" and man["condition"] == "rules" and man["versions"]["suite"] == "bench-v0.8"
    doc = release.build("bench-v0.8", VERSIONS, PINS, v08_scenarios(), saves.load()["bench-v0.8"], {"rules": served})
    cond = doc["conditions"]["rules"]
    assert cond["tools"]["allowlist_sha256"] == man["tools"]["allowlist_sha256"]
    assert cond["tools"]["count"] == man["tools"]["count"] == len(cond["tools"]["names"])
    assert cond["prompts"]["pi"] == {"sha256": man["prompt"]["sha256"], "condition": "rules"}
    assert cond["prompts"]["claude"]["condition"] == "rules+coaching"  # claude is served play/CLAUDE.md
    assert not {"load_game", "wiki_search", "memory_read"} & set(cond["tools"]["names"])
    assert release.errors(doc) == []
    frozen = json.loads((release.RELEASES / "bench-v0.8.json").read_text(encoding="utf-8"))["conditions"]["rules"]
    assert frozen["tools"]["allowlist_sha256"] == man["tools"]["allowlist_sha256"]
    assert frozen["prompts"]["pi"] == cond["prompts"]["pi"]
    tools = json.loads(fixture_files()["bg3-tools.json"])
    assert cond["tools"]["defs_sha256"] == release.defs_digest(tools, cond["tools"]["names"])
    assert "defs_sha256" not in frozen["tools"]  # bench-v0.8 pinned names only


def test_session_env_turns_off_memory_and_the_conditions_tools():
    env = release.session_env("rules", {"BG3AI_TOOLS": "x", "PATH": "/bin"})
    assert env == {
        "PATH": "/bin",
        "BG3AI_PROMPT_CONDITION": "rules",
        "BG3AI_TOOLS_OFF": "memory,wiki_search,wiki_page,load_game",
    }
    env = release.session_env("rules+coaching@edaa24f8+wiki+reloads:2", {})
    assert env == {"BG3AI_PROMPT_CONDITION": "rules+coaching", "BG3AI_TOOLS_OFF": "memory"}


def test_release_document(served):
    scenarios = v08_scenarios()
    index = saves.load()["bench-v0.8"]
    doc = release.build("bench-v0.8", VERSIONS, PINS, scenarios, index, {"rules": served})
    assert doc["schema"] == 1 and doc["kind"] == release.KIND and doc["about"]
    assert not {n for n, sc in scenarios.items() if sc.get("holdout")} & set(doc["scenarios"])
    fight = doc["scenarios"]["fight_act2_balthazar"]
    assert fight["save_sha1"] == scenarios["fight_act2_balthazar"]["start"]["save_sha1"]
    assert fight["fingerprint"] == index[fight["save"]].fingerprint
    assert len(doc["saves"]) == len(index) and doc["saves"][0]["key"].startswith("saves/bench-v0.8/")
    assert json.loads(json.dumps(doc)) == doc
    r = validate.Release.from_json(doc)
    assert r.pins == PINS and r.conditions["rules"]["prompts"]["pi"]["sha256"] == served.prompts["pi"]["sha256"]
    assert "fight_act2_balthazar" not in release.unfingerprinted(doc)


def test_release_file_shape_is_enforced(served):
    doc = release.build("bench-v0.8", VERSIONS, PINS, v08_scenarios(), saves.load()["bench-v0.8"], {"rules": served})
    for broken in ({**doc, "schema": 2}, {k: v for k, v in doc.items() if k != "conditions"}, {**doc, "pins": {}}):
        assert release.errors(broken)
        with pytest.raises(ValueError, match="release.v1"):
            validate.Release.from_json(broken)


def test_build_refuses_missing_pins_and_disagreeing_saves(served):
    scenarios, index = v08_scenarios(), saves.load()["bench-v0.8"]
    with pytest.raises(release.ReleaseError, match="missing pins: mod_sha1"):
        release.build("bench-v0.8", VERSIONS, {**PINS, "mod_sha1": None}, scenarios, index, {"rules": served})
    name = next(iter(index))
    wrong = {**index, name: saves.Save(**{**index[name].__dict__, "save_sha1": "0" * 40})}
    with pytest.raises(release.ReleaseError, match="disagree"):
        release.build("bench-v0.8", VERSIONS, PINS, scenarios, wrong, {"rules": served})


def test_reference_runs_with_different_pins_are_refused():
    man = {"run_id": "r1", "pins": {"game_build": "1", "bg3le": {"sha256": "a" * 64}, "mod": {"sha1": "b" * 40}}}
    same = {**man, "run_id": "r2"}
    assert release.common_pins([man, same]) == {"game_build": "1", "bg3le_sha256": "a" * 64, "mod_sha1": "b" * 40}
    other = {**man, "run_id": "r3", "pins": {**man["pins"], "game_build": "2"}}
    with pytest.raises(release.ReleaseError, match="different pins"):
        release.common_pins([man, same, other])
    assert release.common_pins([]) == {}


def test_clients_served_different_tools_are_refused():
    files = fixture_files()
    tools = json.loads(files["bg3-tools.json"])
    calls = iter([tools, tools[:-1]])

    def dump(system: Path, tools_path: Path, instructions: Path, repo: Path) -> None:
        fake_dump(files, next(calls))(system, tools_path, instructions, repo)

    with pytest.raises(release.ReleaseError, match="different tools"):
        release.serve("rules", ["pi", "claude"], Path("/nonexistent"), environ={}, dump=dump)


def test_clients_served_different_tool_definitions_are_refused():
    files = fixture_files()
    tools = json.loads(files["bg3-tools.json"])
    edited = [{**t, "description": "another build"} if i == 0 else t for i, t in enumerate(tools)]
    calls = iter([tools, edited])

    def dump(system: Path, tools_path: Path, instructions: Path, repo: Path) -> None:
        fake_dump(files, next(calls))(system, tools_path, instructions, repo)

    with pytest.raises(release.ReleaseError, match="different tool definitions"):
        release.serve("rules", ["pi", "claude"], Path("/nonexistent"), environ={}, dump=dump)


def test_defs_digest_hashes_the_whole_definition_of_each_named_tool_order_free():
    a = {"name": "a", "description": "walk", "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}}}}
    b = {"name": "b", "description": "look", "inputSchema": {"type": "object"}, "_meta": {"anthropic/alwaysLoad": True}}
    off = {"name": "off", "description": "not served"}
    h = release.defs_digest([a, b, off], ["a", "b"])
    assert h == release.defs_digest([b, a], ["b", "a"])  # tool order, names order
    assert h == release.defs_digest([dict(reversed(a.items())), b], ["a", "b"])  # key order
    assert h == release.defs_digest([a, b, {**off, "description": "edited"}], ["a", "b"])  # a tool not served
    for changed in (
        {**a, "description": "walk there"},
        {**a, "inputSchema": {"type": "object", "properties": {"x": {"type": "number", "default": 1}}}},
        {**a, "_meta": {"anthropic/alwaysLoad": True}},  # Claude Code: in context from the first turn, else deferred
    ):
        assert release.defs_digest([changed, b], ["a", "b"]) != h
    assert release.defs_digest([a], ["a", "b"]) != h  # a named tool missing


def test_cli_refuses_another_suite(tmp_path, capsys):
    assert release.main(["--suite", "bench-v0.1", "--out", str(tmp_path / "r.json")]) == 1
    assert "not the installed suite" in capsys.readouterr().err
    assert not (tmp_path / "r.json").exists()


def test_default_location_and_the_validator_cli(tmp_path, capsys, served):
    assert release.default_path("bench-v0.8") == release.RELEASES / "bench-v0.8.json"
    assert release.default_path().name == f"{suite.suite_version()}.json"
    assert validate.main([str(tmp_path), "--release", str(tmp_path / "none.json")]) == 2
    (tmp_path / "bad.json").write_text('{"schema": 1}')
    assert validate.main([str(tmp_path), "--release", str(tmp_path / "bad.json")]) == 2
    assert "release.v1" in capsys.readouterr().err


def test_a_profile_variant_serves_fewer_tools_and_another_prompt(served):
    files = fixture_files()
    noshot = release.serve(
        "rules", ["pi"], Path("/nonexistent"), environ={}, dump=fake_dump(files), groups_off=("screenshots",)
    )
    gone = set(served.names) - set(noshot.names)
    assert gone == {"screenshot", "zoom"} and set(noshot.names) < set(served.names)  # the screenshots group
    assert noshot.prompts["pi"]["sha256"] != served.prompts["pi"]["sha256"]  # no screenshots rules served
    key = release.variant_key(("screenshots",))
    doc = release.build(
        "bench-v0.8",
        VERSIONS,
        PINS,
        v08_scenarios(),
        saves.load()["bench-v0.8"],
        {"rules": served},
        {"rules": {key: noshot}},
    )
    assert release.errors(doc) == []
    var = doc["conditions"]["rules"]["variants"][key]
    assert var["tools"]["count"] == len(noshot.names) and var["prompts"] == {"pi": noshot.prompts["pi"]}
    assert var["tools"]["defs_sha256"] == release.defs_digest(json.loads(files["bg3-tools.json"]), noshot.names)
    assert var["tools"]["defs_sha256"] != doc["conditions"]["rules"]["tools"]["defs_sha256"]
    cond = doc["conditions"]["rules"]
    assert release.condition_entry(cond, var["tools"]["allowlist_sha256"]) == var
    base = release.condition_entry(cond, cond["tools"]["allowlist_sha256"])
    assert base == {"tools": cond["tools"], "prompts": cond["prompts"]}
    assert release.condition_entry(cond, "0" * 64) == base  # unknown tools: checked against the condition (C01 fails)
    assert release.session_env("rules", {}, ("screenshots",))["BG3AI_TOOLS_OFF"].endswith(",screenshots")


def test_release_from_a_server_without_a_memory_backend(served):
    """Without the playthrough app installed the bg3 server registers no memory tools, so its dump lacks them; the
    release is the same as from a full install (a bench run serves the memory group off either way)."""
    files = fixture_files()
    memory = {"memory_list", "memory_read", "memory_search", "memory_write", "memory_edit", "memory_append"}
    memory |= {"note", "session_start", "end_session", "recall"}
    tools = [t for t in json.loads(files["bg3-tools.json"]) if t["name"] not in memory]
    bare = release.serve("rules", ["pi", "claude"], Path("/nonexistent"), environ={}, dump=fake_dump(files, tools))
    assert bare == served


def test_serve_refuses_a_manifest_error_and_no_client(monkeypatch):
    monkeypatch.setattr(release.client_setup, "run_files", lambda *a, **kw: {"manifest": {"error": "unknown"}})
    with pytest.raises(release.ReleaseError, match="rules / pi: unknown"):
        release.serve("rules", ["pi"], Path("/nonexistent"), environ={})
    with pytest.raises(release.ReleaseError, match="no client"):
        release.serve("rules", [], Path("/nonexistent"), environ={})


def test_tickets_are_in_the_release_only_when_asked(served):
    args = ("bench-v0.8", VERSIONS, PINS, v08_scenarios(), saves.load()["bench-v0.8"], {"rules": served})
    plain, ticketed = release.build(*args), release.build(*args, tickets=True)
    assert "tickets" not in plain and validate.Release.from_json(plain).tickets is None
    assert ticketed == plain | {"tickets": {"version": 1}}
    assert validate.Release.from_json(ticketed).tickets == {"version": 1}
    assert release.errors(plain | {"tickets": {"version": 2}})
    assert release.errors(plain | {"tickets": {"version": 1, "extra": 1}})


def test_build_refuses_what_breaks_the_schema():
    with pytest.raises(release.ReleaseError, match="not a release.v1 document"):
        release.build(
            "bench-v0.8",
            VERSIONS,
            PINS,
            v08_scenarios(),
            saves.load()["bench-v0.8"],
            {"rules": release.Served([], {})},
        )


def test_cli_writes_the_release(tmp_path, monkeypatch, capsys, served):
    monkeypatch.setattr(release, "serve", lambda cid, clients, repo, groups_off=(): served)
    man = {"run_id": "r1", "pins": {"game_build": "1", "bg3le": {"sha256": "a" * 64}, "mod": {"sha1": "b" * 40}}}
    (tmp_path / "manifest.json").write_text(json.dumps(man))
    out = tmp_path / "rel" / "release.json"
    argv = ["--suite", suite.suite_version(), "--out", str(out), "--pins-from", str(tmp_path / "manifest.json")]
    assert release.main(argv) == 0
    doc = json.loads(out.read_text())
    assert doc["pins"]["game_build"] == "1" and set(doc["conditions"]["rules"]["variants"]) == {"screenshots"}
    assert "no start-state fingerprint yet" in capsys.readouterr().err
    assert release.main(["--suite", suite.suite_version(), "--out", str(out), "--client", "claude"]) == 1  # no pins
    assert "missing pins" in capsys.readouterr().err


def test_cli_writes_tickets_only_with_the_flag(tmp_path, monkeypatch, served):
    monkeypatch.setattr(release, "serve", lambda cid, clients, repo, groups_off=(): served)
    out = tmp_path / "release.json"
    argv = ["--suite", suite.suite_version(), "--out", str(out)]
    argv += ["--game-build", "1", "--bg3le-sha256", "a" * 64, "--mod-sha1", "b" * 40]
    assert release.main(argv) == 0
    assert "tickets" not in json.loads(out.read_text())
    assert release.main([*argv, "--tickets"]) == 0
    assert json.loads(out.read_text())["tickets"] == {"version": 1}


def test_cli_refuses_unpinned_suite_files_and_is_quiet_when_all_are_fingerprinted(
    tmp_path, monkeypatch, capsys, served
):
    argv = ["--suite", suite.suite_version(), "--out", str(tmp_path / "r.json")]
    argv += ["--game-build", "1", "--bg3le-sha256", "a" * 64, "--mod-sha1", "b" * 40, "--client", "claude"]
    monkeypatch.setattr(release, "serve", lambda cid, clients, repo, groups_off=(): served)
    monkeypatch.setattr(release, "unfingerprinted", lambda doc: [])
    assert release.main(argv) == 0
    assert "fingerprint" not in capsys.readouterr().err
    monkeypatch.setattr(release.suite, "check", lambda: ["suite files changed"])
    assert release.main(argv) == 1
    assert "suite files changed" in capsys.readouterr().err


def test_a_new_game_scenario_is_released_with_its_start_state_and_a_real_run_passes_x01(served):
    """bench live S2: the release had no fingerprint for nautiloid (a new game: no save, so none in saves.json), so X01
    rejected every nautiloid run. Its start state is character creation: no party, gold or area yet."""
    scs = pack.load_scenarios()
    doc = release.build(
        suite.suite_version(), VERSIONS, PINS, scs, saves.load()[suite.suite_version()], {"rules": served}
    )
    want = doc["scenarios"]["nautiloid"]["fingerprint"]
    assert want == {"party": [], "gold": 0, "region": None, "area": None, "difficulty": "Balanced", "name": None}
    assert "nautiloid" not in release.unfingerprinted(doc)
    timeline = Path(__file__).parent / "fixtures" / "timelines" / "nautiloid_sonnet_r2.facts.jsonl"
    rows = [json.loads(ln) for ln in timeline.read_text().splitlines()]

    def x01(rows: list[dict]) -> validate.Outcome:
        b = validate.Loaded(Path("."), {}, {}, {}, {}, rows, None, {}, scs["nautiloid"], {"fingerprint": want}, {})
        return consistency.x01_start_state(b)

    assert x01(rows) == (True, "")  # a real run's first snapshot, at character creation
    snap = next(i for i, r in enumerate(rows) if r["kind"] == "snapshot")
    loaded = [*rows[:snap], {**rows[snap], "party": [{"name": "Tav", "level": 1}], "area": "Nautiloid"}]
    assert x01(loaded + rows[snap + 1 :])[0] is False  # a run that loaded a game in progress


def test_released_suites_files_never_change():
    current = release.default_path().name
    assert {p.name for p in release.RELEASES.glob("*.json")} - {current} == set(FROZEN)
    for name, sha in FROZEN.items():
        assert hashlib.sha256((release.RELEASES / name).read_bytes()).hexdigest() == sha, f"{name} changed"


def test_bench_v012_is_bench_v011s_tasks_with_tickets_and_unchecked_windows_pins():
    """bench-v0.12 (fo-community V012-DESIGN, 2026-12-04): the first suite whose runs need a ticket, with
    bench-v0.11's scenarios, start saves and condition (the bench-v0.11.1 grading: suite.json shares the digest), a
    newer harness (the code pin, and whatever tools and prompts it serves), and Windows pins with parity unchecked,
    since we have played no Windows runs to compare against Linux."""
    v11, v12 = (json.loads((release.RELEASES / f"bench-v0.{n}.json").read_text(encoding="utf-8")) for n in (11, 12))
    assert not release.errors(v12) and v12["suite"] == "bench-v0.12" and v12["tickets"] == {"version": 1}
    assert v12["scenarios"] == v11["scenarios"] and set(v12["conditions"]) == set(v11["conditions"]) == {"rules"}
    assert [s | {"key": None} for s in v12["saves"]] == [s | {"key": None} for s in v11["saves"]]
    assert all(s["key"] == f"saves/bench-v0.12/{s['zip']}" for s in v12["saves"])
    assert suite.load_shared()["bench-v0.12"] == "bench-v0.11"
    assert suite.load_pins()["bench-v0.12"] == suite.load_pins()["bench-v0.11"][-1:]
    win = v12["platform_pins"]["windows"]
    assert win["parity"] == "unchecked" and win["game_build"] == v12["pins"]["game_build"]
    assert (win["mod_sha1"], win["code_sha1"]) == (v12["pins"]["mod_sha1"], v12["pins"]["code_sha1"])
    # no exe pin (Vulkan and DX11 start different exes, release.v1 holds one), and the docs don't claim one
    assert "game_exe_sha256" not in win
    windows_doc = re.sub(r"\s+", " ", (suite.PACKAGE_ROOT.parents[1] / "docs" / "WINDOWS.md").read_text("utf-8"))
    assert "digest, the mod and the code; not the game executable" in windows_doc


def test_the_bench_v013_docs_count_its_start_saves_and_name_x01():
    # review-hotfix11-prep H12: the docs said "24 start saves"; the release has 24 scenarios, 22 of them with a save,
    # and two share one; a wrong-place start is X01's to reject, which the docs left out
    v13 = json.loads((suite.PACKAGE_ROOT / "releases" / "bench-v0.13.json").read_text("utf-8"))
    with_save = [s["save_sha1"] for s in v13["scenarios"].values() if s["save_sha1"]]
    want = (str(len(set(with_save))), str(len(with_save)))
    repo = suite.PACKAGE_ROOT.parents[1]
    docs = {
        "GAME-UPDATES.md": (repo / "docs" / "GAME-UPDATES.md").read_text("utf-8"),
        "CHANGELOG.md": (repo / "CHANGELOG.md").read_text("utf-8").split("- bench-v0.13 (", 1)[1].split("\n- ", 1)[0],
        "SUBMIT.md": (suite.PACKAGE_ROOT / "docs" / "SUBMIT.md").read_text("utf-8"),
    }
    for name, text in docs.items():
        text = re.sub(r"\s+", " ", text)
        assert "X01" in text, name
        assert "24 start saves" not in text and "24 scenarios' start saves" not in text, name
        if name != "SUBMIT.md":
            assert re.findall(r"(\d+) start saves, which cover (\d+) scenarios", text) == [want], name


def test_bench_v013_is_bench_v012s_tasks_on_the_pinned_game_build():
    """bench-v0.13 (round 2026-12-13, owner: "we need to move to the newer version"): bench-v0.12's scenarios, start
    saves, served tools and prompts, on the game build the harness pins now (Patch 8 Hotfix 11), with the harness code
    at the move. Windows pins only once bg3se has been measured on that build (`--windows-pins`), with parity
    unchecked; without them P02 refuses a Windows run of the suite."""
    from bg3harness import preflight

    v12, v13 = (json.loads((release.RELEASES / f"bench-v0.{n}.json").read_text(encoding="utf-8")) for n in (12, 13))
    assert not release.errors(v13) and v13["suite"] == "bench-v0.13" and v13["tickets"] == {"version": 1}
    assert v13["scenarios"] == v12["scenarios"] and v13["conditions"] == v12["conditions"]
    assert [s | {"key": None} for s in v13["saves"]] == [s | {"key": None} for s in v12["saves"]]
    assert all(s["key"] == f"saves/bench-v0.13/{s['zip']}" for s in v13["saves"])
    pinned = preflight.pinned_build(suite.PACKAGE_ROOT.parents[1])
    assert v13["pins"]["game_build"] == pinned != v12["pins"]["game_build"]
    assert suite.load_pins()["bench-v0.13"] == suite.load_pins()["bench-v0.12"]
    if win := (v13.get("platform_pins") or {}).get("windows"):
        assert win["parity"] == "unchecked" and win["game_build"] == v13["pins"]["game_build"]
        assert (win["mod_sha1"], win["code_sha1"]) == (v13["pins"]["mod_sha1"], v13["pins"]["code_sha1"])


@pytest.mark.integration  # the real server dump (tools/pi/dump_server.py in the bridge's env), offline
def test_the_shipped_release_is_the_one_this_code_builds():
    """A stranger's panel validates against packages/bench/releases/<suite>.json (default_path): it ships with the
    repo and must match what the release tool builds from this tree (the game pins aside, which come from reference
    runs; the mod's is its tree here). A change to a scenario, saves.json, the versions, the mod, the bg3 tools or a
    prompt fails here until the release is rebuilt (python -m bg3bench.submission.release, see its docstring)."""
    path = release.default_path()
    shipped = json.loads(path.read_text(encoding="utf-8"))
    tag = suite.suite_version()
    assert shipped["suite"] == tag and not release.errors(shipped)
    repo = suite.PACKAGE_ROOT.parents[1]
    mod = codewatch.mod_tree_hashes(repo / "mod")
    assert shipped["pins"]["mod_sha1"] == harness_pins.tree_digest(mod), "the mod changed: rebuild the release"
    code = harness_pins.code_digest(repo)
    assert shipped["pins"]["code_sha1"] == code, "the code changed (bridge, runner, harness, play, pi): rebuild it"
    cids = sorted(shipped["conditions"])
    served = {cid: release.serve(cid, release.CLIENTS, repo) for cid in cids}
    variants = {
        cid: {release.variant_key(g): release.serve(cid, ["pi"], repo, groups_off=g) for g in release.VARIANTS}
        for cid in cids
    }
    built = release.build(
        tag, pins.versions(), shipped["pins"], pack.load_scenarios(), saves.load()[tag], served, variants
    )
    for k in built:
        assert shipped[k] == built[k], f"{path.name} {k} differs from what this code builds: rebuild the release"


WIN = {"game_build": "2", "extender_digest": "c" * 64, "game_exe_sha256": "d" * 64}


def test_cli_writes_windows_pins_from_the_measured_file_with_this_releases_mod_and_code(tmp_path, monkeypatch, served):
    """--windows-pins takes `python -m bg3harness.windows_pins`'s output: the game values measured on the Windows
    machine, with this release's mod_sha1 and code_sha1 (computed the same way on Windows: / keys, git blobs), and
    parity unchecked whatever the file says (a person sets verified after the parity test)."""
    monkeypatch.setattr(release, "serve", lambda cid, clients, repo, groups_off=(): served)
    measured = {"windows": WIN | {"mod_sha1": "e" * 40, "code_sha1": "f" * 40, "parity": "verified"}}
    pins_file = tmp_path / "windows-pins.json"
    pins_file.write_text(json.dumps({"platform_pins": measured, "problems": []}))
    out = tmp_path / "release.json"
    argv = ["--suite", suite.suite_version(), "--out", str(out)]
    argv += ["--game-build", "1", "--bg3le-sha256", "a" * 64, "--mod-sha1", "b" * 40]
    assert release.main(argv) == 0
    assert "platform_pins" not in json.loads(out.read_text())
    assert release.main([*argv, "--windows-pins", str(pins_file)]) == 0
    doc = json.loads(out.read_text())
    code = doc["pins"]["code_sha1"]
    game = {k: WIN[k] for k in ("game_build", "extender_digest")}  # not the exe: Vulkan and DX11 start different ones
    assert doc["platform_pins"] == {"windows": game | {"mod_sha1": "b" * 40, "code_sha1": code, "parity": "unchecked"}}
    assert not release.errors(doc)
    assert validate.Release.from_json(doc).platform_pins == doc["platform_pins"]


@pytest.mark.parametrize(
    ("measured", "why"),
    [
        ({"platform_pins": {"windows": WIN}, "problems": ["no game_exe_sha256 (bin/bg3.exe)"]}, "problems"),
        ({"platform_pins": {"windows": {**WIN, "extender_digest": None}}, "problems": []}, "extender_digest"),
        ({"problems": []}, "no platform_pins.windows"),
    ],
)
def test_cli_refuses_a_windows_pins_file_it_cant_use(tmp_path, monkeypatch, capsys, served, measured, why):
    monkeypatch.setattr(release, "serve", lambda cid, clients, repo, groups_off=(): served)
    pins_file = tmp_path / "windows-pins.json"
    pins_file.write_text(json.dumps(measured))
    argv = ["--suite", suite.suite_version(), "--out", str(tmp_path / "r.json"), "--windows-pins", str(pins_file)]
    argv += ["--game-build", "1", "--bg3le-sha256", "a" * 64, "--mod-sha1", "b" * 40]
    assert release.main(argv) == 1
    assert why in capsys.readouterr().err
    assert not (tmp_path / "r.json").exists()
