"""Make tests/e2e_community/fixtures/<name>.run.tar.gz from a real bench-v0.11 run dir (a one-off, kept to show how).

    python tests/e2e_community/make_fixture.py RUN_DIR fixtures/luna-windmill.run.tar.gz fixture-luna-windmill

The run is renamed first: a copy of RUN_DIR whose series (the manifest's, the run's own id minus its -rNNN) is
replaced by SERIES in every file, so the fixture names no real run.

The archive holds a run dir small enough to commit and complete enough to pack: the bundle's files as pack scrubbed
them (packed from RUN_DIR with the shipped release, so the bytes are a real run's), the pi session cut down to what
model_identity.extract reads (each assistant message's model fields, no content), and each S*.pi/models.json cut
down to its providers' baseUrl and api (no key, no auth.json). The record streams keep every line: the beats' roots,
the graders and the consistency checks read them whole.
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

from bg3bench.submission import bundle, pack

MESSAGE_KEYS = ("role", "api", "provider", "model", "responseModel", "providerThinkingLevel", "thinkingLevel")


def pi_session(src: Path) -> bytes:
    out: list[str] = []
    for line in src.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        kind = row.get("type")
        if kind in ("model_change", "thinking_level_change"):
            out.append(json.dumps({k: v for k, v in row.items() if k != "parentId"}))
        elif kind == "message" and row["message"].get("role") == "assistant":
            m = {k: row["message"][k] for k in MESSAGE_KEYS if k in row["message"]}
            out.append(json.dumps({"type": "message", "message": m}))
    return ("\n".join(out) + "\n").encode()


def models_json(src: Path) -> bytes:
    provs = json.loads(src.read_text(encoding="utf-8"))["providers"]
    keep = {n: {"baseUrl": p["baseUrl"], "api": p.get("api")} for n, p in provs.items()}
    return (json.dumps({"providers": keep}, indent=1) + "\n").encode()


def renamed(run_dir: Path, series: str, dst: Path) -> Path:
    old = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["series"].encode()
    shutil.copytree(run_dir, dst, ignore=shutil.ignore_patterns("recording", "reset"))
    for p in dst.rglob("*"):
        if p.is_file() and old in (data := p.read_bytes()):
            p.write_bytes(data.replace(old, series.encode()))
    return dst


def main(src: Path, out: Path, series: str) -> None:
    files: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = renamed(src, series, Path(tmp) / series)
        packed = pack.pack(run_dir, Path(tmp) / "out", attempt=pack.Attempt(1), ticket_required=False)
        for p in sorted(packed.bundle_dir.iterdir()):
            if p.name != bundle.ENVELOPE:
                files[p.name] = p.read_bytes()
        for p in sorted((run_dir / "pi-sessions").glob("*.jsonl")):
            files[f"pi-sessions/{p.name}"] = pi_session(p)
        for p in sorted(run_dir.glob("S*.pi/models.json")):
            files[f"{p.parent.name}/models.json"] = models_json(p)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            tar.addfile(info, io.BytesIO(data))
    out.write_bytes(buf.getvalue())


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
