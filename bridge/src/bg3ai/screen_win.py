"""Screenshots of the game window on Windows, behind ScreenCapture (bg3ai.screen).

On Linux the frame comes from Mesa's screenshot layer inside the game's own Vulkan swapchain. Windows has no Mesa
layer, so this captures what the desktop shows inside the game window's client area with
DXGI Desktop Duplication, through dxcam
(https://github.com/ra1nty/DXcam, MIT, 0.3.0 has a cp314 win_amd64 wheel; read 2026-12-03). Microsoft documents it as
the API that also sees DirectX full-screen and flip-model content
(https://learn.microsoft.com/en-us/windows/win32/direct3ddxgi/desktop-dup-api, read 2026-12-03). dxcam's
`processor_backend="numpy"` uses its bundled compiled kernels, so OpenCV is not needed. It passed live
(2026-12-03), so there is no GDI fallback (a GDI grab can miss flip-model frames).

It captures the screen, not the swapchain: the game window must be visible, not minimized and not covered (the
input backend needs it in front anyway). Windows Graphics Capture would also see a covered window, but no small,
dependable Python binding was found tonight (windows-capture needs OpenCV; dxcam's WGC backend needs eight winrt
packages); it is the next step if covering the window turns out to matter.

`python -m bg3ai.screen_win --check` grabs one frame. The window is the largest visible top-level window of the
game process (the pid in runtime/game-current.json from bg3harness.game.winlaunch, else any bg3.exe/bg3_dx11.exe).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from PIL import Image

GAME_EXES = ("bg3.exe", "bg3_dx11.exe")
Rect = tuple[int, int, int, int]  # (left, top, right, bottom)


class CaptureError(RuntimeError):
    pass


@dataclass(frozen=True)
class GameWindow:
    hwnd: int
    client: Rect  # screen pixels
    monitor: Rect
    primary: bool
    minimized: bool

    @property
    def size(self) -> tuple[int, int]:
        return self.client[2] - self.client[0], self.client[3] - self.client[1]


class WindowSource(Protocol):
    def game_window(self) -> GameWindow: ...


class Backend(Protocol):
    name: str

    def grab(self, win: GameWindow) -> Image.Image | None:
        """One frame of the window's client area (None: no new frame yet, try again)."""
        ...


def pick_window(cands: Iterable[GameWindow]) -> GameWindow | None:
    """The game's main window: the largest client area (BG3 also owns tiny helper windows)."""
    best = None
    for w in cands:
        if w.size[0] <= 0 or w.size[1] <= 0:
            continue
        if best is None or w.size[0] * w.size[1] > best.size[0] * best.size[1]:
            best = w
    return best


def check_window(win: GameWindow) -> None:
    if win.minimized:
        raise CaptureError("the game window is minimized: nothing to capture (restore it)")


def relative(rect: Rect, origin: Rect) -> Rect:
    """`rect` in the coordinates of a monitor whose rectangle is `origin`."""
    return rect[0] - origin[0], rect[1] - origin[1], rect[2] - origin[0], rect[3] - origin[1]


def clip(rect: Rect, bound: Rect) -> Rect:
    left, top = max(rect[0], bound[0]), max(rect[1], bound[1])
    right, bottom = min(rect[2], bound[2]), min(rect[3], bound[3])
    if right <= left or bottom <= top:
        raise CaptureError(f"the game window {rect} is off its monitor {bound}")
    return left, top, right, bottom


def recorded_pid(runtime: Path) -> int | None:
    """The game pid bg3harness.game.winlaunch recorded (runtime/game-current.json)."""
    try:
        pid = json.loads((runtime / "game-current.json").read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return None
    return pid if isinstance(pid, int) else None


class Win32Windows:
    """Finds the game window with bg3ai.win32 (Windows only)."""

    def __init__(self, runtime: Path | None = None):
        from . import win32

        self.w = win32
        self.runtime = runtime
        win32.set_dpi_aware()  # physical pixels everywhere (window rects, the grab, SendInput)

    def pids(self) -> list[int]:
        from . import hostos

        rec = recorded_pid(self.runtime) if self.runtime else None
        if rec is not None and hostos.process_alive(rec):
            return [rec]
        return [pid for pid, _mb in hostos.windows_processes(GAME_EXES)]

    def game_window(self) -> GameWindow:
        cands: list[GameWindow] = []
        for pid in self.pids():
            for hwnd in self.w.top_windows(pid):
                i = self.w.window_info(hwnd)
                cands.append(GameWindow(i.hwnd, i.client, i.monitor, i.primary, i.minimized))
        win = pick_window(cands)
        if win is None:
            raise CaptureError("no game window: is bg3.exe / bg3_dx11.exe running on this desktop?")
        return win


def dxcam_outputs(mod: Any) -> list[tuple[int, int, Rect]]:
    """(device index, output index, desktop rectangle) of every DXGI output dxcam enumerated. dxcam 0.3.0 keeps them
    in its module-level factory (`__factory.outputs[d][o].desc.DesktopCoordinates`, dxcam/__init__.py:89-99,
    core/output.py:40-44); the lock pins that version."""
    factory = getattr(mod, "__factory", None)
    out: list[tuple[int, int, Rect]] = []
    for d, outputs in enumerate(getattr(factory, "outputs", None) or []):
        for o, output in enumerate(outputs):
            c = output.desc.DesktopCoordinates
            out.append((d, o, (int(c.left), int(c.top), int(c.right), int(c.bottom))))
    return out


def output_for(win: GameWindow, outputs: list[tuple[int, int, Rect]]) -> tuple[int, int, Rect]:
    """The output showing the window: the one whose rectangle is the window's monitor, else the one holding the
    centre of its client area."""
    for out in outputs:
        if out[2] == win.monitor:
            return out
    cx, cy = (win.client[0] + win.client[2]) // 2, (win.client[1] + win.client[3]) // 2
    for out in outputs:
        r = out[2]
        if r[0] <= cx < r[2] and r[1] <= cy < r[3]:
            return out
    raise CaptureError(f"no DXGI output shows the game window {win.client} (outputs: {[o[2] for o in outputs]})")


class DxgiBackend:
    """DXGI Desktop Duplication through dxcam, on the output (monitor) that shows the game window. dxcam regions are
    relative to that output."""

    name = "dxgi"

    def __init__(self, mod: Any = None):
        if mod is None:
            import dxcam  # pyright: ignore[reportMissingImports]

            mod = dxcam
        self.mod = mod
        self.outputs = dxcam_outputs(mod)
        self.cams: dict[tuple[int, int], Any] = {}

    def camera(self, device: int, output: int) -> Any:
        if (device, output) not in self.cams:
            self.cams[(device, output)] = self.mod.create(
                device_idx=device, output_idx=output, output_color="RGB", processor_backend="numpy"
            )
        return self.cams[(device, output)]

    def grab(self, win: GameWindow) -> Image.Image | None:
        device, output, rect = output_for(win, self.outputs)
        region = relative(clip(win.client, rect), rect)
        frame = self.camera(device, output).grab(region=region)
        if frame is None:  # the screen hasn't changed since the last grab
            return None
        from PIL import Image

        return Image.fromarray(frame)


def game_output(windows: WindowSource, outputs: list[tuple[int, int, Rect]]) -> tuple[int, int] | None:
    """(DXGI adapter index, output index) of the monitor showing the game window; None while there is no window to
    capture (not up yet, minimized, on no output). The recorder's ddagrab takes the same two indices."""
    try:
        win = windows.game_window()
        check_window(win)
        device, output, _rect = output_for(win, outputs)
    except CaptureError:
        return None
    return device, output


def output_locator(runtime: Path | None = None) -> Callable[[], tuple[int, int] | None]:
    """game_output over this desktop: the game window by bg3ai.win32, the outputs dxcam enumerated (Windows only)."""
    import dxcam  # pyright: ignore[reportMissingImports]

    windows, outputs = Win32Windows(runtime), dxcam_outputs(dxcam)
    return lambda: game_output(windows, outputs)


def make_backend() -> Backend:
    """The DXGI backend (needs the dxcam package: `uv sync --locked` installs it on Windows)."""
    try:
        return DxgiBackend()
    except ImportError:
        raise CaptureError("screenshots need the dxcam package (uv sync --locked installs it)") from None


class WinCapture:
    """One frame of the game window: locate it, grab it, retry while the backend has no new frame."""

    def __init__(self, windows: WindowSource, backend: Backend, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):  # fmt: skip
        self.windows = windows
        self.backend = backend
        self.clock = clock
        self.sleep = sleep

    def grab(self, timeout: float = 5.0) -> Image.Image:
        end = self.clock() + timeout
        while True:
            win = self.windows.game_window()
            check_window(win)
            img = self.backend.grab(win)
            if img is not None:
                return img
            if self.clock() >= end:
                raise TimeoutError(f"no new frame from the {self.backend.name} capture in {timeout:g} s")
            self.sleep(0.016)


def default_capture(runtime: Path | None = None) -> WinCapture:
    return WinCapture(Win32Windows(runtime), make_backend())


def black_fraction(img: Image.Image, level: int = 8) -> float:
    """The share of pixels darker than `level` (luma) (a failed grab is all black)."""
    hist = img.convert("L").resize((64, 36)).histogram()
    return sum(hist[:level]) / sum(hist)


def main(argv: list[str] | None = None) -> int:
    """`python -m bg3ai.screen_win --check [--out shot.png]`: one grab, timed."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m bg3ai.screen_win")
    ap.add_argument("--check", action="store_true", help="grab one frame and report it")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--runtime", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        cap = WinCapture(Win32Windows(a.runtime), make_backend())
        t0 = time.monotonic()
        img = cap.grab()
        ms = (time.monotonic() - t0) * 1000
    except (CaptureError, TimeoutError, OSError) as e:
        print(f"FAIL: {e}")
        return 1
    black = black_fraction(img)
    if a.out:
        img.save(a.out)
    verdict = "FAIL (black frame)" if black > 0.98 else "OK"
    print(f"{verdict}: backend {cap.backend.name}, {img.width}x{img.height}, {ms:.0f} ms, {black:.0%} black"
          + (f", saved {a.out}" if a.out else ""))  # fmt: skip
    return 0 if verdict == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
