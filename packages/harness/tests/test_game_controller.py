"""bg3harness.game.controller with a fake host and a fake game: launch retries and the fallback save, the stale-bg3le
refusal, the abort and launcher-exit checks of wait_for, the OOM streak and the save block. No processes, no port."""

from __future__ import annotations

import json
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from bg3ai import hostos
from bg3harness.game import controller as C  # noqa: N812
from bg3harness.game import io as G  # noqa: N812
from bg3harness.game import oom as O  # noqa: N812
from bg3harness.game import switches as SW  # noqa: N812
from bg3harness.runner import game_side as GS  # noqa: N812


class State(dict[str, Any]):
    def __getitem__(self, k: str) -> Any:
        return self.get(k)


class Host:
    def __init__(self, runtime: Path):
        self.runtime = runtime
        self.launch_sh = runtime / "launch_game.sh"
        self.mod_live = runtime / "mod-live"
        self.save_dir = runtime / "saves"
        self.stale_exit = 4
        self.rebuild_hint = "tools/build_bg3le.sh"
        self.state = State()
        self.logs: list[str] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.statuses: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.saves: list[G.Save] = []
        self.fallback: G.Save | None = None
        self.abort = False
        self.actions: list[dict[str, Any]] = []

    def log(self, msg: str) -> None:
        self.logs.append(msg)

    def event(self, kind: str, **fields: Any) -> None:
        self.events.append((kind, fields))

    def status(self, **fields: Any) -> None:
        self.statuses.append(fields)

    def steam_ready(self) -> tuple[bool, str]:
        return True, "test"

    def bg3le_problems(self) -> list[str]:
        return []

    def setup_env(self) -> dict[str, str]:
        return {}

    def refresh_mod_snapshot(self) -> list[str]:
        return []

    def mod_hashes(self) -> dict[str, str]:
        return {}

    def aborted(self) -> bool:
        return self.abort

    def own_saves(self) -> list[G.Save]:
        return self.saves

    def previous_good_save(self, failed: set[str]) -> G.Save | None:
        return self.fallback

    def read_actions_since(self, t: float) -> list[dict[str, Any]]:
        return self.actions

    def note(self, text: str) -> None:
        self.notes.append(text)


def _no_sleep(seconds: float) -> None:
    pass


def _mod_ops(ctx: str) -> set[str]:
    return {"ui.state"}


NEW = G.Save("Claude-2__S002-end", "Claude", "S002-end", 200.0)
OLD = G.Save("Claude-1__S001-end", "Claude", "S001-end", 100.0)


def linux_launch(test: unittest.TestCase) -> None:
    """The Linux launch these tests drive (bg3le's stats scan, -loadSaveGame); Windows' menu load: test_game_windows."""
    p = mock.patch.object(hostos, "WINDOWS", False)
    p.start()
    test.addCleanup(p.stop)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.host = Host(Path(tempfile.mkdtemp(prefix="bg3ai-gc-")))
        self.ctl = C.GameController(self.host)


class MenuKeyLog(Base):
    def test_a_failed_splash_key_is_logged_once(self) -> None:
        # QA Q1-15 review nit (2026-12-04): press_menu_key logs both keys' errors, then try_menu_key logged
        # "key press failed: <the engine error>" again
        def press(log: Any) -> str:
            log("no key reached the splash: shim key failed (no game window), InjectKeyPress failed (refused)")
            raise RuntimeError("refused")

        with mock.patch.object(C.game, "press_menu_key", press):
            self.assertEqual(self.ctl.try_menu_key(), "nothing (failed)")
        self.assertEqual(len(self.host.logs), 1, self.host.logs)


class MissingStats(Base):
    """A game whose log shows Ext.Stats without its pools is killed and refused, at Running, with no retry."""

    def setUp(self) -> None:
        super().setUp()
        linux_launch(self)

    def write_log(self, text: str) -> None:
        logs = self.host.runtime / "logs"
        logs.mkdir(exist_ok=True)
        (logs / "bg3le-s.log.1").write_text(text)
        self.ctl.watch = G.LaunchWatch("s", logs, 1.0)

    def run_load(self) -> tuple[list[str], list[str], G.Save | Exception]:
        launched: list[str] = []
        killed: list[str] = []

        def launch(folder: str | None) -> None:
            launched.append(str(folder))

        def wait_for(what: str, pred: Any, timeout: float, interval: float = 2.0) -> bool:
            return True

        with (
            mock.patch.object(self.ctl, "launch", launch),
            mock.patch.object(self.ctl, "wait_for", wait_for),
            mock.patch.object(self.ctl, "kill", lambda: killed.append("kill")),
            mock.patch.object(self.ctl, "sleep", _no_sleep),
        ):
            try:
                return launched, killed, self.ctl.launch_and_load(NEW)
            except G.StatsPoolsMissing as e:
                return launched, killed, e

    def test_a_launch_without_pools_is_killed_and_refused_once(self) -> None:
        self.write_log("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n[ 1.1] stats: no guid pool found; GUID\n")
        launched, killed, got = self.run_load()
        self.assertIsInstance(got, G.StatsPoolsMissing)
        self.assertIsInstance(got, G.Bg3leStale)  # a stop for every retry loop, never a LaunchBlocked
        self.assertNotIsInstance(got, G.LaunchBlocked)
        self.assertEqual((launched, killed), ([NEW.folder], ["kill"]))
        self.assertEqual([k for k, _ in self.host.events], ["stats_pools_missing"])
        self.assertTrue(any("REFUSING TO PLAY" in line for line in self.host.logs))

    def test_a_launch_with_its_pools_plays(self) -> None:
        self.write_log("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n[ 1.1] stats: attributes available\n")
        launched, killed, got = self.run_load()
        self.assertEqual((launched, killed, got), ([NEW.folder], [], NEW))
        self.assertEqual(self.host.events, [])

    def test_the_refusal_says_so_in_the_status_alert(self) -> None:
        self.write_log("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n[ 1.1] stats: no guid pool found; GUID\n")
        self.run_load()
        self.assertEqual([s["alert"]["kind"] for s in self.host.statuses if "alert" in s], ["stats_pools_missing"])

    def at_menu(self) -> list[str]:
        """wait_menu on a game at the main menu; what it killed."""
        killed: list[str] = []

        def wait_for(what: str, pred: Any, timeout: float, interval: float = 2.0) -> bool:
            return True

        with (
            mock.patch.object(self.ctl, "wait_for", wait_for),
            mock.patch.object(self.ctl, "kill", lambda: killed.append("kill")),
            mock.patch.object(C.game, "available_ops", _mod_ops),
        ):
            self.assertTrue(self.ctl.wait_menu())
        return killed

    def test_a_game_at_the_menu_without_pools_is_refused(self) -> None:  # a new game never passes wait_running
        self.write_log("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n[ 1.1] stats: no guid pool found; GUID\n")
        with self.assertRaises(G.StatsPoolsMissing):
            self.at_menu()
        self.assertEqual([k for k, _ in self.host.events], ["stats_pools_missing"])

    def test_a_game_at_the_menu_with_its_pools_goes_on(self) -> None:
        self.write_log("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n[ 1.1] stats: attributes available\n")
        self.assertEqual(self.at_menu(), [])

    def test_a_bench_new_game_start_is_refused_at_the_menu(self) -> None:
        # nautiloid: load_save(None) launches, waits at the menu and never passes wait_running
        self.write_log("[ 1.0] stats: 15754 stats via the rarity run at 0x3\n[ 1.1] stats: no guid pool found; GUID\n")
        side: Any = GS.GameSide.__new__(GS.GameSide)
        side.opt = types.SimpleNamespace(take_over=False, save_owner="Tav")
        launched: list[str | None] = []

        def wait_for(what: str, pred: Any, timeout: float, interval: float = 2.0) -> bool:
            return True

        with (
            mock.patch.object(GS.GameSide, "gamectl", self.ctl),
            mock.patch.object(self.ctl, "launch", launched.append),
            mock.patch.object(self.ctl, "wait_for", wait_for),
            mock.patch.object(self.ctl, "kill", lambda: None),
            mock.patch.object(C.game, "available_ops", _mod_ops),
            mock.patch.object(GS.game, "port_open", lambda: False),
            self.assertRaises(G.StatsPoolsMissing),
        ):
            side.load_save(None)
        self.assertEqual(launched, [None])

    def test_a_crash_read_at_the_check_is_a_game_death(self) -> None:  # launch_and_load retries a GameDied
        self.write_log("[ 0.9] crash: signal 11 at (nil) on tid 7\n")
        with (
            mock.patch.object(self.ctl, "wait_for", lambda *a, **k: True),  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
            self.assertRaises(G.GameDied),
        ):
            self.ctl.wait_running()
        self.assertEqual(self.host.events, [])

    def test_a_game_without_a_watch_has_nothing_to_read(self) -> None:
        self.ctl.refuse_missing_stats()
        self.assertEqual(self.host.events, [])


class LaunchAndLoad(Base):
    def setUp(self) -> None:
        super().setUp()
        linux_launch(self)

    def run_launches(self, dies: set[str]) -> tuple[list[str], G.Save | Exception]:
        """Each launch of a folder in `dies` dies before the save plays; the rest load."""
        launched: list[str] = []

        def launch(folder: str | None) -> None:
            launched.append(str(folder))

        def wait_for(what: str, pred: Any, timeout: float, interval: float = 2.0) -> bool:
            if launched[-1] in dies:
                raise G.GameDied("crash: signal 11")
            return True

        with (
            mock.patch.object(self.ctl, "launch", launch),
            mock.patch.object(self.ctl, "wait_for", wait_for),
            mock.patch.object(self.ctl, "kill", lambda: None),
            mock.patch.object(self.ctl, "sleep", _no_sleep),
        ):
            try:
                return launched, self.ctl.launch_and_load(NEW)
            except Exception as e:  # the test inspects it
                return launched, e

    def test_first_launch_loads(self) -> None:
        launched, got = self.run_launches(set())
        self.assertEqual((launched, got), ([NEW.folder], NEW))
        self.assertEqual(self.host.notes, [])

    def test_third_try_loads_the_previous_good_save_with_a_note(self) -> None:
        self.host.fallback = OLD
        launched, got = self.run_launches({NEW.folder})
        self.assertEqual((launched, got), ([NEW.folder, NEW.folder, OLD.folder], OLD))
        self.assertEqual([k for k, _ in self.host.events], ["launch_failed", "launch_failed"])
        self.assertIn('the older save "S001-end" instead', self.host.notes[0])

    def test_gives_up_after_the_attempts(self) -> None:
        self.host.fallback = OLD
        launched, got = self.run_launches({NEW.folder, OLD.folder})
        self.assertEqual(len(launched), C.LAUNCH_ATTEMPTS)
        self.assertIsInstance(got, G.LaunchGaveUp)

    def test_abort_between_attempts(self) -> None:
        self.host.abort = True
        launched, got = self.run_launches({NEW.folder})
        self.assertEqual(launched, [NEW.folder])
        self.assertIsInstance(got, RuntimeError)


class Waits(Base):
    def test_abort_stops_a_wait(self) -> None:
        self.host.abort = True
        with self.assertRaisesRegex(RuntimeError, "aborted while waiting for x"):
            self.ctl.wait_for("x", lambda: False, 60, 0)

    def test_launcher_stale_exit_is_the_bg3le_refusal(self) -> None:
        proc = mock.Mock(returncode=4, poll=lambda: 4)
        self.ctl.proc = proc
        self.host.state["game"] = {"launched": 1e12}  # just launched
        with self.assertRaises(G.Bg3leStale):
            self.ctl.wait_for("debug port", lambda: False, 60, 0)
        self.assertEqual(self.host.events[0][0], "bg3le_stale")

    def test_launcher_other_build_exit_is_a_refusal(self) -> None:
        (self.host.runtime / "launch-s1.out").write_text(
            "launch_game: REFUSING TO LAUNCH: installed buildid 26000000 is not the pinned 25605617; bg3le was "
            "verified on the pinned build only\n"
        )
        self.ctl.proc = mock.Mock(returncode=6, poll=lambda: 6)
        self.host.state["game"] = {"launched": 1e12, "stamp": "s1"}  # just launched
        with self.assertRaisesRegex(G.GameBuildRefused, r"^launcher refused: game build 26000000, pinned 25605617$"):
            self.ctl.wait_for("debug port", lambda: False, 60, 0)
        self.assertEqual(self.host.events, [("game_build_refused", {"why": "launcher refused: game build 26000000, "
                                                                           "pinned 25605617"})])  # fmt: skip
        self.assertEqual(self.host.statuses[0]["alert"]["kind"], "game_build_refused")
        self.assertIn("BG3AI_ALLOW_OTHER_BUILD=1", self.host.logs[0])
        self.assertNotIsInstance(G.GameBuildRefused("x"), G.GameDied)  # launch_and_load retries only deaths

    def test_launcher_other_build_exit_without_its_line(self) -> None:
        self.ctl.proc = mock.Mock(returncode=6, poll=lambda: 6)
        self.host.state["game"] = {"launched": 1e12, "stamp": "s2"}
        with self.assertRaisesRegex(G.GameBuildRefused, "launcher refused: another game build, see .*launch-s2.out"):
            self.ctl.wait_for("debug port", lambda: False, 60, 0)

    def test_other_launcher_exit_is_a_death(self) -> None:
        self.ctl.proc = mock.Mock(returncode=1, poll=lambda: 1)
        with self.assertRaisesRegex(G.GameDied, "status 1"):
            self.ctl.wait_for("debug port", lambda: False, 60, 0)

    def test_pred_true_returns(self) -> None:
        self.assertTrue(self.ctl.wait_for("x", lambda: True, 60, 0))


class Refusals(Base):
    def test_stale_bg3le_refused_loudly(self) -> None:
        with self.assertRaisesRegex(G.Bg3leStale, "missing 0009"):
            self.ctl.refuse_stale_bg3le(["missing 0009"])
        self.assertEqual(self.host.statuses[0], {"bg3le_stale": ["missing 0009"]})
        self.assertEqual(self.host.statuses[1]["alert"]["kind"], "bg3le_stale")
        self.assertIn("tools/build_bg3le.sh", self.host.logs[0])

    def test_current_bg3le_clears_the_status(self) -> None:
        self.ctl.refuse_stale_bg3le([])
        self.assertEqual(self.host.statuses, [{"bg3le_stale": None}])

    def test_steam_not_ready_never_launches(self) -> None:
        with (
            mock.patch.object(self.host, "steam_ready", lambda: (False, "online")),
            mock.patch.object(C.subprocess, "Popen") as popen,
        ):
            with self.assertRaises(G.SteamNotOffline):
                self.ctl.launch(None)
            popen.assert_not_called()
        self.assertEqual(self.host.events, [("steam_refused", {"why": "online"})])


class Oom(Base):
    JOURNAL = "1000.0 host systemd[1]: bg3ai-game-s1.scope: A process of this unit has been killed by the OOM killer.\n"

    def check(self, journal: str) -> str | None:
        self.host.state["game"] = {"stamp": "s1", "launched": 900.0}
        self.host.state["loaded_save"] = NEW.folder

        def user_journal(since: float) -> str:
            return journal

        with mock.patch.object(O, "user_journal", user_journal):
            return self.ctl.check_oom()

    def test_no_game_record_no_check(self) -> None:
        self.assertIsNone(self.ctl.check_oom())
        self.assertIsNone(self.host.state["oom_checked"])

    def test_oom_starts_a_streak_once_per_launch(self) -> None:
        self.assertIn("its scope bg3ai-game-s1.scope", self.check(self.JOURNAL) or "")
        self.assertEqual(self.host.state["oom_streak"]["n"], 1)
        self.assertEqual(self.host.events[0][0], "game_oom")
        self.assertIsNone(self.check(self.JOURNAL))  # the same launch is checked once
        self.assertEqual(self.host.state["oom_streak"]["n"], 1)

    def test_second_oom_on_the_same_save_blocks_it(self) -> None:
        self.host.state["oom_streak"] = {"save": NEW.folder, "n": O.OOM_SAVE_LIMIT - 1}
        self.check(self.JOURNAL)
        self.assertEqual(self.host.state["oom_blocked"], [NEW.folder])

    def test_no_oom_resets_the_streak(self) -> None:
        self.host.state["oom_streak"] = {"save": NEW.folder, "n": 1}
        self.assertIsNone(self.check(""))
        self.assertIsNone(self.host.state["oom_streak"])

    def test_a_ramwatch_kill_counts(self) -> None:
        (self.host.runtime / "ram_kills.jsonl").write_text('{"t": 950.0, "kind": "kill", "why": "rss 9000 MB"}\n')
        self.assertIn("ramwatch killed the game", self.check("") or "")


class Watch(Base):
    def test_resume_watch_from_the_record(self) -> None:
        self.ctl.resume_watch()
        self.assertIsNone(self.ctl.watch)
        self.host.state["game"] = {"stamp": "s1", "launched": 5.0}
        self.ctl.resume_watch()
        self.assertIsNotNone(self.ctl.watch)


if __name__ == "__main__":
    unittest.main()


class LaunchSwitches(Base):
    """The launch's switches go to <Script Extender>/BG3AI/switches.json for bg3se (no os.getenv in its Lua), written
    before the game starts from the same env the game gets; a kill removes the file (the mod then fails closed)."""

    def setUp(self) -> None:
        super().setUp()
        self.se = self.host.runtime / "se"
        (self.host.mod_live / "Mods").mkdir(parents=True)
        self.popen_env: dict[str, str] = {}
        self.seen_at_popen: Any = None
        self.stops: list[list[str]] = []  # Windows: `<launcher> stop`
        self.signals: list[tuple[int, int]] = []  # Linux: killpg / kill

        def popen(args: list[str], **kw: Any) -> Any:
            self.popen_env = kw["env"]
            f = SW.path(self.se)
            self.seen_at_popen = json.loads(f.read_text()) if f.exists() else None
            return mock.Mock(pid=4242, poll=lambda: None)

        patches: list[Any] = [
            mock.patch.dict(C.os.environ, {"BG3AI_SE_DIR": str(self.se), "BG3AI_ARENA": "1"}),
            mock.patch.object(C.subprocess, "Popen", popen),
            mock.patch.object(G, "foreign_bg3_pids", return_value=[]),
            mock.patch.object(G, "port_open", return_value=False),
            mock.patch.object(G, "pids_of_game", return_value=[]),
            mock.patch.object(G, "crash_reporter_pids", return_value=[]),
            mock.patch.object(G, "proc_start", return_value=1.0),
            mock.patch.object(C.display_env, "fill", return_value={}),
            mock.patch.object(C.display_env, "problem", return_value=None),
            mock.patch.object(SW, "used", return_value=True),  # the Windows launch (bg3se)
            # kill() on either platform's path, never a real process: Linux signals the group (pid 4242 here),
            # Windows runs `<launcher> stop` through subprocess.run, which would reach the Popen stub above
            mock.patch.object(C.subprocess, "run", self.run_cmd),
            mock.patch.object(C.os, "killpg", self.signal, create=True),  # absent on Windows
            mock.patch.object(C.os, "kill", self.signal),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, argv: list[str], **kw: Any) -> Any:
        self.stops.append(argv)
        return C.subprocess.CompletedProcess(argv, 0, "", "")

    def signal(self, pid: int, sig: int) -> None:
        self.signals.append((pid, sig))

    def test_written_before_the_launch_from_the_games_env(self) -> None:
        with mock.patch.object(self.host, "setup_env", lambda: {"BG3AI_SCENARIO_SETUP": "1"}):
            self.ctl.launch(None)
        stamp = self.popen_env["BG3AI_LAUNCH_STAMP"]
        self.assertEqual(self.seen_at_popen, {"switches": {"BG3AI_SCENARIO_SETUP": "1", "BG3AI_ARENA": "1"},
                                              "stamp": stamp})  # fmt: skip
        self.assertEqual(self.popen_env["BG3AI_SCENARIO_SETUP"], "1")  # bg3le keeps reading the env

    def test_a_launch_without_switches_overwrites_an_old_file(self) -> None:
        SW.write(self.se, {"BG3AI_SCENARIO_SETUP": "1"}, "old")
        with mock.patch.dict(C.os.environ, {"BG3AI_ARENA": ""}):
            del C.os.environ["BG3AI_ARENA"]
            self.ctl.launch(None)
        self.assertEqual(self.seen_at_popen["switches"], {})

    def test_a_kill_removes_the_file(self) -> None:
        self.ctl.launch(None)
        self.assertTrue(SW.path(self.se).exists())
        with mock.patch.object(C.time, "sleep", _no_sleep):
            self.ctl.kill()
        self.assertFalse(SW.path(self.se).exists())
        self.ctl.kill()  # none left: no error
        self.assertTrue(self.stops or self.signals)  # the stop went through the stubs, whichever platform's path


class LinuxLaunchWritesNothing(LaunchSwitches):
    """Linux (bg3le reads the env): no switch file written or removed, the SE folder exactly as before."""

    def setUp(self) -> None:
        super().setUp()
        p = mock.patch.object(SW, "used", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_written_before_the_launch_from_the_games_env(self) -> None:
        with mock.patch.object(self.host, "setup_env", lambda: {"BG3AI_SCENARIO_SETUP": "1"}):
            self.ctl.launch(None)
        self.assertIsNone(self.seen_at_popen)
        self.assertEqual(self.popen_env["BG3AI_SCENARIO_SETUP"], "1")
        self.assertFalse(self.se.exists())

    def test_a_launch_without_switches_overwrites_an_old_file(self) -> None:
        SW.write(self.se, {"BG3AI_SCENARIO_SETUP": "1"}, "old")  # someone else's file: left alone
        self.ctl.launch(None)
        self.assertEqual(self.seen_at_popen["stamp"], "old")

    def test_a_kill_removes_the_file(self) -> None:
        SW.write(self.se, {}, "old")
        self.ctl.launch(None)
        with mock.patch.object(C.time, "sleep", _no_sleep):
            self.ctl.kill()
        self.assertTrue(SW.path(self.se).exists())


class StaleSwitchFile(Base):
    """A switch file an earlier harness left (crash, kill, a game that exited by itself) goes when a controller starts
    and when the process exits, unless a game of this harness still runs (a resumed game re-reads it on a load)."""

    def setUp(self) -> None:
        super().setUp()
        self.se = self.host.runtime / "se"
        self.games: list[int] = []
        self.at_exit: list[Any] = []
        for p in (
            mock.patch.dict(C.os.environ, {"BG3AI_SE_DIR": str(self.se)}),
            mock.patch.object(SW, "used", return_value=True),
            mock.patch.object(G, "pids_of_game", lambda: self.games),
            mock.patch.object(C.atexit, "register", self.at_exit.append),
        ):
            p.start()
            self.addCleanup(p.stop)
        SW.write(self.se, {"BG3AI_SCENARIO_SETUP": "1"}, "old")

    def test_a_controller_start_removes_a_stale_file(self) -> None:
        C.GameController(self.host)
        self.assertFalse(SW.path(self.se).exists())

    def test_the_exit_removes_the_file_once_the_game_is_gone(self) -> None:
        self.games = [4242]
        ctl = C.GameController(self.host)
        self.assertTrue(SW.path(self.se).exists())  # our game still runs: it keeps its switches
        self.assertEqual(self.at_exit, [ctl.clear_stale_switches])
        self.games = []
        self.at_exit[0]()
        self.assertFalse(SW.path(self.se).exists())

    def test_no_file_means_no_process_lookup(self) -> None:
        # Windows' lookup runs tasklist: runner/test_play_saves fakes Popen and met it in every Runner it built
        SW.clear(self.se)
        with mock.patch.object(G, "pids_of_game", side_effect=AssertionError("a process lookup without a switch file")):
            C.GameController(self.host).clear_stale_switches()

    def test_linux_leaves_the_folder_alone(self) -> None:
        with mock.patch.object(SW, "used", return_value=False):
            C.GameController(self.host).clear_stale_switches()
        self.assertTrue(SW.path(self.se).exists())


class SwitchFile(unittest.TestCase):
    def test_used_on_windows_only(self) -> None:
        with mock.patch.object(SW.sys, "platform", "linux"):
            self.assertFalse(SW.used())
        with mock.patch.object(SW.sys, "platform", "win32"):
            self.assertTrue(SW.used())

    def test_only_the_mods_switches_and_atomic(self) -> None:
        se = Path(tempfile.mkdtemp(prefix="bg3ai-sw-"))
        got = SW.write(se, {"BG3AI_STATUS_LOG": "1", "PATH": "/bin", "BG3AI_LAUNCH_STAMP": "s"}, "s")
        self.assertEqual(got, {"BG3AI_STATUS_LOG": "1"})
        self.assertEqual(json.loads((se / "BG3AI" / "switches.json").read_text()),
                         {"switches": {"BG3AI_STATUS_LOG": "1"}, "stamp": "s"})  # fmt: skip
        self.assertEqual(sorted(p.name for p in (se / "BG3AI").iterdir()), ["switches.json"])  # no .tmp left
        SW.clear(se)
        SW.clear(se)
        self.assertFalse((se / "BG3AI" / "switches.json").exists())

    def test_the_mods_names_and_path(self) -> None:
        mod = Path(__file__).resolve().parents[3] / "mod/Mods/BG3AI/ScriptExtender/Lua"
        self.assertIn(f'W.FILE = "{SW.FILE}"', (mod / "Shared/Switches.lua").read_text())
        read = "\n".join(p.read_text() for p in mod.rglob("*.lua"))
        for name in SW.NAMES:
            self.assertIn(f'"{name}"', read)
