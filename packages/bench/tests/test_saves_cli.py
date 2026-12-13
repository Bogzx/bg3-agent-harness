# pyright: basic
"""bg3bench saves install: the start-save installer (bg3bench.saves) as a command (QA Q6-04)."""

from __future__ import annotations

import hashlib
import io
import json

from test_start_saves import LSV, NAME, make_zip

from bg3bench import cli, saves, suite, tickets

TAG = suite.suite_version()
GOOD = make_zip({f"{NAME}/{NAME}.lsv": LSV, f"{NAME}/{NAME}.WebP": b"img"})
OTHER = "Tav-456__SCN-test_other"


def save(name: str, data: bytes, lsv: bytes) -> saves.Save:
    return saves.Save.from_json(
        {
            "name": name,
            "scenarios": [name.split("__SCN-")[1]],
            "save_sha1": hashlib.sha1(lsv).hexdigest(),
            "zip": f"{name}.zip",
            "key": f"saves/{TAG}/{name}.zip",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "fingerprint": None,
        },
        TAG,
    )


def deps(tmp_path) -> cli.Deps:
    return cli.Deps(environ={saves.SAVE_DIR_ENV: str(tmp_path / "Story"), tickets.CONFIG_ENV: str(tmp_path / "cfg")})


def test_install_unzips_each_published_zip_of_a_folder_into_story_and_refuses_a_tampered_one(tmp_path, monkeypatch):
    other = make_zip({f"{OTHER}/{OTHER}.lsv": b"other save"})
    index = {NAME: save(NAME, GOOD, LSV), OTHER: save(OTHER, other, b"other save")}
    monkeypatch.setattr(cli.saves, "load", lambda: {TAG: index})
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / f"{NAME}.zip").write_bytes(GOOD)
    (downloads / f"{OTHER}.zip").write_bytes(other + b"x")  # not the published bytes
    story = tmp_path / "Story"
    story.mkdir()
    out = io.StringIO()
    assert cli.main(["saves", "install", str(downloads)], deps=deps(tmp_path), out=out) == 1
    assert sorted(p.name for p in (story / NAME).iterdir()) == [f"{NAME}.WebP", f"{NAME}.lsv"]
    assert (story / NAME / f"{NAME}.lsv").read_bytes() == LSV
    assert not (story / OTHER).exists()
    text = out.getvalue()
    assert f"Story save folder: {story}" in text and f"installed: {NAME}" in text
    assert f"not installed: {OTHER}: the download's size or sha256 differs from saves.json" in text
    record = json.loads((tmp_path / "cfg" / cli.INSTALLED_SAVES).read_text(encoding="utf-8"))
    assert record == {"installed": [NAME]}
    # again (QA Q7-08): the same save is already installed, no error; a folder with another .lsv is never overwritten
    out = io.StringIO()
    assert cli.main(["saves", "install", str(downloads / f"{NAME}.zip")], deps=deps(tmp_path), out=out) == 0
    assert f"already installed: {NAME} (its .lsv in Story has the published sha1)" in out.getvalue()
    (story / NAME / f"{NAME}.lsv").write_bytes(b"played on since")
    out = io.StringIO()
    assert cli.main(["saves", "install", str(downloads / f"{NAME}.zip")], deps=deps(tmp_path), out=out) == 1
    assert f"{NAME} is already in the Story folder with another .lsv: not overwritten" in out.getvalue()
    assert (story / NAME / f"{NAME}.lsv").read_bytes() == b"played on since"


def test_install_names_a_truncated_download_of_a_save_already_installed(tmp_path, monkeypatch, capsys):
    """QA Q7-09: the hash is checked before the folder that is there."""
    monkeypatch.setattr(cli.saves, "load", lambda: {TAG: {NAME: save(NAME, GOOD, LSV)}})
    (tmp_path / "Story").mkdir()
    z = tmp_path / f"{NAME}.zip"
    z.write_bytes(GOOD)
    assert cli.main(["saves", "install", str(z)], deps=deps(tmp_path), out=io.StringIO()) == 0
    z.write_bytes(GOOD[: len(GOOD) // 2])
    out = io.StringIO()
    assert cli.main(["saves", "install", str(z)], deps=deps(tmp_path), out=out) == 1
    assert f"not installed: {NAME}: the download's size or sha256 differs from saves.json" in out.getvalue()
    assert "download a zip again" in capsys.readouterr().err


def test_install_names_a_path_that_does_not_exist(tmp_path, monkeypatch, capsys):
    """QA Q7-10: a mistyped path is not 'not a published start save', and its next: line is its own."""
    monkeypatch.setattr(cli.saves, "load", lambda: {TAG: {NAME: save(NAME, GOOD, LSV)}})
    (tmp_path / "Story").mkdir()
    for missing in (tmp_path / "nope", tmp_path / f"{NAME}.zip"):
        out = io.StringIO()
        assert cli.main(["saves", "install", str(missing)], deps=deps(tmp_path), out=out) == 1
        assert out.getvalue().splitlines()[1:] == [f"not installed: no such file or folder: {missing}"]
        err = capsys.readouterr().err
        assert "error: 1 of 1 zips not installed" in err
        assert "next: check the path: give the downloaded zip, or the folder holding the zips" in err
        assert "download a zip again" not in err


def test_install_refuses_a_zip_the_suite_does_not_publish(tmp_path, capsys):
    """Against the real saves.json of the installed suite: a made-up name is refused, nothing written."""
    (tmp_path / "Story").mkdir()
    z = tmp_path / f"{NAME}.zip"
    z.write_bytes(GOOD)
    out = io.StringIO()
    assert cli.main(["saves", "install", str(z)], deps=deps(tmp_path), out=out) == 1
    assert f"not installed: {NAME}.zip is not a published start save of {TAG}" in out.getvalue()
    assert list((tmp_path / "Story").iterdir()) == []
    assert "1 of 1 zips not installed" in capsys.readouterr().err


def test_install_names_the_story_folder_it_did_not_find(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.saves, "load", lambda: {TAG: {NAME: save(NAME, GOOD, LSV)}})
    z = tmp_path / f"{NAME}.zip"
    z.write_bytes(GOOD)
    assert cli.main(["saves", "install", str(z)], deps=deps(tmp_path), out=io.StringIO()) == 1
    err = capsys.readouterr().err
    assert f"error: no Story save folder at {tmp_path / 'Story'}" in err
    assert (
        "next: if the game never started on this computer, start it once from Steam, wait for its main menu, close it "
        f"and try again; else set {saves.SAVE_DIR_ENV} to your game's Story save folder"
    ) in err


def test_the_real_saves_of_the_suite_are_all_installable_names():
    """Every published save of the installed suite has a zip name the command maps back to it."""
    index = saves.load()[TAG]
    assert index and all(s.zip.removesuffix(".zip") == n and s.sha256 for n, s in index.items())
