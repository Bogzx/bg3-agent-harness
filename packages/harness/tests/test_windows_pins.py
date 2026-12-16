"""bg3harness.windows_pins on a fake Windows install (game dir, appmanifest, bg3se updater config, profile, repo
mod/): every value a release's platform_pins.windows needs, computed here from the bytes, and the schema accepts it."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import jsonschema
import pytest
from bg3harness import windows_pins as W  # noqa: N812

BUILD = "25605617"
DIGEST = "AB" * 32
REPO_ROOT = Path(__file__).resolve().parents[3]


def fake_box(tmp: Path, *, digest: str | None = DIGEST, crlf: bool = False) -> tuple[Path, dict[str, str]]:
    lib = tmp / "steamapps"
    game = lib / "common" / "Baldurs Gate 3"
    (game / "bin").mkdir(parents=True)
    (game / "Data").mkdir()
    (game / "bin" / "bg3.exe").write_bytes(b"MZ vulkan exe")
    (game / "bin" / "bg3_dx11.exe").write_bytes(b"MZ dx11 exe")
    for name in ("Game.pak", "GustavX.pak", "Shared.pak", "Patch2_Hotfix.pak"):
        (game / "Data" / name).write_bytes(name.encode())
    cfg: dict[str, str] = {"TargetVersion": "v33"}
    if digest:
        cfg["TargetResourceDigest"] = digest
    (game / "bin" / "ScriptExtenderUpdaterConfig.json").write_text(json.dumps(cfg), encoding="utf-8-sig")
    (lib / "appmanifest_1086940.acf").write_text(f'"AppState"\n{{\n\t"buildid"\t\t"{BUILD}"\n}}\n')
    repo = tmp / "repo"
    (repo / "tools" / "dev").mkdir(parents=True)
    (repo / "tools" / "dev" / "first_launch.sh").write_text(f"WANT_BUILD={BUILD}\n")
    lua = repo / "mod" / "Mods" / "BG3AI" / "ScriptExtender" / "Lua"
    lua.mkdir(parents=True)
    (lua / "BootstrapClient.lua").write_bytes(b"local a = 1\r\n" if crlf else b"local a = 1\n")
    (repo / "mod" / "Mods" / "BG3AI" / "meta.lsx").write_bytes(b"<save/>\n")
    profile = tmp / "profile"
    (profile / "Mods").mkdir(parents=True)
    (profile / "Mods" / "BG3AI.pak").write_bytes(b"LSPK pak")
    return repo, {"BG3_DIR": str(game), "BG3AI_PROFILE_DIR": str(profile)}


def git(cwd: Path, *args: str) -> str | None:
    return "100644 blob " + "1" * 40 + "\tbridge/src/bg3ai/server.py\n" if args[0] == "ls-tree" else None


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_pins_are_measured_from_the_install(tmp_path: Path) -> None:
    repo, env = fake_box(tmp_path)
    got = W.measure(repo, env, "win32", git)
    mod_files = {
        "Mods/BG3AI/ScriptExtender/Lua/BootstrapClient.lua": b"local a = 1\n",
        "Mods/BG3AI/meta.lsx": b"<save/>\n",
    }
    tree = "".join(f"{k}\0{hashlib.sha1(v).hexdigest()}\n" for k, v in sorted(mod_files.items()))
    code = hashlib.sha1(f"bridge/src/bg3ai/server.py\0{'1' * 40}\n".encode()).hexdigest()
    assert got["platform_pins"] == {"windows": {
        "game_build": BUILD,
        "extender_digest": DIGEST.lower(),  # as platform_pin.bg3se_pin records it in the manifest
        "game_exe_sha256": sha256(b"MZ vulkan exe"),  # bin/bg3.exe, not the dx11 one
        "mod_sha1": hashlib.sha1(tree.encode()).hexdigest(),
        "code_sha1": code,
        "parity": "unchecked",
    }}  # fmt: skip
    assert (got["game_build_by"], got["extender_version"], got["problems"]) == ("appmanifest", "v33", [])
    fp = got["fingerprint"][f"{BUILD}/windows"]
    assert [f["path"] for f in fp["files"]] == [
        "Data/Game.pak", "Data/GustavX.pak", "Data/Patch2_Hotfix.pak", "Data/Shared.pak", "bin/bg3.exe"]  # fmt: skip
    assert got["mod_pak"]["sha256"] == sha256(b"LSPK pak")


def test_the_release_schema_takes_the_output(tmp_path: Path) -> None:
    repo, env = fake_box(tmp_path)
    schema = json.loads((REPO_ROOT / "packages/bench/schema/release.v1.schema.json").read_text())
    sub = {**schema["properties"]["platform_pins"], "$defs": schema["$defs"]}
    jsonschema.validate(W.measure(repo, env, "win32", git)["platform_pins"], sub)


def test_problems_name_what_is_missing_or_unusable(tmp_path: Path) -> None:
    repo, env = fake_box(tmp_path, digest=None, crlf=True)
    (Path(env["BG3_DIR"]) / "bin" / "bg3.exe").unlink()
    got = W.measure(repo, env, "win32", lambda *a: None)
    win = got["platform_pins"]["windows"]
    assert "extender_digest" not in win and "game_exe_sha256" not in win and "code_sha1" not in win
    text = " | ".join(got["problems"])
    assert "no extender_digest (TargetResourceDigest in" in text
    assert "no game_exe_sha256" in text and "no code_sha1 (git in" in text
    assert "1 mod/ files have CRLF line ends (e.g. Mods/BG3AI/ScriptExtender/Lua/BootstrapClient.lua)" in text
    # a pull or an autocrlf setting keeps a pre-.gitattributes clone's CRLF files: WINDOWS.md says clone again
    assert "the Linux one; clone the repo again (docs/WINDOWS.md, section 1)" in text and "autocrlf" not in text
    assert "no fingerprint" in text  # the exe is part of it


def test_cli_prints_and_writes_the_json_and_exits_by_problems(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, env = fake_box(tmp_path)
    out = tmp_path / "pins.json"
    rc = W.main(["--repo", str(repo), "--game", env["BG3_DIR"], "--out", str(out)], {**env, "BG3_DIR": "/nowhere"})
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(out.read_text())
    assert printed["platform_pins"]["windows"]["game_build"] == BUILD  # --game wins over $BG3_DIR
    assert rc == (1 if printed["problems"] else 0)
