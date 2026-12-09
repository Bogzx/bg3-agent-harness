#!/usr/bin/env python3
"""bg3harness.client_setup: --profile resolution, the API key, the expected tool count.

python3 -m unittest runner/test_client_setup.py
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "bridge" / "src"))
sys.path.insert(0, str(REPO / "packages" / "harness" / "src"))
from bg3harness import client_setup as cs  # noqa: E402
from bg3harness import profiles  # noqa: E402

PI = str(REPO / "profiles" / "deepseek-flash.toml")
CLAUDE = str(REPO / "profiles" / "opus-5.5-claude-code.toml")
TOOLS = REPO / "tools" / "pi" / "conformance" / "tools.json"


class Resolve(unittest.TestCase):
    def test_without_profile(self):
        self.assertEqual(cs.resolve(None, None, None, None), cs.ClientChoice("claude", "opus", None))
        self.assertEqual(cs.resolve("codex", None, "gpt", "low"), cs.ClientChoice("codex", "gpt", "low"))
        with self.assertRaisesRegex(cs.SetupRefused, "needs --profile"):
            cs.resolve("pi", None, None, None)

    def test_pi_profile(self):
        c = cs.resolve(None, PI, None, None)
        self.assertEqual((c.client, c.model, c.effort), ("pi", "deepseek-flash", "high"))
        self.assertEqual(cs.resolve("pi", PI, "deepseek-flash", "low").effort, "low")  # --effort wins
        for args, why in (
            ((PI, "opus", None), "plays deepseek-flash"),
            ((PI, None, None, None, True), "--no-keeper"),
            ((PI, None, None, "other"), "--fix-model"),
            (("/nope.toml", None, None), "nope"),
        ):
            with self.assertRaisesRegex(cs.SetupRefused, why):
                cs.resolve(None, *args)
        with self.assertRaisesRegex(cs.SetupRefused, "pi profile"):
            cs.resolve("claude", PI, None, None)

    def test_claude_profile(self):
        c = cs.resolve(None, CLAUDE, None, None, keeper=True)
        self.assertEqual(c.client, "claude")


class ApiKey(unittest.TestCase):
    def setUp(self):
        self.prof = cs.resolve(None, PI, None, None).profile
        self.dotenv = Path(tempfile.mkdtemp(prefix="bg3ai-env-")) / ".env"
        self.addCleanup(lambda: (self.dotenv.unlink(missing_ok=True), self.dotenv.parent.rmdir()))

    def test_from_env_or_dotenv(self):
        self.assertEqual(cs.api_key_env(self.prof, {"DEEPSEEK_API_KEY": "x"}, self.dotenv), {})
        self.dotenv.write_text('# keys\nexport DEEPSEEK_API_KEY="sk-1"\nOTHER=2\n')
        self.assertEqual(cs.api_key_env(self.prof, {}, self.dotenv), {"DEEPSEEK_API_KEY": "sk-1"})
        self.assertEqual(cs.api_key_env(None, {}, self.dotenv), {})

    def test_missing_is_refused_without_the_value(self):
        self.dotenv.write_text("DEEPSEEK_API_KEY=\n")
        with self.assertRaisesRegex(cs.SetupRefused, "DEEPSEEK_API_KEY"):
            cs.api_key_env(self.prof, {}, self.dotenv)

    def test_a_dotenv_that_is_not_utf8_is_refused_with_its_fix(self):
        # QA Q8-01: Windows PowerShell 5.1's > wrote .env UTF-16LE, and bench plan died in a UnicodeDecodeError
        self.dotenv.write_bytes("DEEPSEEK_API_KEY=sk-1\r\n".encode("utf-16"))  # FF FE, as PowerShell's >
        with self.assertRaises(cs.SetupRefused) as e:
            cs.api_key_env(self.prof, {}, self.dotenv)
        self.assertEqual(
            str(e.exception),
            f"{self.dotenv} is not UTF-8 text (Windows PowerShell's > and >> write "
            "UTF-16): save it as UTF-8, e.g. in Notepad with Save as, Encoding UTF-8",
        )
        self.assertTrue(e.exception.__suppress_context__)  # from None: no decode error chained to it

    def test_utf16_without_a_bom_and_a_utf16_line_appended_are_refused(self):
        # review of #170: UTF-16 of ASCII text without a BOM is valid UTF-8 (a NUL after each byte), so it was read
        # as NUL-laced keys and the key reported missing; so was a UTF-8 file with such a line appended (>>)
        line = "DEEPSEEK_API_KEY=sk-1\r\n"
        cases = {"le": line.encode("utf-16-le"), "be": line.encode("utf-16-be"),
                 "mixed": b"OTHER=1\n" + line.encode("utf-16-le")}  # fmt: skip
        for name, raw in cases.items():
            with self.subTest(name):
                self.dotenv.write_bytes(raw)
                with self.assertRaisesRegex(cs.SetupRefused, "is not UTF-8 text"):
                    cs.read_dotenv(self.dotenv)

    def test_a_utf8_bom_is_read(self):
        # Notepad's "UTF-8 with BOM" and PowerShell 5.1's -Encoding UTF8: the fix above must give a file that reads
        self.dotenv.write_bytes(b"\xef\xbb\xbfDEEPSEEK_API_KEY=sk-1\n")
        self.assertEqual(cs.read_dotenv(self.dotenv), {"DEEPSEEK_API_KEY": "sk-1"})


class CodexLogin(unittest.TestCase):
    def setUp(self):
        raw = {
            "client": "pi",
            "model": "gpt-x",
            "endpoint": {
                "provider": "openai-codex",
                "base_url": "https://chatgpt.com/backend-api",
                "api": profiles.CODEX_API,
                "api_key_env": "BG3AI_CODEX_ACCESS_TOKEN",
            },
            "model_info": {
                "input": ["text"],
                "reasoning": True,
                "context_window": 1000,
                "max_tokens": 10,
                "cost": {"input": 1, "output": 1, "cache_read": 1},
            },
        }
        self.prof = profiles.parse(raw)
        d = Path(tempfile.mkdtemp(prefix="bg3ai-codex-"))
        self.login, self.dotenv = d / "auth.json", d / ".env"
        self.addCleanup(shutil.rmtree, d, True)

    def jwt(self, exp, account="acct-1"):
        claims = {cs.CODEX_ACCOUNT_CLAIM: {"chatgpt_account_id": account}, "exp": exp}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return f"e30.{payload}.sig"

    def write(self, exp=4e9, account="acct-1", file_account="acct-1"):
        access = self.jwt(exp, account)
        tokens = {"id_token": "id-1", "access_token": access, "refresh_token": "rt-1", "account_id": file_account}
        self.login.write_text(json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": tokens}))
        return access

    def key(self, environ=None):
        return cs.api_key_env(self.prof, environ or {}, self.dotenv, self.login)

    def test_only_the_access_token_comes_from_the_login(self):
        access = self.write()
        self.assertEqual(self.key(), {"BG3AI_CODEX_ACCESS_TOKEN": access})

    def test_the_file_is_left_as_it_was(self):
        self.write()
        os.utime(self.login, ns=(10**18, 10**18))  # an old stamp: any rewrite moves it, however fast
        before = (self.login.read_bytes(), self.login.stat().st_mtime_ns)
        self.key()
        self.assertEqual((self.login.read_bytes(), self.login.stat().st_mtime_ns), before)

    def test_env_wins_over_the_login(self):
        self.write()
        self.assertEqual(self.key({"BG3AI_CODEX_ACCESS_TOKEN": "x"}), {})

    def test_no_login_is_refused(self):
        with self.assertRaisesRegex(cs.SetupRefused, "no Codex CLI login"):
            self.key()
        self.login.write_text(json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": None}))
        with self.assertRaisesRegex(cs.SetupRefused, "no Codex CLI login"):
            self.key()

    def test_an_expired_token_says_to_run_the_cli_and_names_no_value(self):
        access = self.write(exp=1)
        with self.assertRaises(cs.SetupRefused) as e:
            self.key()
        self.assertIn("has expired: run the Codex CLI once, it refreshes its own file", str(e.exception))
        for value in (access, "rt-1", "id-1"):
            self.assertNotIn(value, str(e.exception))

    def test_a_token_for_another_account_is_refused(self):
        self.write(account="acct-2")
        with self.assertRaisesRegex(cs.SetupRefused, "not for that file's account_id"):
            self.key()

    def test_another_endpoint_never_reads_the_login(self):
        self.write()
        other = cs.resolve(None, PI, None, None).profile
        with self.assertRaisesRegex(cs.SetupRefused, "DEEPSEEK_API_KEY"):
            cs.api_key_env(other, {}, self.dotenv, self.login)


class ToolCount(unittest.TestCase):
    def test_expected(self):
        names = cs.tool_names(TOOLS)
        self.assertEqual(cs.expected_tools(names, {}), len(names))
        self.assertEqual(cs.expected_tools(names, {"BG3AI_TOOLS_OFF": "wiki"}), len(names) - 2)
        from bg3ai import capabilities

        grouped = sum(len(g) for g in capabilities.GROUPS.values())
        self.assertEqual(cs.expected_tools(names, {"BG3AI_TOOLS": "game,saves"}), len(names) - grouped + 2)
        with self.assertRaises(ValueError):
            cs.expected_tools(names, {"BG3AI_TOOLS": "nope"})

    def test_a_server_without_a_memory_backend_serves_memory_off(self):
        """The dump of a server with no memory backend (the playthrough app not installed) has no memory group: the
        served set is the full registry's with memory off, not a refused registry."""
        from bg3ai import capabilities

        names = cs.tool_names(TOOLS)
        bare = [n for n in names if n not in capabilities.GROUPS["memory"]]
        for off in ("memory", "memory,wiki_search,wiki_page,load_game", ""):
            env = {"BG3AI_TOOLS_OFF": off} if off else {}
            want = cs.served_tools(names, {"BG3AI_TOOLS_OFF": ",".join(filter(None, (off, "memory")))})
            self.assertEqual(cs.served_tools(bare, env), want)
        partial = [n for n in names if n != "recall"]  # a renamed tool is still refused
        with self.assertRaisesRegex(ValueError, "not registered: recall"):
            cs.served_tools(partial, {})

    def test_problem(self):
        self.assertIsNone(cs.tool_count_problem(94, 94, {}))
        self.assertIsNone(cs.tool_count_problem(94, None, {}))
        self.assertEqual(
            cs.tool_count_problem(94, 76, {"BG3AI_TOOLS": "game"}),
            "the bg3 MCP server gave 94 tools, expected 76 (BG3AI_TOOLS=game)",
        )

    def test_claude_init_counts_the_bg3_tools(self):
        # the e2e claude run's init: 95 tools, 94 of them the bg3 server's (mcp__bg3__*) plus claude's ToolSearch;
        # registry: that run's server (bg3-tools.json of the same code)
        import json

        from bg3harness import clients

        fx = json.loads((REPO / "runner" / "fixtures" / "claude" / "e2e-naut-init.json").read_text())
        self.assertEqual(len(fx["init"]["tools"]), 95)
        (init,) = clients.ClaudeClient().parse(json.dumps(fx["init"]))
        self.assertEqual(init.tools, 94)
        self.assertIsNone(cs.tool_count_problem(init.tools, cs.expected_tools(fx["registry"], {}), {}))
        off = {"BG3AI_TOOLS_OFF": "wiki"}
        self.assertEqual(
            cs.tool_count_problem(init.tools, cs.expected_tools(fx["registry"], off), off),
            "the bg3 MCP server gave 94 tools, expected 92 (BG3AI_TOOLS_OFF=wiki)",
        )

    def test_dump_server_leaves_the_tool_selection_out_of_the_list_only(self):
        seen = []

        def run(cmd, **kw):
            seen.append((cmd, kw["env"]))

        import os

        os.environ["BG3AI_TOOLS"] = "game"
        self.addCleanup(os.environ.pop, "BG3AI_TOOLS", None)
        cs.dump_server(Path("/s.txt"), Path("/t.json"), Path("/i.txt"), REPO, run=run)
        (lst, lst_env), (txt, txt_env) = seen
        self.assertEqual(lst[-2:], ["--tools", str(Path("/t.json"))])
        self.assertNotIn("BG3AI_TOOLS", lst_env)  # the whole registry, for the count
        self.assertEqual(txt[-4:], ["--system", str(Path("/s.txt")), "--instructions", str(Path("/i.txt"))])
        self.assertEqual(txt_env["BG3AI_TOOLS"], "game")  # the texts the session's server serves


class SessionEnv(unittest.TestCase):
    """session_env / kickoff_pace: coaching (PACE:/NOTES WINDOW, the pace pre-flight) in playthroughs and claude."""

    def test_the_condition_default(self):
        cond = lambda client, scenario, env={}: cs.session_env(client, None, scenario, env).get(  # noqa: E731
            "BG3AI_PROMPT_CONDITION"
        )
        self.assertEqual(cond("pi", False), "rules+coaching")
        self.assertEqual(cond("pi", True), "rules")
        self.assertEqual(cond("claude", True), "rules+coaching")  # its play/CLAUDE.md
        self.assertIsNone(cond("pi", False, {"BG3AI_PROMPT_CONDITION": "rules"}))  # the operator's

    def test_a_text_only_profile_turns_screenshots_off(self):
        from dataclasses import replace

        prof = cs.profiles.load(Path(PI))
        text_only = replace(prof, model_info=replace(prof.model_info, input=("text",)))
        self.assertNotIn("BG3AI_TOOLS_OFF", cs.session_env("pi", prof, True, {}))
        got = cs.session_env("pi", text_only, True, {"BG3AI_TOOLS_OFF": "wiki"})
        self.assertEqual(got["BG3AI_TOOLS_OFF"], "wiki,screenshots")

    def test_kickoff_pace_follows_the_condition(self):
        self.assertEqual(cs.kickoff_pace("pi", {}), "")
        self.assertEqual(cs.kickoff_pace("pi", {"BG3AI_PROMPT_CONDITION": "rules"}), "")
        pi = cs.kickoff_pace("pi", {"BG3AI_PROMPT_CONDITION": "rules+coaching"})
        claude = cs.kickoff_pace("claude", {"BG3AI_PROMPT_CONDITION": "rules+coaching"})
        self.assertIn("PACE PRE-FLIGHT", pi)
        self.assertNotIn("mcp__bg3__", pi)  # claude's tool-name line only for claude
        self.assertIn("mcp__bg3__", claude)


class RunFiles(unittest.TestCase):
    """run_files: what a pi or claude run's play processes share (tool count, manifest; pi: the system text)."""

    def run_files(self, client: str, env: dict[str, str]) -> tuple[dict, list[str]]:
        import json
        import os
        from unittest import mock

        d = Path(tempfile.mkdtemp(prefix="bg3ai-runfiles-")) / "pt"
        logs: list[str] = []

        def dump(system: Path, tools: Path, instructions: Path, repo: Path) -> None:
            system.write_text("SYSTEM")
            tools.write_text(TOOLS.read_text())
            instructions.write_text("INSTRUCTIONS\n")

        with mock.patch.dict(os.environ, env):
            got = cs.run_files(
                d,
                client,
                1001,
                "realtime",
                REPO,
                logs.append,
                dump=dump,
                version=lambda c: "9.9",
            )
        json.dumps(got)  # the run record takes it as is
        return got, logs

    def test_claude_gets_the_tool_count_and_the_manifest(self):
        got, logs = self.run_files("claude", {})
        n = len(cs.tool_names(TOOLS))
        self.assertEqual(set(got), {"tools_expected", "tools_served", "manifest"})  # no system file: play/CLAUDE.md
        self.assertEqual(got["tools_expected"], n)
        self.assertEqual(got["tools_served"], tuple(sorted(cs.tool_names(TOOLS))))
        m = got["manifest"]
        self.assertEqual(
            (m["seed"], m["timing"], m["client"], m["condition"], m["tools"]["count"]),
            (1001, "realtime", {"name": "claude", "version": "9.9"}, "rules+coaching", n),
        )
        self.assertIn(f"claude: {n} bg3 tools expected, prompt rules+coaching sha256 ", logs[0])
        self.assertEqual(m["prompt"]["parts"][0]["file"], "server:instructions")  # hashed with the rules

    def test_pi_gets_its_system_text_and_the_served_condition(self):
        got, _ = self.run_files("pi", {"BG3AI_TOOLS_OFF": "wiki"})
        self.assertTrue(got["system_file"].endswith("pi-system.txt"))
        self.assertEqual(got["tools_expected"], len(cs.tool_names(TOOLS)) - 2)
        self.assertEqual(len(got["tools_served"]), got["tools_expected"])
        self.assertNotIn("wiki_search", got["tools_served"])
        self.assertEqual(
            (got["manifest"]["condition"], got["manifest"]["tools"]["count"]), ("rules", got["tools_expected"])
        )

    def test_coaching_with_a_group_off_records_the_served_prompt(self):  # live9 #12: it recorded an error
        got, logs = self.run_files("claude", {"BG3AI_TOOLS_OFF": "memory,reload,wiki"})
        full, _ = self.run_files("claude", {})
        self.assertEqual(got["manifest"]["condition"], "rules+coaching")
        self.assertNotIn("error", got["manifest"])
        self.assertEqual(got["manifest"]["prompt"], full["manifest"]["prompt"])  # play/CLAUDE.md is served whole
        self.assertIn("prompt rules+coaching sha256 ", logs[0])


class LoginProblem(unittest.TestCase):
    """QA Q1-20: `claude auth status --json` with the run's env, before the game launches."""

    def fake(self, out: str, rc: int = 0, err: str = ""):
        seen: list = []

        def run(cmd, **kw):
            seen.append((cmd, kw["env"]))
            return subprocess.CompletedProcess(cmd, rc, out, err)

        return run, seen

    def test_logged_in_is_no_problem_and_the_runs_env_is_used(self):
        run, seen = self.fake('{"loggedIn": true, "authMethod": "claude.ai"}')
        env = {"CLAUDE_CONFIG_DIR": "/cfg2", "PATH": "/bin"}
        self.assertIsNone(cs.login_problem("claude", env, run))
        ((cmd, used),) = seen
        self.assertEqual(cmd[-3:], ["auth", "status", "--json"])
        self.assertEqual(used["CLAUDE_CONFIG_DIR"], "/cfg2")

    def test_logged_out_names_the_config_dir_and_the_one_step(self):
        run, _ = self.fake('{"loggedIn": false, "authMethod": "none"}', rc=1)
        self.assertEqual(
            cs.login_problem("claude", {"CLAUDE_CONFIG_DIR": "/cfg2"}, run),
            "Claude Code is not logged in (/cfg2): run `claude auth login` with that CLAUDE_CONFIG_DIR",
        )

    def test_no_status_names_the_exit_code_and_the_config_dir_only(self):
        run, _ = self.fake("", rc=1, err="error: unknown command 'auth'")
        why = cs.login_problem("claude", {}, run)
        self.assertEqual(why, "`claude auth status` gave no login status (exit 1, its default config dir): run it with "
                              "that CLAUDE_CONFIG_DIR to see why")  # fmt: skip

        def missing(cmd, **kw):
            raise FileNotFoundError(2, "No such file or directory", "claude")

        self.assertIn("didn't run", cs.login_problem("claude", {}, missing) or "")

    def test_no_status_never_repeats_the_account_it_printed(self):
        # the refusal text goes into run logs, jobs and runs.jsonl: an e-mail or organization must not (invented values)
        out = (
            '{"authMethod": "claude.ai", "email": "someone@example.invalid", "orgName": "Example Org Invalid", '
            '"orgId": "00000000-0000-0000-0000-000000000000"}'
        )
        for stdout, stderr in ((out, ""), (out, out), ("", "someone@example.invalid Example Org Invalid")):
            run, _ = self.fake(stdout, rc=0, err=stderr)
            why = cs.login_problem("claude", {"CLAUDE_CONFIG_DIR": "/cfg2"}, run) or ""
            self.assertIn("gave no login status (exit 0, /cfg2)", why)
            for secret in ("someone", "example.invalid", "Example Org", "00000000-0000", "claude.ai"):
                self.assertNotIn(secret, why)

    def test_other_clients_are_not_checked(self):
        run, seen = self.fake("")
        self.assertIsNone(cs.login_problem("pi", {}, run))
        self.assertEqual(seen, [])


class StartProblem(unittest.TestCase):
    """QA Q7-19: the run's client program started as the run starts it, before the game launches (pi_program
    stubbed: no real pi or claude runs)."""

    PROGRAM = ("/r/tools/pi/node_modules/.bin/pi",)

    def setUp(self):
        from bg3harness import pi_client

        self.seen: list = []
        patch = mock.patch.object(pi_client, "pi_program", create=True, side_effect=self.program)
        patch.start()
        self.addCleanup(patch.stop)

    def program(self, env):
        self.seen.append(("program", env.get("MARK")))
        return list(self.PROGRAM)

    def runner(self, rc: int = 0, raises: Exception | None = None):
        def run(cmd, **kw):
            self.seen.append((cmd, kw["env"].get("MARK"), kw["timeout"]))
            if raises is not None:
                raise raises
            return subprocess.CompletedProcess(cmd, rc, "said something", "")

        return run

    def test_pi_that_starts_is_no_problem_and_runs_with_the_runs_env(self):
        self.assertIsNone(cs.start_problem("pi", {"MARK": "job"}, self.runner()))
        self.assertEqual(self.seen, [("program", "job"), ([*self.PROGRAM, "--version"], "job", 60)])

    def test_pi_the_os_cant_run_names_the_program_and_the_fix(self):
        err = OSError(8, "Exec format error")  # Linux's twin of Windows' WinError 193 on npm's /bin/sh shim
        with mock.patch.object(cs.hostos, "WINDOWS", False):  # the hint's npm is the host's (Windows: below)
            why = cs.start_problem("pi", {}, self.runner(raises=err)) or ""
        self.assertEqual(
            why,
            "pi can't start (/r/tools/pi/node_modules/.bin/pi): [Errno 8] Exec format error; in tools/pi run npm ci "
            "--ignore-scripts, then uv run python -m bg3harness.doctor",
        )
        why = cs.start_problem("pi", {}, self.runner(raises=subprocess.TimeoutExpired(["pi"], 60))) or ""
        self.assertIn("pi can't start", why)
        # QA Q8-02: Windows PowerShell's default policy refuses npm (npm.ps1); npm.cmd runs in cmd and PowerShell
        with (
            mock.patch.object(cs.hostos, "WINDOWS", True),
            mock.patch.object(cs.hostos, "resolve_command", lambda cmd, env: cmd),
        ):
            why = cs.start_problem("pi", {}, self.runner(raises=err)) or ""
        self.assertTrue(
            why.endswith("; in tools/pi run npm.cmd ci --ignore-scripts, then uv run python -m bg3harness.doctor"), why
        )

    def test_pi_that_exits_nonzero_says_so_without_its_output(self):
        why = cs.start_problem("pi", {}, self.runner(rc=1)) or ""
        self.assertIn("pi --version exited 1 (/r/tools/pi/node_modules/.bin/pi)", why)
        self.assertNotIn("said something", why)

    def test_a_windows_batch_shim_is_refused_without_running_it(self):
        from bg3ai import hostos

        resolved = mock.patch.object(hostos, "resolve_command", lambda cmd, env: [cmd[0] + ".cmd", *cmd[1:]])
        with mock.patch.object(hostos, "WINDOWS", True), resolved:
            why = cs.start_problem("pi", {}, self.runner()) or ""
            self.assertIn("pi can't start", why)
            self.assertIn("batch file", why)
            self.assertIn("batch file", cs.start_problem("claude", {}, self.runner()) or "")
        self.assertEqual(self.seen, [("program", None)])  # nothing ran

    def test_claude_on_path_and_other_clients_are_no_problem_and_run_nothing(self):
        self.assertIsNone(cs.start_problem("claude", {"PATH": "/nowhere"}, self.runner()))  # POSIX: argv as it is
        self.assertIsNone(cs.start_problem("codex", {}, self.runner()))
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
