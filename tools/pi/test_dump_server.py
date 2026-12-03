"""tools/pi/dump_server.py writes the texts the validator hashes as raw bytes (C02: pi-system.txt against the
manifest's prompt sha256, bg3-instructions.txt against its server:instructions part) with "\\n" line ends on every OS.
Windows' text mode would write "\\r\\n"; the child here simulates it (Path.write_text without newline= translates),
so a write that leaves newline unset fails on Linux too."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# Path.write_text as on Windows: newline=None turns "\n" into os.linesep ("\r\n") there
WINDOWS_TEXT_MODE = """
import pathlib, runpy, sys
_orig = pathlib.Path.write_text
def write_text(self, data, encoding=None, errors=None, newline=None):
    if newline is None:
        data, newline = data.replace("\\n", "\\r\\n"), ""
    return _orig(self, data, encoding=encoding, errors=errors, newline=newline)
pathlib.Path.write_text = write_text
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class DumpServerLineEnds(unittest.TestCase):
    def test_the_hashed_texts_have_lf_line_ends_under_windows_text_mode(self) -> None:
        from bg3harness import run_manifest

        with tempfile.TemporaryDirectory() as d:
            files = {k: Path(d) / f"{k}.out" for k in ("system", "tools", "instructions")}
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(REPO / "bridge/src"), os.environ.get("PYTHONPATH", "")]),
            }
            for k in ("BG3AI_TOOLS", "BG3AI_TOOLS_OFF", "BG3AI_PROMPT_CONDITION", "BG3AI_SIDE"):
                env.pop(k, None)
            args = [x for k, f in files.items() for x in (f"--{k}", str(f))]
            subprocess.run([sys.executable, "-c", WINDOWS_TEXT_MODE, str(REPO / "tools/pi/dump_server.py"), *args],
                           check=True, capture_output=True, timeout=300, env=env)  # fmt: skip
            raw = {k: f.read_bytes() for k, f in files.items()}
            for k, b in raw.items():
                self.assertNotIn(b"\r", b, k)
            tools = [t["name"] for t in json.loads(raw["tools"])]
            # as client_setup.run_files builds the manifest and validate.c02_served checks the bundle's copies
            f = run_manifest.manifest_fields("pi", None, "rules", tools, None, files["instructions"].read_text("utf-8"))
            parts = {p["file"]: p["sha256"] for p in f["prompt"]["parts"]}
            self.assertEqual(sha(raw["system"]), f["prompt"]["sha256"])
            self.assertEqual(sha(raw["instructions"].decode().strip().encode()), parts["server:instructions"])


if __name__ == "__main__":
    unittest.main()
