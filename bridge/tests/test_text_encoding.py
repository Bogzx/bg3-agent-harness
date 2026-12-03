"""Our text files are UTF-8 on every OS. Windows' default text encoding is cp1252, which can't write or read what the
game and the agent put in them (arrows, curly quotes, check marks). A child Python under a non-UTF-8 locale fails the
same way an open() without an encoding fails on Windows."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

TEXT = "Za'krug’s note → ✓ Ünïcode"  # noqa: RUF001  (the curly quote is the point)

CHILD = """
import locale, sys
from pathlib import Path
from bg3ai import debrief_text, progress
text, d = {text}, Path(sys.argv[1])
print(locale.getencoding())
rec = {{"note": text}}
debrief_text.append(d / "debrief.jsonl", rec)
assert debrief_text.load_history(d / "debrief.jsonl") == [rec]
progress.write_summary({{"note": text, "n": 1}}, d / "summary.json", d / "history.jsonl", "S001")
"""


def test_history_and_summary_files_are_utf8_under_a_non_utf8_locale(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    env.update(LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0")
    code = CHILD.format(text=json.dumps(TEXT))  # \\u escapes: the child's source stays ASCII
    r = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", code, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().lower().replace("-", "") not in ("utf8", ""), "the child must not default to UTF-8"
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))["note"] == TEXT
    assert TEXT in (tmp_path / "history.jsonl").read_text(encoding="utf-8")
