# pyright: basic
"""What a run needs before its first play process for a profile-driven client (pi; research/ovh/pi.md "play.py
wiring patch"): the profile resolved against the CLI flags, the API key in the env, the system text and the bg3
server's full tool list dumped once per run, the tool count each play process must get (pi, claude) and the run
manifest's fields.

    python3 -m unittest runner/test_client_setup.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bg3ai import hostos

from bg3harness import profiles
from bg3harness.profiles import Profile

DEFAULT_MODEL = "opus"  # play.py's --model default (claude)
# The Codex CLI's own ChatGPT login, which a Codex profile reuses (owner, 2026-11-08). Read only: the CLI owns this
# file and its refresh. Only the access token leaves it, for the run's env; the refresh token stays out of the sandbox.
CODEX_LOGIN = Path.home() / ".codex/auth.json"
CODEX_ACCOUNT_CLAIM = "https://api.openai.com/auth"


class SetupRefused(ValueError):
    pass


@dataclass(frozen=True)
class ClientChoice:
    client: str
    model: str
    effort: str | None
    profile: Profile | None = None


def resolve(
    client: str | None,
    profile_path: str | None,
    model: str | None,
    effort: str | None,
    fix_model: str | None = None,
    keeper: bool = False,
) -> ClientChoice:
    """--client/--profile/--model/--effort -> the play client. The profile names the client and the model (a
    different --client or --model is refused); --effort wins over the profile's. pi needs a profile, and plays
    without the memory keeper and the fix-notes model (both would start pi with another model)."""
    if profile_path is None:
        if client == "pi":
            raise SetupRefused("--client pi needs --profile <file.toml> (profiles/*.toml)")
        return ClientChoice(client or "claude", model or DEFAULT_MODEL, effort)
    try:
        prof = profiles.load(Path(profile_path))
    except (OSError, profiles.ProfileError) as e:
        raise SetupRefused(f"--profile {profile_path}: {e}") from None
    if client and client != prof.client:
        raise SetupRefused(f"--client {client} but --profile {profile_path} is a {prof.client} profile")
    if model and model != prof.model:
        raise SetupRefused(f"--model {model} but --profile {profile_path} plays {prof.model}")
    if prof.client == "pi" and keeper:
        raise SetupRefused("--client pi: the memory keeper can't run through pi yet; pass --no-keeper")
    if prof.client == "pi" and fix_model and fix_model != prof.model:
        raise SetupRefused("--client pi plays one model: --fix-model must be the profile's")
    return ClientChoice(prof.client, prof.model, effort or prof.effort, prof)


def session_env(client: str, prof: Profile | None, scenario_run: bool, environ: Mapping[str, str]) -> dict[str, str]:
    """{name: value} to add to the runner's env, which every play process's bg3 server inherits: the prompt
    condition when the operator set none (coaching, i.e. the PACE:/NOTES WINDOW nudges and the kickoff's pace
    pre-flight, in playthroughs and for claude, whose play/CLAUDE.md is rules+coaching; scenario runs of the other
    clients get rules), and the profile's tools_off (a model without image input gets no screenshot tools), so the
    tool count check and the run manifest see the set the server serves."""
    out: dict[str, str] = {}
    if not environ.get("BG3AI_PROMPT_CONDITION"):
        out["BG3AI_PROMPT_CONDITION"] = "rules+coaching" if client == "claude" or not scenario_run else "rules"
    if prof is not None:
        off = profiles.tool_env(prof, environ).get("BG3AI_TOOLS_OFF")
        if off:
            out["BG3AI_TOOLS_OFF"] = off
    return out


def kickoff_pace(client: str, environ: Mapping[str, str]) -> str:
    """The kickoff's pace pre-flight for this client (prompts/assemble.py pace_preflight), or "" when the session's
    condition (BG3AI_PROMPT_CONDITION, default rules) has no coaching."""
    import bg3harness

    if "coaching" not in (environ.get("BG3AI_PROMPT_CONDITION") or "rules").split("+"):
        return ""
    return bg3harness.prompts().pace_preflight(client)


def read_dotenv(path: Path) -> dict[str, str]:
    """KEY=VALUE lines of a .env file (`export ` and quotes allowed, # comments); {} when there is none. UTF-8, a BOM
    allowed (Notepad's "UTF-8 with BOM", Windows PowerShell 5.1's -Encoding UTF8); any other encoding is refused, by
    a line that says how to fix it (QA Q8-01: PowerShell 5.1's > wrote it UTF-16, and bench plan died in a traceback).
    UTF-16 isn't read: a >> onto a UTF-8 file mixes the two, and the panel writes keys back as UTF-8. UTF-16 of plain
    text without a BOM decodes as UTF-8 with a NUL after each character, so a NUL is refused the same way."""
    out: dict[str, str] = {}
    bad = SetupRefused(
        f"{path} is not UTF-8 text (Windows PowerShell's > and >> write UTF-16): save it as UTF-8, e.g. in "
        "Notepad with Save as, Encoding UTF-8"
    )
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return out
    except UnicodeDecodeError:
        raise bad from None
    if "\x00" in text:
        raise bad
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, _, v = ln.removeprefix("export ").partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def codex_token(path: Path) -> str:
    """The access token of the Codex CLI's login in `path`, read and never written. pi sends the token's account claim
    as the account header, so a token for another account than the file's is refused, as are no login and an expired
    token. No refusal names a value, and `from None` keeps the parsed file out of a traceback."""
    try:
        tokens = json.loads(path.read_text(encoding="utf-8"))["tokens"]
        access, account = tokens["access_token"], tokens["account_id"]
        claims = json.loads(base64.urlsafe_b64decode(access.split(".")[1] + "=="))
        claim, expires = claims[CODEX_ACCOUNT_CLAIM]["chatgpt_account_id"], float(claims["exp"])
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise SetupRefused(f"no Codex CLI login in {path}: log in with the Codex CLI") from None
    if claim != account:
        raise SetupRefused(f"the access token in {path} is not for that file's account_id: log in with the Codex CLI")
    if expires <= time.time():
        raise SetupRefused(f"the access token in {path} has expired: run the Codex CLI once, it refreshes its own file")
    return access


def api_key_env(
    prof: Profile | None, environ: Mapping[str, str], dotenv: Path, codex_login: Path = CODEX_LOGIN
) -> dict[str, str]:
    """{name: value} of the profile's API key env var to add to the runner's env: {} when it is set already (or
    the client has no endpoint), else the value from the .env file, else, for a Codex profile, the access token of
    the Codex CLI's login. Missing everywhere: refused. The value is never logged or written: pi's models.json names the
    variable."""
    if prof is None or prof.endpoint is None:
        return {}
    name = prof.endpoint.api_key_env
    if environ.get(name):
        return {}
    value = read_dotenv(dotenv).get(name)
    if not value and prof.endpoint.api == profiles.CODEX_API:
        value = codex_token(codex_login)
    if not value:
        raise SetupRefused(f"{name} (the profile's api_key_env) is set neither in the env nor in {dotenv}")
    return {name: value}


def _dump(args: list[str], repo: Path, env: dict[str, str], run) -> None:
    """tools/pi/dump_server.py with these args, offline in the bridge's env."""
    run(
        ["uv", "run", "--project", str(repo / "bridge"), "python", str(repo / "tools/pi/dump_server.py"), *args],
        check=True,
        capture_output=True,
        timeout=300,
        env=env,
    )


def dump_server(
    system: Path,
    tools: Path,
    instructions: Path,
    repo: Path,
    run=subprocess.run,
    environ: Mapping[str, str] = os.environ,
) -> None:
    """The bg3 server's full tool list, then the system text (D2) and the server's own instructions, offline in the
    bridge's env (tools/pi/dump_server.py). The list leaves the runner's BG3AI_TOOLS* out so it is the whole
    registry; the texts keep the session env (BG3AI_TOOLS*, BG3AI_PROMPT_CONDITION), as the play processes' server
    words them for the tools it serves. environ: the session's env (a bench job's own, LiveRunHost)."""
    env = {k: v for k, v in environ.items() if k not in ("BG3AI_TOOLS", "BG3AI_TOOLS_OFF")}
    _dump(["--tools", str(tools)], repo, env, run)
    _dump(["--system", str(system), "--instructions", str(instructions)], repo, dict(environ), run)


def run_files(
    d: Path,
    client: str,
    seed: int | None,
    timing: str | None,
    repo: Path,
    log: Callable[[str], None],
    dump: Callable[[Path, Path, Path, Path], None] | None = None,
    version: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] = os.environ,
) -> dict[str, Any]:
    """play.py's Options fields every play process of a pi or claude run shares, from the system text, the bg3
    server's tool list and its instructions dumped into the playthrough's dir `d`: pi's system_file, the bg3 tools the
    init must count (claude: its mcp__bg3__* tools), their names and the run manifest's fields. The condition is the
    text the client is served: claude's play/CLAUDE.md is rules+coaching, pi's the server's BG3AI_PROMPT_CONDITION
    (default rules). A condition the prompts don't know leaves the manifest's error instead of its prompt. environ:
    the session's env (its tools and condition; a bench job's own, LiveRunHost); dump: the server dump (dump_server in
    that env)."""
    from bg3harness import run_manifest

    d.mkdir(parents=True, exist_ok=True)
    system, tools, instructions = d / "pi-system.txt", d / "bg3-tools.json", d / "bg3-instructions.txt"
    if dump is None:
        dump_server(system, tools, instructions, repo, environ=environ)
    else:
        dump(system, tools, instructions, repo)
    served = served_tools(tool_names(tools), environ)
    condition = "rules+coaching" if client == "claude" else environ.get("BG3AI_PROMPT_CONDITION", "rules")
    try:
        manifest = run_manifest.manifest_fields(
            client,
            (version or run_manifest.client_version)(client),
            condition,
            served,
            {"game_settings": {"seed": seed}, "timing": timing},
            instructions.read_text(encoding="utf-8"),
            run_manifest.arena_cap(environ),
            run_manifest.arena_turn_order(environ),
        )
        prompt = f"prompt {condition} sha256 {manifest['prompt']['sha256'][:12]}"
    except ValueError as e:
        manifest, prompt = {"condition": condition, "error": str(e)}, f"NO manifest prompt hash: {e}"
    log(
        f"{client}: {len(served)} bg3 tools expected, {prompt}"
        + (f"; system text {system} (sha256 {sha256(system)[:12]})" if client == "pi" else "")
    )
    return {"tools_expected": len(served), "tools_served": tuple(served), "manifest": manifest} | (
        {"system_file": str(system)} if client == "pi" else {}
    )


def container_writable(client, req) -> list[Path]:
    """The dirs a client in the --sandbox container writes (its root is read-only): pi's agent dir and its session
    files (pi_client.sessions_dir, shared by the session's resumes). Other clients write only under HOME."""
    if client.name != "pi":
        return []
    return [client.agent_dir(req), client.sessions_dir(req)]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tool_names(path: Path) -> list[str]:
    """The names in a dumped tools/list."""
    return [t["name"] for t in json.loads(path.read_text(encoding="utf-8"))]


def served_tools(registry: list[str], env: Mapping[str, str]) -> list[str]:
    """The bg3 tools a play process with this session env gets, sorted (the server removes the rest at startup:
    bridge/src/bg3ai/capabilities.py). A registry without the memory group is a server with no memory backend
    installed (the playthrough app registers it): it serves the memory group off, as the server itself has it
    (bg3ai.tools.session). Raises ValueError for an unknown group or name, as the server would."""
    from bg3ai import capabilities

    tools, memory = set(registry), set(capabilities.GROUPS["memory"])
    if not tools & memory:
        tools |= memory
        env = {**env, "BG3AI_TOOLS_OFF": ",".join(filter(None, (env.get("BG3AI_TOOLS_OFF"), "memory")))}
    return sorted(tools - capabilities.disabled(tools, env))


def expected_tools(registry: list[str], env: Mapping[str, str]) -> int:
    """How many bg3 tools a play process with this session env must get (served_tools)."""
    return len(served_tools(registry, env))


def tool_count_problem(got: int | None, expected: int | None, env: Mapping[str, str]) -> str | None:
    """The mcp_failed detail when the init event's tool count isn't the expected one, else None."""
    if expected is None or got is None or got == expected:
        return None
    sel = ", ".join(f"{k}={env[k]}" for k in ("BG3AI_TOOLS", "BG3AI_TOOLS_OFF") if env.get(k)) or "all tools"
    return f"the bg3 MCP server gave {got} tools, expected {expected} ({sel})"


def login_problem(client: str, env: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> str | None:
    """Why the run's client can't start for lack of a login, None when it can or isn't checked. Claude Code: its own
    `claude auth status --json` (no model call, about a second) with the run's env, so the profile's
    CLAUDE_CONFIG_DIR and API key count (an API key is logged in). Other clients: None. QA Q1-20: a bench run on a
    logged-out account launched and loaded the game before the agent exited 'Not logged in'."""
    if client != "claude":
        return None
    cmd = hostos.resolve_command(["claude", "auth", "status", "--json"], env)
    try:
        p = run(cmd, env=dict(env), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"`claude auth status` didn't run: {e}"
    try:
        status = json.loads(p.stdout)
    except ValueError:
        status = None
    logged = status.get("loggedIn") if isinstance(status, dict) else None
    if logged is True:
        return None
    where = env.get("CLAUDE_CONFIG_DIR") or "its default config dir"
    if logged is False:
        return f"Claude Code is not logged in ({where}): run `claude auth login` with that CLAUDE_CONFIG_DIR"
    # nothing of its output: it can name the account (e-mail, organization), and this text reaches run logs and jobs
    return (
        f"`claude auth status` gave no login status (exit {p.returncode}, {where}): run it with that "
        "CLAUDE_CONFIG_DIR to see why"
    )


def start_problem(client: str, env: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> str | None:
    """Why the run's client can't start on this machine, None when it can or isn't checked: its program as the run
    starts it (agent_side.client_argv, which refuses a Windows batch shim), with the run's env. pi:
    `<pi_client.pi_program> --version` (no model call), so a program the OS can't run (Windows: npm's /bin/sh shim,
    WinError 193) or a pi not installed is found before the game launches, not at each attempt's agent start (QA
    Q7-19). claude: found on PATH as a program it can start (its login is login_problem's). Other clients: None."""
    from bg3harness import pi_client
    from bg3harness.runner.agent_side import client_argv

    if client == "claude":
        try:
            client_argv(["claude"], dict(env))
        except OSError as e:
            return f"Claude Code can't start: {e}"
        return None
    if client != "pi":
        return None
    program = pi_client.pi_program(env)
    npm = "npm.cmd" if hostos.WINDOWS else "npm"  # Windows PowerShell's default policy refuses npm's npm.ps1 (QA Q8-02)
    fix = f"in tools/pi run {npm} ci --ignore-scripts, then uv run python -m bg3harness.doctor"
    try:
        cmd = client_argv([*program, "--version"], dict(env))
        p = run(cmd, env=dict(env), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=60)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"pi can't start ({' '.join(program)}): {e}; {fix}"
    if p.returncode != 0:  # nothing of its output: this text reaches run logs and jobs (as login_problem's)
        return f"pi --version exited {p.returncode} ({' '.join(program)}): run it to see why; {fix}"
    return None
