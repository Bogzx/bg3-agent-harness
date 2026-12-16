# pyright: basic
"""bg3bench.tickets through matrix_cli (a matrix's runs under tickets), and the automatic, optional tickets of
CONTRACT.md revision 2. The fake site, run and clock are test_tickets.py's."""

from __future__ import annotations

import io
import json
import os
from urllib import error as urlerror

import pytest
from bg3harness import diskguard
from test_matrix_cli import fake_repo, matrix_file
from test_tickets import JOB, NONCE, T0, TOKEN, FakeRun, FakeSite, append, ticketed

from bg3bench import matrix_cli, tickets
from bg3bench.submission import ticket_hash


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):
    monkeypatch.setattr(diskguard, "free_mb", lambda path: 10**9)


# ----------------------------------------------------------------------------------------------------- matrix_cli


TICKETED_TOML = """
name = "night1"
models = ["profiles/claude.toml"]
scenarios = ["nautiloid"]
conditions = ["rules"]
repeats = 1
allow_gaps = true
ticket = "required"
"""


def cli(repo, tmp_path, *argv, body=TICKETED_TOML, run_one=None, site=None, env=None, now=T0):
    out = io.StringIO()
    environ = {tickets.SITE_ENV: "https://site.test", tickets.CONFIG_ENV: str(tmp_path / "config")}
    code = matrix_cli.main(
        [*argv, "--matrix", str(matrix_file(tmp_path, body))],
        repo=repo,
        run_one=run_one,
        now=lambda: now,
        sleep=lambda s: None,
        out=out,
        environ={**environ, **(env or {})},
        urlopen=site,
    )
    return code, out.getvalue()


def save_token(tmp_path):
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / tickets.SITE_TOKEN).write_text(TOKEN + "\n")


def test_a_matrix_with_the_key_plays_every_attempt_under_a_ticket(tmp_path):
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    site = FakeSite()
    (repo / ".env").write_text("A_KEY=a-value-of-the-env\n")
    run = FakeRun(
        tmp_path / "runs", play=lambda d, tick: append(d / "facts.jsonl", {"t": 1, "x": "a-value-of-the-env"})
    )
    code, out = cli(repo, tmp_path, "run", run_one=run, site=site)
    assert code == 0 and "stopped: finished" in out
    assert site.auth == {f"Bearer {TOKEN}"}
    assert (
        site.issued[0]["model_slug"] == "claude-opus-5-5" and site.issued[0]["suite"] == tickets.suite.suite_version()
    )
    end = site.ends[0]
    # the .env value and the token from the file are what the line was scrubbed with
    scrubber = tickets.scrub.Scrubber(["a-value-of-the-env", TOKEN])
    files = {"facts.jsonl": scrubber.file("facts.jsonl", (run.dirs[0] / "facts.jsonl").read_bytes())}
    assert b"a-value-of-the-env" not in files["facts.jsonl"]
    assert ticket_hash.root_at(NONCE, files, end["lines"]) == end["root"]


def test_a_matrix_without_the_key_takes_no_ticket(tmp_path):
    repo = fake_repo(tmp_path)
    site = FakeSite()
    run = FakeRun(tmp_path / "runs")
    code, _ = cli(
        repo, tmp_path, "run", body=TICKETED_TOML.replace('ticket = "required"\n', ""), run_one=run, site=site
    )
    assert code == 0 and run.calls == 1 and site.issued == []


def test_no_token_file_refuses_the_run_and_stops_the_matrix(tmp_path):
    repo = fake_repo(tmp_path)
    site, run = FakeSite(), FakeRun(tmp_path / "runs")
    code, out = cli(repo, tmp_path, "run", run_one=run, site=site)
    assert code == 1 and "refused: ticket refused: no site token" in out
    assert run.calls == 0 and site.issued == []


def test_no_site_url_refuses_the_matrix(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    code, _ = cli(repo, tmp_path, "run", run_one=FakeRun(tmp_path / "runs"), env={tickets.SITE_ENV: ""})
    assert code == 2 and "no site URL" in capsys.readouterr().err


def test_a_runner_that_names_no_run_dir_is_refused(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    code, _ = cli(repo, tmp_path, "run", run_one=lambda job: None)
    assert code == 2 and "needs --runner session" in capsys.readouterr().err


def test_plan_says_so_and_a_bad_key_is_refused(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    code, out = cli(repo, tmp_path, "plan")
    assert code == 0 and "each run takes a ticket from the site" in out
    code, _ = cli(repo, tmp_path, "plan", body=TICKETED_TOML.replace('"required"', '"maybe"'))
    assert code == 2 and "ticket must be 'required'" in capsys.readouterr().err


def test_a_matrix_restart_closes_the_interrupted_attempt(tmp_path):
    """The queue holds a started attempt with no end: the restart sends its late end, then plays the job again."""
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    site = FakeSite()
    run = FakeRun(tmp_path / "runs", play=lambda d, tick: append(d / "facts.jsonl", {"t": 1}))

    class Dies(FakeRun):
        def __call__(self, job):
            super().__call__(job)
            raise SystemExit(1)

    dies = Dies(tmp_path / "runs", play=lambda d, tick: append(d / "facts.jsonl", {"t": 1}))
    with pytest.raises(SystemExit):
        cli(repo, tmp_path, "run", run_one=dies, site=site)
    assert site.ends == []
    run.calls = 1  # the next run gets a dir of its own
    code, _ = cli(repo, tmp_path, "resume", run_one=run, site=site)
    assert code == 0
    assert [(e["outcome"], e["reason"]) for e in site.ends] == [("invalid", "interrupted"), ("valid", None)]
    assert len(site.issued) == 2


def test_the_token_is_never_in_the_runs_environment(tmp_path):
    """It is read from its file by this process and goes in the Authorization header only: nothing sets it in
    os.environ, so the game and the agent can't inherit it, and it stays out of ticket.json and the beat log."""
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    seen = {}

    def play(d, tick):  # the matrix's Ticketed beats on its own thread here: FakeRun gets no tick (None)
        seen["env"] = dict(os.environ)

    run = FakeRun(tmp_path / "runs", play=play)
    code, _ = cli(repo, tmp_path, "run", run_one=run, site=FakeSite())
    assert code == 0
    assert TOKEN not in json.dumps(seen["env"])
    for p in (tmp_path / "runs").rglob("*"):
        if p.is_file():
            assert TOKEN not in p.read_text()


def test_the_matrix_process_sends_the_access_headers_of_a_site_behind_access(tmp_path):
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    seen = []

    class Site(FakeSite):
        def __call__(self, req, timeout=None):
            seen.append(req.get_header("Cf-access-client-id"))
            return super().__call__(req, timeout)

    env = {tickets.ACCESS_ID_ENV: "id.access", tickets.ACCESS_SECRET_ENV: "secret"}
    code, _ = cli(repo, tmp_path, "run", run_one=FakeRun(tmp_path / "runs"), site=Site(), env=env)
    assert code == 0 and seen and set(seen) == {"id.access"}


def test_a_restart_closes_the_old_ticket_then_plays_the_reused_dir_with_clean_ticket_files(tmp_path):
    """An attempt killed before its facts.jsonl leaves its dir to the next one (session_run._next_run). The restart
    sends the old ticket's late end first (close_interrupted reads its files), then the new attempt starts with no
    ticket file but its own and an empty beat log."""
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    site, seen = FakeSite(), {}

    class Dies(FakeRun):
        def __call__(self, job):
            super().__call__(job)
            raise SystemExit(1)

    def landed_beat(d, tick):
        append(d / tickets.BEATS_FILE, {"t": T0, "seq": 0, "status": 204})

    def at_start(d, tick):
        seen.update(ends=list(site.ends), ticket=json.loads((d / tickets.TICKET_FILE).read_text())["id"])
        seen["beats"] = (d / tickets.BEATS_FILE).read_text() if (d / tickets.BEATS_FILE).exists() else ""

    dies = Dies(tmp_path / "runs", play=landed_beat)
    with pytest.raises(SystemExit):
        cli(repo, tmp_path, "run", run_one=dies, site=site)
    run = FakeRun(tmp_path / "runs", play=at_start)  # calls == 0: the same dir as the killed attempt
    code, _ = cli(repo, tmp_path, "resume", run_one=run, site=site)
    assert code == 0 and run.dirs == dies.dirs
    assert [(e["outcome"], e["reason"]) for e in seen["ends"]] == [("invalid", "interrupted")]
    assert seen["ticket"] == "6f1c2a3b-0000-4000-8000-000000000002" and seen["beats"] == ""


def test_a_required_ticket_in_a_reused_dir_logs_only_its_own_beats(tmp_path):
    def play(d, tick):
        append(d / "facts.jsonl", {"t": 1})
        tick()

    site, run = FakeSite(), FakeRun(tmp_path, play=play)
    earlier = run.run_dir(JOB)
    earlier.mkdir(parents=True)
    (earlier / tickets.TICKET_FILE).write_text(json.dumps({"id": "t-old", "nonce": NONCE}))
    append(earlier / tickets.BEATS_FILE, {"t": T0 - 600, "seq": 0, "status": 204}, {"t": T0 - 540, "seq": 1})
    ticketed(site, run)(JOB)
    rows = [json.loads(r) for r in (earlier / tickets.BEATS_FILE).read_text().splitlines()]
    assert rows and all(r["t"] >= T0 for r in rows), "the old attempt's beat rows are in the new ticket's log"
    view = tickets.view(earlier)
    assert view is not None and view["beats_sent"] == len(site.beats) == 1


# ------------------------------------------------------------------------------------- automatic tickets (rev 2)


def optional(site: FakeSite, run: FakeRun, token: str | None = TOKEN, now: float = T0):
    warned: list[str] = []
    t = ticketed(site, run, token=token, now=now)
    t.optional, t.warn = True, warned.append
    return t, warned


@pytest.mark.parametrize(
    ("token", "answer", "now", "why"),
    [
        (None, 201, T0, "no site token"),
        (TOKEN, 403, T0, "HTTP 403"),
        (TOKEN, urlerror.URLError("offline"), T0, "didn't answer"),
        (TOKEN, 201, T0 + 120, "clock is 120 s off"),
    ],
)
def test_an_optional_ticket_that_can_not_be_had_plays_the_run_without_one(tmp_path, token, answer, now, why):
    """Tickets are optional (CONTRACT.md revision 2): the run plays as it would untracked and says why."""
    site, run = FakeSite(), FakeRun(tmp_path)
    site.issue_answer = answer
    t, warned = optional(site, run, token=token, now=now)
    r = t(JOB)
    assert not r.refused and r.valid and run.calls == 1
    assert not (run.dirs[0] / tickets.TICKET_FILE).exists()
    assert len(warned) == 1 and why in warned[0] and "plays without a ticket" in warned[0]


@pytest.mark.parametrize(
    ("code", "sentence"),
    [  # the website's src/tokens.ts requireToken at fd930c8; a token for another site is its "unknown token"
        ("bad_token", "unknown token"),
        ("token_revoked", "this token was revoked"),
        ("token_expired", "this token expired"),
    ],
)
def test_a_saved_token_the_site_does_not_take_stops_the_run_and_says_to_log_in_again(tmp_path, code, sentence):
    """QA Q2-04: a wrong or revoked token used to give only "HTTP 401" while the run played without a ticket. Decided
    round 2026-12-13 (main wF:p2R): a 401 on a saved token stops the job like the FINAL refusals. It doesn't clear
    without a person, and the site refuses the upload with the same 401, so the played run would be wasted."""
    site, run = FakeSite(), FakeRun(tmp_path)
    site.issue_answer, site.error_code, site.error_message = 401, code, sentence
    t, warned = optional(site, run)
    r = t(JOB)
    assert r.refused and run.calls == 0 and not (tmp_path / "j1-r1").exists() and warned == []
    assert r.invalid_reason == (
        f"ticket refused: the site doesn't know the saved token (HTTP 401 ({code}): {sentence}); nothing played: run"
        " `uv run bg3bench login` again, then the same command"
    )


# The website's refusals at fd930c8 (src/tickets.ts issue, src/tokens.ts requireToken): code, status, sentence
NOT_OPEN = "bench-v0.13 opens when its release is published (the move to Patch 8 Hotfix 11 is being tested)"
CLOSED = "bench-v0.12 takes no new tickets: bench-v0.13 replaced it; a run that already has a ticket is still validated"
FINAL = [
    (
        "suite_not_open",
        422,
        NOT_OPEN,
        "run the same command again once https://site.test/submit says the suite is open",
    ),
    ("suite_closed", 422, CLOSED, "https://site.test/submit names the suite that takes runs"),
    ("suite_not_ticketed", 422, "this suite doesn't use tickets", "https://site.test/submit names the suites"),
    ("banned", 403, "this account can't use the site", "this account can't submit runs"),
    (
        "terms_not_accepted",
        403,
        "accept the current terms first",
        "accept the current terms on https://site.test/welcome, then run the same command again",
    ),
]


@pytest.mark.parametrize(("code", "status", "sentence", "step"), FINAL)
def test_an_optional_ticket_the_site_refuses_for_the_suite_or_account_stops_the_run(
    tmp_path, code, status, sentence, step
):
    """Round 2026-12-13: an automatic ticket the site refused played the run anyway (an hour and its money), and the
    run was rejected at upload. A refusal that holds for every run of the cell stops the job, as a required one does:
    nothing plays, no run dir, and the site's own sentence says why."""
    site, run = FakeSite(), FakeRun(tmp_path)
    site.issue_answer, site.error_code, site.error_message = status, code, sentence
    t, warned = optional(site, run)
    r = t(JOB)
    assert r.refused and run.calls == 0 and not (tmp_path / "j1-r1").exists()
    assert warned == [] and site.ends == []
    assert f"HTTP {status} ({code}): {sentence}" in str(r.invalid_reason)
    assert step in str(r.invalid_reason)


@pytest.mark.parametrize(
    ("status", "code", "sentence"),
    [
        (503, "tickets_paused", "tickets are paused; try again later"),
        (429, "rate_limited", "too many requests; retry in 60 s"),
        (500, "internal", "internal error"),
    ],
)
def test_an_optional_ticket_the_site_can_not_give_now_plays_the_run_and_says_the_sites_sentence(
    tmp_path, status, code, sentence
):
    """Kept as it was (round 2026-12-13): a paused site, a rate limit or a server error isn't a refusal of the run, which
    plays without a ticket and goes to review; the warning now carries the site's sentence."""
    site, run = FakeSite(), FakeRun(tmp_path)
    site.issue_answer, site.error_code, site.error_message = status, code, sentence
    t, warned = optional(site, run)
    assert t(JOB).valid and run.calls == 1
    said = f"the site answered HTTP {status} ({code}): {sentence}"
    assert warned == [f"j1: no ticket ({said}): it plays without a ticket and the site reviews it"]


def test_the_sites_sentence_is_printed_without_control_characters_and_cut_short(tmp_path):
    site, run = FakeSite(), FakeRun(tmp_path)
    site.issue_answer, site.error_code = 422, "suite_closed"
    site.error_message = "a\x1bb\nc" + "x" * 1000
    t, _ = optional(site, run)
    why = str(t(JOB).invalid_reason)
    assert f"(suite_closed): abc{'x' * (tickets.SENTENCE_MAX - 3)}; nothing played: " in why


def test_an_optional_ticket_that_is_issued_is_used(tmp_path):
    site, run = FakeSite(), FakeRun(tmp_path)
    t, warned = optional(site, run)
    t(JOB)
    assert run.calls == 1 and len(site.issued) == 1 and (run.dirs[0] / tickets.TICKET_FILE).is_file()
    assert warned == [] and site.ends


AUTO_TOML = TICKETED_TOML.replace('ticket = "required"\n', "")


def test_a_matrix_without_the_key_takes_a_ticket_when_logged_in_and_the_suite_takes_them(tmp_path, monkeypatch):
    monkeypatch.setattr(matrix_cli, "takes_tickets", lambda tag: True)
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    site, run = FakeSite(), FakeRun(tmp_path / "runs")
    code, _ = cli(repo, tmp_path, "run", body=AUTO_TOML, run_one=run, site=site)
    assert code == 0 and run.calls == 1 and len(site.issued) == 1 and site.ends
    assert (run.dirs[0] / tickets.TICKET_FILE).is_file()


@pytest.mark.parametrize("what", ["no token", "no site", "site down", "suite without tickets"])
def test_a_matrix_without_the_key_plays_without_a_ticket_otherwise(tmp_path, monkeypatch, what):
    monkeypatch.setattr(matrix_cli, "takes_tickets", lambda tag: what != "suite without tickets")
    repo = fake_repo(tmp_path)
    if what != "no token":
        save_token(tmp_path)
    site, run = FakeSite(), FakeRun(tmp_path / "runs")
    if what == "site down":
        site.issue_answer = urlerror.URLError("offline")
    env = {tickets.SITE_ENV: ""} if what == "no site" else None
    code, out = cli(repo, tmp_path, "run", body=AUTO_TOML, run_one=run, site=site, env=env)
    assert code == 0 and run.calls == 1 and "stopped: finished" in out
    assert not (run.dirs[0] / tickets.TICKET_FILE).exists()
    if what != "site down":
        assert site.issued == []  # nothing asked of the site


@pytest.mark.parametrize(
    ("status", "err", "sentence", "said"),
    [
        (422, "suite_closed", CLOSED, f"the site answered HTTP 422 (suite_closed): {CLOSED}; nothing played: "),
        (
            401,
            "token_expired",
            "this token expired",
            (
                "the site no longer accepts the token this matrix started with (HTTP 401 (token_expired): this token"
                " expired); nothing played: run `uv run bg3bench login` again if you haven't yet, then the same command"
                " again: it starts with the new login"
            ),
        ),
        (
            403,
            "terms_not_accepted",
            "accept the current terms first",
            (
                "the site answered HTTP 403 (terms_not_accepted): accept the current terms first; nothing played:"
                " accept the current terms on https://site.test/welcome, then run the same command again"
            ),
        ),
    ],
)
def test_a_matrix_whose_automatic_ticket_the_site_refuses_plays_nothing_and_uses_no_attempt(
    tmp_path, monkeypatch, status, err, sentence, said
):
    monkeypatch.setattr(matrix_cli, "takes_tickets", lambda tag: True)
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    site, run = FakeSite(), FakeRun(tmp_path / "runs")
    site.issue_answer, site.error_code, site.error_message = status, err, sentence
    code, out = cli(repo, tmp_path, "run", body=AUTO_TOML, run_one=run, site=site)
    assert code == 1 and run.calls == 0 and not (tmp_path / "runs").exists()
    assert f"stopped: refused: ticket refused: {said}" in out
    root = repo / "runtime" / "matrix" / "night1"
    state = matrix_cli.matrix.Matrix(root, run, root / "budget.json", now=lambda: T0, sleep=lambda s: None).state()
    [(jid, st)] = state.items()
    assert st["status"] == "pending" and all(a["result"]["refused"] for a in st["attempts"])
    site.issue_answer = 201  # the site takes tickets again: the same command plays the job's first attempt
    code, out = cli(repo, tmp_path, "run", body=AUTO_TOML, run_one=run, site=site)
    assert code == 0 and run.calls == 1 and run.dirs == [tmp_path / "runs" / f"{jid}-r1"]


def test_the_site_url_comes_from_the_environment_else_the_saved_one(tmp_path):
    cfg = tmp_path / "config"
    assert tickets.site_url({tickets.CONFIG_ENV: str(cfg)}) is None
    cfg.mkdir()
    (cfg / tickets.SITE_FILE).write_text("https://saved.test\n")
    assert tickets.site_url({tickets.CONFIG_ENV: str(cfg)}) == "https://saved.test"
    assert tickets.site_url({tickets.CONFIG_ENV: str(cfg), tickets.SITE_ENV: "https://env.test"}) == "https://env.test"


def test_a_matrix_reads_the_saved_site_url(tmp_path, monkeypatch):
    monkeypatch.setattr(matrix_cli, "takes_tickets", lambda tag: True)
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    (tmp_path / "config" / tickets.SITE_FILE).write_text("https://site.test\n")
    site, run = FakeSite(), FakeRun(tmp_path / "runs")
    code, _ = cli(repo, tmp_path, "run", body=AUTO_TOML, run_one=run, site=site, env={tickets.SITE_ENV: ""})
    assert code == 0 and len(site.issued) == 1


def test_review_an_optional_run_without_a_ticket_keeps_no_earlier_attempts_ticket(tmp_path):
    """Review (bench PR, 2026-12-04): session_run reuses the run dir of an attempt killed before its facts.jsonl
    (_next_run; a game load takes minutes). That attempt's ticket.json stays there. When the rerun can't get a ticket
    and plays without one (optional), pack.run_ticket finds the old ticket, the bundle names it, and the site rejects
    the run on T04-T06 instead of taking it into review."""
    from bg3bench.submission import pack

    site, run = FakeSite(), FakeRun(tmp_path)
    earlier = run.run_dir(JOB)  # the killed attempt's dir: a ticket, no facts.jsonl
    earlier.mkdir(parents=True)
    old = {"id": "t-old", "nonce": NONCE, "end": {"outcome": "invalid", "reason": "interrupted", "delivered": True}}
    (earlier / tickets.TICKET_FILE).write_text(json.dumps(old))
    site.issue_answer = urlerror.URLError("offline")
    t, warned = optional(site, run)
    r = t(JOB)
    assert not r.refused and run.calls == 1 and run.dirs[0] == earlier and len(warned) == 1
    assert pack.run_ticket(run.dirs[0]) is None, "the run played without a ticket, its bundle names the old one"


@pytest.mark.parametrize("body", [AUTO_TOML, TICKETED_TOML], ids=["automatic", "required"])
def test_a_token_saved_for_another_site_refuses_the_matrix_before_anything_plays(tmp_path, monkeypatch, capsys, body):
    """review-201 F1: `bg3bench login --site B`, then a matrix with $BG3BENCH_SITE (the panel's --site) naming A. An
    automatic matrix played every run without a ticket and said nothing; a required one said "no site token". Both are
    refused at the start, with the token's site, the site in use and the fix, and nothing is written or asked."""
    monkeypatch.setattr(matrix_cli, "takes_tickets", lambda tag: True)
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    (tmp_path / "config" / tickets.SITE_FILE).write_text("https://b.example\n")
    site, run = FakeSite(), FakeRun(tmp_path / "runs")
    code, _ = cli(repo, tmp_path, "run", body=body, run_one=run, site=site)
    err = capsys.readouterr().err
    assert code == 2 and run.calls == 0 and site.issued == [] and site.auth == set()
    assert not (repo / "runtime" / "matrix" / "night1" / "queue.jsonl").exists()
    path = tmp_path / "config" / tickets.SITE_TOKEN
    assert err.splitlines()[-2:] == [
        (
            f"refusing: the token in {path} is for https://b.example, not https://site.test; nothing played, no"
            " attempt was used"
        ),
        "next: run `uv run bg3bench login --site https://site.test`, or drop --site and $BG3BENCH_SITE to use https://b.example",
    ]
    code, out = cli(repo, tmp_path, "plan", body=body)
    assert (
        code == 0
        and f"the token in {path} is for https://b.example, not https://site.test: run refuses to start" in out
    )
    code, _ = cli(repo, tmp_path, "run", "--local", body=AUTO_TOML, run_one=run, site=site)  # a local run takes none
    assert code == 0 and run.calls == 1 and site.issued == []


def test_plan_says_a_token_for_another_site_refuses_a_run_unless_it_is_local(tmp_path, monkeypatch):
    """The rebase of pin/hotfix11-prep onto #201: plan's login line said "run refuses to start" for --local, which run
    plays without a token, and dropping the line for every local run hid the refusal of a run whose bg3le the release
    doesn't pin, which run still refuses on the token before it looks at the bg3le."""
    monkeypatch.setattr(matrix_cli, "takes_tickets", lambda tag: True)
    repo = fake_repo(tmp_path)
    save_token(tmp_path)
    (tmp_path / "config" / tickets.SITE_FILE).write_text("https://b.example\n")
    code, out = cli(repo, tmp_path, "plan", "--local", body=AUTO_TOML)
    assert code == 0 and "is for https://b.example" not in out and "run refuses to start" not in out
    monkeypatch.setattr(matrix_cli, "bg3le_problem", lambda repo, environ: "a bg3le the release doesn't pin")
    code, out = cli(repo, tmp_path, "plan", body=AUTO_TOML)
    assert code == 0 and "is for https://b.example, not https://site.test: run refuses to start" in out
    code, _ = cli(repo, tmp_path, "run", body=AUTO_TOML, run_one=FakeRun(tmp_path / "runs"), site=FakeSite())
    assert code == 2


def test_a_site_is_the_same_whatever_the_case_of_its_host_its_default_port_or_a_trailing_slash():
    """review-201 nit 1: the saved site and the one in use were compared as typed."""
    for url in ("https://site.test", "https://Site.TEST", "https://site.test:443", "https://site.test/"):
        assert tickets.same_site(url, "https://site.test")
    assert tickets.same_site("http://localhost", "http://localhost:80")
    for url in ("https://site.test:8443", "https://other.test", "http://localhost", "not a url"):
        assert not tickets.same_site(url, "https://site.test")
