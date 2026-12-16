"""Offline tests: the movie skipper sends one shim ESCAPE per AutoSkip request, never without a movie,
and falls back to the ui.state poll for a mod without autoskip.status (no game needed).

Run: cd bridge && uv run python -m unittest discover -s tests
"""

from __future__ import annotations

import threading
import time
import unittest

from bg3ai.game import GameError, NotReady
from bg3ai.skipper import MovieSkipper


class FakeGame:
    def __init__(self):
        self.status: dict | Exception = {"on": True, "now": 0}
        self.screen = "world"
        self.calls: list[str] = []

    def rpc(self, op, args=None, context="server", timeout=12.0):
        self.calls.append(op)
        if op == "autoskip.status":
            if isinstance(self.status, Exception):
                raise self.status
            return self.status
        if op == "ui.state":
            return {"screen": self.screen}
        raise GameError(f"unknown op '{op}'")


class FakeInput:
    def __init__(self):
        self.keys: list[str] = []

    def key(self, k, sync=True):
        self.keys.append(k)


class SkipperTest(unittest.TestCase):
    def setUp(self):
        self.game = FakeGame()
        self.inp = FakeInput()
        self.logs: list[str] = []
        self.sk = MovieSkipper(self.game, lambda: self.inp, self.logs.append, fast_s=0.15, fallback_s=2.0)

    def test_idle_polls_fast_and_sends_nothing(self):
        self.assertEqual(self.sk.step(), 0.15)
        self.assertEqual(self.inp.keys, [])
        self.assertEqual(self.game.calls, ["autoskip.status"])

    def test_one_key_per_request(self):
        want = {"seq": 3, "key": "ESCAPE", "reason": "movie", "try": 2}
        self.game.status = {"on": True, "movie": {"age": 400, "tries": 2}, "want": want}
        for _ in range(5):
            self.sk.step()
        self.assertEqual(self.inp.keys, ["ESCAPE"])
        self.game.status = {"on": True, "movie": {"age": 1100, "tries": 3}, "want": dict(want, seq=4, **{"try": 3})}
        self.sk.step()
        self.assertEqual(self.inp.keys, ["ESCAPE", "ESCAPE"])
        self.assertIn("try 3", self.logs[-1])

    def test_stuck_dialogue_line_gets_one_shim_space_per_request(self):
        # S023: cinematic lines the page's skip command and the engine SPACE did not skip.
        want = {"seq": 5, "key": "SPACE", "reason": "line", "try": 3, "at": 1000, "line": 12}
        self.game.status = {"on": True, "now": 1100, "line": {"tries": 3, "age": 1500, "id": 12}, "want": want}
        for _ in range(3):
            self.sk.step()
        self.assertEqual(self.inp.keys, ["SPACE"])
        self.assertIn("line skipped (SPACE via shim, try 3)", self.logs[-1])

    def test_no_line_space_when_stale_or_the_line_is_gone(self):
        want = {"seq": 6, "key": "SPACE", "reason": "line", "try": 3, "at": 1000}
        self.game.status = {"on": True, "now": 1900, "line": {"tries": 3}, "want": want}  # stale request
        self.sk.step()
        self.game.status = {"on": True, "now": 1100, "want": dict(want, seq=7)}  # no line any more
        self.sk.step()
        self.assertEqual(self.inp.keys, [])

    def test_no_line_space_for_another_line_or_an_old_mod(self):
        # audit UI-7: the request names its line; a different line now (or no id: a mod without the live
        # re-check) gets no SPACE (it could land in an answer list or end a combat turn)
        want = {"seq": 8, "key": "SPACE", "reason": "line", "try": 3, "at": 1000, "line": 12}
        self.game.status = {"on": True, "now": 1100, "line": {"tries": 3, "id": 13}, "want": want}
        self.sk.step()
        old = {k: v for k, v in want.items() if k != "line"}
        self.game.status = {"on": True, "now": 1100, "line": {"tries": 3}, "want": dict(old, seq=9)}
        self.sk.step()
        self.assertEqual(self.inp.keys, [])

    def test_no_key_once_the_movie_is_gone(self):
        # A stale want without a movie in the same reply: a stray ESCAPE would open the game menu.
        self.game.status = {"on": True, "want": {"seq": 9, "key": "ESCAPE"}}
        self.sk.step()
        self.assertEqual(self.inp.keys, [])

    def test_not_ready_backs_off(self):
        self.game.status = NotReady("no mod")
        self.assertEqual(self.sk.step(), 1.0)
        self.assertEqual(self.sk.mode, "fast")

    def test_fallback_for_an_old_mod(self):
        self.game.status = GameError("unknown op 'autoskip.status' in client context")
        self.game.screen = "movie"
        self.sk.step()
        self.assertEqual(self.sk.mode, "fallback")
        self.assertEqual(self.inp.keys, [])  # one poll is not enough
        self.sk.step()
        self.assertEqual(self.inp.keys, ["ESCAPE"])
        self.assertIn("fallback", self.logs[-1])
        self.assertNotIn("autoskip.status", self.game.calls[-1:])

    def test_nothing_when_autoskip_is_off(self):
        """The run's autoskip = false (ui.config): a movie plays on, the old ui.state fallback doesn't press either."""
        self.game.status = {"on": False, "movie": {"age": 400}, "want": {"seq": 1, "key": "ESCAPE"}}
        self.game.screen = "movie"
        for _ in range(3):
            self.assertEqual(self.sk.step(), 1.0)
        self.assertEqual(self.sk.mode, "fast")
        self.assertEqual(self.inp.keys, [])
        self.assertNotIn("ui.state", self.game.calls)

    def test_fast_path_is_retried_later(self):
        self.game.status = GameError("unknown op 'autoskip.status' in client context")
        self.sk.step()
        self.game.status = {"on": True}
        self.sk.next_fast_probe = time.monotonic() - 1
        self.assertEqual(self.sk.step(), 0.15)
        self.assertEqual(self.sk.mode, "fast")

    def test_no_input_shim(self):
        sk = MovieSkipper(self.game, lambda: None, self.logs.append)
        self.game.status = {"on": True, "movie": {"age": 400}, "want": {"seq": 1, "key": "ESCAPE"}}
        sk.step()
        self.assertEqual(self.logs, [])

    def test_run_stops(self):
        polled = threading.Semaphore(0)
        rpc = self.game.rpc

        def counted(op, *args, **kw):
            try:
                return rpc(op, *args, **kw)
            finally:
                polled.release()

        self.game.rpc = counted  # type: ignore[method-assign]
        stop = threading.Event()
        self.addCleanup(stop.set)  # also when an assert fails first
        t = threading.Thread(target=self.sk.run, args=(stop,), daemon=True)
        t.start()
        # it keeps polling: a second poll, however slow the runner (review-179: 2 polls in a 0.4 s sleep)
        self.assertTrue(polled.acquire(timeout=10) and polled.acquire(timeout=10))
        stop.set()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertGreaterEqual(self.game.calls.count("autoskip.status"), 2)


    def test_load_movie_requests(self):
        # The New Game intro during StartLoading: the mod asks every 2 s; each new seq gets one key.
        for seq in (1, 2, 3):
            self.game.status = {"on": True, "movie": {"age": 2000 * seq, "tries": seq + 1, "kind": "load"},
                                "want": {"seq": seq, "key": "ESCAPE", "reason": "load_movie", "try": seq + 1}}
            self.sk.step()
            self.sk.step()
        self.assertEqual(self.inp.keys, ["ESCAPE"] * 3)

    def test_one_skipper_per_game(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            lock = os.path.join(d, "skipper.lock")
            a = MovieSkipper(FakeGame(), lambda: self.inp, lock_path=lock)
            b_game = FakeGame()
            b = MovieSkipper(b_game, lambda: self.inp, lock_path=lock, lock_retry_s=0.05)
            self.assertTrue(a.acquire())
            tried: list[bool] = []
            cv = threading.Condition()
            b_acquire, rpc = b.acquire, b_game.rpc

            def acquire():
                got = b_acquire()
                with cv:
                    tried.append(got)
                    cv.notify_all()
                return got

            def b_rpc(op, *args, **kw):
                try:
                    return rpc(op, *args, **kw)
                finally:
                    with cv:
                        cv.notify_all()

            b.acquire, b_game.rpc = acquire, b_rpc  # type: ignore[method-assign]
            stop = threading.Event()
            self.addCleanup(stop.set)  # also when an assert fails first
            t = threading.Thread(target=b.run, args=(stop,), daemon=True)
            t.start()
            with cv:  # b tried the lock and lost it to a (review-179: a 0.3 s sleep stood in for this)
                self.assertTrue(cv.wait_for(lambda: tried, 10))
            self.assertEqual(tried[0], False)
            self.assertEqual(b_game.calls, [])  # idles while a holds the lock
            a.release()
            with cv:  # b takes the lock and polls, however slow the runner (was: a 0.4 s sleep)
                self.assertTrue(cv.wait_for(lambda: "autoskip.status" in b_game.calls, 10))
            stop.set()
            t.join(10)
            self.assertFalse(t.is_alive())
            self.assertTrue(a.acquire())  # b released it on stop
            a.release()

    def test_start_background_can_be_disabled(self):
        import os
        from unittest import mock
        from bg3ai.skipper import start_background
        with mock.patch.dict(os.environ, {"BG3AI_MOVIE_SKIP": "0"}):
            self.assertIsNone(start_background())
        with mock.patch.dict(os.environ, {"BG3AI_AUTOSKIP": "0"}):
            self.assertIsNone(start_background())

    def test_enabled_by_default_off_only_when_set(self):
        from bg3ai.skipper import enabled
        self.assertTrue(enabled({}))
        for on in ("1", "true", "yes", ""):
            self.assertTrue(enabled({"BG3AI_AUTOSKIP": on}), on)
        for off in ("0", "false", " Off ", "no"):
            self.assertFalse(enabled({"BG3AI_AUTOSKIP": off}), off)
        self.assertFalse(enabled({"BG3AI_MOVIE_SKIP": "0"}))

if __name__ == "__main__":
    unittest.main()
