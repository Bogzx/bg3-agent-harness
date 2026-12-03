"""Our four packages and the runner/ scripts import with the POSIX-only stdlib modules gone, as on Windows.

A child process first imports the third-party modules that pick their own POSIX/Windows code by sys.platform (mcp's
stdio server imports fcntl on Linux), then puts None in sys.modules for fcntl/resource/termios/pwd/grp, then
imports each of our modules. One of ours importing them at module level fails the import here. Locks go through
bg3ai.hostos; other POSIX calls belong inside a function or behind a sys.platform check.
"""

import json
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = [
    ROOT / "bridge/src",
    ROOT / "packages/harness/src",
    ROOT / "packages/bench/src",
    ROOT / "packages/playthrough/src",
]
PACKAGES = ["bg3ai", "bg3harness", "bg3bench", "bg3play"]
RUNNER = ROOT / "runner"  # its scripts import as top-level modules (runner/ on sys.path, as `python runner/play.py`)
POSIX_ONLY = ["fcntl", "resource", "termios", "pwd", "grp"]
THIRD_PARTY_FIRST = ["mcp.server.stdio"]  # imports fcntl itself on POSIX only (`if sys.platform != "win32"`)
NOT_IMPORTED = {
    "bg3bench.export_inspect",  # needs the optional inspect_ai extra
    "bg3harness.video.__main__",  # a CLI: argparse exits at import
    "legacy_series",  # imported through legacy_cli (alone it hits its circular import with legacy_cli)
}

CHILD = textwrap.dedent("""
    import importlib, json, pkgutil, sys
    src, packages, scripts, posix_only, first, skip = json.loads(sys.argv[1])
    sys.path[:0] = src
    for name in first:
        importlib.import_module(name)
    for name in posix_only:
        sys.modules[name] = None
    names = [s for s in scripts if s not in skip]
    for pkg in packages:
        mod = importlib.import_module(pkg)
        names += [i.name for i in pkgutil.walk_packages(mod.__path__, pkg + ".") if i.name not in skip]
    failed = {}
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError as e:
            if e.name in posix_only:
                failed[name] = str(e)
    print(json.dumps(failed))
""")


class PortableImports(unittest.TestCase):
    def test_no_module_imports_a_posix_only_module_at_import_time(self):
        scripts = sorted(p.stem for p in RUNNER.glob("*.py") if not p.name.startswith("test_"))
        self.assertIn("play", scripts)
        src = [str(p) for p in [*SRC, RUNNER]]
        arg = json.dumps([src, PACKAGES, scripts, POSIX_ONLY, THIRD_PARTY_FIRST, sorted(NOT_IMPORTED)])
        out = subprocess.run([sys.executable, "-c", CHILD, arg], capture_output=True, text=True, cwd=ROOT, timeout=240)
        self.assertEqual(out.returncode, 0, out.stderr[-3000:])
        self.assertEqual(sorted(json.loads(out.stdout.strip().splitlines()[-1])), [])  # the modules that failed


if __name__ == "__main__":
    unittest.main()
