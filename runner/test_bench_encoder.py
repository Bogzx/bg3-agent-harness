#!/usr/bin/env python3
"""play.py bench and the recording's encoder (bg3harness recorder.bench_encoder): the commands that drive the game
need one set, plan and status none. Never launches the game.

    python3 runner/test_bench_encoder.py
"""

from __future__ import annotations

import os
import sys
import tempfile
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
        for windows in (False, True):
            with (
                mock.patch.dict(os.environ, {"BG3AI_BENCH_RECORD": "0"}),
                mock.patch.object(matrix_cli, "main", lambda argv, **k: k["before_play"]() or 0),
                mock.patch.object(P.lcli, "acquire_lock", lambda: None),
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
            mock.patch.object(P.lcli, "acquire_lock", lambda: started.append("lock")),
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

    def test_the_play_py_run_children_are_told_the_lock_is_their_parents(self):
        """review-hotfix11-prep N5: --runner legacy plays each job as a `play.py run` child, which inherits this env."""
        seen: list[str | None] = []

        def main(argv, **k):
            k["before_play"]()
            seen.append(os.environ.get(P.lcli.PARENT_LOCK_ENV))
            return 0

        self.run_bench(main)
        self.assertEqual(seen, [str(os.getpid())])


CHILD = """import sys
from pathlib import Path
sys.path.insert(0, {runner!r})
import testenv  # noqa: F401
import legacy_cli
legacy_cli.renv.RUNTIME = Path(sys.argv[1])  # the parent's (testenv gives each process its own)
legacy_cli.acquire_lock()
print("lock taken")
"""


class RunnerLockParent(unittest.TestCase):
    """review-hotfix11-prep N5: `play.py bench run --runner legacy` holds runtime/runner.lock for the whole matrix and
    plays each job as a `play.py run` child, whose acquire_lock refused with "another runner is already active". A
    real parent and real children: the child goes on only when it is told the lock is its parent's and the holder is
    its own parent."""

    def setUp(self):
        self.runtime = Path(tempfile.mkdtemp(prefix="bg3ai-test-runtime-"))
        patch = mock.patch.object(P.lcli.renv, "RUNTIME", self.runtime)
        patch.start()
        self.addCleanup(patch.stop)
        self.held = P.lcli.acquire_lock()  # the parent: play.py bench's before_play
        self.addCleanup(self.held.close)

    def child(self, told: str | None):
        import subprocess

        env = {k: v for k, v in os.environ.items() if k != P.lcli.PARENT_LOCK_ENV}
        if told is not None:
            env[P.lcli.PARENT_LOCK_ENV] = told
        code = CHILD.format(runner=str(Path(__file__).resolve().parent))
        return subprocess.run(
            [sys.executable, "-c", code, str(self.runtime)], env=env, capture_output=True, text=True, timeout=120
        )

    def test_a_child_told_the_lock_is_its_parents_goes_on(self):
        done = self.child(str(os.getpid()))
        self.assertEqual((done.returncode, done.stdout), (0, "lock taken\n"), done.stderr)
        self.assertEqual((self.runtime / "runner.lock").read_text(encoding="utf-8"), str(os.getpid()))  # not wiped
        self.assertFalse(P.lcli._lock_free(self.runtime / "runner.lock"))  # still the parent's

    def test_a_child_not_told_or_told_another_pid_is_refused(self):
        for told in (None, str(os.getpid() + 1), ""):
            with self.subTest(told=told):
                done = self.child(told)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("another runner is already active (runtime/runner.lock)", done.stderr)

    def test_a_lock_file_naming_another_holder_is_refused(self):
        """The env names the parent, but the lock is held by a process the file doesn't name as the parent."""
        (self.runtime / "runner.lock").write_text("1", encoding="utf-8")
        done = self.child(str(os.getpid()))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("another runner is already active", done.stderr)


if __name__ == "__main__":
    unittest.main()
