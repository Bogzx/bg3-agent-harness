# pyright: basic
"""bg3harness.game on Windows (hostos.WINDOWS patched on): the game's identity is winlaunch's record, the launcher
starts in its own process group with no X display checks, the stop goes through `winlaunch stop`, bg3le's checks
(build, stats scan) don't apply to bg3se. Linux keeps its own path (the same calls with WINDOWS off)."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from bg3harness.game import controller as C  # noqa: N812
from bg3harness.game import io as G  # noqa: N812
from test_game_controller import Host


class FakePopen:
    def __init__(self, pid: int = 4321):
        self.pid, self.code = pid, None

    def poll(self) -> int | None:
        return self.code

    def wait(self, timeout: float | None = None) -> int:
        return 0


class Base(unittest.TestCase):
    windows = True

    def setUp(self) -> None:
        self.host = Host(Path(tempfile.mkdtemp(prefix="bg3ai-gw-")))
        self.ctl = C.GameController(self.host)
        for target, attr, value in (
            (C.hostos, "WINDOWS", self.windows),
            (G.hostos, "WINDOWS", self.windows),
            (C.time, "sleep", lambda _s: None),
        ):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)


class Launch(Base):
    def launch(self) -> dict[str, Any]:
        got: dict[str, Any] = {}

        def popen(args: list[str], **kw: Any) -> FakePopen:
            got.update(kw, args=args)
            return FakePopen()

        with (
            mock.patch.object(G, "foreign_bg3_pids", lambda: []),
            mock.patch.object(G, "port_open", lambda *a, **k: False),
            mock.patch.object(G, "proc_start", lambda pid: 555),
            mock.patch.object(C.display_env, "fill", side_effect=AssertionError("X display on Windows")),
            mock.patch.object(C.display_env, "problem", side_effect=AssertionError("X display on Windows")),
            mock.patch.object(C.subprocess, "Popen", popen),
        ):
            self.ctl.launch("Tav-1__SCN-x")
        return got

    def test_the_launcher_gets_its_own_group_and_no_display_check(self) -> None:
        kw = self.launch()
        self.assertEqual(kw["args"][0], str(self.host.launch_sh))
        self.assertEqual((kw["start_new_session"], kw["creationflags"]), (False, C.hostos.CREATE_NEW_PROCESS_GROUP))
        self.assertEqual(self.host.state["game"]["pgid"], 4321)
        self.assertEqual(self.host.state["game"]["pg_start"], 555)

    def test_bg3le_build_checks_dont_apply(self) -> None:
        self.assertEqual(C.bg3le_problems(lambda _d: ["no BUILDINFO"], Path("dist")), [])


class LinuxLaunch(Base):
    windows = False

    def test_linux_keeps_its_session_and_display_checks(self) -> None:
        got: dict[str, Any] = {}
        with (
            mock.patch.object(G, "foreign_bg3_pids", lambda: []),
            mock.patch.object(G, "port_open", lambda *a, **k: False),
            mock.patch.object(G, "proc_start", lambda pid: 555),
            mock.patch.object(C.display_env, "fill", return_value={}) as fill,
            mock.patch.object(C.display_env, "problem", return_value=None),
            mock.patch.object(C.subprocess, "Popen", lambda args, **kw: got.update(kw) or FakePopen()),
        ):
            self.ctl.launch(None)
        fill.assert_called_once()
        self.assertEqual((got["start_new_session"], got["creationflags"]), (True, 0))
        self.assertEqual(C.bg3le_problems(lambda _d: ["no BUILDINFO"], Path("dist")), ["no BUILDINFO"])


class Kill(Base):
    def kill(self, survives: bool, hangs: bool = False) -> tuple[list[list[str]], list[tuple[int, int]],
                                                                  list[tuple[int, int]]]:  # fmt: skip
        runs: list[list[str]] = []
        groups: list[tuple[int, int]] = []
        kills: list[tuple[int, int]] = []
        alive = [True]

        def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            runs.append(argv)
            if hangs:
                raise subprocess.TimeoutExpired(argv, kw["timeout"])
            alive[0] = survives
            return subprocess.CompletedProcess(argv, 0, "game exited (status 0)", "")

        self.ctl.proc = FakePopen()  # pyright: ignore[reportAttributeAccessIssue]
        with (
            mock.patch.object(C.subprocess, "run", run),
            mock.patch.object(G, "pids_of_game", lambda: [9000] if alive[0] else []),
            mock.patch.object(G, "crash_reporter_pids", lambda: []),
            mock.patch.object(G, "foreign_bg3_pids", lambda: []),
            mock.patch.object(G, "port_open", lambda *a, **k: False),
            mock.patch.object(C.hostos, "signal_group", lambda pg, sig: groups.append((pg, sig))),
            mock.patch.object(C.os, "kill", lambda pid, sig: kills.append((pid, sig)) or alive.__setitem__(0, False)),
            mock.patch.object(C, "KILL_GRACE", 0),
        ):
            self.ctl.kill()
        return runs, groups, kills

    def test_the_stop_goes_through_winlaunch_stop(self) -> None:
        runs, groups, kills = self.kill(survives=False)
        self.assertEqual(runs, [[str(self.host.launch_sh), "stop"]])
        self.assertEqual((groups, kills), ([], []))  # closed: nothing signalled
        self.assertIsNone(self.host.state["game"])

    def test_a_stop_with_no_game_running_runs_no_winlaunch_stop(self) -> None:
        # QA round 2 Q1r2-07: after a launcher refusal, "killing the game" then winlaunch stop's "not stopping pid
        # 18912: not the game this launcher started" (a stale game.pid from an earlier run)
        self.host.state["game"] = {"pid": 18912}
        runs: list[list[str]] = []

        class Refused(FakePopen):
            def poll(self) -> int | None:
                return 3  # the launcher exited without a game

        self.ctl.proc = Refused()  # pyright: ignore[reportAttributeAccessIssue]
        with (
            mock.patch.object(C.subprocess, "run", lambda argv, **kw: runs.append(argv)),
            mock.patch.object(G, "pids_of_game", lambda: []),
            mock.patch.object(G, "crash_reporter_pids", lambda: []),
            mock.patch.object(G, "foreign_bg3_pids", lambda: []),
            mock.patch.object(G, "port_open", lambda *a, **k: False),
            mock.patch.object(C.hostos, "signal_group", lambda pg, sig: self.fail("signalled a group")),
        ):
            self.ctl.kill()
        self.assertEqual(runs, [])
        self.assertIn("no game is running: nothing to stop", self.host.logs)
        self.assertNotIn("killing the game", self.host.logs)
        self.assertIsNone(self.host.state["game"])

    def test_a_clean_stop_is_logged_as_closing_the_game(self) -> None:
        self.kill(survives=False)
        self.assertIn("closing the game", self.host.logs)
        self.assertNotIn("killing the game", self.host.logs)

    def test_a_game_that_survives_the_stop_is_killed(self) -> None:
        runs, groups, kills = self.kill(survives=True)
        self.assertEqual(len(runs), 1)
        self.assertEqual(groups, [(4321, C.hostos.SIGKILL)])  # taskkill /T /F of the launcher
        self.assertEqual(kills, [(9000, C.hostos.SIGKILL)])  # TerminateProcess of the recorded game

    def test_a_stop_that_hangs_times_out_and_kills(self) -> None:
        # a hung schtasks call in winlaunch stop must not hang the runner's kill()
        runs, groups, kills = self.kill(survives=True, hangs=True)
        self.assertEqual(len(runs), 1)
        self.assertEqual((groups, kills), ([(4321, C.hostos.SIGKILL)], [(9000, C.hostos.SIGKILL)]))
        self.assertIsNone(self.host.state["game"])


class Ownership(Base):
    def test_the_launcher_is_known_by_its_start_time(self) -> None:
        self.host.state["game"] = {"pgid": 77, "pg_start": 555}
        with (
            mock.patch.object(G, "proc_start", lambda pid: 555),
            mock.patch.object(G, "proc_cmdline", side_effect=AssertionError("no command line on Windows")),
            mock.patch.object(C.hostos, "group_alive", lambda pg: pg == 77),
        ):
            self.assertEqual(self.ctl.owned_group(), 77)
            self.assertTrue(self.ctl.owns_game())
        with mock.patch.object(G, "proc_start", lambda pid: 999):  # a reused pid
            self.assertIsNone(self.ctl.owned_group())


class Identity(Base):
    def test_ours_is_winlaunchs_record_and_the_rest_is_foreign(self) -> None:
        with (
            mock.patch.object(G.hostos, "windows_processes", lambda: [(10, 900), (11, 9000)]),
            mock.patch.object(G, "_windows_harness_pids", lambda: [11]),
            mock.patch.object(G.subprocess, "run", side_effect=AssertionError("pgrep on Windows")),
            mock.patch.object(G.hostos, "start_time", lambda pid: 133_000_000_000_000_000 + pid),
        ):
            self.assertEqual(G.all_bg3_pids(), [10, 11])
            self.assertEqual((G.pids_of_game(), G.foreign_bg3_pids()), ([11], [10]))
            self.assertEqual(G.crash_reporter_pids(), [])
            self.assertEqual(G.proc_start(11), 133_000_000_000_000_011)
            self.assertEqual(G.proc_cmdline(11), b"")

    def test_no_bg3le_stats_scan_is_needed(self) -> None:
        watch = G.LaunchWatch("20261203-210000", self.host.runtime / "logs")
        self.assertIsNone(watch.stats_problem())
        with mock.patch.object(G.hostos, "WINDOWS", False):
            self.assertEqual(watch.stats_problem(), "bg3le logged no stats scan")


class MenuLoad(Base):
    """Live 2026-12-03: bg3se's -loadSaveGame drops BG3AI, a save loaded from the main menu keeps it."""

    SAVE = G.Save("Claude-1__S001-start", "Claude", "S001-start", 100.0)

    def run_load(self, menu_error: Exception | None = None) -> tuple[list[Any], list[tuple[str, Any]], Any]:
        launched: list[Any] = []
        calls: list[tuple[str, Any]] = []

        def rpc(op: str, args: Any = None, **kw: Any) -> Any:
            calls.append((op, args))
            if op == "ui.menu" and menu_error is not None:
                raise menu_error
            return {}

        def load_args(save_dir: Path, folder: str) -> dict[str, Any]:
            self.assertEqual(save_dir, self.host.save_dir)
            return {"action": "load", "name": folder, "owner": "Claude", "index": 1}

        with (
            mock.patch.object(self.ctl, "launch", launched.append),
            mock.patch.object(self.ctl, "wait_menu", lambda: True),
            mock.patch.object(self.ctl, "wait_running", lambda: True),
            mock.patch.object(self.ctl, "wait_for", lambda what, pred, timeout, interval=2.0: pred()),
            mock.patch.object(self.ctl, "kill", lambda: None),
            mock.patch.object(self.ctl, "sleep", lambda _s: None),
            mock.patch.object(G, "rpc", rpc),
            mock.patch.object(G, "game_state", lambda *a, **k: "Loading"),  # left the menu: the load started
            mock.patch.object(G, "port_open", lambda *a, **k: True),
            mock.patch.object(C.bsaves, "load_args", load_args),
        ):
            try:
                return launched, calls, self.ctl.launch_and_load(self.SAVE)
            except Exception as e:  # the test inspects it
                return launched, calls, e

    def test_the_start_save_loads_from_the_main_menu(self) -> None:
        launched, calls, got = self.run_load()
        self.assertEqual(launched, [None])  # no --load (-loadSaveGame)
        self.assertEqual([op for op, _ in calls], ["ui.config", "ui.menu"])
        self.assertEqual(calls[1][1], {"action": "load", "name": self.SAVE.folder, "owner": "Claude", "index": 1})
        self.assertEqual(got, self.SAVE)

    def test_a_refused_menu_load_is_a_failed_launch_never_a_load_flag(self) -> None:
        launched, _calls, got = self.run_load(G.RpcError("ui.menu: load gate closed"))
        self.assertEqual(launched, [None] * C.LAUNCH_ATTEMPTS)
        self.assertIsInstance(got, G.LaunchGaveUp)
        self.assertIn("the menu load of Claude-1__S001-start failed: ui.menu: load gate closed", str(got))

    def test_linux_still_launches_with_the_save(self) -> None:
        with mock.patch.object(C.hostos, "WINDOWS", False):
            launched, calls, got = self.run_load()
        self.assertEqual((launched, calls, got), ([self.SAVE.folder], [], self.SAVE))


class SteamReady(Base):
    """Live 2026-12-03 23:03 (F-live): every Windows launch failed at steam_ready's `pgrep -x steam`
    (FileNotFoundError: [WinError 2]); there it asks tasklist through hostos.windows_processes."""

    class Paths:
        def offline_required(self) -> tuple[bool, str]:
            return False, "(no marker)"

        def steam_offline(self) -> tuple[bool, str]:
            raise AssertionError("not required")

    def ready(self, running: list[tuple[int, int]]) -> tuple[bool, str]:
        asked: list[tuple[str, ...]] = []

        def procs(names: tuple[str, ...]) -> list[tuple[int, int]]:
            asked.append(names)
            return running

        with (
            mock.patch.object(C.hostos, "windows_processes", procs),
            mock.patch.object(C.subprocess, "run", side_effect=FileNotFoundError(2, "pgrep on Windows")),
        ):
            got = C.steam_ready(self.Paths())  # pyright: ignore[reportArgumentType]
        self.assertEqual(asked, [("steam.exe",)])
        return got

    def test_a_running_steam_exe_is_ready(self) -> None:
        self.assertTrue(self.ready([(4242, 300)])[0])

    def test_no_steam_exe_is_refused(self) -> None:
        ok, why = self.ready([])
        self.assertFalse(ok)
        self.assertIn("isn't running", why)


class MenuKey(Base):
    """Live 2026-12-03 23:09 (F-live): with the input shim refused (game window not in front), the engine key's Lua
    `Ext.Input.InjectKeyPress("SPACE") return 1` went to bg3se as an expression (luadebug sends a chunk only when it
    starts with return/local), compiled as "return Ext... return 1": "<eof> expected near 'return'" on every try."""

    def test_the_engine_key_is_sent_as_a_chunk(self) -> None:
        sent: list[str] = []

        class NoShim:
            def __init__(self, *a: Any, **k: Any) -> None:
                raise OSError("the game window is not in front")

        with (
            mock.patch("bg3ai.input.InputClient", NoShim),
            mock.patch.object(G, "lua_eval", lambda code, *a, **k: sent.append(code) or "1"),
        ):
            self.assertEqual(G.press_menu_key(), "InjectKeyPress SPACE")
        self.assertEqual(len(sent), 1)
        self.assertRegex(sent[0], r"^(return|local)\b")  # luadebug.evaluate's chunk rule (bg3se: statement)
        self.assertIn('Ext.Input.InjectKeyPress("SPACE")', sent[0])
        self.assertEqual(sent[0].count("return"), 1)

    def test_a_refused_shim_is_logged_only_when_the_engine_key_fails_too(self) -> None:
        # QA Q1-15 (2026-12-04): "shim key failed (no game window ...); using InjectKeyPress" twice per launch, read as
        # an error, while the engine key worked
        class NoShim:
            def __init__(self, *a: Any, **k: Any) -> None:
                raise OSError("no game window")

        logged: list[str] = []
        with mock.patch("bg3ai.input.InputClient", NoShim), mock.patch.object(G, "lua_eval", lambda *a, **k: "1"):
            self.assertEqual(G.press_menu_key(logged.append), "InjectKeyPress SPACE")
        self.assertEqual(logged, [])

        def refused(*a: Any, **k: Any) -> str:
            raise RuntimeError("debug port refused")

        with (
            mock.patch("bg3ai.input.InputClient", NoShim),
            mock.patch.object(G, "lua_eval", refused),
            self.assertRaises(RuntimeError),
        ):
            G.press_menu_key(logged.append)
        self.assertEqual(len(logged), 1)
        self.assertIn("no game window", logged[0])
        self.assertIn("debug port refused", logged[0])


if __name__ == "__main__":
    unittest.main()


class LauncherRefusal(Base):
    """QA Q1-11/Q1-12: a launcher that refused (schtasks, a precheck) exits before the game runs; its own reason is
    the error, and nothing retries it (the same launch is refused again)."""

    SCHTASKS = ("winlaunch: error: schtasks /Create failed (1): ERROR: No mapping between account names and security "
                "IDs was done.")  # fmt: skip

    def exited(self, *lines: str, code: int = 5) -> None:
        self.host.state["game"] = {"stamp": "S1", "launched": 0}
        (self.host.runtime / "launch-S1.out").write_text("".join(f"{ln}\n" for ln in lines), encoding="utf-8")
        proc = FakePopen()
        proc.code = proc.returncode = code  # pyright: ignore[reportAttributeAccessIssue]
        self.ctl.proc = proc  # pyright: ignore[reportAttributeAccessIssue]  # a Popen stand-in

    def test_the_launchers_reason_is_the_error_and_no_game_died(self) -> None:
        self.exited("winlaunch: warning: x", self.SCHTASKS)
        with self.assertRaises(G.LauncherRefused) as e:
            self.ctl.wait_for("debug port", lambda: False, 5, 0)
        self.assertEqual(str(e.exception), "schtasks /Create failed (1): ERROR: No mapping between account names and "
                         "security IDs was done.")  # fmt: skip
        self.assertIsInstance(e.exception, G.LaunchBlocked)  # not a GameDied: launch_and_load doesn't retry it

    def test_a_game_that_ran_and_exited_is_still_a_game_death(self) -> None:
        self.exited("winlaunch: started (pid 12, bg3.exe); record r", "winlaunch: game exited (status 5)")
        with self.assertRaisesRegex(G.GameDied, r"game exited \(status 5\)"):
            self.ctl.wait_for("debug port", lambda: False, 5, 0)

    def test_launch_and_load_launches_once(self) -> None:
        launched: list[Any] = []

        def launch(folder: str | None) -> None:
            launched.append(folder)
            self.exited("winlaunch: REFUSING TO LAUNCH: bg3se is not the pinned build", code=4)

        save = G.Save("Claude-1__S001-start", "Claude", "S001-start", 100.0)
        with (
            mock.patch.object(self.ctl, "launch", launch),
            mock.patch.object(C.bsaves, "load_args", lambda d, f: {}),
            mock.patch.object(G, "port_open", lambda *a, **k: False),
            self.assertRaisesRegex(G.LauncherRefused, "^bg3se is not the pinned build$"),
        ):
            self.ctl.launch_and_load(save)
        self.assertEqual(launched, [None])
        self.assertFalse(any(k == "launch_failed" for k, _ in self.host.events))

    def test_linux_keeps_its_exit_handling(self) -> None:
        self.exited(self.SCHTASKS)
        with mock.patch.object(C.hostos, "WINDOWS", False), self.assertRaises(G.GameDied):
            self.ctl.wait_for("debug port", lambda: False, 5, 0)
