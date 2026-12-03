"""Portability lint: what pyright flags only when it checks our source as Windows code.

pyright runs twice over the non-test source of the four packages and runner/ (the tracked pyrightconfig.json's
settings without its `ignore` list, so the legacy-ignored files are checked too): once as Linux, once as Windows.
An error of the Windows run that the Linux run doesn't have is a Linux-only call (`fcntl`, `os.killpg`,
`os.getuid`, `signal.SIGKILL`, ...) reachable on Windows. Such errors fail the check unless
tools/ci/windows_lint_allowlist.txt lists the file (`<path>  # <reason>`: Linux-only by design, or not ported
yet). A listed file without such errors fails too, until its line is removed: the list only gets shorter.

Put a Linux-only call behind `if sys.platform != "win32":` (or `assert sys.platform != "win32"` in a function only
POSIX reaches), or use bg3ai.hostos, which has both.

    uv run python tools/ci/windows_lint.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).with_name("windows_lint_allowlist.txt")
SOURCES = ["bridge/src", "packages/harness/src", "packages/bench/src", "packages/playthrough/src", "runner"]
TEST_GLOBS = ["**/test_*.py", "**/tests/**", "**/testenv.py", "**/conftest.py"]

Key = tuple[str, int, str, str]  # (repo-relative file, line, rule, message)


def lint_config(base: dict[str, Any], platform: str) -> dict[str, Any]:
    """The tracked config for one platform: our source only, no `ignore` list (paths stay relative to the repo:
    pyright ignores absolute `include` paths)."""
    cfg = {k: v for k, v in base.items() if k != "ignore"}
    cfg["include"] = SOURCES
    cfg["exclude"] = [*base.get("exclude", []), *TEST_GLOBS]
    cfg["pythonPlatform"] = platform
    return cfg


def errors(report: dict[str, Any], root: Path = ROOT) -> set[Key]:
    out: set[Key] = set()
    for d in report.get("generalDiagnostics", []):
        if d.get("severity") != "error":
            continue
        try:
            rel = Path(d["file"]).resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        out.add((rel, d["range"]["start"]["line"] + 1, d.get("rule", ""), d["message"].splitlines()[0]))
    return out


def run_pyright(cfg: dict[str, Any], python: str = sys.executable) -> dict[str, Any]:
    """pyright with cfg, written for the run next to the tracked config (its relative paths) and removed after."""
    with tempfile.NamedTemporaryFile("w", dir=ROOT, prefix=".windows-lint-", suffix=".json") as f:
        f.write(json.dumps(cfg))
        f.flush()
        r = subprocess.run(
            [python, "-m", "pyright", "--outputjson", "--pythonpath", python, "-p", f.name],
            capture_output=True, text=True, cwd=ROOT,
        )  # fmt: skip
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"pyright gave no JSON (exit {r.returncode}): {(r.stderr or r.stdout)[-2000:]}") from None


def parse_allowlist(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for n, raw in enumerate(text.splitlines(), 1):
        body, _, reason = raw.partition("#")
        path = body.strip()
        if not path:
            continue
        if not reason.strip():
            raise ValueError(f"line {n}: {path} needs a reason after '#'")
        if path in out:
            raise ValueError(f"line {n}: {path} is listed twice")
        out[path] = reason.strip()
    return out


def problems(windows_only: Iterable[Key], allowed: dict[str, str]) -> list[str]:
    found = sorted(windows_only)
    files = {k[0] for k in found}
    out = [f"{f}:{line}: {msg} ({rule}) [Windows only]" for f, line, rule, msg in found if f not in allowed]
    out += [f"{p}: listed in {ALLOWLIST.name} but has no Windows-only error: remove its line" for p in allowed
            if p not in files]  # fmt: skip
    return out


def main(run: Callable[[dict[str, Any]], dict[str, Any]] = run_pyright) -> int:
    base = json.loads((ROOT / "pyrightconfig.json").read_text())
    linux = errors(run(lint_config(base, "Linux")))
    windows = errors(run(lint_config(base, "Windows")))
    out = problems(windows - linux, parse_allowlist(ALLOWLIST.read_text()))
    for line in out:
        print(line)
    print(f"windows lint: {len(windows - linux)} Windows-only errors, {len(out)} problems")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main())
