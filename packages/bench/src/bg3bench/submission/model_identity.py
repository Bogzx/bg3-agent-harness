# pyright: basic
"""Which model played a run, read from the client's own log, not typed by the submitter (CONTRACT.md revision 3).

extract(run_dir) reads the run dir before it is packed (the client's session files never go into a bundle) and
returns what pack writes to bundle.json `model_identity`:

    {"schema": 1, "client": "pi", "client_version": "1.3.0", "source": "logged", "id_from": "response",
     "model_ids": {"claude-haiku-5-5": 335}, "requested": {"claude-haiku-5-5": 335}, "responses": 335,
     "mixed": false, "provider": "anthropic", "providers": {"anthropic": 335}, "api": "anthropic-messages",
     "api_host": "api.anthropic.com", "params": {"effort": ["medium"]}}

- `model_ids`: per response, the model id the client recorded for it. `id_from` says what that id is:
  "response" when the client records the id the provider's API returned (Claude Code's stream-json; pi's
  anthropic-messages and openai-completions adapters, which add `responseModel` when the API names another model),
  "request" when it only records the id it asked for (pi's other adapters, e.g. openai-codex-responses).
- `requested`: the id the client asked for, per response (pi: `model`; Claude Code: its init's model).
- `source`: "logged" (per-response ids found), "requested" (the client logs no per-response model, only the one it
  was started with: Codex CLI's --json stream), "missing" (no client log in the run dir).
- `mixed`: more than one id in `model_ids` (a fallback or a router): shown as "mixed" with the list, not rejected.

extract_side(match_dir, side) is the same block for one side of a community arena match (a pi side: its raw streams
A.jsonl, A-r1.jsonl, ... and its A*.pi/models.json), which arena_pack writes to bundle.json `model_identity` {A, B}
and arena_validate's R14/R15 hold to the side's player as M01/M02 do.

m01_model(envelope, manifest) is the validator's M01: it flags a bundle whose manifest model or declared base model
is not the logged one. The model id `family` drops what names the same model differently: a provider prefix
("anthropic/"), a date or version tag ("-20251001", "@2025-10-01", ":free") and case.

What this proves and what it doesn't: COPY (the site has the same text in src/models/copy.ts). The block is
written on the submitter's machine and no bundle file carries the per-response ids (the raw client streams and
session files stay out; the events logs name only the model a process started with), so the validator can't
recompute it: M01 holds it to the manifest and the declared base model. m02_requested is the validator's M02: the
block's `requested` ids are the models the events logs' init rows name (ticket-hashed files; C04 holds those to the
manifest), so a block edited to name another model than the client asked for is rejected.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

Json = dict[str, Any]
Outcome = tuple[bool | None, str]

SCHEMA = 1
MAX_IDS = 32  # distinct ids kept per map (a router could name many); the rest are counted under OTHER
OTHER = "(other)"
SOURCES = ("logged", "requested", "missing")
# pi adapters that record the id the API returned (responseModel when it differs from the requested one), pi 1.3.0
PI_RESPONSE_APIS = frozenset({"anthropic-messages", "openai-completions"})
# a client's raw stream: S001.jsonl, S001-c2.jsonl, S012-fix.jsonl; not the runner's .events/.turns/... files
RAW_STREAM = re.compile(r"S\d{3,}(?:-[A-Za-z0-9]+)*\.jsonl")
# an arena side's raw stream: A.jsonl, then A-r1.jsonl, ... for its resumed processes (bg3harness.arena.agents)
ARENA_STREAM = re.compile(r"([AB])(?:-r\d+)?\.jsonl")
SYNTHETIC = "<synthetic>"  # Claude Code's id for a message it wrote itself (an API error), not a model's

# M01's detail on a pass whose log names only the model the client asked for (the site shows the mark 'requested')
REQUESTED_NOTE = "requested: the log names the model the client asked for; the client records no returned id"
COPY = (
    "A model marked \"logged\" is named in the run's client log as the submitter's tool packed it (the client recorded "
    "that model id for every response, as the provider's API reported it); we do not see the raw log. No log can prove "
    "which weights actually answered: a provider, a proxy or an edited log can name one model and serve another."
)

# bundle.json `model_identity` and `declared` (bundle.v1.schema.json properties; bench-submit adds them)
BUNDLE_SCHEMA_PROPERTIES: Json = {
    "model_identity": {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema", "client", "source", "model_ids", "mixed"],
        "properties": {
            "schema": {"const": SCHEMA},
            "client": {"type": "string", "maxLength": 64},
            "client_version": {"type": ["string", "null"], "maxLength": 64},
            "source": {"enum": list(SOURCES)},
            "id_from": {"enum": ["response", "request", None]},
            "model_ids": {"$ref": "#/$defs/id_counts"},
            "requested": {"$ref": "#/$defs/id_counts"},
            "responses": {"type": "integer", "minimum": 0},
            "mixed": {"type": "boolean"},
            "provider": {"type": ["string", "null"], "maxLength": 128},
            "providers": {"$ref": "#/$defs/id_counts"},
            "api": {"type": ["string", "null"], "maxLength": 128},
            "api_host": {"type": ["string", "null"], "maxLength": 253},
            "params": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "effort": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 32}}
                },
            },
        },
    },
    "declared": {
        "type": "object",
        "additionalProperties": False,
        "description": "bg3bench submit --model-name/--base-model/--model-link: shown as 'declared by submitter'",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 120},
            "base_model": {"type": "string", "minLength": 1, "maxLength": 120},
            "link": {"type": "string", "maxLength": 500, "pattern": "^https://"},
        },
    },
}
BUNDLE_SCHEMA_DEFS: Json = {
    "id_counts": {
        "type": "object",
        "maxProperties": MAX_IDS + 1,
        "propertyNames": {"maxLength": 200},
        "additionalProperties": {"type": "integer", "minimum": 0},
    }
}


# ------------------------------------------------------------------------------------------------------- extract


def extract(run_dir: str | Path) -> Json:
    """The model identity of the run in run_dir, from its client's log (module docstring)."""
    d = Path(run_dir)
    client, version = _client(d)
    if client == "pi":
        out = _pi(d)
    elif client == "claude":
        out = _claude(d)
    else:
        out = _requested_only(d)
    return {"schema": SCHEMA, "client": client, "client_version": version, **out}


def _client(d: Path) -> tuple[str, str | None]:
    """The client named in manifest.json (the harness writes it), else what the run dir's files show."""
    try:
        man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        c = man.get("client") or {}
        if isinstance(c, dict) and isinstance(c.get("name"), str):
            v = c.get("version")
            return str(c["name"]), v if isinstance(v, str) else None
    except (OSError, ValueError, AttributeError):
        pass
    return ("pi" if (d / "pi-sessions").is_dir() else "unknown"), None


def _rows(path: Path, needle: str) -> Iterator[Json]:
    """The JSON objects of a JSONL file whose line contains `needle` (a cheap prefilter); bad lines skipped."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if needle not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def _raw_streams(d: Path) -> list[Path]:
    return sorted(p for p in d.iterdir() if p.is_file() and RAW_STREAM.fullmatch(p.name))


def _capped(c: Counter[str]) -> dict[str, int]:
    top = c.most_common(MAX_IDS)
    out = dict(sorted(top))
    if rest := sum(c.values()) - sum(n for _, n in top):
        out[OTHER] = rest
    return out


def _result(
    ids: Counter[str],
    requested: Counter[str],
    providers: Counter[str],
    apis: Counter[str],
    efforts: set[str],
    id_from: str | None,
    hosts: Mapping[str, str],
    source_if_none: str = "missing",
) -> Json:
    provider = next(iter(providers)) if len(providers) == 1 else None
    return {
        "source": "logged" if ids else source_if_none,
        "id_from": id_from if ids else None,
        "model_ids": _capped(ids),
        "requested": _capped(requested),
        "responses": sum(ids.values()),
        "mixed": len(ids) > 1,
        "provider": provider,
        "providers": _capped(providers),
        "api": next(iter(apis)) if len(apis) == 1 else None,
        "api_host": hosts.get(provider) if provider else None,
        "params": {"effort": sorted(efforts)} if efforts else {},
    }


def extract_side(match_dir: str | Path, side: str) -> Json:
    """The model identity of a pi side of the arena match in match_dir, from that side's raw streams only."""
    d = Path(match_dir)
    streams = [p for p in sorted(d.iterdir()) if (m := ARENA_STREAM.fullmatch(p.name)) and m.group(1) == side]
    return {"schema": SCHEMA, "client": "pi", "client_version": None,
            **_pi(d, _stream_messages(streams), f"{side}*.pi/models.json")}  # fmt: skip


def _pi_hosts(d: Path, pattern: str = "S*.pi/models.json") -> dict[str, str]:
    """provider -> the API host of its baseUrl, from the per-session models.json the harness writes for pi."""
    hosts: dict[str, str] = {}
    for f in sorted(d.glob(pattern)):
        try:
            provs = json.loads(f.read_text(encoding="utf-8")).get("providers") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for name, p in provs.items() if isinstance(provs, dict) else ():
            url = p.get("baseUrl") if isinstance(p, dict) else None
            if isinstance(url, str) and (host := urlparse(url).hostname):
                hosts.setdefault(str(name), host)
    return hosts


def _pi_messages(d: Path) -> Iterator[Json]:
    """pi's assistant messages: from its session files (pi-sessions/*.jsonl), else from the raw streams'
    message_end events (the same messages: pi writes both)."""
    sessions = sorted((d / "pi-sessions").glob("*.jsonl"))
    if sessions:
        for f in sessions:
            for row in _rows(f, '"assistant"'):
                m = row.get("message")
                if row.get("type") == "message" and isinstance(m, dict) and m.get("role") == "assistant":
                    yield m
        return
    yield from _stream_messages(_raw_streams(d))


def _stream_messages(streams: list[Path]) -> Iterator[Json]:
    for f in streams:
        for row in _rows(f, '"message_end"'):
            m = row.get("message")
            if row.get("type") == "message_end" and isinstance(m, dict) and m.get("role") == "assistant":
                yield m


def _pi(d: Path, messages: Iterator[Json] | None = None, hosts: str = "S*.pi/models.json") -> Json:
    ids: Counter[str] = Counter()
    requested: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    apis: Counter[str] = Counter()
    efforts: set[str] = set()
    from_response = True
    for m in _pi_messages(d) if messages is None else messages:
        want = m.get("model")
        if not isinstance(want, str) or not want:
            continue
        got = m.get("responseModel")
        ids[got if isinstance(got, str) and got else want] += 1
        requested[want] += 1
        api = m.get("api")
        if isinstance(api, str):
            apis[api] += 1
        from_response &= api in PI_RESPONSE_APIS
        if isinstance(p := m.get("provider"), str):
            providers[p] += 1
        level = m.get("providerThinkingLevel") or m.get("thinkingLevel")
        if isinstance(level, str):
            efforts.add(level)
    return _result(
        ids, requested, providers, apis, efforts, "response" if from_response else "request", _pi_hosts(d, hosts)
    )


def _claude(d: Path) -> Json:
    """Claude Code's stream-json: every assistant line carries the API's message (its model and id; one line per
    content block, so a message is counted once by id); the system init names the model it was started with."""
    ids: Counter[str] = Counter()
    requested: Counter[str] = Counter()
    seen: set[str] = set()
    want: str | None = None
    for f in _raw_streams(d):
        for row in _rows(f, '"type":'):
            t = row.get("type")
            if t == "system" and row.get("subtype") == "init" and isinstance(row.get("model"), str):
                want = row["model"]
            elif t == "assistant" and isinstance(m := row.get("message"), dict):
                model, mid = m.get("model"), m.get("id")
                if not isinstance(model, str) or not model or model == SYNTHETIC:
                    continue
                key = f"{f.name}:{mid}" if isinstance(mid, str) else None
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                ids[model] += 1
                if want:
                    requested[want] += 1
    providers: Counter[str] = Counter({"anthropic": sum(ids.values())}) if ids else Counter()
    return _result(ids, requested, providers, Counter(), set(), "response", {})


def _requested_only(d: Path) -> Json:
    """A client whose stream names no model per response (Codex CLI's --json): only the model it was started with,
    from the events' init (the harness's parser fills it from the command line)."""
    requested: Counter[str] = Counter()
    for f in sorted(d.glob("S*.events.jsonl")):
        for row in _rows(f, '"init"'):
            if row.get("kind") == "init" and isinstance(m := row.get("model"), str) and m:
                requested[m] += 1
    return _result(Counter(), requested, Counter(), Counter(), set(), None, {}, "requested" if requested else "missing")


# ------------------------------------------------------------------------------------------------------------ M01

_PREFIX = re.compile(r"^.*/")
_TAG = re.compile(r"(?::[\w.-]+|@[\w.-]+|-\d{8}|-\d{4}-\d{2}-\d{2}|-latest)$")


def family(model_id: str) -> str:
    """The model a name means, without provider prefix, date/version tag and case: "anthropic/Claude-Haiku-5-5-20261001"
    and "claude-haiku-5-5" are one family."""
    s = _PREFIX.sub("", model_id.strip().lower())
    while (t := _TAG.sub("", s)) != s:
        s = t
    return s


def m01_model(envelope: Mapping[str, Any], manifest: Mapping[str, Any]) -> Outcome:
    """M01: the logged model ids agree with the manifest's model and with a declared base model. A log of only the
    requested id (pi over openai-codex, Codex CLI: no different returned id is recorded) is checked the same way and
    passes with REQUESTED_NOTE (the site's mark 'requested'; DECISIONS.md 2026-12-03 20:43). No log at all: None, the
    site sends the run to review. A mixed run whose ids include the manifest's: ok, with the list in the detail."""
    mi = envelope.get("model_identity")
    src = mi.get("source") if isinstance(mi, dict) else "absent"
    if not isinstance(mi, dict) or src not in ("logged", "requested"):
        return None, f"no model log in the bundle (model_identity {src}): review"
    only_requested = src == "requested" or mi.get("id_from") == "request"
    raw = mi.get("requested") if src == "requested" else mi.get("model_ids")
    ids: dict[str, int] = {k: v for k, v in (raw or {}).items() if k != OTHER}
    if not ids:
        return None, "model_identity lists no model id: review"
    logged = {family(k) for k in ids}
    shown = ", ".join(f"{k} x{n}" for k, n in sorted(ids.items(), key=lambda kv: -kv[1]))
    errs: list[str] = []
    slug = (manifest.get("model") or {}).get("slug")
    if not isinstance(slug, str) or family(slug) not in logged:
        errs.append(f"the manifest says {slug!r}, the log {shown}")
    declared = envelope.get("declared")
    base = declared.get("base_model") if isinstance(declared, dict) else None
    if isinstance(base, str) and base.strip() and family(base) not in logged:
        errs.append(f"declared base model {base!r}, the log {shown}")
    if errs:
        return False, "; ".join(errs)
    notes = [f"mixed: {shown}"] if len(ids) > 1 else []
    if only_requested:
        notes.append(REQUESTED_NOTE)
    return True, "; ".join(notes)


def m02_requested(envelope: Mapping[str, Any], events: Mapping[str, list[Json]]) -> Outcome:
    """M02: the block's `requested` ids are, by family, the models the events logs' init rows name: the same client
    process wrote both (pi: the model it was started with, on every message; Claude Code: its init; Codex CLI: extract
    reads the events' init itself). A difference means the block was edited after packing: reject. No block, no log
    (source missing) or no init model in the events: nothing to compare (M01 holds a run without a log)."""
    mi = envelope.get("model_identity")
    if not isinstance(mi, dict) or mi.get("source") not in ("logged", "requested"):
        return True, "nothing to compare: no model log in the bundle"
    inits = {e["model"] for evs in events.values() for e in evs if e.get("kind") == "init" and e.get("model")}
    if not inits:
        return True, "nothing to compare: no events log names a model"
    requested = {k for k in (mi.get("requested") or {}) if k != OTHER}
    if {family(k) for k in requested} == {family(str(m)) for m in inits}:
        return True, ""
    shown = ", ".join(sorted(requested)) or "no model"
    return False, (
        f"model_identity says the client asked for {shown}, the events logs' init names {', '.join(sorted(inits))}: "
        "bundle.json was edited. Next: submit the bundle bg3bench packed, unchanged."
    )
