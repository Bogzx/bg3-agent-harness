"""What differs between the host OSes, behind one small API (Linux/POSIX and Windows).

File locks: `lock(f, blocking=)` / `unlock(f)` take an open file object or a descriptor. POSIX: `fcntl.flock`
(whole file, advisory, released when the descriptor closes). Windows: `msvcrt.locking` on one byte at LOCK_OFFSET,
far past anything our lock files hold, so other processes can still read the pid a holder wrote there (Windows
byte-range locks are mandatory). A lock that is held elsewhere raises BlockingIOError when `blocking=False`, on
both OSes, as `fcntl.flock(..., LOCK_NB)` does on Linux.

Processes: `group_popen_kwargs()`, `signal_group()`, `group_alive()`, `start_time()`, `windows_processes()` (below).

Paths: `profile_dir()` is BG3's Larian profile folder (saves, Script Extender files) for both the bridge
(settings.py) and the harness (steam_paths.py). Stdlib only: tools/steam_paths.py runs it under a bare python3.
"""

from __future__ import annotations

import csv
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

WINDOWS = sys.platform == "win32"
LOCK_OFFSET = 1 << 30  # Windows: the locked byte (beyond EOF is allowed and doesn't grow the file)
POLL_S = 0.05  # Windows: msvcrt has no blocking lock without its own 10 s give-up, so we poll


def _fd(f: IO[Any] | int) -> int:
    return f if isinstance(f, int) else f.fileno()


class _Posix:
    def lock(self, fd: int, blocking: bool) -> None:
        assert sys.platform != "win32"
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)

    def unlock(self, fd: int) -> None:
        assert sys.platform != "win32"
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class _Windows:
    def __init__(self, sleep: Callable[[float], None] = time.sleep):
        self.sleep = sleep

    @staticmethod
    def _at_offset(fd: int, mode: int) -> None:
        import msvcrt

        pos = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, mode, 1)  # pyright: ignore[reportAttributeAccessIssue]
        finally:
            os.lseek(fd, pos, os.SEEK_SET)

    def lock(self, fd: int, blocking: bool) -> None:
        import msvcrt

        while True:
            try:
                self._at_offset(fd, msvcrt.LK_NBLCK)  # pyright: ignore[reportAttributeAccessIssue]
                return
            except OSError as e:  # held by another handle (EACCES / EDEADLOCK)
                if not blocking:
                    raise BlockingIOError(e.errno, "lock held by another process") from e
            self.sleep(POLL_S)

    def unlock(self, fd: int) -> None:
        import msvcrt

        self._at_offset(fd, msvcrt.LK_UNLCK)  # pyright: ignore[reportAttributeAccessIssue]


_backend: _Posix | _Windows = _Windows() if WINDOWS else _Posix()


def lock(f: IO[Any] | int, blocking: bool = True) -> None:
    """Exclusive lock on the open file f. blocking=False: raises BlockingIOError when another process holds it."""
    _backend.lock(_fd(f), blocking)


def unlock(f: IO[Any] | int) -> None:
    """Releases lock(f). Call it before closing on Windows, where closing a handle releases its lock only later."""
    _backend.unlock(_fd(f))


PROFILE_LINUX = Path(".local/share/Larian Studios/Baldur's Gate 3")  # under the home dir (the native build)
PROFILE_WINDOWS = Path("Larian Studios/Baldur's Gate 3")  # under %LOCALAPPDATA%


def profile_dir(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    """The game's Larian profile folder: $BG3AI_PROFILE_DIR, else ~/.local/share/Larian Studios/Baldur's Gate 3
    (Linux) or %LOCALAPPDATA%/Larian Studios/Baldur's Gate 3 (Windows; <home>/AppData/Local without LOCALAPPDATA)."""
    if env.get("BG3AI_PROFILE_DIR"):
        return Path(env["BG3AI_PROFILE_DIR"])
    home = home or Path.home()
    if WINDOWS:
        return Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local") / PROFILE_WINDOWS
    return home / PROFILE_LINUX


# ---- processes ----
# A "group" is what the harness starts for one agent (the client and the MCP server it spawns). POSIX: a session
# (setsid), signalled with killpg. Windows: a new process group (CREATE_NEW_PROCESS_GROUP); the soft stop is a
# CTRL_BREAK to that group, TERM and KILL are `taskkill /T /F` (the leader's process tree). Not yet on Windows: a
# member whose leader already exited is not found (that needs a Job Object).

SIGINT = int(signal.SIGINT)
SIGTERM = int(signal.SIGTERM)
SIGKILL = int(getattr(signal, "SIGKILL", 9))  # Windows has no SIGKILL: signal_group maps it to taskkill /F
CREATE_NEW_PROCESS_GROUP = 0x00000200  # subprocess.CREATE_NEW_PROCESS_GROUP (Windows only)
CTRL_BREAK_EVENT = 1  # signal.CTRL_BREAK_EVENT (Windows only)
TASKKILL_NOT_FOUND = 128
STILL_ACTIVE = 259  # GetExitCodeProcess of a running process
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GAME_EXES = ("bg3.exe", "bg3_dx11.exe")  # the Windows build's Vulkan and DX11 executables


def resolve_command(
    argv: list[str], env: Mapping[str, str], which: Callable[..., str | None] = shutil.which
) -> list[str]:
    """Windows: a bare program name becomes its full path from env's PATH and PATHEXT (`claude` -> claude.exe, or an
    npm shim claude.cmd), since CreateProcess itself only tries <name>.exe. POSIX: argv unchanged."""
    if not WINDOWS or not argv or os.path.dirname(argv[0]):
        return argv
    found = which(argv[0], path=env.get("PATH"))
    return [found, *argv[1:]] if found else argv


def group_popen_kwargs() -> dict[str, Any]:
    """Popen keyword arguments that start the child as the leader of its own group."""
    return {"creationflags": CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}


def signal_group(pgid: int, sig: int, run: Callable[..., Any] = subprocess.run) -> None:
    """sig (SIGINT / SIGTERM / SIGKILL) to the group led by pgid. ProcessLookupError: no such group; PermissionError:
    it can't be signalled (Windows: also a CTRL_BREAK the console refused, so the caller's escalation goes on)."""
    if sys.platform != "win32" and not WINDOWS:  # (the platform test lets the type checker skip it on Windows)
        os.killpg(pgid, sig)
        return
    if sig == SIGINT:
        try:
            os.kill(pgid, CTRL_BREAK_EVENT)
        except OSError as e:
            raise PermissionError(f"CTRL_BREAK to process group {pgid} failed: {e}") from e
        return
    r = run(["taskkill", "/T", "/F", "/PID", str(pgid)], capture_output=True, text=True)
    if r.returncode == TASKKILL_NOT_FOUND:
        raise ProcessLookupError(pgid)
    if r.returncode:
        raise PermissionError(f"taskkill /T /F /PID {pgid}: exit {r.returncode}: {(r.stdout + r.stderr).strip()}")


def group_alive(pgid: int) -> bool:
    """Any process left in the group (POSIX: a zombie member counts until its parent reaps it; Windows: the leader)."""
    if sys.platform == "win32" or WINDOWS:
        return process_alive(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kernel32() -> Any:
    import ctypes

    return ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]


def _win_open(pid: int, kernel32: Any) -> Any:
    return kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)


def process_alive(pid: int, kernel32: Any = None) -> bool:
    """Windows: the process exists and has not exited (group_alive on POSIX uses killpg instead)."""
    import ctypes

    k = kernel32 or _kernel32()
    h = _win_open(pid, k)
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def start_time(pid: int, kernel32: Any = None) -> int | None:
    """The process's start time, None when it doesn't exist: with the pid, its identity (a reused pid has another).
    POSIX: clock ticks since boot (/proc/<pid>/stat field 22). Windows: creation time (100 ns units since 1601)."""
    if not WINDOWS:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            return int(stat[stat.rindex(")") + 2 :].split()[19])
        except (OSError, ValueError, IndexError):
            return None
    import ctypes

    k = kernel32 or _kernel32()
    h = _win_open(pid, k)
    if not h:
        return None
    try:
        created, exited, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
        ok = k.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user))
        return int(created.value) if ok else None
    finally:
        k.CloseHandle(h)


def windows_processes(
    names: tuple[str, ...] = GAME_EXES, run: Callable[..., Any] = subprocess.run
) -> list[tuple[int, int]]:
    """Windows: (pid, working set in MB) of every process whose image name is one of names (tasklist, any user)."""
    r = run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace")
    want = {n.lower() for n in names}
    out = []
    for row in csv.reader(r.stdout.splitlines()):
        if len(row) >= 5 and row[0].lower() in want and row[1].isdigit():
            kb = "".join(c for c in row[4] if c.isdigit())  # "5,123,456 K" (the separator follows the locale)
            out.append((int(row[1]), int(kb) // 1024 if kb else 0))
    return out
