# pyright: basic
"""bg3bench.submission.model_identity: the model a run used, read from its client's log; M01.

fixtures/model_identity/pi-*: trimmed copies of real, published bench-v0.11 run dirs (manifest client/model,
the per-session models.json without its key line, pi's session file cut to its model/thinking changes and three
assistant messages without content or usage). No Claude Code or Codex bench run was at hand, so those run dirs
are built here from the stream formats bg3harness.clients parses (ClaudeClient, CodexClient).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from bg3bench.submission import model_identity as mi

FIX = Path(__file__).parent / "fixtures" / "model_identity"


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def manifest(d: Path, client: str, slug: str) -> None:
    d.mkdir(parents=True, exist_ok=True)
    doc = {"client": {"name": client, "version": "9.9"}, "model": {"slug": slug, "reasoning_effort": "medium"}}
    (d / "manifest.json").write_text(json.dumps(doc))


def pi_copy(tmp_path: Path, name: str = "pi-haiku") -> Path:
    d = tmp_path / name
    shutil.copytree(FIX / name, d)
    return d


def session_file(d: Path) -> Path:
    return next((d / "pi-sessions").glob("*.jsonl"))


def append_message(d: Path, **message: Any) -> None:
    f = session_file(d)
    row = {"type": "message", "id": "x", "message": {"role": "assistant", **message}}
    f.write_text(f.read_text() + json.dumps(row) + "\n")


def schema() -> jsonschema.Draft202012Validator:
    doc = {
        "type": "object",
        "additionalProperties": False,
        "properties": mi.BUNDLE_SCHEMA_PROPERTIES,
        "$defs": mi.BUNDLE_SCHEMA_DEFS,
    }
    jsonschema.Draft202012Validator.check_schema(doc)
    return jsonschema.Draft202012Validator(doc)


def valid(out: dict[str, Any]) -> dict[str, Any]:
    errs = [e.message for e in schema().iter_errors({"model_identity": out})]
    assert errs == []
    return out


# ------------------------------------------------------------------------------------------------------- extract


def test_pi_anthropic_known_id() -> None:
    out = valid(mi.extract(FIX / "pi-haiku"))
    assert out == {
        "schema": 1,
        "client": "pi",
        "client_version": "1.3.0",
        "source": "logged",
        "id_from": "response",
        "model_ids": {"claude-haiku-5-5": 3},
        "requested": {"claude-haiku-5-5": 3},
        "responses": 3,
        "mixed": False,
        "provider": "anthropic",
        "providers": {"anthropic": 3},
        "api": "anthropic-messages",
        "api_host": "api.anthropic.com",
        "params": {"effort": ["medium"]},
    }


def test_pi_deepseek_completions_records_the_response_id() -> None:
    out = valid(mi.extract(FIX / "pi-deepseek"))
    assert (out["model_ids"], out["id_from"], out["api_host"], out["params"]) == (
        {"deepseek-flash": 3},
        "response",
        "api.deepseek.com",
        {"effort": ["high"]},
    )


def test_pi_codex_responses_only_records_the_requested_id() -> None:
    out = valid(mi.extract(FIX / "pi-sol"))
    assert (out["source"], out["model_ids"], out["id_from"], out["provider"], out["api_host"]) == (
        "logged",
        {"gpt-6.1-sol": 3},
        "request",
        "openai-codex",
        "chatgpt.com",
    )


def test_pi_response_model_is_the_served_id_and_makes_the_run_mixed(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    append_message(
        d, api="anthropic-messages", provider="anthropic", model="claude-haiku-5-5", responseModel="claude-sonnet-5-5"
    )
    out = valid(mi.extract(d))
    assert out["model_ids"] == {"claude-haiku-5-5": 3, "claude-sonnet-5-5": 1}
    assert out["requested"] == {"claude-haiku-5-5": 4}
    assert out["mixed"] is True and out["responses"] == 4


def test_pi_two_providers_has_no_single_provider(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    append_message(d, api="openai-completions", provider="deepseek", model="deepseek-flash")
    out = valid(mi.extract(d))
    assert (out["provider"], out["api"], out["api_host"], out["mixed"]) == (None, None, None, True)
    assert out["providers"] == {"anthropic": 3, "deepseek": 1}


def test_pi_one_request_only_message_makes_the_run_request_only(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    append_message(d, api="openai-codex-responses", provider="anthropic", model="claude-haiku-5-5")
    assert mi.extract(d)["id_from"] == "request"


def test_pi_without_session_files_reads_the_raw_stream(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    rows = [json.loads(ln) for ln in session_file(d).read_text().splitlines()]
    shutil.rmtree(d / "pi-sessions")
    stream = [{"type": "message_end", "message": r["message"]} for r in rows if r["type"] == "message"]
    other = {"type": "tool_execution_end", "note": "message_end"}  # names message_end, isn't one
    write_jsonl(d / "S001.jsonl", [{"type": "message_start"}, other, *stream])
    write_jsonl(d / "S001.events.jsonl", [{"kind": "init", "model": "not-read-for-pi"}])
    assert mi.extract(d)["model_ids"] == {"claude-haiku-5-5": 3}


def test_bad_lines_are_skipped(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    f = session_file(d)
    f.write_text(f.read_text() + '{"type":"message","message":{"role":"assistant",\n[1,2]\n')
    assert mi.extract(d)["model_ids"] == {"claude-haiku-5-5": 3}


def test_rows_and_messages_that_name_no_model_are_not_counted(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    f = session_file(d)
    junk = [
        '["assistant"]',  # JSON, not an object
        json.dumps({"type": "model_change", "note": "assistant"}),  # not a message
        json.dumps({"type": "message", "message": {"role": "user", "content": "assistant"}}),
        json.dumps({"type": "message", "message": {"role": "assistant", "api": "anthropic-messages"}}),  # no model
    ]
    f.write_text(f.read_text() + "\n".join(junk) + "\n")
    (d / "pi-sessions" / "not-a-file.jsonl").mkdir()  # unreadable as a log: skipped
    out = valid(mi.extract(d))
    assert (out["model_ids"], out["responses"], out["id_from"]) == ({"claude-haiku-5-5": 3}, 3, "response")


def test_a_message_without_its_api_or_provider_counts_but_names_neither(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    append_message(d, model="claude-haiku-5-5")
    out = valid(mi.extract(d))
    assert out["model_ids"] == {"claude-haiku-5-5": 4} and out["providers"] == {"anthropic": 3}
    assert out["id_from"] == "request"  # the API it came from is unknown: not a response id
    assert (out["api"], out["provider"]) == ("anthropic-messages", "anthropic")


@pytest.mark.parametrize(
    "models_json",
    [
        "{",
        '{"providers": ["anthropic"]}',
        '{"providers": {"anthropic": {"api": "x"}}}',
        '{"providers": {"anthropic": 1}}',
    ],
    ids=["not JSON", "providers not an object", "no baseUrl", "provider not an object"],
)
def test_a_models_json_without_a_base_url_gives_no_api_host(tmp_path: Path, models_json: str) -> None:
    d = pi_copy(tmp_path)
    (d / "S001.pi" / "models.json").write_text(models_json)
    out = valid(mi.extract(d))
    assert (out["provider"], out["api_host"]) == ("anthropic", None)


def test_a_manifest_client_that_is_not_an_object_falls_back_to_the_run_files(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    (d / "manifest.json").write_text(json.dumps({"client": "pi"}))
    out = valid(mi.extract(d))
    assert (out["client"], out["client_version"], out["model_ids"]) == ("pi", None, {"claude-haiku-5-5": 3})


def test_no_log_is_missing(tmp_path: Path) -> None:
    d = tmp_path / "run"
    manifest(d, "pi", "claude-haiku-5-5")
    out = valid(mi.extract(d))
    assert (out["source"], out["model_ids"], out["id_from"], out["mixed"]) == ("missing", {}, None, False)


def test_no_manifest_and_no_log_is_an_unknown_client(tmp_path: Path) -> None:
    out = valid(mi.extract(tmp_path))
    assert (out["client"], out["client_version"], out["source"]) == ("unknown", None, "missing")


def claude_run(tmp_path: Path) -> Path:
    d = tmp_path / "claude-run"
    manifest(d, "claude", "claude-opus-5-5")

    def assistant(mid: str, model: str, block: dict[str, Any]) -> dict[str, Any]:
        return {"type": "assistant", "message": {"id": mid, "model": model, "content": [block]}, "session_id": "s"}

    text = {"type": "text", "text": "ok"}
    write_jsonl(
        d / "S001.jsonl",
        [
            {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": "s", "tools": []},
            assistant("msg_1", "claude-opus-5-5", {"type": "thinking", "thinking": ""}),
            assistant("msg_1", "claude-opus-5-5", {"type": "tool_use", "id": "t1", "name": "x", "input": {}}),
            {"type": "user", "message": {"content": []}},
            assistant("msg_2", "claude-opus-5-5", text),
            assistant("msg_3", "<synthetic>", {"type": "text", "text": "API Error: 529"}),
            {"type": "result", "subtype": "success", "session_id": "s"},
        ],
    )
    write_jsonl(
        d / "S001-c1.jsonl",
        [
            {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": "s"},
            assistant("msg_1", "claude-sonnet-5-5", text),  # another process: its own message ids
        ],
    )
    write_jsonl(d / "S001.events.jsonl", [{"kind": "init", "model": "claude-opus-5-5"}])
    write_jsonl(d / "S001.turns.jsonl", [{"type": "assistant", "message": {"id": "z", "model": "not-a-stream"}}])
    return d


def test_claude_code_counts_each_message_once_and_skips_synthetic(tmp_path: Path) -> None:
    out = valid(mi.extract(claude_run(tmp_path)))
    assert out["client"] == "claude"
    assert (out["source"], out["id_from"]) == ("logged", "response")
    assert out["model_ids"] == {"claude-opus-5-5": 2, "claude-sonnet-5-5": 1}
    assert out["requested"] == {"claude-opus-5-5": 3}
    assert (out["mixed"], out["provider"], out["params"]) == (True, "anthropic", {})


def test_claude_code_without_init_or_message_ids_counts_every_line_and_requests_nothing(tmp_path: Path) -> None:
    d = tmp_path / "claude-run"
    manifest(d, "claude", "claude-opus-5-5")
    line = {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": []}}
    write_jsonl(d / "S001.jsonl", [line, line])
    out = valid(mi.extract(d))
    assert (out["model_ids"], out["requested"], out["responses"]) == ({"claude-opus-5-5": 2}, {}, 2)


def test_codex_cli_logs_only_the_requested_model(tmp_path: Path) -> None:
    d = tmp_path / "codex-run"
    manifest(d, "codex", "gpt-6.1-sol")
    write_jsonl(d / "S001.jsonl", [{"type": "thread.started", "thread_id": "t1"}, {"type": "turn.completed"}])
    write_jsonl(d / "S001.events.jsonl", [{"kind": "init", "model": "gpt-6.1-sol"}, {"kind": "result"}])
    write_jsonl(d / "S001-c1.events.jsonl", [{"kind": "init", "model": "gpt-6.1-sol"}, {"kind": "init", "model": ""}])
    out = valid(mi.extract(d))
    assert (out["source"], out["model_ids"], out["requested"], out["id_from"]) == (
        "requested",
        {},
        {"gpt-6.1-sol": 2},
        None,
    )


def test_many_ids_are_capped(tmp_path: Path) -> None:
    d = pi_copy(tmp_path)
    for i in range(mi.MAX_IDS + 5):
        append_message(d, api="anthropic-messages", provider="anthropic", model=f"m{i:02d}")
    out = valid(mi.extract(d))
    assert len(out["model_ids"]) == mi.MAX_IDS + 1
    assert out["model_ids"][mi.OTHER] == 6  # 38 ids, 32 kept; haiku (3 messages) is the most common: kept
    assert out["model_ids"]["claude-haiku-5-5"] == 3
    assert out["responses"] == mi.MAX_IDS + 8


def test_schema_refuses_a_hand_written_identity() -> None:
    good = mi.extract(FIX / "pi-haiku")
    for bad in ({**good, "source": "trust me"}, {**good, "extra": 1}, {**good, "model_ids": {"a": -1}}):
        assert list(schema().iter_errors({"model_identity": bad}))
    assert list(schema().iter_errors({"declared": {"name": "x", "link": "http://insecure"}}))
    assert not list(schema().iter_errors({"declared": {"name": "my-ft", "base_model": "x", "link": "https://h/x"}}))


# ------------------------------------------------------------------------------------------------------------ M01


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("anthropic/Claude-Haiku-5-5", "claude-haiku-5-5"),
        ("claude-haiku-5-5-20261001", "claude-haiku-5-5"),
        ("gpt-4o-2024-08-06", "gpt-4o"),
        ("meta-llama/llama-4-70b:free", "llama-4-70b"),
        ("deepseek-flash@2026-11-01", "deepseek-flash"),
        ("gemini-3-pro-latest", "gemini-3-pro"),
    ],
)
def test_family_drops_prefix_and_tags(a: str, b: str) -> None:
    assert mi.family(a) == mi.family(b)


def test_family_keeps_different_models_apart() -> None:
    assert mi.family("claude-haiku-5-5") != mi.family("claude-sonnet-5-5")
    assert mi.family("gpt-6.1-sol") != mi.family("gpt-6-sol")


def env(
    ids: dict[str, int] | None,
    source: str = "logged",
    base: str | None = None,
    requested: dict[str, int] | None = None,
    id_from: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if ids is not None:
        out["model_identity"] = {"schema": 1, "client": "pi", "source": source, "model_ids": ids, "mixed": len(ids) > 1}
        if requested is not None:
            out["model_identity"]["requested"] = requested
        if id_from is not None:
            out["model_identity"]["id_from"] = id_from
    if base is not None:
        out["declared"] = {"name": "my agent", "base_model": base}
    return out


def man(slug: str) -> dict[str, Any]:
    return {"model": {"slug": slug}}


def test_m01_known_id_passes() -> None:
    assert mi.m01_model(env({"claude-haiku-5-5": 335}), man("claude-haiku-5-5")) == (True, "")


def test_m01_on_the_real_fixtures() -> None:
    for name, detail in (("pi-haiku", ""), ("pi-deepseek", ""), ("pi-sol", mi.REQUESTED_NOTE)):
        m = json.loads((FIX / name / "manifest.json").read_text())
        assert mi.m01_model({"model_identity": mi.extract(FIX / name)}, m) == (True, detail)


def test_m01_a_log_of_only_the_requested_id_passes_marked_requested() -> None:
    """DECISIONS.md 2026-12-03 20:43: a log naming the requested model, with no different returned id, is M01 ok
    with the mark 'requested' (pi over openai-codex records only the asked-for id), not 'could not run'."""
    e = env({"gpt-6.1-sol": 12}, id_from="request")
    assert mi.m01_model(e, man("gpt-6.1-sol")) == (True, mi.REQUESTED_NOTE)
    assert mi.REQUESTED_NOTE.startswith("requested: ")


def test_m01_codex_cli_requested_source_is_checked_against_the_requested_id() -> None:
    """Codex CLI: source 'requested', no per-response ids, only the -m it was started with."""
    e = env({}, source="requested", requested={"gpt-6.1-sol": 1})
    assert mi.m01_model(e, man("gpt-6.1-sol")) == (True, mi.REQUESTED_NOTE)


def test_m01_requested_id_of_another_model_flags() -> None:
    ok, why = mi.m01_model(env({}, source="requested", requested={"gpt-6-sol": 1}), man("gpt-6.1-sol"))
    assert ok is False and "'gpt-6.1-sol'" in why and "gpt-6-sol x1" in why
    ok, why = mi.m01_model(env({"gpt-6.1-sol": 4}, id_from="request"), man("gpt-6-sol"))
    assert ok is False and "gpt-6.1-sol x4" in why


def test_m01_requested_with_a_declared_base_model_mismatch_flags() -> None:
    e = env({}, source="requested", requested={"gpt-6.1-sol": 1}, base="claude-opus-5-5")
    ok, why = mi.m01_model(e, man("gpt-6.1-sol"))
    assert ok is False and "declared base model 'claude-opus-5-5'" in why


def test_m01_mixed_requested_ids_keep_both_notes() -> None:
    ok, why = mi.m01_model(env({"gpt-6.1-sol": 3, "gpt-6-sol": 1}, id_from="request"), man("gpt-6.1-sol"))
    assert ok is True and why == f"mixed: gpt-6.1-sol x3, gpt-6-sol x1; {mi.REQUESTED_NOTE}"


def test_m01_manifest_not_logged_flags() -> None:
    ok, why = mi.m01_model(env({"deepseek-flash": 10}), man("claude-opus-5-5"))
    assert ok is False and "'claude-opus-5-5'" in why and "deepseek-flash x10" in why
    # QA Q2-12: the next step is the check's `next` line (codes.NEXT), not a second copy in the detail
    assert "Next:" not in why and "--base-model" not in why


def test_m01_declared_base_model_not_logged_flags() -> None:
    ok, why = mi.m01_model(env({"claude-haiku-5-5": 3}, base="claude-opus-5-5"), man("claude-haiku-5-5"))
    assert ok is False and "declared base model 'claude-opus-5-5'" in why


def test_m01_declared_base_model_with_a_date_tag_passes() -> None:
    e = env({"claude-haiku-5-5": 3}, base="anthropic/claude-haiku-5-5-20261001")
    assert mi.m01_model(e, man("claude-haiku-5-5")) == (True, "")


def test_m01_declared_custom_name_without_base_model_passes() -> None:
    e = env({"claude-haiku-5-5": 3})
    e["declared"] = {"name": "Haiku with my scaffold", "link": "https://example.org/x"}
    assert mi.m01_model(e, man("claude-haiku-5-5")) == (True, "")


def test_m01_mixed_with_the_manifest_model_passes_with_the_list() -> None:
    ok, why = mi.m01_model(env({"claude-haiku-5-5": 30, "claude-sonnet-5-5": 2}), man("claude-haiku-5-5"))
    assert ok is True and why == "mixed: claude-haiku-5-5 x30, claude-sonnet-5-5 x2"


def test_m01_mixed_without_the_manifest_model_flags() -> None:
    ok, _ = mi.m01_model(env({"a-model": 3, "b-model": 1}), man("claude-haiku-5-5"))
    assert ok is False


def test_m01_other_bucket_is_not_a_model() -> None:
    assert mi.m01_model(env({mi.OTHER: 3}), man("claude-haiku-5-5"))[0] is None


@pytest.mark.parametrize(
    ("ids", "source", "requested"),
    [
        (None, "logged", None),
        ({}, "missing", None),
        ({}, "missing", {"claude-haiku-5-5": 3}),
        ({}, "requested", None),
        ({}, "requested", {}),
        ({}, "logged", None),
    ],
)
def test_m01_without_a_logged_id_is_not_run(
    ids: dict[str, int] | None, source: str, requested: dict[str, int] | None
) -> None:
    """No log at all ('unlogged' on the site) stays null: review."""
    ok, why = mi.m01_model(env(ids, source, requested=requested), man("claude-haiku-5-5"))
    assert ok is None and "review" in why


# ------------------------------------------------------------------------------------- M01 inside the validator


def packed(
    tmp_path: Path, log_model: str | None, base: str | None = None, api: str | None = None, served: str | None = None
) -> tuple[Path, Any]:
    """A ticketed suite's bundle from the committed DeepSeek fixture run (manifest slug deepseek-flash, its events'
    init too), its client log (pi-sessions) naming `log_model` as asked for (None: no log) and `served` as the id
    the API returned (pi's responseModel), packed with the real extract."""
    from test_submission_tickets import run_with_ticket  # pyright: ignore[reportMissingImports]
    from test_submission_validate import release_for  # pyright: ignore[reportMissingImports]

    from bg3bench.submission import pack

    d = run_with_ticket(tmp_path)
    if log_model is not None:
        rows = [json.loads(ln) for ln in session_file(FIX / "pi-deepseek").read_text().splitlines()]
        for r in rows:
            if r["type"] == "message":
                r["message"]["model"] = log_model
                if api is not None:
                    r["message"]["api"] = api
                if served is not None:
                    r["message"]["responseModel"] = served
        write_jsonl(d / "pi-sessions" / "s.jsonl", rows)
    out = tmp_path / "out"
    p = pack.pack(d, out, attempt=pack.Attempt(1), ticket_required=True)
    if base is not None:
        p = pack.add_declared(out, {"name": "my agent", "base_model": base})
    return p.bundle_dir, release_for(d)


def m01_of(
    tmp_path: Path,
    log_model: str | None,
    base: str | None = None,
    tickets: bool = True,
    api: str | None = None,
    served: str | None = None,
    code: str = "M01",
    edit: dict[str, Any] | None = None,
) -> Any:
    """Validate the packed() bundle; `edit` replaces model_identity keys in bundle.json first (a submitter's edit)."""
    import dataclasses

    from bg3bench.submission import bundle, validate

    bdir, release = packed(tmp_path, log_model, base, api, served)
    if edit is not None:
        env = json.loads((bdir / bundle.ENVELOPE).read_bytes())
        env["model_identity"] |= edit
        (bdir / bundle.ENVELOPE).write_bytes(bundle.canonical_bytes(env))
    if tickets:
        release = dataclasses.replace(release, tickets={"version": 1})
    v = validate.validate(bdir, release, where="panel", submission=False)
    return v, next((r for r in v.checks if r.code == code), None)


def test_validator_m01_passes_the_logged_manifest_model(tmp_path: Path) -> None:
    _, r = m01_of(tmp_path, "deepseek-flash")
    assert r is not None and (r.ok, r.detail) == (True, "")


def test_validator_m01_flags_a_log_of_another_model_and_keeps_the_bundle(tmp_path: Path) -> None:
    """The API answered with another model than the one asked for (and the manifest names): flagged, kept."""
    v, r = m01_of(tmp_path, "deepseek-flash", served="deepseek-pro")
    assert r is not None and r.ok is False and "deepseek-pro x3" in r.detail
    assert v.accepted and v.flags == ["model_mismatch"]


def test_validator_m01_flags_a_declared_base_model_the_log_does_not_show(tmp_path: Path) -> None:
    v, r = m01_of(tmp_path, "deepseek-flash", base="claude-opus-5-5")
    assert r is not None and r.ok is False and "declared base model" in r.detail
    assert v.flags == ["model_mismatch"]


def test_validator_m01_passes_a_request_only_log_marked_requested(tmp_path: Path) -> None:
    v, r = m01_of(tmp_path, "deepseek-flash", api="openai-codex-responses")
    assert r is not None and (r.ok, r.detail) == (True, mi.REQUESTED_NOTE)
    assert v.accepted and "model_mismatch" not in v.flags


def test_validator_m01_without_a_log_is_not_run(tmp_path: Path) -> None:
    _, r = m01_of(tmp_path, None)
    assert r is not None and r.ok is None


def test_validator_runs_no_m01_for_a_release_without_tickets(tmp_path: Path) -> None:
    _, r = m01_of(tmp_path, "deepseek-pro", tickets=False)
    assert r is None


def test_copy_is_the_sites_two_sentences() -> None:
    """The site's src/models/copy.ts MODEL_FIELD_COPY is the same text. It says the block is the client log as the
    submitter's tool packed it: the site never sees the raw log (test_no_bundle_file_but_bundle_json_names_the_model)."""
    assert mi.COPY.startswith(
        "A model marked \"logged\" is named in the run's client log as the submitter's tool packed it"
    )
    assert "we do not see the raw log" in mi.COPY and "reported it" in mi.COPY
    assert mi.COPY.endswith("can name one model and serve another.") and len(mi.COPY.split(". ")) == 2


def test_no_bundle_file_but_bundle_json_names_the_model(tmp_path: Path) -> None:
    """The per-response model ids reach the bundle only through bundle.json's model_identity (submitter-editable):
    no shipped file, ticket-hashed or not, carries them, so the validator can't recompute the block and COPY says
    so (DECISIONS.md 2026-12-03 21:28 point 6). If a shipped file starts carrying them, recompute M01 from it."""
    sentinel = "zz-sentinel-model-9"
    bdir, _ = packed(tmp_path, sentinel)
    env_json = json.loads((bdir / "bundle.json").read_text())
    assert env_json["model_identity"]["model_ids"] == {sentinel: 3}
    carriers = [
        p.name for p in sorted(bdir.iterdir()) if p.name != "bundle.json" and sentinel.encode() in p.read_bytes()
    ]
    assert carriers == []


# ------------------------------------------------------------------------- M02: the block against the events' init


def ev(*models: str | None, usage: int = 1) -> list[dict[str, Any]]:
    """One process's events: an init per model given (None: no init row), then `usage` usage rows."""
    rows: list[dict[str, Any]] = [{"kind": "session_start", "detail": {}}]
    rows += [{"kind": "init", "model": m} for m in models if m is not None]
    return rows + [{"kind": "usage", "message_id": f"m{i}"} for i in range(usage)]


def test_m02_requested_equal_to_the_events_init_passes() -> None:
    e = env({"claude-haiku-5-5": 3}, requested={"claude-haiku-5-5": 3})
    assert mi.m02_requested(e, {"S001.events.jsonl": ev("claude-haiku-5-5")}) == (True, "")


def test_m02_compares_families_like_m01() -> None:
    e = env({"x": 1}, requested={"anthropic/claude-opus-5.5": 4})
    assert mi.m02_requested(e, {"S001.events.jsonl": ev("claude-opus-5.5")}) == (True, "")


def test_m02_requested_naming_another_model_than_the_events_rejects() -> None:
    e = env({"claude-opus-5-5": 3}, requested={"claude-opus-5-5": 3})
    ok, why = mi.m02_requested(e, {"S001.events.jsonl": ev("claude-haiku-5-5")})
    assert ok is False and "claude-opus-5-5" in why and "claude-haiku-5-5" in why and "Next:" in why


def test_m02_a_process_whose_init_the_block_leaves_out_rejects() -> None:
    e = env({"claude-haiku-5-5": 3}, requested={"claude-haiku-5-5": 3})
    evs = {"S001.events.jsonl": ev("claude-haiku-5-5"), "S001-c2.events.jsonl": ev("claude-sonnet-5-5")}
    ok, why = mi.m02_requested(e, evs)
    assert ok is False and "claude-sonnet-5-5" in why


def test_m02_an_emptied_requested_rejects() -> None:
    ok, _ = mi.m02_requested(env({"claude-haiku-5-5": 3}, requested={}), {"S001.events.jsonl": ev("claude-haiku-5-5")})
    assert ok is False


def test_m02_the_other_bucket_is_not_a_model() -> None:
    e = env({"claude-haiku-5-5": 3}, requested={"claude-haiku-5-5": 3, mi.OTHER: 1})
    assert mi.m02_requested(e, {"S001.events.jsonl": ev("claude-haiku-5-5")}) == (True, "")


@pytest.mark.parametrize(
    "block",
    [None, {"schema": 1, "client": "pi", "source": "missing", "model_ids": {}, "requested": {}, "mixed": False}],
)
def test_m02_without_a_model_log_has_nothing_to_compare(block: dict[str, Any] | None) -> None:
    """No block or no log: M01 already holds the run for review; M02 adds nothing."""
    e: dict[str, Any] = {} if block is None else {"model_identity": block}
    ok, why = mi.m02_requested(e, {"S001.events.jsonl": ev("claude-haiku-5-5")})
    assert ok is True and "nothing to compare" in why


def test_m02_events_without_an_init_model_have_nothing_to_compare() -> None:
    ok, why = mi.m02_requested(env({"claude-haiku-5-5": 3}), {"S001.events.jsonl": ev(None)})
    assert ok is True and "nothing to compare" in why


def test_validator_m02_passes_an_unedited_bundle(tmp_path: Path) -> None:
    v, r = m01_of(tmp_path, "deepseek-flash", code="M02")
    assert r is not None and (r.ok, r.detail) == (True, "") and v.accepted


def test_validator_m02_rejects_a_bundle_whose_requested_was_edited(tmp_path: Path) -> None:
    """The submitter rewrote the block to name another model: the ticket-hashed events' init contradicts it."""
    edit = {"model_ids": {"claude-opus-5-5": 3}, "requested": {"claude-opus-5-5": 3}}
    v, r = m01_of(tmp_path, "deepseek-flash", code="M02", edit=edit)
    assert r is not None and r.ok is False and "claude-opus-5-5" in r.detail and "deepseek-flash" in r.detail
    assert not v.accepted


def test_validator_runs_no_m02_for_a_release_without_tickets(tmp_path: Path) -> None:
    _, r = m01_of(tmp_path, "deepseek-flash", tickets=False, code="M02")
    assert r is None


def test_m02_holds_on_the_real_fixtures() -> None:
    """The committed client logs' requested ids are their manifest's model (the events' init names the slug, C04)."""
    for name in ("pi-haiku", "pi-deepseek", "pi-sol"):
        out = mi.extract(FIX / name)
        slug = json.loads((FIX / name / "manifest.json").read_text())["model"]["slug"]
        assert mi.m02_requested({"model_identity": out}, {"S001.events.jsonl": ev(slug)}) == (True, "")
