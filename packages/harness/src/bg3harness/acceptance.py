# pyright: basic
"""The acceptance list as one command: launch, attach, read state, move, dialogue, combat turn, save/load, recorder
on/off, clean stop, each PASS/FAIL/SKIP with the call and an output excerpt, and a JSON summary. The same rows on
Windows (winlaunch, the start save loaded from the main menu) and Linux (launch_game.sh), so it doubles as a parity
smoke test.

    uv run python -m bg3harness.acceptance                       # the game that is up, as it is
    uv run python -m bg3harness.acceptance --launch --save Tav-1522126493__SCN-fight_act1_grove_gate --stop

The game side is the run host's own: GameController(AppHost) launches, loads the save (launch_and_load; a game that
is already up loads it through ui.menu, as the Windows launch does) and stops the game. The tool rows call the real
bridge (bg3ai.server, a child process over MCP stdio, as an agent does) on the same runtime/ as the controller. The
controller and the bridge never talk to the game at the same time (bg3se has one debugger slot). save/load writes a
named save acc-<time> and leaves it there; it loads that save in a second bridge session whose save owner is the name
the game gave the save's folder (<owner>-<n>__acc-<time>): the start save's folder doesn't tell it (live 2026-12-03:
a Tav-…__SCN save's new saves were filed under 'Claude').

Exit status 0 when no row FAILed, 1 otherwise. Rows are written to <out>/summary.json (default
runtime/acceptance/<time>/).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from bg3ai import hostos, tool_classes
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from . import recorder
from .game import controller as gamectl
from .game import io as game
from .game.host import AppHost

REPO = Path(__file__).resolve().parents[4]
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
TOOL_TIMEOUT_S = 120  # one tool row (its calls together)
SAVE_LOAD_TIMEOUT_S = 300  # save, then load of that save (the load waits for the level)
SAVE_POLL_S = 1.0  # while waiting for the save's folder: a get_status between looks (a queued save runs between calls)
BRIDGE_START_S = 120  # the bridge's MCP handshake (its first start on Windows builds bytecode)
RECORD_S = 10.0  # seconds recorded by the recorder row
EXCERPT = 300  # characters of each call's output kept in a row
NO_GAME = "No game session loaded"  # get_status at the main menu
PLAYTHROUGH = "acceptance"  # BG3AI_PLAYTHROUGH: save_game/load_game refuse without one


@dataclass
class Row:
    name: str
    status: str
    call: str
    excerpt: str
    seconds: float = 0.0


def excerpt(text: str) -> str:
    return " ".join(text.split())[:EXCERPT]


async def calls(session: ClientSession, steps: list[tuple[str, dict[str, Any]]]) -> tuple[bool, str, list[str]]:
    """Run the tool calls in order, stopping at the first that failed (an MCP error or a failure the tool reports:
    bg3ai.tool_classes.failed). -> (all ok, the calls as written, each call's text)."""
    texts: list[str] = []
    done: list[str] = []
    for tool, args in steps:
        done.append(f"{tool}({', '.join(f'{k}={v!r}' for k, v in args.items())})")
        res = await session.call_tool(tool, args)
        text = "\n".join(getattr(c, "text", "") for c in res.content)
        texts.append(text)
        if res.is_error or tool_classes.failed(text, tool):
            return False, "; ".join(done), texts
    return True, "; ".join(done), texts


async def timed(
    name: str, timeout: float, body: Callable[[], Awaitable[Row]], doing: Callable[[], str] = lambda: ""
) -> Row:
    """body's row, or a FAIL at the timeout saying what it was waiting on (doing(): QA Q1-25, a bare "no answer in
    300 s" didn't say whether the save or the wait for it on disk hung)."""
    t0 = time.monotonic()
    try:
        row = await asyncio.wait_for(body(), timeout)
    except TimeoutError:
        row = Row(name, FAIL, "", f"no answer in {timeout:.0f} s" + (f": {d}" if (d := doing()) else ""))
    except Exception as e:  # a row's crash is that row's FAIL, the next rows still run
        row = Row(name, FAIL, "", f"{type(e).__name__}: {e}")
    row.seconds = round(time.monotonic() - t0, 1)
    return row


async def tool_rows(session: ClientSession, label: str, saved: Callable[[], str | None]) -> list[Row]:
    """attach, read state, move, dialogue, combat turn and the save half of save/load through the bridge (saved():
    the save's folder once the game has written it, else None). Without a loaded game (get_status at the menu) the
    in-game rows SKIP."""
    in_game = False

    async def attach() -> Row:
        nonlocal in_game
        ok, call, texts = await calls(session, [("get_status", {})])
        in_game = ok and NO_GAME not in texts[-1]
        return Row("attach", PASS if ok else FAIL, call, excerpt(texts[-1]))

    async def read_state() -> Row:
        ok, call, texts = await calls(session, [("get_status", {"full": True}), ("get_party", {}),
                                                ("get_nearby", {}), ("look", {"full": True})])  # fmt: skip
        return Row("read_state", PASS if ok else FAIL, call, excerpt(texts[-1]))

    async def move() -> Row:
        ok, call, texts = await calls(session, [("walk_toward", {"direction": "N", "max_m": 3})])
        return Row("move", PASS if ok else FAIL, call, excerpt(texts[-1]))

    async def dialogue() -> Row:
        ok, call, texts = await calls(session, [("get_dialogue", {})])
        if ok and not texts[-1].startswith("DIALOGUE"):
            # QA Q1-13: say what the row needs, since a scenario save can start before its conversation
            hint = "no conversation open (this row needs a save loaded inside a conversation): "
            return Row("dialogue", SKIP, call, hint + excerpt(texts[-1]))
        if ok:
            ok, more, texts = await calls(session, [("dialogue_advance", {})])
            call = f"{call}; {more}"
        return Row("dialogue", PASS if ok else FAIL, call, excerpt(texts[-1]))

    async def combat() -> Row:
        ok, call, texts = await calls(session, [("get_combat_state", {})])
        if ok and not texts[-1].startswith("COMBAT"):
            # QA Q1-13: the grove-gate fight save loads before its fight (it starts when the party walks to the
            # gate), so "load a fight save" sent the player to the save they had just loaded
            hint = "not in combat (this row needs a save loaded with a fight already on; a fight scenario's save "
            hint += "can start before its fight): "
            return Row("combat", SKIP, call, hint + excerpt(texts[-1]))
        if ok and "YOUR ACTIONS" not in texts[-1]:
            return Row("combat", SKIP, call, "not the party's turn: " + excerpt(texts[-1]))
        if ok:
            ok, more, texts = await calls(session, [("end_turn", {})])
            call = f"{call}; {more}"
        return Row("combat", PASS if ok else FAIL, call, excerpt(texts[-1]))

    waiting = [""]  # what save_load waits on, for its timeout's FAIL

    async def save_load() -> Row:
        waiting[0] = f"save_game(label={label!r}) never answered"
        ok, call, texts = await calls(session, [("save_game", {"label": label})])
        waiting[0] = f"save_game answered ({excerpt(texts[-1])}) but no save {label!r} appeared in the save folder"
        while ok and (folder := saved()) is None:  # the bridge saves in the background: it stays up until it's done
            await asyncio.sleep(SAVE_POLL_S)
            ok, _, more = await calls(session, [("get_status", {})])
            texts += more
            waiting[0] = waiting[0].split("; last get_status: ")[0] + f"; last get_status: {excerpt(more[-1])}"
        return Row("save_load", PASS if ok else FAIL, call, f"on disk as {folder}" if ok else excerpt(texts[-1]))

    rows = [await timed("attach", TOOL_TIMEOUT_S, attach)]
    if rows[0].status == FAIL:
        return rows + [Row(n, SKIP, "", "the bridge didn't attach") for n in GAME_ROWS]
    if not in_game:
        return rows + [Row(n, SKIP, "", "no game loaded (give --save FOLDER)") for n in GAME_ROWS]
    for name, body in (("read_state", read_state), ("move", move), ("dialogue", dialogue), ("combat", combat)):
        rows.append(await timed(name, TOOL_TIMEOUT_S, body))
    rows.append(await timed("save_load", SAVE_LOAD_TIMEOUT_S, save_load, lambda: waiting[0]))
    return rows


GAME_ROWS = ("read_state", "move", "dialogue", "combat", "save_load")
TOOL_ROWS = ("attach", *GAME_ROWS)


def bridge_env(runtime: Path, out: Path, owner: str | None, base: Mapping[str, str]) -> dict[str, str]:
    """The bridge's env for the game that is up: the controller's runtime/ (winlaunch's game record, the actions
    log), the memory dir under out, no background threads that open their own debugger connection (bg3se serves
    one), save_game/load_game on for this owner's saves."""
    env = {
        **base,
        "BG3AI_RUNTIME": str(runtime),
        "BG3AI_MEMORY_DIR": str(out / "memory"),
        "BG3AI_AUTO_SESSION": "0",
        "BG3AI_MOVIE_SKIP": "0",
        "BG3AI_METRICS_SAMPLE_S": "0",
        "BG3AI_PLAYTHROUGH": PLAYTHROUGH,
    }
    if owner:
        env["BG3AI_SAVE_OWNER"] = owner
    (out / "memory").mkdir(parents=True, exist_ok=True)
    return env


async def bridge_rows(env: dict[str, str], cwd: Path, label: str, saved: Callable[[], str | None]) -> list[Row]:
    params = StdioServerParameters(command=sys.executable, args=["-m", "bg3ai.server"], env=env, cwd=str(cwd))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await asyncio.wait_for(session.initialize(), BRIDGE_START_S)
        return await tool_rows(session, label, saved)


def saved_folder(save_dir: Path, label: str) -> str | None:
    """The folder the game wrote for the named save `label` (<owner>-<n>__<label>; the newest if several), else None."""
    found = [d for d in save_dir.glob(f"*__{label}") if d.is_dir() and game.parse_save_folder(d.name)]
    return max(found, key=lambda d: d.stat().st_mtime).name if found else None


async def load_calls(env: dict[str, str], cwd: Path, label: str) -> tuple[bool, str, list[str]]:
    """load_game of the save just written, then get_status, in a bridge whose save owner is the save's."""
    params = StdioServerParameters(command=sys.executable, args=["-m", "bg3ai.server"], env=env, cwd=str(cwd))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await asyncio.wait_for(session.initialize(), BRIDGE_START_S)
        return await calls(session, [("load_game", {"save": label}), ("get_status", {})])


def load_half(
    row: Row, folder: str, owner: str | None, env: Callable[[str], dict[str, str]], cwd: Path, label: str
) -> Row:
    """The save_load row's load: owner = --owner, else the name the game gave the save's folder."""
    who = owner or game.parse_save_folder(folder).owner  # pyright: ignore[reportOptionalMemberAccess]
    t0 = time.monotonic()
    try:
        ok, call, texts = asyncio.run(asyncio.wait_for(load_calls(env(who), cwd, label), SAVE_LOAD_TIMEOUT_S))
        text = texts[-1]
    except Exception as e:  # the second bridge didn't start, or the load never answered
        ok, call, text = False, "load_game(...)", f"{type(e).__name__}: {e}"
    row.status = PASS if ok else FAIL
    row.call = f"{row.call}; {call} [owner {who}]"
    row.excerpt = excerpt(text)
    row.seconds = round(row.seconds + time.monotonic() - t0, 1)
    return row


def game_row(ctl: gamectl.GameController, up: bool, launch: bool, save: str | None) -> Row:
    """launch (and load): launch_and_load(save) / launch to the menu, or load `save` into the game that is up
    through the main menu's Load page."""
    t0 = time.monotonic()
    if up and launch:
        row = Row("launch", FAIL, "", f"a game is already up (port {game.DEBUG_PORT}): stop it or drop --launch")
    elif not up and not launch:
        row = Row("launch", FAIL, "", f"no game is up (port {game.DEBUG_PORT}): start one or give --launch")
    elif up and not save:
        row = Row("launch", SKIP, "", "attaching to the game that is up")
    else:
        try:
            row = _launch_or_load(ctl, launch, save)
        except Exception as e:  # LaunchGaveUp, Steam/bg3le refusals, a refused menu load
            row = Row("launch", FAIL, "", f"{type(e).__name__}: {e}")
    row.seconds = round(time.monotonic() - t0, 1)
    return row


def _launch_or_load(ctl: gamectl.GameController, launch: bool, save: str | None) -> Row:
    if launch and save:
        s = game.parse_save_folder(save) or game.Save(save, "", save, 0.0)
        loaded = ctl.launch_and_load(s)
        return Row("launch", PASS, f"launch_and_load({save})", f"loaded {loaded.folder}, state {game.game_state()}")
    if launch:
        ctl.launch(None)
        ok = ctl.wait_menu()
        return Row("launch", PASS if ok else FAIL, "launch(None); wait_menu()", f"state {game.game_state()}")
    assert save is not None
    # QA round 2 Q1r2-04: 6 s after winlaunch's "debugger listening" bg3se refused the load's first eval
    # (EVAL_ENGINE_NOT_READY); --launch waits for the menu, so this waits for the mod's client side the same way
    if not ctl.wait_for("the game to finish starting (the mod's ui.menu answers)",
                        lambda: "ui.menu" in game.available_ops("client"), gamectl.MENU_TIMEOUT, 1.0):  # fmt: skip
        still = "the game is still starting: wait for the title screen and rerun"
        return Row("launch", FAIL, f"menu_load({save})", still)
    ctl.menu_load(save)
    started = ctl.wait_for("the load to start", lambda: game.game_state() not in gamectl.MENU_STATES,
                           gamectl.LOAD_START_TIMEOUT, 0.5)  # fmt: skip
    ok = started and ctl.wait_running()
    return Row("launch", PASS if ok else FAIL, f"menu_load({save}); wait_running()", f"state {game.game_state()}")


def recorder_row(out: Path, runtime: Path, env: Mapping[str, str], seconds: float) -> Row:
    """The bench recorder on for `seconds`, then off: PASS when its index lists a segment and the file holds data.
    The recorder's log lines (the runner log in a run: which capture it chose and why, a restart) end the row."""
    t0 = time.monotonic()
    rdir = out / "recording"
    call = f"recorder.run_recording({rdir}) for {seconds:g} s, stop"
    said: list[str] = []
    try:
        rr = recorder.run_recording(rdir, env, runtime, recorder.bench_encoder(env), warn=said.append)
        rr.start()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(1)
            rr.check()
        proc = rr.rec.run.proc if rr.rec.run else None
        rr.stop()
        segs = json.loads((rdir / "index.json").read_text(encoding="utf-8")).get("segments", [])
        sizes = [(rdir / s["file"]).stat().st_size if (rdir / s["file"]).is_file() else 0 for s in segs]
        ok = bool(segs) and all(sizes)
        why = f"{len(segs)} segment(s) {sizes} B, ffmpeg exit {proc.poll() if proc else None}"
        row = Row("recorder", PASS if ok else FAIL, call, excerpt("; ".join([why, *said])))
    except Exception as e:  # no encoder set, ffmpeg not recording, no index
        log = rdir / "ffmpeg.log"
        tail = log.read_text(encoding="utf-8", errors="replace")[-200:] if log.is_file() else ""
        row = Row("recorder", FAIL, call, excerpt("; ".join([f"{type(e).__name__}: {e} {tail}", *said])))
    row.seconds = round(time.monotonic() - t0, 1)
    return row


def stop_row(ctl: gamectl.GameController) -> Row:
    t0 = time.monotonic()
    try:
        ctl.kill()
        row = Row("stop", PASS, "GameController.kill()", f"game gone, port {game.DEBUG_PORT} free")
    except Exception as e:  # processes or the port survive the kill
        row = Row("stop", FAIL, "GameController.kill()", f"{type(e).__name__}: {e}")
    row.seconds = round(time.monotonic() - t0, 1)
    return row


def safe_stdio() -> None:
    """The output is UTF-8, a character it can't encode a "?" (live 2026-12-03: Windows cp1252 stdout redirected to a
    log crashed on a result's "⚠", before the recorder and stop rows and summary.json; QA Q7-14: a region's dash)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def show(row: Row) -> None:
    print(f"{row.status} {row.name:<10} {row.seconds:6.1f}s  {row.call}", flush=True)
    if row.excerpt:
        print(f"     {row.excerpt}", flush=True)


def summary(rows: list[Row], args: argparse.Namespace) -> dict[str, Any]:
    counts = {s: sum(r.status == s for r in rows) for s in (PASS, FAIL, SKIP)}
    return {"platform": sys.platform, "windows": hostos.WINDOWS, "at": datetime.now().isoformat(timespec="seconds"),
            "args": {k: v for k, v in vars(args).items() if k != "out"}, "counts": counts,
            "rows": [asdict(r) for r in rows]}  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bg3harness.acceptance", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--launch", action="store_true", help="launch the game (refused when one is up)")
    ap.add_argument("--save", help="save folder to load (with --launch: launch_and_load; else from the menu)")
    ap.add_argument("--owner", help="save owner for the load half of save/load (default: from the new save's folder)")
    ap.add_argument("--stop", action="store_true", help="stop the game at the end even if this run didn't launch it")
    ap.add_argument("--no-record", action="store_true", help="SKIP the recorder row")
    ap.add_argument("--record-s", type=float, default=RECORD_S, help="seconds the recorder row records")
    ap.add_argument("--out", type=Path, help="output dir (default runtime/acceptance/<time>)")
    args = ap.parse_args(argv)
    safe_stdio()
    runtime = Path(os.environ.get("BG3AI_RUNTIME") or REPO / "runtime")
    out: Path = args.out or runtime / "acceptance" / f"{datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    parsed = game.parse_save_folder(args.save) if args.save else None
    owner = args.owner or (parsed.owner if parsed else None)
    host = AppHost(runtime, REPO, log=lambda m: print(f"     game: {m}", flush=True))
    host.begin(out)
    ctl = gamectl.GameController(host)
    rows: list[Row] = []

    def add(row: Row) -> None:
        rows.append(row)
        show(row)

    up = game.port_open()
    add(game_row(ctl, up, args.launch, args.save))
    if rows[0].status == FAIL:
        for name in (*TOOL_ROWS, "recorder"):
            add(Row(name, SKIP, "", "launch/load failed"))
    else:
        env = bridge_env(runtime, out, owner, os.environ)
        label = f"acc-{datetime.now():%H%M%S}"
        found: dict[str, str] = {}

        def saved() -> str | None:
            if folder := saved_folder(host.save_dir, label):
                found["folder"] = folder
            return folder

        try:
            got = asyncio.run(bridge_rows(env, REPO / "play", label, saved))
        except Exception as e:  # the bridge didn't start or its stdio broke
            got = [Row("attach", FAIL, "bg3ai.server over MCP stdio", f"{type(e).__name__}: {e}")]
            got += [Row(n, SKIP, "", "the bridge didn't attach") for n in GAME_ROWS]
        for row in got:
            if row.name == "save_load" and row.status == PASS and "folder" in found:
                env_of = lambda who: bridge_env(runtime, out, who, os.environ)  # noqa: E731
                row = load_half(row, found["folder"], args.owner, env_of, REPO / "play", label)
            add(row)
        add(Row("recorder", SKIP, "", "--no-record") if args.no_record
            else recorder_row(out, runtime, os.environ, args.record_s))  # fmt: skip
    if (args.launch and not up) or (args.stop and up):  # a launch that failed half way is stopped too
        add(stop_row(ctl))
    else:
        add(Row("stop", SKIP, "", "not launched here (--stop stops it)" if up else "no game"))
    data = summary(rows, args)
    (out / "summary.json").write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    c = data["counts"]
    print(f"{c[PASS]} PASS, {c[FAIL]} FAIL, {c[SKIP]} SKIP; summary {out / 'summary.json'}", flush=True)
    return 1 if c[FAIL] else 0


if __name__ == "__main__":
    sys.exit(main())
