"""tools/dev/pin_move.py on a fake game dir, a fake appmanifest and a fake repo (no game, no Steam).

Run: uv run pytest tools/dev/test_pin_move.py
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pin_move as pm
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
import game_build  # pyright: ignore[reportMissingImports]

OLD, NEW = "25605617", "27290467"
T = "TODO"  # markers are built at run time, so this file holds none (tools/ci/test_no_todo_markers.py)
ACF = """"AppState"
{{
\t"appid"\t\t"1086940"
\t"StateFlags"\t\t"{flags}"
\t"buildid"\t\t"{build}"
\t"TargetBuildID"\t\t"{target}"
{extra}\t"InstalledDepots"
\t{{
{depots}\t}}
}}
"""
DEPOTS = {"2330359": ("7214081855074270273", "334039056"), "2378501": ("2237837045496325922", "154991081816"),
          "2378503": ("1723944792970805542", "573")}  # fmt: skip
TABLE = f"""Some text.

| buildid | game version | depot | manifest id | size |
|---|---|---|---|---|
| {OLD} | 4.1.1.7631656 (v4.76.31.656 in bg3le, Patch 8 Hotfix 10) | 2330359 | 1591643763935820945 | 334 MB |
| | | 2378501 | 3452110053832236087 | 154.9 GB |
| | | 2378503 | 1723944792970805542 | 573 B |

The pinned build today: {OLD} (game version 4.1.1.7631656, shown by bg3le as {T}-BG3LE-VERSION).
"""
NEW_ROWS = [
    f"| {NEW} | 4.1.1.7854485 (v4.78.54.485 in bg3le, {T}-RELEASE-NAME) | 2330359 | 7214081855074270273 | 334 MB |",
    "| | | 2378501 | 2237837045496325922 | 155.0 GB |",
    "| | | 2378503 | 1723944792970805542 | 573 B |",
]
EXE = b"\x7fELF junk 14.0.2.33 4.2.0.12 more 4.1.1.7854485\x00 later 4.1.1.9999999\x00"


def acf(
    build: str = NEW,
    target: str = "0",
    flags: str = "4",
    depots: dict[str, tuple[str, str]] = DEPOTS,
    extra: str = "",
) -> str:
    rows = "".join(f'\t\t"{d}"\n\t\t{{\n\t\t\t"manifest"\t\t"{m}"\n\t\t\t"size"\t\t"{s}"\n\t\t}}\n'
                   for d, (m, s) in depots.items())  # fmt: skip
    return ACF.format(build=build, target=target, flags=flags, depots=rows, extra=extra)


@pytest.fixture
def game(tmp_path: Path) -> Path:
    g = tmp_path / "steamapps" / "common" / "Baldurs Gate 3"
    for rel, data in {"bin/bg3": EXE, "bin/bg3.exe": EXE + b"win", "Data/Game.pak": b"g", "Data/GustavX.pak": b"x",
                      "Data/Shared.pak": b"s", "Data/Patch8_HotFix11.pak": b"h11"}.items():  # fmt: skip
        (g / rel).parent.mkdir(parents=True, exist_ok=True)
        (g / rel).write_bytes(data)
    (tmp_path / "steamapps" / "appmanifest_1086940.acf").write_text(acf())
    return g


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    old_fp = {"sha256": "", "files": [{"path": "bin/bg3", "bytes": 1, "sha256": "a" * 64}]}
    old_fp["sha256"] = pm.game_fingerprint.digest(old_fp["files"])  # pyright: ignore[reportArgumentType]
    files = {
        pm.PIN_FILE: f"#!/usr/bin/env bash\n#   1 install  buildid is the pinned one ({OLD};\nWANT_BUILD={OLD}\n",
        pm.PREFLIGHT: f'PINNED_BUILD = "{OLD}"  # fallback only\n',
        pm.FINGERPRINTS: json.dumps({OLD: old_fp}, indent=1) + "\n",
        pm.GAME_UPDATES: TABLE,
        "README.md": f"You need the game at build {OLD} (Patch 8 Hotfix 10).\nNothing here.\n",
        "CHANGELOG.md": f"- The pin moves from {OLD}: its fingerprint ({T}-FINGERPRINT), on {T}-DATE.\n",
        f"{pm.RELEASES}/bench-v0.13.json": json.dumps(
            {"pins": {"game_build": NEW, "bg3le_sha256": T + "-BG3LE-SHA256"}}
        ),
        f"{pm.RELEASES}/bench-v0.12.json": json.dumps({"pins": {"game_build": OLD}}),
    }
    for rel, text in files.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(text)
    return r


def snapshot(repo: Path) -> dict[str, bytes]:
    return {str(p.relative_to(repo)): p.read_bytes() for p in sorted(repo.rglob("*")) if p.is_file()}


def run(capsys: pytest.CaptureFixture[str], *argv: str | Path) -> tuple[int, str, str]:
    code = pm.main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_version_strings_and_sizes_are_bg3les_and_the_tables():
    assert pm.bg3le_version("4.1.1.7631656") == "v4.76.31.656"
    assert pm.bg3le_version("4.1.1.7854485") == "v4.78.54.485"
    assert [pm.size_text(n) for n in (573, 334039056, 154991081816, 154860000000)] == [
        "573 B", "334 MB", "155.0 GB", "154.9 GB"]  # fmt: skip


def test_the_version_is_the_first_4_x_y_z_with_a_last_part_over_100000(tmp_path: Path):
    exe = tmp_path / "bg3"
    exe.write_bytes(EXE)
    assert pm.exe_version(exe) == "4.1.1.7854485"
    exe.write_bytes(b"4.1.1.100000 only")
    assert pm.exe_version(exe) is None


def test_a_dry_run_prints_the_move_and_writes_nothing(game: Path, repo: Path, capsys: pytest.CaptureFixture[str]):
    before = snapshot(repo)
    code, out, _ = run(capsys, "--game", game, "--repo", repo)
    assert code == pm.DONE
    assert snapshot(repo) == before
    assert f"+WANT_BUILD={NEW}" in out and "would change (--write applies it):" in out
    assert f"build {NEW} (linux): game version 4.1.1.7854485, bg3le v4.78.54.485" in out


def test_write_moves_the_pin_and_lists_what_is_left(game: Path, repo: Path, capsys: pytest.CaptureFixture[str]):
    code, out, _ = run(capsys, "--game", game, "--repo", repo, "--write")
    assert code == pm.DONE
    assert (repo / pm.PIN_FILE).read_text().count(NEW) == 2 and OLD not in (repo / pm.PIN_FILE).read_text()
    assert (repo / pm.PREFLIGHT).read_text() == f'PINNED_BUILD = "{NEW}"  # fallback only\n'
    pins = json.loads((repo / pm.FINGERPRINTS).read_text())
    assert list(pins) == [OLD, NEW]
    assert pins[NEW] == pm.game_fingerprint.make(game, pm.game_fingerprint.default_files(game, "linux"))
    lines = (repo / pm.GAME_UPDATES).read_text().split("\n")
    assert lines[7:10] == NEW_ROWS and lines[6].startswith("| | | 2378503")
    assert "shown by bg3le as v4.78.54.485" in lines[11]
    assert f"its fingerprint (fingerprint {pins[NEW]['sha256'][:16]})" in (repo / "CHANGELOG.md").read_text()
    left = out.split("left for a person:")[1]
    assert f"README.md:1 names the old build ({OLD})" in left and "README.md:2" not in left
    assert "CHANGELOG.md:1 names" not in left  # the CHANGELOG's old builds are history
    assert "no release in" not in left
    assert f"docs/GAME-UPDATES.md:8 has {T}-RELEASE-NAME" in left and f"CHANGELOG.md:1 has {T}-DATE" in left
    assert f"bench-v0.13.json: pins.bg3le_sha256 is {T}-BG3LE-SHA256" in left
    assert "WARNING: resolve:" in left and "acceptance.py" in left
    assert f"{pm.PREFLIGHT} is in the code digest (pins.CODE_TREE)" in left  # H18: the code pin moves too
    acf_path = game.parent.parent / "appmanifest_1086940.acf"
    v = game_build.check(acf_path, repo / pm.PIN_FILE, game, repo / pm.FINGERPRINTS)
    assert v.code == game_build.SAME


def test_write_fills_a_placeholder_fingerprint(game: Path, repo: Path, capsys: pytest.CaptureFixture[str]):
    """review-hotfix11-prep 4th M4: the branch holds the new build's fingerprint as a TODO- placeholder until its
    install values come; the move writes the install's in its place."""
    pins = json.loads((repo / pm.FINGERPRINTS).read_text())
    placeholder = {"sha256": T + "-FINGERPRINT", "files": []}
    (repo / pm.FINGERPRINTS).write_text(json.dumps({**pins, NEW: placeholder}, indent=1) + "\n")
    code, out, _ = run(capsys, "--game", game, "--repo", repo, "--write")
    assert code == pm.DONE, out
    pins = json.loads((repo / pm.FINGERPRINTS).read_text())
    assert pins[NEW] == pm.game_fingerprint.make(game, pm.game_fingerprint.default_files(game, "linux"))
    assert f"{pm.FINGERPRINTS} has {T}-FINGERPRINT" not in out
    # round 8 G1: the fingerprints are in the code digest, so writing them moves every release's code_sha1 too
    assert f"{pm.FINGERPRINTS} is in the code digest (pins.CODE_TREE)" in out.split("left for a person:")[1]


def test_a_second_run_changes_nothing(game: Path, repo: Path, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "--game", game, "--repo", repo, "--write")[0] == pm.DONE
    after = snapshot(repo)
    code, out, _ = run(capsys, "--game", game, "--repo", repo, "--write")
    assert code == pm.DONE and snapshot(repo) == after
    assert "nothing to change" in out
    assert f"README.md:1 names the old build ({OLD})" in out  # the old build is found in the depot table


@pytest.mark.parametrize(
    "wrap", [lambda j: j, lambda j: f"# Hotfix 11 values\n\nFrom the machine with the game:\n\n```json\n{j}\n```\n"]
)
def test_values_from_a_file_move_the_pin_like_the_install(
    game: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], wrap: Callable[[str], str]
):
    code, out, _ = run(capsys, "--game", game, "--json")
    assert code == pm.DONE
    (tmp_path / "values.md").write_text(wrap(out))
    twin = tmp_path / "twin"
    for rel, data in snapshot(repo).items():
        (twin / rel).parent.mkdir(parents=True, exist_ok=True)
        (twin / rel).write_bytes(data)
    assert run(capsys, "--values", tmp_path / "values.md", "--repo", repo, "--write")[0] == pm.DONE
    assert run(capsys, "--game", game, "--repo", twin, "--write")[0] == pm.DONE
    assert snapshot(repo) == snapshot(twin)


def test_with_no_release_on_the_build_the_release_command_is_listed(
    game: Path, repo: Path, capsys: pytest.CaptureFixture[str]
):
    (repo / pm.RELEASES / "bench-v0.13.json").unlink()
    code, out, _ = run(capsys, "--game", game, "--repo", repo)
    assert code == pm.DONE
    assert f"no release in {pm.RELEASES} pins game_build {NEW}" in out and f"--game-build {NEW}" in out


def test_a_windows_install_records_its_own_key_and_leaves_the_linux_table(
    game: Path, repo: Path, capsys: pytest.CaptureFixture[str]
):
    code, out, _ = run(capsys, "--game", game, "--repo", repo, "--platform", "windows", "--write")
    assert code == pm.DONE
    assert list(json.loads((repo / pm.FINGERPRINTS).read_text())) == [OLD, f"{NEW}/windows"]
    assert (repo / pm.GAME_UPDATES).read_text().count(NEW) == 0
    assert "the Windows depots of 27290467" in out and f"{T}-FINGERPRINT" in (repo / "CHANGELOG.md").read_text()


# One test per refusal: exit 1, the reason printed, and the repo unchanged.
def _no_manifest(g: Path, r: Path) -> None:
    (g.parent.parent / "appmanifest_1086940.acf").unlink()


def _acf(**kw: Any) -> Callable[[Path, Path], None]:
    def go(g: Path, r: Path) -> None:
        (g.parent.parent / "appmanifest_1086940.acf").write_text(acf(**kw))

    return go


def _write(rel: str, text: str) -> Callable[[Path, Path], None]:
    def go(g: Path, r: Path) -> None:
        (r / rel).write_text(text)

    return go


def _exe(data: bytes | None) -> Callable[[Path, Path], None]:
    def go(g: Path, r: Path) -> None:
        if data is None:
            (g / "bin/bg3").unlink()
        else:
            (g / "bin/bg3").write_bytes(data)

    return go


def _other_fingerprint(g: Path, r: Path) -> None:
    fp = {"files": [{"path": "bin/bg3", "bytes": 2, "sha256": "b" * 64}]}
    fp["sha256"] = pm.game_fingerprint.digest(fp["files"])  # pyright: ignore[reportArgumentType]
    pins = json.loads((r / pm.FINGERPRINTS).read_text())
    (r / pm.FINGERPRINTS).write_text(json.dumps({**pins, NEW: fp}, indent=1) + "\n")


@pytest.mark.parametrize(
    ("break_it", "says"),
    [
        (_no_manifest, "can't read the appmanifest"),
        (_acf(build=""), "no buildid in"),
        (_acf(target="27300000"), "Steam has an update pending"),
        (_acf(flags="6"), "Steam has an update pending"),
        # review-hotfix11-prep H16: first_launch.sh's install step refuses these too
        (_acf(flags="36"), "not fully installed and idle (StateFlags 36"),  # FilesMissing
        (_acf(flags="132"), "not fully installed and idle (StateFlags 132"),  # FilesCorrupt
        (_acf(flags="516"), "not fully installed and idle (StateFlags 516"),  # UpdatePaused
        (_acf(flags="1028"), "not fully installed and idle (StateFlags 1028"),  # UpdateStarted
        (_acf(flags="0"), "not fully installed and idle (StateFlags 0"),
        (_acf(extra='\t"BytesToDownload"\t\t"200"\n\t"BytesDownloaded"\t\t"100"\n'), "downloaded 100 of 200 bytes"),
        (_acf(extra='\t"BytesToStage"\t\t"200"\n\t"BytesStaged"\t\t"100"\n'), "staged 100 of 200 bytes"),
        # review-hotfix11-prep H17: a Steam beta's buildid is not the public build
        (_acf(extra='\t"UserConfig"\n\t{\n\t\t"BetaKey"\t\t"public_test"\n\t}\n'), "beta branch 'public_test'"),
        (_acf(extra='\t"MountedConfig"\n\t{\n\t\t"BetaKey"\t\t"public_test"\n\t}\n'), "beta branch 'public_test'"),
        (_acf(depots={}), "no InstalledDepots"),
        (_acf(depots={"2330359": ("7214081855074270273", "")}), "depot 2330359 in"),
        (_exe(b"no version here 4.1.1.42"), "no 4.x.y.z game version string"),
        (_exe(None), "can't read"),
        (_write(pm.PIN_FILE, "WANT_BUILD=$X\n"), "no WANT_BUILD=<digits> line"),
        (_write(pm.PREFLIGHT, "PINNED_BUILD = None\n"), 'no PINNED_BUILD = "<digits>" line'),
        (_write(pm.FINGERPRINTS, "{"), "is not JSON"),
        (_other_fingerprint, f"already has another fingerprint for {NEW}"),
        (_write(pm.GAME_UPDATES, "no table\n"), "no depot table"),
        (
            _write(
                pm.GAME_UPDATES,
                TABLE.replace("573 B |", "573 B |\n" + "\n".join(NEW_ROWS).replace("72140", "11110"), 1),
            ),
            "another depot set for 27290467",  # H18: or another language's depots
        ),
    ],
)
def test_a_refusal_writes_nothing(
    game: Path, repo: Path, capsys: pytest.CaptureFixture[str], break_it: Callable[[Path, Path], None], says: str
):
    break_it(game, repo)
    before = snapshot(repo)
    code, _, err = run(capsys, "--game", game, "--repo", repo, "--write")
    assert code == pm.REFUSED and "refused, nothing written" in err and says in err
    assert snapshot(repo) == before


@pytest.mark.parametrize(
    ("edit", "says"),
    [
        (lambda d: "not json", "holds no values JSON"),
        (lambda d: {**d, "buildid": ""}, "no buildid in"),
        (lambda d: {**d, "platform": "mac"}, "platform 'mac'"),
        (lambda d: {**d, "version": "4.1.1.42"}, "is not a game version"),
        (lambda d: {**d, "bg3le_version": "v4.78.54.486"}, "bg3le_version v4.78.54.486"),
        (lambda d: {**d, "fingerprint": {**d["fingerprint"], "sha256": "0" * 64}}, "missing or malformed"),
        (lambda d: {**d, "platform": "windows"}, "has no bin/bg3.exe"),
        (lambda d: {**d, "depots": {"2330359": {"manifest": "1"}}}, "has no manifest id or no size"),
        (lambda d: {**d, "depots": {"2330359": "1"}}, "is not an object"),
    ],
)
def test_a_values_file_that_is_wrong_is_refused(
    game: Path,
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    edit: Callable[[dict], object],
    says: str,
):
    d = json.loads(run(capsys, "--game", game, "--json")[1])
    out = edit(d)
    (tmp_path / "v.json").write_text(out if isinstance(out, str) else json.dumps(out))
    before = snapshot(repo)
    code, _, err = run(capsys, "--values", tmp_path / "v.json", "--repo", repo, "--write")
    assert code == pm.REFUSED and says in err
    assert snapshot(repo) == before


def test_json_with_values_is_bad_usage(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "--values", tmp_path / "v.json", "--json")[0] == pm.USAGE
    assert run(capsys, "--write")[0] == pm.USAGE


# Review of the prep branch, H13-H15: values that would write a wrong pin are refused, and nothing is written.
LATER = "27300000"
OLD_VALUES = {"buildid": OLD, "platform": "linux", "version": "4.1.1.7631656",
              "depots": {"2330359": {"manifest": "1591643763935820945", "size": "334039056"},
                         "2378501": {"manifest": "3452110053832236087", "size": "154860000000"},
                         "2378503": {"manifest": "1723944792970805542", "size": "573"}}}  # fmt: skip


def _refused(capsys: pytest.CaptureFixture[str], repo: Path, *argv: str | Path) -> str:
    before = snapshot(repo)
    code, _, err = run(capsys, *argv, "--repo", repo, "--write")
    assert code == pm.REFUSED and "refused, nothing written" in err
    assert snapshot(repo) == before
    return err


def test_values_of_an_older_build_never_move_the_pin_back(
    game: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """H13: with the pin on NEW, a stale values file of OLD (or an install still on OLD) moved it back to OLD."""
    assert run(capsys, "--game", game, "--repo", repo, "--write")[0] == pm.DONE
    fp = pm.game_fingerprint.make(game, pm.game_fingerprint.default_files(game, "linux"))
    files = [{**f, "sha256": "d" * 64} for f in fp["files"]]  # OLD's own files
    old_fp = {"sha256": pm.game_fingerprint.digest(files), "files": files}
    pins = json.loads((repo / pm.FINGERPRINTS).read_text())
    (repo / pm.FINGERPRINTS).write_text(json.dumps({**pins, OLD: old_fp}, indent=1) + "\n")  # as the real repo has
    (tmp_path / "v.json").write_text(json.dumps({**OLD_VALUES, "fingerprint": old_fp}))
    err = _refused(capsys, repo, "--values", tmp_path / "v.json")
    assert f"build {OLD} is older than the pinned {NEW}" in err


def test_a_build_that_isnt_the_tables_newest_is_refused(game: Path, repo: Path, capsys: pytest.CaptureFixture[str]):
    """H13: the depot table already records a later build than the install's."""
    later = [f"| {LATER} | 4.1.1.7900000 (v4.79.0.0 in bg3le, Patch 8 Hotfix 12) | 2330359 | 5 | 334 MB |"]
    table = TABLE.replace("573 B |", "573 B |\n" + "\n".join(NEW_ROWS + later), 1)
    (repo / pm.GAME_UPDATES).write_text(table.replace(f"{T}-RELEASE-NAME", "Patch 8 Hotfix 11"))
    err = _refused(capsys, repo, "--game", game)
    assert f"records a later build than {NEW} ({LATER})" in err
    (repo / pm.PIN_FILE).write_text(f"WANT_BUILD={LATER}\n")  # the pin itself is later
    assert f"build {NEW} is older than the pinned {LATER}" in _refused(capsys, repo, "--game", game)


def test_a_version_the_table_contradicts_is_refused(
    game: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """H14: the table records NEW as 4.1.1.7854485; values saying NEW is 4.1.1.7900001 filled the bg3le marker."""
    (repo / pm.GAME_UPDATES).write_text(TABLE.replace("573 B |", "573 B |\n" + "\n".join(NEW_ROWS), 1))
    d = json.loads(run(capsys, "--game", game, "--json")[1])
    (tmp_path / "v.json").write_text(json.dumps({**d, "version": "4.1.1.7900001", "bg3le_version": "v4.79.0.1"}))
    err = _refused(capsys, repo, "--values", tmp_path / "v.json")
    assert f"records {NEW} as game version 4.1.1.7854485, not 4.1.1.7900001" in err


def test_a_version_already_another_builds_is_refused(
    game: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """H14/H15: NEW with OLD's game version 4.1.1.7631656 (the real-repo repro): the files are OLD's."""
    d = json.loads(run(capsys, "--game", game, "--json")[1])
    (tmp_path / "v.json").write_text(json.dumps({**d, "version": "4.1.1.7631656", "bg3le_version": "v4.76.31.656"}))
    err = _refused(capsys, repo, "--values", tmp_path / "v.json")
    assert f"game version 4.1.1.7631656 is {OLD}'s in the depot table" in err


def test_a_fingerprint_with_only_the_executable_is_refused(
    game: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """H14: make() always takes the executable, the main data paks and the Patch*.pak files; a fingerprint of the
    executable alone (or with other files) isn't one."""
    d = json.loads(run(capsys, "--game", game, "--json")[1])
    full, other = d["fingerprint"]["files"], {"path": "Data/Other.pak", "bytes": 1, "sha256": "e" * 64}
    for files in ([f for f in full if f["path"] == "bin/bg3"], [*full, other]):
        fp = {"sha256": pm.game_fingerprint.digest(files), "files": files}
        (tmp_path / "v.json").write_text(json.dumps({**d, "fingerprint": fp}))
        err = _refused(capsys, repo, "--values", tmp_path / "v.json")
        assert "isn't one the tool makes" in err


def test_an_old_builds_files_under_the_new_key_are_refused(game: Path, repo: Path, capsys: pytest.CaptureFixture[str]):
    """H15: --game on a kept copy of OLD's folder with --manifest from the updated library: OLD's fingerprint was
    recorded again under NEW, and game_build.py would then take OLD's files as NEW."""
    fp = pm.game_fingerprint.make(game, pm.game_fingerprint.default_files(game, "linux"))
    (repo / pm.FINGERPRINTS).write_text(json.dumps({OLD: fp}, indent=1) + "\n")
    err = _refused(capsys, repo, "--game", game)
    assert f"already records these files as {OLD}'s" in err


def game_updates_problems(text: str) -> list[str]:
    """What GAME-UPDATES.md gets wrong about the Hotfix 11 move's checks and the rule (review H10, H11)."""
    flat = " ".join(text.split())
    top = flat.split("## About the pin", 1)[0]
    rule = flat.split("## When a new build comes out", 1)[-1].split(" 1. ", 1)[0]
    out = []
    ran = top.split("- Not run", 1)[0]
    if "live `acceptance.py`" in ran.split("Run in place of", 1)[0]:
        out.append("the live acceptance is listed as run: its 7 Claude-* saves exist nowhere (H10)")
    if "smoke.py" not in ran or "check_se.py" not in ran:
        out.append("the substitute check (a bench start save, smoke, check_vis/act/se) isn't named (H10)")
    if "Not run: the live `acceptance.py`" not in top:
        out.append("the live acceptance isn't listed under not run, with its reason (H10)")
    if "every step you run" in rule or "only when every step passes" not in rule:
        out.append("the rule lets a move run any subset of the steps (H11)")
    if "only by the owner's decision" not in rule:
        out.append("the rule doesn't say who may leave steps 5 to 7 out (H11)")
    return out


def test_game_updates_says_which_checks_the_move_ran_and_the_rule_still_binds():
    text = (pm.ROOT / pm.GAME_UPDATES).read_text(encoding="utf-8")
    assert game_updates_problems(text) == []


def test_write_is_lf_and_all_or_nothing(
    game: Path, repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    # review-hotfix11-prep H18: Path.write_text wrote CRLF on Windows, and an OSError on the second file left the
    # first one written
    calls: list[str | None] = []
    write_text = Path.write_text

    def failing_second(self: Path, data: str, encoding: str | None = None, errors: str | None = None,
                       newline: str | None = None) -> int:  # fmt: skip
        calls.append(newline)
        if len(calls) == 2:
            raise OSError(28, "No space left on device", str(self))
        return write_text(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", failing_second)
    before = snapshot(repo)
    code, _, err = run(capsys, "--game", game, "--repo", repo, "--write")
    assert code == pm.REFUSED and "refused, nothing written: can't write" in err and "No space left" in err
    assert snapshot(repo) == before  # no file changed, no temporary one left
    calls.clear()

    def recording(self: Path, data: str, encoding: str | None = None, errors: str | None = None,
                  newline: str | None = None) -> int:  # fmt: skip
        calls.append(newline)
        return write_text(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", recording)
    assert run(capsys, "--game", game, "--repo", repo, "--write")[0] == pm.DONE
    assert len(calls) > 1 and set(calls) == {"\n"}


def test_first_launch_names_the_pin_not_a_verification():
    # review-hotfix11-prep H18: "the build bg3le was verified on" is true only after GAME-UPDATES step 3
    text = (Path(__file__).resolve().parent / "first_launch.sh").read_text(encoding="utf-8")
    assert "verified on" not in text and "(the pinned build)" in text
