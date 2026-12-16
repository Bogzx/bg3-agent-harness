#!/usr/bin/env python3
"""play.py bench and the recording's encoder (bg3harness recorder.bench_encoder): the commands that drive the game
need one set, plan and status none. Never launches the game.

    python3 runner/test_bench_encoder.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import testenv  # noqa: F401  (first: the game's profile folders are a temp dir before play)

os.environ.setdefault("BG3AI_RUNTIME", tempfile.mkdtemp(prefix="bg3ai-test-runtime-"))  # never the real runtime
import play as P  # noqa: N812  (play puts packages/harness/src on sys.path)


class BenchEncoder(unittest.TestCase):
    def test_status_needs_no_encoder_set_and_run_is_refused_without_one(self):
        from bg3bench import matrix_cli  # play puts packages/bench/src on sys.path

        # this machine's encoder setting out of reach (BG3AI_BENCH_RECORD=0: test_session_host's)
        none_set = {"BG3AI_CONFIG_DIR": tempfile.mkdtemp(prefix="bg3ai-test-config-")}
        with mock.patch.dict(os.environ, none_set), mock.patch.object(matrix_cli, "main", return_value=0):
            for k in ("BG3AI_BENCH_RECORD_ENCODER", "BG3AI_BENCH_RECORD"):
                os.environ.pop(k, None)
            self.assertEqual(P.lcli.cmd_bench(["status", "--matrix", "m.toml"]), 0)
            self.assertEqual(P.lcli.cmd_bench(["plan", "--matrix", "m.toml"]), 0)
            with self.assertRaisesRegex(ValueError, "no bench recording encoder set"):
                P.lcli.cmd_bench(["run", "--matrix", "m.toml"])


class BenchRamwatch(unittest.TestCase):
    def test_the_ram_watchdog_runs_on_linux_only(self):
        from bg3ai import skipper
        from bg3bench import matrix_cli
        from bg3harness.runner import run_host

        started = []
        lock = self.enterContext(tempfile.TemporaryFile("w"))  # before_play hands its descriptor over
        for windows in (False, True):
            with (
                mock.patch.dict(os.environ, {"BG3AI_BENCH_RECORD": "0"}),
                mock.patch.object(matrix_cli, "main", lambda argv, **k: k["before_play"]() or 0),
                mock.patch.object(P.lcli, "acquire_lock", lambda: lock),
                mock.patch.object(run_host, "stop_on_signals", lambda host: None),
                mock.patch.object(skipper, "start_background", lambda *a, **k: None),
                mock.patch.object(P.lcli.ramwatch, "start_background", lambda log, w=windows: started.append(w)),
                mock.patch.object(P.lcli.hostos, "WINDOWS", windows),
            ):
                self.assertEqual(P.lcli.cmd_bench(["run", "--matrix", "m.toml"]), 0)
        self.assertEqual(started, [False])  # Windows: its /proc logic is Linux-only


class BenchRefusedStart(unittest.TestCase):
    """review-197 F3: the skipper, the RAM watchdog, runtime/runner.lock and the signal handlers started before
    matrix_cli refused a start; they start in its before_play, once every refusal has passed."""

    def run_bench(self, main) -> list[str]:
        from bg3ai import skipper

        self.lock = self.enterContext(tempfile.TemporaryFile("w"))
        from bg3bench import matrix_cli
        from bg3harness.runner import run_host

        started: list[str] = []
        stops: list[mock.Mock] = []

        def stopper(name: str):
            started.append(name)
            stops.append(mock.Mock())
            return stops[-1]

        with (
            mock.patch.dict(os.environ, {"BG3AI_BENCH_RECORD": "0"}),
            mock.patch.object(matrix_cli, "main", main),
            mock.patch.object(P.lcli, "acquire_lock", lambda: (started.append("lock"), self.lock)[1]),
            mock.patch.object(run_host, "stop_on_signals", lambda host: started.append("signals")),
            mock.patch.object(skipper, "start_background", lambda *a, **k: stopper("skipper")),
            mock.patch.object(P.lcli.ramwatch, "start_background", lambda log: stopper("ramwatch")),
            mock.patch.object(P.lcli.hostos, "WINDOWS", False),
        ):
            self.rc = P.lcli.cmd_bench(["run", "--matrix", "m.toml"])
        self.assertTrue(all(s.set.called for s in stops))  # whatever started is stopped on the way out
        return started

    def test_a_refused_start_starts_nothing(self):
        self.assertEqual(self.run_bench(lambda argv, **k: 2), [])
        self.assertEqual(self.rc, 2)

    def test_a_run_starts_them_once_before_it_plays(self):
        def main(argv, **k):
            k["before_play"]()
            return 0

        self.assertEqual(self.run_bench(main), ["lock", "signals", "skipper", "ramwatch"])
        self.assertEqual(self.rc, 0)

    def test_the_play_py_run_children_get_the_held_lock(self):
        """review-hotfix11-prep N5: --runner legacy plays each job as a `play.py run` child; before_play names the held
        lock's descriptor, which bg3bench's legacy adapter passes to each child."""
        seen: list[str | None] = []

        def main(argv, **k):
            k["before_play"]()
            seen.append(os.environ.get(P.lcli.LOCK_FD_ENV))
            return 0

        self.run_bench(main)
        self.assertEqual(seen, [str(self.lock.fileno())])


# a `play.py run` job: takes the runner lock, says so in argv[2], holds it until argv[3] exists (if given); with
# argv[3] "--restart" it first restarts itself once as the runner does (legacy_series.exec_new_runner)
CHILD = """import os, sys, time
from pathlib import Path
sys.path.insert(0, {runner!r})
import testenv  # noqa: F401
import legacy_cli, legacy_series
legacy_cli.renv.RUNTIME = Path(sys.argv[1])  # the parent's (testenv gives each process its own)
out = Path(sys.argv[2])
restart = sys.argv[3:] == ["--restart"]
restarted = Path(str(out) + ".restarted")
try:
    lock = legacy_cli.acquire_lock()
except SystemExit as e:
    said = f"refused: {{e}}"
else:
    if restart and not restarted.exists():
        restarted.touch()
        legacy_series.exec_new_runner(lock, None)
    said = f"taken {{os.getpid()}}" + (" after a restart" if restart else "")
Path(str(out) + ".tmp").write_text(said)
os.replace(str(out) + ".tmp", out)
if said.startswith("refused"):
    sys.exit(1)
deadline = time.monotonic() + 60
while len(sys.argv) > 3 and not restart and not Path(sys.argv[3]).exists() and time.monotonic() < deadline:
    time.sleep(0.02)
"""

# play.py bench: takes the lock, hands it over, starts the job through bg3bench's legacy adapter, and dies (os._exit:
# as SIGKILL or the OOM killer) once the job has the lock
PARENT = """import os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {runner!r})
import testenv  # noqa: F401
import legacy_cli
from bg3bench.adapters import legacy_cli as adapter
legacy_cli.renv.RUNTIME = Path(sys.argv[1])
lock = legacy_cli.acquire_lock()
legacy_cli.hand_over(lock)
job = [sys.executable, "-c", sys.argv[2], sys.argv[1], sys.argv[3], sys.argv[4]]
threading.Thread(target=adapter._execute, args=(job, {{}}), daemon=True).start()
deadline = time.monotonic() + 60
while not Path(sys.argv[3]).exists() and time.monotonic() < deadline:
    time.sleep(0.02)
os._exit(0)
"""


def wait_for(cond, what: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.02)


@unittest.skipIf(sys.platform == "win32", "the lock is handed over by descriptor (pass_fds), POSIX only")
class RunnerLockHandover(unittest.TestCase):
    """review-hotfix11-prep N5: `play.py bench run --runner legacy` holds runtime/runner.lock for the whole matrix and
    plays each job as a `play.py run` child, whose acquire_lock refused with "another runner is already active". The
    held descriptor itself goes to the child (N5-1: a pid let a second runner in once the parent died). Real
    processes, the jobs started through bg3bench's legacy adapter."""

    def setUp(self):
        self.runtime = Path(tempfile.mkdtemp(prefix="bg3ai-test-runtime-"))
        self.lockfile = self.runtime / "runner.lock"
        self.runner = str(Path(__file__).resolve().parent)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(P.lcli.LOCK_FD_ENV, None)
        patch = mock.patch.object(P.lcli.renv, "RUNTIME", self.runtime)
        patch.start()
        self.addCleanup(patch.stop)

    def job(self, name: str, *extra: str) -> tuple[int, str]:
        """A `play.py run` started as bg3bench's legacy adapter starts one (this process's env and handed lock)."""
        from bg3bench.adapters import legacy_cli as adapter

        out = self.runtime / name
        child = [sys.executable, "-c", CHILD.format(runner=self.runner), str(self.runtime), str(out), *extra]
        code = adapter._execute(child, {})
        return code, out.read_text(encoding="utf-8")

    def hold(self):
        lock = P.lcli.acquire_lock()  # the parent: play.py bench's before_play
        self.addCleanup(lock.close)
        return lock

    def test_a_job_handed_the_lock_goes_on_under_it(self):
        P.lcli.hand_over(self.hold())
        code, said = self.job("a")
        self.assertEqual(code, 0, said)
        self.assertTrue(said.startswith("taken "), said)
        self.assertEqual(self.lockfile.read_text(encoding="utf-8"), str(os.getpid()))  # the holder's pid, not wiped
        self.assertFalse(P.lcli._lock_free(self.lockfile))  # still held

    def test_a_job_handed_nothing_or_another_file_is_refused(self):
        self.hold()
        code, said = self.job("none")
        self.assertEqual((code, said), (1, "refused: another runner is already active (runtime/runner.lock)"))
        with tempfile.TemporaryFile("w") as other:
            os.environ[P.lcli.LOCK_FD_ENV] = str(other.fileno())  # passed, but not runtime/runner.lock
            code, said = self.job("other")
        self.assertEqual((code, said), (1, "refused: another runner is already active (runtime/runner.lock)"))

    def test_a_refused_runner_leaves_the_holders_pid(self):
        """review-hotfix11-prep N6-4: the refused runner opened the file with "w", which emptied the holder's pid, so
        the panel (serve/launch.py found) no longer saw the running matrix."""
        self.lockfile.write_text("123456789", encoding="utf-8")  # a dead runner's: the taker replaces it
        self.hold()
        with self.assertRaisesRegex(SystemExit, "another runner is already active"):
            P.lcli.acquire_lock()
        self.assertEqual(self.lockfile.read_text(encoding="utf-8"), str(os.getpid()))

    def test_a_stale_descriptor_number_is_not_passed_on(self):
        """N6-2: the variable reaches every descendant of play.py bench, the descriptor only its jobs; one that wasn't
        handed it (the number closed here) starts its job as if nothing was handed, it doesn't crash (EBADF)."""
        fd = 1000  # high: subprocess's own pipes take the lowest free numbers
        with self.assertRaises(OSError):
            os.fstat(fd)
        os.environ[P.lcli.LOCK_FD_ENV] = str(fd)
        code, said = self.job("stale")
        self.assertEqual(code, 0, said)
        self.assertTrue(said.startswith("taken "), said)

    def test_a_handed_descriptor_of_the_lock_file_that_holds_no_lock_is_refused(self):
        """N5-2: the job locks what it was handed; a descriptor of runtime/runner.lock that isn't the held one (its
        holder another runner) gets no lock."""
        self.hold()
        with open(self.lockfile, "a", encoding="utf-8") as unlocked:
            os.environ[P.lcli.LOCK_FD_ENV] = str(unlocked.fileno())
            code, said = self.job("unlocked")
        self.assertEqual((code, said), (1, "refused: another runner is already active (runtime/runner.lock)"))

    def test_a_handed_lock_stays_held_across_the_jobs_self_restart(self):
        """exec_new_runner closed the lock before its exec; the handed one stays open, so the successor (same pid)
        goes on under it."""
        P.lcli.hand_over(self.hold())
        code, said = self.job("restart", "--restart")
        self.assertEqual(code, 0, said)
        self.assertTrue(said.startswith("taken ") and said.endswith(" after a restart"), said)

    def test_the_lock_stays_held_while_the_job_outlives_its_killed_parent(self):
        """N5-1 (rev's probe): the parent dies while its job plays; a second runner is refused until the job ends."""
        import subprocess

        out, release = self.runtime / "job", self.runtime / "release"
        parent = subprocess.run(
            [sys.executable, "-c", PARENT.format(runner=self.runner), str(self.runtime),
             CHILD.format(runner=self.runner), str(out), str(release)],
            timeout=120,
        )  # fmt: skip
        self.assertEqual(parent.returncode, 0)
        said = out.read_text(encoding="utf-8")
        self.assertTrue(said.startswith("taken "), said)
        job_pid = int(said.split()[1])
        self.assertTrue(alive(job_pid))  # the parent is gone, its job plays on
        code, said = self.job("second")
        self.assertEqual((code, said), (1, "refused: another runner is already active (runtime/runner.lock)"))
        release.touch()
        wait_for(lambda: not alive(job_pid), "the job to end")
        code, said = self.job("after")
        self.assertEqual(code, 0, said)  # the lock went with the last holder


def alive(pid: int) -> bool:
    """pid is a live process (an orphaned job is reaped by init or the session's subreaper)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    return not (stat.exists() and stat.read_text().split(") ")[-1].startswith("Z"))


if __name__ == "__main__":
    unittest.main()
