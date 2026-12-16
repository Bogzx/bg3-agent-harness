"""bg3harness.game.winlaunch (the Windows launcher) on Linux with a fake WinOps and a fake game tree: the
pre-checks and their exit codes, the scheduled-task and direct starts, the pid record, the clean stop that only
touches the pid it started. Nothing real starts."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import NoReturn
from unittest import mock

from bg3harness.game import winlaunch as W  # noqa: N812

PIN_SE = {"UpdateChannel": "Release", "TargetVersion": "33.0.0.0", "DisableUpdates": True}
SETTINGS = {"EnableLuaDebugger": True, "SendCrashReports": False}
MODSETTINGS = f'<save><node id="ModuleShortDesc"><attribute id="UUID" value="{W.MOD_UUID}"/></node></save>'


class FakeOps:
    """A Windows that starts a bg3.exe when the task (or the direct spawn) runs, and stops it on WM_CLOSE."""

    def __init__(self) -> None:
        self.t = 1_000_000.0
        self.procs: dict[int, W.Proc] = {4: W.Proc(4, "System", 0.0), 900: W.Proc(900, "explorer.exe", 1.0)}
        self.exited: dict[int, int] = {}
        self.calls: list[list[str]] = []
        self.spawned: list[tuple[list[str], Path, dict[str, str]]] = []
        self.port = False
        self.port_after: float | None = None  # the port opens this many s after the game starts
        self.sid = 1
        self.start_exe = "bg3.exe"  # what a start produces ("LariLauncher.exe": Steam relaunched it)
        self.honours_close = True
        self.closed: list[int] = []
        self.terminated: list[int] = []
        self.started_at: float | None = None
        self.next_pid = 5000
        self.acct: str | None = None  # the token's account (None: the env's names are used)

    def _start_game(self) -> None:
        pid = self.next_pid
        self.next_pid += 1
        self.procs[pid] = W.Proc(pid, self.start_exe, self.t + 1)
        self.started_at = self.t

    def processes(self, names: Collection[str]) -> list[W.Proc]:
        return [p for pid, p in self.procs.items() if pid not in self.exited and p.name.lower() in names]

    def wait(self, pid: int, timeout: float | None) -> int | None:
        if pid in self.exited or pid not in self.procs:
            return self.exited.get(pid, 0)
        self.t += timeout or 0
        return None

    def close_windows(self, pid: int) -> int:
        self.closed.append(pid)
        if self.honours_close:
            self.exited[pid] = 0
        return 1

    def terminate(self, pid: int, code: int = 1) -> bool:
        self.terminated.append(pid)
        self.exited[pid] = code
        return True

    def run(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if list(argv[:2]) == ["schtasks", "/Run"]:
            self._start_game()
        return subprocess.CompletedProcess(list(argv), 0, "SUCCESS", "")

    def spawn(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
        self.spawned.append((list(argv), cwd, dict(env)))
        self._start_game()
        return 1

    def port_open(self, port: int) -> bool:
        if self.port_after is not None and self.started_at is not None:
            return self.t - self.started_at >= self.port_after
        return self.port

    def session_id(self) -> int | None:
        return self.sid

    def account(self) -> str | None:
        return self.acct

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def same_build(_: Path) -> tuple[int, str]:
    return 0, "installed buildid 25605617 = the pin"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.game = self.tmp / "Baldurs Gate 3"
        self.bin = self.game / "bin"
        self.bin.mkdir(parents=True)
        (self.bin / "bg3.exe").write_bytes(b"MZ")
        (self.bin / "DWrite.dll").write_bytes(b"MZ")
        self.write_json(self.bin / "ScriptExtenderUpdaterConfig.json", PIN_SE)
        self.write_json(self.bin / "ScriptExtenderSettings.json", SETTINGS)
        self.profile = self.tmp / "profile"
        (self.profile / "Mods").mkdir(parents=True)
        self.mod = self.tmp / "mod-live"  # the tree the runner passes as --mod-path (its mod pin hashes it)
        (self.mod / "Mods" / "BG3AI").mkdir(parents=True)
        (self.mod / "Mods" / "BG3AI" / "meta.lsx").write_bytes(b"<save/>\n")
        self.install_pak("BG3AI.pak", self.mod)
        (self.profile / "PlayerProfiles" / "Public").mkdir(parents=True)
        (self.profile / "PlayerProfiles" / "Public" / "modsettings.lsx").write_text(MODSETTINGS)
        self.runtime = self.tmp / "runtime"
        self.runtime.mkdir()
        self.env = {"BG3_DIR": str(self.game), "BG3AI_PROFILE_DIR": str(self.profile),
                    "BG3AI_RUNTIME": str(self.runtime), "BG3AI_LAUNCH_STAMP": "20261203-200000",
                    "USERNAME": "player", "USERDOMAIN": "GAMEPC"}  # fmt: skip
        self.ops = FakeOps()
        self.out: list[str] = []

    @staticmethod
    def write_json(p: Path, d: object) -> None:
        p.write_text(json.dumps(d))

    def install_pak(self, name: str, tree: Path, data: bytes = b"LSPK") -> Path:
        """A pak and the build record tools/install_mod.py writes beside it (built from tree)."""
        pak = self.profile / "Mods" / name
        pak.write_bytes(data)
        self.write_json(pak.with_name(name + ".json"), {"mod_sha1": W.mod_digest(tree),
                                                        "pak_sha256": hashlib.sha256(data).hexdigest()})  # fmt: skip
        return pak

    def run_launch(self, *argv: str, build: W.BuildCheck = same_build, **env: str) -> int:
        if argv[:1] != ("stop",) and "--mod-path" not in argv:
            argv = ("--mod-path", str(self.mod), *argv)
        return W.run(list(argv), {**self.env, **env}, self.ops, build, self.out.append)

    def said(self, text: str) -> bool:
        return any(text in line for line in self.out)


class Prechecks(Base):
    def test_linux_build_in_bin_is_named(self) -> None:
        (self.bin / "bg3.exe").unlink()
        (self.bin / "bg3").write_bytes(b"\x7fELF")
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("the Linux build"), self.out)

    def test_dx11_renderer_needs_its_exe(self) -> None:
        self.assertEqual(self.run_launch("--renderer", "dx11"), W.EXIT_ERROR)
        self.assertTrue(self.said("bg3_dx11.exe"), self.out)

    def test_no_extender_is_exit_4_even_dry_run(self) -> None:
        (self.bin / "DWrite.dll").unlink()
        self.assertEqual(self.run_launch("--dry-run"), W.EXIT_STALE_SE)
        self.assertTrue(self.said("DWrite.dll"))

    def test_unpinned_extender_is_exit_4_unless_allowed(self) -> None:
        self.write_json(self.bin / "ScriptExtenderUpdaterConfig.json", {"UpdateChannel": "Release"})
        self.assertEqual(self.run_launch(), W.EXIT_STALE_SE)
        self.assertTrue(self.said("not pinned"))
        self.out.clear()
        self.assertEqual(self.run_launch("--dry-run", BG3AI_ALLOW_UNPINNED_SE="1"), 0)
        self.assertTrue(self.said("unpinned script extender"))

    def test_digest_pin_counts_and_updates_on_warns(self) -> None:
        self.write_json(self.bin / "ScriptExtenderUpdaterConfig.json", {"TargetResourceDigest": "ab12"})
        self.assertEqual(self.run_launch("--dry-run"), 0)
        self.assertTrue(self.said("DisableUpdates is not true"))

    def test_debugger_off_or_other_port_refused(self) -> None:
        self.write_json(self.bin / "ScriptExtenderSettings.json", {"EnableLuaDebugger": False})
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("EnableLuaDebugger is not true"))
        self.write_json(self.bin / "ScriptExtenderSettings.json", {"EnableLuaDebugger": True, "LuaDebuggerPort": 9000})
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("LuaDebuggerPort is 9000"))

    def test_crash_reports_warn(self) -> None:
        self.write_json(self.bin / "ScriptExtenderSettings.json", {"EnableLuaDebugger": True})
        self.assertEqual(self.run_launch("--dry-run"), 0)
        self.assertTrue(self.said("SendCrashReports is not false"))

    def test_mod_pak_and_modsettings_required(self) -> None:
        (self.profile / "Mods" / "BG3AI.pak").unlink()
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("no BG3AI*.pak"))
        self.install_pak("BG3AI_v1.pak", self.mod)
        (self.profile / "PlayerProfiles" / "Public" / "modsettings.lsx").write_text("<save/>")
        self.out.clear()
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("not enabled"))
        self.assertFalse(self.said("no BG3AI*.pak"))

    def test_first_start_without_the_mod_until_the_game_wrote_modsettings(self) -> None:
        # Windows walk 1216: Larian's launcher (Steam's start) needs the .NET 6 Desktop Runtime; without it the game
        # never ran, so no modsettings.lsx: install_mod.py refused for that and winlaunch refused for the missing mod
        settings = self.profile / "PlayerProfiles" / "Public" / "modsettings.lsx"
        settings.unlink()
        (self.profile / "Mods" / "BG3AI.pak").unlink()
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("--first-start"), self.out)  # the refusal names the way out
        self.out.clear()
        self.assertEqual(self.run_launch("--first-start", "--dry-run"), 0)
        self.assertTrue(self.said("first start without the mod"), self.out)
        self.assertFalse(self.said("our mod is not"), self.out)
        settings.write_text(MODSETTINGS)  # the game wrote it: the mod is installed next, and no start goes without it
        self.out.clear()
        self.assertEqual(self.run_launch("--first-start"), W.EXIT_ERROR)
        self.assertTrue(self.said("already exists"), self.out)
        self.assertTrue(self.said("tools/install_mod.py"), self.out)

    def test_more_than_one_mod_pak_refused(self) -> None:
        # live box 2026-12-03: BG3AI-wl-ng.pak and BG3AI-h9c-<sha>.pak beside each other, one module UUID
        self.install_pak("BG3AI-h9c.pak", self.mod)
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("2 BG3AI paks in"), self.out)
        self.assertTrue(self.said("BG3AI-h9c.pak, BG3AI.pak"), self.out)

    def test_pak_must_be_built_from_the_mod_tree(self) -> None:
        pak = self.profile / "Mods" / "BG3AI.pak"
        record = pak.with_name("BG3AI.pak.json")
        self.assertEqual(self.run_launch("--dry-run"), 0, self.out)
        (self.mod / "Mods" / "BG3AI" / "meta.lsx").write_bytes(b"<save version='2'/>\n")  # mod/ moved on
        self.assertEqual(self.run_launch("--dry-run"), W.EXIT_STALE_SE)
        self.assertTrue(self.said("was built from another mod tree"), self.out)
        self.install_pak("BG3AI.pak", self.mod)  # rebuilt
        self.out.clear()
        self.assertEqual(self.run_launch("--dry-run"), 0, self.out)
        pak.write_bytes(b"LSPK by hand")  # replaced without install_mod
        self.assertEqual(self.run_launch("--dry-run"), W.EXIT_STALE_SE)
        self.assertTrue(self.said("is not the pak its record"), self.out)
        record.unlink()
        self.out.clear()
        self.assertEqual(self.run_launch("--dry-run"), W.EXIT_STALE_SE)
        self.assertTrue(self.said("has no build record BG3AI.pak.json"), self.out)

    def test_without_mod_path_the_checkouts_mod_tree_is_compared(self) -> None:
        with mock.patch.object(W, "REPO", self.tmp / "checkout"):
            self.assertEqual(self.run_launch("--dry-run", "--mod-path", ""), W.EXIT_STALE_SE)
            self.assertTrue(self.said(str(self.tmp / "checkout" / "mod")), self.out)

    def test_other_build_is_exit_6_unless_allowed(self) -> None:
        def other(_: Path) -> tuple[int, str]:
            return 1, "installed buildid 26000000 is not the pinned 25605617"

        self.assertEqual(self.run_launch("--dry-run", build=other), W.EXIT_OTHER_BUILD)
        self.assertTrue(self.said("26000000"))
        self.out.clear()
        self.assertEqual(self.run_launch("--dry-run", build=other, BG3AI_ALLOW_OTHER_BUILD="1"), 0)
        self.assertTrue(self.said("ANOTHER GAME BUILD"))

    def test_unknown_build_only_warns(self) -> None:
        self.assertEqual(self.run_launch("--dry-run", build=lambda _: (3, "no buildid in the manifest")), 0)
        self.assertTrue(self.said("no buildid"))

    def test_running_bg3_is_never_touched(self) -> None:
        self.ops.procs[77] = W.Proc(77, "bg3_dx11.exe", 5.0)
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("already running (pid 77)"))
        self.assertEqual(self.ops.closed + self.ops.terminated, [])

    def test_port_taken_refused(self) -> None:
        self.ops.port = True
        self.assertEqual(self.run_launch(), W.EXIT_ERROR)
        self.assertTrue(self.said("port 9998 is already in use"))

    def test_load_save_game_is_refused(self) -> None:
        # QA Q4-06: -loadSaveGame drops BG3AI under bg3se (F-live W27: only a load from the main menu keeps it), and
        # docs/WINDOWS.md says never to use it; the launcher offered it as --load without a word.
        # a refused launch must start nothing: fail at once instead of looping in the fake launch wait
        def started(*_args: object) -> NoReturn:
            self.fail("a refused launch started something")

        self.ops.spawn = started  # type: ignore[method-assign]
        self.ops.run = started  # type: ignore[method-assign]
        for argv in (["--load", "Claude-1__AutoSave_3"], ["--", "-loadSaveGame", "Claude-1__AutoSave_3"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_launch("--via", "direct", *argv), W.EXIT_ERROR)
                self.assertTrue(self.said("load the save from the main menu"), self.out)
                self.assertEqual((self.ops.calls, self.ops.spawned), ([], []))

    def test_dry_run_warns_on_soft_errors_and_starts_nothing(self) -> None:
        (self.profile / "Mods" / "BG3AI.pak").unlink()
        self.assertEqual(self.run_launch("--dry-run", "--via", "direct"), 0)
        self.assertTrue(self.said("warning (dry run)"))
        self.assertEqual((self.ops.calls, self.ops.spawned), ([], []))


class Starting(Base):
    def test_task_start_records_pid_and_follows_the_game(self) -> None:
        self.ops.port_after = 3.0
        self.ops.honours_close = True
        # the game exits by itself once the port is up: fake it by an exit status after a few polls
        real_wait = self.ops.wait

        def wait(pid: int, timeout: float | None) -> int | None:
            if self.ops.started_at is not None and self.ops.t - self.ops.started_at > 10:
                self.ops.exited.setdefault(pid, 7)
            return real_wait(pid, timeout)

        self.ops.wait = wait  # type: ignore[method-assign]
        rc = self.run_launch("--env", "BG3AI_ARENA=1", "--via", "task")
        self.assertEqual(rc, 7, self.out)
        create, run_, delete = self.ops.calls
        self.assertEqual(create[:5], ["schtasks", "/Create", "/F", "/TN", "bg3ai-launch-20261203-200000"])
        self.assertIn("/IT", create)
        self.assertEqual(create[-2:], ["/RU", "GAMEPC\\player"])
        self.assertEqual(run_, ["schtasks", "/Run", "/TN", "bg3ai-launch-20261203-200000"])
        self.assertEqual(delete, ["schtasks", "/Delete", "/TN", "bg3ai-launch-20261203-200000", "/F"])
        cmd = (self.runtime / "launch-20261203-200000.cmd").read_text()
        self.assertIn('set "SteamAppId=1086940"', cmd)
        self.assertIn('set "BG3AI_GAME_STAMP=20261203-200000"', cmd)
        self.assertIn('set "BG3AI_ARENA=1"', cmd)
        self.assertNotIn("-loadSaveGame", cmd)
        self.assertTrue((self.runtime / "launch-20261203-200000.cmd").read_bytes().endswith(b"\r\n"))
        rec = json.loads((self.runtime / "game-current.json").read_text())
        self.assertEqual((rec["pid"], rec["exe"], rec["via"]), (5000, "bg3.exe", "task"))
        self.assertEqual((self.runtime / "game.pid").read_text().strip(), "5000")
        self.assertTrue(self.said("debugger listening on 127.0.0.1:9998"))

    def test_ssh_or_session_0_means_task(self) -> None:
        self.assertTrue(W.want_task("auto", {"SSH_CONNECTION": "1 2 3 4"}, self.ops))
        self.ops.sid = 0
        self.assertTrue(W.want_task("auto", {}, self.ops))
        self.ops.sid = 1
        self.assertFalse(W.want_task("auto", {}, self.ops))
        self.assertFalse(W.want_task("direct", {"SSH_CONNECTION": "x"}, self.ops))

    def test_direct_start_passes_env_and_cwd(self) -> None:
        self.ops.honours_close = True
        real_wait = self.ops.wait

        def wait(pid: int, timeout: float | None) -> int | None:
            self.ops.exited.setdefault(pid, 0)
            return real_wait(pid, timeout)

        self.ops.wait = wait  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("--via", "direct", "--continue", "--renderer", "vulkan"), 0)
        ((argv, cwd, env),) = self.ops.spawned
        self.assertEqual(argv, [str(self.bin / "bg3.exe"), "-continueGame"])
        self.assertEqual(cwd, self.bin)
        self.assertEqual((env["SteamAppId"], env["SteamGameId"]), ("1086940", "1086940"))
        self.assertEqual(self.ops.calls, [])

    def test_schtasks_failure_is_exit_5(self) -> None:
        def failing(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            self.ops.calls.append(list(argv))
            return subprocess.CompletedProcess(list(argv), 1, "", "ERROR: Access is denied.")

        self.ops.run = failing  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("--via", "task"), W.EXIT_NO_SESSION)
        self.assertTrue(self.said("Access is denied"))

    def test_steam_relaunch_through_launcher_is_named(self) -> None:
        self.ops.start_exe = "LariLauncher.exe"
        self.assertEqual(self.run_launch("--via", "task"), W.EXIT_ERROR)
        self.assertTrue(self.said("Larian's launcher started instead"), self.out)
        self.assertEqual(self.ops.calls[-1][:2], ["schtasks", "/Delete"])  # the task never stays behind

    def test_stale_sanity_dir_removed(self) -> None:
        sanity = self.profile / "ModCrashSanityCheck"
        (sanity / "sub").mkdir(parents=True)
        (sanity / "sub" / "x").write_text("1")
        self.ops.start_exe = "nothing.exe"
        when = time.mktime((2026, 12, 4, 4, 18, 7, 0, 0, -1))
        for p in (sanity / "sub" / "x", sanity / "sub", sanity):
            os.utime(p, (when, when))
        self.run_launch("--via", "direct")
        self.assertFalse(sanity.exists())
        self.assertTrue(self.said(f"removed {sanity} (last written 2026-12-04 04:18:07)"), self.out)


class Stopping(Base):
    def rec(self, pid: int = 5000, ct: float = 50.0) -> dict[str, object]:
        return {"pid": pid, "create_time": ct, "exe": "bg3.exe"}

    def test_graceful_close(self) -> None:
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        self.assertEqual(W.stop_game(self.ops, self.rec(), 20, self.out.append), 0)
        self.assertEqual((self.ops.closed, self.ops.terminated), ([5000], []))

    def test_terminate_after_grace(self) -> None:
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        self.ops.honours_close = False
        self.assertEqual(W.stop_game(self.ops, self.rec(), 20, self.out.append), 1)
        self.assertEqual(self.ops.terminated, [5000])

    def test_reused_pid_or_other_exe_never_signalled(self) -> None:
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 999.0)  # another process got the pid
        self.assertIsNone(W.stop_game(self.ops, self.rec(), 20, self.out.append))
        self.ops.procs[5000] = W.Proc(5000, "notepad.exe", 50.0)
        self.assertIsNone(W.stop_game(self.ops, self.rec(), 20, self.out.append))
        self.assertEqual(self.ops.closed + self.ops.terminated, [])

    def test_stop_command_uses_the_record(self) -> None:
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        (self.runtime / "game-current.json").write_text(json.dumps(self.rec()))
        self.assertEqual(self.run_launch("stop"), 0)
        self.assertEqual(self.ops.closed, [5000])

    def test_a_ctrl_c_exit_is_named_not_a_bare_number(self) -> None:
        # QA Q1-18: "game exited (status 3221225786)" after a clean stop read as a crash code
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        (self.runtime / "game-current.json").write_text(json.dumps(self.rec()))

        def close_windows(pid: int) -> int:
            self.ops.closed.append(pid)
            self.ops.exited[pid] = 0xC000013A
            return 1

        self.ops.close_windows = close_windows  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("stop"), 0)
        self.assertTrue(self.said("game exited (status 0xC000013A, STATUS_CONTROL_C_EXIT: closed by a Ctrl-C or close "
                                  "event, not a crash)"), self.out)  # fmt: skip
        self.assertFalse(self.said("3221225786"))
        self.assertEqual(W.exit_status(0), "status 0")
        self.assertEqual(W.exit_status(1), "status 1")
        self.assertEqual(W.exit_status(-1073741819), "status 0xC0000005, STATUS_ACCESS_VIOLATION: a crash")  # signed
        self.assertEqual(W.exit_status(0xC0000142), "status 0xC0000142")  # unnamed: hex only

    def test_stop_from_ssh_closes_through_an_interactive_task(self) -> None:
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        (self.runtime / "game-current.json").write_text(json.dumps(self.rec()))
        real_run = self.ops.run

        def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            # the task's `taskkill /PID` closes the game as WM_CLOSE does
            r = real_run(argv)
            if list(argv[:2]) == ["schtasks", "/Run"] and argv[3] == "bg3ai-stop-5000":
                self.ops.exited[5000] = 0
            return r

        self.ops.run = run  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("stop", SSH_CONNECTION="10.0.0.2 1 10.0.0.1 22"), 0)
        create, run_, delete = self.ops.calls
        self.assertEqual(create[create.index("/TR") + 1], "taskkill /PID 5000")
        self.assertIn("/IT", create)
        self.assertEqual((run_[:2], delete[:2]), (["schtasks", "/Run"], ["schtasks", "/Delete"]))
        self.assertEqual((self.ops.closed, self.ops.terminated), ([], []))

    def test_the_tasks_run_as_the_tokens_account_not_ssh_s_workgroup(self) -> None:
        # QA Q1-11: from OpenSSH %USERDOMAIN% is WORKGROUP; schtasks /RU WORKGROUP\admin fails ("No mapping between
        # account names and security IDs was done"). The token says MY-GAMING-PC\admin.
        self.ops.acct = "MY-GAMING-PC\\admin"
        env = {"USERDOMAIN": "WORKGROUP", "USERNAME": "admin"}
        self.assertEqual(W.task_user(env, self.ops.account()), "MY-GAMING-PC\\admin")
        self.assertEqual(W.task_user(env), "WORKGROUP\\admin")  # no token name: the env's, as before
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        W.close_via_task(self.ops, 5000, env)
        create = self.ops.calls[0]
        self.assertEqual(create[create.index("/RU") + 1], "MY-GAMING-PC\\admin")

    def test_a_stop_task_that_fails_refuses_with_schtasks_error_and_never_terminates(self) -> None:
        # QA Q1-29: from ssh the task failed (WORKGROUP\\admin), the stop fell to TerminateProcess and left
        # ModCrashSanityCheck behind (the next start loaded no mods)
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        (self.runtime / "game-current.json").write_text(json.dumps(self.rec()))

        def failing(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            self.ops.calls.append(list(argv))
            err = "ERROR: No mapping between account names and security IDs was done."
            return subprocess.CompletedProcess(list(argv), 1, "", err)

        self.ops.run = failing  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("stop", SSH_CONNECTION="10.0.0.2 1 10.0.0.1 22"), W.EXIT_ERROR)
        self.assertEqual(self.ops.terminated, [])
        self.assertTrue(self.said("schtasks failed (1): ERROR: No mapping between account names"), self.out)
        self.assertTrue(self.said("run `python -m bg3harness.game.winlaunch stop` from a terminal on the desktop"))
        self.assertEqual(self.ops.calls[-1][:2], ["schtasks", "/Delete"])

    def left_sanity(self) -> Path:
        """The folder the game creates at start and removes only once the main menu has loaded the mods."""
        sanity = self.profile / "ModCrashSanityCheck"
        sanity.mkdir()
        return sanity

    def test_a_stop_removes_the_sanity_folder_the_game_left(self) -> None:
        # QA round 2 Q1r2-01: a clean stop at the title screen left ModCrashSanityCheck (the next Steam start: no mods)
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        (self.runtime / "game-current.json").write_text(json.dumps(self.rec()))
        sanity = self.left_sanity()
        self.assertEqual(self.run_launch("stop"), 0)
        self.assertFalse(sanity.exists())
        self.assertTrue(self.said(f"removed {sanity} (last written "), self.out)
        self.assertTrue(self.said("the game left it at this stop"), self.out)

    def test_a_stop_that_stopped_nothing_leaves_the_folder(self) -> None:
        self.ops.procs[5000] = W.Proc(5000, "bg3.exe", 999.0)  # another process got the pid: not our game
        (self.runtime / "game-current.json").write_text(json.dumps(self.rec()))
        sanity = self.left_sanity()
        self.assertEqual(self.run_launch("stop"), 0)
        self.assertTrue(sanity.exists())

    def test_ctrl_c_stop_removes_the_sanity_folder(self) -> None:
        real_wait = self.ops.wait
        sanity = self.profile / "ModCrashSanityCheck"

        def wait(pid: int, timeout: float | None) -> int | None:
            if pid == 5000 and not self.ops.closed:
                sanity.mkdir(exist_ok=True)  # the game made it at start; still at the title screen
                raise KeyboardInterrupt
            return real_wait(pid, timeout)

        self.ops.wait = wait  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("--via", "direct"), 0)
        self.assertEqual(self.ops.closed, [5000])
        self.assertFalse(sanity.exists())
        self.assertTrue(self.said("the game left it at this stop"), self.out)

    def test_a_game_that_exits_by_itself_keeps_its_folder(self) -> None:
        # not our stop (a crash, or the player quit): the folder is the game's own signal, left for it and the next
        # start's log line
        real_wait = self.ops.wait
        sanity = self.profile / "ModCrashSanityCheck"

        def wait(pid: int, timeout: float | None) -> int | None:
            if pid == 5000:
                sanity.mkdir(exist_ok=True)
                self.ops.exited[5000] = 0xC0000005
            return real_wait(pid, timeout)

        self.ops.wait = wait  # type: ignore[method-assign]
        self.run_launch("--via", "direct")
        self.assertEqual(self.ops.closed, [])
        self.assertTrue(sanity.exists())

    def test_stop_without_record_is_a_no_op(self) -> None:
        self.assertEqual(self.run_launch("stop"), 0)
        self.assertTrue(self.said("nothing to stop"))

    def test_ctrl_c_while_waiting_closes_the_game(self) -> None:
        calls = [0]
        real_wait = self.ops.wait

        def wait(pid: int, timeout: float | None) -> int | None:
            calls[0] += 1
            if calls[0] == 3:
                raise KeyboardInterrupt
            return real_wait(pid, timeout)

        self.ops.port = False
        self.ops.wait = wait  # type: ignore[method-assign]
        self.assertEqual(self.run_launch("--via", "direct"), 0)
        self.assertEqual(self.ops.closed, [5000])
        self.assertTrue(self.said("stop requested"))

    def test_a_second_ctrl_c_doesnt_cut_the_stop_short(self) -> None:
        # the game ignores WM_CLOSE; a second Ctrl-C during the grace must not end the launcher before TerminateProcess
        self.ops.honours_close = False
        calls = [0]
        real_wait = self.ops.wait

        def wait(pid: int, timeout: float | None) -> int | None:
            calls[0] += 1
            if calls[0] == 3:
                raise KeyboardInterrupt
            if self.ops.closed and calls[0] == 4:  # the stop's grace wait: the user presses Ctrl-C again
                signal.raise_signal(signal.SIGINT)  # (os.kill(pid, SIGINT) is TerminateProcess on Windows)
            return real_wait(pid, timeout)

        self.ops.port = False
        self.ops.wait = wait  # type: ignore[method-assign]
        before = signal.getsignal(signal.SIGINT)
        try:
            rc = self.run_launch("--via", "direct")
        except KeyboardInterrupt:  # (caught: an escaping one would end the whole test session)
            self.fail("the second Ctrl-C ended the launcher during the stop")
        self.assertEqual(rc, 1)
        self.assertEqual((self.ops.closed, self.ops.terminated), ([5000], [5000]))
        self.assertIs(signal.getsignal(signal.SIGINT), before)


class Quoting(unittest.TestCase):
    def test_cmd_quote(self) -> None:
        self.assertEqual(W.cmd_quote("plain"), "plain")
        self.assertEqual(W.cmd_quote("a b"), '"a b"')
        self.assertEqual(W.cmd_quote("100%"), "100%%")
        self.assertEqual(W.cmd_quote("x&y"), '"x&y"')
        with self.assertRaises(W.LaunchError):
            W.cmd_quote('a"b')

    def test_wrapper_refuses_bad_env(self) -> None:
        with self.assertRaises(W.LaunchError):
            W.wrapper_cmd(Path("C:/g/bin"), "bg3.exe", [], {"A B": "1"})

    def test_harness_pids_is_the_recorded_game_while_it_is_that_process(self) -> None:
        runtime = Path(tempfile.mkdtemp(prefix="bg3ai-wl-"))
        env = {"BG3AI_RUNTIME": str(runtime)}
        ops = FakeOps()
        self.assertEqual(W.harness_pids(env, ops), [])  # no record
        (runtime / "game-current.json").write_text(json.dumps({"pid": 5000, "exe": "bg3.exe", "create_time": 50.0}))
        self.assertEqual(W.harness_pids(env, ops), [])  # not running
        ops.procs[5000] = W.Proc(5000, "bg3.exe", 50.0)
        self.assertEqual(W.harness_pids(env, ops), [5000])
        ops.procs[5000] = W.Proc(5000, "bg3.exe", 999.0)  # the pid now belongs to another bg3
        self.assertEqual(W.harness_pids(env, ops), [])

    def test_win32ops_lists_the_named_processes_through_hostos(self) -> None:
        listed = {"bg3.exe": [(5000, 900)], "bg3_dx11.exe": [(5001, 10)]}
        created = {5000: int((1_800_000_000 + W.FILETIME_EPOCH_S) * 1e7), 5001: None}  # 5001 exited since the list
        ops = W.Win32Ops.__new__(W.Win32Ops)  # no bg3ai.win32 on Linux

        def listing(names: Sequence[str]) -> list[tuple[int, int]]:
            return listed[names[0]]

        with mock.patch.object(W.hostos, "windows_processes", listing), \
                mock.patch.object(W.hostos, "start_time", created.get):  # fmt: skip
            self.assertEqual(ops.processes(["bg3.exe", "bg3_dx11.exe"]),
                             [W.Proc(5000, "bg3.exe", 1_800_000_000.0), W.Proc(5001, "bg3_dx11.exe", 0.0)])  # fmt: skip

    def test_win32ops_reads_a_console_tools_code_page_output(self) -> None:
        ops = W.Win32Ops.__new__(W.Win32Ops)  # no bg3ai.win32 on Linux
        oem = "import sys; sys.stdout.buffer.write(b'Fehler: Zugriff verweigert \\x8e')"  # cp850's Ä: not UTF-8
        r = ops.run([sys.executable, "-c", oem])
        self.assertEqual((r.returncode, r.stdout), (0, "Fehler: Zugriff verweigert \ufffd"))

    def test_launch_script_per_platform(self) -> None:
        repo = Path("/r")
        self.assertEqual(W.launch_script(repo, "linux"), repo / "runner" / "launch_game.sh")
        self.assertEqual(W.launch_script(repo, "win32", Path("C:/Repo/bg3-ai/.venv/Scripts")),
                         Path("C:/Repo/bg3-ai/.venv/Scripts/bg3harness-winlaunch.exe"))  # fmt: skip

    def test_runner_and_host_use_it(self) -> None:
        from bg3harness.game.host import AppHost
        from bg3harness.runner import env as renv

        self.assertEqual(renv.LAUNCH_SH, W.launch_script(renv.REPO))
        self.assertEqual(AppHost(Path("/rt"), Path("/r")).launch_sh, W.launch_script(Path("/r")))

    @unittest.skipIf(sys.platform == "win32", "off Windows only (on Windows the calls are real)")
    def test_win32ops_refuses_off_windows(self) -> None:
        with self.assertRaises(OSError):
            W.Win32Ops().wait(1, 0)


if __name__ == "__main__":
    unittest.main()
