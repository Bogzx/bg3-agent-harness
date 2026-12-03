"""A Game left to its defaults fits the game's LuaDebug server: bg3le (protocol 4) a pool of 4 and job push, bg3se
(protocol 5, one client at a time) one connection and polling. BG3AI_RPC_CONNS / BG3AI_JOB_PUSH still win."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg3ai import settings
from bg3ai.game import BG3SE_POOL, POOL_MAX, Game
from fake_bg3le import FakeBg3le


def _fake(protocol: int) -> FakeBg3le:
    f = FakeBg3le(server_tick_s=0.005, client_tick_s=0.005, protocol=protocol)
    f.op("state.status", lambda a, c: {"party": []}, cost_s=0.02)
    return f.start()


class ByProtocol(unittest.TestCase):
    def play(self, fake: FakeBg3le, **kw) -> Game:
        self.addCleanup(fake.stop)
        g = Game(port=fake.port, **kw)
        self.addCleanup(g.close)
        g.parallel(*[lambda: g.rpc("state.status") for _ in range(6)])
        return g

    def test_bg3se_gets_one_connection_and_polling(self):
        fake = _fake(5)
        g = self.play(fake)
        self.assertEqual((g.pool_max, g.pool_cap, g.job_push), (BG3SE_POOL, BG3SE_POOL, False))
        self.assertEqual(fake.peak_conns, 1)
        self.assertEqual(fake.handshakes[:2], [4, 5])  # asked bg3le's 4, was dropped, came back with 5
        self.assertEqual(set(fake.handshakes[2:]), {5})  # later connects ask 5 at once
        self.assertEqual(g.open_connections, 0)  # nothing kept idle: the one client slot is free between evals

    def test_on_bg3se_a_second_game_gets_answers_too(self):
        """The server's side Games (sampler, skipper, queue watcher) and other processes share bg3se's one slot."""
        fake = _fake(5)
        main = self.play(fake)
        side = Game(port=fake.port)
        self.addCleanup(side.close)
        for _ in range(3):
            self.assertEqual(side.rpc("state.status"), {"party": []})
            self.assertEqual(main.rpc("state.status"), {"party": []})
        self.assertEqual(fake.peak_conns, 1)

    def test_bg3le_keeps_the_pool_and_push(self):
        fake = _fake(4)
        g = self.play(fake)
        self.assertEqual((g.pool_max, g.pool_cap, g.job_push), (POOL_MAX, POOL_MAX, True))
        self.assertGreater(fake.peak_conns, 1)

    def test_the_env_values_win_over_the_protocol(self):
        s = settings.from_env({"BG3AI_RPC_CONNS": "3", "BG3AI_JOB_PUSH": "1"}, home=Path("/h"))
        g = self.play(_fake(5), pool_max=s.rpc_conns, job_push=s.job_push)
        self.assertEqual((g.pool_cap, g.job_push), (3, True))
        s = settings.from_env({"BG3AI_JOB_PUSH": "0"}, home=Path("/h"))
        g = self.play(_fake(4), pool_max=s.rpc_conns, job_push=s.job_push)
        self.assertEqual((g.pool_cap, g.job_push), (POOL_MAX, False))

    def test_unset_env_leaves_both_to_the_protocol(self):
        s = settings.from_env({}, home=Path("/h"))
        self.assertEqual((s.rpc_conns, s.job_push), (None, None))


if __name__ == "__main__":
    unittest.main()
