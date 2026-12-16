# pyright: basic
"""tickets.run_numbers: the account's highest run of a series on the site (GET /api/me/runs, QA Q8-03), which
SessionRun numbers after. A fake site behind the injected urlopen; no network. Any problem means this machine's own
numbering and one line, never a failed or held run start."""

from __future__ import annotations

import io
import json
import threading
import time
from email.message import Message
from pathlib import Path
from urllib import error as urlerror
from urllib.parse import parse_qs, urlparse

import pytest
from bg3harness import diskguard
from test_matrix_cli import Clock, fake_repo, matrix_file, ready
from test_session_run import SC, Host, job

from bg3bench import matrix_cli, tickets
from bg3bench.adapters.session_run import SessionRun, series_name

SERIES = "community-v013-fight_act1_windmill-deepseek-flash-pi-high-rules"
TOKEN = "bgb_" + "t" * 40


class Answer:
    def __init__(self, status: int, raw: bytes):
        self.status, self.raw = status, raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self) -> bytes:
        return self.raw


class RunsSite:
    """urlopen for GET /api/me/runs: answers `answer` (a status and a body, or an exception to raise)."""

    def __init__(self, answer: tuple[int, object] | Exception):
        self.answer = answer
        self.requests: list = []

    def __call__(self, req, timeout=None):
        self.requests.append((req, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        status, body = self.answer
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        if status >= 400:
            raise urlerror.HTTPError(req.full_url, status, "no", Message(), io.BytesIO(raw))
        return Answer(status, raw)


def logged_in(tmp_path: Path, **extra: str) -> dict[str, str]:
    cfg = tmp_path / "cfg"
    cfg.mkdir(exist_ok=True)
    (cfg / tickets.SITE_TOKEN).write_text(TOKEN + "\n")
    return {tickets.SITE_ENV: "https://site.test", tickets.CONFIG_ENV: str(cfg), **extra}


def lookup(tmp_path: Path, site: RunsSite, said: list[str], **extra: str):
    ask = tickets.run_numbers(logged_in(tmp_path, **extra), site, said.append)
    assert ask is not None
    return ask


def test_the_accounts_highest_is_asked_with_the_series_only(tmp_path):
    site, said = RunsSite((200, {"series": SERIES, "highest": 7})), []
    assert lookup(tmp_path, site, said, CF_ACCESS_CLIENT_ID="i", CF_ACCESS_CLIENT_SECRET="s")(SERIES) == 7
    ((req, timeout),) = site.requests
    url = urlparse(req.full_url)
    assert (req.get_method(), f"{url.scheme}://{url.netloc}{url.path}") == ("GET", "https://site.test/api/me/runs")
    assert parse_qs(url.query) == {"series": [SERIES]} and req.data is None  # nothing but the series is sent
    assert req.get_header("Authorization") == f"Bearer {TOKEN}" and req.get_header("Cf-access-client-id") == "i"
    assert timeout == tickets.RUNS_TIMEOUT_S == 3.0 and said == []  # it runs before every attempt: short
    site.answer = (200, {"series": SERIES, "highest": None})  # none of this series on the site
    assert lookup(tmp_path, site, said)(SERIES) is None and said == []


def test_the_highest_counts_up_to_r99999(tmp_path):
    site, said = RunsSite((200, {"series": SERIES, "highest": 99999})), []
    assert lookup(tmp_path, site, said)(SERIES) == 99999 and said == []
    site.answer = (200, {"series": SERIES, "highest": 0})
    assert lookup(tmp_path, site, said)(SERIES) == 0 and said == []


def test_a_series_the_site_refuses_numbers_locally(tmp_path):
    """Review 5 finding 6: series_name strips only '-', so a matrix name starting with '_' gives a series the site's
    pattern refuses (400 bad_series): the run numbers from this machine's runs, after one line."""
    import re

    pattern = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,194}$")  # the site's SERIES_RE (website #53, src/me.ts)

    def site(req, timeout=None):
        series = parse_qs(urlparse(req.full_url).query)["series"][0]
        if not pattern.match(series):
            raise urlerror.HTTPError(
                req.full_url, 400, "no", Message(), io.BytesIO(b'{"error": {"code": "bad_series"}}')
            )
        return Answer(200, json.dumps({"series": series, "highest": 9}).encode())

    said: list[str] = []
    host = Host([[("exited", 5)]])
    run = SessionRun("_dev", host, scenarios={"e2e_sell_idol": SC}, sessions=tmp_path / "sessions",
                     site_highest=tickets.run_numbers(logged_in(tmp_path), site, said.append))  # fmt: skip
    j = job()
    s = series_name("_dev", j)
    assert s.startswith("_dev-") and run(j).run_id == f"{s}-r001"
    assert said == [
        f"run numbers: the site's highest run of {s} is unknown (HTTP 400): numbering from this machine's runs"
    ]


def test_not_logged_in_asks_nothing(tmp_path):
    site = RunsSite((200, {"series": SERIES, "highest": 7}))
    assert tickets.run_numbers({tickets.CONFIG_ENV: str(tmp_path)}, site, print) is None  # no site URL
    env = logged_in(tmp_path)
    (tmp_path / "cfg" / tickets.SITE_TOKEN).unlink()
    assert tickets.run_numbers(env, site, print) is None  # no token
    assert site.requests == []


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((404, {"error": {"code": "not_found"}}), "HTTP 404"),  # a site without the route (before website #53)
        ((500, b"oops"), "HTTP 500"),
        ((429, {"error": {"code": "rate_limited"}}), "HTTP 429"),
        ((401, {"error": {"code": "unauthorized"}}), "HTTP 401"),
        ((302, {"series": SERIES, "highest": 7}), "HTTP 302"),  # only a 200 counts, whatever the body says
        ((201, {"series": SERIES, "highest": 7}), "HTTP 201"),
        ((200, b"<html>"), "a bad answer"),
        ((200, {"series": "another-series", "highest": 7}), "a bad answer"),
        ((200, {"series": SERIES, "highest": "7"}), "a bad answer"),
        ((200, {"series": SERIES, "highest": True}), "a bad answer"),
        ((200, {"series": SERIES, "highest": -1}), "a bad answer"),
        ((200, {"series": SERIES, "highest": 100000}), "a bad answer"),  # past r99999: a crafted id, not ours
        ((200, {"series": SERIES, "highest": 2**63}), "a bad answer"),  # what a 23-digit crafted id CASTs to
        ((200, {"series": SERIES, "highest": 7.0}), "a bad answer"),
        ((200, {"series": SERIES}), "a bad answer"),
        (urlerror.URLError("refused"), "URLError"),
        (TimeoutError("timed out"), "TimeoutError"),
    ],
)
def test_any_problem_is_this_machines_numbering_and_one_line(tmp_path, answer, why):
    site, said = RunsSite(answer), []
    assert lookup(tmp_path, site, said)(SERIES) is None
    assert said == [
        f"run numbers: the site's highest run of {SERIES} is unknown ({why}): numbering from this machine's runs"
    ]
    assert len(site.requests) == 1  # one try, no retry


def test_a_site_that_holds_the_answer_delays_the_start_by_the_timeout_at_most(tmp_path, monkeypatch):
    monkeypatch.setattr(tickets, "RUNS_TIMEOUT_S", 0.05)
    monkeypatch.setattr(tickets, "TIMEOUT_S", 60.0)  # the ticket routes' wait: the ask must not wait that long
    held = threading.Event()

    def hold(req, timeout=None):  # a site that keeps the connection open
        held.wait(30)
        raise urlerror.URLError("late")

    said: list[str] = []
    ask = tickets.run_numbers(logged_in(tmp_path), hold, said.append)
    assert ask is not None
    try:
        t0 = time.monotonic()
        assert ask(SERIES) is None and len(said) == 1 and "(TimeoutError)" in said[0]
        assert time.monotonic() - t0 < 5  # bounded by RUNS_TIMEOUT_S; the site holds until `held` is set
    finally:
        held.set()


BODY = """name = "m"
models = ["profiles/pi.toml"]
scenarios = ["nautiloid"]
conditions = ["rules"]
allow_gaps = true

[budget]
max_cost = { nautiloid = 2.5 }
"""


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):  # the run's recording must fit (diskguard): not this test's subject
    monkeypatch.setattr(diskguard, "free_mb", lambda path: 10**9)


def test_bench_run_on_a_logged_in_machine_numbers_after_the_sites_highest(tmp_path):
    """The wiring: `bench run` hands SessionRun the lookup, so the matrix's start record already names run 5 when the
    site holds run 4 of the series, and run 5 is what plays. (The site here answers only the runs route; the suite's
    automatic ticket is refused, so the run plays without one, as on a site that is down.)"""
    repo = fake_repo(tmp_path)
    body = BODY
    asked = []

    def site(req, timeout=None):
        if urlparse(req.full_url).path == tickets.RUNS_PATH:
            series = parse_qs(urlparse(req.full_url).query)["series"][0]
            asked.append(series)
            return Answer(200, json.dumps({"series": series, "highest": 4}).encode())
        raise urlerror.HTTPError(req.full_url, 503, "no", Message(), io.BytesIO(b"{}"))

    out, clock, host = io.StringIO(), Clock(), Host([[("exited", 5)]])
    matrix_cli.main(["run", "--matrix", str(matrix_file(tmp_path, body))], repo=repo, host=host, now=clock.now,
                    sleep=clock.sleep, out=out, environ={**ready(repo), **logged_in(tmp_path)},
                    urlopen=site)  # fmt: skip
    queue = [json.loads(ln) for ln in (repo / "runtime" / "matrix" / "m" / "queue.jsonl").read_text().splitlines()]
    (start,) = [r for r in queue if r["type"] == "start"]
    ((job,),) = [r["jobs"] for r in queue if r["type"] == "plan"]
    series = series_name("m", job)
    assert asked == [series] and Path(start["run_dir"]).name == f"{series}-r5" == host.started[0][2].name
    assert f"{job['id']}: playing {series}-r005 in " in out.getvalue()  # pin-15: the id the site will know it by


def test_plan_names_each_jobs_next_run_id_from_this_checkout_and_asks_the_site_nothing(tmp_path):
    """Pin-15: plan names the run id each job plays next (after this checkout's runs: it asks no site, so run may
    count higher) and says to play a job on one machine at a time, the case D01 refused on 2026-12-16."""
    repo = fake_repo(tmp_path)
    out = io.StringIO()

    def site(req, timeout=None):
        raise AssertionError(f"no request: {req.full_url}")

    path = matrix_file(tmp_path, BODY)
    code = matrix_cli.main(["plan", "--matrix", str(path)], repo=repo, out=out,
                           environ={**ready(repo), **logged_in(tmp_path)}, urlopen=site)  # fmt: skip
    (job,) = matrix_cli.load(str(path), repo, [])["jobs"]
    series = series_name("m", job)
    (repo / "runtime" / "sessions" / series).mkdir(parents=True)  # run 1 recorded in this checkout
    (repo / "runtime" / "sessions" / series / "runs.jsonl").write_text(json.dumps({"series": series, "run": 1}) + "\n")
    again = io.StringIO()
    matrix_cli.main(["plan", "--matrix", str(path)], repo=repo, out=again,
                    environ={**ready(repo), **logged_in(tmp_path)}, urlopen=site)  # fmt: skip
    for text, n in ((out.getvalue(), 1), (again.getvalue(), 2)):
        assert f"{job['id']}: next run {series}-r{n:03d} {matrix_cli.PLAN_RUN_ID}\n" in text
        assert f"note: {matrix_cli.ONE_MACHINE}\n" in text
    assert code == 0


@pytest.mark.parametrize("why", ["not logged in", "no tickets"])
def test_bench_run_asks_only_for_a_job_that_takes_a_site_ticket(tmp_path, monkeypatch, why):
    """Review 5 finding 5: the series names the matrix, so it reaches the site only for a run that takes a ticket
    (the site hears of that attempt anyway); not for a machine that isn't logged in, nor for a matrix whose runs take
    no ticket (here: a suite without tickets)."""
    repo = fake_repo(tmp_path)
    out, clock, host = io.StringIO(), Clock(), Host([[("exited", 5)]])
    environ = {**ready(repo), **logged_in(tmp_path)}  # set up: run refuses a machine setup_needs names a gap on
    if why == "not logged in":
        environ = {**ready(repo), tickets.CONFIG_ENV: str(tmp_path / "none")}
    else:
        monkeypatch.setattr(matrix_cli, "takes_tickets", lambda suite: False)

    def site(req, timeout=None):
        raise AssertionError(f"no request: {req.full_url}")

    code = matrix_cli.main(["run", "--matrix", str(matrix_file(tmp_path, BODY))], repo=repo, host=host,
                           now=clock.now, sleep=clock.sleep, out=out, environ=environ, urlopen=site)  # fmt: skip
    assert code == 0 and host.started[0][2].name.endswith("-rules")  # run 1, numbered locally
    assert "run numbers" not in out.getvalue()


def test_a_login_to_another_site_while_the_matrix_runs_asks_the_old_site_with_its_own_token(tmp_path):
    """review-200 R1, run_numbers: the site fixed at the matrix's start, the token read at each lookup, so a
    `bg3bench login --site B` sent B's token to A. Both are read together, once."""
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / tickets.SITE_TOKEN).write_text("bgb_tokenA\n")
    (cfg / tickets.SITE_FILE).write_text("https://a.example\n")
    site = RunsSite((200, {"series": SERIES, "highest": 7}))
    ask = tickets.run_numbers({tickets.CONFIG_ENV: str(cfg)}, site, print)
    assert ask is not None
    (cfg / tickets.SITE_TOKEN).write_text("bgb_tokenB\n")  # bg3bench login --site B: the token, then the site
    (cfg / tickets.SITE_FILE).write_text("https://b.example\n")
    assert ask(SERIES) == 7
    req = site.requests[0][0]
    assert urlparse(req.full_url).netloc == "a.example" and req.get_header("Authorization") == "Bearer bgb_tokenA"


def test_a_token_saved_for_another_site_asks_nothing(tmp_path):
    env = logged_in(tmp_path)  # $BG3BENCH_SITE names https://site.test
    (tmp_path / "cfg" / tickets.SITE_FILE).write_text("https://other.example\n")  # the token's site
    site = RunsSite((200, {"series": SERIES, "highest": 7}))
    assert tickets.run_numbers(env, site, print) is None
    assert site.requests == []
