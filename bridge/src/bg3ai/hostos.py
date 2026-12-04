"""What differs between the host OSes, behind one small API (Linux/POSIX and Windows).

File locks: `lock(f, blocking=)` / `unlock(f)` take an open file object or a descriptor. POSIX: `fcntl.flock`
(whole file, advisory, released when the descriptor closes). Windows: `msvcrt.locking` on one byte at LOCK_OFFSET,
far past anything our lock files hold, so other processes can still read the pid a holder wrote there (Windows
byte-range locks are mandatory). A lock that is held elsewhere raises BlockingIOError when `blocking=False`, on
both OSes, as `fcntl.flock(..., LOCK_NB)` does on Linux.

Processes: `group_popen_kwargs()`, `contain()`, `signal_group()`, `group_alive()`, `start_time()`,
`windows_processes()` (below).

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
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import IO, Any

WINDOWS = sys.platform == "win32"
LOCK_OFFSET = 1 << 30  # Windows: the locked byte (beyond EOF is allowed and doesn't grow the file)
POLL_S = 0.05  # Windows: msvcrt has no blocking lock without its own 10 s give-up, so we poll


def utf8_python_children(environ: MutableMapping[str, str] = os.environ, windows: bool = WINDOWS) -> None:
    """Windows: the Python processes we start (the launcher, session.py, the checks, the save inspector, ...) write
    their pipes in UTF-8, as our readers decode them (encoding="utf-8"), not in the ANSI code page (cp1252), whose
    bytes aren't UTF-8 and which can't write an arrow at all. A PYTHONUTF8 the user set is kept. Linux: nothing (the
    children write UTF-8 there)."""
    if windows:
        environ.setdefault("PYTHONUTF8", "1")


utf8_python_children()  # in the environment every child of a process that imports this seam inherits or copies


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


def off_desktop(session_id: Callable[[], int | None] | None = None) -> bool:
    """True when this process runs in Windows session 0 (an ssh login or a service): that session can't reach the
    logged-in desktop, so no screen capture, no game window and no SendInput there (QA Q1-14, Q1-27). session_id:
    bg3ai.win32.session_id by default on Windows; off Windows (and no session_id given) always False."""
    if session_id is None:
        if not WINDOWS:
            return False
        from . import win32

        session_id = win32.session_id
    return session_id() == 0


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
# CTRL_BREAK to that group, TERM and KILL are `taskkill /T /F` (the leader's process tree). A group the caller put in
# a job with `contain(pid)` is killed and counted as that job instead: taskkill /T can't find a member whose leader
# already exited (the MCP server of a client that ended), and the job also ends with this process (KILL_ON_JOB_CLOSE).
# Such a group is started suspended (`group_popen_kwargs(suspended=True)`) and `contain(pid, resume=True)` lets it
# run once it is in the job. A launcher (the venv's python.exe, uv's entry-point .exe) puts its child in a job of its
# own that lets that child's children break away; they then leave every job up the chain that allows it and stop at
# the first that doesn't. Ours is only in that chain if the leader joined it before it ran: box 2026-12-04, a leader
# contained after Popen returned lost its child's child (the "MCP server") when the runner died.

SIGINT = int(signal.SIGINT)
SIGTERM = int(signal.SIGTERM)
SIGKILL = int(getattr(signal, "SIGKILL", 9))  # Windows has no SIGKILL: signal_group maps it to taskkill /F
CREATE_NEW_PROCESS_GROUP = 0x00000200  # subprocess.CREATE_NEW_PROCESS_GROUP (Windows only)
CREATE_SUSPENDED = 0x00000004  # CreateProcess: the first thread waits for ResumeThread
TH32CS_SNAPTHREAD, THREAD_SUSPEND_RESUME = 0x00000004, 0x0002
CTRL_BREAK_EVENT = 1  # signal.CTRL_BREAK_EVENT (Windows only)
TASKKILL_NOT_FOUND = 128
STILL_ACTIVE = 259  # GetExitCodeProcess of a running process
PROCESS_SET_QUOTA, PROCESS_TERMINATE = 0x0100, 0x0001  # what AssignProcessToJobObject needs
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_BASIC_ACCOUNTING, JOB_EXTENDED_LIMITS = 1, 9  # JOBOBJECTINFOCLASS values

_jobs: dict[int, int] = {}  # Windows: the leader pid of a contained group -> its job handle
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


def group_popen_kwargs(suspended: bool = False) -> dict[str, Any]:
    """Popen keyword arguments that start the child as the leader of its own group. suspended (Windows): created
    suspended, for `contain(pid, resume=True)` to start it (POSIX: no effect)."""
    if not WINDOWS:
        return {"start_new_session": True}
    return {"creationflags": CREATE_NEW_PROCESS_GROUP | (CREATE_SUSPENDED if suspended else 0)}


def signal_group(pgid: int, sig: int, run: Callable[..., Any] = subprocess.run) -> None:
    """sig (SIGINT / SIGTERM / SIGKILL) to the group led by pgid. ProcessLookupError: no such group; PermissionError:
    it can't be signalled (Windows: also a CTRL_BREAK the console refused, so the caller's escalation goes on)."""
    if sys.platform != "win32" and not WINDOWS:  # (the platform test lets the type checker skip it on Windows)
        os.killpg(pgid, sig)
        return
    if sig != SIGINT and pgid in _jobs:
        if not _kernel32().TerminateJobObject(_jobs[pgid], 1):
            raise PermissionError(f"TerminateJobObject for process group {pgid} failed")
        return
    if sig == SIGINT:
        try:
            os.kill(pgid, CTRL_BREAK_EVENT)
        except OSError as e:
            raise PermissionError(f"CTRL_BREAK to process group {pgid} failed: {e}") from e
        return
    r = run(
        ["taskkill", "/T", "/F", "/PID", str(pgid)], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if r.returncode == TASKKILL_NOT_FOUND:
        raise ProcessLookupError(pgid)
    if r.returncode:
        raise PermissionError(f"taskkill /T /F /PID {pgid}: exit {r.returncode}: {(r.stdout + r.stderr).strip()}")


def group_alive(pgid: int) -> bool:
    """Any process left in the group (POSIX: a zombie member counts until its parent reaps it; Windows: the leader)."""
    if sys.platform == "win32" or WINDOWS:
        return _job_alive(pgid) if pgid in _jobs else process_alive(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def contain(pid: int, kernel32: Any = None, resume: bool = False) -> None:
    """Windows: puts the group just started with leader pid in a new job, so signal_group's TERM/KILL and group_alive
    cover every process the leader starts, even after the leader exited, and closing the job's last handle (this
    process ending) kills them. resume: the leader was started suspended (group_popen_kwargs(suspended=True)) and
    runs only now, inside the job, so nothing it starts can leave it (see the section comment); OSError when no
    thread of it could be resumed (the caller kills the group). POSIX: nothing (the leader's session holds them)."""
    if not WINDOWS:
        return
    import ctypes

    class Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32)]  # fmt: skip

    class Extended(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]  # fmt: skip

    k = kernel32 or _kernel32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise OSError(f"CreateJobObjectW failed for process group {pid}")
    info = Extended()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    h = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    try:
        if not (
            k.SetInformationJobObject(job, JOB_EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info))
            and h
            and k.AssignProcessToJobObject(job, h)
        ):
            k.CloseHandle(job)
            raise OSError(f"process group {pid} could not be put in a job object")
    finally:
        if h:
            k.CloseHandle(h)
    _jobs[pid] = job
    if resume and not _resume_threads(pid, k):
        raise OSError(f"process group {pid} is in its job but none of its threads could be resumed")


def _resume_threads(pid: int, k: Any) -> int:
    """ResumeThread on every thread of pid (Toolhelp's thread list: Popen keeps no thread handle) -> how many."""
    import ctypes

    class ThreadEntry(ctypes.Structure):  # THREADENTRY32
        _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32), ("th32ThreadID", ctypes.c_uint32),
                    ("th32OwnerProcessID", ctypes.c_uint32), ("tpBasePri", ctypes.c_long),
                    ("tpDeltaPri", ctypes.c_long), ("dwFlags", ctypes.c_uint32)]  # fmt: skip

    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:  # NULL or INVALID_HANDLE_VALUE
        return 0
    resumed = 0
    try:
        entry = ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = k.Thread32First(snap, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                t = k.OpenThread(THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if t:
                    try:
                        resumed += k.ResumeThread(t) != 0xFFFFFFFF
                    finally:
                        k.CloseHandle(t)
            more = k.Thread32Next(snap, ctypes.byref(entry))
    finally:
        k.CloseHandle(snap)
    return resumed


def _job_alive(pgid: int, kernel32: Any = None) -> bool:
    """A contained group: any process left in its job. The job is closed once none is."""
    import ctypes

    class Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", ctypes.c_uint32), ("TotalProcesses", ctypes.c_uint32),
                    ("ActiveProcesses", ctypes.c_uint32), ("TotalTerminatedProcesses", ctypes.c_uint32)]  # fmt: skip

    k = kernel32 or _kernel32()
    acc = Accounting()
    if not k.QueryInformationJobObject(_jobs[pgid], JOB_BASIC_ACCOUNTING, ctypes.byref(acc), ctypes.sizeof(acc), None):
        return process_alive(pgid, k)
    if acc.ActiveProcesses:
        return True
    k.CloseHandle(_jobs.pop(pgid))
    return False


def _kernel32() -> Any:
    import ctypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
    for name in ("CreateJobObjectW", "OpenProcess", "OpenThread", "CreateToolhelp32Snapshot"):
        getattr(k, name).restype = ctypes.c_void_p  # a HANDLE, not the default 32-bit int
    k.ResumeThread.restype = ctypes.c_uint32  # the previous suspend count, 0xFFFFFFFF on failure
    return k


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
    r = run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    want = {n.lower() for n in names}
    out = []
    for row in csv.reader(r.stdout.splitlines()):
        if len(row) >= 5 and row[0].lower() in want and row[1].isdigit():
            kb = "".join(c for c in row[4] if c.isdigit())  # "5,123,456 K" (the separator follows the locale)
            out.append((int(row[1]), int(kb) // 1024 if kb else 0))
    return out
