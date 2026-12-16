"""The screen recorder: one ffmpeg process that records the game into rolling MP4 segments and tees a low-rate MJPEG
stream for the live view. Moved from the playthrough app (bg3play.recorder is this module) so a bench run can record
too.

    ffmpeg -f x11grab [-window_id <id>] -i :1  ->  scale 1280x720, h264_nvenc, 15 fps (playthrough.toml [recording])
        -> <out>/rec-<t0>-0000.mp4, -0001.mp4 ...  (fragmented MP4: a crash keeps what was written)
        -> <out>/rec-<t0>.csv                       (ffmpeg's segment list: file, start s, end s)
        -> stdout: multipart JPEG at 3 fps          (MjpegParser -> LiveFrame -> /api/v1/screen.mjpg)
    <out>/index.json: {"v": 1, "segments": [{file, run, start, end, bytes}], "events": [{t, ev, ...}]} with
    wall-clock (epoch s) start/end, so replay maps an event time to (segment, offset). start = the run's spawn time +
    ffmpeg's segment start. events: why the recording has a gap: {"ev": "start", "after"} (what it waited for),
    {"ev": "stop", "reason"} (the guard's reason carries its numbers), {"ev": "exit", "code"} (ffmpeg crashed).

`Recorder.poll()` (one thread calls it every second; tests call it with a fake clock) starts ffmpeg while the game
runs, the recording is enabled and the guard is quiet (GUARD_COOLDOWN_S after it clears); stops it when the game
exits, the guard trips (RAM/heat/disk), it
is disabled or its format changed (`Recorder.configure`: a playthrough's [recording] enabled, fps and height);
restarts a crashed ffmpeg with backoff; keeps the index; deletes the oldest finished segments above the disk cap.
ffmpeg needs DISPLAY/XAUTHORITY like the game (memory: runner display env).

Live probe 2026-10-21 (research/ovh/live1.md 7): `-window_id` on the BG3 window ("Baldur's Gate 3 (1920x1080) -
(Vulkan) ...") gives real frames under rootless Xwayland; the root window is black, so "window" is the default mode.
Cost with the game running: ffmpeg ~60 % of one core, RSS ~300 MB, +162 MiB VRAM, NVENC 0-4 %.

Windows (no X): the probe waits for bg3.exe / bg3_dx11.exe and grabs the monitor showing the game window with ffmpeg's
`ddagrab` (DXGI desktop duplication, ffmpeg >= 6.1; sees GPU-presented windows; the game must be in front): the
window's DXGI adapter and output come from bg3ai.screen_win.output_locator (the screenshot tool's mapping), since
output order isn't screen order and a machine can have two (live, 2026-12-03). ddagrab runs as the filter
graph's source on that adapter's D3D11 device (-init_hw_device d3d11va=dda:<adapter> -filter_hw_device dda). No GDI
grab: gdigrab of BG3's Vulkan window was all black and ddagrab passed live (2026-12-03). Encoder:
h264_amf (AMD), h264_nvenc (NVIDIA) or libx264, whichever bg3harness.doctor's test encode found. ffmpeg's stdin is a
pipe there and stop() sends it "q" (ffmpeg closes the open segment and its list row): Popen.terminate is
TerminateProcess on Windows, which would cut the segment's last fragment.

Windows without a presented display (no monitor attached, or it is off: tudorpc 2026-12-16) gives DXGI duplication no
frame at all, so ddagrab waits forever. There the recorder captures the game window itself with ffmpeg's `gfxcapture`
(Windows.Graphics.Capture, ffmpeg >= 8.1) by its hwnd: the same graph and encoders after the source, and other windows
and overlays stay out of the video. ddagrab stays the default where it works; the probe switches when the ffmpeg has
gfxcapture and either no monitor is present or a ddagrab probe gets no frame in DDAGRAB_PROBE_S (grab_chooser). A run
whose ffmpeg writes no segment and no log line gets that named ("no frame from ..."): ffmpeg at -loglevel warning
prints nothing while its source waits for a first frame.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any, Protocol, TypeGuard

from bg3ai import hostos

INDEX_VERSION = 1
GAME_COMM = "bg3"
GAME_TITLE_RE = re.compile(r"Baldur's Gate 3")
BACKOFF_S = (5.0, 10.0, 20.0, 40.0, 60.0)
STABLE_RUN_S = 60.0  # a run that lasted this long resets the crash backoff
NO_FRAME_S = 20.0  # a run with no segment bytes and no ffmpeg log line after this long gets "no frame" named
DDAGRAB_PROBE_S = 5.0  # Windows: a ddagrab probe that gets no frame in this long means DXGI has nothing to give
WINDOWS_GRABS = ("ddagrab", "gfxcapture")  # ffmpeg's stdin stays a pipe for stop()'s "q"
GUARD_COOLDOWN_S = 5.0  # after the guard trips, stay stopped this long after it clears (its hysteresis keeps a
# level hovering at a limit from restarting ffmpeg every few seconds). Was 120 s: launch pilot 2026-10-29, Opus's run
# lost its last 81 s (the win) to a RAM dip.


def is_obj(v: object) -> TypeGuard[dict[str, Any]]:
    """A parsed JSON object (isinstance on an Any gives pyright dict[Unknown, Unknown])."""
    return isinstance(v, dict)


@dataclass(frozen=True)
class Capture:
    """What to grab: the whole X display, or one window on it (x11grab). Windows: grab="ddagrab" (display =
    "<DXGI adapter index>:<output index>"), or grab="gfxcapture" (display = the adapter index, window_id = the game
    window's hwnd in decimal; None: the game's exe name)."""

    display: str = ":1"
    window_id: str | None = None
    grab: str = "x11grab"


@dataclass(frozen=True)
class RecordSpec:
    out_dir: Path
    width: int = 1280
    height: int = 720
    fps: int = 15
    encoder: str = "h264_nvenc"  # or libx264 (CPU fallback)
    segment_s: int = 600
    live_fps: float = 3.0
    live_width: int = 640
    live: bool = True
    source: tuple[str, ...] = ()  # input args instead of x11grab (tests: -f lavfi -i testsrc)
    duration_s: float | None = None  # stop after this long (tests)


ENCODER_ARGS: dict[str, tuple[str, ...]] = {
    "h264_nvenc": ("-preset", "p4", "-rc", "vbr", "-cq", "28", "-b:v", "0"),
    "libx264": ("-preset", "ultrafast", "-crf", "28"),
    "h264_amf": ("-quality", "speed", "-rc", "cqp", "-qp_i", "28", "-qp_p", "28"),
}
ENCODER_ENV = "BG3AI_BENCH_RECORD_ENCODER"  # this run's encoder; else the machine's setting (encoder_file)


def encoder_file(env: Mapping[str, str], home: Path | None = None) -> Path:
    """This machine's bench recording encoder setting, written once by bg3harness.doctor from its test encode:
    $BG3AI_CONFIG_DIR (default $XDG_CONFIG_HOME/bg3ai, else ~/.config/bg3ai; on Windows %LOCALAPPDATA%\\bg3ai, where
    a Windows user looks, not a Linux-style .config in the home folder: QA Q1-08) / record-encoder, the encoder's
    name."""
    if base := env.get("BG3AI_CONFIG_DIR"):
        return Path(base) / "record-encoder"
    if hostos.WINDOWS:
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else (home or Path.home()) / "AppData" / "Local") / "bg3ai" / "record-encoder"
    xdg = env.get("XDG_CONFIG_HOME")
    root = Path(xdg) if xdg else (home or Path.home()) / ".config"
    return root / "bg3ai" / "record-encoder"


def machine_encoder(env: Mapping[str, str], home: Path | None = None) -> tuple[str | None, str]:
    """(the bench recording's encoder, where it was set): $BG3AI_BENCH_RECORD_ENCODER, else encoder_file's name;
    (None, the file's path) with neither. No default: an encoder this machine can't run kills every recorded run."""
    if encoder := env.get(ENCODER_ENV):
        return encoder, ENCODER_ENV
    path = encoder_file(env, home)
    try:
        return path.read_text(encoding="utf-8").strip() or None, str(path)
    except FileNotFoundError:
        return None, str(path)


def bench_encoder(env: Mapping[str, str], home: Path | None = None) -> str:
    """machine_encoder's encoder; none, or one ENCODER_ARGS lacks, is refused (with the fix) before any run."""
    encoder, where = machine_encoder(env, home)
    if encoder is None:
        raise ValueError(
            f"no bench recording encoder set: run `uv run python -m bg3harness.doctor` (it writes {where} from its "
            f"test encode), or set {ENCODER_ENV}=libx264 (CPU), h264_nvenc (NVIDIA) or "
            f"h264_amf (AMD), or BG3AI_BENCH_RECORD=0"
        )
    if encoder not in ENCODER_ARGS:
        raise ValueError(f"{where}={encoder!r}: one of {sorted(ENCODER_ARGS)}")
    return encoder


def sized(spec: RecordSpec, fps: int, height: int) -> RecordSpec:
    """The spec at a playthrough's [recording] fps and height, 16:9 (an even width, as h264 needs)."""
    return replace(spec, fps=fps, height=height, width=2 * round(height * 8 / 9))


def run_prefix(t0: float) -> str:
    return f"rec-{int(t0)}"


def ffmpeg_args(spec: RecordSpec, capture: Capture, prefix: str, ffmpeg: str = "ffmpeg") -> list[str]:
    """The ffmpeg command line (pure). Outputs go to spec.out_dir/<prefix>-NNNN.mp4 and <prefix>.csv; the live MJPEG
    goes to stdout."""
    if spec.encoder not in ENCODER_ARGS:
        raise ValueError(f"unknown encoder {spec.encoder!r} (one of {sorted(ENCODER_ARGS)})")
    pre = "[0:v]"  # the graph's source: the input, or a source filter and what its frames need first
    if spec.source:
        src = list(spec.source)
    elif capture.grab == "ddagrab":  # D3D11 frames on the GPU: download them for the scale/pad/split below
        adapter, _, output = capture.display.rpartition(":")
        src = ["-init_hw_device", f"d3d11va=dda:{adapter or 0}", "-filter_hw_device", "dda"]
        pre = f"ddagrab=output_idx={output}:framerate={spec.fps}:draw_mouse=0,hwdownload,format=bgra,"
    elif capture.grab == "gfxcapture":  # Windows.Graphics.Capture of the game window alone, client area, no cursor
        src = ["-init_hw_device", f"d3d11va=dda:{capture.display or 0}", "-filter_hw_device", "dda"]
        target = f"hwnd={capture.window_id}" if capture.window_id else "window_exe=^bg3(_dx11)?\\.exe$"
        pre = f"gfxcapture={target}:max_framerate={spec.fps}:capture_cursor=0,hwdownload,format=bgra,"
    else:
        src = ["-f", "x11grab", "-framerate", str(spec.fps), "-draw_mouse", "0"]
        if capture.window_id:
            src += ["-window_id", capture.window_id]
        src += ["-i", capture.display]
    w, h = spec.width, spec.height
    rec = (
        f"{pre}fps={spec.fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
    )
    if spec.live:
        graph = f"{rec},split=2[rec][lv0];[lv0]fps={spec.live_fps:g},scale={spec.live_width}:-2[lv]"
    else:
        graph = f"{rec}[rec]"
    out = Path(spec.out_dir)
    # Windows: stdin stays open for stop()'s "q"
    stdin = [] if capture.grab in WINDOWS_GRABS else ["-nostdin"]
    args = [ffmpeg, "-hide_banner", "-loglevel", "warning", *stdin, "-y"]
    if spec.duration_s is not None:
        args += ["-t", f"{spec.duration_s:g}"]
    args += [
        *src,
        "-filter_complex",
        graph,
        "-map",
        "[rec]",
        "-c:v",
        spec.encoder,
        *ENCODER_ARGS[spec.encoder],
        "-g",
        str(spec.fps * 2),
        "-f",
        "segment",
        "-segment_time",
        str(spec.segment_s),
        "-reset_timestamps",
        "1",
        "-segment_format",
        "mp4",
        "-segment_format_options",
        "movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-segment_list",
        str(out / f"{prefix}.csv"),
        "-segment_list_type",
        "csv",
        "-segment_list_flags",
        "live",
        str(out / f"{prefix}-%04d.mp4"),
    ]
    if spec.live:
        args += ["-map", "[lv]", "-c:v", "mjpeg", "-q:v", "7", "-f", "mpjpeg", "pipe:1"]
    return args


# ------------------------------------------------------------ segment index (pure)


def parse_segment_list(text: str) -> list[tuple[str, float, float]]:
    """ffmpeg's csv segment list -> (file, start s, end s) per finished segment."""
    out: list[tuple[str, float, float]] = []
    for line in text.splitlines():
        parts = line.strip().rsplit(",", 2)
        if len(parts) != 3:
            continue
        try:
            out.append((Path(parts[0]).name, float(parts[1]), float(parts[2])))
        except ValueError:
            continue
    return out


def run_segments(
    prefix: str,
    t0: float,
    listed: list[tuple[str, float, float]],
    files: list[str],
    sizes: dict[str, int],
    ended_at: float | None,
) -> list[dict[str, Any]]:
    """One run's index rows: the listed (finished) segments, then files on disk the list doesn't have yet (the one
    being written; after a crash the last one, closed at `ended_at`)."""
    rows: list[dict[str, Any]] = [
        {"file": f, "run": prefix, "start": round(t0 + s, 3), "end": round(t0 + e, 3), "bytes": sizes.get(f, 0)}
        for f, s, e in listed
    ]
    seen = {r["file"] for r in rows}
    start = t0 + (listed[-1][2] if listed else 0.0)
    for f in sorted(x for x in files if x.startswith(prefix + "-") and x.endswith(".mp4") and x not in seen):
        rows.append(
            {
                "file": f,
                "run": prefix,
                "start": round(start, 3),
                "end": round(ended_at, 3) if ended_at is not None else None,
                "bytes": sizes.get(f, 0),
            }
        )
    return rows


def over_cap(segments: list[dict[str, Any]], cap_bytes: int) -> list[dict[str, Any]]:
    """The oldest finished segments to delete so the total fits under cap_bytes (the open one is never deleted)."""
    total = sum(s["bytes"] for s in segments)
    out: list[dict[str, Any]] = []
    for s in sorted(segments, key=lambda s: s["start"]):
        if total <= cap_bytes:
            break
        if s["end"] is None:
            continue
        out.append(s)
        total -= s["bytes"]
    return out


def locate(segments: list[dict[str, Any]], t: float) -> tuple[dict[str, Any], float] | None:
    """The segment showing wall-clock time t and the offset into it (s), or None when nothing was recorded then."""
    for s in sorted(segments, key=lambda s: s["start"]):
        end = s["end"] if s["end"] is not None else float("inf")
        if s["start"] <= t < end:
            return s, round(t - s["start"], 3)
    return None


# ------------------------------------------------------------ live MJPEG


class MjpegParser:
    """Splits ffmpeg's mpjpeg output (boundary, headers with Content-length, JPEG bytes) into frames."""

    def __init__(self, max_frame: int = 4 * 1024 * 1024):
        self.buf = b""
        self.max_frame = max_frame

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        frames: list[bytes] = []
        while True:
            head_end = self.buf.find(b"\r\n\r\n")
            if head_end < 0:
                if len(self.buf) > 64 * 1024:  # garbage without headers
                    self.buf = b""
                return frames
            m = re.search(rb"(?i)content-length:\s*(\d+)", self.buf[:head_end])
            if not m:
                self.buf = self.buf[head_end + 4 :]
                continue
            n = int(m.group(1))
            if n > self.max_frame:
                self.buf = self.buf[head_end + 4 :]
                continue
            body = head_end + 4
            if len(self.buf) < body + n:
                return frames
            frames.append(self.buf[body : body + n])
            self.buf = self.buf[body + n :]


class LiveFrame:
    """The newest live JPEG; readers wait for the next one."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.seq = 0
        self.data: bytes | None = None
        self.closed = False

    def put(self, data: bytes) -> None:
        with self.cond:
            self.seq += 1
            self.data = data
            self.cond.notify_all()

    def get(self, after: int = -1, timeout: float = 0.0) -> tuple[int, bytes | None]:
        """(seq, frame) newer than `after`; with a timeout waits for one, else returns the current one."""
        with self.cond:
            if timeout > 0:
                self.cond.wait_for(lambda: self.seq > after or self.closed, timeout)
            return self.seq, self.data

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.cond.notify_all()


def pump_mjpeg(stream: IO[bytes], frame: LiveFrame) -> None:
    parser = MjpegParser()
    read = getattr(stream, "read1", stream.read)
    while chunk := read(65536):
        for f in parser.feed(chunk):
            frame.put(f)


# ------------------------------------------------------------ process, probe, guard


class Proc(Protocol):
    stdout: IO[bytes] | None

    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def spawn_ffmpeg(args: list[str], log: Path) -> Proc:
    """ffmpeg with its stderr in log, and a stdin pipe for Recorder.stop's "q" when ffmpeg_args left out -nostdin
    (Windows: ddagrab), so the args alone decide both."""
    stdin = subprocess.DEVNULL if "-nostdin" in args else subprocess.PIPE
    with log.open("ab") as err:
        return subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE, stderr=err)


def game_running(proc: Path = Path("/proc")) -> bool:
    """A process of this user whose comm is "bg3" exists (bg3ai.metrics.game_pid's test, without the RSS pick).
    Windows: a bg3.exe / bg3_dx11.exe runs."""
    if hostos.WINDOWS:
        return bool(hostos.windows_processes())
    assert sys.platform != "win32"
    me = os.getuid()
    try:
        for d in proc.iterdir():
            try:
                if (
                    d.name.isdigit()
                    and d.stat().st_uid == me
                    and (d / "comm").read_text(encoding="utf-8").strip() == GAME_COMM
                ):
                    return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def find_window(tree: str, title: re.Pattern[str] = GAME_TITLE_RE) -> str | None:
    """The id of the biggest window whose name matches, from `xwininfo -root -tree` output."""
    best: tuple[int, str] | None = None
    for line in tree.splitlines():
        m = re.match(r'\s*(0x[0-9a-fA-F]+) "(.*)":.*?(\d+)x(\d+)\+', line)
        if m and title.search(m.group(2)):
            area = int(m.group(3)) * int(m.group(4))
            best = (area, m.group(1)) if best is None or area > best[0] else best
    return best[1] if best else None


def game_probe(
    display: str = ":1",
    mode: str = "window",
    running: Callable[[], bool] = game_running,
    tree: Callable[[str], str] | None = None,
) -> Callable[[], Capture | None]:
    """The default probe: None while the game isn't running (or its window isn't up yet in window mode)."""

    def xwininfo(d: str) -> str:
        r = subprocess.run(
            ["xwininfo", "-root", "-tree", "-display", d],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
        return r.stdout

    get_tree = tree or xwininfo

    def probe() -> Capture | None:
        if not running():
            return None
        if mode == "display":
            return Capture(display)
        wid = find_window(get_tree(display))
        return Capture(display, wid) if wid else None

    return probe


def ddagrab_gets_frame(ffmpeg: str, adapter: int, output: int, timeout: float = DDAGRAB_PROBE_S,
                       run: Callable[..., Any] = subprocess.run) -> bool:  # fmt: skip
    """One ddagrab frame from that output within `timeout` (DXGI gives a new duplication its first frame at once
    when a display is presented; with none, ffmpeg waits forever and is killed here)."""
    graph = f"ddagrab=output_idx={output}:framerate=5:draw_mouse=0,hwdownload,format=bgra"
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-init_hw_device", f"d3d11va=dda:{adapter}",
            "-filter_hw_device", "dda", "-filter_complex", graph, "-frames:v", "1", "-f", "null", "-"]  # fmt: skip
    try:
        return run(args, capture_output=True, timeout=timeout, check=False).returncode == 0
    except subprocess.TimeoutExpired:
        return False
    except OSError:
        return False


def ffmpeg_has_filter(ffmpeg: str, name: str, run: Callable[..., Any] = subprocess.run) -> bool:
    try:
        r = run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=20, check=False)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and re.search(rf"\b{re.escape(name)}\b", r.stdout or "") is not None


def choose_grab(has_gfx: bool, monitors: int | None, ddagrab_ok: Callable[[], bool]) -> tuple[str, str]:
    """(grab, why): ddagrab where it works, gfxcapture when this ffmpeg has it and DXGI duplication has nothing to
    give (no monitor present, or the ddagrab probe got no frame). Without gfxcapture, ddagrab (its own error then)."""
    if not has_gfx:
        return "ddagrab", "this ffmpeg has no gfxcapture"
    if monitors == 0:
        return "gfxcapture", "no monitor attached: DXGI duplication gets no frames"
    if ddagrab_ok():
        return "ddagrab", "a ddagrab probe got a frame"
    return "gfxcapture", f"a ddagrab probe got no frame in {DDAGRAB_PROBE_S:g} s"


def grab_chooser(
    ffmpeg: str = "ffmpeg",
    has_gfx: Callable[[], bool] | None = None,
    monitors: Callable[[], int | None] | None = None,
    ddagrab_ok: Callable[[int, int], bool] | None = None,
    warn: Callable[[str], None] = lambda _msg: None,
) -> Callable[[tuple[int, int]], str]:
    """choose_grab per (adapter, output), decided once each (the probe runs every second) and said through warn.
    Defaults: `ffmpeg -filters`, bg3ai.screen_win.monitors_present, ddagrab_gets_frame."""
    machine: list[tuple[bool, int | None]] = []
    chosen: dict[tuple[int, int], str] = {}

    def probe_ddagrab(adapter: int, output: int) -> bool:
        return ddagrab_gets_frame(ffmpeg, adapter, output)

    def pick(at: tuple[int, int]) -> str:
        if at not in chosen:
            if not machine:
                if monitors is None:
                    from bg3ai import screen_win

                    count = screen_win.monitors_present()
                else:
                    count = monitors()
                machine.append(((has_gfx or (lambda: ffmpeg_has_filter(ffmpeg, "gfxcapture")))(), count))
            gfx, count = machine[0]
            grab, why = choose_grab(gfx, count, lambda: (ddagrab_ok or probe_ddagrab)(*at))
            chosen[at] = grab
            warn(f"recorder: {grab} capture of the game ({why})")
        return chosen[at]

    return pick


def windows_probe(
    running: Callable[[], bool] = game_running,
    locate: Callable[[], tuple[int, int, int] | None] | None = None,
    runtime: Path | None = None,
    choose: Callable[[tuple[int, int]], str] | None = None,
    warn: Callable[[str], None] = lambda _msg: None,
) -> Callable[[], Capture | None]:
    """Windows' probe: None while no game process runs, else the capture of the game window (None while it has no
    window to capture): ddagrab of the DXGI adapter and output showing it, or gfxcapture of its hwnd (choose; default
    grab_chooser(warn=warn)). locate: (adapter, output, hwnd) of the game window, default
    bg3ai.screen_win.target_locator(runtime) (runtime/game-current.json names the game's pid)."""
    if locate is None:
        from bg3ai import screen_win

        locate = screen_win.target_locator(runtime)
    where, pick = locate, choose or grab_chooser(warn=warn)

    def probe() -> Capture | None:
        at = where() if running() else None
        if not at:
            return None
        if pick((at[0], at[1])) == "gfxcapture":
            return Capture(str(at[0]), str(at[2]), grab="gfxcapture")
        return Capture(f"{at[0]}:{at[1]}", grab="ddagrab")

    return probe


THERMAL_RX = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) cpu=(\S+) acpi=\S+ amdgpu=(\S+) nvme=\S+ nv=\[([^\]]*)\]")


def _int(s: str) -> int | None:
    try:
        return int(float(s))
    except ValueError:
        return None


def thermal_reading(line: str) -> tuple[int | None, int | None]:
    """(CPU C, GPU C) of a runtime/thermal.log line (bg3harness/ramwatch.py thermal_line), (None, None) otherwise."""
    m = THERMAL_RX.match(line)
    if not m:
        return None, None
    nv = m.group(4)
    gpu = _int(nv.split(",")[0]) if nv else None
    return _int(m.group(2)), gpu if gpu is not None else _int(m.group(3))


def mem_available_mb(meminfo: str) -> int | None:
    m = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo, re.MULTILINE)
    return int(m.group(1)) // 1024 if m else None


def disk_free_mb(path: Path) -> int | None:
    try:
        return shutil.disk_usage(path).free // 1024**2
    except OSError:
        return None


@dataclass(frozen=True)
class GuardLimits:
    min_avail_mb: int = 1500
    max_cpu_c: int = 90  # below ramwatch's heat pause (92 C): recording is the first thing to give up
    # No GPU limit (owner 2026-11-18: "you can put no limit on gpu temp overall and remove it"; the old 82 C, tuned
    # for dev2's RTX 3050, stopped dev1's RX 6800 recordings 417 times within its spec)
    stale_s: float = 30.0  # thermal lines older than this are ignored
    min_disk_mb: int = 1024  # free space on the recording's filesystem
    # Hysteresis: once tripped, the guard clears only this far inside the limits (ffmpeg's own ~300 MB RSS would
    # otherwise trip it again as soon as it restarts)
    resume_ram_mb: int = 400
    resume_heat_c: int = 3
    resume_disk_mb: int = 512


def resource_guard(
    thermal_log: Path,
    limits: GuardLimits | None = None,
    clock: Callable[[], float] | None = None,
    meminfo: Path = Path("/proc/meminfo"),
    disk: Path | None = None,
    free_mb: Callable[[Path], int | None] | None = None,
) -> Callable[[], str | None]:
    """The default guard: a reason to stop recording (low RAM, hot CPU from thermal.log, little free space on
    `disk`'s filesystem), or None. A reason says its numbers; while tripped, the limits are the resume levels."""
    now = clock or time.time
    limits = limits or GuardLimits()
    held: list[str | None] = [None]

    def check() -> str | None:
        on = held[0] is not None
        floor = limits.min_avail_mb + (limits.resume_ram_mb if on else 0)
        try:
            avail = mem_available_mb(meminfo.read_text(encoding="utf-8"))
        except OSError:
            avail = None
        if avail is not None and avail < floor:
            return f"ram: {avail} MB available < {floor}"
        if disk is not None:
            free = (free_mb or disk_free_mb)(disk)
            dfloor = limits.min_disk_mb + (limits.resume_disk_mb if on else 0)
            if free is not None and free < dfloor:
                return f"disk: {free} MB free < {dfloor}"
        try:
            st = thermal_log.stat()
            if now() - st.st_mtime > limits.stale_s:
                return None
            with thermal_log.open("rb") as f:
                f.seek(max(0, st.st_size - 512))
                last = f.read().decode("utf-8", "replace").strip().splitlines()[-1:]
        except OSError:
            return None
        cpu = thermal_reading(last[0])[0] if last else None
        cool = limits.resume_heat_c if on else 0
        if cpu is not None and cpu >= limits.max_cpu_c - cool:
            return f"heat: cpu {cpu} C >= {limits.max_cpu_c - cool}"
        return None

    def guard() -> str | None:
        held[0] = check()
        return held[0]

    return guard


# ------------------------------------------------------------ the recorder


@dataclass
class Run:
    prefix: str
    t0: float
    capture: Capture
    proc: Proc
    spec: RecordSpec
    ended_at: float | None = None
    pump: threading.Thread | None = None
    log_at: int = 0  # ffmpeg.log's size when this run started
    no_frame: str | None = None  # its "no frame" cause, once said


@dataclass
class Recorder:
    spec: RecordSpec
    probe: Callable[[], Capture | None]
    clock: Callable[[], float]
    guard: Callable[[], str | None] = lambda: None
    spawn: Callable[[list[str], Path], Proc] = spawn_ffmpeg
    ffmpeg: str = "ffmpeg"
    cap_bytes: int = 20 * 1024**3
    enabled: bool = True
    live: LiveFrame = field(default_factory=LiveFrame)
    run: Run | None = None
    reason: str = "starting"
    crashes: int = 0
    last_exit: int | None = None
    last_cause: str | None = None  # Windows: the last exit's "no frame" cause
    next_start: float = 0.0
    guard_until: float = 0.0
    segments: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    events: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # the runner log (a bench run: runner.env.log): ffmpeg exits and restarts, and finished 0-byte segments (r13 a1:
    # the capture broke 80 s before the game died and nothing but index.json said so)
    warn: Callable[[str], None] = lambda _msg: None
    empty_warned: set[str] = field(default_factory=set[str])

    def __post_init__(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        try:
            idx = json.loads((self.out / "index.json").read_text(encoding="utf-8"))
            self.segments = [s for s in idx.get("segments", []) if (self.out / s["file"]).exists()]
            self.events = [e for e in idx.get("events", []) if is_obj(e)]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.segments, self.events = [], []

    @property
    def out(self) -> Path:
        return Path(self.spec.out_dir)

    # -------------------------------------------------- control

    def poll(self) -> None:
        now = self.clock()
        target = self.probe()
        why = self.guard()
        if why:
            self.guard_until = now + GUARD_COOLDOWN_S
        run = self.run
        if run is not None and run.proc.poll() is not None:
            self._ended(run, now, crashed=True)
        elif run is not None:
            if run.no_frame is None and now - run.t0 >= NO_FRAME_S and (cause := self._no_frame(run, now)):
                run.no_frame = cause
                self.warn(f"recorder: {cause}")
                self._event(now, "no_frame", cause=cause)
            stop_why = (
                "disabled"
                if not self.enabled
                else "game not running"
                if target is None
                else why
                if why
                else "capture changed"
                if target != run.capture
                else "format changed"
                if run.spec != self.spec
                else None
            )
            if stop_why:
                self.stop(stop_why)
        if self.run is None:
            if not self.enabled:
                self.reason = "disabled"
            elif target is None:
                self.reason = "game not running"
            elif why or now < self.guard_until:
                self.reason = f"guard: {why}" if why else "guard cooldown"
            elif now < self.next_start:
                why_exit = f"{self.last_exit}: {self.last_cause}" if self.last_cause else self.last_exit
                self.reason = f"restart backoff (ffmpeg exited {why_exit}, {self.crashes} crashes)"
            else:
                self._start(target, now)
        self._collect()
        self._enforce_cap()

    def _start(self, capture: Capture, now: float) -> None:
        prefix = run_prefix(now)
        args = ffmpeg_args(self.spec, capture, prefix, self.ffmpeg)
        log_at = self._log_size()
        proc = self.spawn(args, self.out / "ffmpeg.log")
        self.run = Run(prefix, now, capture, proc, self.spec, log_at=log_at)
        if self.reason.startswith(("ffmpeg exited", "restart backoff")):
            self.warn(f"recorder: ffmpeg restarted after it exited ({self.last_exit}, {self.crashes} crash(es))")
        self._event(now, "start", after=self.reason)
        if self.spec.live and proc.stdout is not None:
            self.run.pump = threading.Thread(
                target=pump_mjpeg, args=(proc.stdout, self.live), daemon=True, name="mjpeg"
            )
            self.run.pump.start()
        self.reason = "recording"

    def configure(self, enabled: bool, fps: int, height: int) -> None:
        """A playthrough's [recording]: on or off, and its format. A capture in another format restarts in the new one
        at the next poll (ffmpeg closes its open segment first)."""
        self.enabled = enabled
        self.spec = sized(self.spec, fps, height)

    def stop(self, reason: str = "stopped") -> None:
        """Stops ffmpeg (SIGTERM, or "q" on its stdin pipe on Windows: it closes the open segment and its list row;
        SIGKILL after 10 s)."""
        run = self.run
        if run is None:
            return
        stdin: IO[bytes] | None = getattr(run.proc, "stdin", None)
        if stdin is None:
            run.proc.terminate()
        else:
            with contextlib.suppress(OSError, ValueError):  # ffmpeg already gone: the wait below returns at once
                stdin.write(b"q")
                stdin.flush()
        try:
            run.proc.wait(10)
        except subprocess.TimeoutExpired:
            run.proc.kill()
            run.proc.wait()
        if stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                stdin.close()
        now = self.clock()
        self._ended(run, now, crashed=False)
        self.reason = reason
        cause = run.no_frame or self._no_frame(run, now)
        if cause and run.no_frame is None:
            self.warn(f"recorder: {cause}")
        self._event(now, "stop", reason=reason, **({"cause": cause} if cause else {}))

    def _ended(self, run: Run, now: float, crashed: bool) -> None:
        if run.pump is not None:
            run.pump.join(5)
        run.ended_at = now
        self._collect(run)
        self.run = None
        if crashed:
            self.crashes = 0 if now - run.t0 >= STABLE_RUN_S else self.crashes + 1
            delay = BACKOFF_S[min(self.crashes, len(BACKOFF_S)) - 1] if self.crashes else 0.0
            self.next_start = now + delay
            self.last_exit = run.proc.poll()
            cause = self.last_cause = run.no_frame or self._no_frame(run, now)
            self.reason = f"ffmpeg exited ({self.last_exit})" + (f": {cause}" if cause else "")
            self._event(now, "exit", code=self.last_exit, restart_in=round(delay, 1),
                        **({"cause": cause} if cause else {}))  # fmt: skip
            self.warn(
                f"recorder: ffmpeg exited ({self.last_exit}) after {now - run.t0:.0f} s, restart in {delay:.0f} s "
                f"({cause or 'see ' + str(self.out / 'ffmpeg.log')})"
            )

    def _log_size(self) -> int:
        try:
            return (self.out / "ffmpeg.log").stat().st_size
        except OSError:
            return 0

    def _no_frame(self, run: Run, now: float) -> str | None:
        """Windows: the cause when this run's ffmpeg opened no segment and wrote no log line (its source gave no
        frame: the segment muxer opens its first file at the first frame). Linux keeps its messages."""
        if run.capture.grab not in WINDOWS_GRABS or self._log_size() != run.log_at:
            return None
        if any(self.out.glob(f"{run.prefix}-*.mp4")):
            return None
        hint = ("; on Windows that is usually no monitor attached or the display off (docs/WINDOWS.md, Known limits)"
                if run.capture.grab == "ddagrab" else "")  # fmt: skip
        return (f"no frame from {run.capture.grab} in {now - run.t0:.0f} s (ffmpeg opened no segment and wrote no log "
                f"line){hint}")  # fmt: skip

    # -------------------------------------------------- index, cap

    def _collect(self, run: Run | None = None) -> None:
        run = run or self.run
        if run is None:
            return
        try:
            listed = parse_segment_list((self.out / f"{run.prefix}.csv").read_text(encoding="utf-8"))
        except OSError:
            listed = []
        files = [f.name for f in self.out.glob(f"{run.prefix}-*.mp4")]
        sizes: dict[str, int] = {}

        for f in files:
            try:
                sizes[f] = (self.out / f).stat().st_size
            except OSError:
                sizes[f] = 0
        rows = run_segments(run.prefix, run.t0, listed, files, sizes, run.ended_at)
        for r in rows:
            # a listed segment the size cap deleted has no size either: only a file still on disk is empty
            if r["end"] is not None and not r["bytes"] and r["file"] in files and r["file"] not in self.empty_warned:
                self.empty_warned.add(r["file"])
                self.warn(f"recorder: segment {r['file']} is empty (0 bytes; see {self.out / 'ffmpeg.log'})")
        self.segments = [s for s in self.segments if s["run"] != run.prefix] + rows
        self._write_index()

    def _enforce_cap(self) -> None:
        drop = over_cap(self.segments, self.cap_bytes)
        if not drop:
            return
        for s in drop:
            with contextlib.suppress(FileNotFoundError):
                (self.out / s["file"]).unlink()
        gone = {s["file"] for s in drop}
        self.segments = [s for s in self.segments if s["file"] not in gone]
        self._write_index()

    def _event(self, t: float, ev: str, **data: Any) -> None:
        """Why the recording starts, stops or has a gap, into index.json's events."""
        self.events.append({"t": round(t, 3), "ev": ev, **data})
        self._write_index()

    def _write_index(self) -> None:
        tmp = self.out / "index.json.tmp"
        tmp.write_text(
            json.dumps({"v": INDEX_VERSION, "segments": self.segments, "events": self.events}, indent=1),
            encoding="utf-8",
        )
        tmp.replace(self.out / "index.json")

    def state(self) -> dict[str, Any]:
        return {
            "recording": self.run is not None,
            "enabled": self.enabled,
            "reason": self.reason,
            "crashes": self.crashes,
            "segments": len(self.segments),
            "bytes": sum(s["bytes"] for s in self.segments),
            "cap_bytes": self.cap_bytes,
            "capture": vars(self.run.capture) if self.run else None,
            "live_seq": self.live.seq,
        }

    def loop(self, stop: threading.Event, interval: float = 1.0) -> None:
        while not stop.is_set():
            self.poll()
            stop.wait(interval)
        self.stop("shutdown")
        self.live.close()


def read_index(out_dir: Path) -> list[dict[str, Any]]:
    """The recorded segments (index.json) whose files still exist, oldest first."""
    try:
        idx = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
        segs = [s for s in idx.get("segments", []) if is_obj(s) and (out_dir / str(s.get("file"))).exists()]
    except (OSError, ValueError, AttributeError):
        return []
    return sorted(segs, key=lambda s: s.get("start") or 0)


# ------------------------------------------------------------ a bench run's recording


class RecordingError(RuntimeError):
    """Recording is on but ffmpeg isn't recording the game."""


@dataclass
class RunRecording:
    """One run's recorder on its own thread (a bench run: LiveRunHost). start() polls once with the game up and raises
    RecordingError unless ffmpeg is running, so a run with recording on never starts unrecorded; check() raises it if
    ffmpeg has exited since (before the kickoff); stop() ends the thread, which stops ffmpeg (the open segment is
    closed and indexed)."""

    rec: Recorder
    interval: float = 1.0
    halt: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            self.rec.poll()
        except OSError as e:  # no ffmpeg binary, an unwritable out dir
            raise RecordingError(f"recording is on but the recorder can't start: {e}") from e
        self.check()
        self.thread = threading.Thread(target=self.rec.loop, args=(self.halt, self.interval), daemon=True)
        self.thread.start()

    def check(self) -> None:
        run = self.rec.run
        if run is None or run.proc.poll() is not None:
            why = self.rec.reason if run is None else f"ffmpeg exited ({run.proc.poll()})"
            raise RecordingError(f"recording is on but the recorder isn't recording: {why} (see {self.rec.out})")

    def stop(self) -> None:
        self.halt.set()
        if self.thread is not None:
            self.thread.join()
            self.thread = None
        else:
            self.rec.stop("run end")


# A bench run is recorded at the evidence video's game size (bg3harness.video.draw GAME_W x GAME_H), so the render
# places it unscaled
RUN_W, RUN_H = 1408, 792


def run_recording(
    out_dir: Path,
    env: Mapping[str, str],
    runtime: Path,
    encoder: str = "h264_nvenc",
    warn: Callable[[str], None] = lambda _msg: None,
    session_id: Callable[[], int | None] | None = None,
) -> RunRecording:
    """A bench run's recording into out_dir: the game's window on env's DISPLAY at RUN_W x RUN_H, no live view, the
    resource guard on runtime/thermal.log and out_dir's free space (low RAM, heat or under 1 GB free stops it until it
    clears: the run's video then has a gap with its reason in index.json's events, which the evidence video shows as
    a pause card; bg3harness.video.timeline.cuts). warn: the runner log (Recorder.warn). Windows session 0 (ssh, a
    service) raises RecordingError: DXGI capture there fails with a COM error that names no cause (QA Q1-14).
    session_id: hostos.off_desktop's."""
    if hostos.WINDOWS and hostos.off_desktop(session_id):
        raise RecordingError("screen capture needs the desktop session: this process runs in Windows session 0 (ssh "
                             "or a service); run it from a terminal on the desktop")  # fmt: skip
    spec = RecordSpec(out_dir, RUN_W, RUN_H, encoder=encoder, live=False)
    probe = windows_probe(runtime=runtime, warn=warn) if hostos.WINDOWS else game_probe(env.get("DISPLAY") or ":1")
    guard = resource_guard(runtime / "thermal.log", disk=out_dir)
    return RunRecording(Recorder(spec, probe, time.time, guard, warn=warn))
