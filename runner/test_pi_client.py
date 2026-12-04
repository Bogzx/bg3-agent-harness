#!/usr/bin/env python3
"""Unit tests for bg3harness/pi_client.py: PiParser on pi 1.3.0 streams captured from the conformance suite
(runner/fixtures/pi/*.jsonl, made with BG3AI_PI_CAPTURE; the runner log lines each gives are golden files,
<name>.log, regenerated with BG3AI_UPDATE_GOLDEN=1), the guards on synthetic lines, PiClient's config, env and
command, and the runner's tool-count check (check 22) through play.mcp_problem. Never runs pi.

    python3 -m unittest runner/test_pi_client.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)

os.environ.setdefault("BG3AI_RUNTIME", tempfile.mkdtemp(prefix="bg3ai-test-runtime-"))
from bg3harness import clients as cl
from bg3harness import pi_client as pc
from bg3harness import profiles as pr
from bg3harness.runner import env as renv

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pi"
STREAMS = ("sequential", "overflow", "malformed", "tool_error", "abort", "resume", "billing", "retries", "image")
PROFILE = pr.parse(
    {
        "client": "pi",
        "model": "vendor/model-1",
        "effort": "medium",
        "endpoint": {
            "provider": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key_env": "OPENROUTER_API_KEY",
        },
        "routing": {"only": ["vendor"]},
        "model_info": {
            "input": ["text", "image"],
            "reasoning": True,
            "context_window": 200000,
            "max_tokens": 16000,
            "cost": {"input": 1.0, "output": 4.0, "cache_read": 0.1},
        },
    }
)


def lines(name: str) -> list[str]:
    return (FIXTURES / f"{name}.jsonl").read_text().splitlines()


def parse(stream: list[str]) -> tuple[pc.PiParser, list[cl.Event]]:
    p = pc.PiParser("anthropic/stub-model")
    return p, [e for line in stream for e in p.parse(line)]


def result(events: list[cl.Event]) -> cl.Event:
    res = [e for e in events if e.kind == "result"]
    assert len(res) == 1, res
    return res[0]


def ev(t: str, **kw) -> str:
    return json.dumps({"type": t, **kw})


def assistant(stop="stop", error=None, cost=0.001, content=None) -> str:
    msg = {
        "role": "assistant",
        "content": content or [],
        "model": "m",
        "stopReason": stop,
        "timestamp": 1000,
        "usage": {"input": 10, "output": 5, "cacheRead": 20, "cacheWrite": 0, "cost": {"total": cost}},
    }
    if error:
        msg["errorMessage"] = error
    return ev("message_end", message=msg)


TOOLS = ev("entry_appended", entry={"customType": "bg3.tools", "data": {"n": 94}})
SYSTEM = ev("message_end", message={"role": "system", "toolsAdded": [{"name": f"t{i}"} for i in range(94)]})


class Streams(unittest.TestCase):
    def test_golden_log_lines(self):
        for name in STREAMS:
            got = "".join(line + "\n" for e in parse(lines(name))[1] for line in cl.format_event(e))
            golden = FIXTURES / f"{name}.log"
            if os.environ.get("BG3AI_UPDATE_GOLDEN"):
                golden.write_text(got)
            self.assertEqual(got, golden.read_text(), f"{golden.name}: regenerate with BG3AI_UPDATE_GOLDEN=1")

    def test_sequential(self):
        p, events = parse(lines("sequential"))
        init = events[0]
        self.assertEqual(
            (init.kind, init.session_id, init.tools, init.mcp), ("init", "conf-0001", 94, ["bg3:connected"])
        )
        self.assertEqual(
            [e.tool for e in events if e.kind == "tool_call"], ["press_key", "screenshot", "press_key", "wait"]
        )
        calls = [e.call_id for e in events if e.kind == "tool_call"]
        self.assertEqual([e.call_id for e in events if e.kind == "tool_result"], calls)
        res = result(events)
        self.assertEqual((res.subtype, res.is_error, res.api_error, res.turns), ("success", False, False, 2))
        # two responses of 1000 prompt tokens (800 cached) + 50 output: input excludes cache reads
        self.assertEqual(res.tokens, {"input": 400, "output": 100, "cache_read": 1600, "cache_write": 0})
        self.assertEqual(res.cost_usd, 0.025)  # billed (2 x 0.0125), not pi's catalog estimate
        self.assertEqual(p.generations, ["gen-stub-0", "gen-stub-1"])

    def test_exit_0_after_an_api_error_is_a_failure(self):
        res = result(parse(lines("retries"))[1])
        self.assertEqual((res.subtype, res.is_error, res.api_error), ("error_during_execution", True, True))
        self.assertIn("Overloaded", res.text)

    def test_overflow_is_an_error_but_not_an_api_error(self):
        _, events = parse(lines("overflow"))
        res = result(events)
        self.assertEqual((res.subtype, res.is_error, res.api_error), ("error_context_overflow", True, False))
        self.assertEqual([e.api_error for e in events if e.kind == "error"], [False])

    def test_only_a_full_context_counts_in_a_match(self):
        # a match forfeits on it (A6): a throttle or a 400 on a parameter stays the client's failure
        for text in (
            "400 maximum context length is 200000 tokens",
            "prompt is too long: 213462 tokens > 200000 maximum",
            "Please reduce the length of the messages",
            "input length and `max_tokens` exceed context limit: 190000 + 20000 > 200000",
        ):
            self.assertTrue(pc.context_full(text), text)
        for text in (
            "ThrottlingException: Too many tokens, please wait before trying again.",
            "Too many tokens, please wait before trying again.",
            "429 Too many tokens per minute",
            "429 Request too large: too many tokens, limit 40000 TPM",
            "429 quota exceeded: too many tokens",
            "429 rate limit: too many tokens per minute",
            "400 max_tokens exceeds the model's output limit",
            "400 invalid_request_error: tools.0.name: bad name",
        ):
            self.assertFalse(pc.context_full(text), text)

    def test_the_parser_keeps_its_wider_overflow_for_bench_and_playthrough_runs(self):
        # context_full is the arena's: outside a match an overflow only ends the session, as it always did
        for text in (
            "ThrottlingException: Too many tokens, please wait before trying again.",
            "400 max_tokens exceeds the model's output limit",
        ):
            _, events = parse([TOOLS, SYSTEM, assistant("error", text), ev("agent_settled")])
            self.assertEqual(result(events).subtype, "error_context_overflow", text)
        text = "input length and `max_tokens` exceed context limit: 190000 + 20000 > 200000"
        _, events = parse([TOOLS, SYSTEM, assistant("error", text), ev("agent_settled")])
        self.assertEqual(result(events).subtype, "error_during_execution")

    def test_malformed_arguments_are_counted(self):
        p, events = parse(lines("malformed"))
        self.assertEqual(p.malformed, 1)
        self.assertEqual(list(events[1].args), ["_malformed"])
        self.assertEqual([e.is_error for e in events if e.kind == "tool_result"], [True, True, False, False])

    def test_tool_error(self):
        _, events = parse(lines("tool_error"))
        err = next(e for e in events if e.kind == "tool_result")
        self.assertTrue(err.is_error)
        self.assertIn("boom", err.text)

    def test_a_tool_call_of_a_message_that_ended_in_a_stream_error_is_not_logged(self):
        # H8, v011-night-luna-fight_act2_balthazar-gpt-6-luna-pi-medium-rules-r002: get_status came in a message whose
        # stream failed ("WebSocket error", usage 0); pi retried and re-asked the model, the call never ran, and
        # events.jsonl kept it open with no tool_result.
        call = {"type": "toolCall", "id": "call_1", "name": "mcp__bg3__get_status", "arguments": {}}
        _, events = parse([TOOLS, SYSTEM, assistant("error", "WebSocket error", cost=0, content=[call])])
        self.assertEqual([e.kind for e in events if e.kind != "init"], ["usage", "error"])
        self.assertEqual(next(e for e in events if e.kind == "error").text, "WebSocket error")
        # pi-agent-core's agent loop ends the turn before executeToolCalls for "aborted" too
        _, events = parse([TOOLS, SYSTEM, assistant("aborted", cost=0, content=[call])])
        self.assertEqual([e.kind for e in events if e.kind == "tool_call"], [], "an aborted message's call never ran")
        _, events = parse([TOOLS, SYSTEM, assistant("toolUse", content=[call])])
        self.assertEqual([e.tool for e in events if e.kind == "tool_call"], ["get_status"], "a whole message's call")

    def test_abort(self):
        res = result(parse(lines("abort"))[1])
        self.assertEqual((res.subtype, res.is_error, res.api_error), ("aborted", True, False))

    def test_resume_has_no_system_message_and_keeps_its_tools(self):
        _, events = parse(lines("resume"))
        self.assertEqual((events[0].tools, events[0].mcp), (94, ["bg3:connected"]))
        self.assertEqual(result(events).subtype, "success")

    def test_image_result(self):
        _, events = parse(lines("image"))
        self.assertEqual(next(e for e in events if e.kind == "tool_result").text, "<image>")


class Served(unittest.TestCase):
    def test_the_clamped_effort_and_providers_ride_on_usage_and_the_result(self):
        # pi stamps each assistant message with the level it sent after its clamp (conformance: --thinking high on a
        # model whose map drops high sent "medium"); bg3.ts's billing entry names the provider that served it
        _, events = parse(lines("billing"))
        want = {"effort": ["high"], "providers": ["StubProvider"]}
        self.assertEqual(result(events).served, want)
        self.assertEqual([e.served for e in events if e.kind == "usage"], [want, want])

    def test_each_value_once_in_first_seen_order(self):
        def answer(level: str, provider: str) -> list[str]:
            bill = {"customType": "bg3.billing", "data": {"usage": {"cost": 0.1}, "provider": provider}}
            msg = json.loads(assistant())
            msg["message"]["thinkingLevel"] = level
            return [ev("entry_appended", entry=bill), json.dumps(msg)]

        stream = [TOOLS, SYSTEM, *answer("high", "B"), *answer("medium", "A"), *answer("high", "B")]
        res = result(parse([*stream, ev("agent_settled", aborted=False)])[1])
        self.assertEqual(res.served, {"effort": ["high", "medium"], "providers": ["B", "A"]})
        self.assertIsNone(result(parse([TOOLS, SYSTEM, assistant(), ev("agent_settled")])[1]).served)


class Guards(unittest.TestCase):
    def test_tool_count_check(self):
        """Check 22: the model got fewer tools than the server listed -> the runner's mcp_failed."""
        short = ev("message_end", message={"role": "system", "toolsAdded": [{"name": "t"}] * 93})
        init = parse([TOOLS, short])[1][0]
        self.assertEqual(init.mcp, ["bg3:tools 93/94"])
        self.assertEqual(renv.mcp_problem(init.mcp, False), "the bg3 MCP server is tools 93/94")
        self.assertIsNone(renv.mcp_problem(parse([TOOLS, SYSTEM])[1][0].mcp, False))
        empty = ev("entry_appended", entry={"customType": "bg3.tools", "data": {"n": 0}})
        self.assertEqual(parse([empty, SYSTEM])[1][0].mcp, ["bg3:tools 94/0"])

    def test_no_tools_entry_is_a_failed_server(self):
        _, events = parse([SYSTEM, assistant()])
        self.assertEqual(events[0].mcp, ["bg3:failed"])
        self.assertIsNotNone(renv.mcp_problem(events[0].mcp, False))

    def test_init_waits_for_both_and_comes_once(self):
        p = pc.PiParser("m")
        self.assertEqual(p.parse(SYSTEM), [])  # the server's count not known yet
        self.assertEqual([e.kind for e in p.parse(TOOLS)], [])
        self.assertEqual([e.kind for e in p.parse(assistant())], ["init", "usage"])
        self.assertEqual([e.kind for e in p.parse(assistant())], ["usage"])

    def test_overflow_loop_is_cut(self):
        compact = ev("compaction_start")
        _, events = parse([TOOLS, SYSTEM] + [compact] * (pc.MAX_RECOVERY + 3) + [ev("agent_settled", aborted=False)])
        self.assertEqual([e.kind for e in events].count("compact"), pc.MAX_RECOVERY + 3)
        res = result(events)  # one result: the loop's, not a second one at agent_settled
        self.assertEqual((res.subtype, res.is_error, res.api_error), ("error_overflow_loop", True, False))
        overflow = assistant("error", "400: maximum context length is 200000 tokens")
        _, events = parse([TOOLS, SYSTEM] + [overflow] * (pc.MAX_RECOVERY + 1))
        self.assertEqual(result(events).subtype, "error_overflow_loop")

    def test_api_error_classes(self):
        for msg, api in (
            ("429: rate limit exceeded", True),
            ("401: invalid api key", True),
            ("503: service unavailable", True),
            ("400: tool_choice is not supported", False),
            ("context_length_exceeded: prompt is too long", False),
        ):
            res = result(parse([TOOLS, SYSTEM, assistant("error", msg), ev("agent_settled", aborted=False)])[1])
            self.assertEqual((res.is_error, res.api_error), (True, api), msg)

    def test_cost_falls_back_to_the_estimate(self):
        res = result(
            parse([TOOLS, SYSTEM, assistant(cost=0.25), assistant(cost=0.5), ev("agent_settled", aborted=False)])[1]
        )
        self.assertEqual(res.cost_usd, 0.75)
        billing = ev("entry_appended", entry={"customType": "bg3.billing", "data": {"usage": {"cost": 0.1}}})
        res = result(parse([TOOLS, SYSTEM, billing, assistant(cost=0.25), ev("agent_settled", aborted=False)])[1])
        self.assertEqual(res.cost_usd, 0.1)

    def test_a_response_billed_without_a_cost_counts_its_estimate(self):
        # OpenRouter can leave usage.cost out (an aborted generation): that response alone falls back to pi's estimate
        def billing(cost):
            return ev("entry_appended", entry={"customType": "bg3.billing", "data": {"usage": {"cost": cost}}})

        stream = [TOOLS, SYSTEM, billing(0.0125), assistant(cost=0.25), billing(None), assistant(cost=0.002)]
        stream += [billing(0.0125), assistant(cost=0.25), ev("agent_settled", aborted=False)]
        _, events = parse(stream)
        self.assertEqual([e.cost_usd for e in events if e.kind == "usage"], [0.0125, 0.0145, 0.027])
        self.assertEqual(result(events).cost_usd, 0.027)

    def test_deepseek_cost_from_its_usage_fields(self):
        # run 1 (research/ovh/live3.md) was off-peak: pi's catalog estimate said 2x DeepSeek's bill
        def billing(ts, **usage):
            data = {
                "usage": {
                    "prompt_cache_hit_tokens": 1_000_000,
                    "prompt_cache_miss_tokens": 100_000,
                    "completion_tokens": 10_000,
                    **usage,
                }
            }
            return ev("entry_appended", entry={"customType": "bg3.billing", "data": data, "timestamp": ts})

        stream = [
            TOOLS,
            SYSTEM,
            billing("2026-10-21T21:16:07.030Z"),
            billing("2026-10-22T02:00:00Z"),
            assistant(cost=0.25),
            ev("agent_settled", aborted=False),
        ]
        rates = {"input": 0.3, "output": 1.2, "cache_read": 0.006}
        p = pc.PiParser("deepseek-flash", rates)
        res = result([e for line in stream for e in p.parse(line)])
        peak = 0.006 + 0.03 + 0.012
        self.assertAlmostEqual(res.cost_usd, peak / 2 + peak)  # off-peak (05:16 Beijing) + peak (10:00)
        # a billed usage.cost (OpenRouter) still wins; no DeepSeek rates: pi's estimate
        p = pc.PiParser("deepseek-flash", rates)
        res = result(
            [
                e
                for line in [TOOLS, SYSTEM, billing("2026-10-22T02:00:00Z", cost=0.1), *stream[4:]]
                for e in p.parse(line)
            ]
        )
        self.assertEqual(res.cost_usd, 0.1)
        self.assertEqual(result(parse(stream)[1]).cost_usd, 0.25)

    def test_garbage_lines(self):
        p = pc.PiParser()
        for line in ("", "not json", "[1]", "null", ev("message_update")):
            self.assertEqual(p.parse(line), [])

    def test_exit_problem(self):
        err = (
            'Error: Failed to load extension "/x/tools/pi/bg3.ts": Failed to load extension: spawn uv ENOENT\n'
            'Hint: Start without extensions using "pi -ne".\n'
        )
        self.assertIn("spawn uv ENOENT", pc.exit_problem(1, err))
        self.assertIsNone(pc.exit_problem(0, err))
        self.assertIsNone(pc.exit_problem(1, "Error: something else"))


class Client(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bg3-pi-client-"))
        self.server = {
            "command": "uv",
            "args": ["run", "bg3ai-mcp"],
            "env": {"BG3AI_SERVE_RULES": "1"},
            "timeout": 110_000,
        }
        self.client = pc.PiClient(
            PROFILE, self.tmp / "system.txt", server=self.server, cwd=self.tmp / "play", binary="/opt/pi"
        )
        self.req = cl.Request(
            prompt="go",
            model="vendor/model-1",
            session_dir=self.tmp,
            session="S007-ab",
            env={"BG3AI_SESSION_DEADLINE": "99", "OTHER": "x"},
            tag="S007",
        )

    def test_registered(self):
        c = cl.make("pi", profile=PROFILE, system_file=self.tmp / "s.txt", server=self.server)
        self.assertIsInstance(c, pc.PiClient)
        self.assertEqual((c.name, c.supports_resume, c.assigns_session), ("pi", True, True))

    def test_command(self):
        self.assertEqual(
            self.client.command(self.req),
            [
                str(Path("/opt/pi")),  # the platform's separator
                "--mode",
                "json",
                "-ne",
                "-na",
                "-nc",
                "-ns",
                "-np",
                "--offline",
                "-e",
                str(pc.EXTENSION),
                "--tools",
                "mcp__bg3__*",
                "--session-dir",
                str(self.tmp / "pi-sessions"),
                "--session-id",
                "S007-ab",
                "--model",
                "openrouter/vendor/model-1",
                "--thinking",
                "medium",
                "go",
            ],
        )
        self.req.effort = "max"
        self.assertEqual(self.client.command(self.req)[-3:], ["--thinking", "max", "go"])

    def test_a_resume_finds_the_conversation_of_the_first_process(self):
        # S001-c1 (a stop-check resume) has its own agent dir; with its own session dir pi started a new conversation
        first = self.client.command(self.req)
        resume = self.client.command(dataclasses.replace(self.req, tag="S007-c1", resume=True))
        at = first.index("--session-dir") + 1
        self.assertEqual(resume[at], first[at])
        self.assertNotEqual(
            self.client.agent_dir(dataclasses.replace(self.req, tag="S007-c1")), self.client.agent_dir(self.req)
        )

    def test_command_guards(self):
        self.req.session = None
        with self.assertRaisesRegex(ValueError, "session id up front"):
            self.client.command(self.req)
        self.req.session, self.req.model = "S", "other/model"
        with self.assertRaisesRegex(ValueError, "not the profile's"):
            self.client.command(self.req)
        with self.assertRaisesRegex(pr.ProfileError, "needs a pi profile"):
            pc.PiClient(pr.parse({"client": "codex", "model": "m"}), self.tmp / "s.txt", server=self.server)

    def fake_install(self, bin_field) -> Path:
        """A tools/pi with the pinned package's package.json (its "bin": a name map or one path)."""
        pkg = self.tmp / "pi" / "node_modules" / pc.PI_PACKAGE
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": pc.PI_PACKAGE, "bin": bin_field}), encoding="utf-8")
        return pkg

    def test_pi_program_is_npms_bin_on_posix_and_node_with_the_cli_js_on_windows(self):
        """QA Q7-17: on Windows node_modules/.bin/pi is npm's /bin/sh shim (WinError 193), and pi.cmd would go
        through cmd.exe, which cuts a multi-line prompt at its first line break: Windows starts node with the
        package's own bin script instead."""
        pi_dir = self.tmp / "pi"
        pkg = self.fake_install({"pi": "dist/bundle/cli.js"})
        with mock.patch.object(pc.hostos, "WINDOWS", False):
            self.assertEqual(pc.pi_program({}, pi_dir=pi_dir), [str(pi_dir / "node_modules" / ".bin" / "pi")])
        with mock.patch.object(pc.hostos, "WINDOWS", True):
            self.assertEqual(pc.pi_program({}, pi_dir=pi_dir), ["node", str(pkg / "dist" / "bundle" / "cli.js")])
            (pkg / "package.json").write_text(json.dumps({"bin": "cli.mjs"}), encoding="utf-8")
            self.assertEqual(pc.pi_program({}, pi_dir=pi_dir), ["node", str(pkg / "cli.mjs")])

    def test_pi_program_without_the_package_on_windows_is_the_bin_path_that_fails_to_start(self):
        """Not installed: the same argv as POSIX, so the start fails as an OSError where every spawn error is handled
        (agent_side's setup_failed), not earlier while the command is built."""
        pi_dir = self.tmp / "pi"
        with mock.patch.object(pc.hostos, "WINDOWS", True):
            self.assertEqual(pc.pi_program({}, pi_dir=pi_dir), [str(pi_dir / "node_modules" / ".bin" / "pi")])

    def test_the_command_starts_pi_as_pi_program_says_unless_a_binary_is_given(self):
        pkg = self.fake_install({"pi": "dist/bundle/cli.js"})
        c = pc.PiClient(PROFILE, self.tmp / "system.txt", server=self.server, cwd=self.tmp / "play")
        with mock.patch.object(pc, "PI_DIR", self.tmp / "pi"), mock.patch.object(pc.hostos, "WINDOWS", True):
            cmd = c.command(self.req)
            self.assertEqual(cmd[:3], ["node", str(pkg / "dist" / "bundle" / "cli.js"), "--mode"])
            self.assertEqual(cmd[-1], "go")
            self.assertEqual(self.client.command(self.req)[0], str(Path("/opt/pi")))  # the container's binary

    def test_deepseek_rates_only_for_deepseeks_api(self):
        self.assertIsNone(self.client.new_parser().deepseek_prices)  # OpenRouter bills usage.cost itself
        prof = pr.load(cl.REPO / "profiles" / "deepseek-flash.toml")
        c = pc.PiClient(prof, self.tmp / "s.txt", server=self.server)
        self.assertEqual(c.parser.deepseek_prices, {"input": 0.3, "output": 1.2, "cache_read": 0.006})

    def test_deepseek_profiles_bill_at_deepseeks_price_sheet(self):
        # https://api-docs.deepseek.com/quick_start/pricing/ (read 2026-10-22): peak USD per M tokens; off-peak
        # (UTC 01-04 and 06-10 Monday to Friday are peak) is half
        sheet = {  # model: (cache hit, cache miss, output)
            "deepseek-flash": (0.006, 0.3, 1.2),
            "deepseek-v4-pro": (0.044, 1.32, 3.96),
        }
        usage = {"prompt_cache_hit_tokens": 2_000_000, "prompt_cache_miss_tokens": 300_000, "completion_tokens": 40_000}
        for path in sorted((cl.REPO / "profiles").glob("deepseek-*.toml")):
            prof = pr.load(path)
            if prof.endpoint is None or prof.endpoint.provider != "deepseek":
                continue  # through OpenRouter: its usage.cost is the bill
            hit, miss, out = sheet.pop(prof.model)
            peak = (2_000_000 * hit + 300_000 * miss + 40_000 * out) / 1e6
            for ts, want in (("2026-10-22T02:00:00Z", peak), ("2026-10-22T12:00:00Z", peak / 2)):
                entry = {"customType": "bg3.billing", "data": {"usage": usage}, "timestamp": ts}
                parser = pc.PiClient(prof, self.tmp / "s.txt", server=self.server).new_parser()
                stream = [TOOLS, SYSTEM, ev("entry_appended", entry=entry), assistant(cost=9.0)]
                res = result([e for line in [*stream, ev("agent_settled", aborted=False)] for e in parser.parse(line)])
                self.assertAlmostEqual(res.cost_usd, want, msg=f"{path.name} at {ts}")
        self.assertEqual(sheet, {})  # a profile for each model DeepSeek's API names

    def test_config_files(self):
        paths = self.client.write_config(self.req)
        d = self.tmp / "S007.pi"
        self.assertEqual(paths, [d / "settings.json", d / "models.json", d / "bg3.json"])
        self.assertEqual(json.loads(paths[0].read_text()), pc.PI_SETTINGS)
        self.assertEqual(json.loads(paths[1].read_text()), pr.models_json(PROFILE))
        self.assertEqual(
            json.loads(paths[2].read_text()),
            {
                "server": {
                    "command": "uv",
                    "args": ["run", "bg3ai-mcp"],
                    "cwd": str(self.tmp / "play"),
                    "env": {"BG3AI_SERVE_RULES": "0", "BG3AI_SESSION_DEADLINE": "99"},
                    "timeout": 110.0,
                },
                "systemPromptFile": str(self.tmp / "system.txt"),
            },
        )
        self.assertNotIn("OTHER", paths[2].read_text())

    def test_a_text_only_model_gets_a_server_without_screenshots(self):
        raw = pr.parse(
            {
                "client": "pi",
                "model": "vendor/model-1",
                "endpoint": {
                    "provider": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key_env": "OPENROUTER_API_KEY",
                },
                "model_info": {
                    "input": ["text"],
                    "reasoning": False,
                    "context_window": 9000,
                    "max_tokens": 1000,
                    "cost": {"input": 1.0, "output": 4.0, "cache_read": 0.1},
                },
            }
        )
        c = pc.PiClient(raw, self.tmp / "s.txt", server=self.server, cwd=self.tmp / "play")
        req = cl.Request(
            prompt="go",
            model="vendor/model-1",
            session_dir=self.tmp,
            session="S007-ab",
            env={"BG3AI_TOOLS_OFF": "wiki"},
            tag="S007",
        )
        env = c.bg3_config(req)["server"]["env"]
        self.assertEqual(env["BG3AI_TOOLS_OFF"], "wiki,screenshots")

    def test_the_api_key_never_reaches_the_server_config(self):
        # the runner's BG3AI_*/BG3_* go to the bg3 server; a key named BG3AI_* must not land in bg3.json
        req = cl.Request(
            prompt="go",
            model=PROFILE.model,
            session_dir=self.tmp,
            session="S007-ab",
            env={"BG3AI_SESSION": "S007", "BG3AI_ANTHROPIC_API_KEY": "sk-secret", "BG3_UPLOAD_TOKEN": "t"},
            tag="S007",
        )
        self.client.write_config(req)
        text = (self.tmp / "S007.pi" / "bg3.json").read_text()
        self.assertIn('"BG3AI_SESSION": "S007"', text)
        self.assertNotIn("sk-secret", text)
        self.assertNotIn("BG3_UPLOAD_TOKEN", text)
        self.assertEqual(
            cl.session_env_names({"BG3AI_X": 1, "BG3AI_OPENROUTER_KEY": 1, "BG3_KEYS_DIR": 1}),
            ["BG3AI_X", "BG3_KEYS_DIR"],
        )

    def test_config_http(self):
        c = pc.PiClient(PROFILE, self.tmp / "s.txt", server=cl.http_server("http://h:1/mcp", 60_000))
        self.assertEqual(c.bg3_config(self.req)["server"], {"url": "http://h:1/mcp", "timeout": 60.0})

    def test_env(self):
        d = self.tmp / "S007.pi"
        self.assertEqual(
            self.client.env(self.req),
            {"PI_CODING_AGENT_DIR": str(d), "BG3_PI_CONFIG": str(d / "bg3.json"), "PI_OFFLINE": "1"},
        )

    def test_settings_keep_compaction_off(self):
        self.assertEqual(pc.PI_SETTINGS["compaction"], {"enabled": False})
        self.assertEqual(pc.PI_SETTINGS["cacheWarming"], "off")


if __name__ == "__main__":
    unittest.main()
