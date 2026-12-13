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
\t"InstalledDepots"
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


def acf(build: str = NEW, target: str = "0", flags: str = "4", depots: dict[str, tuple[str, str]] = DEPOTS) -> str:
    rows = "".join(f'\t\t"{d}"\n\t\t{{\n\t\t\t"manifest"\t\t"{m}"\n\t\t\t"size"\t\t"{s}"\n\t\t}}\n'
                   for d, (m, s) in depots.items())  # fmt: skip
    return ACF.format(build=build, target=target, flags=flags, depots=rows)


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
    acf_path = game.parent.parent / "appmanifest_1086940.acf"
    v = game_build.check(acf_path, repo / pm.PIN_FILE, game, repo / pm.FINGERPRINTS)
    assert v.code == game_build.SAME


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
            "a person checks which is right",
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
