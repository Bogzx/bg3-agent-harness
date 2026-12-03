"""bg3ai.win32.set_foreground against a fake user32/kernel32 that keeps Windows' foreground lock: a background
process's SetForegroundWindow is refused unless its thread's input is attached to the foreground thread."""

from __future__ import annotations

import ctypes
import unittest
from typing import Any
from unittest import mock

from bg3ai import win32

GAME, CONSOLE = 0x2001, 0x3001  # HWNDs
ME, CONSOLE_THREAD = 7, 9  # thread ids


class LockedDesktop:
    """user32 + kernel32: CONSOLE is in front; SetForegroundWindow works only while this thread is attached to the
    foreground thread (or when `free`, as for the foreground process itself)."""

    def __init__(self, free: bool = False, attach_ok: bool = True) -> None:
        self.front, self.free, self.attach_ok = CONSOLE, free, attach_ok
        self.attached = False
        self.calls: list[tuple] = []

    @staticmethod
    def _h(h: Any) -> int:
        return int(getattr(h, "value", h) or 0)

    def IsIconic(self, h: object) -> int:  # noqa: N802 (the Win32 names)
        return 0

    def SetForegroundWindow(self, h: object) -> int:  # noqa: N802
        self.calls.append(("set", self.attached))
        if self.free or self.attached:
            self.front = self._h(h)
            return 1
        return 0

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return self.front

    def GetWindowThreadProcessId(self, h: object, pid: object) -> int:  # noqa: N802
        return CONSOLE_THREAD if self._h(h) == CONSOLE else 99

    def GetCurrentThreadId(self) -> int:  # noqa: N802
        return ME

    def AttachThreadInput(self, mine: int, theirs: int, on: bool) -> int:  # noqa: N802
        self.calls.append(("attach", mine, theirs, on))
        if not self.attach_ok:
            return 0
        self.attached = bool(on)
        return 1

    def BringWindowToTop(self, h: object) -> int:  # noqa: N802
        self.calls.append(("top",))
        return 1


class SetForeground(unittest.TestCase):
    def front(self, desk: LockedDesktop) -> bool:
        with mock.patch.object(win32, "_dlls", return_value=(ctypes, desk, desk)):
            return win32.set_foreground(GAME)

    def test_a_refused_call_is_made_again_with_the_input_attached(self) -> None:
        # live 2026-12-03 23:09: the input helper in the /IT task was refused ("not in front")
        desk = LockedDesktop()
        self.assertTrue(self.front(desk))
        self.assertEqual(desk.front, GAME)
        self.assertEqual(desk.calls, [("set", False), ("attach", ME, CONSOLE_THREAD, True), ("top",), ("set", True),
                                      ("attach", ME, CONSOLE_THREAD, False)])  # fmt: skip
        self.assertFalse(desk.attached)  # detached again

    def test_the_foreground_process_needs_no_attach(self) -> None:
        desk = LockedDesktop(free=True)
        self.assertTrue(self.front(desk))
        self.assertEqual(desk.calls, [("set", False)])

    def test_still_refused_is_false(self) -> None:
        desk = LockedDesktop(attach_ok=False)
        self.assertFalse(self.front(desk))
        self.assertEqual(desk.front, CONSOLE)
        self.assertNotIn(("attach", ME, CONSOLE_THREAD, False), desk.calls)  # nothing to detach


if __name__ == "__main__":
    unittest.main()
