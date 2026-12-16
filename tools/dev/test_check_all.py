"""Offline tests for tools/dev/check_all.py with a fake game (no BG3 needed).

Run: uv run --project bridge python -m unittest tools/dev/test_check_all.py
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if sys.platform == "win32":
    raise unittest.SkipTest("check_all reads /proc and these tests lock with fcntl: a Linux dev tool")

import fcntl  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_all as C  # noqa: E402
from bg3ai.game import GameError, JobResult  # noqa: E402

GOOD_KEYS = [{"key": k, "label": label, "mods": mods or False, "exists": True, "mods_ok": True}
             for k, label, mods in C.KEY_CASES]


class FakeGame:
    """Answers the evals/RPCs check_all makes; every field is a knob for a test."""

    def __init__(self, **kw):
        self.keys = {"enums": True, "keyspec": True, "cases": [dict(c) for c in GOOD_KEYS]}
        self.confirm = {"api": True}
        self.screen = "game"
        self.screens: list = []  # ui.state screens in call order (then self.screen)
        self.map_close_fixes = True  # ui.map_close (ESCAPE) brings the game view back
        self.in_combat = False
        self.unlocked = [{"id": "WAYP_CHA_Top", "name": "Roadside Cliffs"}, {"id": "WAYP_Grove", "name": "Emerald Grove"}]
        self.ui_list = [{"region": "Wilderness", "name": "Roadside Cliffs"}, {"region": "Wilderness", "name": "Emerald Grove"}]
        self.picks = None  # None: every wanted name/id resolves
        self.job = None
        self.jobs: list = []  # ui.waypoints results in call order (then self.job / the default)
        self.mod = {"nav": True, "budget": 40, "memo": True,
                    "ops": {"nav.waypoints": True, "act.watch": True, "nav.activity": True}}
        self.activity = {"in_combat": False, "pos": {}}
        self.calls: list[tuple] = []
        self.waits: list = []  # run_job's wait_s in call order
        self.__dict__.update(kw)

    def server_ready(self):
        return True

    def eval(self, code, context="client", timeout=12.0):
        import json
        self.calls.append(("eval", context))
        if "A.keySpec(c[1])" in code:
            return json.dumps(self.keys)
        if "A.confirmBox()" in code:
            return json.dumps(self.confirm)
        if "SV.pickWaypoint(list, w)" in code:
            import re
            lists = [m[1] for m in re.findall(r"Ext\.Json\.Parse\(\[(=*)\[(.*?)\]\1\]\)", code)]
            wants = json.loads(lists[1])
            picks = self.picks if self.picks is not None else [[w, "x", 1] for w in wants]
            picks = [{"want": w, "got": got or False, "n": n} for w, got, n in picks]
            return json.dumps({"api": True, "picks": picks})
        if "N.CONNECT_BUDGET_MS" in code:
            return json.dumps(self.mod)
        raise AssertionError("unexpected eval: " + code[:80])

    def rpc(self, op, args=None, context="server", timeout=12.0):
        self.calls.append((op, args))
        if op == "state.status":
            return {"active": "u1", "party": [{"uuid": "u1", "in_combat": self.in_combat or None}]}
        if op == "state.map":
            return {"region": "Wilderness", "waypoints": self.unlocked}
        if op == "ui.confirm":
            return {"pressed": "Yes", "via": "command", "buttons": ["Yes", "No"]}
        if op == "ui.state":
            return {"screen": self.screens.pop(0) if self.screens else self.screen}
        raise GameError("unknown op " + op)

    def try_rpc(self, op, args=None, context="server", default=None):
        if op == "ui.map_close":
            self.calls.append((op, args))
            if self.map_close_fixes:
                self.screens, self.screen = [], "game"
            return {"closed": True}
        if op == "nav.waypoints":
            return {"level": "WLD_Main_A", "waypoints": self.unlocked}
        if op == "act.watch":
            return {"party": [{"uuid": "u1"}], "seen": [{"uuid": "g1", "hostile": True}, {"uuid": "n1"}]}
        if op == "nav.activity":
            return self.activity
        return default

    def run_job(self, op, args, context="server", wait_s=25.0, poll_s=0.1, on_start=None):
        self.calls.append((op, args))
        self.waits.append(wait_s)
        if self.jobs:
            return self.jobs.pop(0)
        return self.job or JobResult("done", {"waypoints": self.ui_list, "map_presses": 1})


class SessionGuardTest(unittest.TestCase):
    def test_imports_without_fcntl(self):
        # Windows walk 1216: `import fcntl` at the top made check_all fail to import on Windows; the runner lock check
        # goes through bg3ai.hostos, which locks with msvcrt there
        import importlib

        spec = importlib.util.spec_from_file_location("check_all_nofcntl", Path(C.__file__))
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"fcntl": None, "check_all_nofcntl": module}):  # dataclasses look it up
            spec.loader.exec_module(module)

    def test_lock_free_or_missing(self):
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / "runner.lock"
            self.assertFalse(C.runner_lock_held(lock))
            lock.write_text("123")
            self.assertFalse(C.runner_lock_held(lock))
            self.assertEqual(lock.read_text(), "123")  # never truncates the runner's pid

    def test_lock_held(self):
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / "runner.lock"
            with open(lock, "w") as f:  # same as runner/play.py acquire_lock
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertTrue(C.runner_lock_held(lock))
                why = C.session_blockers(Path(d), Path(d) / "play", procs=[])
                self.assertEqual(len(why), 1)
                self.assertIn("runner.lock", why[0])

    def test_runner_pid_waves_its_own_lock_through(self):
        # the runner runs check_all between sessions with BG3AI_CHECK_ALL_RUNNER_PID=<its pid>
        with tempfile.TemporaryDirectory() as d:
            lock, play = Path(d) / "runner.lock", Path(d) / "play"
            with open(lock, "w") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                f.write("4242")
                f.flush()
                self.assertEqual(C.session_blockers(Path(d), play, procs=[], runner_pid="4242"), [])
                self.assertEqual(len(C.session_blockers(Path(d), play, procs=[], runner_pid="999")), 1)
                with mock.patch.dict("os.environ", {"BG3AI_CHECK_ALL_RUNNER_PID": "4242"}):
                    self.assertEqual(C.session_blockers(Path(d), play, procs=[]), [])
                # a claude still playing in play/ blocks even the runner
                why = C.session_blockers(Path(d), play, procs=[(7, ["claude"], play)], runner_pid="4242")
                self.assertEqual(len(why), 1)
                self.assertIn("claude", why[0])

    def test_claude_in_play_dir(self):
        with tempfile.TemporaryDirectory() as d:
            play = Path(d) / "play"
            (play / "memory").mkdir(parents=True)
            procs = [
                (101, ["claude", "-p", "go", "--model", "opus"], play),                  # runner session
                (102, ["node", "/x/@anthropic-ai/claude-code/cli.js"], play / "memory"),  # manual, in a subdir
                (103, ["claude"], Path(d)),                                               # orchestrator at root
                (104, ["python3", "runner/play.py", "run"], Path(d)),                     # runner w/o lock: not claude
                (105, ["vim", "CLAUDE.md"], play),                                        # not claude
            ]
            got = C.playing_sessions(play, procs)
            self.assertEqual([g.split(":")[0] for g in got], ["pid 101", "pid 102"])
            self.assertEqual(C.session_blockers(Path(d), play, procs=procs[2:]), [])

    def test_main_refuses(self):
        out = io.StringIO()
        with mock.patch.object(C, "session_blockers", return_value=["a runner holds runtime/runner.lock"]), \
                mock.patch("sys.stdout", out):
            self.assertEqual(C.main([]), 3)
        self.assertIn("Refusing", out.getvalue())

    def test_proc_table_sees_self(self):
        import os
        pids = {pid for pid, _, _ in C.proc_table()}
        self.assertIn(os.getpid(), pids)


SMOKE = """✓ get_status          41 ms     300 chars  ~75 tok
     Claude ...
✗ get_map             12 ms      40 chars  ~10 tok
     FAILED: boom
total 53 ms, 1 failing
"""
ACT = "== latency\nPASS  latency sys.ping: median 20 ms\nINFO  approach: none\nWARN  x\n0 failure(s)\n"
VIS = "[PASS] markers: 2 objectives\n[WARN] rayapi: slow\n\n2 results: 0 FAIL, 1 WARN\n"
SE = "PASS hook.lib: ok\nFAIL hook.patched: UiSerialize missing\n\n1 PASS, 0 WARN, 1 FAIL\n"


class ParseTest(unittest.TestCase):
    def test_formats(self):
        for text, want, n in ((SMOKE, "FAIL", 2), (ACT, "WARN", 3), (VIS, "WARN", 2), (SE, "FAIL", 2)):
            verdicts, bad = C.parse_output(text)
            self.assertEqual((C.worst(verdicts), len(verdicts)), (want, n), text)
        self.assertEqual(C.parse_output(SE)[1], ["FAIL hook.patched: UiSerialize missing"])
        # summary lines like "0 failure(s)" / "1 PASS, 0 WARN, 1 FAIL" are not verdict lines
        self.assertEqual(len(C.parse_output("1 PASS, 0 WARN, 1 FAIL\n0 failure(s)\n")[0]), 0)

    def test_summarize(self):
        self.assertEqual(C.summarize("vis", 0, VIS, 1).verdict, "WARN")
        r = C.summarize("se", 1, SE, 1)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("1 FAIL", r.detail)
        self.assertIn("UiSerialize", r.detail)
        # non-zero exit without a FAIL line (a traceback, "game not ready") still fails
        r = C.summarize("route", 2, "game not ready: connection refused\n", 1)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("connection refused", r.detail)
        self.assertEqual(C.summarize("act", None, ACT, 30).verdict, "FAIL")  # timeout
        self.assertEqual(C.summarize("act", 0, "hello\n", 1).verdict, "WARN")  # no verdict lines



class LuaStrTest(unittest.TestCase):
    def test_long_bracket_never_closes_early(self):
        # check_all FAIL waypoints at 03:32: a JSON list ends in ']' and '[[...]]]' closed one ']' early
        for s, want in [('["a","b"]', '[=[["a","b"]]=]'), ("x", "[[x]]"), ("a]]b", "[=[a]]b]=]"),
                        ("a]=", "[[a]=]]"), ("a]]]=", "[==[a]]]=]==]"), ("[[1]]", "[=[[[1]]]=]")]:
            self.assertEqual(C.lua_str(s), want)


    def test_summary_quotes_the_fail_line(self):
        out = "WARN toolsearch: 3 ToolSearch calls\nPASS a: ok\nFAIL memory: lint failed\n"
        row = C.summarize("session", 1, out, 1.0)
        self.assertEqual(row.verdict, "FAIL")
        self.assertIn("FAIL memory: lint failed", row.detail)


class LatencyTest(unittest.TestCase):
    def test_fast_pass_slow_warn_fail(self):
        import time as T
        r = C.check_latency({"look": lambda: "Party ...", "get_status": lambda: "ok"}, 10)
        self.assertEqual(r.verdict, "PASS")
        self.assertIn("look", r.detail)

        def slow():
            T.sleep(0.12)
            return "ok"
        self.assertEqual(C.check_latency({"get_nearby": slow}, 3).verdict, "WARN")

        def failing():
            return "FAILED: no active character"
        r = C.check_latency({"look": failing}, 3)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("3/3 failed", r.lines[0])

        def boom():
            raise RuntimeError("x")
        self.assertEqual(C.check_latency({"look": boom}, 2).verdict, "FAIL")

    def test_pct(self):
        self.assertEqual(C.pct(list(range(1, 11)), 0.9), 9)
        self.assertEqual(C.pct([5.0], 0.9), 5.0)


class KeysTest(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(C.check_keys(FakeGame()).verdict, "PASS")

    def test_wrong_mapping(self):
        g = FakeGame()
        g.keys["cases"][0] = {"key": "DELETE", "label": "DELETE", "mods": False, "exists": False, "mods_ok": True}  # the S007 bug
        r = C.check_keys(g)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("DELETE", r.detail)

    def test_label_not_in_enum(self):
        g = FakeGame()
        g.keys["cases"][1].update(exists=False)
        self.assertEqual(C.check_keys(g).verdict, "FAIL")

    def test_no_enums_warns(self):
        g = FakeGame()
        g.keys["enums"] = False
        for c in g.keys["cases"]:
            c["exists"] = "?"
        self.assertEqual(C.check_keys(g).verdict, "WARN")

    def test_old_mod(self):
        self.assertEqual(C.check_keys(FakeGame(keys={"keyspec": False})).verdict, "FAIL")


class ConfirmTest(unittest.TestCase):
    def test_no_box(self):
        g = FakeGame()
        self.assertEqual(C.check_confirm(g).verdict, "PASS")
        self.assertNotIn("ui.confirm", [c[0] for c in g.calls])

    def test_box_dry_only(self):
        g = FakeGame(confirm={"api": True, "box": {"name": "Dialog_box", "title": "[ForceUpdate]",
                                                   "buttons": ["Yes", "No"], "yes": "Yes", "no": "No"}})
        r = C.check_confirm(g)
        self.assertEqual(r.verdict, "PASS")
        self.assertIn("yes -> Yes via command", r.detail)
        self.assertIn(("ui.confirm", {"answer": "yes", "dry": True}), g.calls)  # dry, never a press

    def test_box_without_yes(self):
        g = FakeGame(confirm={"api": True, "box": {"name": "Dialog_box", "buttons": ["Close"], "yes": False}})
        self.assertEqual(C.check_confirm(g).verdict, "FAIL")

    def test_old_mod(self):
        self.assertEqual(C.check_confirm(FakeGame(confirm={"api": False})).verdict, "FAIL")


class WaypointsTest(unittest.TestCase):
    def test_pass(self):
        g = FakeGame()
        r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "PASS", r.detail)
        self.assertIn("4/4", r.detail)  # 2 names + 2 ids

    def test_empty_ui_list(self):  # the S007 bug: map open but no list
        self.assertEqual(C.check_waypoints(FakeGame(ui_list=[])).verdict, "FAIL")

    def test_misses(self):
        g = FakeGame(picks=[["Roadside Cliffs", "Roadside Cliffs", 1], ["Emerald Grove", "Emerald Grove", 1],
                            ["WAYP_CHA_Top", None, 0], ["WAYP_Grove", "Emerald Grove", 1]])
        r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "WARN")
        self.assertIn("WAYP_CHA_Top", r.detail)
        g.picks = [[w, None, 2] for w, _, _ in g.picks]
        self.assertEqual(C.check_waypoints(g).verdict, "FAIL")

    def test_never_opens_map_off_game_view(self):
        for g in (FakeGame(screen="dialogue"), FakeGame(in_combat=True)):
            r = C.check_waypoints(g)
            self.assertEqual(r.verdict, "WARN")
            self.assertNotIn("ui.waypoints", [c[0] for c in g.calls])

    def test_nothing_unlocked(self):
        g = FakeGame(unlocked=[])
        self.assertEqual(C.check_waypoints(g).verdict, "PASS")
        self.assertNotIn("ui.waypoints", [c[0] for c in g.calls])

    def test_reopens_map(self):
        g = FakeGame()
        r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "PASS", r.detail)
        self.assertEqual([c[0] for c in g.calls].count("ui.waypoints"), 2)
        self.assertIn("map reopened (done), M presses 1+1", r.detail)

    def test_waits_past_the_job_timeout(self):
        # act A12: ui.waypoints is done only once the map closed, its job timeout 6 -> 9 s (slow open + a retry ESCAPE
        # after SV.MAP_CLOSE_MS); an 8 s wait gave up on a job still closing the map
        g = FakeGame()
        C.check_waypoints(g)
        self.assertEqual(g.waits, [C.WAYPOINTS_WAIT_S] * 2)
        self.assertGreater(C.WAYPOINTS_WAIT_S, 9.0)

    def test_map_open_after_the_first_list_is_closed_before_reopening(self):
        # ui.waypoints' retry ESCAPE was swallowed too (map_open = true): check_all closes it, then tests the reopen
        lst = [{"name": "Roadside Cliffs"}, {"name": "Emerald Grove"}]
        g = FakeGame(jobs=[JobResult("done", {"waypoints": lst, "map_presses": 1, "map_open": True}),
                           JobResult("done", {"waypoints": lst, "map_presses": 1})], screens=["game"])
        g.screen = "map"
        with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
            r = C.check_waypoints(g)
        ops = [c[0] for c in g.calls if c[0] in ("ui.waypoints", "ui.map_close")]
        self.assertEqual(ops, ["ui.waypoints", "ui.map_close", "ui.waypoints"])
        self.assertEqual(r.verdict, "WARN", r.detail)
        self.assertIn("check_all closed it (ESCAPE x1)", r.detail)

    def test_map_open_that_stays_open_fails_before_reopening(self):
        lst = [{"name": "Roadside Cliffs"}, {"name": "Emerald Grove"}]
        g = FakeGame(jobs=[JobResult("done", {"waypoints": lst, "map_presses": 1, "map_open": True})],
                     screens=["game"], map_close_fixes=False)
        g.screen = "map"
        with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
            r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "FAIL", r.detail)
        self.assertIn("after ui.waypoints left the map open (2 ESCAPE", r.detail)
        self.assertEqual([c[0] for c in g.calls].count("ui.waypoints"), 1)

    def test_second_open_fails(self):
        ok = JobResult("done", {"waypoints": [{"name": "Roadside Cliffs"}, {"name": "Emerald Grove"}], "map_presses": 1})
        g = FakeGame(jobs=[ok, JobResult("failed", None, "the map didn't open (pressed M,M,M over 3.6s)")])
        r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("2nd open failed", r.detail)

    def test_swallowed_press_warns(self):
        lst = [{"name": "Roadside Cliffs"}, {"name": "Emerald Grove"}]
        g = FakeGame(jobs=[JobResult("done", {"waypoints": lst, "map_presses": 1}),
                           JobResult("done", {"waypoints": lst, "map_presses": 2})])
        r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "WARN")
        self.assertIn("swallowed", r.detail)

    def test_map_still_closing_is_waited_for(self):
        # the ESCAPE lands frames later: ui.state says map once, then game; no extra ESCAPE
        g = FakeGame(screens=["game", "map", "map"])  # the pre-check read, then 2 polls after the 2nd open
        with mock.patch.object(C.time, "sleep"):
            r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "PASS", r.detail)
        self.assertNotIn("ui.map_close", [c[0] for c in g.calls])

    def test_map_left_open_is_closed(self):
        # live 19:11/19:56 2026-10-17: "screen map after closing the map (left open?)", S068 started on the map
        g = FakeGame(screens=["game"])
        g.screen = "map"
        with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
            r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "WARN", r.detail)
        self.assertIn("check_all closed it (ESCAPE x1)", r.detail)
        self.assertEqual(g.screen, "game")

    def test_map_that_stays_open_fails(self):
        g = FakeGame(screens=["game"], map_close_fixes=False)
        g.screen = "map"
        with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
            r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "FAIL", r.detail)
        self.assertIn("screen map after closing the map (2 ESCAPE by check_all did not close it either)", r.detail)
        self.assertEqual([c[0] for c in g.calls].count("ui.map_close"), C.MAP_CLOSES)

    def test_job_failed(self):
        g = FakeGame(job=JobResult("failed", None, "the map didn't open"))
        r = C.check_waypoints(g)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("didn't open", r.detail)


READS_OK = ("connections    pools within cap: True  bg3le slots without a client socket: 0  -> PASS\n"
            "ALL            median 22.0 ms  p90 60.0 ms  -> PASS (<30 / <100)\n")
READS = ("connections    pools within cap: True  bg3le slots without a client socket: 0  -> PASS\n"
         "ALL            median 52.0 ms  p90 120.0 ms  -> FAIL (<30 / <100)\n")


class ScreenTest(unittest.TestCase):
    def test_game_view(self):
        g = FakeGame()
        self.assertEqual(C.check_screen(g, "game").verdict, "PASS")
        self.assertNotIn("ui.map_close", [c[0] for c in g.calls])

    def test_closes_a_map(self):
        for before in ("game", "map"):  # ours, or left by the session: the next one starts on the game view
            g = FakeGame(screen="map")
            with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
                r = C.check_screen(g, before)
            self.assertEqual((r.verdict, g.screen), ("WARN", "game"), r.detail)
            self.assertIn("closed a map left open (ESCAPE x1)", r.detail)

    def test_map_that_stays_fails(self):
        g = FakeGame(screen="map", map_close_fixes=False)
        with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
            r = C.check_screen(g, "game")
        self.assertEqual(r.verdict, "FAIL", r.detail)
        self.assertIn("screen map after the checks (was game): the next session would start there", r.detail)

    def test_session_screen_kept(self):
        g = FakeGame(screen="dialogue")
        r = C.check_screen(g, "dialogue")
        self.assertEqual(r.verdict, "WARN")
        self.assertNotIn("ui.map_close", [c[0] for c in g.calls])
        with mock.patch.object(C, "SCREEN_SETTLE_S", 0.0):
            self.assertEqual(C.check_screen(g, "game").verdict, "FAIL")

    def test_no_ui_state(self):
        g = FakeGame()

        def rpc(op, args=None, context="server", timeout=12.0):
            raise GameError("game did not answer")
        g.rpc = rpc
        self.assertEqual(C.check_screen(g, None).verdict, "WARN")


class BusyRetryTest(unittest.TestCase):
    """S092 boundary 09:06:07: the confirm read met the mod's busy gate ~5 s after the hot reload (false FAIL)."""

    BUSY = GameError("bg3le: UI busy (a transition holds the game's UI; retried on a later tick)")

    def busy_game(self, n: int) -> FakeGame:
        """A FakeGame whose first n client evals and ui.state reads raise the busy gate's error."""
        g = FakeGame()
        left = {"eval": n, "ui.state": n}
        eval0, rpc0 = g.eval, g.rpc

        def ev(code, context="client", timeout=12.0):
            if left["eval"]:
                left["eval"] -= 1
                raise self.BUSY
            return eval0(code, context, timeout)

        def rpc(op, args=None, context="server", timeout=12.0):
            if op == "ui.state" and left["ui.state"]:
                left["ui.state"] -= 1
                raise self.BUSY
            return rpc0(op, args, context, timeout)
        g.eval, g.rpc = ev, rpc
        return g

    def test_confirm_passes_after_busy(self):
        g = self.busy_game(2)
        with mock.patch.object(C, "BUSY_RETRY_SLEEP_S", 0.0):
            r = C.check_confirm(g)
        self.assertEqual(r.verdict, "PASS", r.detail)
        self.assertEqual(sum(1 for c in g.calls if c[0] == "eval"), 1)   # the 2 busy tries never reached the fake

    def test_keys_and_screen_pass_after_busy(self):
        g = self.busy_game(1)
        with mock.patch.object(C, "BUSY_RETRY_SLEEP_S", 0.0):
            self.assertEqual(C.check_keys(g).verdict, "PASS")
            self.assertEqual(C.check_screen(g, "game").verdict, "PASS")

    def test_busy_past_the_window_still_fails(self):
        g = self.busy_game(10 ** 6)
        with mock.patch.object(C, "BUSY_RETRY_S", 0.05), mock.patch.object(C, "BUSY_RETRY_SLEEP_S", 0.01):
            row = C.run_all(["confirm"], g, dict, 1, 60, False, Path("."))[0]
        self.assertEqual(row.verdict, "FAIL")
        self.assertIn("bg3le: UI busy", row.detail)

    def test_other_errors_not_retried(self):
        calls = []

        def boom():
            calls.append(1)
            raise GameError("attempt to index a nil value")
        with self.assertRaises(GameError):
            C.busy_retry(boom)
        self.assertEqual(calls, [1])


class ModTest(unittest.TestCase):
    def test_pass(self):
        r = C.check_mod(FakeGame())
        self.assertEqual(r.verdict, "PASS", r.detail)
        self.assertIn("nav.waypoints 2 unlocked", r.detail)
        self.assertIn("seen 2 (1 hostile)", r.detail)

    def test_old_navigation(self):
        g = FakeGame()
        g.mod.update(budget=False, memo=False)
        g.mod["ops"]["nav.waypoints"] = False
        r = C.check_mod(g)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("Navigation.lua is old", r.detail)
        self.assertNotIn(("nav.waypoints", {}), g.calls)

    def test_party_turn_in_combat(self):
        g = FakeGame(activity={"in_combat": True})
        self.assertEqual(C.check_mod(g).verdict, "FAIL")
        g.activity["party_turn"] = False
        self.assertIn("party_turn=False", C.check_mod(g).detail)


class ReadsTest(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(C.summarize_reads(0, READS_OK, 3).verdict, "PASS")
        self.assertEqual(C.summarize_reads(1, READS, 3).verdict, "WARN")  # slow reads only WARN here
        leak = READS.replace("socket: 0  -> PASS", "socket: 5  -> FAIL")
        r = C.summarize_reads(1, leak, 3)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIn("socket: 5", r.lines[0])
        self.assertEqual(C.summarize_reads(None, "", 30).verdict, "FAIL")
        self.assertEqual(C.summarize_reads(2, "no records\n", 3).verdict, "FAIL")


class RunAllTest(unittest.TestCase):
    def fake_runner(self, outputs):
        def run(cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
            name = Path(cmd[1]).name
            self.seen.append((name, cmd[2:], env, timeout))
            rc, out = outputs[name]
            if rc is None:
                raise subprocess.TimeoutExpired(cmd, timeout, output=out)
            return subprocess.CompletedProcess(cmd, rc, out, "")
        return run

    def setUp(self):
        self.seen = []
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_table_and_exit(self):
        outputs = {"smoke.py": (0, SMOKE.replace("✗", "✓")), "check_act.py": (0, ACT), "check_vis.py": (0, VIS),
                   "check_se.py": (1, SE), "check_route.py": (None, "[PASS] route: ok\n"),
                   "check_reads.py": (1, READS), "check_session.py": (0, "PASS first_call: look -> ok\nINFO ops: none\n")}
        tools = lambda: {"look": lambda: "ok"}  # noqa: E731
        with mock.patch("sys.stdout", io.StringIO()):
            rows = C.run_all(C.ORDER, FakeGame(), tools, 3, 120, False, self.tmp, self.fake_runner(outputs))
        got = {r.name: r.verdict for r in rows}
        self.assertEqual(got, {"latency": "PASS", "waypoints": "PASS", "keys": "PASS", "confirm": "PASS",
                               "smoke": "PASS", "act": "WARN", "vis": "WARN", "se": "FAIL", "route": "FAIL",
                               "mod": "PASS", "reads": "WARN", "session": "PASS", "screen": "PASS"})
        self.assertEqual(rows[-1].name, "screen")
        args = {n: a for n, a, _, _ in self.seen}
        self.assertEqual(args["check_se.py"], ["--only", "hook,children,autoskip"])  # never the stress/leak checks
        self.assertEqual(args["check_act.py"], ["latency", "approach", "forms"])  # read-only checks only
        self.assertEqual(args["check_vis.py"], [])  # no --move / --reload
        envs = {n: e for n, _, e, _ in self.seen}
        self.assertEqual(envs["smoke.py"]["BG3AI_RUNTIME"], str(self.tmp))
        self.assertEqual(envs["check_se.py"].get("BG3AI_RUNTIME"), C.ENV0.get("BG3AI_RUNTIME"))  # real logs
        out = io.StringIO()
        C.print_table(rows, out=out)
        text = out.getvalue()
        self.assertIn("8 PASS, 3 WARN, 2 FAIL", text)
        self.assertEqual(args["check_reads.py"], ["--rounds", "3", "--queue"])
        self.assertRegex(text, r"se\s+FAIL")

    def test_budget_skips(self):
        with mock.patch("sys.stdout", io.StringIO()):
            rows = C.run_all(["keys", "smoke"], FakeGame(), dict, 1, 4, False, self.tmp, self.fake_runner({}))
        self.assertEqual([r.verdict for r in rows], ["SKIP", "SKIP", "PASS"])  # the screen row runs anyway
        self.assertEqual(self.seen, [])

    def test_exception_is_a_row(self):
        g = FakeGame()
        rpc0 = g.rpc

        def rpc(op, *a, **k):   # ui.state still answers: the screen row stays PASS
            if op == "ui.state":
                return rpc0(op, *a, **k)
            raise GameError("unknown op state.map")
        g.rpc = rpc
        with mock.patch("sys.stdout", io.StringIO()):
            rows = C.run_all(["waypoints", "keys"], g, dict, 1, 120, False, self.tmp, self.fake_runner({}))
        self.assertEqual([r.verdict for r in rows], ["FAIL", "PASS", "PASS"])
        self.assertIn("unknown op", rows[0].detail)

    def test_main_end_to_end(self):
        outputs = {"smoke.py": (0, "✓ get_status 4 ms\n"), "check_act.py": (0, "PASS  a\n"),
                   "check_vis.py": (0, "[PASS] m: x\n"), "check_se.py": (0, "PASS hook: ok\n"),
                   "check_route.py": (0, "[PASS] route: ok\n"), "check_reads.py": (0, READS_OK),
                   "check_session.py": (0, "PASS wrapup: ok\n")}
        out = io.StringIO()
        with mock.patch.object(C, "session_blockers", return_value=[]), \
                mock.patch("bg3ai.game.Game", lambda port=9998: FakeGame()), \
                mock.patch.object(C, "server_tools", lambda: {"look": lambda: "ok"}), \
                mock.patch.object(C.subprocess, "run", self.fake_runner(outputs)), \
                mock.patch.dict("os.environ", {}), mock.patch("sys.stdout", out):
            self.assertEqual(C.main(["--calls", "2"]), 0)
            outputs["check_vis.py"] = (1, "[FAIL] markers: unknown op\n")
            self.assertEqual(C.main(["--calls", "2", "--skip", "latency"]), 1)
            self.assertEqual(C.main(["--only", "keys,confirm"]), 0)
        self.assertIn("13 PASS, 0 WARN, 0 FAIL", out.getvalue())  # + the screen row

    def test_json_report(self):
        outputs = {"smoke.py": (0, "✓ get_status 4 ms\n"), "check_act.py": (0, "WARN  slow\n"),
                   "check_vis.py": (1, "[FAIL] markers: unknown op\n"), "check_se.py": (0, "PASS hook: ok\n"),
                   "check_route.py": (0, "[PASS] route: ok\n"), "check_reads.py": (0, READS_OK),
                   "check_session.py": (0, "PASS wrapup: ok\n")}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(C, "session_blockers", return_value=[]), \
                mock.patch("bg3ai.game.Game", lambda port=9998: FakeGame()), \
                mock.patch.object(C, "server_tools", lambda: {"look": lambda: "ok"}), \
                mock.patch.object(C.subprocess, "run", self.fake_runner(outputs)), \
                mock.patch.dict("os.environ", {}), mock.patch("sys.stdout", io.StringIO()):
            path = Path(d) / "r.json"
            self.assertEqual(C.main(["--calls", "2", "--json", str(path)]), 1)
            rep = json.loads(path.read_text())
        self.assertEqual(rep["exit"], 1)
        self.assertEqual(rep["counts"], {"PASS": 11, "WARN": 1, "FAIL": 1, "SKIP": 0})
        self.assertEqual([r["name"] for r in rep["rows"]], C.ORDER + ["screen"])
        self.assertEqual(next(r for r in rep["rows"] if r["name"] == "vis")["verdict"], "FAIL")

    def test_unreachable(self):
        g = FakeGame()
        g.server_ready = lambda: False
        with mock.patch.object(C, "session_blockers", return_value=[]), \
                mock.patch("bg3ai.game.Game", lambda port=9998: g), \
                mock.patch.dict("os.environ", {}), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(C.main([]), 2)


if __name__ == "__main__":
    unittest.main()
