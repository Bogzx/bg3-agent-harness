"""bg3ai.screen_win (Windows screenshots) on Linux with fake windows and backends, and ScreenCapture's Windows path:
window choice, rectangle maths, the backend choice, the retry on "no new frame", the black-frame check."""

from __future__ import annotations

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

    def test_relative_and_clip(self) -> None:
        second = (2560, 0, 4480, 1080)
        self.assertEqual(S.relative((2600, 10, 3880, 730), second), (40, 10, 1320, 730))
        self.assertEqual(S.clip((-10, -20, 1280, 720), MON), (0, 0, 1280, 720))
        with self.assertRaises(S.CaptureError):
            S.clip((3000, 0, 3100, 100), MON)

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

    def test_dxgi_picks_the_output_showing_the_window(self) -> None:
        # the test machine: three 2560x1440 monitors side by side, the game on the middle one
        rects = [(0, 0, 2560, 1440), (2560, 0, 5120, 1440), (5120, 0, 7680, 1440)]
        mod = fake_dxcam(rects)
        b = S.DxgiBackend(mod)
        self.assertEqual(b.outputs, [(0, i, r) for i, r in enumerate(rects)])
        middle = win((2552, -8, 5128, 1432), monitor=rects[1], primary=False)  # a window a bit past its monitor
        self.assertIsNone(b.grab(middle))
        mod.create.assert_called_once_with(device_idx=0, output_idx=1, output_color="RGB", processor_backend="numpy")
        mod.create.return_value.grab.assert_called_once_with(region=(0, 0, 2560, 1432))
        b.grab(middle)
        self.assertEqual(mod.create.call_count, 1)  # one camera per output, reused

    def test_output_for_falls_back_to_the_centre_and_names_a_miss(self) -> None:
        outs = [(0, 0, (0, 0, 1920, 1080)), (1, 0, (1920, 0, 3840, 1080))]
        self.assertEqual(S.output_for(win((2000, 100, 3000, 900), monitor=(9, 9, 9, 9)), outs)[:2], (1, 0))
        with self.assertRaisesRegex(S.CaptureError, "no DXGI output"):
            S.output_for(win((5000, 0, 6000, 500), monitor=(9, 9, 9, 9)), outs)

    def test_backend_is_dxgi_only(self) -> None:
        with mock.patch.dict(sys.modules, {"dxcam": None}), self.assertRaisesRegex(S.CaptureError, "dxcam"):
            S.make_backend()  # not installed: no fallback
        with mock.patch.dict(sys.modules, {"dxcam": fake_dxcam([MON])}):
            self.assertEqual(S.make_backend().name, "dxgi")
        self.assertFalse(hasattr(S, "GdiBackend"))

    def test_black_fraction(self) -> None:
        self.assertEqual(S.black_fraction(Image.new("RGB", (640, 360))), 1.0)
        self.assertEqual(S.black_fraction(Image.new("RGB", (640, 360), (90, 60, 40))), 0.0)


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
