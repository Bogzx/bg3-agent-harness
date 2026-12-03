"""Background readers share the tools' connection when the pool is one connection (bg3se serves one client).

Live on Windows 2026-12-03: the activity sampler, the movie skipper and the do_actions watch each opened their own
LuaDebug connection; bg3se answers one client, so the second waited in connect ("no connect response").

  uv run --project bridge python -m unittest bridge/tests/test_own_connection.py -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg3ai import settings
from bg3ai.game import BG3SE_POOL, POOL_MAX, Game
from bg3ai.tools import core, queueing
from fake_bg3le import FakeBg3le


def _picked(conn) -> Game:
    """The Game a reader picked (core._Reader picks at its first call)."""
    assert isinstance(conn, core._Reader)
    return conn._picked()


class OwnConnection(unittest.TestCase):
    def setUp(self) -> None:
        saved = core.game, queueing._watch_game, core.SETTINGS
        self.addCleanup(
            lambda: (
                setattr(core, "game", saved[0]),
                setattr(queueing, "_watch_game", saved[1]),
                setattr(core, "SETTINGS", saved[2]),
            )
        )
        queueing._watch_game = None
        core.SETTINGS = settings.from_env({}, home=Path("/h"))  # $BG3AI_RPC_CONNS / $BG3AI_JOB_PUSH unset

    def test_one_connection_pool_is_shared(self):
        core.game = Game(port=1, pool_max=1)
        self.assertIs(core.own_connection(), core.game)
        self.assertIs(_picked(queueing._watch_conn()), core.game)

    def test_bigger_pool_gets_its_own(self):
        core.game = Game(port=1, pool_max=4)
        own = core.own_connection()
        self.assertIsNot(own, core.game)
        self.assertEqual((own.port, own.pool_cap), (1, 4))
        watch = _picked(queueing._watch_conn())
        self.assertIsNot(watch, core.game)
        self.assertIsNotNone(watch.metrics)  # its evals count in the tools' rt_n / watch_n

    def _fake(self, protocol: int) -> FakeBg3le:
        fake = FakeBg3le(server_tick_s=0.005, client_tick_s=0.005, protocol=protocol)
        fake.op("state.status", lambda a, c: {"party": []}, cost_s=0.0)
        fake.start()
        self.addCleanup(fake.stop)
        return fake

    def test_on_bg3se_readers_share_the_tools_game_before_any_tool_call(self):
        # The server starts the sampler before the tools' Game has met the game (pool_cap is still the default 4):
        # on bg3se a reader with its own connection would hold the one client slot (DECISIONS W27).
        fake = self._fake(5)
        core.game = Game(port=fake.port)
        self.addCleanup(core.game.close)
        self.assertIs(core.own_connection(), core.game)
        self.assertEqual(core.game.pool_cap, BG3SE_POOL)
        self.assertEqual(queueing._watch_conn().try_rpc("state.status"), {"party": []})
        self.assertIs(_picked(queueing._watch_conn()), core.game)

    def test_on_bg3le_readers_get_their_own_game(self):
        fake = self._fake(4)
        core.game = Game(port=fake.port)
        self.addCleanup(core.game.close)
        own = core.own_connection()
        self.addCleanup(own.close)
        self.assertIsNot(own, core.game)
        self.assertEqual((own.pool_cap, core.game.pool_cap), (POOL_MAX, POOL_MAX))

    def test_a_reader_started_before_the_game_answers_picks_its_connection_at_first_use(self):
        fake = self._fake(5)
        core.game = Game(port=fake.port)
        self.addCleanup(core.game.close)
        reader = core.reader_connection()
        self.assertEqual(fake.handshakes, [])  # nothing connects at the server's start
        self.assertEqual(reader.rpc("state.status"), {"party": []})
        self.assertEqual(core.game.pool_cap, BG3SE_POOL)
        self.assertEqual(core.game.open_connections, 1)  # the reader used the tools' one connection


if __name__ == "__main__":
    unittest.main()
