"""Mouse and keyboard input to the game on Windows, behind InputClient (bg3ai.input), with SendInput.

On Linux the SDL shim (native/bg3sdl, LD_PRELOAD) injects events into the game's own SDL event queue. Windows has
no LD_PRELOAD, and bg3se loads no native plugins (its source, read 2026-12-03), so this speaks the shim's line protocol
(native/bg3sdl/README.md) in-process and turns each command into SendInput calls: the same mouse and keyboard
events a human's devices produce, at the same place. InputClient's callers don't change.

What this cannot do that the shim does (stated plainly):
- **Focus independence.** SendInput feeds the system input stream, which goes to the foreground window. The game
  must be in front: each command brings it there first (win32.set_foreground: SetForegroundWindow, again with the
  input attached to the foreground thread when Windows refuses a background process; still refused, e.g. from
  another session such as ssh's: the command fails with "err ... not in front" and nothing is sent).
- **Agent mode.** The shim gives the game a virtual cursor and hides the user's real mouse from it. Here the cursor
  IS the user's cursor: the agent moves it, and a user moving the mouse at the same time moves it too. A run needs
  hands off the PC. `agent on|off` is accepted and only reported in `status`.
- **Frame-exact timing.** The shim counts game frames (`wait N`, the click hold); this counts time (one "frame" =
  FRAME_S = 33 ms) because it can't see the game's frames.
- Coordinates outside the game's client area are refused: on the owner's desktop a stray click would land in
  another program.

Fairness impact: none. These are the inputs a person's mouse and keyboard make, through the OS's own input path;
the game sees nothing a player couldn't produce.

Keys are the shim's names: SDL scancode names (case-insensitive) plus its aliases, sent as hardware scan codes
(KEYEVENTF_SCANCODE), so they work for any keyboard layout and input API. Mouse moves are absolute on the virtual
desktop (MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, coordinates normalised to 0..65535:
https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-mouseinput, read 2026-12-03). The process is
per-monitor DPI aware, so window coordinates are physical pixels, the same pixels the screenshot has.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

VERSION = "win-sendinput-1"
FRAME_S = 0.033  # one shim "frame" in time (module constants, not env switches: bridge/tests/test_env_surface.py)
HOLD_FRAMES = 2  # the shim's default hold
Rect = tuple[int, int, int, int]

# SendInput flags (winuser.h)
MOUSE_MOVE, MOUSE_ABSOLUTE, MOUSE_VIRTUALDESK, MOUSE_WHEEL = 0x0001, 0x8000, 0x4000, 0x0800
KEY_EXTENDED, KEY_UP, KEY_UNICODE, KEY_SCANCODE = 0x0001, 0x0002, 0x0004, 0x0008
WHEEL_DELTA = 120
BUTTON_FLAGS = {"L": (0x0002, 0x0004, 0), "R": (0x0008, 0x0010, 0), "M": (0x0020, 0x0040, 0),
                "X1": (0x0080, 0x0100, 1), "X2": (0x0080, 0x0100, 2)}  # (down, up, mouseData)  # fmt: skip
BUTTON_ALIASES = {"L": "L", "LEFT": "L", "1": "L", "R": "R", "RIGHT": "R", "3": "R", "M": "M", "MIDDLE": "M",
                  "2": "M", "X1": "X1", "4": "X1", "X2": "X2", "5": "X2"}  # fmt: skip

# The shim's aliases (bg3sdl.c KEY_ALIASES)
KEY_ALIASES = {"CTRL": "Left Ctrl", "LCTRL": "Left Ctrl", "RCTRL": "Right Ctrl", "SHIFT": "Left Shift",
               "LSHIFT": "Left Shift", "RSHIFT": "Right Shift", "ALT": "Left Alt", "LALT": "Left Alt",
               "RALT": "Right Alt", "GUI": "Left GUI", "LGUI": "Left GUI", "RGUI": "Right GUI", "ESC": "Escape",
               "ENTER": "Return", "RETURN": "Return", "SPACE": "Space", "BACKSPACE": "Backspace", "DEL": "Delete",
               "PGUP": "PageUp", "PAGEUP": "PageUp", "PGDN": "PageDown", "PAGEDOWN": "PageDown", "INS": "Insert",
               "CAPSLOCK": "CapsLock"}  # fmt: skip


def _scancodes() -> dict[str, tuple[int, bool]]:
    """SDL scancode name (lower case) -> (PC set-1 scan code, extended)."""
    m: dict[str, tuple[int, bool]] = {}
    for i, ch in enumerate("1234567890"):
        m[ch] = (0x02 + i, False)
    for row, start in (("QWERTYUIOP", 0x10), ("ASDFGHJKL", 0x1E), ("ZXCVBNM", 0x2C)):
        for i, ch in enumerate(row):
            m[ch.lower()] = (start + i, False)
    for i in range(10):
        m[f"f{i + 1}"] = (0x3B + i, False)
    m["f11"], m["f12"] = (0x57, False), (0x58, False)
    plain = {"escape": 0x01, "-": 0x0C, "=": 0x0D, "backspace": 0x0E, "tab": 0x0F, "[": 0x1A, "]": 0x1B,
             "return": 0x1C, "left ctrl": 0x1D, ";": 0x27, "'": 0x28, "`": 0x29, "left shift": 0x2A, "\\": 0x2B,
             ",": 0x33, ".": 0x34, "/": 0x35, "right shift": 0x36, "keypad *": 0x37, "left alt": 0x38,
             "space": 0x39, "capslock": 0x3A, "numlock": 0x45, "scrolllock": 0x46, "keypad 7": 0x47,
             "keypad 8": 0x48, "keypad 9": 0x49, "keypad -": 0x4A, "keypad 4": 0x4B, "keypad 5": 0x4C,
             "keypad 6": 0x4D, "keypad +": 0x4E, "keypad 1": 0x4F, "keypad 2": 0x50, "keypad 3": 0x51,
             "keypad 0": 0x52, "keypad .": 0x53, "nonusbackslash": 0x56}  # fmt: skip
    ext = {"keypad enter": 0x1C, "right ctrl": 0x1D, "keypad /": 0x35, "printscreen": 0x37, "right alt": 0x38,
           "home": 0x47, "up": 0x48, "pageup": 0x49, "left": 0x4B, "right": 0x4D, "end": 0x4F, "down": 0x50,
           "pagedown": 0x51, "insert": 0x52, "delete": 0x53, "left gui": 0x5B, "right gui": 0x5C,
           "application": 0x5D}  # fmt: skip
    m.update({k: (v, False) for k, v in plain.items()})
    m.update({k: (v, True) for k, v in ext.items()})
    return m


SCANCODES = _scancodes()


def scancode(name: str) -> tuple[int, bool] | None:
    """The scan code of a shim key name ("F5", "lctrl", "Keypad Enter"), None when unknown."""
    name = KEY_ALIASES.get(name.upper(), name)
    return SCANCODES.get(name.lower())


def normalise(x: int, y: int, desk: Rect) -> tuple[int, int]:
    """A screen pixel -> MOUSEEVENTF_ABSOLUTE|VIRTUALDESK coordinates (0..65535 across the virtual desktop)."""
    w, h = desk[2] - desk[0], desk[3] - desk[1]
    nx = ((x - desk[0]) * 65535 + (w - 1) // 2) // max(1, w - 1)
    ny = ((y - desk[1]) * 65535 + (h - 1) // 2) // max(1, h - 1)
    return max(0, min(65535, nx)), max(0, min(65535, ny))


@dataclass(frozen=True)
class Ev:
    """One SendInput record: kind "mouse" (flags, dx, dy, data), "key" (flags, scan) or "char" (flags, code)."""

    kind: str
    flags: int
    a: int = 0  # mouse dx / key scan / char code unit
    b: int = 0  # mouse dy
    data: int = 0  # mouse mouseData (wheel delta, x button)


@dataclass(frozen=True)
class Window:
    hwnd: int
    client: Rect  # screen pixels
    minimized: bool


class Injector(Protocol):
    def game_window(self) -> Window: ...
    def foreground(self) -> int: ...
    def bring_front(self, hwnd: int) -> bool: ...
    def virtual_desktop(self) -> Rect: ...
    def cursor(self) -> tuple[int, int]: ...
    def send(self, events: list[Ev]) -> int: ...
    def sleep(self, s: float) -> None: ...


class RefusedError(Exception):
    pass


OFF_DESKTOP = ("clicks need the desktop session: this bridge runs in Windows session 0 (ssh or a service); start it "
               "from a terminal on the desktop")  # fmt: skip


class WinInput:
    """The shim protocol over SendInput: `handle(line)` -> the reply line (`ok ...` / `err ...`). off_desktop: this
    process is in session 0, which sees neither the game window nor the desktop's input: every command, status too,
    answers `err OFF_DESKTOP` (QA Q1-27: "the shim has not seen the game window yet" read as "wait")."""

    def __init__(self, inj: Injector, frame_s: float | None = None, hold: int | None = None,
                 off_desktop: bool = False):  # fmt: skip
        self.inj = inj
        self.off_desktop = off_desktop
        self.frame_s = FRAME_S if frame_s is None else frame_s
        self.hold = HOLD_FRAMES if hold is None else hold
        self.agent = False
        self.injected = 0
        self.buttons: set[str] = set()

    # ---- helpers ----

    def _window(self, front: bool = True) -> Window:
        w = self.inj.game_window()
        if w.minimized:
            raise RefusedError("the game window is minimized")
        if front and self.inj.foreground() != w.hwnd and not self.inj.bring_front(w.hwnd):
            raise RefusedError("the game window is not in front and Windows refused to bring it there (SendInput "
                          "reaches only the foreground window)")  # fmt: skip
        return w

    def _send(self, evs: list[Ev]) -> None:
        if evs:
            n = self.inj.send(evs)
            self.injected += n
            if n != len(evs):
                raise RefusedError(f"SendInput sent {n} of {len(evs)} events (blocked by UIPI or another desktop?)")

    def _wait(self, frames: int) -> None:
        if frames > 0:
            self.inj.sleep(frames * self.frame_s)

    def _move_ev(self, w: Window, x: int, y: int) -> Ev:
        cw, ch = w.client[2] - w.client[0], w.client[3] - w.client[1]
        if not (0 <= x < cw and 0 <= y < ch):
            raise RefusedError(f"{x} {y} is outside the game window ({cw}x{ch})")
        nx, ny = normalise(w.client[0] + x, w.client[1] + y, self.inj.virtual_desktop())
        return Ev("mouse", MOUSE_MOVE | MOUSE_ABSOLUTE | MOUSE_VIRTUALDESK, nx, ny)

    @staticmethod
    def _button(s: str) -> str:
        b = BUTTON_ALIASES.get(s.upper())
        if b is None:
            raise RefusedError("usage")
        return b

    def _button_ev(self, b: str, down: bool) -> Ev:
        fd, fu, data = BUTTON_FLAGS[b]
        (self.buttons.add if down else self.buttons.discard)(b)
        return Ev("mouse", fd if down else fu, data=data)

    @staticmethod
    def _key_ev(scan: tuple[int, bool], up: bool) -> Ev:
        return Ev("key", KEY_SCANCODE | (KEY_EXTENDED if scan[1] else 0) | (KEY_UP if up else 0), scan[0])

    @staticmethod
    def _int(s: str) -> int:
        return int(s, 10)

    # ---- commands ----

    def handle(self, line: str) -> str:
        cmd, _, rest = line.strip().partition(" ")
        tok = line.split()
        if not tok:
            return "err empty command"
        if self.off_desktop:
            return f"err {OFF_DESKTOP}"
        c = cmd.lower()
        try:
            return self._dispatch(c, tok, rest)
        except RefusedError as e:
            msg = str(e)
            return f"err usage: {USAGE[c]}" if msg == "usage" and c in USAGE else f"err {msg}"
        except ValueError:
            return f"err usage: {USAGE[c]}" if c in USAGE else "err bad number"

    def _dispatch(self, c: str, tok: list[str], rest: str) -> str:
        n = len(tok)
        if c == "ping":
            return "ok pong"
        if c == "status":
            return "ok " + json.dumps(self.status())
        if c == "agent":
            if n != 2 or tok[1].lower() not in ("on", "off"):
                raise RefusedError("usage")
            self.agent = tok[1].lower() == "on"
            return f"ok agent {tok[1].lower()}"
        if c == "clear":
            return "ok cleared 0"  # nothing is ever queued: each command is sent before its reply
        if c == "sync":
            if n >= 2 and self._int(tok[1]) < 0:
                raise RefusedError("usage")
            return "ok"
        if c == "wait":
            frames = self._int(tok[1]) if n == 2 else 0
            if not 1 <= frames <= 100000:
                raise RefusedError("usage")
            self._wait(frames)
            return "ok queued 1"
        if c == "move":
            if n != 3:
                raise RefusedError("usage")
            w = self._window()
            self.agent = True
            self._send([self._move_ev(w, self._int(tok[1]), self._int(tok[2]))])
            self._wait(1)
            return "ok queued 2"
        if c == "click":
            if not 4 <= n <= 5:
                raise RefusedError("usage")
            b = self._button(tok[1])
            x, y = self._int(tok[2]), self._int(tok[3])
            count = self._int(tok[4]) if n == 5 else 1
            if not 1 <= count <= 3:
                raise RefusedError("usage")
            w = self._window()
            self.agent = True
            self._send([self._move_ev(w, x, y)])
            self._wait(self.hold)  # hover and picking catch up before the press
            for _ in range(count):
                self._send([self._button_ev(b, True)])
                self._wait(self.hold)
                self._send([self._button_ev(b, False)])
                self._wait(1)
            return f"ok queued {2 + 4 * count}"
        if c in ("mdown", "mup"):
            if n not in (2, 4):
                raise RefusedError("usage")
            b = self._button(tok[1])
            w = self._window()
            self.agent = True
            steps = 2
            if n == 4:
                self._send([self._move_ev(w, self._int(tok[2]), self._int(tok[3]))])
                self._wait(1)
                steps += 2
            self._send([self._button_ev(b, c == "mdown")])
            self._wait(self.hold)
            return f"ok queued {steps}"
        if c == "wheel":
            if n not in (2, 4):
                raise RefusedError("usage")
            notches = self._int(tok[1])
            if notches == 0 or not -100 <= notches <= 100:
                raise RefusedError("usage")
            w = self._window()
            self.agent = True
            if n == 4:
                self._send([self._move_ev(w, self._int(tok[2]), self._int(tok[3]))])
                self._wait(1)
            step = 1 if notches > 0 else -1
            for _ in range(abs(notches)):
                self._send([Ev("mouse", MOUSE_WHEEL, data=step * WHEEL_DELTA)])
                self._wait(1)
            return f"ok queued {2 * abs(notches) + (2 if n == 4 else 0)}"
        if c in ("key", "down", "up"):
            if n != 2:
                raise RefusedError("usage")
            names = tok[1].split("+")
            if len(names) > 8 or (len(names) > 1 and c != "key"):
                raise RefusedError("too many keys")
            scans: list[tuple[int, bool]] = []
            for k in names:
                if not k:
                    raise RefusedError("no key")
                sc = scancode(k)
                if sc is None:
                    raise RefusedError(f"unknown key '{k}'")
                scans.append(sc)
            self._window()
            if c != "key":
                self._send([self._key_ev(scans[0], c == "up")])
                self._wait(1)
                return "ok queued 2"
            for sc in scans:
                self._send([self._key_ev(sc, False)])
                self._wait(1)
            self._wait(max(0, self.hold - 1))
            for sc in reversed(scans):
                self._send([self._key_ev(sc, True)])
                self._wait(1)
            return f"ok queued {4 * len(scans) + 1}"
        if c == "text":
            if not rest:
                raise RefusedError("usage")
            self._window()
            units = rest.encode("utf-16-le")
            codes = [int.from_bytes(units[i : i + 2], "little") for i in range(0, len(units), 2)]
            evs = [Ev("char", KEY_UNICODE | up, code) for code in codes for up in (0, KEY_UP)]
            self._send(evs)
            self._wait(1)
            return f"ok queued {len(evs)}"
        return f"err unknown command '{tok[0]}'"

    def status(self) -> dict[str, object]:
        """The shim's status keys. size = drawable: window coordinates are the screenshot's pixels here."""
        try:
            w = self.inj.game_window()
        except Exception:
            w = None
        pos = [w.client[0], w.client[1]] if w else [0, 0]
        size = [w.client[2] - w.client[0], w.client[3] - w.client[1]] if w else [0, 0]
        cx, cy = self.inj.cursor()
        return {"version": VERSION, "agent": self.agent, "window": w.hwnd if w else 0, "pos": pos, "size": size,
                "drawable": size, "cursor": [cx - pos[0], cy - pos[1]], "buttons": sorted(self.buttons),
                "queue": 0, "frames": 0, "injected": self.injected, "dropped": 0, "warps": 0, "hold": self.hold,
                "foreground": bool(w and self.inj.foreground() == w.hwnd)}  # fmt: skip


USAGE = {"agent": "agent on|off", "sync": "sync [ms]", "wait": "wait FRAMES", "move": "move X Y",
         "click": "click L|R|M|X1|X2 X Y [1-3]", "mdown": "mdown L|R|M|X1|X2 [X Y]",
         "mup": "mup L|R|M|X1|X2 [X Y]", "wheel": "wheel N [X Y]", "key": "key KEY[+KEY...]", "down": "down KEY",
         "up": "up KEY", "text": "text STRING"}  # fmt: skip


class Win32Injector:
    """The real calls (bg3ai.win32): the game window from the process list, SendInput, the cursor."""

    def __init__(self, runtime: object = None, sleep: Callable[[float], None] = time.sleep):
        from pathlib import Path

        from . import win32
        from .screen_win import Win32Windows

        self.w = win32
        self.windows = Win32Windows(Path(str(runtime)) if runtime else None)  # sets per-monitor DPI awareness
        self._sleep = sleep

    def game_window(self) -> Window:
        g = self.windows.game_window()
        return Window(g.hwnd, g.client, g.minimized)

    def foreground(self) -> int:
        return self.w.foreground_window()

    def bring_front(self, hwnd: int) -> bool:
        return self.w.set_foreground(hwnd)

    def virtual_desktop(self) -> Rect:
        return self.w.virtual_desktop()

    def cursor(self) -> tuple[int, int]:
        return self.w.cursor_pos()

    def send(self, events: list[Ev]) -> int:
        return self.w.send_input([(e.kind, e.flags, e.a, e.b, e.data) for e in events])

    def sleep(self, s: float) -> None:
        self._sleep(s)


def default_backend() -> WinInput:
    from . import hostos

    return WinInput(Win32Injector(os.environ.get("BG3AI_RUNTIME")), off_desktop=hostos.off_desktop())
