"""bg3ai.screen_win (Windows screenshots) on Linux with fake windows and backends, and ScreenCapture's Windows path:
window choice, rectangle maths, the backend choice, the retry on "no new frame", the black-frame check."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from bg3ai import screen
from bg3ai import screen_win as S  # noqa: N812
from PIL import Image

MON = (0, 0, 2560, 1440)


def win(client: S.Rect = (100, 50, 1380, 770), **kw: Any) -> S.GameWindow:
    return S.GameWindow(kw.get("hwnd", 1), client, kw.get("monitor", MON), kw.get("primary", True),
                        kw.get("minimized", False))  # fmt: skip


class Windows:
    def __init__(self, w: S.GameWindow):
        self.w = w

    def game_window(self) -> S.GameWindow:
        return self.w


class Frames:
    name = "fake"

    def __init__(self, frames: list[Image.Image | None]):
        self.frames = frames
        self.seen: list[S.GameWindow] = []

    def grab(self, win: S.GameWindow) -> Image.Image | None:
        self.seen.append(win)
        return self.frames.pop(0)


def fake_dxcam(rects: list[S.Rect]) -> Any:
    """A dxcam module: its factory's outputs (desc.DesktopCoordinates) and create()."""
    mod = types.ModuleType("dxcam")

    def output(r: S.Rect) -> Any:
        c = types.SimpleNamespace(left=r[0], top=r[1], right=r[2], bottom=r[3])
        return types.SimpleNamespace(desc=types.SimpleNamespace(DesktopCoordinates=c))

    setattr(mod, "__factory", types.SimpleNamespace(outputs=[[output(r) for r in rects]]))
    cam = mock.Mock()
    cam.grab.return_value = None
    mod.create = mock.Mock(return_value=cam)  # type: ignore[attr-defined]
    return mod


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class Geometry(unittest.TestCase):
    def test_largest_window_wins_and_empty_ones_skip(self) -> None:
        small, big, empty = win((0, 0, 200, 100), hwnd=2), win((0, 0, 1920, 1080), hwnd=3), win((5, 5, 5, 5), hwnd=4)
        self.assertEqual(S.pick_window([small, empty, big]), big)
        self.assertIsNone(S.pick_window([empty]))

    def test_recorded_pid(self) -> None:
        d = Path(tempfile.mkdtemp())
        self.assertIsNone(S.recorded_pid(d))
        (d / "game-current.json").write_text(json.dumps({"pid": 5000}))
        self.assertEqual(S.recorded_pid(d), 5000)


class Grab(unittest.TestCase):
    def test_retries_until_a_frame(self) -> None:
        img = Image.new("RGB", (4, 4))
        clock = Clock()
        cap = S.WinCapture(Windows(win()), Frames([None, None, img]), clock, clock.sleep)
        self.assertIs(cap.grab(), img)

    def test_times_out_without_frames(self) -> None:
        clock = Clock()
        cap = S.WinCapture(Windows(win()), Frames([None] * 1000), clock, clock.sleep)
        with self.assertRaises(TimeoutError):
            cap.grab(timeout=0.1)

    def test_minimized_window_is_an_error(self) -> None:
        cap = S.WinCapture(Windows(win(minimized=True)), Frames([Image.new("RGB", (1, 1))]))
        with self.assertRaisesRegex(S.CaptureError, "minimized"):
            cap.grab()

    def test_output_for_falls_back_to_the_centre_and_names_a_miss(self) -> None:
        outs = [(0, 0, (0, 0, 1920, 1080)), (1, 0, (1920, 0, 3840, 1080))]
        self.assertEqual(S.output_for(win((2000, 100, 3000, 900), monitor=(9, 9, 9, 9)), outs)[:2], (1, 0))
        with self.assertRaisesRegex(S.CaptureError, "no DXGI output"):
            S.output_for(win((5000, 0, 6000, 500), monitor=(9, 9, 9, 9)), outs)

    def test_backend_is_window_capture_with_or_without_a_monitor(self) -> None:
        # tudorpc 2026-12-16 (win-report.md Task 7): a monitor was on, so screenshots took DXGI duplication of the
        # window's rectangle on the screen, which shows whatever covers the game there; window capture sees the game
        # window alone (fairness), so it is the only backend, monitor or not, and never GDI
        with mock.patch.object(S, "monitors_present", lambda *_a: 1, create=True), \
             mock.patch.dict(sys.modules, {"dxcam": fake_dxcam([MON])}):  # fmt: skip
            b = S.make_backend()
        self.assertIsInstance(b, S.WgcBackend)
        self.assertEqual(b.name, "wgc")
        self.assertFalse(hasattr(S, "GdiBackend"))

    def test_black_fraction(self) -> None:
        self.assertEqual(S.black_fraction(Image.new("RGB", (640, 360))), 1.0)
        self.assertEqual(S.black_fraction(Image.new("RGB", (640, 360), (90, 60, 40))), 0.0)


class FakePipe:
    """ffmpeg's gfxcapture as WgcBackend spawns it: raw BGRA frames on stdout, then EOF (or none, still running)."""

    def __init__(self, frames: list[bytes]):
        self.stdout = io.BytesIO(b"".join(frames))
        self.stderr = io.BytesIO(b"")
        self.code: int | None = None
        self.killed = False

    def poll(self) -> int | None:
        return self.code

    def kill(self) -> None:
        self.killed, self.code = True, -9

    def wait(self) -> int:
        return self.code or 0


class WindowCapture(unittest.TestCase):
    """tudorpc 2026-12-16: no monitor attached, DXGI duplication gives no frames; ffmpeg's gfxcapture of the game
    window works there (win-report.md Task 5)."""

    def test_wgc_args_capture_the_window_alone(self) -> None:
        # fairness: the window's client area by its hwnd, no cursor, no border, never a monitor (other windows)
        self.assertEqual(S.wgc_args("ffmpeg", 1311462, (1280, 720), 5), [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-filter_complex",
            "gfxcapture=hwnd=1311462:capture_cursor=0:capture_border=0:max_framerate=5:width=1280:height=720,"
            "hwdownload,format=bgra", "-f", "rawvideo", "-pix_fmt", "bgra", "pipe:1"])  # fmt: skip

    def test_wgc_grab_returns_a_frame_that_came_after_the_call(self) -> None:
        bgra = bytes([1, 2, 3, 255, 10, 20, 30, 255])  # 2x1: blue 1, green 2, red 3; then 10, 20, 30
        procs: list[FakePipe] = []

        def spawn(args: list[str]) -> FakePipe:
            procs.append(FakePipe([bgra] if len(procs) else [bgra, bgra]))
            procs[-1].args = args  # type: ignore[attr-defined]
            return procs[-1]

        b = S.WgcBackend(spawn=spawn, wait_s=5.0)  # returns at the frame; the bound only stops a hang
        small = win((0, 0, 2, 1), hwnd=42)
        img = b.grab(small)
        assert img is not None
        self.assertEqual((img.size, img.getpixel((0, 0)), img.getpixel((1, 0))), ((2, 1), (3, 2, 1), (30, 20, 10)))
        self.assertIn("gfxcapture=hwnd=42:", " ".join(procs[0].args))  # type: ignore[attr-defined]
        procs[0].code = 0  # it ended (EOF): the next grab starts another
        self.assertIsNotNone(b.grab(small))
        self.assertEqual(len(procs), 2)
        b.grab(win((0, 0, 2, 1), hwnd=43))  # another window: a new process, the old one killed
        self.assertEqual(len(procs), 3)
        self.assertTrue(procs[1].killed)
        b.close()
        self.assertTrue(procs[2].killed)

    def test_wgc_grab_never_returns_a_frame_from_before_the_call(self) -> None:
        # review-wgc F3 (S1, rev's repro): one frame, the process still running; the next grab has no new frame
        bgra = bytes([1, 2, 3, 255, 10, 20, 30, 255])
        b = S.WgcBackend(spawn=lambda _args: FakePipe([bgra]), wait_s=0.2)
        small = win((0, 0, 2, 1), hwnd=42)
        self.assertIsNotNone(b.grab(small))
        self.assertIsNone(b.grab(small))
        b.close()

    def test_game_target_adds_the_hwnd(self) -> None:
        outs: list[tuple[int, int, S.Rect]] = [(0, 0, MON)]
        self.assertEqual(S.game_target(Windows(win(hwnd=99)), outs), (0, 0, 99))
        self.assertIsNone(S.game_target(Windows(win(minimized=True)), outs))

    def test_the_game_process_is_looked_up_once_while_it_lives(self) -> None:
        # win, tudorpc 2026-12-16 (Task 6): with no runtime folder (the doctor, --check) every game_window() ran
        # tasklist (~1.36 s of the 1.4 s per grab). Now once, again only when the process is gone or restarted.
        from bg3ai import hostos, win32

        tasklists: list[int] = []
        born = {42: 7}
        windows = {42: [9]}

        def processes(_names: Any = None) -> list[tuple[int, int]]:
            tasklists.append(1)
            return [(42, 100)]

        def info(hwnd: int) -> Any:
            return types.SimpleNamespace(hwnd=hwnd, client=(0, 0, 1280, 720), monitor=MON, primary=True,
                                         minimized=False)  # fmt: skip

        with mock.patch.object(win32, "set_dpi_aware", lambda: True), \
             mock.patch.object(hostos, "windows_processes", processes), \
             mock.patch.object(hostos, "start_time", lambda pid: born.get(pid)):  # fmt: skip
            w = S.Win32Windows()
            w.w = types.SimpleNamespace(top_windows=lambda pid: windows.get(pid, []), window_info=info)  # type: ignore[assignment]
            for _ in range(3):
                self.assertEqual(w.game_window().hwnd, 9)
            self.assertEqual(len(tasklists), 1)
            born[42] = 8  # the game restarted under the same pid: looked up again
            self.assertEqual(w.game_window().hwnd, 9)
            self.assertEqual(len(tasklists), 2)
            windows[42] = []  # its window is gone: looked up again, and the error names the game
            with self.assertRaises(S.CaptureError):
                w.game_window()
            self.assertEqual(len(tasklists), 3)

    def test_check_times_the_grab_not_the_game_lookup(self) -> None:
        # win, tudorpc 2026-12-16 (Task 6): --check printed 1621 ms, mostly tasklist finding the game (~1.36 s)
        now = [0.0]

        class Find:
            found = False

            def game_window(self) -> S.GameWindow:
                if not self.found:
                    self.found, now[0] = True, now[0] + 1.4  # tasklist, once (Win32Windows keeps the process)
                return win()

        class OneFrame(Frames):
            def grab(self, win: S.GameWindow) -> Image.Image | None:
                now[0] += 0.2
                return super().grab(win)

        out = io.StringIO()
        with mock.patch.object(S, "Win32Windows", lambda _runtime: Find()), \
             mock.patch.object(S, "make_backend", lambda: OneFrame([Image.new("RGB", (64, 36), (90, 90, 90))])), \
             mock.patch.object(S.time, "monotonic", lambda: now[0]), mock.patch("sys.stdout", out):  # fmt: skip
            self.assertEqual(S.main(["--check"]), 0)
        self.assertIn("backend fake, 64x36, 200 ms", out.getvalue())


class ScreenCaptureOnWindows(unittest.TestCase):
    def test_capture_uses_the_window_grab_under_the_lock(self) -> None:
        d = Path(tempfile.mkdtemp())
        frame = Image.new("RGB", (1920, 1080), (10, 200, 30))
        cap = screen.ScreenCapture(d, win=S.WinCapture(Windows(win()), Frames([frame, frame])))
        jpeg, full = cap.capture(max_width=1280)
        self.assertEqual(full.size, (1920, 1080))
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        path = cap.capture_png()
        self.assertEqual(Image.open(path).size, (1920, 1080))
        self.assertEqual(path.parent, d)

    @unittest.skipIf(sys.platform == "win32", "the Linux default (on Windows it is the DXGI capture)")
    def test_linux_keeps_the_layer(self) -> None:
        cap = screen.ScreenCapture(Path(tempfile.mkdtemp()))
        self.assertIsNone(cap.win)


if __name__ == "__main__":
    unittest.main()
