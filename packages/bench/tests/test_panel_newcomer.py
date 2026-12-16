# pyright: basic
"""The panel on a newcomer's machine (walk 1216): a clone without runtime/, and $BG3BENCH_CONFIG_DIR."""

import shutil
from pathlib import Path

import pytest

from bg3bench import tickets
from bg3bench.serve import server as server_mod


def test_default_checks_on_a_clone_without_runtime(monkeypatch, tmp_path):
    """Newcomer walk 1216 #1: a fresh clone has no runtime/ yet, and Preflight showed FileNotFoundError instead of its
    checks. The disk check measures the nearest folder that exists, as the doctor's does."""
    monkeypatch.setattr(server_mod.preflight, "preflight", lambda ctx: [])
    measured: list[Path] = []
    real = shutil.disk_usage

    def usage(path):
        measured.append(Path(path))
        return real(path)

    monkeypatch.setattr(server_mod.shutil, "disk_usage", usage)
    lines = server_mod.default_checks(tmp_path, tmp_path / "runtime")()
    assert "disk" in {name for _, name, _ in lines} and measured == [tmp_path]


def test_main_takes_the_config_dir_login_uses(monkeypatch, tmp_path):
    """Newcomer walk 1216 #6: with $BG3BENCH_CONFIG_DIR set, `bg3bench login` and `saves install` used that folder,
    but the panel kept ~/.config/bg3bench, wrote its panel-token there and handed it to the matrix it started. With no
    --config-dir it now takes the folder login does (tickets.config_dir)."""
    made = {}
    monkeypatch.setattr(server_mod.launch, "MatrixProcess", lambda repo, runtime, environ: made.update(environ) or None)
    monkeypatch.setattr(server_mod, "serve", lambda *a, **k: (_ for _ in ()).throw(SystemExit(0)))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(tickets.CONFIG_ENV, str(tmp_path / "cfg"))
    with pytest.raises(SystemExit):
        server_mod.main(["--repo", str(tmp_path)])
    assert made[tickets.CONFIG_ENV] == str(tmp_path / "cfg") and (tmp_path / "cfg" / "panel-token").exists()
    assert not (tmp_path / "home").exists()
