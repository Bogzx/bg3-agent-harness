"""The Win32 calls the Windows backends make, through ctypes (nothing to install). Windows only: every function
raises OSError elsewhere. Used by bg3harness.game.winlaunch (wait, close, terminate), bg3ai.input_win (windows, DPI,
SendInput) and bg3ai.screen_win (the game window's client rectangle). Process lists: bg3ai.hostos.

Kept in one small module so the logic around it stays testable on Linux with fakes; these calls themselves are
only run on Windows (the live box).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

WM_CLOSE = 0x0010
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0


IS_WINDOWS = sys.platform == "win32"  # a plain bool, so the type checker keeps checking the code below on Linux


def _dlls():
    if not IS_WINDOWS:
        raise OSError("Win32 calls need Windows")
    import ctypes

    dll = ctypes.WinDLL  # pyright: ignore[reportAttributeAccessIssue]
    return ctypes, dll("kernel32", use_last_error=True), dll("user32", use_last_error=True)


def _open(pid: int, access: int):
    _, k32, _ = _dlls()
    from ctypes import wintypes

    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    return k32.OpenProcess(access, False, pid) or None


def _close(h) -> None:
    _, k32, _ = _dlls()
    k32.CloseHandle(h)


def wait(pid: int, timeout: float | None) -> int | None:
    """Exit status once `pid` exits within `timeout` s; None while it runs; 0 when it can't be opened (gone)."""
    ctypes, k32, _ = _dlls()
    from ctypes import wintypes

    h = _open(pid, SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION)
    if not h:
        return 0
    try:
        ms = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        if k32.WaitForSingleObject(wintypes.HANDLE(h), wintypes.DWORD(ms)) != WAIT_OBJECT_0:
            return None
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(wintypes.HANDLE(h), ctypes.byref(code))
        return int(code.value)
    finally:
        _close(h)


def terminate(pid: int, code: int = 1) -> bool:
    _, k32, _ = _dlls()
    from ctypes import wintypes

    h = _open(pid, PROCESS_TERMINATE)
    if not h:
        return False
    try:
        return bool(k32.TerminateProcess(wintypes.HANDLE(h), code))
    finally:
        _close(h)


def session_id() -> int | None:
    import os

    ctypes, k32, _ = _dlls()
    from ctypes import wintypes

    sid = wintypes.DWORD()
    if not k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        return None
    return int(sid.value)


def account_name() -> str | None:
    """This process's account as "DOMAIN\\user" from its token (GetUserNameExW, NameSamCompatible): on a workgroup
    machine the domain is the computer's name, where %USERDOMAIN% from an ssh session says WORKGROUP (QA Q1-11)."""
    ctypes, _, _ = _dlls()
    secur32 = ctypes.WinDLL("secur32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
    size = ctypes.c_ulong(256)
    buf = ctypes.create_unicode_buffer(size.value)
    if not secur32.GetUserNameExW(2, buf, ctypes.byref(size)):  # 2 = NameSamCompatible
        return None
    return buf.value or None


def top_windows(pid: int, visible_only: bool = True) -> list[int]:
    """The top-level windows (HWNDs) of `pid`."""
    ctypes, _, u32 = _dlls()
    from ctypes import wintypes

    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        owner = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and (not visible_only or u32.IsWindowVisible(hwnd)):
            found.append(int(hwnd))
        return True

    u32.EnumWindows(each, 0)
    return found


def close_windows(pid: int) -> int:
    """WM_CLOSE to every visible top-level window of `pid` (what `taskkill /pid` without /f does)."""
    _, _, u32 = _dlls()
    from ctypes import wintypes

    hwnds = top_windows(pid)
    for hwnd in hwnds:
        u32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
    return len(hwnds)


# ---- windows, DPI ----

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4


def set_dpi_aware() -> bool:
    """Make this process per-monitor DPI aware (v2), so window rectangles, screen captures and SendInput all use
    physical pixels. False when it was already set (by a manifest or an earlier call) or unsupported."""
    ctypes, _, u32 = _dlls()
    try:
        fn = u32.SetProcessDpiAwarenessContext
    except AttributeError:  # before Windows 10 1703
        return bool(u32.SetProcessDPIAware())
    fn.argtypes = [ctypes.c_void_p]
    return bool(fn(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)))


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    client: tuple[int, int, int, int]  # (left, top, right, bottom) of the client area, screen pixels
    minimized: bool
    monitor: tuple[int, int, int, int]  # the rectangle of the monitor the window is on, screen pixels
    primary: bool  # that monitor is the primary one


def window_info(hwnd: int) -> WindowInfo:
    ctypes, _, u32 = _dlls()
    from ctypes import wintypes

    h = wintypes.HWND(hwnd)
    rc = wintypes.RECT()
    u32.GetClientRect(h, ctypes.byref(rc))
    origin = wintypes.POINT(0, 0)
    u32.ClientToScreen(h, ctypes.byref(origin))
    n = u32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    u32.GetWindowTextW(h, buf, n + 1)

    class MONITORINFO(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 - ctypes reads it once, at class creation
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    u32.MonitorFromWindow.restype = wintypes.HMONITOR
    mon = u32.MonitorFromWindow(h, 2)  # MONITOR_DEFAULTTONEAREST
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    u32.GetMonitorInfoW(wintypes.HMONITOR(mon), ctypes.byref(mi))
    m = mi.rcMonitor
    return WindowInfo(
        hwnd,
        buf.value,
        (origin.x, origin.y, origin.x + rc.right, origin.y + rc.bottom),
        bool(u32.IsIconic(h)),
        (m.left, m.top, m.right, m.bottom),
        bool(mi.dwFlags & 1),  # MONITORINFOF_PRIMARY
    )


def foreground_window() -> int:
    _, _, u32 = _dlls()
    return int(u32.GetForegroundWindow() or 0)


def set_foreground(hwnd: int) -> bool:
    """Bring the window to the front (restoring it when minimized); True once it is the foreground window.

    Windows refuses SetForegroundWindow to a process that isn't the foreground one (the foreground lock): live
    2026-12-03, the bridge in the desktop session's /IT task (headless console, a background process) was refused.
    AllowSetForegroundWindow can't help, since only the foreground process (the game or Explorer) may grant it. So a
    refused call is made again with this thread's input attached to the foreground window's thread
    (AttachThreadInput: the threads share input state, so the call is the foreground thread's) and detached right
    after. A process in another session (ssh: session 0) sees no desktop window at all and still gets False."""
    _, k32, u32 = _dlls()
    from ctypes import wintypes

    h = wintypes.HWND(hwnd)
    if u32.IsIconic(h):
        u32.ShowWindow(h, 9)  # SW_RESTORE
    if u32.SetForegroundWindow(h) and int(u32.GetForegroundWindow() or 0) == hwnd:
        return True
    front = u32.GetForegroundWindow()
    theirs = int(u32.GetWindowThreadProcessId(front, None)) if front else 0
    mine = int(k32.GetCurrentThreadId())
    attached = bool(theirs and theirs != mine and u32.AttachThreadInput(mine, theirs, True))
    try:
        u32.BringWindowToTop(h)
        u32.SetForegroundWindow(h)
    finally:
        if attached:
            u32.AttachThreadInput(mine, theirs, False)
    return int(u32.GetForegroundWindow() or 0) == hwnd


# ---- input ----


def virtual_desktop() -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of the virtual desktop (all monitors), screen pixels."""
    _, _, u32 = _dlls()
    x, y = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)  # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN
    w, h = u32.GetSystemMetrics(78), u32.GetSystemMetrics(79)  # SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN
    return x, y, x + w, y + h


def cursor_pos() -> tuple[int, int]:
    ctypes, _, u32 = _dlls()
    from ctypes import wintypes

    p = wintypes.POINT()
    u32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def send_input(events: list[tuple[str, int, int, int, int]]) -> int:
    """SendInput for (kind, flags, a, b, data) records: kind "mouse" (a=dx, b=dy, data=mouseData), "key" (a=scan
    code) or "char" (a=UTF-16 code unit). Returns how many were inserted."""
    ctypes, _, u32 = _dlls()
    from ctypes import wintypes

    ulong_ptr = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 - ctypes reads it once, at class creation
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ulong_ptr),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 - ctypes reads it once, at class creation
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ulong_ptr),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 - ctypes reads it once, at class creation
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]  # noqa: RUF012

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", U)]  # noqa: RUF012

    arr = (INPUT * len(events))()  # pyright: ignore[reportOperatorIssue] - ctypes array type
    for i, (kind, flags, a, b, data) in enumerate(events):
        if kind == "mouse":
            arr[i].type = 0  # INPUT_MOUSE
            arr[i].u.mi = MOUSEINPUT(a, b, data & 0xFFFFFFFF, flags, 0, 0)
        else:
            arr[i].type = 1  # INPUT_KEYBOARD
            arr[i].u.ki = KEYBDINPUT(0, a, flags, 0, 0)
    u32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    return int(u32.SendInput(len(events), arr, ctypes.sizeof(INPUT)))
