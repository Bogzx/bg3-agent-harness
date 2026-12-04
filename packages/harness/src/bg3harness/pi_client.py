"""PiClient: any model behind an OpenAI-compatible endpoint plays through pi 1.3.0 (tools/pi) and its bg3.ts
extension, behind the runner's Client interface (clients.py). research/arch/pi-client.md §3.4 is the design and
tools/pi/conformance/ the offline evidence; runner/fixtures/pi/*.jsonl are streams captured from those runs.

What a run gets: a profile (bg3harness/profiles.py) for the endpoint, model and effort; a system text file (D2 in
docs/OVERHAUL-PLAN.md: for now the server's instructions + rules, dumped by write_system_text) that bg3.ts sends
verbatim, so the server's own rules copy is off (BG3AI_SERVE_RULES=0); the bg3 tools as sequential
mcp__bg3__* tools and nothing else. Per session, write_config puts settings.json, models.json and bg3.json in
<session_dir>/<tag>.pi (pi's agent dir), so ~/.pi is never read; the conversations stay in
<session_dir>/pi-sessions (a resume's process finds its first one's); the API key stays in the env var the
profile names.

The parser's guards (pi's exit code is no signal: it is 0 after a final API error and after a context overflow):
- the result is an error when the last assistant message stopped on an error; api_error only for the API's
  transient or account failures, never for a context overflow (a runner that retries an overflow loops forever);
- an overflow-recovery loop (pi #11161: compaction is off, so it should never start) is cut: after
  MAX_RECOVERY compaction or overflow rounds the parser emits an error result, and the runner stops the process;
- cost_usd sums each response's billed cost (OpenRouter's usage.cost, from bg3.ts's bg3.billing entries) when the
  endpoint reports it; for DeepSeek's own API, DeepSeek's usage fields x its price sheet (deepseek_bill.py: the
  profile's prices at peak, half off-peak); else pi's estimate of that response from the profile's prices (a
  response OpenRouter bills without a cost, e.g. an aborted one, still counts);
- the init event's mcp status compares the tools the model got with the tools the server listed (bg3.tools).

    python3 -m unittest runner/test_pi_client.py
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from bg3ai import hostos

from . import clients, deepseek_bill
from .profiles import Profile, ProfileError, models_json, tool_env

Json = dict[str, Any]
PI_DIR = clients.REPO / "tools" / "pi"
PI_PACKAGE = "@earendil-works/pi-coding-agent"  # tools/pi/package.json's pinned pi
EXTENSION = PI_DIR / "bg3.ts"
PI_EFFORTS = {e: e for e in ("low", "medium", "high", "xhigh", "max")}  # --thinking; pi clamps per model
# compaction off: no summary replaces the history (it also stops the compact-and-retry on overflow); cache warming
# off: it sends extra billed requests; no built-in tools; pi's own retries for transient API errors.
PI_SETTINGS: Json = {
    "compaction": {"enabled": False},
    "cacheWarming": "off",
    "enableInstallTelemetry": False,
    "retry": {"enabled": True, "maxRetries": 3},
    "defaultTools": [],
    "quietStartup": True,
}
MAX_RECOVERY = 3
# pi-ai's isContextOverflow wording (OpenAI, OpenRouter, Anthropic, DeepSeek)
OVERFLOW_RE = re.compile(
    r"context.?length|maximum context|context window|prompt is too long|too many tokens|"
    r"exceeds the model's|reduce the length",
    re.IGNORECASE,
)
# What a match forfeits on (arena rule A6, context_full) is its own list, since a wrong forfeit is a valid loss and a
# miss is only a rerun: OVERFLOW_RE less "exceeds the model's" (a 400 on max_tokens says it too) and "too many tokens"
# (throttles say it: Bedrock's, a 429's), plus Anthropic's "input length and max_tokens exceed context limit"
FULL_CONTEXT_RE = re.compile(
    r"context.?length|maximum context|context window|prompt is too long|reduce the length|exceeds? context limit",
    re.IGNORECASE,
)
THROTTLE_RE = re.compile(r"rate.?limit|too many requests|throttl", re.IGNORECASE)
EXTENSION_FAILED_RE = re.compile(r"Failed to load extension .*bg3\.ts", re.DOTALL)


def context_full(error: str) -> bool:
    """An API error's text says the conversation no longer fits the model's context (the arena's check)."""
    return bool(FULL_CONTEXT_RE.search(error)) and not THROTTLE_RE.search(error)


def _obj(v: object) -> Json:
    """v when it is a JSON object, else {} (pi's lines are parsed, not trusted)."""
    return cast(Json, v) if isinstance(v, dict) else {}


def write_system_text(path: Path, repo: Path = clients.REPO) -> Path:
    """The system text pi gets (D2): the bg3 server's instructions with the rules, dumped offline in the bridge's
    env by tools/pi/dump_server.py."""
    subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(repo / "bridge"),
            "python",
            str(repo / "tools/pi/dump_server.py"),
            "--system",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=300,
    )
    return path


def exit_problem(returncode: int | None, stderr: str) -> str | None:
    """Why a pi process that ended before any stream event had no game tools (bg3.ts failed to reach the
    server: pi prints the error and exits 1 with nothing on stdout), for the runner's mcp_failed; else None."""
    if returncode and EXTENSION_FAILED_RE.search(stderr or ""):
        line = next((x for x in stderr.splitlines() if "Failed to load extension" in x), "")
        return f"the bg3 MCP server is unreachable: {line.strip()[:300]}"
    return None


class PiParser:
    """pi --mode json lines -> Events (one parser per process)."""

    def __init__(self, model: str | None = None, deepseek_prices: dict[str, float] | None = None):
        self.model = model
        self.deepseek_prices = deepseek_prices  # the profile's USD rates when DeepSeek's API serves it
        self.session: str | None = None
        self.server_tools: int | None = None  # bg3.tools: what the server listed
        self.model_tools: int | None = None  # the system message's toolsAdded: what the model got (None: no
        # system message, a resumed session keeps the declared tools)
        self.init_sent = False
        self.turns = 0
        self.tokens: dict[str, int] = dict.fromkeys(clients.TOKEN_KEYS, 0)
        # bg3.ts appends a response's bg3.billing entry before pi ends its assistant message: a message with a
        # bill since the previous one costs the bill, one without costs pi's estimate from the profile's prices
        self.cost = 0.0
        self.unsettled_bill: float | None = None  # billed since the last assistant message
        self.providers: list[str] = []  # served providers, as the endpoint named them
        self.generations: list[str] = []  # response ids (OpenRouter: /api/v1/generation?id=)
        self.efforts: list[str] = []  # the thinking levels pi sent (its message thinkingLevel: after its clamp)
        self.malformed = 0  # tool calls whose arguments pi could not parse
        self.recovery = 0  # compaction or overflow rounds
        self.last_stop: str | None = None
        self.last_error = ""
        self.first_ts: float | None = None
        self.last_ts: float | None = None
        self.done = False

    def mcp_status(self) -> str:
        if self.server_tools is None:
            return "bg3:failed"
        if not self.server_tools or self.model_tools not in (None, self.server_tools):
            return f"bg3:tools {self.model_tools or 0}/{self.server_tools}"
        return "bg3:connected"

    def _init(self) -> list[clients.Event]:
        if self.init_sent:
            return []
        self.init_sent = True
        n = self.model_tools if self.model_tools is not None else self.server_tools
        return [clients.Event("init", session_id=self.session, model=self.model, tools=n or 0, mcp=[self.mcp_status()])]

    def _stamp(self, msg: Json) -> None:
        ts = msg.get("timestamp")
        if isinstance(ts, (int, float)):
            self.first_ts = ts if self.first_ts is None else min(self.first_ts, ts)
            self.last_ts = ts if self.last_ts is None else max(self.last_ts, ts)

    def _served(self) -> dict[str, list[str]] | None:
        """What the endpoint served so far, each value once in first-seen order (usage and result events)."""
        served = {"effort": list(dict.fromkeys(self.efforts)), "providers": list(dict.fromkeys(self.providers))}
        return served if any(served.values()) else None

    def _cost(self) -> float:
        return round(self.cost + (self.unsettled_bill or 0.0), 6)

    def _result(self, subtype: str, text: str, api_error: bool) -> clients.Event:
        self.done = True
        duration = None if self.first_ts is None or self.last_ts is None else float(self.last_ts - self.first_ts)
        return clients.Event(
            "result",
            subtype=subtype,
            text=text,
            session_id=self.session,
            is_error=subtype != "success",
            api_error=api_error,
            turns=self.turns,
            duration_ms=duration,
            cost_usd=self._cost(),
            tokens=dict(self.tokens),
            model=self.model,
            served=self._served(),
        )

    def _recover(self, what: str) -> list[clients.Event]:
        self.recovery += 1
        if self.recovery <= MAX_RECOVERY or self.done:
            return []
        return [
            self._result(
                "error_overflow_loop",
                f"pi started {what} {self.recovery} times (pi #11161): stop the process",
                api_error=False,
            )
        ]

    def _assistant(self, msg: Json) -> list[clients.Event]:
        out = self._init()
        self._stamp(msg)
        self.turns += 1
        self.model = msg.get("model") or self.model
        if msg.get("thinkingLevel"):
            self.efforts.append(str(msg["thinkingLevel"]))
        sid = self.session
        # H8: pi runs none of the tool calls of a message that ended "error" (a failed stream: pi retries and asks the
        # model again) or "aborted" (pi-agent-core's agent loop ends the turn before executeToolCalls), so they are
        # not logged (they would stay open, with no tool_result)
        failed = msg.get("stopReason") in ("error", "aborted")
        for c in map(_obj, msg.get("content") or ()):
            if c.get("type") == "text" and str(c.get("text") or "").strip():
                out.append(clients.Event("text", text=c["text"].strip(), session_id=sid))
            elif c.get("type") == "toolCall" and not failed:
                args = _obj(c.get("arguments"))
                if c.get("argumentsError"):
                    self.malformed += 1
                    args = {"_malformed": str(c["argumentsError"])}
                out.append(
                    clients.Event(
                        "tool_call",
                        tool=clients.bare_tool(c.get("name") or "?"),
                        args=args,
                        call_id=c.get("id") or "",
                        session_id=sid,
                    )
                )
        u = _obj(msg.get("usage"))
        toks = clients.tokens(u.get("input"), u.get("output"), u.get("cacheRead"), u.get("cacheWrite"))
        self.tokens = {k: self.tokens[k] + toks[k] for k in clients.TOKEN_KEYS}
        bill, self.unsettled_bill = self.unsettled_bill, None
        self.cost += bill if bill is not None else float(_obj(u.get("cost")).get("total") or 0)
        out.append(
            clients.Event(
                "usage",
                session_id=sid,
                message_id=msg.get("responseId"),
                tokens=toks,
                cost_usd=self._cost(),
                served=self._served(),
            )
        )  # the process's running cost (spend caps act on it) and what it was served (a capped process keeps it)
        self.last_stop = msg.get("stopReason")
        if self.last_stop == "error":
            self.last_error = str(msg.get("errorMessage") or "")
            overflow = bool(OVERFLOW_RE.search(self.last_error))
            out.append(
                clients.Event(
                    "error",
                    text=self.last_error,
                    session_id=sid,
                    api_error=not overflow and bool(clients.API_ERROR_RE.search(self.last_error)),
                )
            )
            if overflow:
                out += self._recover("overflow recovery")
        return out

    def parse(self, line: str) -> list[clients.Event]:
        try:
            raw: object = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            return []
        if not isinstance(raw, dict):
            return []
        ev = cast(Json, raw)
        t = ev.get("type")
        if t == "session":
            self.session = ev.get("id")
            return []
        if t == "entry_appended":
            entry = _obj(ev.get("entry"))
            data = _obj(entry.get("data"))
            if entry.get("customType") == "bg3.tools":
                self.server_tools = int(data.get("n") or 0)
            elif entry.get("customType") == "bg3.billing":
                usage = _obj(data.get("usage"))
                cost = usage.get("cost")
                if not isinstance(cost, (int, float)) or isinstance(cost, bool):
                    cost = None
                    if self.deepseek_prices is not None:
                        when = deepseek_bill.parse_ts(entry.get("timestamp"))
                        cost = deepseek_bill.cost(usage, self.deepseek_prices, when)
                if cost is not None:
                    self.unsettled_bill = (self.unsettled_bill or 0.0) + float(cost)
                if data.get("provider"):
                    self.providers.append(str(data["provider"]))
                if data.get("id"):
                    self.generations.append(str(data["id"]))
            return []
        if t == "message_end":
            msg = _obj(ev.get("message"))
            if msg.get("role") == "system":
                self.model_tools = len(msg.get("toolsAdded") or [])
                return self._init() if self.server_tools is not None else []
            if msg.get("role") == "user":
                self._stamp(msg)
                # A resumed process has no system message: init comes at the prompt, the model thinks from then (the
                # arena's ModelClock starts at init: at the first response it was charged 0, REVIEW-18i)
                return self._init() if self.server_tools is not None else []
            if msg.get("role") == "assistant":
                return self._assistant(msg)
            return []
        if t == "tool_execution_end" and not ev.get("parentToolCallId"):
            res = _obj(ev.get("result"))
            return [
                clients.Event(
                    "tool_result",
                    tool=clients.bare_tool(ev.get("toolName") or "?"),
                    text=clients.json_text(res.get("content")),
                    call_id=ev.get("toolCallId") or "",
                    is_error=bool(ev.get("isError")),
                    duration_ms=ev.get("durationMs"),
                    session_id=self.session,
                )
            ]
        if t == "compaction_start":
            return [clients.Event("compact", session_id=self.session), *self._recover("compaction")]
        if t == "auto_retry_start":
            return [
                clients.Event(
                    "error",
                    text=f"retry {ev.get('attempt')}/{ev.get('maxAttempts')}: {ev.get('errorMessage') or ''}",
                    session_id=self.session,
                )
            ]
        if t == "agent_settled":
            if self.done:
                return []
            out = self._init()
            if ev.get("aborted"):
                return [*out, self._result("aborted", "", api_error=False)]
            if self.last_stop == "error":
                overflow = bool(OVERFLOW_RE.search(self.last_error))
                return [
                    *out,
                    self._result(
                        "error_context_overflow" if overflow else "error_during_execution",
                        self.last_error,
                        api_error=not overflow and bool(clients.API_ERROR_RE.search(self.last_error)),
                    ),
                ]
            return [*out, self._result("success", "", api_error=False)]
        return []


def pi_program(env: Mapping[str, str], *, pi_dir: Path | None = None) -> list[str]:
    """The argv that starts the pinned pi in pi_dir (default tools/pi), before pi's own arguments. POSIX: npm's
    node_modules/.bin/pi. Windows (QA Q7-17): node and the package's own bin script (its package.json "bin"), since
    .bin/pi is npm's /bin/sh shim (WinError 193) and pi.cmd would run through cmd.exe, which cuts a multi-line prompt
    at its first line break (agent_side.client_argv); the caller's client_argv finds node on env's PATH (env, the
    process's environment, doesn't change the argv itself). Without the
    package the POSIX path, so a missing install fails where every start error does: at the spawn, as an OSError."""
    pi_dir = pi_dir or PI_DIR
    fallback = [str(pi_dir / "node_modules" / ".bin" / "pi")]
    if not hostos.WINDOWS:
        return fallback
    pkg = pi_dir / "node_modules" / PI_PACKAGE
    try:
        bin_field = json.loads((pkg / "package.json").read_text(encoding="utf-8"))["bin"]
        script = bin_field if isinstance(bin_field, str) else bin_field["pi"]
    except (OSError, ValueError, KeyError, TypeError):
        return fallback
    return ["node", str(pkg / script)]


class PiClient:
    """`pi --mode json` with bg3.ts as its only extension (research/arch/pi-client.md §3.4)."""

    name = "pi"
    supports_resume = True  # --session-id opens the session file in the agent dir's sessions/ again
    assigns_session = True  # the runner picks the id; pi also sends it as OpenRouter's sticky-routing key
    no_tools = (
        "-ne (no built-in or discovered extensions: no read/bash/edit/write, MCP, codemode, tool_search) + "
        "-e bg3.ts + --tools 'mcp__bg3__*' + -nc/-ns/-np/-na (no context files, skills, prompts, project "
        "config): only bg3.ts's tools exist"
    )

    def __init__(
        self,
        profile: Profile,
        system_file: Path | str,
        server: Json | None = None,
        cwd: Path = clients.PLAY_DIR,
        binary: Path | str | None = None,
        settings: Json | None = None,
        extension: Path | str | None = None,
    ):
        if profile.client != "pi":
            raise ProfileError(f"{profile.source}: PiClient needs a pi profile (client = {profile.client!r})")
        self.p, self.system_file = profile, Path(system_file)
        self.server = server if server is not None else clients.bg3_server()
        self.cwd, self.settings = cwd, settings if settings is not None else PI_SETTINGS
        self.binary = Path(binary) if binary else None  # given: the container's pi; else pi_program's
        self.extension = Path(extension) if extension else EXTENSION  # the container sandbox: the image's copy
        self.parser = self.new_parser()

    def new_parser(self) -> PiParser:
        p = self.p
        deepseek = p.endpoint is not None and deepseek_bill.is_deepseek(p.endpoint.base_url)
        cost = p.model_info.cost if p.model_info is not None else {}
        rates = deepseek and all(k in cost for k in deepseek_bill.RATES)  # else pi's estimate (or the bill)
        return PiParser(p.model, dict(cost) if rates else None)

    def agent_dir(self, req: clients.Request) -> Path:
        return Path(req.session_dir) / f"{req.tag or 'session'}.pi"

    def sessions_dir(self, req: clients.Request) -> Path:
        """pi's session files, shared by every process of the session dir: a resume (S001-c1, S001-r1) has its
        own agent dir but must find the conversation its first process wrote (the ids are unique)."""
        return Path(req.session_dir) / "pi-sessions"

    def bg3_config(self, req: clients.Request) -> Json:
        s = self.server
        if clients.is_http(s):  # the container sandbox: the host runs the server with the session env
            server = {"url": s["url"]}
        else:
            env: Json = {
                **_obj(s.get("env")),
                "BG3AI_SERVE_RULES": "0",  # the system text carries the rules (D2)
                **{k: str(req.env[k]) for k in clients.session_env_names(req.env)},
            }
            env = tool_env(self.p, env)  # no screenshots for a model without image input
            server = {"command": s["command"], "args": list(s.get("args") or []), "cwd": str(self.cwd), "env": env}
        server["timeout"] = (s.get("timeout") or 110_000) / 1000  # bg3.ts takes seconds
        return {"server": server, "systemPromptFile": str(self.system_file)}

    def write_config(self, req: clients.Request) -> list[Path]:
        d = self.agent_dir(req)
        d.mkdir(parents=True, exist_ok=True)
        files = {"settings.json": self.settings, "models.json": models_json(self.p), "bg3.json": self.bg3_config(req)}
        for name, obj in files.items():
            (d / name).write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")
        return [d / n for n in files]

    def env(self, req: clients.Request) -> dict[str, str]:
        d = self.agent_dir(req)
        return {"PI_CODING_AGENT_DIR": str(d), "BG3_PI_CONFIG": str(d / "bg3.json"), "PI_OFFLINE": "1"}

    def command(self, req: clients.Request) -> list[str]:
        if not req.session:
            raise ValueError("pi needs the session id up front (--session-id)")
        if req.model and req.model != self.p.model:
            raise ValueError(f"the request's model {req.model!r} is not the profile's {self.p.model!r}")
        self.parser = self.new_parser()
        cmd = [
            *([str(self.binary)] if self.binary else pi_program(req.env)),
            "--mode",
            "json",
            "-ne",
            "-na",
            "-nc",
            "-ns",
            "-np",
            "--offline",
            "-e",
            str(self.extension),
            "--tools",
            "mcp__bg3__*",
            "--session-dir",
            str(self.sessions_dir(req)),
            "--session-id",
            req.session,
            "--model",
            self.p.pi_model,
        ]
        effort = req.effort or self.p.effort
        if effort:
            cmd += ["--thinking", PI_EFFORTS[effort]]
        return [*cmd, req.prompt]

    def parse(self, line: str) -> list[clients.Event]:
        return self.parser.parse(line)
