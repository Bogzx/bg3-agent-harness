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
input backend needs it in front anyway).

Without a presented display (no monitor attached, or it is off) DXGI duplication gives no frame at all (tudorpc
2026-12-16). Then WgcBackend captures the game window itself with Windows.Graphics.Capture, through one long-lived
ffmpeg `gfxcapture` process on the window's hwnd that writes raw frames to a pipe (no new Python dependency: no
small, dependable WGC binding was found on 2026-12-03). It sees only that window's client area, without the cursor:
other windows on the desktop never reach a screenshot. make_backend picks it when no monitor is present, and
otherwise falls back to it when DXGI has given no frame for FALLBACK_S.

`python -m bg3ai.screen_win --check` grabs one frame. The window is the largest visible top-level window of the
game process (the pid in runtime/game-current.json from bg3harness.game.winlaunch, else any bg3.exe/bg3_dx11.exe).
"""

from __future__ import annotations

import atexit
import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Protocol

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
    @property
    def name(self) -> str: ...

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
    """Finds the game window with bg3ai.win32 (Windows only). The game's process is looked up once and kept while
    it lives (same pid and start time): without a runtime folder each lookup is a `tasklist` (~1.4 s, tudorpc
    2026-12-16), which every grab of the doctor and `--check` paid."""

    def __init__(self, runtime: Path | None = None):
        from . import win32

        self.w = win32
        self.runtime = runtime
        self.found: tuple[int, int] | None = None  # (pid, start time) of the process that owned the game window
        win32.set_dpi_aware()  # physical pixels everywhere (window rects, the grab, SendInput)

    def pids(self) -> list[int]:
        from . import hostos

        rec = recorded_pid(self.runtime) if self.runtime else None
        if rec is not None and hostos.process_alive(rec):
            return [rec]
        return [pid for pid, _mb in hostos.windows_processes(GAME_EXES)]

    def game_window(self) -> GameWindow:
        from . import hostos

        if self.found is not None:
            pid, born = self.found
            if hostos.start_time(pid) == born and (got := self.window_of([pid])) is not None:
                return got[1]
            self.found = None
        got = self.window_of(self.pids())
        if got is None:
            raise CaptureError("no game window: is bg3.exe / bg3_dx11.exe running on this desktop?")
        if (born := hostos.start_time(got[0])) is not None:
            self.found = got[0], born
        return got[1]

    def window_of(self, pids: list[int]) -> tuple[int, GameWindow] | None:
        """(pid, window) of the game window among these processes' top-level windows."""
        owner: dict[int, int] = {}
        cands: list[GameWindow] = []
        for pid in pids:
            for hwnd in self.w.top_windows(pid):
                i = self.w.window_info(hwnd)
                owner[i.hwnd] = pid
                cands.append(GameWindow(i.hwnd, i.client, i.monitor, i.primary, i.minimized))
        win = pick_window(cands)
        return None if win is None else (owner[win.hwnd], win)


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


def game_target(windows: WindowSource, outputs: list[tuple[int, int, Rect]]) -> tuple[int, int, int] | None:
    """game_output plus the window's hwnd: (adapter, output, hwnd), what the recorder's ddagrab or gfxcapture needs."""
    try:
        win = windows.game_window()
        check_window(win)
        device, output, _rect = output_for(win, outputs)
    except CaptureError:
        return None
    return device, output, win.hwnd


def target_locator(runtime: Path | None = None) -> Callable[[], tuple[int, int, int] | None]:
    """game_target over this desktop (Windows only)."""
    import dxcam  # pyright: ignore[reportMissingImports]

    windows, outputs = Win32Windows(runtime), dxcam_outputs(dxcam)
    return lambda: game_target(windows, outputs)


def monitors_present(run: Callable[..., Any] = subprocess.run) -> int | None:
    """How many monitors Windows sees as present (PnP class Monitor, present only: a monitor that is off or unplugged
    is not); None when it can't tell. 0 means DXGI duplication has no frame to give."""
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
           "@(Get-PnpDevice -PresentOnly -Class Monitor -ErrorAction SilentlyContinue).Count"]  # fmt: skip
    try:
        r = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
        return int((r.stdout or "").strip()) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def wgc_args(ffmpeg: str, hwnd: int, size: tuple[int, int], fps: int) -> list[str]:
    """ffmpeg's gfxcapture of one window's client area (no cursor, no border) as raw BGRA frames of exactly `size` on
    stdout, at most `fps` a second. ffmpeg 8.1 gives a frame only when the window presents one (its dup_frames option,
    which repeats the last frame, is newer than 8.1.4): a window that shows nothing new gives none, and grab waits."""
    w, h = size
    graph = (f"gfxcapture=hwnd={hwnd}:capture_cursor=0:capture_border=0:max_framerate={fps}:width={w}:height={h},"
             "hwdownload,format=bgra")  # fmt: skip
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-filter_complex", graph,
            "-f", "rawvideo", "-pix_fmt", "bgra", "pipe:1"]  # fmt: skip


def read_exact(stream: IO[bytes], n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def spawn_pipe(args: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class WgcBackend:
    """Windows.Graphics.Capture of the game window through one ffmpeg gfxcapture process (per window and size; a new
    one when either changes or it exits). A reader thread keeps the newest frame; grab() returns a frame that arrived
    after it was called (so it shows the game after the agent's last action), or None to be asked again."""

    name = "wgc"

    def __init__(self, ffmpeg: str = "ffmpeg", fps: int = 5, wait_s: float = 1.0,
                 spawn: Callable[[list[str]], Any] = spawn_pipe):  # fmt: skip
        self.ffmpeg, self.fps, self.wait_s, self.spawn = ffmpeg, fps, wait_s, spawn
        self.proc: Any = None
        self.key: tuple[int, tuple[int, int]] | None = None
        self.cond = threading.Condition()
        self.seq = 0
        self.frame: bytes | None = None
        self.errors = b""
        atexit.register(self.close)

    def _pump(self, proc: Any, size: tuple[int, int]) -> None:
        n = size[0] * size[1] * 4
        while (data := read_exact(proc.stdout, n)) is not None:
            with self.cond:
                if proc is not self.proc:  # a closed process's last frames, of another window or size
                    return
                self.seq, self.frame = self.seq + 1, data
                self.cond.notify_all()

    def _drain(self, proc: Any) -> None:
        for line in iter(proc.stderr.readline, b""):
            self.errors = (self.errors + line)[-2000:]

    def _ensure(self, win: GameWindow) -> None:
        key = (win.hwnd, win.size)
        if self.proc is not None and self.key == key and self.proc.poll() is None:
            return
        self.close()
        self.proc, self.key = self.spawn(wgc_args(self.ffmpeg, win.hwnd, win.size, self.fps)), key
        for target, args in ((self._pump, (self.proc, win.size)), (self._drain, (self.proc,))):
            threading.Thread(target=target, args=args, daemon=True, name="wgc").start()

    def grab(self, win: GameWindow) -> Image.Image | None:
        with self.cond:
            after = self.seq
        self._ensure(win)
        with self.cond:
            self.cond.wait_for(lambda: self.seq > after, self.wait_s)
            data = self.frame if self.seq > after else None
        if data is None:
            return None
        from PIL import Image

        return Image.frombytes("RGB", win.size, data, "raw", "BGRX")

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()


FALLBACK_S = 2.0  # DXGI that has given no frame at all for this long has none to give (no presented display)


class FallbackBackend:
    """DXGI first; WGC for good once DXGI has given no frame at all for FALLBACK_S (a DXGI that delivered a frame
    once keeps its "no new frame" answers: the screen just hasn't changed)."""

    def __init__(self, first: Backend, second: Callable[[], Backend], clock: Callable[[], float] = time.monotonic,
                 after_s: float = FALLBACK_S):  # fmt: skip
        self.first, self.second, self.clock, self.after_s = first, second, clock, after_s
        self.active: Backend = first
        self.got_one = False
        self.since: float | None = None

    @property
    def name(self) -> str:
        return self.active.name

    def grab(self, win: GameWindow) -> Image.Image | None:
        if self.active is self.first:
            img = self.first.grab(win)
            if img is not None:
                self.got_one = True
                return img
            now = self.clock()
            self.since = now if self.since is None else self.since
            if self.got_one or now - self.since < self.after_s:
                return None
            self.active = self.second()
        return self.active.grab(win)


def output_locator(runtime: Path | None = None) -> Callable[[], tuple[int, int] | None]:
    """game_output over this desktop: the game window by bg3ai.win32, the outputs dxcam enumerated (Windows only)."""
    import dxcam  # pyright: ignore[reportMissingImports]

    windows, outputs = Win32Windows(runtime), dxcam_outputs(dxcam)
    return lambda: game_output(windows, outputs)


def make_backend(
    monitors: Callable[[], int | None] = monitors_present,
    dxgi: Callable[[], Backend] = DxgiBackend,
    wgc: Callable[[], Backend] = WgcBackend,
) -> Backend:
    """WGC when no monitor is present (DXGI has nothing to give then); else DXGI (the dxcam package: `uv sync
    --locked` installs it on Windows), falling back to WGC if DXGI never gives a frame."""
    if monitors() == 0:
        return wgc()
    try:
        return FallbackBackend(dxgi(), wgc)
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
        cap.windows.game_window()  # found once before the clock: the time printed is the grab's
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
