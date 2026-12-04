"""Every text read and write in the code a Windows run takes names its encoding, subprocess pipes included.

Windows' default is cp1252, so a `read_text()`, `write_text(s)` or text-mode `open()` without `encoding=` reads and
writes other bytes there than on Linux, and fails on text cp1252 lacks (bridge/tests/test_text_encoding.py shows it
under a non-UTF-8 locale); a `text=True` pipe decodes a child's output (claude's, pi's UTF-8) with it too, and
fails on bytes cp1252 leaves undefined. ruff's PLW1514 is a preview rule and misses `(dir / "x").read_text()`, hence
this scan.
Linux-only modules (they read /proc or drive Linux tools) are left out.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNED = [
    "bridge/src",
    "packages/bench/src",
    "packages/harness/src",
    "packages/playthrough/src",
    "runner/legacy_cli.py",
    "runner/legacy_series.py",
    "runner/play.py",
    "runner/testenv.py",
]
LINUX_ONLY = {
    "packages/harness/src/bg3harness/bg3le_prebuilt.py",
    "packages/harness/src/bg3harness/game/oom.py",
    "packages/harness/src/bg3harness/host_tuning.py",
    "packages/harness/src/bg3harness/ramwatch.py",
    "packages/harness/src/bg3harness/sandbox.py",
}
SUBPROCESS = {"run", "Popen", "check_output", "check_call", "call"}  # also an injected `run=subprocess.run`
NOT_FILES = {"os", "io", "gzip", "tarfile", "zipfile", "webbrowser", "socket"}  # their .open isn't a text file's


def _mode(call: ast.Call, pos: int) -> object:
    for k in call.keywords:
        if k.arg == "mode":
            return k.value.value if isinstance(k.value, ast.Constant) else None
    if len(call.args) > pos:
        a = call.args[pos]
        return a.value if isinstance(a, ast.Constant) else None
    return "r"


def _true(v: ast.expr) -> bool:
    """text=True, or a value that may be true (text=bool_var): only a literal False is safe."""
    return not (isinstance(v, ast.Constant) and not v.value)


def unencoded(src: str) -> list[int]:
    """Lines with a text read/write that names no encoding."""
    out: list[int] = []
    for n in ast.walk(ast.parse(src)):
        if not isinstance(n, ast.Call) or any(k.arg == "encoding" for k in n.keywords):
            continue
        f = n.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if name in SUBPROCESS and any(k.arg in ("text", "universal_newlines") and _true(k.value) for k in n.keywords):
            out.append(n.lineno)  # a subprocess pipe decoded with the locale's code page
        elif (isinstance(f, ast.Attribute) and f.attr == "read_text" and not n.args) or (
            isinstance(f, ast.Attribute) and f.attr == "write_text" and len(n.args) == 1
        ):
            out.append(n.lineno)
        elif (isinstance(f, ast.Name) and f.id == "open") or (
            isinstance(f, ast.Attribute) and f.attr == "open" and ast.unparse(f.value).split(".")[0] not in NOT_FILES
        ):
            m = _mode(n, 1 if isinstance(f, ast.Name) else 0)
            if isinstance(m, str) and "b" not in m:
                out.append(n.lineno)
    return out


def test_the_scan_finds_each_form() -> None:
    src = (
        'p.read_text()\n(d / "x").write_text(s)\nopen(p, "a")\np.open()\nopen(p, "rb")\np.read_text(encoding="utf-8")\n'
        'subprocess.run(c, text=True)\nPopen(c, universal_newlines=True)\nrun(c, text=True, encoding="utf-8")\n'
        'run(c, text=False)\nrun(c, capture_output=True)\nEvent("x", text=msg)\n'
    )
    assert unencoded(src) == [1, 2, 3, 4, 7, 8]


def test_windows_path_code_names_the_encoding_of_every_text_file() -> None:
    found: list[str] = []
    for entry in SCANNED:
        p = ROOT / entry
        for f in [p] if p.is_file() else sorted(p.rglob("*.py")):
            rel = f.relative_to(ROOT).as_posix()
            if rel not in LINUX_ONLY:
                found += [f"{rel}:{ln}" for ln in unencoded(f.read_text(encoding="utf-8"))]
    assert found == [], "add encoding=\"utf-8\" (bytes: mode 'b'):\n" + "\n".join(found)
