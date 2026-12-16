"""Launch the Windows BG3 build with Norbyte's Script Extender (bg3se): the Windows counterpart of
runner/launch_game.sh, which stays the Linux launcher.

    python -m bg3harness.game.winlaunch [--continue] [--env KEY=VALUE]... [--mod-path DIR]
                                        [--renderer vulkan|dx11] [--via auto|direct|task] [--dry-run]
                                        [-- <extra game args>]
    python -m bg3harness.game.winlaunch stop [--grace S]

It does what launch_game.sh does, with the same exit codes, so bg3harness.game.controller reads it the same way:

- pre-checks: bin/bg3.exe (Vulkan, the default: the same renderer as the native Linux runs) or bin/bg3_dx11.exe;
  bg3se's updater bin/DWrite.dll with bin/ScriptExtenderUpdaterConfig.json pinning one SE build (TargetVersion or
  TargetResourceDigest: an unpinned SE auto-updates under a series); bin/ScriptExtenderSettings.json with
  EnableLuaDebugger on our port; exactly one BG3AI*.pak in the profile's Mods folder, its module in modsettings.lsx
  and its build record (<pak>.json from tools/install_mod.py) matching the pak and the --mod-path tree (default the
  checkout's mod/): bg3se has no loose-folder mod path like BG3LE_MOD_PATH, so the run's mod pin, which hashes that
  tree, describes the pak only through the record (exit 4 otherwise); the pinned game build
  (tools/ci/game_build.py); no BG3 already running; the debugger port free.
- start: bin/<exe> directly with SteamAppId/SteamGameId (the variables Steam sets for a game it launches; the Steam
  API then doesn't relaunch through Steam) and BG3AI_GAME_STAMP, from bin/ as working directory. Starting the
  exe itself skips the Larian launcher (Launcher/LariLauncher.exe is what Steam starts by default; its
  `--skip-launcher` option is for Steam's launch options, PC Gamer 2023:
  https://www.pcgamer.com/baldurs-gate-3-disable-launcher/, read 2026-12-03).
  The game has to appear on the logged-in user's desktop. A process started from an ssh session (OpenSSH for
  Windows) lives in a non-interactive logon session and its windows are never shown, so --via task (the default
  when SSH_CONNECTION is set or the session id is 0) starts it through a one-shot Task Scheduler task created
  with /IT, which runs in the interactive session of the user who is logged on
  (https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/schtasks-create, read
  2026-12-03). --via direct starts it as a child (a terminal on the desktop).
- then: finds the game's pid (a new bg3.exe/bg3_dx11.exe started after the launch), records it in
  runtime/game.pid and runtime/game-<stamp>.json (pid + create time + exe), waits for the debugger port, and stays
  in the foreground until the game exits, exiting with its status. Ctrl-C / Ctrl-Break / `stop` close it cleanly:
  WM_CLOSE to its windows, then TerminateProcess after the grace, only for the pid this launcher recorded (same
  exe name and create time), never a user's own BG3.

Exit codes (launch_game.sh's meanings): 1 an error or refusal, 4 the script extender is missing or not pinned
(the "stale extender" refusal; BG3AI_ALLOW_UNPINNED_SE=1 launches anyway) or the pak isn't the --mod-path tree's,
5 no interactive desktop session to show the game on, 6 the installed game build is not the pinned one
(BG3AI_ALLOW_OTHER_BUILD=1 launches anyway); else the game's own exit status.

Environment: BG3_DIR (game dir), BG3AI_PROFILE_DIR (Larian profile, default %LOCALAPPDATA%\\Larian
Studios\\Baldur's Gate 3), BG3AI_RUNTIME, BG3AI_LAUNCH_STAMP, BG3LE_DEBUG_PORT (default 9998), BG3AI_RENDERER,
BG3AI_LAUNCH_VIA, BG3AI_ALLOW_UNPINNED_SE, BG3AI_ALLOW_OTHER_BUILD.

Everything that touches Windows goes through WinOps (Win32Ops on Windows), so the logic is tested on Linux with a
fake (packages/harness/tests/test_winlaunch.py).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from bg3ai import hostos

REPO = Path(__file__).resolve().parents[5]
APPID = "1086940"
MOD_UUID = "65734c81-edd1-4b6f-b10e-663fec0e768e"  # mod/Mods/BG3AI/meta.lsx
MOD_NAME = "BG3AI"
EXES = {"vulkan": "bg3.exe", "dx11": "bg3_dx11.exe"}
GAME_NAMES = frozenset(EXES.values())
LAUNCHER_NAME = "lariLauncher.exe".lower()  # Larian's launcher: Steam started the game itself (args and env lost)

EXIT_ERROR, EXIT_STALE_SE, EXIT_NO_SESSION, EXIT_OTHER_BUILD = 1, 4, 5, 6
FIND_PID_S = 60.0  # how long the game's process may take to appear after the start
PORT_WAIT_S = 240.0  # bg3se opens the debugger port when its client context starts (a few s to minutes in)
STOP_GRACE_S = 20.0
FILETIME_EPOCH_S = 11644473600.0  # a Windows creation time counts 100 ns from 1601-01-01


class LaunchError(Exception):
    def __init__(self, msg: str, code: int = EXIT_ERROR):
        super().__init__(msg)
        self.code = code


@dataclass(frozen=True)
class Proc:
    pid: int
    name: str  # image name, e.g. bg3.exe
    create_time: float  # epoch seconds (0.0 when it could not be read)


class WinOps(Protocol):
    """The Windows calls the launcher makes (Win32Ops for real; a fake in the tests)."""

    def processes(self, names: Collection[str]) -> list[Proc]:
        """The running processes whose image name (lower case) is one of names."""
        ...

    def wait(self, pid: int, timeout: float | None) -> int | None:
        """The exit status once `pid` has exited within `timeout` s (None = still running)."""
        ...

    def close_windows(self, pid: int) -> int:
        """Post WM_CLOSE to the process's top-level windows; how many were sent."""
        ...

    def terminate(self, pid: int, code: int = 1) -> bool: ...
    def run(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]: ...
    def spawn(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int: ...
    def port_open(self, port: int) -> bool: ...
    def session_id(self) -> int | None: ...
    def account(self) -> str | None: ...
    def now(self) -> float: ...
    def sleep(self, s: float) -> None: ...


# ---- paths and pre-checks ----


def launch_script(repo: Path, platform: str = sys.platform, scripts: Path | None = None) -> Path:
    """What the runner execs to launch the game (GameHost.launch_sh): runner/launch_game.sh on Linux; on Windows this
    module's console script, `bg3harness-winlaunch.exe` next to the venv's python (a real exe, so a Ctrl-Break
    reaches the launcher without a batch file's "Terminate batch job?" prompt)."""
    if platform == "win32":
        return (scripts or Path(sys.executable).parent) / "bg3harness-winlaunch.exe"
    return repo / "runner" / "launch_game.sh"


def game_dir(env: Mapping[str, str]) -> Path:
    if env.get("BG3_DIR") or env.get("BG3AI_GAME_DIR"):
        return Path(env.get("BG3_DIR") or env["BG3AI_GAME_DIR"])
    from bg3harness import steam_paths

    return steam_paths.game_dir(env)


@dataclass
class Checks:
    errors: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])  # (exit code, message): refuse
    warnings: list[str] = field(default_factory=list[str])

    def refuse(self, code: int, msg: str) -> None:
        self.errors.append((code, msg))


def _read_json(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None  # pyright: ignore[reportUnknownVariableType]


def check_extender(bin_dir: Path, port: int, env: Mapping[str, str], c: Checks) -> None:
    """bg3se's updater DLL, its pin and the debugger setting (docs/WINDOWS.md section 2)."""
    if not (bin_dir / "DWrite.dll").is_file():
        c.refuse(EXIT_STALE_SE, f"no script extender: {bin_dir / 'DWrite.dll'} is missing (bg3se's updater DLL)")
    upd_path = bin_dir / "ScriptExtenderUpdaterConfig.json"
    upd = _read_json(upd_path)
    pinned = upd is not None and any(
        isinstance(upd.get(k), str) and upd[k] for k in ("TargetVersion", "TargetResourceDigest")
    )
    if not pinned:
        why = (
            f"{upd_path} is missing or unreadable"
            if upd is None
            else (f"{upd_path} pins no build (no TargetVersion or TargetResourceDigest)")
        )
        if env.get("BG3AI_ALLOW_UNPINNED_SE") == "1":
            c.warnings.append(f"WARNING !!! unpinned script extender (BG3AI_ALLOW_UNPINNED_SE=1): {why} !!!")
        else:
            c.refuse(
                EXIT_STALE_SE,
                f"script extender not pinned: {why}; bg3se auto-updates under a series "
                "(BG3AI_ALLOW_UNPINNED_SE=1 launches anyway)",
            )
    elif upd is not None and upd.get("DisableUpdates") is not True:
        c.warnings.append(f"{upd_path}: DisableUpdates is not true (the updater still checks the channel at launch)")
    set_path = bin_dir / "ScriptExtenderSettings.json"
    st = _read_json(set_path)
    if st is None:
        c.refuse(EXIT_ERROR, f'{set_path} is missing or unreadable: it must set "EnableLuaDebugger": true')
        return
    if st.get("EnableLuaDebugger") is not True:
        c.refuse(EXIT_ERROR, f"{set_path}: EnableLuaDebugger is not true (the bridge talks to bg3se's Lua debugger)")
    want = st.get("LuaDebuggerPort", 9998)
    if want != port:
        c.refuse(EXIT_ERROR, f"{set_path}: LuaDebuggerPort is {want}, the bridge uses {port} (BG3LE_DEBUG_PORT)")
    if st.get("SendCrashReports", True) is not False:
        c.warnings.append(f"{set_path}: SendCrashReports is not false (bg3se uploads minidumps to its server)")


def mod_digest(tree: Path) -> str | None:
    """The mod pin of a mod tree: bg3harness.pins.tree_digest over runner.codewatch.mod_tree_hashes (what a run's
    pins.mod.sha1 hashes in runtime/mod-live); None for an empty or missing tree."""
    from bg3harness import pins
    from bg3harness.runner import codewatch

    hashes = codewatch.mod_tree_hashes(tree)
    return pins.tree_digest(hashes) if hashes else None


def check_pak_record(pak: Path, mod_tree: Path, c: Checks) -> None:
    """The pak is the one built from mod_tree: tools/install_mod.py writes <pak>.json = {"mod_sha1": the packed files'
    tree digest, "pak_sha256": the pak's sha256}. Refused (exit 4, as a stale extender: rebuild, don't retry) when the
    record is missing, the pak changed since, or the digest isn't mod_tree's, since the run's mod pin hashes mod_tree
    while bg3se runs the pak."""
    fix = "rebuild and reinstall it from this checkout: uv run tools/install_mod.py"
    rec = _read_json(pak.with_name(pak.name + ".json"))
    if rec is None:
        c.refuse(
            EXIT_STALE_SE, f"{pak} has no build record {pak.name}.json, so the run's mod pin can't be tied to it; {fix}"
        )
        return
    sha = hashlib.sha256(pak.read_bytes()).hexdigest()
    if rec.get("pak_sha256") != sha:
        c.refuse(
            EXIT_STALE_SE,
            f"{pak} is not the pak its record {pak.name}.json describes (sha256 {sha[:12]}, "
            f"recorded {str(rec.get('pak_sha256'))[:12]}); {fix}",
        )
        return
    want = mod_digest(mod_tree)
    if rec.get("mod_sha1") != want:
        c.refuse(
            EXIT_STALE_SE,
            f"{pak} was built from another mod tree (mod_sha1 {str(rec.get('mod_sha1'))[:12]}) "
            f"than {mod_tree} ({str(want)[:12]}), which the run's mod pin hashes; {fix}",
        )


FIRST_START = ("; the game has not run here yet: `uv run python -m bg3harness.game.winlaunch --first-start` starts "
               "it once without the mod so it writes that file, then run tools/install_mod.py")  # fmt: skip


def check_mod(profile: Path, c: Checks, mod_tree: Path | None = None) -> None:
    """Our mod as a real module: one BG3AI*.pak in <profile>/Mods, its UUID in modsettings.lsx and, with mod_tree,
    its build record matching that tree (check_pak_record)."""
    mods = profile / "Mods"
    paks = (
        sorted(p.name for p in mods.glob("*.pak") if p.name.lower().startswith(MOD_NAME.lower()))
        if (mods.is_dir())
        else []
    )
    if not paks:
        c.refuse(EXIT_ERROR, f"our mod is not installed: no {MOD_NAME}*.pak in {mods}")
    elif len(paks) > 1:  # same module UUID in each: which one bg3se loads is not defined
        c.refuse(
            EXIT_ERROR,
            f"{len(paks)} {MOD_NAME} paks in {mods} ({', '.join(paks)}): bg3se loads one of them "
            "and which one is not defined; keep one (tools/install_mod.py installs BG3AI.pak)",
        )
    elif mod_tree is not None:
        check_pak_record(mods / paks[0], mod_tree, c)
    settings = profile / "PlayerProfiles" / "Public" / "modsettings.lsx"
    try:
        text = settings.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        text = ""
    if MOD_UUID not in text:
        # Windows walk 1216: no modsettings.lsx means the game never ran here (Larian's launcher, Steam's start, needs
        # the .NET 6 Desktop Runtime), and install_mod.py needs that file
        first = "" if settings.is_file() else FIRST_START
        c.refuse(EXIT_ERROR, f"our mod is not enabled: {settings} has no module {MOD_UUID} ({MOD_NAME}){first}")


BuildCheck = Callable[[Path], tuple[int, str]]


def game_build_check(game: Path) -> tuple[int, str]:
    """tools/ci/game_build.py --game <game>: (its exit code, its verdict line)."""
    r = subprocess.run([sys.executable, str(REPO / "tools" / "ci" / "game_build.py"), "--game", str(game)],
                       capture_output=True, text=True, encoding="utf-8", check=False)  # fmt: skip
    return r.returncode, (r.stdout.strip() or r.stderr.strip())


def check_build(game: Path, env: Mapping[str, str], build: BuildCheck, c: Checks) -> None:
    rc, line = build(game)
    if rc == 1 and line:  # its verdict (a Python error also exits 1, printing nothing on stdout)
        if env.get("BG3AI_ALLOW_OTHER_BUILD") == "1":
            c.warnings.append(f"WARNING !!! launching ANOTHER GAME BUILD (BG3AI_ALLOW_OTHER_BUILD=1): {line} !!!")
        else:
            c.refuse(
                EXIT_OTHER_BUILD,
                f"{line}; the mod was verified on the pinned build only (BG3AI_ALLOW_OTHER_BUILD=1 launches anyway)",
            )
    elif rc != 0:
        c.warnings.append(f"game build: {line or f'tools/ci/game_build.py failed (exit {rc})'}")


def precheck(game: Path, exe: str, profile: Path, port: int, env: Mapping[str, str], ops: WinOps,
             build: BuildCheck, mod_tree: Path | None = None, first_start: bool = False) -> Checks:  # fmt: skip
    c = Checks()
    bin_dir = game / "bin"
    if not (bin_dir / exe).is_file():
        other = " (bin/bg3 is the Linux build: Steam must install the Windows files)" if (bin_dir / "bg3").is_file() \
            else ""  # fmt: skip
        c.refuse(EXIT_ERROR, f"no Windows game binary at {bin_dir / exe}{other}")
        return c
    check_extender(bin_dir, port, env, c)
    settings = profile / "PlayerProfiles" / "Public" / "modsettings.lsx"
    if not first_start:
        check_mod(profile, c, mod_tree)
    elif settings.is_file():  # once the game wrote it, no start goes without the mod
        c.refuse(EXIT_ERROR, f"--first-start: {settings} already exists, so the game has run here: install the mod "
                             "with tools/install_mod.py and start without --first-start")  # fmt: skip
    else:
        c.warnings.append(f"first start without the mod: the game writes {settings}; then run tools/install_mod.py")
    check_build(game, env, build, c)
    running = ops.processes(GAME_NAMES)
    if running:
        c.refuse(
            EXIT_ERROR,
            f"a BG3 is already running (pid {', '.join(str(p.pid) for p in running)}); it is never "
            "touched by the launcher: close it first",
        )
    if ops.port_open(port):
        c.refuse(EXIT_ERROR, f"port {port} is already in use (another game instance?)")
    return c


# ---- the start ----


def cmd_quote(arg: str) -> str:
    """One argument for a cmd.exe line: quoted when it has a space or a cmd metacharacter; `"` refused."""
    if '"' in arg:
        raise LaunchError(f"an argument can't contain a double quote: {arg!r}")
    arg = arg.replace("%", "%%")
    return f'"{arg}"' if not arg or re.search(r"[\s&|<>^(),;=]", arg) else arg


def wrapper_cmd(bin_dir: Path, exe: str, args: Sequence[str], env: Mapping[str, str]) -> str:
    """The .cmd a scheduled task runs: the game's environment, cwd bin/, then `start` the exe (detached)."""
    lines = ["@echo off"]
    for k, v in env.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) or '"' in v or "\n" in v:
            raise LaunchError(f"can't pass {k}={v!r} through a .cmd file")
        lines.append(f'set "{k}={v.replace("%", "%%")}"')
    lines.append(f"cd /d {cmd_quote(str(bin_dir))}")
    lines.append(" ".join(["start", '""', cmd_quote(str(bin_dir / exe)), *(cmd_quote(a) for a in args)]))
    return "\r\n".join(lines) + "\r\n"


def task_user(env: Mapping[str, str], account: str | None = None) -> str:
    """The /RU account of the desktop task: this process's own account from its token (`account`, "PC\\user" on a
    workgroup machine), else %USERDOMAIN%\\%USERNAME%. From ssh %USERDOMAIN% is WORKGROUP, which schtasks can't map to
    an account (QA Q1-11: "No mapping between account names and security IDs was done")."""
    if account:
        return account
    user = env.get("USERNAME") or ""
    dom = env.get("USERDOMAIN") or ""
    return f"{dom}\\{user}" if dom and user else user


def schtasks_create(name: str, cmd_file: Path, user: str) -> list[str]:
    """A one-shot task in the logged-on user's interactive session (/IT; no stored password). /SC ONCE /ST 00:00 only
    satisfies the syntax: the task is started by /Run, never by its trigger."""
    argv = ["schtasks", "/Create", "/F", "/TN", name, "/TR", f'"{cmd_file}"', "/SC", "ONCE", "/ST", "00:00", "/IT"]
    return argv + (["/RU", user] if user else [])


def want_task(via: str, env: Mapping[str, str], ops: WinOps) -> bool:
    if via in ("task", "direct"):
        return via == "task"
    return bool(env.get("SSH_CONNECTION") or env.get("SSH_CLIENT")) or ops.session_id() == 0


def find_game(ops: WinOps, before: set[int], exe: str, since: float, timeout: float = FIND_PID_S) -> Proc | None:
    """The game's process: an `exe` that wasn't running before the launch and started after `since`."""
    end = ops.now() + timeout
    while True:
        for p in ops.processes((exe,)):
            if p.pid not in before and (not p.create_time or p.create_time >= since - 2):
                return p
        if ops.now() >= end:
            return None
        ops.sleep(0.5)


@dataclass
class Launch:
    game: Path
    exe: str
    args: list[str]
    env: dict[str, str]  # the game's extra environment
    stamp: str
    runtime: Path
    port: int
    task: bool

    @property
    def bin_dir(self) -> Path:
        return self.game / "bin"

    @property
    def task_name(self) -> str:
        return f"bg3ai-launch-{self.stamp}"

    @property
    def cmd_file(self) -> Path:
        return self.runtime / f"launch-{self.stamp}.cmd"

    @property
    def record(self) -> Path:
        return self.runtime / f"game-{self.stamp}.json"


def start(lc: Launch, ops: WinOps, host_env: Mapping[str, str], log: Callable[[str], None]) -> Proc:
    """Start the game (directly, or through the one-shot task) and return its process."""
    before = {p.pid for p in ops.processes((lc.exe,))}
    t0 = ops.now()
    if lc.task:
        lc.cmd_file.write_text(wrapper_cmd(lc.bin_dir, lc.exe, lc.args, lc.env), encoding="utf-8")
        create = schtasks_create(lc.task_name, lc.cmd_file, task_user(host_env, ops.account()))
        r = ops.run(create)
        if r.returncode != 0:
            raise LaunchError(
                f"schtasks /Create failed ({r.returncode}): {(r.stderr or r.stdout).strip()}", EXIT_NO_SESSION
            )
        try:
            r = ops.run(["schtasks", "/Run", "/TN", lc.task_name])
            if r.returncode != 0:
                raise LaunchError(
                    f"schtasks /Run failed ({r.returncode}): {(r.stderr or r.stdout).strip()}; is "
                    "the user logged on to the desktop?",
                    EXIT_NO_SESSION,
                )
            log(f"started through scheduled task {lc.task_name} (interactive session)")
            proc = find_game(ops, before, lc.exe, t0)
        finally:
            ops.run(["schtasks", "/Delete", "/TN", lc.task_name, "/F"])
    else:
        argv = [str(lc.bin_dir / lc.exe), *lc.args]
        ops.spawn(argv, lc.bin_dir, {**host_env, **lc.env})
        log("started directly (this session's desktop)")
        proc = find_game(ops, before, lc.exe, t0)
    if proc is None:
        launcher = [p.pid for p in ops.processes((LAUNCHER_NAME,)) if p.pid not in before]
        hint = (
            (
                f"; Larian's launcher started instead (pid {launcher[0]}): Steam relaunched the game itself, so "
                "the arguments and environment were lost"
            )
            if launcher
            else ""
        )
        why = "no interactive desktop session shows it?" if lc.task else "did it exit at once?"
        raise LaunchError(f"no new {lc.exe} within {FIND_PID_S:.0f} s ({why}){hint}")
    return proc


# ---- running and stopping ----


def write_record(lc: Launch, proc: Proc) -> None:
    rec = {"pid": proc.pid, "create_time": proc.create_time, "exe": proc.name, "stamp": lc.stamp,
           "port": lc.port, "via": "task" if lc.task else "direct"}  # fmt: skip
    lc.record.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    (lc.runtime / "game.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
    (lc.runtime / "game-current.json").write_text(json.dumps(rec) + "\n", encoding="utf-8")


def sanity_written(d: Path) -> str:
    """When the game last wrote its ModCrashSanityCheck folder (the newest mtime of it and what it holds), local time:
    the start that removes one says when it appeared, so a stop that left one can be told from a later crash (QA
    Q1-29 live: a folder appeared after a clean stop, when is unknown)."""
    times = [d.stat().st_mtime] + [p.stat().st_mtime for p in d.rglob("*")]
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(max(times)))


LEFT_AT_STOP = (
    ": the game left it at this stop (it removes the folder itself only once the main menu has loaded the mods, after"
    ' "Press any key"), and while it exists the next start from Steam loads no mods'
)


def remove_sanity(env: Mapping[str, str], log: Callable[[str], None], why: str = "") -> None:
    """Remove the ModCrashSanityCheck folder if one is there, logged with when it was last written (and why). The
    game creates it at start and removes it once the main menu has loaded the mods; a killed run, or a stop before
    that (at the title screen, even a clean one: QA round 2 Q1r2-01, 2026-12-04), leaves it behind."""
    sanity = hostos.profile_dir(env) / "ModCrashSanityCheck"
    if sanity.is_dir() and not sanity.is_symlink():
        written = sanity_written(sanity)
        shutil.rmtree(sanity)
        log(f"removed {sanity} (last written {written}){why}")


def ours(ops: WinOps, rec: Mapping[str, object]) -> Proc | None:
    """The recorded game process if it is still that process (same pid, image name and create time)."""
    for p in ops.processes((str(rec.get("exe", "")).lower(),)):
        if p.pid == rec.get("pid"):
            want = rec.get("create_time")
            if isinstance(want, (int, float)) and want and p.create_time and abs(p.create_time - want) > 1:
                return None  # a reused pid
            return p
    return None


def close_via_task(ops: WinOps, pid: int, env: Mapping[str, str]) -> int:
    """WM_CLOSE from the desktop session: a one-shot /IT task running `taskkill /PID <pid>` (no /F). From ssh the
    windows of the desktop are out of reach (EnumWindows sees only the caller's desktop, and a plain taskkill there is
    refused: live 2026-12-03). 1 when the task ran. A task that can't be made or run is a LaunchError with schtasks'
    own error: a TerminateProcess from here would skip the game's clean exit and leave bg3se's ModCrashSanityCheck
    behind, so the next start loads no mods (QA Q1-29)."""
    name = f"bg3ai-stop-{pid}"
    user = task_user(env, ops.account())
    create = ["schtasks", "/Create", "/F", "/TN", name, "/TR", f"taskkill /PID {pid}", "/SC", "ONCE", "/ST", "00:00",
              "/IT"] + (["/RU", user] if user else [])  # fmt: skip
    r = ops.run(create)
    try:
        if r.returncode == 0:
            r = ops.run(["schtasks", "/Run", "/TN", name])
        if r.returncode != 0:
            raise LaunchError(
                f"can't close the game from this session (not the desktop): schtasks failed ({r.returncode}): "
                f"{(r.stderr or r.stdout).strip()}; run `python -m bg3harness.game.winlaunch stop` from a terminal on "
                "the desktop"
            )
        return 1
    finally:
        ops.run(["schtasks", "/Delete", "/TN", name, "/F"])


def stop_game(ops: WinOps, rec: Mapping[str, object], grace: float, log: Callable[[str], None],
              close: Callable[[int], int] | None = None) -> int | None:  # fmt: skip
    """Close the recorded game: WM_CLOSE (`close`, default ops.close_windows: this desktop's windows), then
    TerminateProcess after `grace` s. Its exit status (None: not ours or already gone)."""
    p = ours(ops, rec)
    if p is None:
        log(f"not stopping pid {rec.get('pid')}: not the game this launcher started (gone, or a reused pid)")
        return None
    n = (close or ops.close_windows)(p.pid)
    log(f"asked pid {p.pid} to close ({n} window(s) / task)")
    rc = ops.wait(p.pid, grace) if n else None
    if rc is None:
        log(f"pid {p.pid} still running{f' {grace:g} s after WM_CLOSE' if n else ''}; terminating it")
        ops.terminate(p.pid)
        rc = ops.wait(p.pid, 15.0)
        if rc is None:
            raise LaunchError(f"pid {p.pid} survives TerminateProcess")
    return rc


def wait_port(ops: WinOps, pid: int, port: int, timeout: float, log: Callable[[str], None]) -> bool:
    end = ops.now() + timeout
    while ops.now() < end:
        if ops.wait(pid, 0) is not None:
            return False
        if ops.port_open(port):
            log(f"bg3se debugger listening on 127.0.0.1:{port}")
            return True
        ops.sleep(1.0)
    log(
        f"warning: no debugger on 127.0.0.1:{port} after {timeout:.0f} s (EnableLuaDebugger, or the extender "
        "did not load: see its log)"
    )
    return False


# ---- CLI ----


def parse(argv: Sequence[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="python -m bg3harness.game.winlaunch", description="Launch the Windows BG3 build with bg3se."
    )
    ap.add_argument(
        "--load",
        metavar="SAVE",
        help="refused: -loadSaveGame starts the save without BG3AI under bg3se; "
        "start to the main menu and load the save from its Load page (the harness does)",
    )
    ap.add_argument("--continue", dest="cont", action="store_true", help="-continueGame")
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="extra game environment")
    ap.add_argument(
        "--mod-path",
        help="the mod tree the installed pak must be built from (default: the checkout's "
        "mod/; the runner passes runtime/mod-live, which its mod pin hashes); bg3se loads the .pak",
    )
    ap.add_argument(
        "--first-start",
        action="store_true",
        help="start the game once without the mod, so it writes modsettings.lsx (which tools/install_mod.py needs); "
        "refused once that file exists",
    )
    ap.add_argument("--renderer", choices=sorted(EXES), default=None)
    ap.add_argument("--via", choices=("auto", "direct", "task"), default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-bg3le", action="store_true", help=argparse.SUPPRESS)  # launch_game.sh options a runner
    ap.add_argument("--no-input-shim", action="store_true", help=argparse.SUPPRESS)  # may pass: no-ops here
    ap.add_argument("extra", nargs="*", help="extra game arguments (after --)")
    return ap.parse_args(list(argv))


def plan(a: argparse.Namespace, env: Mapping[str, str], ops: WinOps) -> Launch:
    for kv in a.env:
        if "=" not in kv:
            raise LaunchError(f"--env expects KEY=VALUE, got {kv!r}")
    renderer = a.renderer or env.get("BG3AI_RENDERER") or "vulkan"
    if renderer not in EXES:
        raise LaunchError(f"BG3AI_RENDERER must be one of {sorted(EXES)}, not {renderer!r}")
    if a.load or "-loadSaveGame" in a.extra:
        # QA Q4-06 / F-live W27: a save loaded by -loadSaveGame starts without BG3AI under bg3se; one loaded from the
        # main menu keeps it (the game's Mod Verification box, then Start Game).
        raise LaunchError(
            "-loadSaveGame (--load) is refused on Windows: under bg3se the save starts without the "
            "BG3AI mod. Start the game to the main menu and load the save from the main menu's Load page "
            "(the harness does this: its game controller and the bridge's load_game)"
        )
    args = (["-continueGame"] if a.cont else []) + list(a.extra)
    stamp = env.get("BG3AI_LAUNCH_STAMP") or f"{datetime.now():%Y%m%d-%H%M%S}"
    port = int(env.get("BG3LE_DEBUG_PORT", "9998"))
    game_env = {"SteamAppId": APPID, "SteamGameId": APPID, "BG3AI_GAME_STAMP": stamp}
    game_env.update(kv.split("=", 1) for kv in a.env)
    runtime = Path(env.get("BG3AI_RUNTIME") or REPO / "runtime")
    via = a.via or env.get("BG3AI_LAUNCH_VIA") or "auto"
    return Launch(game_dir(env), EXES[renderer], args, game_env, stamp, runtime, port, want_task(via, env, ops))


def run(argv: Sequence[str], env: Mapping[str, str], ops: WinOps, build: BuildCheck = game_build_check,
        out: Callable[[str], None] | None = None) -> int:  # fmt: skip
    def log(msg: str) -> None:
        if out is not None:
            out(f"winlaunch: {msg}")
        else:
            print(f"winlaunch: {msg}", file=sys.stderr, flush=True)

    try:
        if list(argv[:1]) == ["stop"]:
            return cmd_stop(argv[1:], env, ops, log)
        a = parse(argv)
        lc = plan(a, env, ops)
        mod_tree = Path(a.mod_path) if a.mod_path else REPO / "mod"  # the tree the pak's build record must match
        c = precheck(lc.game, lc.exe, hostos.profile_dir(env), lc.port, env, ops, build, mod_tree, a.first_start)
        for w in c.warnings:
            log(f"warning: {w}")
        hard = [e for e in c.errors if e[0] in (EXIT_STALE_SE, EXIT_OTHER_BUILD)]
        if c.errors and (not a.dry_run or hard):  # like launch_game.sh: pin refusals also with --dry-run
            code = (hard or c.errors)[0][0]
            for _, m in c.errors:
                log(f"REFUSING TO LAUNCH: {m}")
            return code
        for _, m in c.errors:
            log(f"warning (dry run): {m}")
        if a.dry_run:
            log(f"via: {'scheduled task (interactive session)' if lc.task else 'direct'}")
            if lc.task:
                print(" ".join(schtasks_create(lc.task_name, lc.cmd_file, task_user(env, ops.account()))))
                print(wrapper_cmd(lc.bin_dir, lc.exe, lc.args, lc.env), end="")
            else:
                print(f"cd {lc.bin_dir}")
                print(" ".join(cmd_quote(x) for x in [str(lc.bin_dir / lc.exe), *lc.args]))
            return 0
        (lc.runtime / "logs").mkdir(parents=True, exist_ok=True)
        remove_sanity(env, log)
        proc = start(lc, ops, env, log)
        write_record(lc, proc)
        log(f"started (pid {proc.pid}, {proc.name}); record {lc.record}")
        return supervise(lc, proc, ops, env, log, closer(ops, env, lc.task))
    except LaunchError as e:
        log(f"REFUSING TO LAUNCH: {e}" if e.code in (EXIT_STALE_SE, EXIT_OTHER_BUILD) else f"error: {e}")
        return e.code


def closer(ops: WinOps, env: Mapping[str, str], remote: bool) -> Callable[[int], int]:
    """How to post WM_CLOSE: directly on this desktop, or through a task when this process is not on it."""
    return (lambda pid: close_via_task(ops, pid, env)) if remote else ops.close_windows


@contextlib.contextmanager
def stops_ignored() -> Generator[None]:
    """SIGINT, SIGBREAK (Windows) and SIGTERM ignored inside, the previous handlers back after."""
    sigs = [s for s in (signal.SIGINT, getattr(signal, "SIGBREAK", None), signal.SIGTERM) if s is not None]
    before = {s: signal.signal(s, signal.SIG_IGN) for s in sigs}
    try:
        yield
    finally:
        for s, h in before.items():
            signal.signal(s, h)


# Windows exit codes that are NTSTATUS values (>= 0x80000000), named (ntstatus.h)
NTSTATUS = {
    0xC000013A: "STATUS_CONTROL_C_EXIT: closed by a Ctrl-C or close event, not a crash",
    0xC0000005: "STATUS_ACCESS_VIOLATION: a crash",
    0xC0000409: "STATUS_STACK_BUFFER_OVERRUN: a crash (fail-fast)",
}


def exit_status(rc: int) -> str:
    """'status N' for an ordinary exit code; an NTSTATUS in hex with its name when known (QA Q1-18: a clean stop read
    'status 3221225786', which looks like a crash code)."""
    u = rc & 0xFFFFFFFF
    if u < 0x80000000:
        return f"status {rc}"
    name = NTSTATUS.get(u)
    return f"status 0x{u:08X}" + (f", {name}" if name else "")


def supervise(lc: Launch, proc: Proc, ops: WinOps, env: Mapping[str, str], log: Callable[[str], None],
              close: Callable[[int], int] | None = None) -> int:  # fmt: skip
    """Wait for the port, then for the game's exit; a stop request (Ctrl-C/Ctrl-Break/SIGTERM) closes it, and the
    ModCrashSanityCheck folder that stop left behind is removed."""
    rec = json.loads(lc.record.read_text(encoding="utf-8"))
    stopped = False
    try:
        wait_port(ops, proc.pid, lc.port, PORT_WAIT_S, log)
        while (rc := ops.wait(proc.pid, 1.0)) is None:
            pass
    except KeyboardInterrupt:
        log("stop requested: closing the game")
        with stops_ignored():  # a second Ctrl-C during the grace would leave a game that ignores WM_CLOSE running
            rc = stop_game(ops, rec, STOP_GRACE_S, log, close)
        stopped = rc is not None
        rc = 1 if rc is None else rc
    log(f"game exited ({exit_status(rc)})")
    if stopped:
        remove_sanity(env, log, LEFT_AT_STOP)
    return rc


def current_record(env: Mapping[str, str]) -> tuple[Path, dict[str, object] | None]:
    """(runtime/game-current.json, its record: the game the last launch started) ; None when there is none."""
    cur = Path(env.get("BG3AI_RUNTIME") or REPO / "runtime") / "game-current.json"
    try:
        rec = json.loads(cur.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cur, None
    return cur, rec if isinstance(rec, dict) else None  # pyright: ignore[reportUnknownVariableType]


def harness_pids(env: Mapping[str, str], ops: WinOps) -> list[int]:
    """The game this harness launched, if it still runs (bg3harness.game.io's pids_of_game on Windows): the
    recorded pid with the same image name and create time; a user's own BG3 never."""
    p = ours(ops, rec) if (rec := current_record(env)[1]) else None
    return [p.pid] if p else []


def cmd_stop(argv: Sequence[str], env: Mapping[str, str], ops: WinOps, log: Callable[[str], None]) -> int:
    ap = argparse.ArgumentParser(prog="python -m bg3harness.game.winlaunch stop")
    ap.add_argument("--grace", type=float, default=STOP_GRACE_S)
    a = ap.parse_args(list(argv))
    cur, rec = current_record(env)
    if rec is None:
        log(f"nothing to stop: no record {cur}")
        return 0
    rc = stop_game(ops, rec, a.grace, log, closer(ops, env, want_task("auto", env, ops)))
    if rc is not None:
        log(f"game exited ({exit_status(rc)})")
        remove_sanity(env, log, LEFT_AT_STOP)
    return 0


class Win32Ops:
    """The real Windows calls (bg3ai.win32: ctypes, nothing to install; processes: bg3ai.hostos)."""

    def __init__(self) -> None:
        from bg3ai import win32  # every call raises OSError off Windows

        self.w = win32

    def processes(self, names: Collection[str]) -> list[Proc]:
        out: list[Proc] = []
        for name in names:
            for pid, _mb in hostos.windows_processes((name,)):
                created = hostos.start_time(pid)  # 100 ns since 1601; None: gone since the listing
                out.append(Proc(pid, name, created / 1e7 - FILETIME_EPOCH_S if created else 0.0))
        return out

    def wait(self, pid: int, timeout: float | None) -> int | None:
        return self.w.wait(pid, timeout)

    def close_windows(self, pid: int) -> int:
        return self.w.close_windows(pid)

    def terminate(self, pid: int, code: int = 1) -> bool:
        return self.w.terminate(pid, code)

    def run(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        # schtasks and the other console tools write the OEM code page (localized messages): read, not decoded strictly
        return subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                              check=False)  # fmt: skip

    def spawn(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
        flags = 0x00000200 | 0x00000008  # CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
        return subprocess.Popen(list(argv), cwd=cwd, env=dict(env), creationflags=flags,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL).pid  # fmt: skip

    def port_open(self, port: int) -> bool:
        with socket.socket() as s:
            s.settimeout(0.5)
            return s.connect_ex(("127.0.0.1", port)) == 0

    def session_id(self) -> int | None:
        return self.w.session_id()

    def account(self) -> str | None:
        return self.w.account_name()

    def now(self) -> float:
        return time.time()

    def sleep(self, s: float) -> None:
        time.sleep(s)


def main(argv: Sequence[str] | None = None) -> int:
    brk: int | None = getattr(signal, "SIGBREAK", None)  # Windows: Ctrl-Break, a console's soft stop
    if brk is not None:
        signal.signal(brk, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    return run(sys.argv[1:] if argv is None else argv, os.environ, Win32Ops())


if __name__ == "__main__":
    sys.exit(main())
