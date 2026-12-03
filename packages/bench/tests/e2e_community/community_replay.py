"""A test tool that turns a copy of a finished run into a ticketed run (tests only, never a submit path).

No game runs here, so a ticketed run is made the one honest way left: take a ticket from a site, then play the
run's recorded record lines back into an empty run dir in their own order and at their own times while bench's real
ticket client (bg3bench.tickets.Ticketed, Beats, Tail) watches that dir and sends the beats and the end, exactly as it
does beside a live run. The beats, their roots and the site's stored times are therefore what a live run of those
lines would have produced; nothing here writes a beat itself.

Two clocks:
- FakeClock (the pytest tests): the fake site and the replay share it, so a recorded run plays back in no time at the
  times it was recorded (set the clock just before the run's start first).
- RealClock (run_local.py against `wrangler dev`): the site stamps beats with the real time, so the copy's times are
  first moved to now (`shift_times`, every epoch second in its JSON files by the same whole number of seconds) and the
  playback takes as long as the run did.

Also here: `fake_render`, the renderer's outputs (render.json, frames/, evidence.mp4) made without a recording, for
tests: the real renderer needs the game's recording, which these run copies don't have.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import tarfile
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from bg3bench import matrix, tickets
from bg3bench.submission import bundle, ticket_hash

Json = dict[str, Any]
FIXTURES = Path(__file__).parent / "fixtures"
LUNA = FIXTURES / "luna-windmill.run.tar.gz"  # fixture-luna-windmill (a v0.11 run): 103 s, valid, passed
EPOCH = re.compile(rb"(?<![\w.])(1[6-9]\d{8})(?=[.,}\]\s]|$)")  # 2020-2033 in epoch seconds, not inside a word
LEAD_S = 5  # a shifted run starts this long after "now": room for the ticket's round trip
SKIP = (tickets.TICKET_FILE, tickets.BEATS_FILE)
UNTICKETED_PACE_S = 60.0  # the site's beat_s (src/tickets.ts BEAT_S): paces a replay that got no ticket


class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, s: float) -> None: ...


@dataclass(frozen=True)
class Replayed:
    run_dir: Path
    ticket: Json | None  # the run dir's ticket.json once the end went (None: the site gave no ticket)
    result: matrix.RunResult


def unpack_fixture(dest: Path, archive: Path = LUNA) -> Path:
    """A fresh run dir from a committed fixture archive (make_fixture.py)."""
    dest.mkdir(parents=True)
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    return dest


def run_start(run_dir: Path) -> float:
    for line in (run_dir / ticket_hash.FACTS).read_bytes().splitlines():
        row = json.loads(line)
        if row.get("mark") == "run_start":
            return float(row["t"])
    raise ValueError(f"{run_dir}: no run_start mark")


def shift_times(run_dir: Path, delta: int) -> None:
    """Move every epoch-seconds number in the run dir's top-level JSON files by `delta` whole seconds. Only the integer
    part changes, so the decimals, the bytes around them and every difference between two times stay as recorded."""

    def move(m: re.Match[bytes]) -> bytes:
        return str(int(m[1]) + delta).encode()

    for p in sorted(run_dir.iterdir()):
        if p.is_file() and p.suffix in (".json", ".jsonl"):
            p.write_bytes(EPOCH.sub(move, p.read_bytes()))


def shift_to(run_dir: Path, start: float) -> int:
    """shift_times so that the run starts at `start` (rounded up to a whole second); returns the shift."""
    delta = math.ceil(start - run_start(run_dir))
    shift_times(run_dir, delta)
    return delta


def _lines(path: Path) -> list[tuple[float, bytes]]:
    """A stream's complete lines with their times (a line without one plays with the line before it)."""
    out: list[tuple[float, bytes]] = []
    t = float("-inf")
    for line in ticket_hash.complete_lines(path.read_bytes()):
        try:
            row: Any = json.loads(line)
            v: Any = cast(Json, row).get("t") if isinstance(row, dict) else None
            t = float(v) if v is not None else t
        except ValueError:
            pass
        out.append((t, line))
    return out


class _Player:
    """matrix's run_one for one replay: writes the recorded lines whose time has come, then lets the ticket client beat,
    then waits one beat interval, until every line is written."""

    def __init__(
        self,
        run_dir: Path,
        streams: dict[str, list[tuple[float, bytes]]],
        clock: Clock,
        lag_s: float,
        result: Json,
        beats: list[tuple[Callable[[], None], float]],
    ) -> None:
        self.dir, self.clock, self.lag_s, self.res, self.beats = run_dir, clock, lag_s, result, beats
        self.pending = {n: deque(ls) for n, ls in streams.items()}

    def run_dir(self, job: dict[str, Any]) -> Path:
        return self.dir

    def _write_due(self) -> None:
        now = self.clock.now() - self.lag_s
        for name, q in self.pending.items():
            due: list[bytes] = []
            while q and q[0][0] <= now:
                due.append(q.popleft()[1] + b"\n")
            if due:
                with (self.dir / name).open("ab") as f:
                    f.write(b"".join(due))

    def __call__(self, job: dict[str, Any]) -> matrix.RunResult:
        # no ticket (optional, and the site gave none): the lines are written all the same, with nothing watching
        tick, every = self.beats[-1] if self.beats else (lambda: None, UNTICKETED_PACE_S)
        while True:
            self._write_due()
            if not any(self.pending.values()):
                break
            tick()
            self.clock.sleep(every)
        res = self.res
        return matrix.RunResult(res.get("run_id"), bool(res.get("valid")), res.get("passed"), res.get("cost_usd"))


def replay(
    src: Path,
    dst: Path,
    site: tickets.Site,
    token: str | None,
    clock: Clock,
    *,
    values: Sequence[str] = (),
    lag_s: float = 1.0,
    optional: bool = False,
) -> Replayed:
    """Play run dir `src` into the new dir `dst` under a ticket from `site` (module docstring). Every file but the
    record streams is copied first (a ticket.json of src is not); the streams are written as their lines come due.
    `values`: what bench's scrub replaces verbatim (tickets.literals), the same values pack must get. `optional`: as the
    matrix's automatic tickets, play without a ticket when the site gives none (else the start is refused)."""
    dst.mkdir(parents=True)
    streams: dict[str, list[tuple[float, bytes]]] = {}
    for p in sorted(src.iterdir()):
        if p.is_file() and ticket_hash.is_stream(p.name):
            streams[p.name] = _lines(p)
        elif p.is_dir():
            shutil.copytree(p, dst / p.name)
        elif p.name not in SKIP:
            shutil.copy2(p, dst / p.name)
    man = json.loads((src / "manifest.json").read_bytes())
    res = json.loads((src / "result.json").read_bytes())
    job = {
        "id": dst.name,
        "scenario": man["scenario"]["name"],
        "model": man["model"]["slug"],
        "client": man["client"]["name"],
        "condition": man["condition"],
    }
    beats: list[tuple[Callable[[], None], float]] = []

    def start_beats(tick: Callable[[], None], every: float) -> Callable[[], None]:
        beats.append((tick, every))  # driven by _Player on `clock`, not on a thread: deterministic
        return lambda: None

    player = _Player(dst, streams, clock, lag_s, {**res, "run_id": man.get("run_id")}, beats)
    ticketed = tickets.Ticketed(
        player,
        site,
        token=lambda: token,
        values=lambda _token: list(values),
        suite_tag=man["versions"]["suite"],
        now=clock.now,
        start_beats=start_beats,
        optional=optional,
        warn=lambda _msg: None,
    )
    result = ticketed(job)
    ticket_path = dst / tickets.TICKET_FILE
    ticket = json.loads(ticket_path.read_bytes()) if ticket_path.is_file() else None
    return Replayed(dst, ticket, result)


def flip_time_digit(path: Path, line: int) -> None:
    """Change one byte of a stream: the last digit of line `line`'s time (a hundredth of a second, still valid JSON,
    nothing but the hashes notices)."""
    data = bytearray(path.read_bytes())
    start = 0
    for _ in range(line):
        start = data.index(b"\n", start) + 1
    i = data.index(b'"t":', start) + 4
    while chr(data[i + 1]).isdigit() or data[i + 1] == ord("."):
        i += 1
    data[i] = ord("1") if data[i] != ord("1") else ord("2")
    path.write_bytes(bytes(data))


# ------------------------------------------------------------------------------------------------- render (fake)

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64 + b"\xff\xd9"


def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def mp4(seconds: float) -> bytes:
    """A minimal MP4 (ftyp, mdat, moov with an mvhd at timescale 1000) that pack.mp4_duration reads as `seconds`."""
    mvhd = bytes(4) + bytes(8) + (1000).to_bytes(4, "big") + round(seconds * 1000).to_bytes(4, "big") + bytes(80)
    return _box(b"ftyp", b"isom\0\0\2\0") + _box(b"mdat", b"\0" * 64) + _box(b"moov", _box(b"mvhd", mvhd))


def fake_render(bundle_dir: Path, out: Path) -> Path:
    """What bg3harness.video.render leaves in `out` for the bundle in bundle_dir, without a recording: render.json for
    the bundle's run_hash (its first events marked at their times), one JPEG frame per 30 s, and an evidence.mp4 whose
    header gives the run's wall_s."""
    env = json.loads((bundle_dir / bundle.ENVELOPE).read_bytes())
    wall = float(json.loads((bundle_dir / "result.json").read_bytes())["wall_s"])
    evs = [
        (p.name, json.loads(line))
        for p in sorted(bundle_dir.glob("*.events.jsonl"))
        for line in p.read_bytes().splitlines()
        if line.strip()
    ]
    t0 = evs[0][1]["t"]
    marks = [{"file": n, "seq": e["seq"], "at_s": round(e["t"] - t0, 2)} for n, e in evs[:20] if e["t"] - t0 <= wall]
    render = {
        "schema": 1,
        "run_hash": env["run_hash"],
        "video_start": t0,
        "video_end": t0 + wall,
        "fps": 15,
        "events": marks,
    }
    (out / "frames").mkdir(parents=True)
    (out / "render.json").write_text(json.dumps(render), encoding="utf-8")
    for i in range(max(1, round(wall / 30))):
        (out / "frames" / f"{i}.jpg").write_bytes(JPEG)
    (out / "evidence.mp4").write_bytes(mp4(wall))
    return out
