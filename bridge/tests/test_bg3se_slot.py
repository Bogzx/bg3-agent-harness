"""bg3se's one debugger client slot (protocol 5): a Game keeps its connection while evals come back to back, closes it
once idle (BG3SE_IDLE_S) or when released after BG3SE_HOLD_S open, so another process waiting for the slot gets it.
bg3le (protocol 4) keeps its idle pool as before. The pool's clock is a fake one (Game.now) stepped by the tests;
_reap_due is the reaper thread's step, called directly."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg3ai import game as game_mod
from bg3ai.game import BG3SE_HOLD_S, BG3SE_IDLE_S, Game
from bg3ai.luadebug import LuaDebugClient
from fake_bg3le import FakeBg3le


def _fake(protocol: int) -> FakeBg3le:
    f = FakeBg3le(server_tick_s=0.005, client_tick_s=0.005, protocol=protocol)
    f.op("state.status", lambda a, c: {"party": []})
    return f.start()


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _other_process_answer(port: int) -> str:
    """Another process's eval (the runner's check): it gets bg3se's slot only when no Game holds a connection."""
    with LuaDebugClient("127.0.0.1", port, protocol_version=5, connect_timeout=5.0) as other:
        return other.evaluate("return tostring(Ext.Utils.GetGameState())")


class Bg3seSlot(unittest.TestCase):
    def setUp(self):
        self.fake = _fake(5)
        self.addCleanup(self.fake.stop)
        self.clock = Clock()

    def game(self) -> Game:
        g = Game(port=self.fake.port)
        g.now = self.clock
        self.addCleanup(g.close)
        return g

    def test_a_burst_uses_one_connection(self):
        g = self.game()
        for _ in range(20):
            self.assertEqual(g.rpc("state.status"), {"party": []})
        # the first connect asks bg3le's 4, is dropped and comes back with 5; then the burst stays on that one
        self.assertEqual(self.fake.handshakes, [4, 5])
        self.assertEqual(g.open_connections, 1)

    def test_an_idle_connection_is_closed_and_the_slot_is_free(self):
        g = self.game()
        g.rpc("state.status")
        self.clock.t += BG3SE_IDLE_S - 0.01
        self.assertEqual(g._reap_due(self.clock()), self.clock.t + 0.01)  # not yet: look again then
        self.assertEqual(g.open_connections, 1)
        self.clock.t += 0.02
        self.assertIsNone(g._reap_due(self.clock()))
        self.assertEqual(g.open_connections, 0)
        self.assertEqual(_other_process_answer(self.fake.port), "Running")
        self.assertEqual(g.rpc("state.status"), {"party": []})  # and opened again by the next eval, asking 5
        self.assertEqual(self.fake.handshakes, [4, 5, 5, 5])

    def test_steady_use_hands_the_slot_over_at_the_hold_time(self):
        """A reader polling faster than the idle time (the movie skipper, a job's polls) doesn't keep it."""
        g = self.game()
        g.rpc("state.status")
        for _ in range(int(BG3SE_HOLD_S / 0.1) - 1):  # 0.1 s apart: never idle
            self.clock.t += 0.1
            g.rpc("state.status")
            self.assertEqual(g.open_connections, 1)
        self.clock.t += 0.1 + 0.01  # this eval ends past the hold time: closed when released
        g.rpc("state.status")
        self.assertEqual(g.open_connections, 0)
        self.assertEqual(_other_process_answer(self.fake.port), "Running")
        self.assertEqual(self.fake.handshakes, [4, 5, 5])


class EvalRaw(unittest.TestCase):
    """Game.eval_raw (the runner's checks on bg3se): a connect that gets no handshake because another client has the
    slot is tried again until the check's timeout."""

    def setUp(self):
        self.fake = _fake(5)
        self.addCleanup(self.fake.stop)
        self.holder = LuaDebugClient("127.0.0.1", self.fake.port, protocol_version=5)  # the bridge, mid-burst
        self.holder.connect()
        self.addCleanup(self.holder.close)
        self.g = Game(port=self.fake.port)
        self.g.now = self.clock = Clock()
        self.g.connect_timeout = 0.2
        self.addCleanup(self.g.close)
        self.attempts = 0

    def hook(self, release_after: int | None) -> None:
        orig = self.g._new_client

        def counted():
            self.attempts += 1
            try:
                return orig()
            except OSError:
                self.clock.t += self.g.connect_timeout  # the wait that attempt took, on the pool's clock
                if self.attempts == release_after:
                    self.holder.close()  # the bridge's burst ends
                raise

        self.g._new_client = counted

    def test_a_busy_slot_is_waited_for(self):
        self.hook(release_after=1)
        self.assertEqual(self.g.eval_raw("return tostring(Ext.Utils.GetGameState())", timeout=8), "Running")
        self.assertEqual(self.attempts, 2)

    def test_the_wait_ends_at_the_timeout(self):
        self.hook(release_after=None)
        with self.assertRaises(TimeoutError):  # an OSError, as a connection of its own raised
            self.g.eval_raw("return 1", timeout=0.5)
        self.assertEqual(self.attempts, 3)  # at 0, 0.2 and 0.4 s; at 0.6 the 0.5 s are over

    def test_a_refused_connect_is_not_retried(self):
        port = self.fake.port
        self.fake.stop()
        self.holder.close()
        g = Game(port=port)
        self.addCleanup(g.close)
        attempts = []
        orig = g._new_client
        g._new_client = lambda: attempts.append(1) or orig()
        with self.assertRaises(ConnectionRefusedError):
            g.eval_raw("return 1", timeout=8)
        self.assertEqual(len(attempts), 1)


class ProcessShared(unittest.TestCase):
    """game.shared: the runner's skipper and checks (REVIEW-idle blocker: a 150 ms skipper on a kept connection made
    each agent tool call wait ~1 s for the slot)."""

    def test_on_bg3se_it_keeps_no_connection_between_evals(self):
        fake = _fake(5)
        self.addCleanup(fake.stop)
        with mock.patch.dict(game_mod._SHARED, clear=True):
            runner = game_mod.shared(fake.port)
            self.addCleanup(runner.close)
            bridge = Game(port=fake.port)
            self.addCleanup(bridge.close)
            for _ in range(3):
                runner.rpc("state.status")  # the skipper's poll
                self.assertEqual(runner.open_connections, 0)  # the slot is free as soon as the poll returns
                bridge.rpc("state.status")  # so a tool call's eval gets it at once
                bridge.close()
            # each Game's first connect asks 4 and is dropped; every later one asks 5 at once
            self.assertEqual(fake.handshakes.count(4), 2)

    def test_on_bg3le_it_keeps_its_pool(self):
        fake = _fake(4)
        self.addCleanup(fake.stop)
        with mock.patch.dict(game_mod._SHARED, clear=True):
            runner = game_mod.shared(fake.port)
            self.addCleanup(runner.close)
            runner.rpc("state.status")
            runner.rpc("state.status")
            self.assertEqual((runner.open_connections, fake.handshakes), (1, [4]))


class Bg3leUnchanged(unittest.TestCase):
    def test_the_pool_stays_open_when_idle(self):
        fake = _fake(4)
        self.addCleanup(fake.stop)
        g = Game(port=fake.port)
        clock = Clock()
        g.now = clock
        self.addCleanup(g.close)
        g.parallel(*[lambda: g.rpc("state.status") for _ in range(6)])
        opened = g.open_connections
        self.assertGreater(opened, 1)
        clock.t += 3600
        g.rpc("state.status")
        self.assertEqual(g.open_connections, opened)  # no hold cap
        self.assertIsNone(g._reaper)  # and no idle timer


if __name__ == "__main__":
    unittest.main()
