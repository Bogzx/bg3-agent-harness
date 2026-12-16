"""bg3harness.acceptance: the rows through the real bridge (bg3ai.server over MCP stdio) against the fake mod, the
launch row's choices, and main() end to end (summary.json, exit status)."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from collections.abc import Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bg3harness import acceptance as acc
from bg3harness.game import io as game
from bg3harness.testing.fakemod import FakeMod
from bg3harness.testing.mcp_bridge import bridge_session
from bg3harness.testing.scripted import FakeClock, GameModel

pytestmark = pytest.mark.integration

TIMEOUT_S = 180


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(asyncio.wait_for(coro, TIMEOUT_S))


def rows_on(model: GameModel, home: Path) -> dict[str, acc.Row]:
    async def go() -> list[acc.Row]:
        with FakeMod(model) as fake:
            async with bridge_session(fake.port, home, {"BG3AI_PLAYTHROUGH": acc.PLAYTHROUGH}) as s:
                return await acc.tool_rows(s, "acc-1", lambda: None)

    rows = run(go())
    assert [r.name for r in rows] == list(acc.TOOL_ROWS)
    return {r.name: r for r in rows}


def test_quiet_game_skips_what_it_cannot_run(tmp_path: Path) -> None:
    model = GameModel(clock=FakeClock())
    model.add_nearby("Arron")
    rows = rows_on(model, tmp_path / "home")

    assert rows["attach"].status == acc.PASS and "gold 100" in rows["attach"].excerpt
    assert rows["read_state"].status == acc.PASS
    assert rows["read_state"].call.startswith("get_status(full=True); get_party(); get_nearby(); look(")
    # the fake mod has no navigation: the tool's own FAILED line is the row's excerpt
    assert rows["move"].status == acc.FAIL and "nav.reach_toward" in rows["move"].excerpt
    assert rows["dialogue"].status == acc.SKIP and rows["dialogue"].excerpt.startswith("no conversation open")
    assert rows["combat"].status == acc.SKIP and rows["combat"].excerpt.startswith("not in combat")
    # QA Q1-13: the hint says what the row needs; "load a fight save" pointed at the fight save just loaded
    assert "load a fight save" not in rows["combat"].excerpt and "fight already on" in rows["combat"].excerpt
    assert "inside a conversation" in rows["dialogue"].excerpt
    # save_game gets as far as the game (the fake mod has no save menus): the row says what refused it
    assert rows["save_load"].status == acc.FAIL and rows["save_load"].call == "save_game(label='acc-1')"


def test_open_dialogue_and_our_turn_are_played(tmp_path: Path) -> None:
    model = GameModel(clock=FakeClock())
    model.add_nearby("Arron")
    model.open_dialogue("Arron", "What do you want?", ["Nothing."])
    model.start_fight(["Goblin"])
    rows = rows_on(model, tmp_path / "home")

    assert rows["dialogue"].status == acc.PASS
    assert rows["dialogue"].call == "get_dialogue(); dialogue_advance()"
    assert rows["combat"].status == acc.PASS and rows["combat"].call == "get_combat_state(); end_turn()"
    assert "end_turn e1 Tav: done" in rows["combat"].excerpt
    # save_game gets as far as the game (the fake mod has no save menus): the row says what refused it
    assert rows["save_load"].status == acc.FAIL and rows["save_load"].call == "save_game(label='acc-1')"


def test_no_game_loaded_skips_the_game_rows() -> None:
    class AtMenu:
        async def call_tool(self, tool: str, args: dict[str, Any]) -> Any:
            text = SimpleNamespace(text="No game session loaded (game state: Menu).")
            return SimpleNamespace(is_error=False, content=[text])

    rows = run(acc.tool_rows(AtMenu(), "acc-1", lambda: None))  # pyright: ignore[reportArgumentType]
    assert [(r.name, r.status) for r in rows] == [("attach", acc.PASS)] + [(n, acc.SKIP) for n in acc.GAME_ROWS]
    assert rows[1].excerpt == "no game loaded (give --save FOLDER)"


class InGame:
    """A bridge session on a loaded game: every call answers; the save's folder shows up after `after` looks."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def call_tool(self, tool: str, args: dict[str, Any]) -> Any:
        self.calls.append(tool)
        text = {"get_combat_state": "Not in combat.", "get_dialogue": "No conversation open."}.get(tool, f"{tool}: ok")
        return SimpleNamespace(is_error=False, content=[SimpleNamespace(text=text)])


def test_the_save_half_waits_for_the_games_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    # save_game returns at once (the bridge saves in the background): the session stays up until the folder is there
    monkeypatch.setattr(acc, "SAVE_POLL_S", 0)
    looks = iter([None, None, "Claude-223126211112__acc-1"])
    s = InGame()
    rows = {r.name: r for r in run(acc.tool_rows(s, "acc-1", lambda: next(looks)))}  # pyright: ignore[reportArgumentType]
    row = rows["save_load"]
    assert (row.status, row.call, row.excerpt) == (acc.PASS, "save_game(label='acc-1')",
                                                   "on disk as Claude-223126211112__acc-1")  # fmt: skip
    assert s.calls[s.calls.index("save_game") :] == ["save_game", "get_status", "get_status"]


def test_a_save_load_timeout_says_what_it_waited_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # QA Q1-25 (2026-12-04): "FAIL save_load 300.0s / no answer in 300 s" said neither which half hung nor what the
    # game showed
    monkeypatch.setattr(acc, "SAVE_POLL_S", 0)
    monkeypatch.setattr(acc, "SAVE_LOAD_TIMEOUT_S", 0.05)
    rows = {r.name: r for r in run(acc.tool_rows(InGame(), "acc-1", lambda: None))}  # pyright: ignore[reportArgumentType]
    row = rows["save_load"]
    assert row.status == acc.FAIL
    assert "save_game answered (save_game: ok) but no save 'acc-1' appeared in the save folder" in row.excerpt
    assert "last get_status: get_status: ok" in row.excerpt

    class SaveHangs(InGame):
        async def call_tool(self, tool: str, args: dict[str, Any]) -> Any:
            if tool == "save_game":
                await asyncio.Event().wait()
            return await super().call_tool(tool, args)

    rows = {r.name: r for r in run(acc.tool_rows(SaveHangs(), "acc-1", lambda: None))}  # pyright: ignore[reportArgumentType]
    assert rows["save_load"].excerpt.endswith("save_game(label='acc-1') never answered")


def test_the_games_folder_names_the_save_owner(tmp_path: Path) -> None:
    # live 2026-12-03 23:21: the start save's folder said Tav, the game filed the new save under Claude
    saves = tmp_path / "saves"
    for name in ("Tav-1522126493__SCN-fight_act1_grove_gate", "Claude-223126211112__acc-1", "notes__acc-1"):
        (saves / name).mkdir(parents=True)
    (saves / "Claude-1__acc-1.txt").write_text("not a folder")
    assert acc.saved_folder(saves, "acc-1") == "Claude-223126211112__acc-1"
    assert acc.saved_folder(saves, "acc-2") is None


def test_the_load_half_runs_as_the_saves_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    async def load_calls(env: dict[str, str], cwd: Path, label: str) -> tuple[bool, str, list[str]]:
        seen.append(env.get("BG3AI_SAVE_OWNER"))
        return True, f"load_game(save={label!r}); get_status()", ["LOADED", "gold 100"]

    monkeypatch.setattr(acc, "load_calls", load_calls)

    def half(owner: str | None) -> acc.Row:
        row = acc.Row("save_load", acc.PASS, "save_game(label='acc-1')", "on disk as Claude-2__acc-1", 3.0)
        return acc.load_half(row, "Claude-2__acc-1", owner, lambda who: {"BG3AI_SAVE_OWNER": who}, Path("."),
                             "acc-1")  # fmt: skip

    row = half(None)
    assert seen == ["Claude"] and row.status == acc.PASS and row.excerpt == "gold 100"
    assert row.call == "save_game(label='acc-1'); load_game(save='acc-1'); get_status() [owner Claude]"
    half("Tav")  # --owner wins
    assert seen[-1] == "Tav"


class Ctl:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def launch_and_load(self, save: game.Save) -> game.Save:
        self.calls.append(f"launch_and_load {save.folder} {save.owner}")
        return save

    def menu_load(self, folder: str) -> None:
        self.calls.append(f"menu_load {folder}")

    def wait_for(self, what: str, pred: Any, timeout: float, interval: float = 2.0) -> bool:
        return pred()

    def wait_running(self) -> bool:
        self.calls.append("wait_running")
        return True


def test_launch_row_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(game, "game_state", lambda timeout=0.0: "Running")

    def mod_up(context: str) -> set[str]:
        return {"ui.state", "ui.menu"}

    monkeypatch.setattr(game, "available_ops", mod_up)
    save = "Tav-1522126493__SCN-fight_act1_grove_gate"

    def row(up: bool, launch: bool, folder: str | None) -> tuple[acc.Row, list[str]]:
        ctl = Ctl()
        return acc.game_row(ctl, up, launch, folder), ctl.calls  # pyright: ignore[reportArgumentType]

    r, _ = row(True, True, save)
    assert r.status == acc.FAIL and "already up" in r.excerpt
    r, _ = row(False, False, None)
    assert r.status == acc.FAIL and "--launch" in r.excerpt
    r, calls = row(True, False, None)
    assert r.status == acc.SKIP and calls == []
    r, calls = row(False, True, save)
    assert r.status == acc.PASS and calls == [f"launch_and_load {save} Tav"]
    r, calls = row(True, False, save)
    assert r.status == acc.PASS and calls == [f"menu_load {save}", "wait_running"]


def test_a_load_without_launch_waits_for_the_mod_before_loading(monkeypatch: pytest.MonkeyPatch) -> None:
    # QA round 2 Q1r2-04: 6 s after winlaunch started the game the load's first eval was refused
    # (EVAL_ENGINE_NOT_READY): FAIL launch, 7 SKIP; 60 s later the same command passed
    monkeypatch.setattr(game, "game_state", lambda timeout=0.0: "Running")
    save = "Tav-1522126493__SCN-fight_act1_grove_gate"
    seq: list[set[str]] = [set(), set(), {"ui.state", "ui.menu"}]
    answers = iter(seq)

    def ops(context: str) -> set[str]:
        return next(answers)

    def none_yet(context: str) -> set[str]:
        return set()

    monkeypatch.setattr(game, "available_ops", ops)
    polled: list[str] = []

    class Waits(Ctl):
        def wait_for(self, what: str, pred: Any, timeout: float, interval: float = 2.0) -> bool:
            polled.append(what)
            return any(pred() for _ in range(3)) if "ui.menu" in what else pred()

    ctl = Waits()
    r = acc.game_row(ctl, True, False, save)  # pyright: ignore[reportArgumentType]
    assert r.status == acc.PASS and ctl.calls == [f"menu_load {save}", "wait_running"]
    assert polled[0].startswith("the game to finish starting")
    monkeypatch.setattr(game, "available_ops", none_yet)
    ctl = Waits()
    r = acc.game_row(ctl, True, False, save)  # pyright: ignore[reportArgumentType]
    assert r.status == acc.FAIL and "still starting" in r.excerpt and ctl.calls == []  # never loaded


def test_main_writes_the_summary_and_fails_on_a_failed_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    model = GameModel(clock=FakeClock())
    with FakeMod(model) as fake:
        monkeypatch.setattr(game, "port_open", lambda: True)  # the fake mod is "the game that is up"
        for k, v in {"BG3LE_DEBUG_PORT": str(fake.port), "BG3AI_RUNTIME": str(tmp_path / "runtime"),
                     "BG3AI_PLAY_DIR": str(tmp_path / "play"), "BG3AI_SAVE_DIR": str(tmp_path / "saves"),
                     "BG3AI_PROFILE_DIR": str(tmp_path / "profile"), "BG3AI_JOB_PUSH": "0"}.items():  # fmt: skip
            monkeypatch.setenv(k, v)
        code = acc.main(["--no-record", "--out", str(tmp_path / "out")])

    data = json.loads((tmp_path / "out" / "summary.json").read_text())
    got = [(r["name"], r["status"]) for r in data["rows"]]
    assert got == [("launch", "SKIP"), ("attach", "PASS"), ("read_state", "PASS"), ("move", "FAIL"),
                   ("dialogue", "SKIP"), ("combat", "SKIP"), ("save_load", "FAIL"), ("recorder", "SKIP"),
                   ("stop", "SKIP")]  # fmt: skip
    assert data["counts"] == {"PASS": 2, "FAIL": 2, "SKIP": 5}
    assert code == 1
    out = capsys.readouterr().out
    assert "FAIL move" in out and out.rstrip().endswith(f"summary {tmp_path / 'out' / 'summary.json'}")


def test_a_result_the_console_encoding_lacks_is_printed_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    # Live 2026-12-03 23:16 (Windows, acceptance.cmd > acceptance.log): stdout was cp1252 and a save_load excerpt
    # with "⚠" raised UnicodeEncodeError in show(): the run died before the recorder and stop rows and summary.json.
    # QA Q7-14: and a log redirected from cmd held the region's dash in cp1252 ("Blighted Village � Wilderness" in
    # a UTF-8 reader): the output is UTF-8
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    acc.safe_stdio()
    excerpt = "\u26a0 the save didn't show up in Blighted Village \u2013 Wilderness"
    acc.show(acc.Row("save_load", acc.FAIL, "save_game()", excerpt))
    sys.stdout.flush()
    assert b"FAIL save_load" in raw.getvalue() and excerpt.encode() in raw.getvalue()


def test_the_recorder_row_shows_which_capture_the_recorder_chose(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    # win, tudorpc 2026-12-16 (Task 6): acceptance --launch printed "1 segment(s) [2189705] B, ffmpeg exit 0" and no
    # capture line: run_recording got no warn, so "recorder: gfxcapture capture of the game (...)" went nowhere.
    chose = "recorder: gfxcapture capture of the game (no monitor attached: DXGI duplication gets no frames)"

    class Rec:
        def __init__(self, rdir: Path, warn: Any) -> None:
            self.rdir, self.warn, self.rec = rdir, warn, SimpleNamespace(run=None)

        def start(self) -> None:
            self.warn(chose)
            self.rdir.mkdir(parents=True)
            (self.rdir / "seg0.mkv").write_bytes(b"x" * 10)
            (self.rdir / "index.json").write_text(json.dumps({"segments": [{"file": "seg0.mkv"}]}))

        def check(self) -> None: ...

        def stop(self) -> None: ...

    def run_recording(rdir: Path, env: Any, runtime: Path, encoder: str, **kw: Any) -> Rec:
        return Rec(rdir, kw.get("warn", print))

    def encoder(_env: Any) -> str:
        return "libx264"

    monkeypatch.setattr(acc.recorder, "run_recording", run_recording)
    monkeypatch.setattr(acc.recorder, "bench_encoder", encoder)
    row = acc.recorder_row(tmp_path, tmp_path / "runtime", {}, 0)
    assert row.status == acc.PASS and row.excerpt == f"1 segment(s) [10] B, ffmpeg exit None; {chose}"
