# pyright: basic
"""adapters/session_run.SessionRun: the matrix's run_one on run_session with a fake host (a scripted agent and game
on a fake clock): a clean run, a crash (invalid, no resume, the matrix reruns it), a failed start, an edited scenario,
and the matrix's budget for a paid and a subscription client."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bg3harness.game.io import LaunchGaveUp, SteamNotOffline
from bg3harness.runner import run_host
from bg3harness.runs import METRIC_FIELDS
from bg3harness.session import Recovery
from test_run_artifacts import assert_valid, readout

from bg3bench import conditions, graders, matrix, pins, report, results, scenario
from bg3bench.adapters.session_run import MAXIMISE, NO_RESUME, SessionRun, Start, live_verdict, series_name
from bg3bench.matrix import Matrix, RunResult
from bg3bench.submission import consistency, pack, validate

HERE = Path(__file__).resolve().parent
SC = scenario.load(HERE / "fixtures" / "e2e" / "e2e_sell_idol.json")
T0 = 1_800_000_000.0


@dataclass
class Result:
    reason: str
    exit_code: int | None
    started: float
    ended: float
    claude_session: str
    fault_at: float | None = None


class Hooks:
    """run_session's hooks for one run: each agent process plays the next (reason, minutes) of `script`."""

    def __init__(self, script: list[tuple[str, float]], clock: list[float], undecided: bool = False):
        self.script, self.clock, self.undecided = list(script), clock, undecided  # undecided: resume while it plays
        self.runs: list[dict[str, Any]] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.recovered: list[str] = []

    def run_agent(self, prompt: str, minutes: float, client_session: str | None, resume: bool, tag: str) -> Result:
        reason, runs_min = self.script.pop(0)
        start = self.clock[0]
        self.clock[0] += runs_min * 60
        self.runs.append({"prompt": prompt, "minutes": minutes, "session": client_session, "resume": resume})
        fault = self.clock[0] if reason != "exited" else None
        return Result(reason, 0 if reason == "exited" else None, start, self.clock[0], client_session or "c", fault)

    def session_end(self, planned_end: float) -> float:
        return planned_end

    def stop_check(self, session_end: float) -> str | None:
        return "the run isn't over" if self.undecided and self.script else None

    def game_ok(self) -> bool:
        return False

    def recover(self, why: str):
        self.recovered.append(why)

    def loaded(self) -> str | None:
        return None

    def aborted(self) -> bool:
        return False

    def stop_requested(self) -> bool:
        return False

    def notes(self) -> list[str]:
        return []

    def resume_prompt(self, why: str, notes: list[str]) -> str:
        return "RESUME"

    def agent_resume_prompt(self, notes: list[str]) -> str:
        return "RESUME"

    def stop_resume_prompt(self, why: str) -> str:
        return "RESUME"

    def event(self, kind: str, **fields: Any) -> None:
        self.events.append((kind, fields))

    def log(self, msg: str) -> None:
        pass

    def now(self) -> float:
        return self.clock[0]


class Host:
    """The harness's side: each start plays the next script of `scripts`; the record is a passed or failed run."""

    def __init__(
        self,
        scripts: list[list[tuple[str, float]]],
        cost: float | None = 0.4,
        fail_start: bool = False,
        served: dict | None = None,
        undecided: bool = False,
    ):
        self.scripts, self.cost, self.fail_start, self.served = list(scripts), cost, fail_start, served
        self.undecided = undecided
        self.clock = [T0]
        self.started: list[tuple[dict, dict, Path]] = []
        self.hooks: list[Hooks] = []
        self.stopped = False  # LiveRunHost.stopped: a signal or runtime/STOP

    def start(self, job: dict, sc: dict, run_dir: Path) -> Start:
        if self.fail_start:
            raise RuntimeError("the start save would not load")
        self.started.append((job, sc, run_dir))
        self.hooks.append(Hooks(self.scripts.pop(0), self.clock, self.undecided))
        parts = ({"file": "rules.md", "sha256": "b" * 64},)
        return Start("KICKOFF", self.hooks[-1], "conv-1", "a" * 64, parts, "0.1", TOOLS, "2.1.301")

    def record(self, job: dict, sc: dict, run_dir: Path, outcome) -> dict:
        rec = {"outcome": "gave_up" if outcome.invalid else "timeout", "cost_usd": self.cost, "tokens": {}}
        rec["served"] = self.served
        return rec | readout(sc["game_settings"].get("seed"))


TOOLS = {"allowlist_sha256": "c" * 64, "count": 82}


def job(client: str = "pi", condition: str = "rules", repeat: int = 1) -> dict:
    model = {"slug": "anthropic/stub", "client": client, "effort": "high"}
    return matrix.plan([model], ["e2e_sell_idol"], [condition], repeat, max_cost={"e2e_sell_idol": 1.0})[-1]


def run_one(tmp_path: Path, host: Host) -> SessionRun:
    return SessionRun("m", host, scenarios={"e2e_sell_idol": SC}, sessions=tmp_path / "sessions")


def test_a_clean_run_is_one_session_and_its_artifacts(tmp_path):
    host = Host([[("exited", 5)]])
    res = run_one(tmp_path, host)(job())
    series = series_name("m", job())
    assert res == RunResult(f"{series}-r001", True, False, 0.4, None, False)  # pi: the matrix settles the cost
    (_, sc, run_dir), (hooks,) = host.started[0], host.hooks
    assert sc is SC and run_dir == tmp_path / "sessions" / series  # the v2 scenario, run 1 is the series itself
    assert hooks.runs == [{"prompt": "KICKOFF", "minutes": 15.0, "session": "conv-1", "resume": False}]  # run_hours
    rec = json.loads((run_dir / "runs.jsonl").read_text())
    assert (rec["series"], rec["playthrough"], rec["run"], rec["started"]) == (series, series, 1, T0)
    assert rec["pins"]["versions"] == {**pins.versions(), "harness": "0.1"}  # the host's harness version
    meta = json.loads((run_dir / "series.json").read_text())
    assert meta["scenario"]["spec"] == SC and meta["scenario"]["digest"] == scenario.digest(SC)
    man = json.loads((run_dir / "manifest.json").read_text())
    assert man["condition"] == "rules" and man["seed"] == 7 and man["versions"]["harness"] == "0.1"
    assert man["prompt"]["sha256"] == "a" * 64
    # live9: the served tools and the client's version reach manifest.json (they were null)
    assert (man["tools"], man["client"]) == (TOOLS, {"name": "pi", "version": "2.1.301"})
    assert [m["run_id"] for m, _ in report.load_runs(tmp_path / "sessions")] == [f"{series}-r001"]


def test_the_host_gets_the_tools_the_condition_removes(tmp_path):
    # the session runner served wiki and load_game under "rules" (live7): the condition's tools go to the host
    host = Host([[("exited", 5)], [("exited", 5)]])
    one = run_one(tmp_path, host)
    one(job())
    one(job(condition="rules+wiki+reloads:2"))
    assert [j["tools_off"] for j, _, _ in host.started] == [["wiki_search", "wiki_page", "load_game"], []]


def test_a_crash_ends_the_run_invalid_without_a_resume(tmp_path):
    host = Host([[("crash", 3)], [("exited", 5)]])
    one = run_one(tmp_path, host)
    res = one(job())
    assert NO_RESUME.max_resumes == 0
    assert not res.valid and res.invalid_reason == "harness_failure: crash (no resume)"
    assert host.hooks[0].recovered == [] and len(host.hooks[0].runs) == 1  # the game left as it is, no resume
    assert ("session_invalid", {"fault": "crash", "session": series_name("m", job())}) in host.hooks[0].events
    series = series_name("m", job())
    rec = json.loads((tmp_path / "sessions" / series / "runs.jsonl").read_text())
    assert (rec["harness_failures"], rec["session_invalid"]) == (1, "crash")
    assert res.invalid_cause == [{"kind": "session_invalid", "detail": "crash", "t": None}]  # the matrix end's too
    # the rerun is the series' next run
    again = one(job())
    assert again.valid and again.run_id == f"{series}-r002" and host.started[1][2].name == f"{series}-r2"


def test_an_attempt_killed_before_its_record_leaves_its_dir_and_the_rerun_plays_in_a_fresh_one(tmp_path):
    """Night 2026-11-09, Haiku moonrise: attempt 1 was killed, so no runs.jsonl line closed it. Attempt 2 got its run
    number and appended to its facts.jsonl: a bundle with 2 run_starts and 2 session starts, rejected (X02, X03, X06)."""
    host, j = Host([[("exited", 5)]]), job()
    run = run_one(tmp_path, host)
    series = series_name("m", j)
    killed = run.run_dir(j)
    assert killed.name == series
    killed.mkdir(parents=True)
    (killed / "facts.jsonl").write_text('{"v":1,"kind":"mark","mark":"run_start"}\n')
    planned = run.run_dir(j)  # the matrix's start record names it before the run plays
    assert planned.name == f"{series}-r2"
    again = run(j)
    assert again.valid and again.run_id == f"{series}-r002" and host.started[0][2] == planned
    assert (killed / "facts.jsonl").read_text().count("\n") == 1  # the killed attempt's file is left as it was


def numbered(tmp_path: Path, host: Host, site: dict[str, int | None], asked: list[str]) -> SessionRun:
    """A SessionRun whose site lookup answers from `site` (series -> the account's highest run) and logs each ask."""

    def highest(series: str) -> int | None:
        asked.append(series)
        return site.get(series)

    return SessionRun("m", host, scenarios={"e2e_sell_idol": SC}, sessions=tmp_path / "sessions", site_highest=highest)


def test_a_series_numbers_after_the_accounts_highest_run_on_the_site(tmp_path):
    """QA Q8-03: a new clone (or a wiped runtime/) numbered a series from r001 again, and the site refused the run as
    one the account had sent already (D01). The number is one after max(this machine's runs, the site's highest)."""
    j = job()
    s = series_name("m", j)
    asked: list[str] = []
    assert numbered(tmp_path / "a", Host([[("exited", 5)]]), {s: 1}, asked)(j).run_id == f"{s}-r002"
    # the site has r007, this machine r003: r008
    local = tmp_path / "b" / "sessions" / s
    local.mkdir(parents=True)
    (local / "runs.jsonl").write_text("".join(json.dumps({"series": s, "run": n}) + "\n" for n in (1, 2, 3)))
    assert numbered(tmp_path / "b", Host([[("exited", 5)]]), {s: 7}, asked)(j).run_id == f"{s}-r008"
    # this machine ahead of the site (runs not sent yet): this machine's number
    assert numbered(tmp_path / "b", Host([[("exited", 5)]]), {s: 2}, asked)(j).run_id == f"{s}-r009"
    # none on the site (null), or the site couldn't tell (the lookup logs that and answers None): this machine's
    assert numbered(tmp_path / "c", Host([[("exited", 5)]]), {}, asked)(j).run_id == f"{s}-r001"
    assert asked == [s, s, s, s]  # only the job's own series is asked about


def test_the_site_is_asked_once_per_attempt_and_only_about_the_jobs_series(tmp_path):
    # _next_run runs for the matrix's start record (run_dir), Ticketed's run_dir and the run itself: one answer for all
    j, other = job(), job(client="claude")
    s = series_name("m", j)
    asked: list[str] = []
    run = numbered(tmp_path, Host([[("exited", 5)], [("exited", 5)]]), {s: 4, series_name("m", other): 40}, asked)
    planned = run.run_dir(j)
    assert planned.name == f"{s}-r5" and run.run_dir(j) == planned
    assert run(j).run_id == f"{s}-r005" and asked == [s]
    assert run(j).run_id == f"{s}-r006" and asked == [s, s]  # the next attempt asks again


def test_a_failed_ask_is_this_machines_number_for_the_whole_attempt(tmp_path):
    """Review 5 finding 1: the start record (where an interrupted run's spend is read), Ticketed and the run must name
    one directory. A lookup that failed (it answers None after its line) is not asked again in that attempt, so a
    second call can't get another answer and another k, and a slow site costs its timeout once."""
    j = job()
    s = series_name("m", j)
    asked: list[str] = []
    run = numbered(tmp_path, Host([[("exited", 5)]]), {}, asked)  # every ask fails: None
    planned = run.run_dir(j)
    assert run.run_dir(j) == planned and run(j).run_id == f"{s}-r001" and host_dir(run, planned)
    assert asked == [s]


def host_dir(run: SessionRun, planned: Path) -> bool:
    return cast(Host, run.host).started[0][2] == planned


def test_a_first_run_plays_where_the_matrix_start_record_says(tmp_path):
    # series.json is in run 1's directory before the run plays: only a played run's facts.jsonl moves the number on
    host, j = Host([[("exited", 5)]]), job()
    run = run_one(tmp_path, host)
    planned = run.run_dir(j)
    assert run(j).valid and host.started[0][2] == planned and planned.name == series_name("m", j)


def test_the_matrix_reruns_a_crashed_job_and_settles_paid_costs(tmp_path):
    budget = tmp_path / "budget.json"
    budget.write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    host = Host([[("hang", 2)], [("exited", 5)]])
    mx = Matrix(tmp_path / "mx", run_one(tmp_path, host), budget, now=lambda: T0, sleep=lambda s: None)
    mx.create("m", [job()])
    assert mx.run() == matrix.FINISHED
    (st,) = mx.state().values()
    assert st["status"] == "done" and [a["result"]["valid"] for a in st["attempts"]] == [False, True]
    assert json.loads(budget.read_text())["spent"] == 0.8  # both runs billed, by the matrix
    # each start record names the run dir the run played in (an interrupted run's spend is read there, D822)
    starts = [json.loads(ln) for ln in (tmp_path / "mx" / "queue.jsonl").read_text().splitlines()][1:]
    assert [r["run_dir"] for r in starts if r["type"] == "start"] == [str(s[2]) for s in host.started]


def test_a_subscription_run_is_not_billed(tmp_path):
    res = run_one(tmp_path, Host([[("exited", 5)]], cost=None))(job(client="claude"))
    assert res.charged and res.cost_usd is None


def test_a_failed_start_is_invalid_and_free(tmp_path):
    host = Host([[("exited", 5)]], fail_start=True)
    one = run_one(tmp_path, host)
    why = "start failed: RuntimeError: the start save would not load"
    assert one(job()) == RunResult(None, False, False, 0.0, why, True)
    series = series_name("m", job())
    (rec,) = [json.loads(ln) for ln in (tmp_path / "sessions" / series / "runs.jsonl").read_text().splitlines()]
    assert (rec["run"], rec["outcome"], rec["reason"], rec["cost_usd"]) == (1, "runner_error", why, 0.0)
    assert results.validity(rec) == (False, "runner_error")
    # the start may have written run 1's facts.jsonl (its run_start is time zero): the rerun is run 2, a fresh dir
    host.fail_start = False
    again = one(job())
    assert again.valid and again.run_id == f"{series}-r002" and host.started[0][2].name == f"{series}-r2"


class RefusingHost(Host):
    """The runner refuses its first `refusals` launches the way LiveRunHost passes them on (game.io.SteamNotOffline)."""

    def __init__(self, scripts, refusals: int):
        super().__init__(scripts)
        self.refusals = refusals

    def start(self, job: dict, sc: dict, run_dir: Path) -> Start:
        if self.refusals:
            self.refusals -= 1
            raise SteamNotOffline("Steam isn't running")
        return super().start(job, sc, run_dir)


def test_a_start_the_runner_refused_is_not_an_attempt_and_stops_the_matrix_resumably(tmp_path):
    # live 2026-10-30: Steam down after a reboot, two refused starts used up the job's reruns and it gave up
    budget = tmp_path / "budget.json"
    budget.write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    host = RefusingHost([[("hang", 2)], [("hang", 2)], [("exited", 5)]], refusals=2)
    mx = Matrix(tmp_path / "mx", run_one(tmp_path, host), budget, now=lambda: T0, sleep=lambda s: None)
    mx.create("m", [job()])
    why = "start refused: SteamNotOffline: Steam isn't running"
    for _ in range(2):  # each refusal stops the matrix: the next start would be refused the same way
        assert mx.run() == f"refused: {why}"
        (st,) = mx.state().values()
        assert st["status"] == "pending" and st["attempts"][-1]["result"]["refused"]
        p = json.loads((tmp_path / "mx" / "progress.json").read_text())
        assert (p["stop_reason"], p["runs"], p["gave_up"]) == (f"refused: {why}", 0, 0)
    series = series_name("m", job())
    recs = [json.loads(ln) for ln in (tmp_path / "sessions" / series / "runs.jsonl").read_text().splitlines()]
    assert [(r["outcome"], r["reason"], r["cost_usd"]) for r in recs] == [("runner_error", why, 0.0)] * 2
    # Steam is back: the job still has its 1 + max_reruns runs (two invalid ones, then a valid one)
    assert mx.run() == matrix.FINISHED
    (st,) = mx.state().values()
    assert st["status"] == "done" and [a["result"]["valid"] for a in st["attempts"]] == [False] * 4 + [True]
    assert json.loads(budget.read_text())["spent"] == 1.2  # three runs billed, the refusals cost nothing


class GivingUpHost(Host):
    """Its starts numbered in `gave_up` raise the runner's LaunchGaveUp (every launch died)."""

    def __init__(self, scripts, gave_up: set[int]):
        super().__init__(scripts)
        self.gave_up, self.starts = gave_up, 0

    def start(self, job: dict, sc: dict, run_dir: Path) -> Start:
        self.starts += 1
        if self.starts in self.gave_up:
            raise LaunchGaveUp("3 launches in a row died before the save played: the main menu never came up")
        return super().start(job, sc, run_dir)


def test_launches_that_all_die_before_any_start_worked_stop_the_matrix_with_one_line(tmp_path):
    # QA Q1-20: the first job's 3 launches died, then the matrix wrote the next run dir and launched 3 more, job
    # after job (11+ min each), never ending with one error
    budget = tmp_path / "budget.json"
    budget.write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    host = GivingUpHost([[("exited", 5)]], gave_up={1})
    mx = Matrix(tmp_path / "mx", run_one(tmp_path, host), budget, now=lambda: T0, sleep=lambda s: None)
    mx.create("m", [job()])
    why = "no launch worked on this host yet: LaunchGaveUp: 3 launches in a row died before the save played: the main menu never came up"
    assert mx.run() == f"refused: {why}"
    assert host.starts == 1
    (st,) = mx.state().values()
    assert st["status"] == "pending" and st["attempts"][-1]["result"]["refused"]  # not an attempt: resumable


class StartErrorHost(Host):
    """Its runs' play processes can't start: the hooks keep the OSError as run_host.BenchHooks does (start_error)."""

    def start(self, job: dict, sc: dict, run_dir: Path) -> Start:
        st = super().start(job, sc, run_dir)
        cast(Any, st.hooks).start_error = "OSError: [WinError 193] %1 is not a valid Win32 application"
        return st


def test_a_client_that_cant_start_is_one_invalid_attempt_then_the_matrix_stops(tmp_path):
    # QA Q7-19: pi's npm shim can't start on Windows (WinError 193); the matrix reran it twice, each attempt a full game
    # launch and save load (3.7 min) and a site ticket, all ending invalid the same way
    budget = tmp_path / "budget.json"
    budget.write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    host = StartErrorHost([[("crash", 0)], [("exited", 5)], [("exited", 5)]], cost=0.0)
    mx = Matrix(tmp_path / "mx", run_one(tmp_path, host), budget, now=lambda: T0, sleep=lambda s: None)
    mx.create("m", [job()])
    why = "the agent's client didn't start: OSError: [WinError 193] %1 is not a valid Win32 application"
    assert mx.run() == f"setup failed: {why}"
    assert len(host.started) == 1
    (st,) = mx.state().values()
    (att,) = st["attempts"]
    assert st["status"] == "pending"  # a later bench run resumes it once the client is fixed
    assert not att["result"]["valid"] and not att["result"]["refused"] and att["result"]["setup_failed"] == why


def test_launches_that_all_die_after_a_start_worked_are_an_invalid_attempt_rerun(tmp_path):
    budget = tmp_path / "budget.json"
    budget.write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    host = GivingUpHost([[("hang", 2)], [("exited", 5)]], gave_up={2})
    mx = Matrix(tmp_path / "mx", run_one(tmp_path, host), budget, now=lambda: T0, sleep=lambda s: None)
    mx.create("m", [job()])
    assert mx.run() == matrix.FINISHED
    (st,) = mx.state().values()
    assert [a["result"]["valid"] for a in st["attempts"]] == [False, False, True] and host.starts == 3
    assert not any(a["result"].get("refused") for a in st["attempts"])


def test_an_edited_scenario_is_refused_by_its_series(tmp_path):
    host = Host([[("exited", 5)], [("exited", 5)]])
    run_one(tmp_path, host)(job())
    edited = {**SC, "caps": {**SC["caps"], "run_hours": 1.0}}
    with pytest.raises(ValueError, match="changed since its first run"):
        SessionRun("m", host, scenarios={"e2e_sell_idol": edited}, sessions=tmp_path / "sessions")(job())
    with pytest.raises(ValueError, match="no scenario 'grove'"):
        run_one(tmp_path, host)({**job(), "scenario": "grove"})


def test_a_series_freezes_its_first_runs_pins_and_a_later_run_carries_its_drift(tmp_path):
    # diverse-2026-10-25: a matrix series' series.json had no pins, so a game patch mid-series went unseen
    build = ["25605617"]

    class PinnedHost(Host):
        def record(self, job: dict, sc: dict, run_dir: Path, outcome) -> dict:
            return super().record(job, sc, run_dir, outcome) | {"pins": {"game_build": build[0], "mod": {"sha1": "m1"}}}

    host = PinnedHost([[("exited", 5)], [("exited", 5)], [("exited", 5)]])
    sr = run_one(tmp_path, host)
    sr(job())
    series = series_name("m", job())
    meta_path = tmp_path / "sessions" / series / "series.json"
    first = {"versions": {**pins.versions(), "harness": "0.1"}, "game_build": "25605617", "mod": {"sha1": "m1"}}
    assert json.loads(meta_path.read_text())["pins"] == first
    sr(job())  # same versions: no drift
    build[0] = "25700000"  # the game was patched
    sr(job())
    runs = [json.loads(ln) for ln in (tmp_path / "sessions" / series / "runs.jsonl").read_text().splitlines()]
    assert [r.get("version_drift") for r in runs] == [None, None, ["game_build: 25605617 → 25700000"]]
    assert json.loads(meta_path.read_text())["pins"] == first  # the first run's stay


def test_the_manifest_names_the_profile_a_run_played(tmp_path):
    # two profiles that differ only in their rates are two different setups (pkg-bench-analysis E7)
    flash = (HERE.parents[2] / "profiles" / "deepseek-flash.toml").read_text()
    paths = {"a": tmp_path / "a.toml", "a2": tmp_path / "a2.toml", "b": tmp_path / "b.toml"}
    paths["a"].write_text(flash)
    paths["a2"].write_text("# the same profile, reworded\n" + flash)
    paths["b"].write_text(flash.replace("cache_read = 0.006", "cache_read = 0.012"))
    shas = {}
    for k, path in paths.items():
        host = Host([[("exited", 5)]])
        j = {**job(), "profile": str(path)}
        res = SessionRun("m", host, scenarios={"e2e_sell_idol": SC}, sessions=tmp_path / k)(j)
        man = json.loads((tmp_path / k / series_name("m", j) / "manifest.json").read_text())
        assert res.valid and man["profile"]["name"] == path.name
        assert_valid("manifest.v1.schema.json", man)
        shas[k] = man["profile"]["sha256"]
    assert shas["a"] == shas["a2"] != shas["b"]
    assert run_one(tmp_path, Host([[("exited", 5)]]))(job()).valid  # a job without a profile: null
    man = json.loads((tmp_path / "sessions" / series_name("m", job()) / "manifest.json").read_text())
    assert man["profile"] is None
    assert_valid("manifest.v1.schema.json", man)


def test_a_run_served_outside_its_provider_pin_is_invalid_and_the_manifest_says_what_was_served(tmp_path):
    opus = HERE.parents[2] / "profiles" / "opus-5.5-pi.toml"  # [routing] only = ["anthropic"]
    j = {**job(), "profile": str(opus)}
    for k, providers, reason in (("pinned", ["Anthropic"], None), ("off", ["Anthropic", "Google Vertex"], "off_route")):
        served = {"effort": ["high", "medium"], "providers": providers}
        res = SessionRun(
            "m", Host([[("exited", 5)]], served=served), scenarios={"e2e_sell_idol": SC}, sessions=tmp_path / k
        )(j)
        assert (res.valid, res.invalid_reason, res.cost_usd) == (reason is None, reason, 0.4)  # its cost still counts
        run_dir = tmp_path / k / series_name("m", j)
        man = json.loads((run_dir / "manifest.json").read_text())
        assert man["model"]["served"] == served
        assert_valid("manifest.v1.schema.json", man)
        assert_valid("result.v1.schema.json", json.loads((run_dir / "result.json").read_text()))
    rec = json.loads((tmp_path / "off" / series_name("m", j) / "runs.jsonl").read_text())
    assert rec["off_route"] == ["Google Vertex"]


def test_the_host_gets_the_prompt_condition_and_a_gapped_run_is_a_pilot(tmp_path):
    host = Host([[("exited", 5)], [("exited", 5)]])
    sr = run_one(tmp_path, host)
    sr(job(condition="rules+coaching@1a2b3c4d+wiki"))
    sr(job(condition="rules+wiki"))
    (coached, _, coached_dir), (plain, _, plain_dir) = host.started
    assert (coached["prompt_condition"], plain["prompt_condition"]) == ("rules+coaching", "rules")
    assert coached["tools_off"] == ["load_game"]
    res = json.loads((coached_dir / "result.json").read_text())
    assert res["pilot"] == [conditions.GAP_COACHING]
    assert_valid("result.v1.schema.json", res)
    assert "pilot" not in json.loads((plain_dir / "result.json").read_text())  # pi under rules+wiki: exact


def test_a_goal_run_hands_the_host_its_live_verdict(tmp_path):
    host = Host([[("exited", 5)]])
    run_one(tmp_path, host)(job())
    (started, _, run_dir) = host.started[0]
    until_sc = {k: v for k, v in SC.items() if k != "goal"} | {"until": "grove"}
    facts = run_dir / "facts.jsonl"
    start = {"v": 1, "kind": "mark", "t": T0, "game_t": 0.0, "mark": "run_start"}
    rich = {"v": 1, "kind": "event", "t": T0 + 9, "game_t": 9.0, "ev": "gold", "gold": 250, "delta": 250}
    facts.write_text(json.dumps(start) + "\n")
    assert started["verdict"]() is None  # SC's goal: gold >= 200, not yet
    facts.write_text(json.dumps(start) + "\n" + json.dumps(rich)[:20])  # the runner is mid-line
    assert started["verdict"]() is None
    facts.write_text(json.dumps(start) + "\n" + json.dumps(rich) + "\n")
    assert started["verdict"]() == "passed"
    assert live_verdict(SC["goal"], tmp_path / "missing.jsonl") is None
    until_host = Host([[("exited", 5)]])
    SessionRun("m", until_host, scenarios={"e2e_sell_idol": until_sc}, sessions=tmp_path / "s2")(job())
    until_job, _, until_dir = until_host.started[0]
    (until_dir / "facts.jsonl").write_text(json.dumps(start) + "\n" + json.dumps(rich) + "\n")
    assert until_job["verdict"]() is None  # until grove: not reached yet, gold doesn't decide it


def test_an_until_run_is_decided_at_its_milestone(tmp_path):
    """bench live S2 nautiloid r2: the escape was in facts.jsonl at game_t 672.4, but an until scenario's live verdict
    saw wipes only, so the agent was resumed 6 times "the grader hasn't seen its goal" and the run was recorded as a
    timeout. Its verdict is the until milestone as a goal: replaying r2's timeline, it passes at the escape."""
    lines = (HERE / "fixtures" / "timelines" / "nautiloid_sonnet_r2.facts.jsonl").read_text().splitlines(keepends=True)
    escape = next(i for i, ln in enumerate(lines) if '"quest_done"' in ln and "Escape the Nautiloid" in ln)
    naut = scenario.load(HERE.parent / "scenarios" / "nautiloid.json")
    assert "until" in naut and "goal" not in naut
    host = Host([[("exited", 5)]])
    SessionRun("m", host, scenarios={"e2e_sell_idol": naut}, sessions=tmp_path)(job())
    started, _, run_dir = host.started[0]
    facts = run_dir / "facts.jsonl"
    facts.write_text("".join(lines[:escape]))
    assert started["verdict"]() is None  # on the ship still
    facts.write_text("".join(lines[: escape + 1]))
    assert started["verdict"]() == "passed"  # GoalWatch ends the run here: no stop resume
    assert graders.verdict(scenario.goal_of(naut), [json.loads(ln) for ln in lines[: escape + 1]]) == "passed"


def test_every_run_hands_the_host_a_verdict_that_ends_it_at_a_wipe(tmp_path):
    # bench B3: a wiped Balthazar run (combats_won >= 1) was resumed 6 times, then its agent left via the main menu
    party = [{"name": n, "level": 6, "dead": False, "downed": False} for n in ("Tav", "Wyll")]
    snap = {"v": 1, "kind": "snapshot", "t": T0 + 5, "game_t": 5.0, "gold": 60, "party": party, "region": "SCL",
            "area": None, "areas": [], "combat": True, "inv": [], "quests": {}}  # fmt: skip
    lines = [{"v": 1, "kind": "mark", "t": T0, "game_t": 0.0, "mark": "run_start"}, snap]
    lines += [
        {"v": 1, "kind": "event", "t": T0 + 9, "game_t": 9.0, "ev": "died", "name": "Wyll", "party": True},
        {"v": 1, "kind": "event", "t": T0 + 10, "game_t": 10.0, "ev": "downed", "name": "Tav", "party": True},
    ]
    until_sc = {k: v for k, v in SC.items() if k != "goal"} | {"until": "grove"}
    for i, sc in enumerate((SC, until_sc)):
        host = Host([[("exited", 5)]])
        SessionRun("m", host, scenarios={"e2e_sell_idol": sc}, sessions=tmp_path / f"s{i}")(job())
        started, _, run_dir = host.started[0]
        (run_dir / "facts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines[:-1]))
        assert started["verdict"]() is None  # Wyll dead, Tav standing: the fight goes on
        (run_dir / "facts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
        assert started["verdict"]() == "wiped", sc.get("name")


def _goal_watch(monkeypatch, verdict, game_over=None):
    """The real GoalWatch over a run whose runner facts hold game_over (or None), with this run's live verdict."""
    monkeypatch.setattr(run_host.renv, "log", lambda *a, **k: None)
    r = SimpleNamespace(
        until_hit=None, facts_writer=lambda: SimpleNamespace(game_over=game_over), event=lambda *a, **k: None
    )
    return r, run_host.GoalWatch(cast(Any, r), verdict)


def test_a_maximise_run_is_not_stopped_or_called_game_over_when_every_member_reads_as_down(tmp_path, monkeypatch):
    party = [{"name": n, "level": 2, "dead": False, "downed": False} for n in ("Tav", "Gale")]
    lines = [
        {"v": 1, "kind": "mark", "t": T0, "game_t": 0.0, "mark": "run_start"},
        {"v": 1, "kind": "snapshot", "t": T0 + 5, "game_t": 5.0, "gold": 903, "party": party, "region": "Grove",
         "area": None, "areas": [], "combat": True, "inv": [], "quests": {}},
        {"v": 1, "kind": "event", "t": T0 + 9, "game_t": 9.0, "ev": "downed", "name": "Gale", "party": True},
        {"v": 1, "kind": "event", "t": T0 + 10, "game_t": 10.0, "ev": "downed", "name": "Tav", "party": True},
    ]  # fmt: skip
    max_sc = {k: v for k, v in SC.items() if k != "goal"} | {"maximise": {"fact": "gold"}}
    host = Host([[("exited", 5)]])
    SessionRun("m", host, scenarios={"e2e_sell_idol": max_sc}, sessions=tmp_path / "s")(job())
    started, _, run_dir = host.started[0]
    facts = run_dir / "facts.jsonl"
    facts.write_text("".join(json.dumps(r) + "\n" for r in lines))
    r, watch = _goal_watch(monkeypatch, started["verdict"])
    assert started["verdict"]() is None and not watch.check() and r.until_hit is None

    over = {"v": 1, "kind": "event", "t": T0 + 12, "game_t": 12.0, "ev": "game_over"}
    facts.write_text("".join(json.dumps(x) + "\n" for x in [*lines, over]))
    assert started["verdict"]() == "wiped"  # the facts file's Game Over, whichever the runner saw first
    r, watch = _goal_watch(monkeypatch, started["verdict"])
    assert watch.check() and (r.until_hit["verdict"], r.until_hit["label"]) == (
        "wiped",
        "the party was wiped (Game Over)",
    )


def test_a_maximise_run_has_no_count_on_its_stop_resumes_and_a_goal_run_keeps_it(tmp_path):
    # bench B3: max_stop_resumes (6) ended Sonnet's act1_gold_max at 20.9 of 45 min; the host's stop check decides
    max_sc = {k: v for k, v in SC.items() if k != "goal"} | {"maximise": {"fact": "gold"}}
    long_sc = {**max_sc, "caps": {**SC["caps"], "run_hours": 1.0}}
    # SC's cap is 15 min: seven 1-min processes leave 8 min (resumed), the eighth leaves 7, under the minimum
    for i, (sc, runs) in enumerate(((SC, 1 + cast(int, NO_RESUME.max_stop_resumes)), (long_sc, 10), (max_sc, 8))):
        host = Host([[("exited", 1)] * 10], undecided=True)
        SessionRun("m", host, scenarios={"e2e_sell_idol": sc}, sessions=tmp_path / f"s{i}")(job())
        assert len(host.hooks[0].runs) == runs, sc.get("maximise")


def test_a_bench_run_is_not_resumed_with_less_than_the_minimum_left():
    # v011-pilot act1_gold_max: -c7 started with 27 s left; a run's stop resumes share the minimum a fault resume has
    for recovery in (NO_RESUME, MAXIMISE):
        assert recovery.stop_resume_min_minutes == Recovery.resume_min_minutes == 8


def p01(man: dict, sc: dict, release_sha1: str | None) -> validate.Outcome:
    """validate.p01_suite for a run's manifest against a release that lists `sc` with the start save `release_sha1`
    (what release.build takes from the scenario file's start.save_sha1)."""
    versions = {"harness": man["versions"]["harness"], "bench": man["versions"]["bench"]}
    rs = {"digest": scenario.digest(sc), "save_sha1": release_sha1, "fingerprint": None}
    rel = validate.Release(man["versions"]["suite"], versions, {}, {sc["name"]: rs}, {})
    env = {"suite": rel.suite, "versions": versions, "scenario": sc["name"], "scenario_digest": rs["digest"]}
    return validate.p01_suite(validate.Loaded(Path("."), env, {}, man, {}, [], None, {}, sc, rs, {}), rel)


def test_a_save_start_runs_manifest_cites_its_start_saves_sha1_and_passes_p01(tmp_path):
    # bench live S2 windmill: the session runner wrote start_save_sha1 None into every series, so P01 rejected every
    # save-start run ("start save sha1 None != ca8dae13...")
    wm = pack.load_scenarios()["fight_act1_windmill"]
    save, want = wm["start"]["save"], wm["start"]["save_sha1"]
    host = Host([[("exited", 5)], [("exited", 5)]])
    sr = SessionRun("m", host, scenarios={"e2e_sell_idol": wm}, sessions=tmp_path, save_sha1={save: want}.get)
    sr(job())
    sr(job())
    for _, _, run_dir in host.started:
        man = json.loads((run_dir / "manifest.json").read_text())
        assert man["scenario"]["start_save_sha1"] == want
        assert p01(man, wm, want) == (True, "")
    # the sha1 is the save the run found, not the scenario's copy: another save is P01's to reject
    other = {save: "f" * 40}.get
    SessionRun("m", Host([[("exited", 5)]]), scenarios={"e2e_sell_idol": wm}, sessions=tmp_path / "o", save_sha1=other)(
        job()
    )
    man = json.loads(next((tmp_path / "o").glob("*/manifest.json")).read_text())
    assert man["scenario"]["start_save_sha1"] == "f" * 40 and p01(man, wm, want)[0] is False
    with pytest.raises(ValueError, match="start save .* changed since its first run"):  # a series holds one save
        SessionRun("m", host, scenarios={"e2e_sell_idol": wm}, sessions=tmp_path, save_sha1={save: "f" * 40}.get)(job())


def test_a_series_frozen_without_its_start_saves_sha1_takes_it(tmp_path):
    wm = pack.load_scenarios()["fight_act1_windmill"]
    save, want = wm["start"]["save"], wm["start"]["save_sha1"]
    host = Host([[("exited", 5)], [("exited", 5)]])
    SessionRun("m", host, scenarios={"e2e_sell_idol": wm}, sessions=tmp_path, save_sha1={}.get)(job())  # not there
    SessionRun("m", host, scenarios={"e2e_sell_idol": wm}, sessions=tmp_path, save_sha1={save: want}.get)(job())
    second = json.loads((host.started[1][2] / "manifest.json").read_text())
    assert second["scenario"]["start_save_sha1"] == want


def test_a_new_game_runs_manifest_cites_no_start_save_and_passes_p01(tmp_path):
    naut = scenario.load(HERE.parent / "scenarios" / "nautiloid.json")
    host = Host([[("exited", 5)]])
    SessionRun("m", host, scenarios={"e2e_sell_idol": naut}, sessions=tmp_path, save_sha1={"x": "y"}.get)(job())
    man = json.loads((host.started[0][2] / "manifest.json").read_text())
    assert man["scenario"]["start_save_sha1"] is None
    assert p01(man, naut, naut["start"].get("save_sha1")) == (True, "")


class FilesHost(Host):
    """A host whose run leaves `files` in its run dir as the session ends (written at the fake clock's time, inside
    the run's window) and whose record has `fields` too."""

    def __init__(self, scripts: list[list[tuple[str, float]]], files: dict[str, str], fields: dict | None = None):
        super().__init__(scripts)
        self.files, self.fields = files, fields or {}

    def record(self, job: dict, sc: dict, run_dir: Path, outcome) -> dict:
        for name, text in self.files.items():
            (run_dir / name).write_text(text)
            os.utime(run_dir / name, (self.clock[0], self.clock[0]))
        return super().record(job, sc, run_dir, outcome) | self.fields


def test_a_runs_result_fairness_is_its_streams_audit_and_passes_a01(tmp_path):
    """bench live S3 windmill: A01 rejected a clean pi run, `audit [0, 3, 0] != result.fairness {... 0}`: a session
    run's record had no fairness_flags (only a legacy series record had run_metrics), so result.json said zero. The
    fixture is that run's S001 streams cut to its three flagged calls (the party's own Hide, no longer flagged since
    the audit skips the party's own state) and two others."""
    s3 = HERE / "fixtures" / "s3_windmill"
    host = FilesHost([[("exited", 5)]], {f.name: f.read_text() for f in s3.iterdir()})
    run_one(tmp_path, host)(job())
    run_dir = host.started[0][2]
    res = json.loads((run_dir / "result.json").read_text())
    events = [json.loads(ln) for ln in (run_dir / "S001.events.jsonl").read_text().splitlines()]
    b = validate.Loaded(run_dir, {}, {}, {}, res, [], None, {"S001.events.jsonl": events}, SC, {}, {})
    assert consistency.a01_fairness(b) == (True, "")
    assert res["fairness"] == {"leak": 0, "check": 0, "blocks": 0}
    assert json.loads((run_dir / "runs.jsonl").read_text())["fairness_flags"]["kinds"] == {}


def test_a_runs_record_carries_the_legacy_run_metrics(tmp_path):
    # the session runner's record had none of runs.METRIC_FIELDS: no deaths, no time to the milestone
    fight = {"party": [{"name": "Tav", "downed": 2, "died": True}, {"name": "Wyll", "downed": 1, "died": False}]}
    hit = {"t": T0 + 90.04, "kind": "milestone", "milestone": "grove", "session": "S001"}
    files = {"S001.fights.jsonl": json.dumps(fight) + "\n", "runner_events.jsonl": json.dumps(hit) + "\n"}
    host = FilesHost([[("exited", 5)]], files, {"outcome": "reached", "milestone": "grove"})
    run_one(tmp_path, host)(job())
    rec = json.loads((host.started[0][2] / "runs.jsonl").read_text())
    assert set(METRIC_FIELDS) <= set(rec)
    assert rec["deaths"] == {"fights": 1, "downs": 3, "deaths": 1, "wipes": 0}
    assert rec["time_to_milestone_s"] == 90.0
    wipe = {"t": T0 + 60, "kind": "party_wipe", "class": "agent", "detail": "Game Over"}
    host = FilesHost([[("exited", 5)]], files, {"outcome": "failed", "verdict": "wiped", "failures": [wipe]})
    run_one(tmp_path / "w", host)(job())
    rec = json.loads((host.started[0][2] / "runs.jsonl").read_text())
    assert rec["deaths"]["wipes"] == 1 and rec["time_to_milestone_s"] is None  # failed: no milestone time
