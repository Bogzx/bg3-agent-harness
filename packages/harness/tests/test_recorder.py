import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from bg3harness import recorder
from bg3harness.recorder import Capture, Recorder, RecordSpec

FAKE = str(Path(__file__).parent / "bin" / "fake-ffmpeg")


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


# ------------------------------------------------------------ the command line


def test_args_window_capture_nvenc(tmp_path: Path):
    a = recorder.ffmpeg_args(RecordSpec(tmp_path), Capture(":1", "0x2a00007"), "rec-100")
    s = " ".join(a)
    assert a[0] == "ffmpeg" and "-f x11grab -framerate 15 -draw_mouse 0 -window_id 0x2a00007 -i :1" in s
    assert "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720" in s and "fps=15," in s
    assert "-c:v h264_nvenc -preset p4" in s and "-g 30" in s
    assert "-segment_time 600 -reset_timestamps 1 -segment_format mp4" in s
    assert f"-segment_list {tmp_path / 'rec-100.csv'} -segment_list_type csv" in s
    assert f"{tmp_path / 'rec-100-%04d.mp4'}" in a
    assert a[-6:] == ["-c:v", "mjpeg", "-q:v", "7", "-f", "mpjpeg", "pipe:1"][-6:]
    assert "split=2[rec][lv0];[lv0]fps=3,scale=640:-2[lv]" in s


def test_args_full_display_x264_no_live(tmp_path: Path):
    a = recorder.ffmpeg_args(
        RecordSpec(tmp_path, encoder="libx264", live=False, segment_s=60, fps=10), Capture(":0"), "p"
    )
    s = " ".join(a)
    assert "-window_id" not in a and "-i :0" in s and "-framerate 10" in s
    assert "-c:v libx264 -preset ultrafast" in s and "-segment_time 60" in s
    assert "mpjpeg" not in a and "split" not in s


def test_args_windows_gfxcapture_amf(tmp_path: Path):
    a = recorder.ffmpeg_args(RecordSpec(tmp_path, encoder="h264_amf", live=False), Capture("1", "9", grab="gfxcapture"),
                             "p")  # fmt: skip
    s = " ".join(a)
    # the game window's adapter's D3D11 device, gfxcapture as the graph's source on it (no lavfi input)
    assert "-init_hw_device d3d11va=dda:1 -filter_hw_device dda -filter_complex " in s and "x11grab" not in s
    assert "gfxcapture=hwnd=9:max_framerate=15:capture_cursor=0,hwdownload,format=bgra,fps=15,scale=1280:720" in s
    assert "-i " not in s and "[0:v]" not in s
    assert "-nostdin" not in a  # stop() sends "q" on stdin
    assert "-c:v h264_amf -quality speed -rc cqp -qp_i 28 -qp_p 28" in s


def test_args_linux_keep_nostdin_and_the_input_label(tmp_path: Path):
    a = recorder.ffmpeg_args(RecordSpec(tmp_path, live=False), Capture(":1", "0x5"), "p")
    assert a[:6] == ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin", "-y"]
    assert a[a.index("-filter_complex") + 1].startswith("[0:v]fps=15,")


def test_windows_probe_follows_the_game_windows_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    running, at, asked = [False], [None], []

    def locate() -> tuple[int, int, int] | None:
        asked.append(1)
        return at[0]

    probe = recorder.windows_probe(lambda: running[0], locate)
    assert probe() is None and not asked  # no game: no window lookup
    running[0] = True
    assert probe() is None  # the game runs, its window isn't up (or is minimized)
    at[0] = (0, 1, 777)  # live 2026-12-03: the game on the middle monitor, which is DXGI output 1, not 0
    assert probe() == Capture("0", "777", grab="gfxcapture")
    at[0] = (1, 0, 777)
    assert probe() == Capture("1", "777", grab="gfxcapture")  # moved: Recorder.poll restarts on "capture changed"
    monkeypatch.setattr(recorder.hostos, "WINDOWS", True)
    monkeypatch.setattr(recorder.hostos, "windows_processes", lambda: [(5120, 5003)])
    assert recorder.game_running()
    monkeypatch.setattr(recorder.hostos, "windows_processes", lambda: [])
    assert not recorder.game_running()


def test_windows_run_recording_captures_the_game_window_even_with_a_monitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """tudorpc 2026-12-16 (win-report.md Task 7): with a monitor on, a ddagrab probe got a frame and the paid runs
    recorded the whole screen. Windows records the game window by its hwnd, whatever the monitors (D175)."""
    from bg3ai import screen_win

    seen: list[Path | None] = []

    def locator(runtime: Path | None = None):
        seen.append(runtime)
        return lambda: (1, 2, 777)

    monkeypatch.setattr(screen_win, "target_locator", locator)
    monkeypatch.setattr(screen_win, "monitors_present", lambda: 1, raising=False)  # a monitor on
    monkeypatch.setattr(recorder, "ddagrab_gets_frame", lambda *_a, **_k: True, raising=False)  # and DXGI gives frames
    monkeypatch.setattr(recorder, "ffmpeg_has_filter", lambda _ff, name: name == "gfxcapture")
    monkeypatch.setattr(recorder.hostos, "WINDOWS", True)
    monkeypatch.setattr(recorder.hostos, "windows_processes", lambda: [(5120, 5003)])
    warned: list[str] = []
    rr = recorder.run_recording(tmp_path / "rec", {}, tmp_path / "runtime", encoder="libx264", warn=warned.append,
                                session_id=lambda: 1)  # fmt: skip
    assert rr.rec.probe() == Capture("1", "777", grab="gfxcapture") and seen == [tmp_path / "runtime"]
    assert warned == ["recorder: gfxcapture capture of the game window"]
    # no GDI grab either: gdigrab of BG3's Vulkan window is black (live 2026-12-03), so there is no switch to it
    rr = recorder.run_recording(tmp_path / "rec", {"BG3AI_RECORD_GRAB": "gdigrab"}, tmp_path / "rt", encoder="libx264",
                                session_id=lambda: 1)  # fmt: skip
    assert rr.rec.probe() == Capture("1", "777", grab="gfxcapture")
    monkeypatch.setattr(recorder.hostos, "windows_processes", lambda: [])
    assert rr.rec.probe() is None


def test_windows_run_recording_without_gfxcapture_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An ffmpeg without gfxcapture (before 8.1) has only screen grabs, which record whatever else is on the screen:
    the run refuses before it starts instead of recording more than the game window."""
    from bg3ai import screen_win

    monkeypatch.setattr(screen_win, "target_locator", lambda runtime=None: lambda: (0, 0, 7))
    monkeypatch.setattr(screen_win, "monitors_present", lambda: 1, raising=False)
    monkeypatch.setattr(recorder, "ffmpeg_has_filter", lambda _ff, _name: False)
    monkeypatch.setattr(recorder.hostos, "WINDOWS", True)
    with pytest.raises(recorder.RecordingError, match=r"needs ffmpeg's gfxcapture .*never the whole screen"):
        recorder.run_recording(tmp_path / "rec", {}, tmp_path / "rt", encoder="libx264", session_id=lambda: 1)
    asked: list[int] = []
    with pytest.raises(recorder.RecordingError, match="gfxcapture"):
        recorder.run_recording(tmp_path / "rec", {}, tmp_path / "rt", "libx264", session_id=lambda: 1,
                               has_gfx=lambda: asked.append(1) or False)  # fmt: skip
    assert asked == [1]
    monkeypatch.setattr(recorder.hostos, "WINDOWS", False)  # Linux: x11grab, no gfxcapture check
    recorder.run_recording(tmp_path / "rec", {"DISPLAY": ":9"}, tmp_path / "rt", "libx264", session_id=lambda: 1)


def test_windows_run_recording_in_session_0_says_it_needs_the_desktop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """QA Q1-14: from ssh (session 0) the recorder row showed a raw DXGI COMError; it now names the cause."""
    from bg3ai import screen_win

    monkeypatch.setattr(screen_win, "target_locator", lambda runtime=None: lambda: (0, 0, 7))
    monkeypatch.setattr(recorder.hostos, "WINDOWS", True)
    with pytest.raises(recorder.RecordingError, match=r"screen capture needs the desktop session: .*session 0"):
        recorder.run_recording(tmp_path / "rec", {}, tmp_path / "rt", encoder="libx264", session_id=lambda: 0)
    monkeypatch.setattr(recorder.hostos, "WINDOWS", False)  # Linux: no session check
    recorder.run_recording(tmp_path / "rec", {"DISPLAY": ":9"}, tmp_path / "rt", "libx264", session_id=lambda: 0)


WIN = Capture("0", "7", grab="gfxcapture")  # Windows' capture: the game window's hwnd on DXGI adapter 0


class PipeProc:
    """A Windows ffmpeg as spawn_ffmpeg starts it there: stdin is a pipe."""

    def __init__(self, exits_on_q: bool = True):
        self.stdin, self.stdout, self.code, self.exits_on_q = self, None, None, exits_on_q
        self.got, self.closed, self.signals = b"", False, []

    def write(self, b: bytes) -> int:
        self.got += b
        if b == b"q" and self.exits_on_q:
            self.code = 0
        return len(b)

    def flush(self) -> None: ...

    def close(self) -> None:
        self.closed = True

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.signals.append("terminate")

    def kill(self) -> None:
        self.signals.append("kill")
        self.code = 1

    def wait(self, timeout: float | None = None) -> int:
        if self.code is None:
            raise subprocess.TimeoutExpired("ffmpeg", timeout or 0)
        return self.code


@pytest.mark.parametrize("exits_on_q", [True, False])
def test_stop_sends_q_on_a_stdin_pipe_not_terminate(tmp_path: Path, exits_on_q: bool):
    proc = PipeProc(exits_on_q)
    rec = Recorder(RecordSpec(tmp_path), lambda: WIN, Clock(), spawn=lambda _a, _l: proc)
    rec.poll()
    assert rec.run is not None
    rec.stop("run end")
    # TerminateProcess would cut the open segment's last fragment; a wedged ffmpeg is still killed after the wait
    assert proc.got == b"q" and proc.closed and rec.run is None
    assert proc.signals == ([] if exits_on_q else ["kill"])


def test_spawn_gives_ffmpeg_a_stdin_pipe_exactly_when_its_args_read_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # one condition: a pipe beside -nostdin would make stop()'s "q" go unread and TerminateProcess cut the segment
    got: list[object] = []
    monkeypatch.setattr(recorder.subprocess, "Popen", lambda *_a, **kw: got.append(kw["stdin"]))
    for windows in (False, True):
        monkeypatch.setattr(recorder.hostos, "WINDOWS", windows)
        for capture in (Capture(":1"), WIN):
            args = recorder.ffmpeg_args(RecordSpec(tmp_path, live=False, source=("-i", "x")), capture, "p")
            recorder.spawn_ffmpeg(args, tmp_path / "ffmpeg.log")
            assert ("-nostdin" in args) == (got[-1] == subprocess.DEVNULL), (windows, capture)
    assert got == [subprocess.DEVNULL, subprocess.PIPE] * 2


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_real_ffmpeg_stops_cleanly_on_q(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # the Windows path on a real ffmpeg: a stdin pipe, no -nostdin, "q" -> exit 0 with the open segment listed
    monkeypatch.setattr(recorder.hostos, "WINDOWS", True)
    out = tmp_path / "video"
    spec = RecordSpec(out, encoder="libx264", live=False, source=("-re", "-f", "lavfi", "-i", "testsrc=rate=15"))
    rec = Recorder(spec, probe=lambda: WIN, clock=time.time)
    rec.poll()
    run = rec.run
    assert run is not None
    deadline = time.time() + 30
    while not any(out.glob(f"{run.prefix}-*.mp4")) and time.time() < deadline:
        time.sleep(0.1)
    time.sleep(1.5)
    rec.stop("run end")
    assert run.proc.poll() == 0  # SIGTERM would be 255 on Linux; TerminateProcess 1 on Windows
    listed = recorder.parse_segment_list((out / f"{run.prefix}.csv").read_text())
    assert [f for f, _s, _e in listed] == [f"{run.prefix}-0000.mp4"]


def test_args_source_override_and_bad_encoder(tmp_path: Path):
    spec = RecordSpec(tmp_path, source=("-f", "lavfi", "-i", "testsrc"), duration_s=3)
    a = recorder.ffmpeg_args(spec, Capture(), "p")
    assert "x11grab" not in a and a[a.index("-t") + 1 : a.index("-t") + 6] == ["3", "-f", "lavfi", "-i", "testsrc"]
    with pytest.raises(ValueError):
        recorder.ffmpeg_args(RecordSpec(tmp_path, encoder="vp9"), Capture(), "p")


# ------------------------------------------------------------ index, cap, locate


def test_segment_list_and_run_rows():
    listed = recorder.parse_segment_list("rec-1-0000.mp4,0.000000,600.000000\n/x/rec-1-0001.mp4,600.0,1200.0\nbad\n")
    assert listed == [("rec-1-0000.mp4", 0.0, 600.0), ("rec-1-0001.mp4", 600.0, 1200.0)]
    files = ["rec-1-0002.mp4", "rec-1-0000.mp4", "rec-1-0001.mp4", "rec-2-0000.mp4", "rec-1.csv"]
    rows = recorder.run_segments("rec-1", 1000.0, listed, files, {"rec-1-0002.mp4": 7}, None)
    assert [(r["file"], r["start"], r["end"]) for r in rows] == [
        ("rec-1-0000.mp4", 1000.0, 1600.0),
        ("rec-1-0001.mp4", 1600.0, 2200.0),
        ("rec-1-0002.mp4", 2200.0, None),
    ]
    assert rows[2]["bytes"] == 7 and rows[0]["bytes"] == 0
    crashed = recorder.run_segments("rec-1", 1000.0, [], ["rec-1-0000.mp4"], {}, 1042.5)
    assert crashed[0]["end"] == 1042.5


def seg(f: str, start: float, end: float | None, n: int) -> dict:
    return {"file": f, "run": "r", "start": start, "end": end, "bytes": n}


def test_over_cap_deletes_oldest_finished_only():
    segs = [seg("c", 30, None, 50), seg("a", 10, 20, 40), seg("b", 20, 30, 40)]
    assert recorder.over_cap(segs, 200) == []
    assert [s["file"] for s in recorder.over_cap(segs, 100)] == ["a"]
    assert [s["file"] for s in recorder.over_cap(segs, 10)] == ["a", "b"]  # never the open one


def test_locate():
    segs = [seg("b", 600, None, 1), seg("a", 0, 600, 1)]
    assert recorder.locate(segs, -1) is None
    assert recorder.locate(segs, 12.5)[0]["file"] == "a" and recorder.locate(segs, 12.5)[1] == 12.5
    assert recorder.locate(segs, 600)[0]["file"] == "b" and recorder.locate(segs, 9999)[1] == 9399


# ------------------------------------------------------------ mjpeg, probe, guard


def test_mjpeg_parser_split_chunks():
    part = b"--ffmpeg\r\nContent-type: image/jpeg\r\nContent-length: %d\r\n\r\n%s\r\n"
    data = part % (3, b"abc") + part % (5, b"hello")
    p = recorder.MjpegParser()
    frames = []
    for i in range(0, len(data), 7):
        frames += p.feed(data[i : i + 7])
    assert frames == [b"abc", b"hello"]


def test_live_frame_wait():
    lf = recorder.LiveFrame()
    assert lf.get() == (0, None)
    lf.put(b"x")
    assert lf.get(after=0, timeout=5) == (1, b"x")
    lf.close()
    assert lf.get(after=1, timeout=5) == (1, b"x")  # closed: returns at once


def test_find_window():
    tree = """
     0x200001 "Steam": ("steam" "Steam")  800x600+0+0  +0+0
     0x2a00007 "Baldur's Gate 3 (4.1.1.6758295)": ("bg3" "bg3")  1920x1080+0+0  +0+0
     0x2a00003 "Baldur's Gate 3": ("bg3" "bg3")  10x10+0+0  +0+0
    """
    assert recorder.find_window(tree) == "0x2a00007"
    assert recorder.find_window('0x1 "Konsole": ()  10x10+0+0') is None


def test_game_probe_modes():
    tree = '0x5 "Baldur\'s Gate 3": ()  1920x1080+0+0'
    up = {"v": False}
    probe = recorder.game_probe(":1", "window", running=lambda: up["v"], tree=lambda d: tree)
    assert probe() is None
    up["v"] = True
    assert probe() == Capture(":1", "0x5")
    assert recorder.game_probe(":1", "window", running=lambda: True, tree=lambda d: "")() is None  # window not up yet
    assert recorder.game_probe(":2", "display", running=lambda: True, tree=lambda d: "")() == Capture(":2")


@pytest.mark.skipif(sys.platform == "win32", reason="the /proc reader (Linux); Windows lists bg3.exe processes")
def test_game_running(tmp_path: Path):
    (tmp_path / "123").mkdir()
    (tmp_path / "123" / "comm").write_text("bash\n")
    assert not recorder.game_running(tmp_path)
    (tmp_path / "456").mkdir()
    (tmp_path / "456" / "comm").write_text("bg3\n")
    assert recorder.game_running(tmp_path)


def test_thermal_and_meminfo_parsers():
    line = "2026-10-21 22:44:18 cpu=80 acpi=80 amdgpu=71 nvme=51 nv=[70,34.96,1155,100,0x4] profile=balanced"
    assert recorder.thermal_reading(line) == (80, 70)
    assert recorder.thermal_reading("2026-10-21 22:44:18 cpu=- acpi=- amdgpu=55 nvme=- nv=[] profile=") == (None, 55)
    assert recorder.thermal_reading("garbage") == (None, None)
    assert recorder.mem_available_mb("MemTotal: 16000000 kB\nMemAvailable:    2048000 kB\n") == 2000


def test_resource_guard(tmp_path: Path):
    mem, therm = tmp_path / "meminfo", tmp_path / "thermal.log"
    mem.write_text("MemAvailable: 4096000 kB\n")
    clock = Clock(time.time())
    guard = recorder.resource_guard(therm, recorder.GuardLimits(ram_heat=True), clock, mem)
    assert guard() is None  # no thermal log
    therm.write_text("old\n2026-10-21 22:44:18 cpu=91 acpi=80 amdgpu=71 nvme=51 nv=[70,1,1,1,0x4] profile=b\n")
    assert guard() == "heat: cpu 91 C >= 90"
    therm.write_text("2026-10-21 22:44:18 cpu=88 acpi=80 amdgpu=71 nvme=51 nv=[70,1,1,1,0x4] profile=b\n")
    assert guard() == "heat: cpu 88 C >= 87"  # tripped: it clears 3 C under the limit
    therm.write_text("2026-10-21 22:44:18 cpu=86 acpi=80 amdgpu=71 nvme=51 nv=[70,1,1,1,0x4] profile=b\n")
    assert guard() is None
    therm.write_text("2026-10-21 22:44:18 cpu=91 acpi=80 amdgpu=71 nvme=51 nv=[70,1,1,1,0x4] profile=b\n")
    assert guard() == "heat: cpu 91 C >= 90"
    clock.t = therm.stat().st_mtime + 31  # stale thermal line: ignored
    assert guard() is None
    mem.write_text("MemAvailable: 1024000 kB\n")
    assert guard() == "ram: 1000 MB available < 1500"


def test_resource_guard_never_stops_for_gpu_heat(tmp_path: Path):
    """Owner 2026-11-18: "you can put no limit on gpu temp overall and remove it" (the 82 C guard, tuned for dev2's
    RTX 3050, stopped dev1's RX 6900 XT recordings 417 times within its spec). Only the CPU's heat stops a recording."""
    mem, therm = tmp_path / "meminfo", tmp_path / "thermal.log"
    mem.write_text("MemAvailable: 4096000 kB\n")
    guard = recorder.resource_guard(therm, recorder.GuardLimits(ram_heat=True), Clock(time.time()), mem)
    therm.write_text("2026-10-21 22:44:18 cpu=60 acpi=80 amdgpu=71 nvme=51 nv=[110,1,1,1,0x4] profile=b\n")
    assert guard() is None
    therm.write_text("2026-10-21 22:44:18 cpu=60 acpi=80 amdgpu=110 nvme=51 nv=[] profile=b\n")  # no nvidia-smi
    assert guard() is None
    therm.write_text("2026-10-21 22:44:18 cpu=91 acpi=80 amdgpu=110 nvme=51 nv=[] profile=b\n")
    assert guard() == "heat: cpu 91 C >= 90"
    therm.write_text("2026-10-21 22:44:18 cpu=86 acpi=80 amdgpu=110 nvme=51 nv=[] profile=b\n")
    assert guard() is None  # tripped by the CPU, cleared by the CPU: the GPU doesn't hold it


def test_resource_guard_resumes_inside_the_limits_and_watches_the_disk(tmp_path: Path):
    """Launch pilot 2026-10-29: RAM fell to 1860 MB available around the stop. Once tripped, the guard holds until
    RAM is 400 MB above the floor (ffmpeg's own ~300 MB would trip it again at once); under 1 GB free disk stops it."""
    mem, free = tmp_path / "meminfo", {"mb": 50_000}
    guard = recorder.resource_guard(
        tmp_path / "thermal.log",
        recorder.GuardLimits(ram_heat=True),
        meminfo=mem,
        disk=tmp_path,
        free_mb=lambda p: free["mb"],
    )
    mem.write_text("MemAvailable: 1460000 kB\n")
    assert guard() == "ram: 1425 MB available < 1500"
    mem.write_text("MemAvailable: 1700000 kB\n")
    assert guard() == "ram: 1660 MB available < 1900"
    mem.write_text("MemAvailable: 2000000 kB\n")
    assert guard() is None
    free["mb"] = 900
    assert guard() == "disk: 900 MB free < 1024"
    free["mb"] = 1300
    assert guard() == "disk: 1300 MB free < 1536"
    free["mb"] = 1600
    assert guard() is None
    assert recorder.disk_free_mb(tmp_path) is not None and recorder.disk_free_mb(tmp_path / "gone") is None


def test_resource_guard_stops_for_ram_and_heat_only_with_the_env(tmp_path: Path, monkeypatch):
    """Owner 2026-12-17: no RAM or heat limit on a player's machine; BG3AI_RECORD_GUARD=1 (the test machine) turns the
    RAM and CPU-heat stops on. The disk stop is always on."""
    mem, therm, free = tmp_path / "meminfo", tmp_path / "thermal.log", {"mb": 50_000}
    mem.write_text("MemAvailable: 500000 kB\n")
    therm.write_text("2026-10-21 22:44:18 cpu=99 acpi=80 amdgpu=71 nvme=51 nv=[70,1,1,1,0x4] profile=b\n")
    for env in (None, "0"):
        if env is None:
            monkeypatch.delenv("BG3AI_RECORD_GUARD", raising=False)
        else:
            monkeypatch.setenv("BG3AI_RECORD_GUARD", env)
        assert recorder.GuardLimits().ram_heat is False
        guard = recorder.resource_guard(therm, None, Clock(time.time()), mem, tmp_path, lambda p: free["mb"])
        assert guard() is None
        free["mb"] = 900
        assert guard() == "disk: 900 MB free < 1024"
        free["mb"] = 50_000
    monkeypatch.setenv("BG3AI_RECORD_GUARD", "1")
    guard = recorder.resource_guard(therm, None, Clock(time.time()), mem)
    assert guard() == "ram: 488 MB available < 1500"
    mem.write_text("MemAvailable: 4096000 kB\n")
    guard = recorder.resource_guard(therm, None, Clock(time.time()), mem)
    assert guard() == "heat: cpu 99 C >= 90"


# ------------------------------------------------------------ the recorder over a fake ffmpeg


@pytest.fixture
def fake_env(monkeypatch):
    if sys.platform == "win32":
        pytest.skip("tests/bin/fake-ffmpeg is a /bin/sh script (the Windows recorder ran live: recbundle)")
    for k in ("FAKE_SEGMENTS", "FAKE_BYTES", "FAKE_EXIT"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def make(tmp_path: Path, clock: Clock, game: dict, guard: dict | None = None, **kw) -> Recorder:
    guard = guard if guard is not None else {"why": None}
    return Recorder(
        RecordSpec(tmp_path / "video"),
        probe=lambda: game.get("cap"),
        clock=clock,
        guard=lambda: guard["why"],
        ffmpeg=FAKE,
        **kw,
    )


def test_recorder_follows_the_game_and_indexes(tmp_path: Path, fake_env):
    fake_env.setenv("FAKE_SEGMENTS", "3")
    clock, game = Clock(1000.0), {"cap": None}
    rec = make(tmp_path, clock, game)
    rec.poll()
    assert rec.run is None and rec.reason == "game not running"
    game["cap"] = Capture(":1", "0x5")
    rec.poll()
    assert rec.run is not None and rec.reason == "recording" and rec.state()["recording"]
    assert rec.live.get(after=0, timeout=10) == (1, b"JPG1")  # fake wrote its segments before the frame
    rec.poll()
    idx = json.loads((tmp_path / "video" / "index.json").read_text())
    assert [(s["file"], s["start"], s["end"]) for s in idx["segments"]] == [
        ("rec-1000-0000.mp4", 1000.0, 1600.0),
        ("rec-1000-0001.mp4", 1600.0, 2200.0),
        ("rec-1000-0002.mp4", 2200.0, None),
    ]
    game["cap"] = None
    clock.t = 3000.0
    rec.poll()  # game gone: SIGTERM, the fake lists the last segment like ffmpeg does
    assert rec.run is None and rec.reason == "game not running"
    assert rec.segments[-1]["end"] == 2205.0 and recorder.read_index(tmp_path / "video")[-1]["end"] == 2205.0


def test_recorder_restarts_a_crashed_ffmpeg_with_backoff(tmp_path: Path, fake_env):
    fake_env.setenv("FAKE_SEGMENTS", "1")
    fake_env.setenv("FAKE_EXIT", "1")
    clock, game = Clock(1000.0), {"cap": Capture()}
    rec = make(tmp_path, clock, game)
    rec.poll()
    rec.run.proc.wait(10)
    clock.t = 1002.0
    rec.poll()
    assert rec.run is None and rec.crashes == 1 and rec.reason == "restart backoff (ffmpeg exited 1, 1 crashes)"
    assert rec.segments[0]["end"] == 1002.0  # an unlisted last segment closes at the crash
    clock.t = 1006.0
    rec.poll()
    assert rec.run is None and rec.reason.startswith("restart backoff")
    clock.t = 1007.0
    rec.poll()
    assert rec.run is not None and rec.run.prefix == "rec-1007"
    rec.run.proc.wait(10)
    clock.t = 1008.0
    rec.poll()
    assert rec.crashes == 2 and rec.next_start == 1018.0
    clock.t = 1018.0
    fake_env.delenv("FAKE_EXIT")
    rec.poll()
    assert rec.run is not None
    rec.live.get(after=2, timeout=10)
    rec.stop()
    assert [s["run"] for s in rec.segments] == ["rec-1000", "rec-1007", "rec-1018"]


def test_recorder_disk_cap_deletes_oldest(tmp_path: Path, fake_env):
    fake_env.setenv("FAKE_SEGMENTS", "4")
    fake_env.setenv("FAKE_BYTES", "1000")
    clock, game = Clock(1000.0), {"cap": Capture()}
    rec = make(tmp_path, clock, game, cap_bytes=2500)
    rec.poll()
    rec.live.get(after=0, timeout=10)
    rec.poll()
    out = tmp_path / "video"
    assert sorted(f.name for f in out.glob("*.mp4")) == ["rec-1000-0002.mp4", "rec-1000-0003.mp4"]
    assert [s["file"] for s in recorder.read_index(out)] == ["rec-1000-0002.mp4", "rec-1000-0003.mp4"]
    rec.stop()


def test_recorder_does_not_call_a_segment_the_cap_deleted_empty(tmp_path: Path, fake_env):
    # REVIEW-17 F7: the segment list still names the deleted files; they have no size because they are gone
    fake_env.setenv("FAKE_SEGMENTS", "4")
    fake_env.setenv("FAKE_BYTES", "1000")
    warned: list[str] = []
    clock, game = Clock(1000.0), {"cap": Capture()}
    rec = make(tmp_path, clock, game, cap_bytes=2500, warn=warned.append)
    rec.poll()
    rec.live.get(after=0, timeout=10)
    rec.poll()
    rec.poll()
    rec.stop()
    assert sorted(f.name for f in (tmp_path / "video").glob("*.mp4")) == ["rec-1000-0002.mp4", "rec-1000-0003.mp4"]
    assert warned == []


def test_recorder_guard_stops_and_cools_down(tmp_path: Path, fake_env):
    clock, game, guard = Clock(1000.0), {"cap": Capture()}, {"why": None}
    rec = make(tmp_path, clock, game, guard)
    rec.poll()
    assert rec.run is not None
    rec.live.get(after=0, timeout=10)
    guard["why"] = "heat: cpu 91 C >= 90"
    clock.t = 1010.0
    rec.poll()
    assert rec.run is None and rec.reason == "guard: heat: cpu 91 C >= 90"
    guard["why"] = None
    clock.t = 1014.0
    rec.poll()
    assert rec.run is None and rec.reason == "guard cooldown"
    clock.t = 1015.0  # GUARD_COOLDOWN_S after it cleared: a dip loses seconds (was 120 s)
    rec.poll()
    assert rec.run is not None
    rec.enabled = False
    rec.poll()
    assert rec.run is None and rec.reason == "disabled"


def test_recorder_logs_every_stop_and_start_with_its_reason(tmp_path: Path, fake_env):
    """Launch pilot 2026-10-29: Opus's recording stopped at 111.8 s of 192.6 s and nothing said why."""
    clock, game, guard = Clock(1000.0), {"cap": Capture()}, {"why": None}
    rec = make(tmp_path, clock, game, guard)
    rec.poll()
    rec.live.get(after=0, timeout=10)
    guard["why"] = "ram: 1425 MB available < 1500"
    clock.t = 1111.8
    rec.poll()
    clock.t = 1112.8
    rec.poll()
    guard["why"] = None
    clock.t = 1118.0
    rec.poll()
    assert rec.run is not None
    rec.live.get(after=1, timeout=10)
    clock.t = 1192.6
    rec.stop("run end")
    evs = json.loads((tmp_path / "video" / "index.json").read_text())["events"]
    assert evs == [
        {"t": 1000.0, "ev": "start", "after": "starting"},
        {"t": 1111.8, "ev": "stop", "reason": "ram: 1425 MB available < 1500"},
        {"t": 1118.0, "ev": "start", "after": "guard: ram: 1425 MB available < 1500"},
        {"t": 1192.6, "ev": "stop", "reason": "run end"},
    ]
    assert make(tmp_path, clock, game).events == evs  # kept across a restart of the recorder


def test_recorder_logs_a_crash(tmp_path: Path, fake_env):
    fake_env.setenv("FAKE_EXIT", "1")
    clock, game = Clock(1000.0), {"cap": Capture()}
    rec = make(tmp_path, clock, game)
    rec.poll()
    rec.run.proc.wait(10)
    clock.t = 1002.0
    rec.poll()
    assert rec.events[-1] == {"t": 1002.0, "ev": "exit", "code": 1, "restart_in": 5.0}


def test_recorder_warns_the_runner_log_on_exit_restart_and_empty_segments(tmp_path: Path, fake_env):
    # r13 a1 (2026-11-04): the x11grab capture broke 80 s before the game died; only index.json knew it
    fake_env.setenv("FAKE_SEGMENTS", "2")
    fake_env.setenv("FAKE_BYTES", "0")
    fake_env.setenv("FAKE_EXIT", "1")
    warned: list[str] = []
    clock, game = Clock(1000.0), {"cap": Capture()}
    rec = make(tmp_path, clock, game, warn=warned.append)
    rec.poll()
    rec.run.proc.wait(10)
    clock.t = 1002.0
    rec.poll()
    video = tmp_path / "video"
    assert warned == [
        f"recorder: segment rec-1000-0000.mp4 is empty (0 bytes; see {video / 'ffmpeg.log'})",
        f"recorder: segment rec-1000-0001.mp4 is empty (0 bytes; see {video / 'ffmpeg.log'})",
        f"recorder: ffmpeg exited (1) after 2 s, restart in 5 s (see {video / 'ffmpeg.log'})",
    ]
    fake_env.delenv("FAKE_EXIT")
    fake_env.setenv("FAKE_BYTES", "1000")
    clock.t = 1007.0
    rec.poll()
    assert warned[3:] == ["recorder: ffmpeg restarted after it exited (1, 1 crash(es))"]
    rec.live.get(after=1, timeout=10)
    rec.poll()
    rec.stop()  # a clean stop with full segments: no warning, and an empty one is reported once
    assert len(warned) == 4


def test_recorder_restarts_when_the_window_changes(tmp_path: Path, fake_env):
    clock, game = Clock(1000.0), {"cap": Capture(":1", "0x5")}
    rec = make(tmp_path, clock, game)
    rec.poll()
    rec.live.get(after=0, timeout=10)
    first = rec.run
    game["cap"] = Capture(":1", "0x9")  # the game restarted: new window
    clock.t = 1100.0
    rec.poll()
    assert rec.run is not first and rec.run.capture.window_id == "0x9"
    rec.stop()


def test_recorder_keeps_the_index_across_restarts(tmp_path: Path, fake_env):
    clock, game = Clock(1000.0), {"cap": Capture()}
    rec = make(tmp_path, clock, game)
    rec.poll()
    rec.live.get(after=0, timeout=10)
    rec.stop()
    again = make(tmp_path, clock, game)
    assert [s["file"] for s in again.segments] == ["rec-1000-0000.mp4", "rec-1000-0001.mp4"]


# ------------------------------------------------------------ one real ffmpeg run


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg")
def test_real_ffmpeg_writes_a_playable_mp4(tmp_path: Path):
    out = tmp_path / "video"
    spec = RecordSpec(
        out,
        encoder="libx264",
        segment_s=2,
        duration_s=3,
        source=("-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=15"),
    )
    rec = Recorder(spec, probe=lambda: Capture(), clock=time.time)
    rec.poll()
    assert rec.run.proc.wait(60) == 0
    rec.poll()
    segs = recorder.read_index(out)
    assert [s["file"] for s in segs] == [f"{segs[0]['run']}-0000.mp4", f"{segs[0]['run']}-0001.mp4"]
    assert all(s["end"] is not None for s in segs) and rec.live.seq >= 3
    assert rec.live.data[:2] == b"\xff\xd8"
    total = 0.0
    for s in segs:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height,pix_fmt:format=duration",
                "-of",
                "json",
                str(out / s["file"]),
            ],
            capture_output=True,
            text=True,
            check=True,
            env=os.environ,
        )
        info = json.loads(probe.stdout)
        st = info["streams"][0]
        assert (st["codec_name"], st["width"], st["height"], st["pix_fmt"]) == ("h264", 1280, 720, "yuv420p")
        total += float(info["format"]["duration"])
    assert 2.5 <= total <= 3.5
    dec = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(out / segs[0]["file"]), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dec.returncode == 0 and dec.stderr == ""


def test_sized_is_16_9_with_an_even_width():
    spec = RecordSpec(Path("v"))
    assert [(s.width, s.height, s.fps) for s in (recorder.sized(spec, 30, h) for h in (720, 1080, 480, 144))] == [
        (1280, 720, 30),
        (1920, 1080, 30),
        (854, 480, 30),
        (256, 144, 30),
    ]


def test_recorder_restarts_in_a_new_format(tmp_path: Path, fake_env):
    # a start or resume of a playthrough with another [recording] fps/height: the running capture restarts in it
    clock, game = Clock(1000.0), {"cap": Capture(":1", "0x5")}
    rec = make(tmp_path, clock, game)
    rec.poll()
    rec.live.get(after=0, timeout=10)
    first = rec.run
    assert first is not None and "fps=15,scale=1280:720" in " ".join(first.proc.args)
    rec.configure(True, 30, 1080)
    clock.t = 1100.0
    rec.poll()
    assert rec.run is not first and rec.run is not None and rec.run.spec.fps == 30
    assert "fps=30,scale=1920:1080" in " ".join(rec.run.proc.args)
    rec.stop()


def test_a_bench_run_is_recorded_at_the_evidence_videos_game_size(tmp_path: Path, monkeypatch):
    from bg3harness.video import draw

    monkeypatch.setattr(recorder.hostos, "WINDOWS", False)  # the X11 capture (Windows' DXGI probe needs a desktop)
    run = recorder.run_recording(tmp_path, {"DISPLAY": ":9"}, tmp_path, "libx264")
    spec = run.rec.spec
    assert (spec.width, spec.height, spec.live, spec.encoder) == (draw.GAME_W, draw.GAME_H, False, "libx264")
    assert "scale=1408:792:force_original_aspect_ratio=decrease,pad=1408:792" in " ".join(
        recorder.ffmpeg_args(spec, Capture(":9", None), "rec-1")
    )


def test_a_bench_runs_recording_stops_under_1_gb_free(tmp_path: Path, monkeypatch):
    seen: list[Path] = []
    monkeypatch.setattr(recorder, "disk_free_mb", lambda p: seen.append(p) or 900)
    monkeypatch.setattr(recorder, "mem_available_mb", lambda text: 8000)  # not this host's RAM
    monkeypatch.setattr(recorder.hostos, "WINDOWS", False)  # the X11 capture (Windows' DXGI probe needs a desktop)
    run = recorder.run_recording(tmp_path / "rec", {"DISPLAY": ":9"}, tmp_path, "libx264")
    assert run.rec.guard() == "disk: 900 MB free < 1024"
    assert seen == [tmp_path / "rec"]


def test_the_encoder_setting_lives_in_localappdata_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # QA Q1-08: the doctor wrote C:\Users\<user>\.config\bg3ai\record-encoder, a folder no Windows user looks in
    home = tmp_path / "home"
    monkeypatch.setattr(recorder.hostos, "WINDOWS", True)
    local = tmp_path / "AppData" / "Local"
    assert recorder.encoder_file({"LOCALAPPDATA": str(local)}, home) == local / "bg3ai" / "record-encoder"
    assert recorder.encoder_file({}, home) == home / "AppData" / "Local" / "bg3ai" / "record-encoder"
    assert recorder.encoder_file({"BG3AI_CONFIG_DIR": str(tmp_path / "cfg"), "LOCALAPPDATA": str(local)}, home) == (
        tmp_path / "cfg" / "record-encoder"
    )  # the override still wins
    monkeypatch.setattr(recorder.hostos, "WINDOWS", False)  # Linux: unchanged
    assert recorder.encoder_file({"LOCALAPPDATA": str(local)}, home) == home / ".config" / "bg3ai" / "record-encoder"
    xdg = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    assert recorder.encoder_file(xdg, home) == tmp_path / "xdg" / "bg3ai" / "record-encoder"


# ------------------------------------------------------------ Windows without a presented display (tudorpc 2026-12-16)


def test_args_windows_gfxcapture_of_the_game_window_by_hwnd(tmp_path: Path):
    a = recorder.ffmpeg_args(RecordSpec(tmp_path, encoder="h264_nvenc", live=False),
                             Capture("0", "1311462", grab="gfxcapture"), "p")  # fmt: skip
    graph = a[a.index("-filter_complex") + 1]
    assert a[a.index("-init_hw_device") : a.index("-filter_complex")] == [
        "-init_hw_device", "d3d11va=dda:0", "-filter_hw_device", "dda"]  # fmt: skip
    assert graph.startswith("gfxcapture=hwnd=1311462:max_framerate=15:capture_cursor=0,hwdownload,format=bgra,fps=15,")
    assert "-nostdin" not in a and "-i" not in a and "ddagrab" not in graph  # stop()'s "q" on stdin, no input
    exe = recorder.ffmpeg_args(RecordSpec(tmp_path, live=False), Capture("1", None, grab="gfxcapture"), "p")
    assert exe[exe.index("-filter_complex") + 1].startswith(
        "gfxcapture=window_exe=^bg3(_dx11)?\\.exe$:max_framerate=15"
    )
    assert exe[exe.index("-init_hw_device") + 1] == "d3d11va=dda:1"


def test_windows_probe_gives_gfxcapture_the_game_windows_hwnd():
    probe = recorder.windows_probe(lambda: True, lambda: (1, 0, 1311462))
    assert probe() == Capture("1", "1311462", grab="gfxcapture")


def test_the_filter_check(monkeypatch: pytest.MonkeyPatch):
    seen: list[list[str]] = []

    def ran(code: int | None, out: str = ""):
        def run(args: list[str], **kw: object):
            seen.append(args)
            if code is None:
                raise subprocess.TimeoutExpired(args, float(kw["timeout"]))  # type: ignore[arg-type]
            return subprocess.CompletedProcess(args, code, out, "")

        return run

    filters = " ... ddagrab          V->V  ...\n ... gfxcapture        |->V       Windows.Graphics.Capture\n"
    assert recorder.ffmpeg_has_filter("ff", "gfxcapture", run=ran(0, filters))
    assert not recorder.ffmpeg_has_filter("ff", "gfxcapture", run=ran(0, " ... ddagrab V->V\n"))


class WaitingProc(PipeProc):
    """A Windows ffmpeg whose source never gives a frame: it writes nothing and exits on "q" with 1 (tudorpc)."""

    def write(self, b: bytes) -> int:
        if b == b"q":
            self.code = 1
        return len(b)


def test_no_frame_is_named_while_running_and_at_the_stop(tmp_path: Path):
    """win-report Task 4: the acceptance recorder row said "0 segment(s), ffmpeg exit 1" with an empty ffmpeg.log."""
    clock, warned = Clock(), []
    rec = Recorder(RecordSpec(tmp_path, live=False), lambda: WIN, clock,
                   spawn=lambda _a, _l: WaitingProc(), warn=warned.append)  # fmt: skip
    rec.poll()
    clock.t += recorder.NO_FRAME_S - 1
    rec.poll()
    assert warned == []  # not yet
    clock.t += 1
    rec.poll()
    cause = "no frame from gfxcapture in 20 s (ffmpeg opened no segment and wrote no log line)"
    assert warned == [f"recorder: {cause}"]
    clock.t += 5
    rec.stop("run end")
    assert warned == [f"recorder: {cause}"]  # said once
    events = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["events"]
    assert [e["ev"] for e in events] == ["start", "no_frame", "stop"]
    assert events[2] == {"t": clock.t, "ev": "stop", "reason": "run end", "cause": cause}


def test_a_windows_run_that_writes_segments_gets_no_no_frame(tmp_path: Path):
    """review-wgc F3 (R8): a healthy ffmpeg at -loglevel warning writes no log line, so the open segment alone tells
    a working Windows run from one whose source gives no frame."""
    clock, warned = Clock(), []
    rec = Recorder(RecordSpec(tmp_path, live=False), lambda: WIN, clock,
                   spawn=lambda _a, _l: WaitingProc(), warn=warned.append)  # fmt: skip
    rec.poll()
    assert rec.run is not None
    (tmp_path / f"{rec.run.prefix}-0000.mp4").write_bytes(b"x" * 10)  # the muxer opened its first segment
    clock.t += recorder.NO_FRAME_S + 10
    rec.poll()
    rec.stop("run end")
    assert warned == []
    events = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["events"]
    assert [e["ev"] for e in events] == ["start", "stop"] and "cause" not in events[-1]


def test_no_frame_names_the_crash_and_stays_quiet_when_ffmpeg_logged(tmp_path: Path):
    def crash(out: Path, log: str = "") -> Recorder:
        clock, procs = Clock(), []

        def spawn(_a: list[str], _l: Path) -> WaitingProc:
            procs.append(WaitingProc())
            return procs[-1]

        rec = Recorder(RecordSpec(out, live=False), lambda: Capture("0", "9", grab="gfxcapture"), clock, spawn=spawn)
        rec.poll()
        if log:
            with (out / "ffmpeg.log").open("a", encoding="utf-8") as f:
                f.write(log)
        clock.t += 3
        procs[-1].code = 1
        rec.poll()
        return rec

    cause = "no frame from gfxcapture in 3 s (ffmpeg opened no segment and wrote no log line)"
    rec = crash(tmp_path / "a")
    # what RunRecording.check raises with, through the backoff that follows the crash
    assert rec.reason == f"restart backoff (ffmpeg exited 1: {cause}, 1 crashes)"
    assert rec.events[-1] == {"t": rec.clock(), "ev": "exit", "code": 1, "restart_in": 5.0, "cause": cause}
    rec = crash(tmp_path / "b", "[Parsed_gfxcapture_0] Failed to find capture source\n")  # its log names the cause
    assert rec.reason == "restart backoff (ffmpeg exited 1, 1 crashes)" and "cause" not in rec.events[-1]


def test_linux_capture_keeps_its_messages_without_a_frame(tmp_path: Path):
    clock, warned = Clock(), []
    rec = Recorder(RecordSpec(tmp_path, live=False), lambda: Capture(":1", "0x5"), clock,
                   spawn=lambda _a, _l: WaitingProc(), warn=warned.append)  # fmt: skip
    rec.poll()
    clock.t += 60
    rec.poll()
    rec.stop("run end")
    assert warned == []
    assert json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["events"][-1] == {
        "t": clock.t, "ev": "stop", "reason": "run end"}  # fmt: skip
