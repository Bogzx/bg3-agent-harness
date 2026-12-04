"""The runner process against bg3se's one debugger client slot: its checks (game.io.lua_eval) get answers while the
bridge (another process) has a session open, and its movie skipper and checks share one connection. bg3le: lua_eval
opens a connection of its own per call, as before."""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from bg3ai import game as bgame
from bg3ai import skipper
from bg3ai.game import BG3SE_HOLD_S, BG3SE_IDLE_S, Game
from bg3harness.game import io as gio

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "bridge" / "tests"))
FakeBg3le: Any = importlib.import_module("fake_bg3le").FakeBg3le  # the bridge's fake debug server (bridge/tests)


def _status(_args: object, _ctx: object) -> dict[str, list[str]]:
    return {"party": []}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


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
        """The MCP server's Game (its own process in a real run), connected, on a clock the test steps."""
        g = Game(port=fake.port)
        g.now = self.clock = Clock()
        self.addCleanup(g.close)
        g.rpc("state.status")
        return g

    def test_the_liveness_check_answers_while_a_bridge_session_is_idle(self):
        fake = self.fake(5)
        g = self.bridge(fake)
        self.clock.t += BG3SE_IDLE_S  # between the agent's tool calls
        g._reap_due(self.clock())  # the bridge's reaper step  # pyright: ignore[reportPrivateUsage]
        for _ in range(3):
            self.assertEqual(gio.game_state(8), "Running")

    def test_a_check_gets_the_slot_from_a_busy_bridge_at_its_hold_time(self):
        fake = self.fake(5)
        g = self.bridge(fake)
        self.clock.t += BG3SE_IDLE_S  # the bridge lets go once (else this first check waits out its own timeout)
        g._reap_due(self.clock())  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(gio.game_state(8), "Running")  # this process has seen bg3se
        g.rpc("state.status")
        start = self.clock.t
        while g.open_connections:  # e.g. a job's 0.1 s polls through a long end_turn: never idle
            self.clock.t += 0.1
            g.rpc("state.status")
        self.assertGreaterEqual(self.clock.t - start, BG3SE_HOLD_S)
        self.assertEqual(gio.game_state(8), "Running")
        self.assertEqual(gio.rpc("state.status"), {"party": []})  # pyright: ignore[reportUnknownMemberType]  # its own signature's bare dict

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
        self.assertIs(made[0], bgame.shared(fake.port))  # the skipper runs on the process's shared Game
        gio.game_state(8)  # learns bg3se on a connection of its own
        made[0].rpc("state.status")  # the skipper's poll: the shared Game has seen bg3se too
        for _ in range(3):
            self.assertEqual(gio.game_state(8), "Running")
            made[0].rpc("state.status")
        # Two protocol negotiations (ask 4, dropped, ask 5): lua_eval's first connection and the shared Game's
        # first. Every later check is on the shared Game, which asks 5 at once; a connection per check would
        # negotiate each time.
        self.assertEqual(fake.handshakes.count(4), 2)

    def test_a_closed_port_on_bg3se_raises_an_oserror_as_before(self):
        """REVIEW-idle should-fix 2: game_side's menu load catches OSError to fall back to --load."""
        fake = self.fake(5)
        gio.game_state(8)  # this process has seen bg3se on DEBUG_PORT
        fake.stop()  # the game is gone
        with self.assertRaises(OSError):
            gio.rpc("ui.menu", {"action": "load"}, context="client", timeout=30)  # pyright: ignore[reportUnknownMemberType]  # its own signature's bare dict

    def test_bg3le_checks_open_their_own_connection_each_time(self):
        fake = self.fake(4)
        for _ in range(3):
            self.assertEqual(gio.game_state(8), "Running")
        self.assertEqual(fake.handshakes, [4, 4, 4])
        self.assertNotIn(fake.port, getattr(gio, "_ONE_CLIENT_PORTS", set[int]()))
        self.assertEqual(getattr(bgame, "_SHARED", dict[int, Game]()), {})


if __name__ == "__main__":
    unittest.main()
