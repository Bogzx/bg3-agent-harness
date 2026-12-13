"""The guided `bg3bench submit`: in a terminal, after the render, open YouTube's upload page and the video's folder,
put the title on the clipboard, and ask for the uploaded video's URL.

Only when stdin is a terminal and none of --video, --dry-run and --no-open was given (`wanted`): a script or the
panel never waits for an answer. Each helper is swappable (tests) and a helper that fails is one plain line: the
submit goes on, the title stays printed above.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

UPLOAD_PAGE = "https://www.youtube.com/upload"
COPY_TIMEOUT_S = 5

# (name, command, needs): the first one on PATH whose display is there puts the title on the clipboard
CLIPBOARD_TOOLS: list[tuple[str, list[str], Callable[[], bool]]] = [
    ("clip.exe", ["clip"], lambda: sys.platform == "win32"),
    ("pbcopy", ["pbcopy"], lambda: sys.platform == "darwin"),
    ("wl-copy", ["wl-copy"], lambda: bool(os.environ.get("WAYLAND_DISPLAY"))),
    ("xclip", ["xclip", "-selection", "clipboard"], lambda: bool(os.environ.get("DISPLAY"))),
    ("xsel", ["xsel", "--clipboard", "--input"], lambda: bool(os.environ.get("DISPLAY"))),
]
TOOL_NAMES = "wl-copy, xclip, xsel, clip.exe"


def stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def ask_line(prompt: str, out: TextIO) -> str:
    """One line typed at the terminal ("" at end of input)."""
    print(prompt, end="", file=out, flush=True)
    return sys.stdin.readline()


def _need_display() -> None:
    """Off Windows and macOS, a browser or file manager needs DISPLAY or WAYLAND_DISPLAY. Without one (SSH, a headless
    box) webbrowser would start a console browser (lynx, w3m, $BROWSER) in this terminal and wait for it."""
    if sys.platform not in ("win32", "darwin") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise OSError("no display")


def open_page(url: str) -> None:
    _need_display()
    if not webbrowser.open(url):
        raise OSError("no browser found")


def open_folder(folder: Path) -> None:
    if sys.platform == "win32":
        getattr(os, "startfile")(str(folder))  # noqa: B009 (os.startfile exists on Windows only)
        return
    _need_display()
    subprocess.Popen(
        ["open" if sys.platform == "darwin" else "xdg-open", str(folder)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def copy_text(text: str) -> str | None:
    """Put `text` on the clipboard with the first tool found: its name, None when there is none."""
    for name, argv, usable in CLIPBOARD_TOOLS:
        if usable() and shutil.which(argv[0]):
            subprocess.run(
                argv,
                input=text.encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=COPY_TIMEOUT_S,
                check=True,
            )
            return name
    return None


@dataclass
class Guide:
    isatty: Callable[[], bool] = field(default_factory=lambda: stdin_is_tty)
    ask: Callable[[str, TextIO], str] = field(default_factory=lambda: ask_line)
    open_page: Callable[[str], None] = field(default_factory=lambda: open_page)
    open_folder: Callable[[Path], None] = field(default_factory=lambda: open_folder)
    copy: Callable[[str], str | None] = field(default_factory=lambda: copy_text)
    opened_page: bool = False  # the upload page opens once per command (a pairing has two videos)

    def wanted(self, a: Any) -> bool:
        return not (a.video or a.dry_run or a.no_open) and self.isatty()

    def url(self, out: TextIO, mp4: Path, title: str, prompt: str) -> str | None:
        """Open the upload page and the folder, copy the title, ask for the URL: None when Enter alone was typed."""
        if not self.opened_page:
            self.opened_page = True
            _try(out, lambda: self.open_page(UPLOAD_PAGE), "Opened YouTube's upload page in the browser.",
                 f"Couldn't open the browser ({{}}): go to {UPLOAD_PAGE}")  # fmt: skip
        _try(out, lambda: self.open_folder(mp4.parent), f"Opening the folder holding {mp4.name}.",
             f"Couldn't open the folder ({{}}): the video is {mp4}")  # fmt: skip
        try:
            tool = self.copy(title)
            print(
                f"The title is on the clipboard ({tool}): paste it as the video's title."
                if tool
                else f"No clipboard tool found ({TOOL_NAMES}): type the title above exactly.",
                file=out,
            )
        except Exception as e:  # noqa: BLE001 (any failure is one line: the title is printed above)
            print(f"Couldn't put the title on the clipboard ({e}): type the title above exactly.", file=out)
        return self.ask(prompt, out).strip() or None


def _try(out: TextIO, act: Callable[[], None], done: str, failed: str) -> None:
    try:
        act()
        print(done, file=out)
    except Exception as e:  # noqa: BLE001 (any failure is one line: the submit goes on)
        print(failed.format(e) + ".", file=out)
