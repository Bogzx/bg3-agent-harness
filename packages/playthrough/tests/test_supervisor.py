import json
import subprocess
import threading
from pathlib import Path

import pytest
from bg3ai import operator as op
from bg3play import config, operator, supervisor
from bg3play.adapters import legacy_cli
from bg3play.supervisor import SessionRequest, SessionResult, Supervisor, SupervisorError, oom_streak


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeRunner:
    """Plays scripted sessions: each takes the config's minutes on the fake clock and returns the next scripted
    (outcome, progress); `during` runs inside a session (e.g. a user stop)."""

    def __init__(self, clock: Clock, script: list[tuple[str, bool | None]], log: list):
        self.clock, self.script, self.log = clock, list(script), log
        self.requests: list[SessionRequest] = []
        self.during: dict[int, object] = {}

    def run_session(self, req: SessionRequest, stop: threading.Event) -> SessionResult:
        self.requests.append(req)
        self.log.append(("run", req.session))
        t0 = self.clock.t
        if req.session in self.during:
            self.during[req.session]()
        self.clock.t += req.config.session.minutes * 60
        outcome, progress = self.script.pop(0) if self.script else ("ok", True)
        if stop.is_set() and outcome == "ok":
            outcome = "stopped"
        return SessionResult(f"S{req.session:03d}", outcome, progress, t0, self.clock.t)


class FakeKeeper:
    def __init__(self, log: list):
        self.log = log

    def run_keeper(self, pt: str, result: SessionResult) -> None:
        self.log.append(("keeper", result.session))


def make(tmp_path: Path, script, hours=3.0, minutes=60.0, keeper=True):
    clock, log, events = Clock(), [], []
    pts = tmp_path / "playthroughs"
    (pts / "ilse").mkdir(parents=True)
    cfg = config.validate(
        {"v": 1, "name": "ilse", "session": {"minutes": minutes, "hours": hours}, "keeper": {"enabled": keeper}}
    )
    config.save(pts / "ilse", cfg)
    runner = FakeRunner(clock, script, log)
    sup = Supervisor(runner, FakeKeeper(log), tmp_path / "runtime", pts, clock, events.append)
    return sup, runner, log, events


def test_runs_sessions_to_the_budget_with_the_keeper_between(tmp_path: Path):
    sup, runner, log, events = make(tmp_path, [], hours=3.0)
    sup.start("ilse", wait=True)
    assert log == [("run", 1), ("keeper", "S001"), ("run", 2), ("keeper", "S002"), ("run", 3), ("keeper", "S003")]
    assert [r.resume for r in runner.requests] == [False, True, True]
    hist = sup.history("ilse")
    assert [h["session"] for h in hist] == ["S001", "S002", "S003"] and hist[0]["started"] == 1000.0
    assert hist[0]["operator"] is None  # the option is off: no guided mark
    assert sup.view() == {"playthrough": "ilse", "state": "idle", "detail": "hours budget spent", "session": "S003"}
    assert events[0]["state"] == "running" and events[-1]["state"] == "idle"


def test_stuck_nudge_after_two_sessions_without_progress(tmp_path: Path):
    sup, runner, _, _ = make(
        tmp_path, [("ok", False), ("ok", None), ("ok", False), ("ok", False), ("ok", True)], hours=6.0
    )
    sup.start("ilse", wait=True)
    stuck = [any("CHANGE APPROACH" in n for n in r.notes) for r in runner.requests]
    # None (unknown) doesn't count; S005 follows S003 + S004 without progress; S006 follows S004 + a progress one
    assert stuck == [False, False, False, False, True, False]


def test_crash_resume_note_and_error_stops(tmp_path: Path):
    sup, runner, log, _ = make(tmp_path, [("crash", None), ("ok", True), ("error", None)], hours=0)
    sup.start("ilse", wait=True)
    assert runner.requests[1].notes and "ended early (crash)" in runner.requests[1].notes[0]
    assert runner.requests[2].notes == ()
    assert ("keeper", "S003") not in log and sup.state == "idle" and sup.detail.startswith("session error")


def test_finished_story_ends_the_playthrough(tmp_path: Path):
    sup, runner, log, _ = make(tmp_path, [("ok", True), ("finished", True)], hours=0)
    sup.start("ilse", wait=True)
    assert len(runner.requests) == 2 and log[-1] == ("keeper", "S002") and sup.detail == "the story is finished"


def test_stop_finishes_the_session_then_resume_continues(tmp_path: Path):
    sup, runner, log, events = make(tmp_path, [], hours=0)
    runner.during[2] = sup.stop  # the user presses Stop during S002
    sup.start("ilse", wait=True)
    assert log == [("run", 1), ("keeper", "S001"), ("run", 2), ("keeper", "S002")]
    assert sup.history("ilse")[-1]["outcome"] == "stopped" and sup.view()["detail"] == "stopped"
    assert any(e["state"] == "stopping" for e in events)
    with pytest.raises(SupervisorError, match="resume it"):
        sup.start("ilse")
    runner.during[3] = sup.stop
    sup.resume("ilse", wait=True)
    assert runner.requests[2].session == 3 and runner.requests[2].resume


def test_refusals(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [])
    with pytest.raises(SupervisorError, match="nothing is running"):
        sup.stop()
    with pytest.raises(SupervisorError, match="no sessions to resume"):
        sup.resume("ilse")
    gate, entered = threading.Event(), threading.Event()

    def hold():
        entered.set()
        gate.wait(10)

    runner.during[1] = hold
    sup.start("ilse")  # on a thread
    assert entered.wait(10)
    with pytest.raises(SupervisorError, match="ilse is running"):
        sup.start("other")
    sup.stop()
    gate.set()
    sup.thread.join(10)
    assert sup.state == "idle" and len(runner.requests) == 1


def test_a_runner_exception_is_reported(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [])

    def boom():
        raise OSError("play.py missing")

    runner.during[1] = boom
    sup.start("ilse", wait=True)
    assert sup.state == "idle" and sup.detail == "OSError: play.py missing"


def test_launch_config_and_saved_on_start(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [("error", None)])
    cfg = supervisor.launch_config(
        config.load(tmp_path / "playthroughs" / "ilse"),
        {
            "profile": "codex",
            "brief": "a dwarf cleric",
            "difficulty": "Tactician",
            "session_minutes": 45,
            "recording": False,
        },
    )
    assert (cfg.agent.profile, cfg.character.brief, cfg.difficulty, cfg.session.minutes, cfg.recording.enabled) == (
        "codex",
        "a dwarf cleric",
        "Tactician",
        45.0,
        False,
    )
    with pytest.raises(config.ConfigError, match="unknown launch field"):
        supervisor.launch_config(cfg, {"api_key": "x"})
    with pytest.raises(config.ConfigError, match="difficulty"):
        supervisor.launch_config(cfg, {"difficulty": "Nightmare"})
    sup.start("ilse", wait=True, cfg=cfg)
    assert config.load(tmp_path / "playthroughs" / "ilse") == cfg and runner.requests[0].record is False


def test_a_guided_session_has_its_operator_counts_in_the_history(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [], hours=2.0)
    cfg = supervisor.launch_config(config.load(tmp_path / "playthroughs" / "ilse"), {"operator_messages": True})
    assert cfg.operator.messages is True
    sdir = supervisor.history_path(sup.runtime, "ilse").parent

    def guide():  # S001: one message sent and delivered into one of its results, one sent and still queued
        assert operator.post(sdir, True, {"text": "rest first"}, sup.clock() + 1)[0] == 201
        assert operator.post(sdir, True, {"text": "then go north"}, sup.clock() + 9)[0] == 201
        row = {"id": "m1", "t": sup.clock() + 2, "session": "S001", "tool": "look"}
        (sdir / op.DELIVERED).write_text(json.dumps(row) + "\n")

    runner.during[1] = guide
    sup.start("ilse", wait=True, cfg=cfg)
    assert [h["operator"] for h in sup.history("ilse")] == [
        {"enabled": True, "sent": 2, "delivered": 1},
        {"enabled": True, "sent": 0, "delivered": 0},
    ]


# ------------------------------------------------------------ the legacy CLI adapter


def req(**cfg) -> SessionRequest:
    return SessionRequest("ilse", 1, config.validate({"v": 1, "name": "ilse", **cfg}), resume=False)


def test_play_args():
    a = legacy_cli.play_args(
        "python3", Path("/repo"), req(session={"minutes": 45}), config.Agent(client="claude", model="opus")
    )
    assert [a[0], Path(a[1]), *a[2:4]] == ["python3", Path("/repo/runner/play.py"), "run", "--playthrough"]
    s = " ".join(a)
    # the default effort is medium (user 2026-10-22: medium for all)
    assert "--hours 0.75 --session-minutes 45 --client claude --model opus" in s and "--effort medium" in s
    assert "--keeper-effort low --keeper-minutes 5" in s
    a = legacy_cli.play_args(
        "py",
        Path("/r"),
        req(difficulty="Balanced", keeper={"enabled": False}, character={"brief": "a bard", "roleplay": "light"}),
        config.Agent(client="codex", model="gpt", effort="high"),
    )
    s = " ".join(a)
    assert "--effort high" in s and "--no-keeper" in a and "--difficulty Balanced" in s
    assert a[a.index("--character-brief") + 1] == "a bard" and "--roleplay light" in s


def test_profile_agent(tmp_path: Path):
    (tmp_path / "codex.toml").write_text('client = "codex"\nmodel = "gpt-5.5"\neffort = "high"\n')
    (tmp_path / "pi.toml").write_text('client = "pi"\nmodel = "x"\n[endpoint]\nprovider = "openrouter"\n')
    assert legacy_cli.profile_agent(tmp_path, "codex") == config.Agent("codex", "codex", "gpt-5.5", "high")
    with pytest.raises(SupervisorError, match=r"pi\.toml"):  # runner/profiles.py: no base_url, no model_info
        legacy_cli.profile_agent(tmp_path, "pi")
    with pytest.raises(SupervisorError, match="missing"):
        legacy_cli.profile_agent(tmp_path, "missing")


def test_pi_profile_runs_from_its_file_with_a_cost_cap():
    repo_profiles = Path(__file__).resolve().parents[3] / "profiles"
    agent = legacy_cli.profile_agent(repo_profiles, "deepseek-flash")
    assert (agent.client, agent.model, agent.effort) == ("pi", "deepseek-flash", "high")
    with pytest.raises(SupervisorError, match="cost cap"):
        legacy_cli.play_args("py", Path("/r"), req(), agent, repo_profiles)
    a = legacy_cli.play_args(
        "py", Path("/r"), req(session={"max_cost_usd": 2.5}, keeper={"enabled": True}), agent, repo_profiles
    )
    assert a[a.index("--profile") + 1] == str(repo_profiles / "deepseek-flash.toml")
    assert a[a.index("--max-cost") + 1] == "2.5" and "--no-keeper" in a
    assert "--client" not in a and "--keeper-effort" not in a
    with pytest.raises(SupervisorError, match="pick a pi client profile"):
        legacy_cli.play_args("py", Path("/r"), req(session={"max_cost_usd": 1.0}), config.Agent(client="pi", model="x"))
    claude = legacy_cli.play_args("py", Path("/r"), req(session={"max_cost_usd": 3.0}), config.Agent())
    assert claude[claude.index("--max-cost") + 1] == "3" and "--client" in claude
    assert "--max-cost" not in legacy_cli.play_args(
        "py", Path("/r"), req(), config.Agent()
    )  # no cap: today's command line


def test_result_from():
    e = {"session": "S004", "reason": "exited", "progress": True, "started": 1.0, "ended": 2.0}
    assert legacy_cli.result_from(e, None, 0, False) == SessionResult(
        "S004", "ok", True, 1.0, 2.0, detail="reason=exited exit=0"
    )
    assert legacy_cli.result_from(e, None, 0, True).outcome == "stopped"
    assert legacy_cli.result_from(dict(e, reason="crash"), None, 0, False).outcome == "crash"
    assert legacy_cli.result_from(e, None, 3, False).outcome == "crash"
    assert legacy_cli.result_from(e, e, 0, False).outcome == "error"  # no new session
    assert legacy_cli.result_from(None, None, 2, False).detail == "play.py exited 2 without a session"


class FakeProc:
    def __init__(self, on_exit, timeouts: int):
        self.on_exit, self.timeouts = on_exit, timeouts

    def wait(self, timeout=None):
        if self.timeouts:
            self.timeouts -= 1
            raise subprocess.TimeoutExpired("play.py", timeout)
        self.on_exit()
        return 0

    def poll(self):
        return None


def test_legacy_run_session_soft_stop(tmp_path: Path):
    runtime = tmp_path / "runtime"
    rj = runtime / "sessions" / "ilse" / "runner.json"
    rj.parent.mkdir(parents=True)
    rj.write_text(json.dumps({"history": [{"session": "S001", "reason": "exited"}]}))
    spawned = []

    def finish():
        assert (runtime / "STOP").exists()  # the soft stop reached play.py before it exited
        h = json.loads(rj.read_text())["history"]
        rj.write_text(
            json.dumps({"history": [*h, {"kind": "play", "session": "S002", "reason": "exited", "progress": False}]})
        )

    def spawn(args, cwd, log, env):
        spawned.append((args, cwd, env))
        return FakeProc(finish, timeouts=1)

    cli = legacy_cli.LegacyCli(tmp_path / "repo", runtime, spawn_fn=spawn, poll_s=0)
    stop = threading.Event()
    stop.set()
    res = cli.run_session(req(), stop)
    assert res.session == "S002" and res.outcome == "stopped" and res.progress is False
    assert spawned[0][1] == tmp_path / "repo" and Path(spawned[0][0][1]).parts[-2:] == ("runner", "play.py")
    assert spawned[0][2]["BG3AI_PROMPT_CONDITION"] == "rules+coaching"  # a playthrough's default condition


@pytest.mark.parametrize("on", [True, False])
def test_the_legacy_runner_gives_play_py_the_operator_dir_only_with_the_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: bool
):
    # Under the legacy CLI a queued message must reach play.py's bg3 server (it passes its BG3AI_* on), and a
    # shell's export must not reach a playthrough without the option
    monkeypatch.setenv("BG3AI_OPERATOR_DIR", "/elsewhere/sessions/other")
    runtime = tmp_path / "runtime"
    rj = runtime / "sessions" / "ilse" / "runner.json"
    spawned = []

    def spawn(args, cwd, log, env):
        spawned.append(env)
        rj.write_text(json.dumps({"history": [{"kind": "play", "session": "S001", "reason": "exited"}]}))
        return FakeProc(lambda: None, timeouts=0)

    cli = legacy_cli.LegacyCli(tmp_path / "repo", runtime, spawn_fn=spawn, poll_s=0)
    assert cli.run_session(req(operator={"messages": on}), threading.Event()).session == "S001"
    env = spawned[0]
    assert env.get("BG3AI_OPERATOR_DIR") == (str(runtime / "sessions" / "ilse") if on else None)


def test_sessions_the_runner_played_before_count(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [("error", None)])
    sup.played = lambda pt: 96  # a playthrough the legacy runner played 96 sessions of
    with pytest.raises(SupervisorError, match="already has 96 sessions"):
        sup.start("ilse")
    sup.resume("ilse", wait=True)
    assert runner.requests[0].session == 97 and runner.requests[0].resume


def test_a_stop_from_outside_ends_the_loop(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [("ok", True), ("stopped", None)], hours=4)  # e.g. `play.py stop`
    sup.start("ilse", wait=True)
    assert len(runner.requests) == 2 and sup.state == "idle" and sup.detail == "stopped"


def test_crashes_in_a_row_end_the_loop(tmp_path: Path):
    sup, runner, _, _ = make(tmp_path, [("crash", None), ("ok", True)] + [("crash", None)] * 5, hours=0)
    sup.start("ilse", wait=True)
    assert len(runner.requests) == 5 and sup.detail == "3 sessions crashed in a row"


def test_legacy_keeper_client_is_pis_only(tmp_path: Path):
    repo_profiles = Path(__file__).resolve().parents[3] / "profiles"
    cli = legacy_cli.LegacyCli(tmp_path, tmp_path / "runtime", profiles=repo_profiles)
    pi = req(agent={"profile": "deepseek-flash"}, session={"max_cost_usd": 1.0})
    client, profile = cli.keeper_client(pi.config) or ("", None)
    assert client == "pi" and profile.model == "deepseek-flash"
    assert cli.keeper_client(req().config) is None  # claude: play.py runs its own keeper
    assert cli.keeper_client(req(agent={"profile": "deepseek-flash"}, keeper={"enabled": False}).config) is None


def test_the_oom_streak_counts_game_deaths_by_oom_in_a_row():
    assert oom_streak([]) == (0, "")
    assert oom_streak([{"game_deaths": ["a"]}, {"game_deaths": ("b", "c")}]) == (3, "c")
    assert oom_streak([{"game_deaths": ["a"]}, {"game_deaths": ["", "b"]}]) == (1, "b")  # a crash that wasn't one
    assert oom_streak([{"game_deaths": ["a"]}, {"game_deaths": []}, {"game_deaths": ["b"]}]) == (1, "b")
    assert oom_streak([{"game_deaths": ["a"]}, {"outcome": "ok"}]) == (0, "")  # a history from before the field


def test_a_session_that_never_started_doesnt_count_as_played(tmp_path: Path):
    # B1: a "?" result (no agent, no game, refused spend) is kept in the history but plays nothing: Start is allowed
    # again and asks for session 1 as a new game, not a resume of S002
    sup, runner, _, _ = make(tmp_path, [], hours=0)
    runner.run_session = lambda req, stop: (runner.requests.append(req), SessionResult("?", "error", detail="x"))[1]
    sup.start("ilse", wait=True)
    assert sup.detail == "session error: x" and sup.sessions_played("ilse") == 0
    with pytest.raises(SupervisorError, match="no sessions to resume"):
        sup.resume("ilse")
    sup.start("ilse", wait=True)
    assert [(r.session, r.resume) for r in runner.requests] == [(1, False), (1, False)]


def test_shutdown_ends_the_running_session_now_without_the_keeper(tmp_path: Path):
    # B3: the server going down aborts the session (the runner's abort), writes its history row, runs no keeper
    sup, runner, log, _ = make(tmp_path, [], hours=0)
    entered, aborted = threading.Event(), threading.Event()
    sup.abort = aborted.set

    def play():
        entered.set()
        assert aborted.wait(10)

    runner.during[1] = play
    sup.start("ilse")  # on a thread
    assert entered.wait(10)
    sup.shutdown(10)
    assert not sup.thread.is_alive() and sup.state == "idle"
    assert [h["outcome"] for h in sup.history("ilse")] == ["stopped"] and log == [("run", 1)]
    sup.shutdown(10)  # idle: nothing to do
