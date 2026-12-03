"""Frame capture through Mesa's VK_LAYER_MESA_screenshot.

The game is launched with the layer enabled and a control socket (see
`launch_env`). The layer listens on an abstract unix socket; writing
`:capture=<file>.png;` makes it dump the next presented swapchain image to
`<output_dir>/<file>.png`. This captures exactly what the player sees,
UI included, independent of the compositor and of window focus.

The layer serves ONE control client at a time, and several processes want frames (the MCP server and
the human dashboard). So every capture takes an exclusive file lock (`<output_dir>/.lock`), connects,
captures, and disconnects before releasing the lock. The lock is held for roughly one frame plus the
PNG write.

On Windows there is no Mesa layer: ScreenCapture grabs the game window from the desktop instead (bg3ai.screen_win,
DXGI Desktop Duplication or a GDI grab), under the same lock.
"""

from __future__ import annotations

import contextlib
import io
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from .screen_win import WinCapture

from . import hostos

DEFAULT_SOCKET = "bg3ai-shot"
LOCK_NAME = ".lock"


@contextlib.contextmanager
def shot_lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """Exclusive inter-process lock around one capture (flock; released on close even if we crash)."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                hostos.lock(fd, blocking=False)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f"another process held the screen capture lock for {timeout:g}s (waited the whole time; "
                        "no frame was taken)"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            hostos.unlock(fd)
    finally:
        os.close(fd)  # closing the descriptor releases the flock (Windows: only eventually, hence unlock first)


def launch_env(output_dir: Path, socket_name: str = DEFAULT_SOCKET) -> dict[str, str]:
    """Environment variables that enable the capture layer for the game process."""
    return {
        "VK_LOADER_LAYERS_ENABLE": "VK_LAYER_MESA_screenshot",
        "VK_LAYER_MESA_SCREENSHOT_CONFIG": f"comms;control={socket_name};output_dir={output_dir};log_type=error",
    }


CONFIG_VAR = b"VK_LAYER_MESA_SCREENSHOT_CONFIG="


def layer_output_dir(socket_name: str = DEFAULT_SOCKET, proc: Path = Path("/proc")) -> Path | None:
    """The folder the running game's capture layer writes into: output_dir in the VK_LAYER_MESA_SCREENSHOT_CONFIG of
    the processes whose layer listens on `socket_name` (the game and its launcher wrappers carry the same value).
    None when no process carries it, or when two disagree (two games). v010 window 9: a bridge from another checkout
    (w8-fixes) waited 5 s in its own runtime/shots while the game, launched from w9-fixes, wrote every PNG there."""
    found: set[str] = set()
    for env in proc.glob("[0-9]*/environ"):
        try:
            data = env.read_bytes()
        except OSError:  # gone, or another user's
            continue
        for var in data.split(b"\0"):
            if not var.startswith(CONFIG_VAR):
                continue
            opts = dict(
                kv.split("=", 1) for kv in var[len(CONFIG_VAR) :].decode(errors="replace").split(";") if "=" in kv
            )
            if opts.get("control") == socket_name and opts.get("output_dir"):
                found.add(opts["output_dir"])
    return Path(found.pop()) if len(found) == 1 else None


class ScreenCapture:
    def __init__(self, output_dir: Path, socket_name: str = DEFAULT_SOCKET, win: "WinCapture | None" = None):
        """`win`: the Windows capture (bg3ai.screen_win); made by default on Windows, where there is no layer."""
        if win is None and sys.platform == "win32":
            from .screen_win import default_capture

            win = default_capture(Path(os.environ.get("BG3AI_RUNTIME") or Path(output_dir).parent))
        self.win = win
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.socket_name = socket_name
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._counter = 0
        self.lock_path = self.output_dir / LOCK_NAME

    def _connect(self) -> socket.socket:
        if self._sock is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2.0)
            # The layer accepts one client; it only polls on present, so the
            # handshake arrives after the next frame.
            s.connect("\0" + self.socket_name)
            try:
                s.recv(4096)
            except TimeoutError:
                pass
            self._sock = s
        return self._sock

    def _drop(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def capture_png(self, timeout: float = 5.0) -> Path:
        """Ask the layer for the next frame and return the PNG path."""
        with self._lock, shot_lock(self.lock_path):
            self._counter += 1
            name = f"shot_{os.getpid()}_{self._counter:06d}.png"
            target = self.output_dir / name
            if self.win is not None:
                self.win.grab(timeout).save(target)
                return target
            try:
                for attempt in range(2):
                    try:
                        self._connect().sendall(f":capture={name};".encode())
                        break
                    except OSError:
                        self._drop()
                        if attempt:
                            raise RuntimeError(
                                "screenshot layer not reachable; is the game running with the capture layer enabled?"
                            )
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    # The layer writes <name>.tmp and renames when complete.
                    if target.exists():
                        return target
                    time.sleep(0.02)
                raise TimeoutError(f"game did not present a frame in time (minimized or loading?): no {target}")
            finally:
                # Never keep the layer's single control slot between captures.
                self._drop()

    def capture(self, max_width: int = 1280, quality: int = 80, keep: bool = False) -> tuple[bytes, "Image.Image"]:
        """Capture and return (jpeg_bytes, full_res_image)."""
        from PIL import Image

        if self.win is not None and not keep:  # no PNG round trip on Windows
            with self._lock, shot_lock(self.lock_path):
                img = self.win.grab().convert("RGB")
        else:
            path = self.capture_png()
            img = Image.open(path).convert("RGB")
            img.load()
            if not keep:
                path.unlink(missing_ok=True)
        small = img
        if img.width > max_width:
            h = round(img.height * max_width / img.width)
            small = img.resize((max_width, h), Image.LANCZOS)
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=quality)
        return buf.getvalue(), img
