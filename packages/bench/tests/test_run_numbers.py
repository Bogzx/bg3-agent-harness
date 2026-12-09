# pyright: basic
"""tickets.run_numbers: the account's highest run of a series on the site (GET /api/me/runs, QA Q8-03), which
SessionRun numbers after. A fake site behind the injected urlopen; no network. Any problem means this machine's own
numbering and one line, never a failed or held run start."""

from __future__ import annotations

import io
import json
import threading
from email.message import Message
from pathlib import Path
from urllib import error as urlerror
from urllib.parse import parse_qs, urlparse

import pytest
from bg3harness import diskguard
from test_matrix_cli import Clock, fake_repo, matrix_file
from test_session_run import Host

from bg3bench import matrix_cli, tickets
from bg3bench.adapters.session_run import series_name

SERIES = "community-v012-fight_act1_windmill-deepseek-flash-pi-high-rules"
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
    assert timeout == tickets.RUNS_TIMEOUT_S <= tickets.TIMEOUT_S and said == []
    site.answer = (200, {"series": SERIES, "highest": None})  # none of this series on the site
    assert lookup(tmp_path, site, said)(SERIES) is None and said == []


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
        ((200, b"<html>"), "a bad answer"),
        ((200, {"series": "another-series", "highest": 7}), "a bad answer"),
        ((200, {"series": SERIES, "highest": "7"}), "a bad answer"),
        ((200, {"series": SERIES, "highest": True}), "a bad answer"),
        ((200, {"series": SERIES, "highest": -1}), "a bad answer"),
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
    held = threading.Event()

    def hold(req, timeout=None):  # a site that keeps the connection open
        held.wait(30)
        raise urlerror.URLError("late")

    said: list[str] = []
    ask = tickets.run_numbers(logged_in(tmp_path), hold, said.append)
    assert ask is not None
    try:
        assert ask(SERIES) is None and len(said) == 1 and "(TimeoutError)" in said[0]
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
                    sleep=clock.sleep, out=out, environ=logged_in(tmp_path), urlopen=site)  # fmt: skip
    queue = [json.loads(ln) for ln in (repo / "runtime" / "matrix" / "m" / "queue.jsonl").read_text().splitlines()]
    (start,) = [r for r in queue if r["type"] == "start"]
    ((job,),) = [r["jobs"] for r in queue if r["type"] == "plan"]
    series = series_name("m", job)
    assert asked == [series] and Path(start["run_dir"]).name == f"{series}-r5" == host.started[0][2].name


def test_bench_run_not_logged_in_says_so_once_and_asks_nothing(tmp_path):
    repo = fake_repo(tmp_path)
    body = BODY
    out, clock = io.StringIO(), Clock()

    def site(req, timeout=None):
        raise AssertionError("no request without a login")

    matrix_cli.main(["run", "--matrix", str(matrix_file(tmp_path, body))], repo=repo, host=Host([[("exited", 5)]]),
                    now=clock.now, sleep=clock.sleep, out=out, environ={tickets.CONFIG_ENV: str(tmp_path / "none")},
                    urlopen=site)  # fmt: skip
    assert out.getvalue().count("run numbers: from this machine's runs only (not logged in to the site)") == 1
