"""A fresh uv and CI run the same Python. Without a pin, uv picked the newest Python that requires-python allows
(walk 2 on 2026-12-13: a fresh uv 0.13.15 installed 3.15.3 while CI sets UV_PYTHON 3.14). The root .python-version
pins it for `uv sync`, `uv run` and `uv run --project <member>`. It stays out of the code digest (CODE_TREE), which
uv.lock is in: setting `requires-python <3.15` instead would rewrite uv.lock and move every release's code_sha1."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from bg3harness import pins
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parents[2]


def _pinned() -> str:
    return (ROOT / ".python-version").read_text(encoding="utf-8").strip()


def test_the_pin_is_ci_python() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    m = re.search(r'^\s*UV_PYTHON:\s*"([^"]+)"', ci, re.M)
    assert m, "ci.yml sets no UV_PYTHON"
    assert _pinned() == m.group(1)


def test_every_project_allows_the_pin() -> None:
    projects = [
        ROOT / "uv.lock",
        *sorted(ROOT.glob("*/pyproject.toml")),
        *sorted(ROOT.glob("packages/*/pyproject.toml")),
    ]
    bounds: dict[str, str] = {}
    for f in projects:
        data = tomllib.loads(f.read_text(encoding="utf-8"))
        spec = str(data.get("requires-python") or data.get("project", {}).get("requires-python") or "")
        if spec:
            bounds[f.relative_to(ROOT).as_posix()] = spec
    assert {"uv.lock", "bridge/pyproject.toml", "packages/bench/pyproject.toml"} <= set(bounds), bounds
    assert {k: v for k, v in bounds.items() if _pinned() + ".0" not in SpecifierSet(v)} == {}


def test_the_pin_is_not_code() -> None:
    assert not any(p == ".python-version" or ".python-version".startswith(p + "/") for p in pins.CODE_TREE)
