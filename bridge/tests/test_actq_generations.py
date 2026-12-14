"""Offline tests for the action queue's runs across a cancel, a replace and a report: a step queued meanwhile runs in
a run of its own (review-hotfix11-prep H9, H19). Split from test_actq.py (line cap).

Run: cd bridge && uv run python -m unittest discover -s tests
"""

from __future__ import annotations

import os
import tempfile
import threading
import unittest

_RUNTIME_TMP = tempfile.TemporaryDirectory(prefix="bg3ai-test-")  # removed at exit (/tmp filled up 2026-10-10)
os.environ.setdefault("BG3AI_RUNTIME", _RUNTIME_TMP.name)

from bg3ai import actq  # noqa: E402

P1 = "11111111-2222-3333-4444-555555555555"


class QueueHandover(unittest.TestCase):
    """A step added while the worker is past its last step (writing its report) still runs."""

    def test_step_added_while_the_worker_reports_runs(self):
        ran: list[str] = []
        reports: list[tuple[int, threading.Thread]] = []
        reporting_now, go_on, second_report = threading.Event(), threading.Event(), threading.Event()

        class Quiet(actq.Watcher):  # no game: nothing ever interrupts
            def baseline(self) -> None:
                pass

            def check(self, *a, **k) -> None:
                return None

            def settle(self, *a, **k) -> None:
                pass

        def make(who: str) -> actq.Executor:
            return actq.Executor(
                lambda st, w: (ran.append(st.tool) or f"{st.tool}: done", "done", None),
                Quiet(None),
                lambda ctx, jid: None,
                who=who,
            )

        def on_report(who: str, rep: actq.Report) -> None:
            reports.append((rep.done, threading.current_thread()))
            if len(reports) == 1:
                reporting_now.set()
                go_on.wait(60)
            else:
                second_report.set()

        qm = actq.QueueManager(make, on_report)
        qm.add(P1, [actq.Step("interact", {})])
        self.assertTrue(reporting_now.wait(60))  # the first run took its last step and is reporting
        qm.add(P1, [actq.Step("pick_up", {})])
        go_on.set()
        self.assertTrue(second_report.wait(60), f"the appended step never ran: ran {ran}, busy {qm.busy()}")
        for _, t in reports:
            t.join(60)
        self.assertEqual(ran, ["interact", "pick_up"])
        self.assertEqual([d for d, _ in reports], [1, 1])
        self.assertFalse(qm.busy())


class QueueAfterCancel(unittest.TestCase):
    """A step queued after a cancel, or by a replace, while the cancelled step's call is still returning runs in a
    run of its own: the cancelled run's report doesn't take it as its leftover (review-hotfix11-prep H9: it was
    reported in queue_interrupted's left and never ran, after the agent was told it was queued)."""

    def setUp(self) -> None:
        self.ran: list[str] = []
        self.reports: list[tuple[int, str | None, list[str], threading.Thread]] = []
        self.in_call, self.release, self.second = threading.Event(), threading.Event(), threading.Event()

        class Quiet(actq.Watcher):  # no game: nothing ever interrupts
            def baseline(self) -> None:
                pass

            def check(self, *a, **k) -> None:
                return None

            def settle(self, *a, **k) -> None:
                pass

        def call(st: actq.Step, w: object) -> tuple[str, str, None]:
            self.ran.append(st.tool)
            if st.tool == "slow":  # the game answers the cancel only once the test lets it
                self.in_call.set()
                self.release.wait(60)
                return f"{st.tool}: interrupted", "interrupted", None
            return f"{st.tool}: done", "done", None

        def on_report(who: str, rep: actq.Report) -> None:
            self.reports.append((rep.done, rep.stop_kind, list(rep.left), threading.current_thread()))
            if len(self.reports) == 2:
                self.second.set()

        self.qm = actq.QueueManager(lambda who: actq.Executor(call, Quiet(None), lambda ctx, jid: None, who=who),
                                    on_report)  # fmt: skip
        self.qm.add(P1, [actq.Step("slow", {})])
        self.assertTrue(self.in_call.wait(60))

    def ends_with_the_new_step_run(self) -> None:
        self.release.set()
        self.assertTrue(self.second.wait(60), f"the new step never ran: reports {self.reports}, ran {self.ran}")
        for *_, t in self.reports:
            t.join(60)
        self.assertEqual(self.ran, ["slow", "pick_up"])
        self.assertEqual([r[:3] for r in self.reports], [(0, "cancel", []), (1, None, [])])
        self.assertFalse(self.qm.busy())

    def test_a_step_queued_after_a_cancel_runs(self):
        self.qm.cancel(P1)
        self.qm.add(P1, [actq.Step("pick_up", {})])  # the agent's next queue, right after its cancel
        self.ends_with_the_new_step_run()

    def test_a_replace_whose_halted_call_outlasts_the_join_runs_the_new_steps(self):
        self.qm._join_locked = lambda q: None  # the halted call is still returning when add() gives up its join
        self.qm.add(P1, [actq.Step("pick_up", {})], replace=True)
        self.ends_with_the_new_step_run()


class QueueGenWindow(unittest.TestCase):
    """A cancel or a replace, then an add, between a worker's start and its first run: the new step runs (review-
    hotfix11-prep H19, the window H9's fix left: the run read the queue generation after the cancel). Holding the
    manager's lock (an RLock, so add and cancel re-enter it) parks the new worker before its run, as two MCP threads
    that win the lock first would."""

    def setUp(self) -> None:
        self.ran: list[str] = []
        self.reports: list[tuple[int, str | None, list[str]]] = []

        class Quiet(actq.Watcher):  # no game: nothing ever interrupts
            def baseline(self) -> None:
                pass

            def check(self, *a, **k) -> None:
                return None

            def settle(self, *a, **k) -> None:
                pass

        def call(st: actq.Step, w: object) -> tuple[str, str, None]:
            self.ran.append(st.tool)
            return f"{st.tool}: done", "done", None

        self.qm = actq.QueueManager(
            lambda who: actq.Executor(call, Quiet(None), lambda ctx, jid: None, who=who),
            lambda who, rep: self.reports.append((rep.done, rep.stop_kind, list(rep.left))),
        )

    def ends_with_second_run(self) -> None:
        q = self.qm.queues[P1]
        while (t := q.thread) is not None:  # each worker ends once the queue is empty; a later one may follow it
            t.join(60)
            self.assertFalse(t.is_alive(), f"worker still running: reports {self.reports}, ran {self.ran}")
            if q.thread is t:
                break
        self.assertIn("second", self.ran, f"reports {self.reports}")
        self.assertNotIn("second", [s for r in self.reports for s in r[2]])
        self.assertFalse(self.qm.busy())

    def test_cancel_then_add_before_the_worker_runs(self):
        with self.qm.lock:
            self.qm.add(P1, [actq.Step("first", {})])  # the worker starts and waits for the lock
            self.qm.cancel(P1)
            self.qm.add(P1, [actq.Step("second", {})])  # the worker is alive: no new one
        self.ends_with_second_run()

    def test_replace_before_the_worker_runs(self):
        self.qm._join_locked = lambda q: None  # the worker can't end while the test holds the lock
        with self.qm.lock:
            self.qm.add(P1, [actq.Step("first", {})])
            self.qm.add(P1, [actq.Step("second", {})], replace=True)
        self.ends_with_second_run()


if __name__ == "__main__":
    unittest.main()
