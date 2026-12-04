"""bg3ai.input_win (the SendInput backend) on Linux with a fake injector, and InputClient over it: the shim
protocol's commands and errors, key names to scan codes, window -> virtual-desktop coordinates, the foreground
rule, refusing clicks outside the game window."""

from __future__ import annotations

import json
import sys
import unittest

from bg3ai import input_win as W  # noqa: N812
from bg3ai.input import InputClient, InputError

# the test machine: three 2560x1440 monitors, the game window's client area on the middle one at (2560, 0)
DESK = (0, 0, 7680, 1440)
CLIENT = (2560, 0, 5120, 1440)
ABS = W.MOUSE_MOVE | W.MOUSE_ABSOLUTE | W.MOUSE_VIRTUALDESK


class Fake:
    def __init__(self) -> None:
        self.win = W.Window(42, CLIENT, False)
        self.fg = 42
        self.front_ok = True
        self.sent: list[W.Ev] = []
        self.slept: list[float] = []
        self.fronted: list[int] = []
        self.short = False  # SendInput inserts one event fewer (UIPI)

    def game_window(self) -> W.Window:
        return self.win

    def foreground(self) -> int:
        return self.fg

    def bring_front(self, hwnd: int) -> bool:
        self.fronted.append(hwnd)
        if self.front_ok:
            self.fg = hwnd
        return self.front_ok

    def virtual_desktop(self) -> W.Rect:
        return DESK

    def cursor(self) -> tuple[int, int]:
        return 2660, 50

    def send(self, events: list[W.Ev]) -> int:
        self.sent.extend(events)
        return len(events) - (1 if self.short else 0)

    def sleep(self, s: float) -> None:
        self.slept.append(s)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.f = Fake()
        self.w = W.WinInput(self.f, frame_s=0.01, hold=2)

    def kinds(self) -> list[tuple[str, int]]:
        return [(e.kind, e.flags) for e in self.f.sent]


class Keys(unittest.TestCase):
    def test_names_and_aliases(self) -> None:
        self.assertEqual(W.scancode("F5"), (0x3F, False))
        self.assertEqual(W.scancode("f8"), (0x42, False))
        self.assertEqual(W.scancode("ESCAPE"), (0x01, False))
        self.assertEqual(W.scancode("Esc"), (0x01, False))
        self.assertEqual(W.scancode("RETURN"), (0x1C, False))
        self.assertEqual(W.scancode("Keypad Enter"), (0x1C, True))
        self.assertEqual(W.scancode("LCTRL"), (0x1D, False))
        self.assertEqual(W.scancode("RCTRL"), (0x1D, True))
        self.assertEqual(W.scancode("Home"), (0x47, True))
        self.assertEqual(W.scancode("END"), (0x4F, True))
        self.assertEqual(W.scancode("a"), (0x1E, False))
        self.assertEqual(W.scancode("Z"), (0x2C, False))
        self.assertEqual(W.scancode("0"), (0x0B, False))
        self.assertEqual(W.scancode("Space"), (0x39, False))
        self.assertIsNone(W.scancode("Hyper"))

    def test_every_key_the_code_sends_is_known(self) -> None:
        # grep of .key(...)/CENTER_KEY/_SAVELOAD_KEYS in bridge/src (2026-12-03)
        used = ["ESCAPE", "RETURN", "Z", "SPACE", "O", "LCTRL", "A", "F5", "F8", "ENTER", "END", "BACKSPACE", "Home"]
        for k in [*used, "Tab", "Up", "Down", "Left", "Right", "PageUp", "PageDown", "Delete", "LSHIFT", "LALT"]:
            self.assertIsNotNone(W.scancode(k), k)

    def test_normalise(self) -> None:
        self.assertEqual(W.normalise(0, 0, DESK), (0, 0))
        self.assertEqual(W.normalise(7679, 1439, DESK), (65535, 65535))
        nx, ny = W.normalise(3840, 720, DESK)  # the middle monitor's centre
        self.assertAlmostEqual(nx / 65535 * 7679, 3840, delta=0.6)
        self.assertAlmostEqual(ny / 65535 * 1439, 720, delta=0.6)
        self.assertEqual(W.normalise(-100, 5000, DESK), (0, 65535))  # clamped
        self.assertEqual(W.normalise(0, 0, (-1920, -200, 2560, 1440)), (28093, 7997))  # negative origins


class Commands(Base):
    def test_click_moves_holds_and_clicks_in_desktop_coordinates(self) -> None:
        self.assertEqual(self.w.handle("click L 100 50"), "ok queued 6")
        move, down, up = self.f.sent
        self.assertEqual((move.kind, move.flags), ("mouse", ABS))
        self.assertEqual((move.a, move.b), W.normalise(2660, 50, DESK))
        self.assertEqual((down.flags, up.flags), (0x0002, 0x0004))
        self.assertEqual(self.f.slept, [0.02, 0.02, 0.01])  # hold, hold, 1 frame

    def test_double_right_click_and_x_buttons(self) -> None:
        self.w.handle("click R 1 1 2")
        self.assertEqual([e.flags for e in self.f.sent[1:]], [0x8, 0x10, 0x8, 0x10])
        self.f.sent.clear()
        self.w.handle("click X2 1 1")
        self.assertEqual([(e.flags, e.data) for e in self.f.sent[1:]], [(0x80, 2), (0x100, 2)])

    def test_outside_the_window_is_refused_and_nothing_sent(self) -> None:
        self.assertEqual(self.w.handle("click L 2560 10"), "err 2560 10 is outside the game window (2560x1440)")
        self.assertEqual(self.w.handle("move -1 0"), "err -1 0 is outside the game window (2560x1440)")
        self.assertEqual(self.f.sent, [])

    def test_brings_the_game_to_front_or_refuses(self) -> None:
        self.f.fg = 7
        self.assertTrue(self.w.handle("key F5").startswith("ok"))
        self.assertEqual(self.f.fronted, [42])
        self.f.fg, self.f.front_ok, self.f.sent = 7, False, []
        self.assertIn("not in front", self.w.handle("key F5"))
        self.assertEqual(self.f.sent, [])

    def test_minimized_refused(self) -> None:
        self.f.win = W.Window(42, CLIENT, True)
        self.assertEqual(self.w.handle("click L 1 1"), "err the game window is minimized")

    def test_chord_presses_in_order_and_releases_in_reverse(self) -> None:
        self.assertEqual(self.w.handle("key LCTRL+S"), "ok queued 9")
        self.assertEqual([(e.a, e.flags) for e in self.f.sent],
                         [(0x1D, W.KEY_SCANCODE), (0x1F, W.KEY_SCANCODE), (0x1F, W.KEY_SCANCODE | W.KEY_UP),
                          (0x1D, W.KEY_SCANCODE | W.KEY_UP)])  # fmt: skip

    def test_extended_key_flag(self) -> None:
        self.w.handle("down Home")
        self.assertEqual(self.f.sent, [W.Ev("key", W.KEY_SCANCODE | W.KEY_EXTENDED, 0x47)])

    def test_key_errors_match_the_shim(self) -> None:
        self.assertEqual(self.w.handle("key Hyper"), "err unknown key 'Hyper'")
        self.assertEqual(self.w.handle("down A+B"), "err too many keys")
        self.assertEqual(self.w.handle("key"), "err usage: key KEY[+KEY...]")
        self.assertEqual(self.w.handle("frobnicate"), "err unknown command 'frobnicate'")
        self.assertEqual(self.w.handle("click Q 1 1"), "err usage: click L|R|M|X1|X2 X Y [1-3]")
        self.assertEqual(self.w.handle("click L x 1"), "err usage: click L|R|M|X1|X2 X Y [1-3]")
        self.assertEqual(self.w.handle("   "), "err empty command")

    def test_wheel(self) -> None:
        self.assertEqual(self.w.handle("wheel -2 10 10"), "ok queued 6")
        self.assertEqual([(e.flags, e.data) for e in self.f.sent[1:]],
                         [(W.MOUSE_WHEEL, -120), (W.MOUSE_WHEEL, -120)])  # fmt: skip
        self.assertEqual(self.w.handle("wheel 0"), "err usage: wheel N [X Y]")

    def test_drag_buttons_tracked(self) -> None:
        self.w.handle("mdown M 5 5")
        self.assertEqual(self.w.status()["buttons"], ["M"])
        self.w.handle("mup M")
        self.assertEqual(self.w.status()["buttons"], [])

    def test_text_is_unicode_down_up_pairs(self) -> None:
        self.assertEqual(self.w.handle("text Tav é"), "ok queued 10")
        self.assertEqual([e.a for e in self.f.sent[::2]], [ord(c) for c in "Tav é"])
        self.assertTrue(all(e.flags & W.KEY_UNICODE for e in self.f.sent))
        self.assertEqual(self.w.handle("text"), "err usage: text STRING")

    def test_short_sendinput_is_an_error(self) -> None:
        self.f.short = True
        self.assertIn("SendInput sent 0 of 1", self.w.handle("key F5"))

    def test_sync_clear_wait_ping_agent(self) -> None:
        self.assertEqual(self.w.handle("sync 5000"), "ok")
        self.assertEqual(self.w.handle("clear"), "ok cleared 0")
        self.assertEqual(self.w.handle("wait 3"), "ok queued 1")
        self.assertEqual(self.f.slept, [0.03])
        self.assertEqual(self.w.handle("ping"), "ok pong")
        self.assertEqual(self.w.handle("agent off"), "ok agent off")
        self.assertEqual(self.w.handle("agent maybe"), "err usage: agent on|off")

    def test_status_has_the_shim_keys(self) -> None:
        st = json.loads(self.w.handle("status")[3:])
        for k in ("version", "agent", "window", "pos", "size", "drawable", "cursor", "buttons", "queue", "frames",
                  "injected", "dropped", "warps", "hold"):  # fmt: skip
            self.assertIn(k, st)
        self.assertEqual((st["pos"], st["size"], st["drawable"], st["cursor"]),
                         ([2560, 0], [2560, 1440], [2560, 1440], [100, 50]))  # fmt: skip


class Client(Base):
    def test_input_client_runs_over_the_backend(self) -> None:
        c = InputClient(backend=self.w)
        self.assertTrue(c.ping())
        self.assertEqual(c.window_size(), (2560, 1440))
        self.assertEqual(c.from_screenshot(1280, 720, (2560, 1440)), (1280, 720))
        c.click(10, 20)
        c.key("LCTRL+A")
        c.text("Tav")
        with self.assertRaisesRegex(InputError, "unknown key"):
            c.key("Hyper")

    def test_session_0_refuses_every_command_with_the_cause(self) -> None:
        """QA Q1-27: a bridge started over ssh (session 0) said "the shim has not seen the game window yet"."""
        from unittest import mock

        from bg3ai import hostos

        with mock.patch.object(W, "Win32Injector", lambda runtime=None: self.f), \
                mock.patch.object(hostos, "off_desktop", lambda session_id=None: True):  # fmt: skip
            c = InputClient(backend=W.default_backend())
        for call in (c.window_size, c.status, lambda: c.click(10, 20), lambda: c.key("ESCAPE")):
            with self.assertRaisesRegex(InputError, "^clicks need the desktop session: .*session 0"):
                call()
        self.assertEqual(self.f.sent, [])

    def test_a_tool_without_input_names_session_0(self) -> None:
        """QA Q1-27 live: the tools' opener swallows the refusal, so their error text asks input.unavailable."""
        from unittest import mock

        from bg3ai import hostos
        from bg3ai.input import unavailable

        with mock.patch.object(hostos, "WINDOWS", True):
            with mock.patch.object(hostos, "off_desktop", lambda session_id=None: True):
                self.assertEqual(unavailable(" for the clicks"), W.OFF_DESKTOP)
            with mock.patch.object(hostos, "off_desktop", lambda session_id=None: False):
                self.assertEqual(unavailable(" for the clicks"), "input shim not available for the clicks")
        with mock.patch.object(hostos, "WINDOWS", False):
            self.assertEqual(unavailable(), "input shim not available")

    def test_the_bridge_warns_at_start_in_session_0(self) -> None:
        from unittest import mock

        from bg3ai import hostos, server

        with mock.patch.object(hostos, "WINDOWS", True):
            self.assertIn("need the desktop session", server.desktop_warning(lambda: 0) or "")
            self.assertIsNone(server.desktop_warning(lambda: 1))
        with mock.patch.object(hostos, "WINDOWS", False):
            self.assertIsNone(server.desktop_warning(lambda: 0))

    @unittest.skipIf(sys.platform == "win32", "the Linux default (on Windows it is the SendInput backend)")
    def test_linux_default_stays_the_socket(self) -> None:
        self.assertIsNone(InputClient().backend)


if __name__ == "__main__":
    unittest.main()
