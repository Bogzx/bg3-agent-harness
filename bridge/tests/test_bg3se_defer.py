"""bg3se's Noesis rule for the bridge's synchronous client ops (REVIEW-mod S2/S3): on protocol 5 a client-context BG3AI
op (Game.rpc, Game.multi) runs inside the mod's Ext.UI.Defer through rpc_defer/rpc_take, so its UI reads and presses
happen at the UI's update and a press answers with its real result. Server ops and bg3le (protocol 4) send the same
eval as before."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg3ai import game as game_mod
from bg3ai.game import Game, GameError, NotReady
from bg3ai.luadebug import LuaDebugClient
from fake_bg3le import FakeBg3le


class DeferredClientOps(unittest.TestCase):
    def setUp(self):
        self.codes: list[tuple[str, str]] = []
        real = LuaDebugClient.evaluate

        def evaluate(client, code, context="client", timeout=15.0, statement=None):
            self.codes.append((context, code))
            return real(client, code, context=context, timeout=timeout, statement=statement)

        patch = mock.patch.object(LuaDebugClient, "evaluate", evaluate)
        patch.start()
        self.addCleanup(patch.stop)

    def game(self, protocol: int) -> tuple[FakeBg3le, Game]:
        f = FakeBg3le(server_tick_s=0.005, client_tick_s=0.005, protocol=protocol)
        f.op("ui.press_ok", lambda a, c: {"pressed": a["name"]})
        f.op("ui.state", lambda a, c: {"screen": "game"})

        def refuse(_a, _c):
            raise RuntimeError("command cannot execute now")

        f.op("ui.refused", refuse)
        f.start()
        self.addCleanup(f.stop)
        g = Game(port=f.port)
        self.addCleanup(g.close)
        return f, g

    def test_bg3se_client_ops_run_inside_defer(self):
        f, g = self.game(5)
        self.assertEqual(g.rpc("ui.press_ok", {"name": "Yes"}, context="client"), {"pressed": "Yes"})
        self.assertEqual(g.multi([("ui.state", {}), ("ui.press_ok", {"name": "No"})], context="client"),
                         [{"screen": "game"}, {"pressed": "No"}])  # fmt: skip
        ops = [o for o in f.client_ops if o[0] != "events.since"]  # the event cursor's first sync: deferred too
        self.assertEqual(ops, [("ui.press_ok", True), ("ui.state", True), ("ui.press_ok", True)])
        client = [code for ctx, code in self.codes if ctx == "client"]
        self.assertTrue(client[0].startswith("return Mods.BG3AI.BG3AI.rpc_defer(function() return Mods.BG3AI"))
        self.assertTrue(any(c.startswith("return Mods.BG3AI.BG3AI.rpc_defer(function() local R=") for c in client))

    def test_a_refused_press_is_the_answer_not_a_queued_ok(self):
        _f, g = self.game(5)
        with self.assertRaisesRegex(GameError, "command cannot execute now"):
            g.rpc("ui.refused", context="client")

    def test_server_ops_and_bg3le_send_the_eval_as_before(self):
        f, g = self.game(5)
        g.rpc("ui.state", context="server")
        self.assertFalse(any("rpc_defer" in code for ctx, code in self.codes if ctx == "server"))
        f, g = self.game(4)
        self.codes.clear()
        self.assertEqual(g.rpc("ui.press_ok", {"name": "Yes"}, context="client"), {"pressed": "Yes"})
        self.assertEqual(f.client_ops[-1], ("ui.press_ok", False))
        self.assertFalse(any(o[1] for o in f.client_ops))
        self.assertEqual(self.codes[-1], ("client", game_mod._long_bracket(g.envelope("ui.press_ok", {"name": "Yes"}))))

    def test_a_ui_that_never_updates_is_not_ready_and_the_op_is_dropped(self):
        f, g = self.game(5)
        g.rpc("ui.state", context="client")  # synced and connected while the UI still updates
        f.defer_wait_ticks = 10**9  # then it doesn't (a load, a minimized window)
        with self.assertRaisesRegex(NotReady, "didn't run the call within 0.3 s"):
            g.rpc("ui.press_ok", {"name": "Yes"}, context="client", timeout=0.3)
        self.assertTrue(any("rpc_drop(" in code for _ctx, code in self.codes))
        self.assertEqual(f._tickets, {})  # dropped: it can't press later
        self.assertNotIn(("ui.press_ok", True), f.client_ops)


if __name__ == "__main__":
    unittest.main()
