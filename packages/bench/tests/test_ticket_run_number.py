# pyright: basic
"""The run number the site reserves with the ticket (pin-16): a ticketed attempt asks POST /api/tickets with its series
and the first number free in this checkout, and plays the number the site answers, so two machines of one account
that play a series before either submits get different run ids (on 2026-12-16 both took r001 and the site refused the
second, D01). A site that answers no number leaves today's numbering. Fake sites behind the injected urlopen; no
network."""

from __future__ import annotations

import io
import json
from email.message import Message
from pathlib import Path
from urllib import error as urlerror
from urllib.parse import parse_qs, urlparse

import pytest
from bg3harness import diskguard
from test_matrix_cli import Clock, fake_repo, matrix_file, ready
from test_run_numbers import BODY, Answer, logged_in
from test_session_run import SC, Host, job
from test_tickets import JOB, FakeRun, FakeSite, ticket_of, ticketed

from bg3bench import matrix_cli, tickets
from bg3bench.adapters.session_run import SessionRun, series_name


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):  # the run's recording must fit (diskguard): not this test's subject
    monkeypatch.setattr(diskguard, "free_mb", lambda path: 10**9)


class Site:
    """urlopen for GET /api/me/runs (answers `highest`) and the ticket routes (a ticket answers `run`, None: none)."""

    def __init__(self, highest: int | None, run: int | None):
        self.highest, self.run = highest, run
        self.asked: list[dict] = []

    def __call__(self, req, timeout=None):
        url = urlparse(req.full_url)
        if url.path == tickets.RUNS_PATH:
            series = parse_qs(url.query)["series"][0]
            return Answer(200, json.dumps({"series": series, "highest": self.highest}).encode())
        if url.path == "/api/tickets":
            self.asked.append(json.loads(req.data))
            ticket = FakeSite(issued_at=0)._ticket()  # bench_run's Clock starts at 0
            return Answer(201, json.dumps(ticket if self.run is None else {**ticket, "run": self.run}).encode())
        if url.path.endswith("/end"):
            return Answer(200, b'{"status": "ended"}')
        if url.path.endswith("/beat"):
            return Answer(204, b"")
        raise urlerror.HTTPError(req.full_url, 404, "no", Message(), io.BytesIO(b"{}"))


def bench_run(tmp_path: Path, site: Site) -> tuple[dict, dict, str, Host]:
    """`bench run` of one job on a logged-in machine (the suite's automatic ticket): its start record, job, output."""
    repo = fake_repo(tmp_path)
    out, clock, host = io.StringIO(), Clock(), Host([[("exited", 5)]])
    matrix_cli.main(["run", "--matrix", str(matrix_file(tmp_path, BODY))], repo=repo, host=host, now=clock.now,
                    sleep=clock.sleep, out=out, environ={**ready(repo), **logged_in(tmp_path)},
                    urlopen=site)  # fmt: skip
    queue = [json.loads(ln) for ln in (repo / "runtime" / "matrix" / "m" / "queue.jsonl").read_text().splitlines()]
    (start,) = [r for r in queue if r["type"] == "start"]
    ((the_job,),) = [r["jobs"] for r in queue if r["type"] == "plan"]
    return start, the_job, out.getvalue(), host


def test_bench_run_plays_the_number_its_ticket_reserved(tmp_path):
    """The site holds run 4 of the series and another machine's ticket reserved 5 and 6: this attempt's ticket asks
    with the series and 5 (its first free number), the site answers 7, and run 7 is what the start record names, what
    plays and what bench run prints. One ticket, asked before the start record."""
    site = Site(highest=4, run=7)
    start, the_job, out, host = bench_run(tmp_path, site)
    series = series_name("m", the_job)
    assert [(a["series"], a["min_run"]) for a in site.asked] == [(series, 5)]
    assert Path(start["run_dir"]).name == f"{series}-r7" == host.started[0][2].name
    assert ticket_of(Path(start["run_dir"]))["run"] == 7
    assert f"{the_job['id']}: playing {series}-r007 in " in out


def test_a_site_that_answers_no_run_number_leaves_the_numbering_as_before(tmp_path):
    """A site without the reservation (before website pin-16): the number is this checkout's and the site's highest, as
    in bench-v0.13."""
    site = Site(highest=4, run=None)
    start, the_job, _, host = bench_run(tmp_path, site)
    series = series_name("m", the_job)
    assert len(site.asked) == 1 and site.asked[0]["series"] == series
    assert Path(start["run_dir"]).name == f"{series}-r5" == host.started[0][2].name
    assert "run" not in ticket_of(Path(start["run_dir"]))


def test_session_run_asks_reserve_once_per_attempt_with_the_first_free_number(tmp_path):
    asked: list[tuple[str, int]] = []
    answer: list[int | None] = [9, None]

    def reserve(j, series, first):
        asked.append((series, first))
        return answer[len(asked) - 1]

    run = SessionRun("m", Host([]), scenarios={"e2e_sell_idol": SC}, sessions=tmp_path, save_sha1=lambda s: None)
    run.reserve = reserve
    j = job()
    name = series_name("m", j)
    (tmp_path / name).mkdir()
    (tmp_path / name / "runs.jsonl").write_text(json.dumps({"series": name, "run": 2}) + "\n")
    assert run.run_dir(j).name == run.run_dir(j).name == f"{name}-r9"
    assert run.run_id(j) == f"{name}-r009"
    assert asked == [(name, 3)]
    run._reserved.clear()  # the next attempt (SessionRun.__call__ clears it as the attempt ends)
    assert run.run_dir(j).name == f"{name}-r3"  # no number from the site: this checkout's
    assert asked == [(name, 3), (name, 3)]


class RunSite(FakeSite):
    def __init__(self, run: object):
        super().__init__()
        self.run = run

    def _ticket(self) -> dict:
        return {**super()._ticket(), "run": self.run}


def test_ticketed_keeps_the_reserved_ticket_for_the_attempt_and_asks_no_second_one(tmp_path):
    site, run = RunSite(7), FakeRun(tmp_path / "runs")
    t = ticketed(site, run)
    assert t.reserve(JOB, "s-1", 3) == 7
    assert t(JOB).valid
    assert len(site.issued) == 1 and site.issued[0]["series"] == "s-1" and site.issued[0]["min_run"] == 3
    assert ticket_of(run.dirs[0])["run"] == 7
    assert t(JOB).valid and len(site.issued) == 2 and "series" not in site.issued[1]  # no reserve: today's ticket


def test_a_ticket_the_site_refuses_at_reserve_refuses_the_attempt_without_asking_again(tmp_path):
    site, run = RunSite(7), FakeRun(tmp_path / "runs")
    site.issue_answer, site.error_code = 422, "suite_closed"
    t = ticketed(site, run)
    assert t.reserve(JOB, "s-1", 1) is None
    result = t(JOB)
    assert result.refused and "suite_closed" in (result.invalid_reason or "")
    assert len(site.issued) == 1 and run.calls == 0


@pytest.mark.parametrize("bad", [True, 0, -1, "7", 7.0, tickets.RUNS_MAX + 1])
def test_a_run_number_that_is_not_one_is_not_a_ticket(tmp_path, bad):
    site, run = RunSite(bad), FakeRun(tmp_path / "runs")
    t = ticketed(site, run)
    assert t.reserve(JOB, "s-1", 1) is None
    assert t(JOB).refused and run.calls == 0


def test_a_number_below_the_first_free_one_is_not_played(tmp_path):
    site, run = RunSite(2), FakeRun(tmp_path / "runs")
    assert ticketed(site, run).reserve(JOB, "s-1", 3) is None
