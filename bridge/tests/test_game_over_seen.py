"""A tool's read of the game's Game Over screen goes into that call's runtime/actions.jsonl record (`game_over_at`),
which the runner reads: the agent can answer the Game Over box before the runner's next facts poll sees it."""

from __future__ import annotations

import json

from bg3ai.game import Game
from bg3ai.tools import core

OVER = {"screen": "game_over", "popup": {"title": "Game Over", "buttons": ["Main Menu", "Load Game"]}}


def test_a_ui_read_of_the_game_over_screen_goes_into_that_calls_actions_record(tmp_path, monkeypatch):
    # night-luna act3_gold_max r002: wait_for stopped on the Game Over box at 21:29:54 and the agent's confirm clicked
    # Main Menu at 21:29:58, between two facts polls: the run had no game_over fact and was resumed at the menu
    g = Game()
    monkeypatch.setattr(core, "game", g)
    monkeypatch.setattr(core, "RUNTIME", tmp_path)
    g._view("ui.state", {"screen": "game"})
    core._log("get_status", {}, "ok", 5)
    g._view("ui.state", OVER)
    core._log("wait_for", {"what": "my_turn"}, "waiting stopped: game_over on screen", 5)
    core._log("confirm", {"answer": "yes"}, "clicked Main Menu", 5)
    recs = [json.loads(x) for x in (tmp_path / "actions.jsonl").read_text().splitlines()]
    assert [r["tool"] for r in recs] == ["get_status", "wait_for", "confirm"]
    assert ["game_over_at" in r for r in recs] == [False, True, False]
    assert recs[0]["t"] <= recs[1]["game_over_at"] <= recs[1]["t"]


def test_another_screen_or_a_failed_read_is_not_a_game_over():
    g = Game()
    for reply in ({"screen": "game"}, {"screen": "popup", "popup": {"title": "Game Over?"}}, None, "nil"):
        g._view("ui.state", reply)
    g._view("state.status", OVER)  # not a ui read
    assert g.game_over_at is None
