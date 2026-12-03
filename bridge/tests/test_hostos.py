"""hostos file locks: the POSIX backend across two processes, the Windows backend against a fake msvcrt."""

import os
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path
from unittest import mock

from bg3ai import hostos

BRIDGE_SRC = str(Path(__file__).resolve().parents[1] / "src")


@unittest.skipIf(hostos.WINDOWS, "POSIX backend")
class PosixLock(unittest.TestCase):
    def test_a_lock_held_by_another_process_refuses_then_frees(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.lock"
            holder = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    textwrap.dedent(f"""
                    import sys
                    sys.path.insert(0, {BRIDGE_SRC!r})
                    from bg3ai import hostos
                    f = open({str(path)!r}, "a")
                    hostos.lock(f, blocking=False)
                    print("held", flush=True)
                    sys.stdin.readline()
                    hostos.unlock(f)
                    print("free", flush=True)
                    sys.stdin.readline()
                """),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            assert holder.stdin and holder.stdout
            self.addCleanup(holder.wait)
            self.addCleanup(holder.stdin.close)
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with open(path, "a") as f:
                with self.assertRaises(BlockingIOError):
                    hostos.lock(f, blocking=False)
                holder.stdin.write("\n")
                holder.stdin.flush()
                self.assertEqual(holder.stdout.readline().strip(), "free")
                hostos.lock(f, blocking=False)  # the holder unlocked but is still alive: the lock is ours now
                hostos.unlock(f)

    def test_takes_a_descriptor_too(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.lock"
            fd = os.open(path, os.O_CREAT | os.O_RDWR)
            self.addCleanup(os.close, fd)
            hostos.lock(fd)
            with open(path, "a") as other, self.assertRaises(BlockingIOError):
                hostos.lock(other, blocking=False)
            hostos.unlock(fd)
            with open(path, "a") as other:
                hostos.lock(other, blocking=False)


class FakeMsvcrt:
    LK_UNLCK, LK_LOCK, LK_NBLCK = 0, 1, 2

    def __init__(self, busy: int = 0):
        self.calls: list[tuple[int, int, int]] = []  # (mode, nbytes, file position during the call)
        self.busy = busy  # this many LK_NBLCK calls fail as if another handle held the lock

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        self.calls.append((mode, nbytes, os.lseek(fd, 0, os.SEEK_CUR)))
        if mode == self.LK_NBLCK and self.busy:
            self.busy -= 1
            raise PermissionError(13, "Permission denied")


class WindowsLock(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.f = open(Path(d.name) / "x.lock", "w+")  # noqa: SIM115 - closed by addCleanup
        self.addCleanup(self.f.close)
        self.f.write("1234")
        self.f.flush()
        self.sleeps: list[float] = []
        self.backend = hostos._Windows(sleep=self.sleeps.append)
        self.enterContext(mock.patch.object(hostos, "_backend", self.backend))

    def use(self, fake: FakeMsvcrt) -> FakeMsvcrt:
        self.enterContext(
            mock.patch.dict(
                sys.modules,
                {
                    "msvcrt": types.SimpleNamespace(
                        LK_UNLCK=fake.LK_UNLCK, LK_LOCK=fake.LK_LOCK, LK_NBLCK=fake.LK_NBLCK, locking=fake.locking
                    )
                },
            )
        )
        return fake

    def test_locks_one_byte_past_the_content_and_puts_the_position_back(self):
        fake = self.use(FakeMsvcrt())
        hostos.lock(self.f, blocking=False)
        hostos.unlock(self.f)
        self.assertEqual(fake.calls, [(fake.LK_NBLCK, 1, hostos.LOCK_OFFSET), (fake.LK_UNLCK, 1, hostos.LOCK_OFFSET)])
        self.assertEqual(os.lseek(self.f.fileno(), 0, os.SEEK_CUR), 4)
        self.assertEqual(os.path.getsize(self.f.name), 4)  # locking past EOF doesn't grow the file

    def test_a_held_lock_raises_blocking_io_error_when_not_blocking(self):
        fake = self.use(FakeMsvcrt(busy=1))
        with self.assertRaises(BlockingIOError):
            hostos.lock(self.f, blocking=False)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(os.lseek(self.f.fileno(), 0, os.SEEK_CUR), 4)
        self.assertEqual(len(fake.calls), 1)

    def test_blocking_polls_until_the_holder_lets_go(self):
        fake = self.use(FakeMsvcrt(busy=3))
        hostos.lock(self.f)
        self.assertEqual(self.sleeps, [hostos.POLL_S] * 3)
        self.assertEqual([c[0] for c in fake.calls], [fake.LK_NBLCK] * 4)


if __name__ == "__main__":
    unittest.main()


class FakeKernel32:
    """OpenProcess/GetExitCodeProcess/GetProcessTimes/CloseHandle of one process (ctypes byref args get values)."""

    def __init__(self, exists: bool = True, exit_code: int = hostos.STILL_ACTIVE, created: int = 133_000_000_000):
        self.exists, self.exit_code, self.created = exists, exit_code, created
        self.opened: list[int] = []
        self.closed = 0

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:  # noqa: N802 (the Win32 name)
        self.opened.append(pid)
        return 7 if self.exists else 0

    def GetExitCodeProcess(self, h: int, code) -> int:  # noqa: N802
        code._obj.value = self.exit_code
        return 1

    def GetProcessTimes(self, h: int, created, exited, kernel, user) -> int:  # noqa: N802
        created._obj.value = self.created
        return 1

    def CloseHandle(self, h: int) -> int:  # noqa: N802
        self.closed += 1
        return 1


class WindowsProcesses(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(hostos, "WINDOWS", True))

    def test_the_agent_starts_in_a_new_process_group(self):
        self.assertEqual(hostos.group_popen_kwargs(), {"creationflags": 0x200})
        with mock.patch.object(hostos, "WINDOWS", False):
            self.assertEqual(hostos.group_popen_kwargs(), {"start_new_session": True})

    def test_sigint_is_a_ctrl_break_to_the_group(self):
        with mock.patch.object(hostos.os, "kill") as kill:
            hostos.signal_group(4242, hostos.SIGINT)
        kill.assert_called_once_with(4242, hostos.CTRL_BREAK_EVENT)
        with (
            mock.patch.object(hostos.os, "kill", side_effect=OSError(6, "The handle is invalid")),
            self.assertRaises(PermissionError),
        ):
            hostos.signal_group(4242, hostos.SIGINT)  # no shared console: the caller escalates to TERM

    def test_term_and_kill_are_a_tree_taskkill(self):
        calls = []

        def run(code: int):
            def f(argv, **kw):
                calls.append(argv)
                return types.SimpleNamespace(returncode=code, stdout="", stderr="ERROR: not found")

            return f

        hostos.signal_group(4242, hostos.SIGTERM, run=run(0))
        hostos.signal_group(4242, hostos.SIGKILL, run=run(0))
        self.assertEqual(calls, [["taskkill", "/T", "/F", "/PID", "4242"]] * 2)
        with self.assertRaises(ProcessLookupError):
            hostos.signal_group(4242, hostos.SIGKILL, run=run(hostos.TASKKILL_NOT_FOUND))
        with self.assertRaises(PermissionError):
            hostos.signal_group(4242, hostos.SIGKILL, run=run(1))

    def test_alive_and_start_time_from_the_process_handle(self):
        k = FakeKernel32()
        self.assertTrue(hostos.process_alive(42, k))
        self.assertEqual(hostos.start_time(42, k), 133_000_000_000)
        self.assertEqual((k.opened, k.closed), ([42, 42], 2))
        self.assertFalse(hostos.process_alive(42, FakeKernel32(exit_code=0)))  # exited, handle still open somewhere
        self.assertFalse(hostos.process_alive(42, FakeKernel32(exists=False)))
        self.assertIsNone(hostos.start_time(42, FakeKernel32(exists=False)))
        with mock.patch.object(hostos, "process_alive", return_value=True) as alive:
            self.assertTrue(hostos.group_alive(42))
        alive.assert_called_once_with(42)

    def test_game_processes_from_tasklist(self):
        out = (
            '"System Idle Process","0","Services","0","8 K"\n'
            '"bg3_dx11.exe","5120","Console","1","5,123,456 K"\n'
            '"BG3.exe","5200","Console","1","61.440 K"\n'
            '"bg3_dx11.exe.bak","1","Console","1","1 K"\n'
            '"steam.exe","300","Console","1","200,000 K"\n'
        )
        run = mock.Mock(return_value=types.SimpleNamespace(returncode=0, stdout=out, stderr=""))
        self.assertEqual(hostos.windows_processes(run=run), [(5120, 5003), (5200, 60)])
        self.assertEqual(run.call_args.args[0], ["tasklist", "/FO", "CSV", "/NH"])
        none = types.SimpleNamespace(returncode=0, stdout="INFO: No tasks are running which match the criteria.\n")
        self.assertEqual(hostos.windows_processes(run=lambda *a, **k: none), [])


@unittest.skipIf(hostos.WINDOWS, "POSIX backend")
class PosixProcesses(unittest.TestCase):
    def test_a_group_is_signalled_and_gone(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **hostos.group_popen_kwargs())
        self.addCleanup(p.wait)
        self.assertEqual(os.getpgid(p.pid), p.pid)  # its own group
        self.assertTrue(hostos.group_alive(p.pid))
        self.assertIsNotNone(hostos.start_time(p.pid))
        hostos.signal_group(p.pid, hostos.SIGKILL)
        self.assertEqual(p.wait(timeout=10), -hostos.SIGKILL)
        self.assertFalse(hostos.group_alive(p.pid))
        self.assertIsNone(hostos.start_time(p.pid))
        with self.assertRaises(ProcessLookupError):
            hostos.signal_group(p.pid, hostos.SIGTERM)

    def test_start_time_is_stat_field_22(self):
        stat = Path(f"/proc/{os.getpid()}/stat").read_text()
        self.assertEqual(hostos.start_time(os.getpid()), int(stat.rsplit(")", 1)[1].split()[19]))


class ResolveCommand(unittest.TestCase):
    def test_windows_finds_the_client_on_path(self):
        seen = []

        def which(name, path=None):
            seen.append((name, path))
            return r"C:\Users\me\.local\bin\claude.exe" if name == "claude" else None

        with mock.patch.object(hostos, "WINDOWS", True):
            argv = hostos.resolve_command(["claude", "-p", "go"], {"PATH": r"C:\Users\me\.local\bin"}, which)
            self.assertEqual(argv, [r"C:\Users\me\.local\bin\claude.exe", "-p", "go"])
            self.assertEqual(seen, [("claude", r"C:\Users\me\.local\bin")])
            self.assertEqual(hostos.resolve_command(["codex", "exec"], {}, which), ["codex", "exec"])  # not found
            self.assertEqual(hostos.resolve_command([r"C:\x\pi.exe"], {}, which), [r"C:\x\pi.exe"])  # has a path
        with mock.patch.object(hostos, "WINDOWS", False):  # POSIX (patched: on Windows WINDOWS is True)
            self.assertEqual(hostos.resolve_command(["claude", "-p"], {"PATH": "/x"}, which), ["claude", "-p"])
