# pyright: basic
"""A run dir a Windows harness wrote: Python's text-mode writes there end every line with CRLF (facts.jsonl,
rolls.jsonl, the events logs, manifest.json and result.json). Pack, the ticket's line counts and every validator check
read them as they read the LF run dir (Windows paths in them: test_submission_pack's scrub tests)."""

from __future__ import annotations

import json
from pathlib import Path

from test_submission_pack import do_pack, run_dir

from bg3bench.submission import release, ticket_hash, validate


def crlf_copy(src: Path, dst: Path) -> Path:
    dst.mkdir()
    for p in src.iterdir():
        if p.is_file():
            data = p.read_bytes()
            (dst / p.name).write_bytes(
                data.replace(b"\n", b"\r\n") if p.suffix in (".jsonl", ".json", ".txt") else data
            )
    return dst


def verdicts(bundle_dir: Path) -> list[tuple[str, bool | None, str]]:
    rel = validate.Release.from_json(json.loads(release.default_path().read_text()))
    return [(r.code, r.ok, r.detail) for r in validate.validate(bundle_dir, rel, submission=False).checks]


def test_a_crlf_run_dir_packs_and_validates_like_its_lf_twin(tmp_path: Path):
    lf = run_dir(tmp_path)
    crlf = crlf_copy(lf, tmp_path / "run-crlf")
    assert b"\r\n" in (crlf / "facts.jsonl").read_bytes()
    a, b = do_pack(lf, tmp_path / "out-lf"), do_pack(crlf, tmp_path / "out-crlf")
    files = [{p.name: p.read_bytes() for p in x.bundle_dir.iterdir()} for x in (a, b)]
    assert ticket_hash.counts(files[0]) == ticket_hash.counts(files[1])
    assert verdicts(a.bundle_dir) == verdicts(b.bundle_dir)
