# pyright: basic
import hashlib
import io
import json
import re
from pathlib import Path

import pytest
from bg3ai import hostos
from bg3harness import diskguard, pi_client
from bg3le_stand_in import RELEASED  # pyright: ignore[reportMissingImports]
from story_stand_in import PUBLISHED  # pyright: ignore[reportMissingImports]

from bg3bench import bg3le_pin, conditions, matrix, matrix_cli, saves, scenario, suite, tickets
from bg3bench.matrix import RunResult
from bg3bench.submission.pack import RELEASES

REPO = Path(__file__).resolve().parents[3]
PI = (REPO / "profiles" / "opus-5.5-pi.toml").read_text().replace('status = "offline"', 'status = "verified"')
CLAUDE = 'client = "claude"\nmodel = "claude-opus-5-5"\neffort = "high"\nstatus = "verified"\n'


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):
    """Runs start whatever this machine's free space (the disk refusal has its own test)."""
    monkeypatch.setattr(diskguard, "free_mb", lambda path: 10**9)


NAUTILOID = json.loads((Path(__file__).resolve().parents[1] / "scenarios" / "nautiloid.json").read_text())


def fake_repo(tmp_path: Path, spent: float = 0.0) -> Path:
    repo = tmp_path / "repo"
    (repo / "packages" / "bench" / "scenarios").mkdir(parents=True)
    (repo / "profiles").mkdir()
    (repo / "runtime").mkdir()
    for sc in (NAUTILOID, {**NAUTILOID, "name": "grove", "until": "grove"}):
        (repo / "packages" / "bench" / "scenarios" / f"{sc['name']}.json").write_text(json.dumps(sc))
    (repo / "profiles" / "pi.toml").write_text(PI)
    (repo / "profiles" / "claude.toml").write_text(CLAUDE)
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 20.0, "spent": spent}))
    return repo


def matrix_file(tmp_path: Path, body: str | None = None) -> Path:
    path = tmp_path / "night1.toml"
    path.write_text(
        body
        or """
name = "night1"
models = ["profiles/pi.toml", "profiles/claude.toml"]
scenarios = ["nautiloid", "grove"]
conditions = ["rules"]
repeats = 2
allow_gaps = true

[budget]
max_cost = { nautiloid = 2.5, grove = 4 }
"""
    )
    return path


class Clock:
    t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


GAME = Path("steam") / "steamapps" / "common" / "Baldurs Gate 3"


def no_setup(repo: Path) -> dict[str, str]:
    """An environment with nothing of this machine's: an empty Story folder path, bg3bench config dir and PATH in the
    repo, and no game, sniper runtime or input shim at the paths it names (bg3le: the repo's build/bg3le, none)."""
    return {
        "BG3AI_SAVE_DIR": str(repo / "Story"),
        tickets.CONFIG_ENV: str(repo / "bg3bench-config"),
        "PATH": str(repo / "bin"),
        "BG3AI_GAME_DIR": str(repo / GAME),
        "BG3AI_SNIPER_DIR": str(repo / "sniper"),
        "BG3AI_INPUT_LIB": str(repo / "bg3sdl" / "libbg3sdl.so"),
    }


def fake_game(repo: Path, environ: dict[str, str]) -> None:
    """The game a run launches, as the doctor's checks find it (matrix_cli.game_needs): BG3 fully installed through
    Steam, its native binary, the sniper runtime, a bg3le recording the suite's release pin, the input shim."""
    game = Path(environ["BG3AI_GAME_DIR"])
    (game / "bin").mkdir(parents=True, exist_ok=True)
    (game / "bin" / "bg3").write_bytes(b"\x7fELF")
    (game.parent.parent / "appmanifest_1086940.acf").write_text('"AppState"\n{\n\t"StateFlags"\t"4"\n}\n')
    Path(environ["BG3AI_SNIPER_DIR"]).mkdir(exist_ok=True)
    (Path(environ["BG3AI_SNIPER_DIR"]) / "run").write_text("")
    Path(environ["BG3AI_INPUT_LIB"]).parent.mkdir(exist_ok=True)
    Path(environ["BG3AI_INPUT_LIB"]).write_bytes(b"\x7fELF")
    lib = repo / "bg3le" / "libbg3le.so"
    lib.parent.mkdir(exist_ok=True)
    pin = bg3le_pin.release_sha256(RELEASES / f"{suite.suite_version()}.json")
    lib.write_bytes(RELEASED + (pin or "").encode())  # a run hashes the library's bytes, never BUILDINFO's line
    (lib.parent / "BUILDINFO").write_text(f"sha256: {pin}\n")
    environ[bg3le_pin.LIB_ENV] = str(lib)


def fake_node(environ: dict[str, str]) -> None:
    """A `node` on environ's PATH (node.exe too, for a Windows host's PATHEXT)."""
    bin_dir = Path(environ["PATH"])
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("node", "node.exe"):
        (bin_dir / name).write_text("")
        (bin_dir / name).chmod(0o755)


def ready(repo: Path) -> dict[str, str]:
    """An environment where everything setup_needs checks is in place: the game (fake_game), every profile's key,
    node and pi (npm's .bin/pi, and the package's bin script a Windows run starts), a Story folder holding the repo's
    start saves (their .lsv stands in for the published one: story_stand_in.PUBLISHED)."""
    environ = no_setup(repo)
    fake_game(repo, environ)
    keys = ("BG3AI_ANTHROPIC_API_KEY", "BG3AI_CODEX_ACCESS_TOKEN", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY")
    environ.update(dict.fromkeys(keys, "k"))
    fake_node(environ)
    story = Path(environ["BG3AI_SAVE_DIR"])
    story.mkdir(exist_ok=True)
    for f in (repo / "packages" / "bench" / "scenarios").glob("*.json"):
        start = json.loads(f.read_text()).get("start") or {}
        if start.get("kind") == "save" and start.get("save"):
            (story / start["save"]).mkdir(exist_ok=True)
            lsv = PUBLISHED + (start.get("save_sha1") or "").encode()
            (story / start["save"] / f"{start['save']}.lsv").write_bytes(lsv)
    pkg = repo / "tools" / "pi" / "node_modules" / pi_client.PI_PACKAGE
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "package.json").write_text(json.dumps({"bin": {"pi": "dist/cli.js"}}))
    (pkg / "dist").mkdir(exist_ok=True)
    (pkg / "dist" / "cli.js").write_text("")
    (repo / "tools" / "pi" / "node_modules" / ".bin").mkdir(exist_ok=True)
    (repo / "tools" / "pi" / "node_modules" / ".bin" / "pi").write_text("")
    return environ


def cli(repo, *argv, run_one=None, host=None, environ=None):
    """matrix_cli.main on `repo`; by default on a machine with everything set up (ready)."""
    out, clock = io.StringIO(), Clock()
    environ = ready(repo) if environ is None else environ
    code = matrix_cli.main(
        list(argv), repo=repo, run_one=run_one, host=host, now=clock.now, sleep=clock.sleep, out=out, environ=environ
    )
    return code, out.getvalue()


@pytest.mark.parametrize(
    ("status", "allow", "refused"),
    [
        ("", False, "profile status 'offline' (allow_unverified = true runs it)"),
        ('status = "offline"', False, "profile status 'offline' (allow_unverified = true runs it)"),
        ('status = "offline"', True, None),
        ('status = "unsupported"', True, "profile status 'unsupported'"),
    ],
)
def test_a_profile_never_played_live_needs_allow_unverified(tmp_path, status, allow, refused):
    repo = fake_repo(tmp_path)
    (repo / "profiles" / "claude.toml").write_text(f'client = "claude"\nmodel = "claude-opus-5-5"\n{status}\n')
    body = matrix_file(tmp_path).read_text()
    path = matrix_file(
        tmp_path, body.replace("allow_gaps = true", "allow_gaps = true\nallow_unverified = true") if allow else body
    )
    if refused is None:
        assert len(matrix_cli.load(path, repo)["jobs"]) == 8
    else:
        with pytest.raises(matrix_cli.MatrixFileError, match=re.escape(f"claude.toml: {refused}")):
            matrix_cli.load(path, repo)


def test_a_profile_is_checked_as_the_run_loads_it(tmp_path):
    repo = fake_repo(tmp_path)
    (repo / "profiles" / "pi.toml").write_text('client = "pi"\nmodel = "m"\nstatus = "verified"\n')
    with pytest.raises(matrix_cli.MatrixFileError, match=r"pi\.toml: pi needs an \[endpoint\] table"):
        matrix_cli.load(matrix_file(tmp_path), repo)


def test_plan_is_a_dry_run_table(tmp_path):
    repo = fake_repo(tmp_path, spent=1.5)
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path)))
    assert code == 0
    lines = out.splitlines()
    head = ["job", "client", "effort", "profile", "scenario", "condition", "max_cost", "reserve"]
    assert lines[0].split() == head
    pi = ["anthropic_claude-opus-5.5~nautiloid~rules~r1", "pi", "medium", "pi.toml", "nautiloid", "rules"]
    assert lines[1].split() == [*pi, "$2.50", "$2.50"]
    claude = next(ln.split() for ln in lines if ln.startswith("claude-opus-5-5~grove~rules~r1"))
    # never charged nor capped by the matrix (fixlive: its $0.25 stopped a Claude Code run)
    assert claude[1:] == ["claude", "high", "claude.toml", "grove", "rules", "-", "-"]
    assert "8 jobs (4 paid), reserve $13.00" in out
    assert "spent: $1.50 of $20.00" not in out and "$1.50 of $20.00 spent" in out
    # QA Q7-05: play.py's gaps are the legacy runner's: the default (session) runner's plan leaves them out
    assert "play.py lacks" not in out
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path)), "--runner", "legacy")
    assert code == 0 and "condition rules: a pilot (allow_gaps); play.py lacks a rules-only prompt" in out
    assert not (repo / "runtime" / "matrix").exists()  # nothing written


def test_run_status_resume(tmp_path):
    repo = fake_repo(tmp_path)
    path = matrix_file(tmp_path)
    calls = []

    def run_one(job):
        calls.append(job)
        if len(calls) == 3:
            return RunResult(None, False, False, None, "runner_error", True)
        return RunResult(f"{job['id']}#{len(calls)}", True, len(calls) % 2 == 1, 1.0, None, True)

    code, out = cli(repo, "status", "--matrix", str(path))
    assert code == 2  # no queue yet
    code, out = cli(repo, "run", "--matrix", str(path), run_one=run_one)
    assert code == 0 and out.rstrip().endswith("stopped: finished") and len(calls) == 9
    assert calls[0]["profile"] == str(repo / "profiles" / "pi.toml") and calls[0]["max_cost"] == 2.5
    code, out = cli(repo, "status", "--matrix", str(path))
    rows = {line.split()[0]: line for line in out.splitlines()[1:]}
    first = "anthropic_claude-opus-5.5~nautiloid~rules~r1"
    assert code == 0 and rows[first].split()[1:4] == ["done", "1", "pass"]
    assert "pending" not in out
    progress = json.loads((repo / "runtime" / "matrix" / "night1" / "progress.json").read_text())
    assert (progress["done"], progress["invalid_runs"], progress["spent_usd"]) == (8, 1, 0.0)  # charged by play.py
    code, out = cli(repo, "resume", "--matrix", str(path), run_one=run_one)
    assert code == 0 and len(calls) == 9


def test_status_of_an_invalid_and_an_interrupted_attempt(tmp_path):
    repo = fake_repo(tmp_path)
    path = matrix_file(tmp_path, 'name = "m"\nmodels = ["profiles/claude.toml"]\nscenarios = ["grove"]\n'
                       'conditions = ["rules"]\nrepeats = 2\n')  # fmt: skip
    answers = iter([RunResult(None, False, False, 0.0, "runner_error", True)] * 3 + [KeyboardInterrupt()])

    def run_one(job):
        out = next(answers)
        if isinstance(out, BaseException):
            raise out
        return out

    with pytest.raises(KeyboardInterrupt):
        cli(repo, "run", "--matrix", str(path), run_one=run_one)
    code, out = cli(repo, "status", "--matrix", str(path))
    assert code == 0 and "invalid: runner_error" in out and "running or interrupted" in out and "gave_up" in out


def test_status_does_not_count_a_refused_start_as_an_attempt(tmp_path):
    """Walk 2 M4: after a start the runner refused (Steam not running), status said `attempts 1` while the stop's
    next: line says a refused start is not an attempt. The queue holds it as an ended attempt with refused: true,
    and matrix.Matrix leaves it out of max_reruns: the table counts as the matrix does."""
    repo = fake_repo(tmp_path)
    path = matrix_file(tmp_path, 'name = "m"\nmodels = ["profiles/claude.toml"]\nscenarios = ["grove"]\n'
                       'conditions = ["rules"]\n')  # fmt: skip
    why = "start refused: SteamNotOffline: Steam isn't running"
    refused = RunResult(None, False, False, 0.0, why, True, refused=True)
    code, out = cli(repo, "run", "--matrix", str(path), run_one=lambda job: refused)
    assert code == 1 and f"stopped: refused: {why}" in out and "(a refused start is not an attempt)" in out
    code, out = cli(repo, "status", "--matrix", str(path))
    row = out.splitlines()[1].split()
    assert code == 0 and row[1:3] == ["pending", "0"]
    ok = RunResult("r1", True, True, 1.0, None, True)
    assert cli(repo, "run", "--matrix", str(path), run_one=lambda job: ok)[0] == 0
    row = cli(repo, "status", "--matrix", str(path))[1].splitlines()[1].split()
    assert row[1:3] == ["done", "1"]


def test_too_little_disk_for_the_jobs_recording_starts_no_run(tmp_path, monkeypatch):
    """Launch 2026-10-29: 7.3 GB free on the runtime disk, a recording ~16 MB a minute plus its evidence video. A job doesn't start
    under 4 GB + its cap in minutes x 16 MB free on the runtime filesystem; the matrix stops like at the budget, and
    resumes once there is room."""
    repo = fake_repo(tmp_path)
    path = matrix_file(tmp_path)
    free, seen = {"mb": 5000}, []

    def free_mb(p):
        seen.append(p)
        return free["mb"]

    monkeypatch.setattr(diskguard, "free_mb", free_mb)
    calls = []
    run_one = lambda job: calls.append(job) or RunResult("r", True, True, 1.0, None, True)
    hours = scenario.load(repo / "packages" / "bench" / "scenarios" / "nautiloid.json")["caps"]["run_hours"]
    need = 4096 + round(hours * 60 * 16)
    code, out = cli(repo, "run", "--matrix", str(path), run_one=run_one)
    assert code == 1 and calls == [] and seen == [repo / "runtime"]
    assert out.rstrip().endswith(
        f"stopped: disk: 5000 MB free on {repo / 'runtime'} < {need} MB (4096 + {hours * 60:g} min x 16 MB)"
    )
    progress = json.loads((repo / "runtime" / "matrix" / "night1" / "progress.json").read_text())
    assert progress["stop_reason"].startswith("disk: 5000 MB free")
    monkeypatch.setenv(diskguard.FLOOR_MB_ENV, "100")  # configurable
    monkeypatch.setenv(diskguard.PER_MIN_ENV, "1")
    code, out = cli(repo, "resume", "--matrix", str(path), run_one=run_one)
    assert code == 0 and len(calls) == 8


def test_the_budget_stop_is_exit_1(tmp_path):
    repo = fake_repo(tmp_path, spent=19.0)
    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path)), run_one=lambda job: None)
    assert code == 1 and out.rstrip().endswith(f"stopped: {matrix.BUDGET}")


def test_run_refuses_a_condition_play_py_lacks(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    body = matrix_file(tmp_path).read_text().replace("allow_gaps = true", "")
    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), "--runner", "legacy")
    assert code == 2 and "play.py can't play 'rules' yet" in capsys.readouterr().err
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)))
    assert code == 0 and "--runner legacy" not in out  # QA Q7-05: not the default runner's refusal
    assert "condition rules through claude: refused by run; a session run lacks claude reads" in out
    assert "through pi" not in out  # pi plays rules exactly
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)), "--runner", "legacy")
    assert code == 0 and "condition rules: refused by run --runner legacy" in out


def test_run_without_run_one_plays_run_session_on_the_host(tmp_path, capsys):
    from test_session_run import Host

    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    code, _ = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, body)))
    assert code == 2 and "no run_session host" in capsys.readouterr().err  # the CLI alone has no host yet
    code, _ = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), host=Host([]))
    assert code == 2 and "can't play rules exactly" in capsys.readouterr().err  # claude's prompt is coached
    body += "\nallow_gaps = true"
    host = Host([[("exited", 5)]], cost=None)
    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), host=host)
    assert code == 0 and out.rstrip().endswith(f"stopped: {matrix.FINISHED}")
    ((_job, sc, run_dir),) = host.started
    assert sc == scenario.load(repo / "packages" / "bench" / "scenarios" / "nautiloid.json")  # v2, not resolved
    assert run_dir.parent == repo / "runtime" / "sessions" and (run_dir / "result.json").is_file()
    assert json.loads((run_dir / "result.json").read_text())["pilot"] == [conditions.GAP_CLAUDE_PROMPT]
    assert not (repo / "runtime" / "matrix" / "m" / "scenarios").exists()  # resolved files are the legacy path's


def test_run_stops_when_the_host_says_stopped(tmp_path):
    from test_session_run import Host

    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    body += "\nallow_gaps = true"
    host = Host([[("exited", 5)]], cost=None)
    host.stopped = True  # LiveRunHost.stopped: a signal or runtime/STOP
    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), host=host)
    assert code == 1 and out.rstrip().endswith(f"stopped: {matrix.STOPPED}") and host.started == []


def test_run_without_run_one_builds_the_legacy_adapter(tmp_path, monkeypatch):
    repo = fake_repo(tmp_path)
    seen = []
    kwdefaults = matrix_cli.legacy_cli.LegacyCli.__init__.__kwdefaults__
    monkeypatch.setitem(kwdefaults, "execute", lambda cmd, env: seen.append(cmd) or 2)
    path = matrix_file(tmp_path)
    code, out = cli(repo, "run", "--matrix", str(path), "--runner", "legacy")
    # the adapter ran play.py in the fake repo; no run record: an invalid run with an unknown cost stops the matrix
    assert code == 1 and out.rstrip().endswith(f"stopped: {matrix.COST_UNKNOWN}")
    assert seen[0][1] == str(repo / "runner" / "play.py") and "--profile" in seen[0] and "--max-cost" in seen[0]
    # the job's scenario goes to play.py as its resolved file, written into the matrix folder
    resolved = repo / "runtime" / "matrix" / "night1" / "scenarios" / "nautiloid.json"
    assert seen[0][3:5] == ["--scenario-file", str(resolved)]
    want = scenario.resolve(scenario.load(repo / "packages" / "bench" / "scenarios" / "nautiloid.json"))
    assert json.loads(resolved.read_text()) == want
    assert json.loads((resolved.parent / "grove.json").read_text())["until"] == "grove"


def test_a_scenario_the_legacy_runner_cant_stop_is_refused(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    sc = {**NAUTILOID, "name": "gold", "goal": {"gold": {"gte": 1000}}}
    del sc["until"]
    (repo / "packages" / "bench" / "scenarios" / "gold.json").write_text(json.dumps(sc))
    body = "name = 'm'\nscenarios = ['gold']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)))
    assert code == 0 and "scenario gold" not in out  # run_session plays any goal
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)), "--runner", "legacy")
    assert code == 0 and "scenario gold: refused by run --runner legacy" in out
    gaps = matrix_file(tmp_path, body + "\nallow_gaps = true")
    code, _ = cli(repo, "run", "--matrix", str(gaps), "--runner", "legacy")
    assert code == 2 and "gold: goal" in capsys.readouterr().err


def test_a_scenario_that_is_not_ready_is_skipped_visibly(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    note = {"where": "w", "objective": "o"}
    start = {"kind": "save", "save": None, "save_sha1": None, "needs_save": "Act 1, the Grove", "note": note}
    char = {"name": "Tav", "brief": "b"}
    for name, st in (("unmade", start), ("refused", {**start, "save": "Tav-1__SCN-refused", "not_ready": "refused"})):
        st = {k: v for k, v in st.items() if name == "unmade" or k != "needs_save"}
        sc = {**NAUTILOID, "name": name, "start": st, "profile": {"character": char}}
        (repo / "packages" / "bench" / "scenarios" / f"{name}.json").write_text(json.dumps(sc))
    body = "name = 'm'\nscenarios = ['nautiloid', 'unmade', 'refused']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)))
    assert code == 0 and "1 job (0 paid)" in out
    assert "scenario refused: skipped, not ready: refused" in out
    assert "scenario unmade: skipped, not ready: no start save yet (start.needs_save: where to make it)" in out
    calls = []
    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, body)), run_one=lambda job: calls.append(job)
                    or RunResult("r", True, True, 0.0, None, True))  # fmt: skip
    assert code == 0 and [j["scenario"] for j in calls] == ["nautiloid"] and "scenario unmade: skipped" in out
    only = body.replace("'nautiloid', ", "").replace("name = 'm'", "name = 'm2'")
    code, _ = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, only)), run_one=lambda job: None)
    assert code == 2 and "no scenario of it is ready" in capsys.readouterr().err


def test_a_changed_matrix_file_is_refused(tmp_path, capsys):
    repo = fake_repo(tmp_path)
    path = matrix_file(tmp_path)
    cli(repo, "run", "--matrix", str(path), run_one=lambda job: RunResult("r", True, True, 0.0, None, True))
    changed = path.read_text().replace("repeats = 2", "repeats = 3")
    code, _ = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, changed)), "--runner", "legacy")
    assert code == 2 and "another plan" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("name = 'a b'", "slug"),
        ("name = 'm'\nrepeats = 0", "repeats"),
        ("name = 'm'\nscenarios = []", "scenarios must be"),
        ("name = 'm'\nscenarios = ['nope']", "no scenario 'nope'"),
        ("name = 'm'\nscenarios = ['grove']\n[budget]\nmax_cost = { grove = -1 }", "USD > 0"),
        ("name = 'm'\nscenarios = ['grove']\n[budget]\nmax_cost = { nautiloid = 1 }", "not in the matrix"),
        ("name = 'm'\nscenarios = ['grove']\nmodels = ['profiles/none.toml']", "none.toml"),
        ("name = 'm'\nscenarios = ['grove']\nmodels = ['packages/bench/scenarios/grove.json']", "grove.json"),
        ("name = 'm'\nscenarios = ['grove']\nmodels = ['profiles/bare.toml']", "bare.toml: model must be a non-empty string"),
        ("name = 'm'\nscenarios = ['grove']\nmodels = ['profiles/pi.toml']\nconditions = ['rules']", "spends money"),
        ("name = 'm'\nscenarios = ['grove', 'grove']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']",
         "duplicate"),
        ("name = 'm'\nscenarios = ['grove']\nmodels = ['profiles/claude.toml']\nconditions = ['nope']", "nope"),
        ("name = 'm'\nscenarios = ['grove']\n[budget]\nshared = 'runtime/b.json'", "lists budget files"),
        ("name = 'm'\nscenarios = ['grove']\n[budget]\nshared = ['runtime/budget.json']", "twice"),
        ("not toml =", "night1.toml"),
        ("name = 'm'\nscenarios = ['grove']\n[[group]]\nscenarios = ['grove']", "either [[group]]"),
        ("name = 'm'\n[[group]]\nscenarios = ['nope']", "no scenario 'nope'"),
        ("name = 'm'\n" + "[[group]]\nscenarios = ['grove']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']\n" * 2,
         "two groups share"),
    ],
)  # fmt: skip
def test_bad_matrix_files_are_refused(tmp_path, capsys, body, why):
    repo = fake_repo(tmp_path)
    (repo / "profiles" / "bare.toml").write_text('client = "pi"\n')
    code, _ = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)))
    assert code == 2 and why in capsys.readouterr().err


def test_plan_with_an_unreadable_budget(tmp_path):
    repo = fake_repo(tmp_path)
    (repo / "runtime" / "budget.json").unlink()
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path)))
    assert code == 0 and "unreadable" in out and "run refuses to start" in out
    assert 'write {"cap": USD, "spent": 0} to it' in out


def test_plan_and_run_name_every_fix_at_once(tmp_path, capsys):
    """QA Q1-16: a Claude Code matrix took three attempts, one refusal each (an offline profile, the session gap, no
    budget file), and the budget's said nothing about what to write. plan shows them all with their fixes and run
    refuses with all of them."""
    from test_session_run import Host

    repo = fake_repo(tmp_path)
    (repo / "profiles" / "claude.toml").write_text(CLAUDE.replace("verified", "offline"))
    (repo / "runtime" / "budget.json").unlink()
    path = matrix_file(tmp_path, "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\n"
                       "conditions = ['rules']")  # fmt: skip
    code, out = cli(repo, "plan", "--matrix", str(path))
    err = capsys.readouterr().err
    assert code == 2 and "claude.toml: profile status 'offline' (allow_unverified = true runs it)" in err
    assert "1 job (0 paid)" in out  # the table and every note, not only the first refusal
    assert "condition rules through claude: refused by run; a session run lacks" in out
    assert "(allow_gaps = true runs it as a pilot)" in out
    assert 'no budget file): run refuses to start; write {"cap": USD, "spent": 0} to it' in out
    code, _ = cli(repo, "run", "--matrix", str(path), host=Host([]))
    lines = capsys.readouterr().err.splitlines()
    assert code == 2 and lines[0] == "refusing: this matrix can't run yet; each line names its fix:"
    assert len(lines) == 4 and "allow_unverified = true runs it" in lines[1]
    assert "can't play rules exactly" in lines[2] and "set allow_gaps = true" in lines[2]
    assert "budget.json: no budget file): write {" in lines[3] and "a cap of 0 runs it" in lines[3]
    assert not (repo / "runtime" / "matrix" / "m").exists()  # refused before the queue


def test_a_subscription_matrix_runs_on_a_zero_cap_budget(tmp_path):
    """The fix the budget refusal names: a claude run is never charged, so {"cap": 0, "spent": 0} runs it."""
    repo = fake_repo(tmp_path)
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 0, "spent": 0}))
    path = matrix_file(tmp_path, "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\n"
                       "conditions = ['rules']\nallow_gaps = true")  # fmt: skip
    calls = []

    def run_one(job):
        calls.append(job)
        return RunResult(f"{job['id']}#1", True, True, 0.4, None, True)

    code, out = cli(repo, "run", "--matrix", str(path), run_one=run_one)
    assert code == 0 and out.rstrip().endswith(f"stopped: {matrix.FINISHED}") and len(calls) == 1


GROUPS = """
name = "pilot"
allow_gaps = true

[[group]]
models = ["profiles/pi.toml"]
scenarios = ["nautiloid"]
conditions = ["rules", "rules+coaching@1a2b3c4d"]
repeats = 2

[[group]]
models = ["profiles/claude.toml"]
scenarios = ["nautiloid"]
conditions = ["rules+coaching@1a2b3c4d"]

[budget]
max_cost = { nautiloid = 0.25 }
"""


def test_groups_merge_repeat_major(tmp_path):
    m = matrix_cli.load(matrix_file(tmp_path, GROUPS), fake_repo(tmp_path))
    assert [(j["model"], j["condition"], j["repeat"]) for j in m["jobs"]] == [
        ("anthropic/claude-opus-5.5", "rules", 1),
        ("anthropic/claude-opus-5.5", "rules+coaching@1a2b3c4d", 1),
        ("claude-opus-5-5", "rules+coaching@1a2b3c4d", 1),
        ("anthropic/claude-opus-5.5", "rules", 2),
        ("anthropic/claude-opus-5.5", "rules+coaching@1a2b3c4d", 2),
    ]
    assert m["conditions"] == ["rules", "rules+coaching@1a2b3c4d"]
    code, out = cli(fake_repo(tmp_path / "b"), "plan", "--matrix", str(matrix_file(tmp_path, GROUPS)))
    assert code == 0 and "5 jobs (4 paid), reserve $1.00" in out


def test_order_cell_runs_every_repeat_of_a_cell_before_the_next(tmp_path):
    m = matrix_cli.load(matrix_file(tmp_path, 'order = "cell"\n' + GROUPS), fake_repo(tmp_path))
    assert [(j["model"], j["condition"], j["repeat"]) for j in m["jobs"]] == [
        ("anthropic/claude-opus-5.5", "rules", 1),
        ("anthropic/claude-opus-5.5", "rules", 2),
        ("anthropic/claude-opus-5.5", "rules+coaching@1a2b3c4d", 1),
        ("anthropic/claude-opus-5.5", "rules+coaching@1a2b3c4d", 2),
        ("claude-opus-5-5", "rules+coaching@1a2b3c4d", 1),
    ]
    with pytest.raises(matrix_cli.MatrixFileError, match="order must be one of repeat, cell"):
        matrix_cli.load(matrix_file(tmp_path, 'order = "scenario"\n' + GROUPS), fake_repo(tmp_path / "b"))


def test_the_pilot_matrix_loads_in_this_repo():
    repo = Path(__file__).resolve().parents[3]
    m = matrix_cli.load(repo / "packages" / "bench" / "matrices" / "pilot-2026-10-22.toml", repo)
    paid = [j for j in m["jobs"] if j["client"] in matrix.PAID_CLIENTS]
    assert len(paid) == 6 and sum(j["max_cost"] for j in paid) <= 1.5  # the DeepSeek budget
    assert [j["client"] for j in m["jobs"]].count("claude") == 2  # both conditions, like DeepSeek (pi r14)


def test_the_try_claude_code_matrix_plans_with_nothing_to_fix(tmp_path):
    """QA Q1-03: one ready matrix for a Claude Code login. With the budget its comment names, plan has one unpaid
    job, no refusal and no skipped scenario, and run would refuse nothing."""
    real = Path(__file__).resolve().parents[3]
    repo = tmp_path / "repo"
    (repo / "runtime").mkdir(parents=True)
    for d in ("packages", "profiles"):
        (repo / d).symlink_to(real / d)
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 0, "spent": 0}))
    path = real / "packages" / "bench" / "matrices" / "try-claude-code.toml"
    code, out = cli(repo, "plan", "--matrix", str(path))
    assert code == 0 and "1 job (0 paid), reserve $0.00" in out
    (row,) = [ln.split() for ln in out.splitlines()[1:2]]
    assert row[1:6] == ["claude", "medium", "opus-5.5-claude-code.toml", "fight_act1_grove_gate", "rules"]
    assert "skipped" not in out and "refused by run;" not in out and "unreadable" not in out
    unverified: list[str] = []
    m = matrix_cli.load(path, repo, unverified)
    assert unverified == [] and matrix_cli.run_refusals(m, unverified, "session") == []


def test_the_community_v013_matrix_plans_one_countable_submittable_run(tmp_path):
    """QA Q6-05: SUBMIT.md's step 2 named no matrix a run of the current suite can be submitted from (the pilot and
    the try matrices play coaching or allow_gaps, so their runs are pilot). community-v013.toml plans one paid pi run
    of a bench-v0.13 scenario with a published start save, under rules with no gap, nothing to fix, nothing skipped."""
    real = Path(__file__).resolve().parents[3]
    repo = tmp_path / "repo"
    (repo / "runtime").mkdir(parents=True)
    for d in ("packages", "profiles"):
        (repo / d).symlink_to(real / d)
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 3.0, "spent": 0}))  # the file's comment
    path = real / "packages" / "bench" / "matrices" / "community-v013.toml"
    code, out = cli(repo, "plan", "--matrix", str(path))
    assert code == 0 and "1 job (1 paid), reserve $1.40" in out
    # the session runner (play.py bench run's) refuses nothing, and the legacy runner's lines are left out (QA Q7-05)
    assert "skipped" not in out and "refused" not in out and "unreadable" not in out
    assert "a pilot (allow_gaps)" not in out
    unverified: list[str] = []
    m = matrix_cli.load(path, repo, unverified)
    assert unverified == [] and matrix_cli.run_refusals(m, unverified, "session") == []
    assert m["allow_gaps"] is False and not m["skipped"]
    (job,) = m["jobs"]
    assert job["client"] == "pi" and job["max_cost"] == 1.4
    assert conditions.session_gaps(job["condition"], job["client"]) == []  # no gap: not labelled pilot
    # a bench-v0.13 run: the release takes tickets (submittable), lists the scenario and the start save it names
    assert suite.suite_version() == "bench-v0.13"
    release = json.loads((real / "packages" / "bench" / "releases" / "bench-v0.13.json").read_text())
    assert release["tickets"] and job["condition"] in release["conditions"]
    sc = m["scenarios"][job["scenario"]]
    assert not sc.get("holdout") and release["scenarios"][job["scenario"]]["save"] == sc["start"]["save"]
    published = saves.load()["bench-v0.13"][sc["start"]["save"]]
    assert published.sha256 and job["scenario"] in published.scenarios
    assert sc["start"]["save"] in path.read_text()  # the comment names the save to install


def community_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    """A repo of this checkout's packages and profiles, a budget for community-v013.toml; (repo, matrix, start save)."""
    repo = tmp_path / "repo"
    (repo / "runtime").mkdir(parents=True)
    for d in ("packages", "profiles"):
        (repo / d).symlink_to(REPO / d)
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 3.0, "spent": 0}))  # room for its $1.40
    path = REPO / "packages" / "bench" / "matrices" / "community-v013.toml"
    sc = scenario.load(REPO / "packages" / "bench" / "scenarios" / "fight_act1_windmill.json")
    return repo, path, sc["start"]["save"]


def test_plan_names_everything_a_community_run_still_needs_with_its_fix(tmp_path, monkeypatch):
    """QA Q7-04: on a new Windows machine the plan named only the budget file. It also names the start save that
    isn't in the Story folder the run uses, the profile's API key that is neither in the environment nor in the
    repo's .env, pi that can't start (no node, not installed), and no site login (no ticket: the site takes the run
    into review)."""
    monkeypatch.setattr(hostos, "WINDOWS", False)  # npm's .bin/pi (Windows: the test below)
    repo, path, save = community_repo(tmp_path)
    environ = no_setup(repo)
    story, cfg = Path(environ["BG3AI_SAVE_DIR"]), Path(environ[tickets.CONFIG_ENV])
    story.mkdir()
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    pi = repo / "tools" / "pi" / "node_modules" / ".bin" / "pi"
    game, lib = repo / GAME, repo / "build" / "bg3le" / "dist" / "libbg3le.so"
    launch = "the run can't launch the game"
    assert code == 0 and [ln for ln in out.splitlines() if ln.startswith(("missing: ", "not logged in"))] == [
        # walk 2 M4: on a machine without the game, bg3le and the shim, plan named none of them (the doctor's lines)
        (
            f"missing: no Steam manifest at {game.parent.parent / 'appmanifest_1086940.acf'}: BG3 (app 1086940) "
            f"isn't installed through Steam in any library libraryfolders.vdf lists: {launch}; install Baldur's "
            "Gate 3 through Steam (native Linux build) and let Steam finish"
        ),
        # no native line while the install line FAILs (review-197 nit 1)
        (
            f"missing: no {repo / 'sniper'}/run: install 'Steam Linux Runtime 3.0 (sniper)' in Steam: {launch}; "
            "install 'Steam Linux Runtime 3.0 (sniper)' from the Steam library (Tools)"
        ),
        (
            f"missing: no {lib}: run tools/build_bg3le.sh (about 6 GB of RAM at BG3LE_JOBS=4; set BG3LE_JOBS=2 on a "
            f"16 GB machine; never while the game runs): {launch}; download the verified prebuilt: python3 "
            "tools/bg3le_prebuilt.py fetch; or build it: tools/build_bg3le.sh (Docker; set BG3LE_JOBS=2 on a 16 GB "
            "machine; 8-11 min the first time and about 12 GB of disk; never while the game runs); a counted Linux run needs the exact bg3le its "
            "release file pins (a release that pins none yet is not published, and the site takes no run of it); from "
            "bench-v0.13 on, a build at the release's tag gives it; any other build plays local runs only "
            "(docs/SETUP.md#which-bg3le-a-counted-run-needs)"
        ),
        (
            f"missing: no input shim at {repo / 'bg3sdl' / 'libbg3sdl.so'} (the agent's clicks and keys go through "
            f"it): {launch}; python3 tools/bg3le_prebuilt.py fetch (the prebuilt carries the shim), or "
            "native/bg3sdl/build.sh after tools/build_bg3le.sh (it compiles against that build's "
            "sysroot, in Docker)"
        ),
        (
            f"missing: start save {save} (scenario fight_act1_windmill) is not in the Story save folder {story}: "
            f"the run's start fails; download {save}.zip from the site's Submit page, then run bg3bench saves "
            "install <the zip>"
        ),
        (
            "missing: DEEPSEEK_API_KEY (the profile's api_key_env) is set neither in the env nor in "
            f"{repo / '.env'}: the run's start fails; put DEEPSEEK_API_KEY=<your key> in {repo / '.env'}"
        ),
        (
            "missing: pi doesn't start (no node on PATH), which deepseek-flash.toml plays through: the run's start "
            "fails; in tools/pi run npm ci --ignore-scripts (Node.js 22.19 or newer)"
        ),
        (
            f"not logged in to the site (no site URL (--site or ${tickets.SITE_ENV})): the run plays without a "
            "ticket and the site takes it into review; run `uv run bg3bench login --site https://benchmark.bogdantruta.com`, "
            "or with another site's https:// address, the address your browser shows on the site"
        ),
    ]
    # each made ready in turn: its line goes
    fake_game(repo, environ)
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and launch not in out
    (story / save).mkdir()
    (story / save / f"{save}.lsv").write_bytes(PUBLISHED + scenario_save_sha1(save).encode())
    (repo / ".env").write_text("DEEPSEEK_API_KEY=sk-not-a-real-key\n")
    fake_node(environ)
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert f"missing: pi doesn't start (no {pi}), which deepseek-flash.toml" in out
    pi.parent.mkdir(parents=True)
    pi.write_text("")
    cfg.mkdir()
    (cfg / tickets.SITE_FILE).write_text("https://site.test\n")
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and "not logged in to the site (no site token in " + str(cfg / tickets.SITE_TOKEN) + ")" in out
    (cfg / tickets.SITE_TOKEN).write_text("token\n")
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and "missing" not in out and "not logged in" not in out
    assert "sk-not-a-real-key" not in out and "token" not in out.replace("site token", "")
    (repo / ".env").unlink()  # the key from the environment does as well
    code, out = cli(repo, "plan", "--matrix", str(path), environ={**environ, "DEEPSEEK_API_KEY": "k"})
    assert code == 0 and "missing" not in out


def scenario_save_sha1(save: str) -> str:
    """The published sha1 of a start save of this checkout's scenarios (saves.json's)."""
    for f in (REPO / "packages" / "bench" / "scenarios").glob("*.json"):
        start = json.loads(f.read_text()).get("start") or {}
        if start.get("save") == save:
            return start["save_sha1"]
    raise KeyError(save)


@pytest.mark.parametrize("lsv", [None, b"another save's .lsv"])
def test_a_start_save_folder_without_the_published_lsv_is_named_with_its_fix(tmp_path, monkeypatch, lsv):
    """Walk 2 M4: an empty folder named as the start save passed setup_needs, and the runner, finding no save in it
    ("SaveTime unreadable"), left the game at the main menu as for a new game; a folder holding another save's .lsv
    would load and play from the wrong start. Both are named, with the fix, and `bench run` refuses them."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, save = community_repo(tmp_path)
    environ = {**ready(repo), "DEEPSEEK_API_KEY": "k"}
    story = Path(environ["BG3AI_SAVE_DIR"])
    (story / save / f"{save}.lsv").unlink()
    if lsv is not None:
        (story / save / "other.lsv").write_bytes(lsv)
    held = "holds no single .lsv" if lsv is None else (
        f"holds a .lsv of sha1 {hashlib.sha1(lsv).hexdigest()}, not {scenario_save_sha1(save)}"
    )  # fmt: skip
    need = (
        f"missing: start save {save} (scenario fight_act1_windmill) in {story} {held}: the run would not start from "
        f"the published save; move that folder out of {story}, download {save}.zip from the site's Submit page, "
        "then run bg3bench saves install <the zip>"
    )
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and [ln for ln in out.splitlines() if ln.startswith("missing: ")] == [need]
    code, out = cli(repo, "run", "--matrix", str(path), environ=environ, host=object())
    assert code == 2 and not (repo / "runtime" / "matrix").exists() and not (repo / "runtime" / "sessions").exists()
    # the published .lsv: nothing missing
    (story / save / "other.lsv").unlink(missing_ok=True)
    (story / save / f"{save}.lsv").write_bytes(PUBLISHED + scenario_save_sha1(save).encode())
    assert "missing" not in cli(repo, "plan", "--matrix", str(path), environ=environ)[1]


def test_a_stale_bg3le_is_named_unless_the_launcher_is_told_to_allow_it(tmp_path, monkeypatch):
    """The launcher refuses a bg3le built without every patches/bg3le patch unless BG3AI_ALLOW_STALE_BG3LE=1
    (bg3harness.game.controller.bg3le_problems); setup_needs names it the same way (the doctor's bg3le line)."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo = fake_repo(tmp_path)
    (repo / "patches" / "bg3le").mkdir(parents=True)
    (repo / "patches" / "bg3le" / "0001-a.patch").write_text("a\n")
    environ = ready(repo)
    stale = [n for n in matrix_cli.game_needs(repo, environ) if "stale" in n]
    assert len(stale) == 1 and stale[0].startswith(f"stale build {repo / 'bg3le'}: missing 0001-a.patch")
    assert matrix_cli.game_needs(repo, {**environ, "BG3AI_ALLOW_STALE_BG3LE": "1"}) == []


def test_on_windows_only_the_install_is_checked_here(tmp_path, monkeypatch):
    """The doctor checks bg3.exe, Script Extender and the rest on Windows (bg3harness.doctor_windows), not the
    native binary, bg3le or the shim."""
    monkeypatch.setattr(hostos, "WINDOWS", True)
    repo = fake_repo(tmp_path)
    needs = matrix_cli.game_needs(repo, no_setup(repo))
    assert len(needs) == 1 and needs[0].startswith("no Steam manifest at ")


def test_a_dotenv_that_is_not_utf8_is_named_by_plan_and_refused_by_run_before_a_ticket(tmp_path, monkeypatch, capsys):
    """QA Q8-01: a .env written by Windows PowerShell 5.1's > (UTF-16) ended bench plan in a UnicodeDecodeError
    traceback. plan names it once with its fix, also when the key is in the env (each run reads .env for the scrub);
    run refuses before its first job, so no site ticket is taken."""
    monkeypatch.setattr(hostos, "WINDOWS", False)
    repo, path, _save = community_repo(tmp_path)
    environ = no_setup(repo)
    (repo / ".env").write_bytes("DEEPSEEK_API_KEY=sk-not-a-real-key\r\n".encode("utf-16"))
    why = (
        f"{repo / '.env'} is not UTF-8 text (Windows PowerShell's > and >> write UTF-16): save it as UTF-8, e.g. "
        "in Notepad with Save as, Encoding UTF-8"
    )
    for env in (environ, {**environ, "DEEPSEEK_API_KEY": "k"}):
        code, out = cli(repo, "plan", "--matrix", str(path), environ=env)
        assert code == 0 and [ln for ln in out.splitlines() if ".env" in ln] == [
            f"missing: {why}: the run's start fails"
        ]
    calls: list = []
    code, _ = cli(repo, "run", "--matrix", str(path), run_one=calls.append, environ=environ)
    assert code == 2 and calls == [] and f"  {why}" in capsys.readouterr().err.splitlines()


def test_plan_checks_pi_as_a_windows_run_starts_it(tmp_path, monkeypatch):
    """Windows starts node with the package's bin script (pi_client.pi_program, QA Q7-17): the plan names a missing
    package and a partial install, not npm's .bin/pi, which Windows can't run anyway."""
    monkeypatch.setattr(hostos, "WINDOWS", True)
    repo, path, _save = community_repo(tmp_path)
    environ = no_setup(repo)
    fake_node(environ)
    (repo / "tools" / "pi" / "node_modules" / ".bin").mkdir(parents=True)
    (repo / "tools" / "pi" / "node_modules" / ".bin" / "pi").write_text("#!/bin/sh")  # npm's shim: not enough
    pkg = repo / "tools" / "pi" / "node_modules" / "@earendil-works" / "pi-coding-agent"
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    # the fix says npm.cmd: Windows PowerShell's default execution policy refuses npm.ps1, which `npm` runs there
    want = (
        f"missing: pi doesn't start (no {pkg / 'package.json'}: not installed), which deepseek-flash.toml plays "
        "through: the run's start fails; in tools/pi run npm.cmd ci --ignore-scripts (Node.js 22.19 or newer)"
    )
    assert code == 0 and want in out.splitlines()
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({"bin": {"pi": "dist/bundle/cli.js"}}))
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert f"missing: pi doesn't start (no {pkg / 'dist' / 'bundle' / 'cli.js'}: a partial install)" in out
    (pkg / "dist" / "bundle").mkdir(parents=True)
    (pkg / "dist" / "bundle" / "cli.js").write_text("")
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and "pi doesn't start" not in out


def test_plan_finds_the_story_folder_where_the_runner_does_on_windows_and_linux(tmp_path, monkeypatch):
    repo, path, save = community_repo(tmp_path)
    environ = {tickets.CONFIG_ENV: str(tmp_path / "cfg"), "LOCALAPPDATA": str(tmp_path / "Local")}
    monkeypatch.setattr(hostos, "WINDOWS", True)
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    windows = tmp_path / "Local" / "Larian Studios" / "Baldur's Gate 3" / "PlayerProfiles" / "Public" / "Savegames"
    want = (
        f"missing: no Story save folder at {windows / 'Story'} (start save {save}): the run's start fails; if the "
        "game never started on this computer, start it once from Steam, wait for its main menu, close it and try "
        "again; else set BG3AI_SAVE_DIR to your game's Story save folder"
    )
    assert code == 0 and want in out
    monkeypatch.setattr(hostos, "WINDOWS", False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    linux = tmp_path / "home" / ".local" / "share" / "Larian Studios" / "Baldur's Gate 3" / "PlayerProfiles"
    (linux / "Public" / "Savegames" / "Story").mkdir(parents=True)
    code, out = cli(repo, "plan", "--matrix", str(path), environ=environ)
    assert code == 0 and f"is not in the Story save folder {linux / 'Public' / 'Savegames' / 'Story'}:" in out


def test_plan_names_a_missing_login_as_a_refusal_when_the_matrix_requires_tickets(tmp_path):
    repo, path, _save = community_repo(tmp_path)
    required = matrix_file(tmp_path, path.read_text().replace("repeats = 1", 'repeats = 1\nticket = "required"'))
    code, out = cli(repo, "plan", "--matrix", str(required))
    assert code == 0 and "not logged in to the site (no site URL" in out and "run refuses to start" in out
    code, out = cli(repo, "plan", "--matrix", str(path), "--runner", "legacy")  # takes no tickets: no login to name
    assert code == 0 and "not logged in" not in out


def test_plan_names_no_save_key_or_pi_a_matrix_does_not_use(tmp_path):
    repo = fake_repo(tmp_path)
    body = "name = 'm'\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']"
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, body)))
    assert code == 0 and "missing" not in out  # a new game, a subscription client


def test_the_variance_pilot_plan(tmp_path):
    """BENCHMARK-PLAN.md phase 2: 2 models x 10 scenarios x 6 runs; the paid half is bounded at $15 (play.py bench
    plan's output through this repo's profiles and scenarios, against a budget file of its own). One of the ten has
    no start save yet (research/ovh/live6.md §2): it is skipped, so 9 scenarios play (108 jobs, $13.50)."""
    real = Path(__file__).resolve().parents[3]
    repo = tmp_path / "repo"
    (repo / "runtime").mkdir(parents=True)
    for d in ("packages", "profiles"):
        (repo / d).symlink_to(real / d)
    (repo / "runtime" / "budget.json").write_text(json.dumps({"cap": 20.0, "spent": 2.0}))
    code, out = cli(repo, "plan", "--matrix", str(real / "packages" / "bench" / "matrices" / "variance-pilot.toml"))
    assert code == 0
    rows = [ln.split() for ln in out.splitlines()[1:109]]
    assert len(rows) == 108 and [r[0].rsplit("~", 1)[1] for r in rows] == [
        f"r{i}" for i in range(1, 7) for _ in range(18)
    ]
    cells = {(r[1], r[4]) for r in rows}
    assert {c for c, _ in cells} == {"pi", "claude"} and len(cells) == 18  # every model plays every ready scenario
    # the efforts: deepseek-flash declares what pi serves it (high), Opus through Claude Code medium
    assert {(r[1], r[2]) for r in rows} == {("pi", "high"), ("claude", "medium")} and {r[5] for r in rows} == {"rules"}
    assert all(r[6:] == (["$0.25", "$0.25"] if r[1] == "pi" else ["-", "-"]) for r in rows)
    assert "108 jobs (54 paid), reserve $13.50" in out
    assert "fight_act1_windmill_tactician: skipped" not in out
    assert (
        "scenario fight_act2_house_of_healing: skipped, not ready: not made" in out
        and "budget " in out
        and "$2.00 of $20.00 spent" in out
    )
    assert "play.py lacks" not in out  # the legacy runner's (QA Q7-05)
    m = matrix_cli.load(real / "packages" / "bench" / "matrices" / "variance-pilot.toml", real)
    fams = sorted(sc["family"] for sc in m["scenarios"].values())
    assert fams == ["choice"] * 2 + ["exploration"] * 2 + ["fight"] * 4 + ["sandbox"] * 2
    assert not any(sc["holdout"] for sc in m["scenarios"].values())
    assert {"fight_act1_windmill", "fight_act1_windmill_tactician"} <= set(m["scenarios"])


def test_status_shows_a_maximise_runs_score_not_a_pass_or_fail(tmp_path):
    repo = fake_repo(tmp_path)
    path = matrix_file(tmp_path, 'name = "m"\nmodels = ["profiles/claude.toml"]\nscenarios = ["grove"]\n'
                       'conditions = ["rules"]\nrepeats = 2\n')  # fmt: skip
    answers = iter([RunResult("r1", True, None, 0.0, None, True, 517), RunResult("r2", True, None, 0.0, None, True)])
    code, _ = cli(repo, "run", "--matrix", str(path), run_one=lambda job: next(answers))
    code, out = cli(repo, "status", "--matrix", str(path))
    texts = [line.split(None, 3)[3] for line in out.splitlines()[1:]]
    assert code == 0 and texts == ["score +517 $0.00 r1", "score ? $0.00 r2"]


SHARED = """
name = "night1"
models = ["profiles/pi.toml"]
scenarios = ["nautiloid", "grove"]
conditions = ["rules"]
allow_gaps = true

[budget]
file = "runtime/budget-pi.json"
shared = ["runtime/budget.json"]
max_cost = { nautiloid = 2.5, grove = 4 }
"""


def test_a_matrix_share_and_the_shared_budget_both_count(tmp_path):
    repo = fake_repo(tmp_path, spent=15.0)  # the shared budget.json: $5 left
    (repo / "runtime" / "budget-pi.json").write_text(json.dumps({"cap": 10.0, "spent": 0.0}))
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, SHARED)))
    assert code == 0 and "budget-pi.json: $0.00 of $10.00 spent" in out and "budget.json: $15.00 of $20.00 spent" in out
    runs = []

    def run_one(job):
        runs.append(job["id"])
        return matrix.RunResult(job["id"], True, True, 1.0)

    code, out = cli(repo, "run", "--matrix", str(matrix_file(tmp_path, SHARED)), run_one=run_one)
    # nautiloid (15 + 2.5 <= 20 and 0 + 2.5 <= 10: runs, $1) -> grove (16 + 4 <= 20 and 1 + 4 <= 10: runs, $1)
    assert code == 0 and len(runs) == 2
    own = json.loads((repo / "runtime" / "budget-pi.json").read_text())
    shared = json.loads((repo / "runtime" / "budget.json").read_text())
    assert (own["spent"], shared["spent"]) == (2.0, 17.0)


GROUP_BUDGETS = """
name = "two-apis"
allow_gaps = true

[budget]
file = "runtime/budget.json"
max_cost = { nautiloid = 1.0, grove = 1.0 }

[[group]]
models = ["profiles/pi.toml"]
scenarios = ["nautiloid", "grove"]
conditions = ["rules"]

[group.budget]
shared = ["runtime/budget-a.json"]
max_cost = { grove = 3.5 }

[[group]]
models = ["profiles/pi2.toml"]
scenarios = ["nautiloid"]
conditions = ["rules"]
"""


def test_a_group_budget_gives_its_jobs_their_own_max_cost_and_shared_files(tmp_path):
    repo = fake_repo(tmp_path)
    (repo / "profiles" / "pi2.toml").write_text(PI.replace("anthropic/claude-opus-5.5", "deepseek/v4"))
    (repo / "runtime" / "budget-a.json").write_text(json.dumps({"cap": 5.0, "spent": 1.25}))
    m = matrix_cli.load(matrix_file(tmp_path, GROUP_BUDGETS), repo)
    got = [(j["model"], j["scenario"], j["max_cost"], j.get("shared")) for j in m["jobs"]]
    a = [str(repo / "runtime" / "budget-a.json")]
    assert got == [
        ("anthropic/claude-opus-5.5", "nautiloid", 1.0, a),
        ("anthropic/claude-opus-5.5", "grove", 3.5, a),
        ("deepseek/v4", "nautiloid", 1.0, None),  # no group budget: the plan entry is as before
    ]
    code, out = cli(repo, "plan", "--matrix", str(matrix_file(tmp_path, GROUP_BUDGETS)))
    assert code == 0 and "reserve $5.50" in out and f"budget {a[0]}: $1.25 of $5.00 spent" in out


@pytest.mark.parametrize(
    ("budget", "why"),
    [
        ("file = 'runtime/b.json'", "group[0].budget takes max_cost and shared only, not file"),
        ("max_cost = { nautiloid = 0 }", "group[0].budget.max_cost maps scenarios to USD > 0"),
        ("max_cost = { grove = 1 }", "group[0].budget.max_cost names scenarios not in the group: ['grove']"),
        ("shared = ['runtime/budget.json']", "group[0].budget.shared lists a budget file twice"),
        ("shared = 'runtime/b.json'", "group[0].budget.shared lists budget files"),
    ],
)
def test_bad_group_budgets_are_refused(tmp_path, capsys, budget, why):
    body = (
        "name = 'm'\n[[group]]\nscenarios = ['nautiloid']\nmodels = ['profiles/claude.toml']\nconditions = ['rules']\n"
    )
    code, _ = cli(
        fake_repo(tmp_path), "plan", "--matrix", str(matrix_file(tmp_path, body + "[group.budget]\n" + budget))
    )
    assert code == 2 and why in capsys.readouterr().err
