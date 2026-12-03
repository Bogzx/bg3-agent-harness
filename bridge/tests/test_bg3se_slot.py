"""bg3se's one debugger client slot (protocol 5): a Game keeps its connection while evals come back to back, closes it
once idle (BG3SE_IDLE_S) or when released after BG3SE_HOLD_S open, so another process waiting for the slot gets it.
bg3le (protocol 4) keeps its idle pool as before."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg3ai.game import Game
from bg3ai.luadebug import LuaDebugClient
from fake_bg3le import FakeBg3le


def _fake(protocol: int) -> FakeBg3le:
    f = FakeBg3le(server_tick_s=0.005, client_tick_s=0.005, protocol=protocol)
    f.op("state.status", lambda a, c: {"party": []})
    return f.start()


def _until(cond, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class Bg3seSlot(unittest.TestCase):
    def setUp(self):
        self.fake = _fake(5)
        self.addCleanup(self.fake.stop)

    def game(self, **kw) -> Game:
        g = Game(port=self.fake.port, **kw)
        self.addCleanup(g.close)
        return g

    def test_a_burst_uses_one_connection(self):
        g = self.game()
        for _ in range(20):
            self.assertEqual(g.rpc("state.status"), {"party": []})
        # the first connect asks bg3le's 4, is dropped and comes back with 5; then the burst stays on that one
        self.assertEqual(self.fake.handshakes, [4, 5])
        self.assertEqual(g.open_connections, 1)

    def test_an_idle_connection_is_closed(self):
        g = self.game()
        g.rpc("state.status")
        self.assertEqual(g.open_connections, 1)
        self.assertTrue(_until(lambda: g.open_connections == 0, 2.5))  # BG3SE_IDLE_S 0.3
        self.assertEqual(g.rpc("state.status"), {"party": []})  # and opened again by the next eval
        self.assertEqual(self.fake.handshakes, [4, 5, 5])

    def test_another_process_gets_the_slot_while_a_session_is_idle(self):
        g = self.game()
        g.rpc("state.status")  # the bridge's session: connected, then waiting for the agent's next call
        t0 = time.monotonic()
        with LuaDebugClient("127.0.0.1", self.fake.port, protocol_version=5, connect_timeout=5.0) as other:
            self.assertEqual(other.evaluate("return tostring(Ext.Utils.GetGameState())"), "Running")
        self.assertLess(time.monotonic() - t0, 1.5)  # BG3SE_IDLE_S 0.3, not the 5 s connect timeout

    def test_steady_use_hands_the_slot_over_within_the_hold_time(self):
        """A reader polling faster than the idle time (the movie skipper, a job's polls) doesn't keep it."""
        g = self.game()
        g.rpc("state.status")
        stop = threading.Event()

        def poll():
            while not stop.is_set():
                g.rpc("state.status")
                time.sleep(0.05)

        t = threading.Thread(target=poll, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(stop.set)
        time.sleep(0.2)
        t0 = time.monotonic()
        with LuaDebugClient("127.0.0.1", self.fake.port, protocol_version=5, connect_timeout=5.0) as other:
            self.assertEqual(other.evaluate("return tostring(Ext.Utils.GetGameState())"), "Running")
        self.assertLess(time.monotonic() - t0, 2.5)  # BG3SE_HOLD_S 1.0
        self.assertEqual(self.fake.peak_conns, 1)


class Bg3leUnchanged(unittest.TestCase):
    def test_the_pool_stays_open_when_idle(self):
        fake = _fake(4)
        self.addCleanup(fake.stop)
        g = Game(port=fake.port)
        self.addCleanup(g.close)
        g.parallel(*[lambda: g.rpc("state.status") for _ in range(6)])
        opened = g.open_connections
        self.assertGreater(opened, 1)
        time.sleep(0.8)  # past BG3SE_IDLE_S
        self.assertEqual(g.open_connections, opened)
        self.assertIsNone(getattr(g, "_reaper", None))  # no idle timer on bg3le


if __name__ == "__main__":
    unittest.main()
