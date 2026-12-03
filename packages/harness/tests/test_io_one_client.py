"""The runner process against bg3se's one debugger client slot: its checks (game.io.lua_eval) get answers while the
bridge (another process) has a session open, and its movie skipper and checks share one connection. bg3le: lua_eval
opens a connection of its own per call, as before."""

from __future__ import annotations

import importlib
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from bg3ai import game as bgame
from bg3ai import skipper
from bg3ai.game import Game
from bg3harness.game import io as gio

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "bridge" / "tests"))
FakeBg3le: Any = importlib.import_module("fake_bg3le").FakeBg3le  # the bridge's fake debug server (bridge/tests)


def _status(_args: object, _ctx: object) -> dict[str, list[str]]:
    return {"party": []}


class RunnerChecks(unittest.TestCase):
    def fake(self, protocol: int) -> Any:
        f = FakeBg3le(server_tick_s=0.005, client_tick_s=0.005, protocol=protocol)
        f.op("state.status", _status)
        f.start()
        self.addCleanup(f.stop)
        for patch in (
            mock.patch.object(gio, "DEBUG_PORT", f.port),
            mock.patch.dict(getattr(bgame, "_SHARED", dict[int, Game]()), clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(getattr(gio, "_ONE_CLIENT_PORTS", set[int]()).discard, f.port)
        return f

    def bridge(self, fake: Any) -> Game:
        g = Game(port=fake.port)  # the MCP server's Game, in its own process in a real run
        self.addCleanup(g.close)
        g.rpc("state.status")
        return g

    def test_the_liveness_check_answers_while_a_bridge_session_is_open(self):
        fake = self.fake(5)
        self.bridge(fake)  # connected, idle between the agent's tool calls
        for _ in range(3):
            t0 = time.monotonic()
            self.assertEqual(gio.game_state(8), "Running")
            self.assertLess(time.monotonic() - t0, 3.0)

    def test_a_check_waits_for_a_busy_bridge_within_its_timeout(self):
        fake = self.fake(5)
        g = self.bridge(fake)
        gio.game_state(8)  # this process has seen bg3se
        stop = threading.Event()

        def busy():  # e.g. a job's 0.1 s polls through a long end_turn
            while not stop.is_set():
                g.rpc("state.status")
                time.sleep(0.05)

        t = threading.Thread(target=busy, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(stop.set)
        time.sleep(0.2)
        self.assertEqual(gio.game_state(8), "Running")
        self.assertEqual(gio.rpc("state.status"), {"party": []})  # pyright: ignore[reportUnknownMemberType]  # its own signature's bare dict / PathLike

    def test_the_runners_skipper_and_checks_share_one_connection(self):
        """Live 2026-12-03: the runner's skipper held the slot and its checks read 'port refused for 63 s'."""
        fake = self.fake(5)
        made: list[Game] = []

        def capture(game: Game, *_a: object, **_kw: object) -> mock.Mock:
            made.append(game)
            return mock.Mock()

        with mock.patch.object(skipper, "enabled", return_value=True), mock.patch.object(skipper, "MovieSkipper") as ms:
            ms.side_effect = capture
            skipper.start_background(fake.port, lock_path=None)  # pyright: ignore[reportUnknownMemberType]  # its own signature's bare dict / PathLike
        gio.game_state(8)  # learns bg3se on a connection of its own
        made[0].rpc("state.status")  # the skipper's poll: connected
        for _ in range(3):
            t0 = time.monotonic()
            self.assertEqual(gio.game_state(8), "Running")
            self.assertLess(time.monotonic() - t0, 0.5)  # on the skipper's connection: no wait for the slot
            made[0].rpc("state.status")
        self.assertEqual(fake.peak_conns, 1)

    def test_bg3le_checks_open_their_own_connection_each_time(self):
        fake = self.fake(4)
        for _ in range(3):
            self.assertEqual(gio.game_state(8), "Running")
        self.assertEqual(fake.handshakes, [4, 4, 4])
        self.assertNotIn(fake.port, getattr(gio, "_ONE_CLIENT_PORTS", set[int]()))
        self.assertEqual(getattr(bgame, "_SHARED", dict[int, Game]()), {})


if __name__ == "__main__":
    unittest.main()
