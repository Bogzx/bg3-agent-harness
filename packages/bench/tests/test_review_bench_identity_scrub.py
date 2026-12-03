"""Review (site-board, 2026-12-03): pack writes bundle.json `model_identity` from the raw run dir and never scrubs it.

model_identity.extract reads the unscrubbed run dir (pi-sessions, S*.pi/models.json) and pack puts the result into
bundle.json as is, while every record file goes through scrub.Scrubber. A value the submitter's .env holds (here the
host of a self-hosted endpoint, which models.json's baseUrl names and extract copies into `api_host`) is therefore
left in bundle.json. The local S01 then rejects the run, and its advice ("add it to .env") cannot help because the
value is in .env already. A value the scrub does not know about goes to the site in api_host, and nothing tells
the submitter that bundle.json carries their endpoint's host.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

from bg3bench.submission import pack, validate

FIXTURE = Path(__file__).parent / "e2e_community" / "fixtures" / "luna-windmill.run.tar.gz"  # a real v0.11 run
HOST = "gpu-box.alice-home.example"  # the submitter's own endpoint, kept in their .env


def _run(tmp_path: Path) -> Path:
    run = tmp_path / "run"
    run.mkdir()
    with tarfile.open(FIXTURE) as tar:
        tar.extractall(run, filter="data")
    models = run / "S001.pi" / "models.json"
    doc = json.loads(models.read_text(encoding="utf-8"))
    doc["providers"]["openai-codex"]["baseUrl"] = f"https://{HOST}/v1"
    models.write_text(json.dumps(doc), encoding="utf-8")
    return run


def test_a_dotenv_value_never_reaches_bundle_json_through_model_identity(tmp_path: Path) -> None:
    out = tmp_path / "out"
    p = pack.pack(_run(tmp_path), out, attempt=pack.Attempt(1), literals=[HOST], ticket_required=True)
    shipped = {f.name: f.read_bytes() for f in p.bundle_dir.iterdir() if f.is_file()}
    assert "model_identity" in p.envelope
    carriers = sorted(n for n, data in shipped.items() if HOST.encode() in data)
    assert carriers == [], f"a scrubbed .env value leaves the machine in {carriers}"


def test_a_run_whose_endpoint_host_is_in_dotenv_passes_s01(tmp_path: Path) -> None:
    out = tmp_path / "out"
    p = pack.pack(_run(tmp_path), out, attempt=pack.Attempt(1), literals=[HOST], ticket_required=True)
    release = validate.Release.from_json(
        json.loads((pack.RELEASES / "bench-v0.11.json").read_text(encoding="utf-8")) | {"tickets": {"version": 1}}
    )
    v = validate.validate(p.bundle_dir, release, submission=False, literals=[HOST])
    s01 = next(r for r in v.checks if r.code == "S01")
    assert s01.ok is True, f"S01 rejects the submitter's own packed bundle: {s01.detail}"


def test_a_dotenv_value_in_the_declared_block_is_scrubbed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    pack.pack(_run(tmp_path), out, attempt=pack.Attempt(1), literals=[HOST], ticket_required=True)
    p = pack.add_declared(out, {"name": f"my model on {HOST}"}, literals=[HOST])
    assert p.envelope["declared"] == {"name": "my model on <env>"}
    assert HOST.encode() not in (p.bundle_dir / "bundle.json").read_bytes()
