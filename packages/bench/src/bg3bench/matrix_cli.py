"""The matrix CLI: `python -m bg3bench.matrix plan|run|status|resume --matrix <file.toml> [--runner session|legacy]`.

The matrix file (paths relative to the repo):

    name = "night1"                                   # runtime/matrix/<name>/ holds the queue and progress.json
    models = ["profiles/opus-5.5-pi.toml"]            # client profiles: client, model, effort
    scenarios = ["nautiloid"]                         # packages/bench/scenarios/<name>.json (v2)
    conditions = ["rules"]
    repeats = 3
    allow_gaps = false                                # true: a pilot with conditions a run can't play exactly yet
    allow_unverified = false                          # true: profiles whose status is "offline" (never played live)
    order = "repeat"                                  # or "cell": every repeat of a cell before the next cell
    ticket = "required"                               # optional: each run takes a ticket from the site (tickets.py)

    [budget]
    file = "runtime/budget.json"                      # the machine's shared budget (the default)
    shared = ["runtime/budget-anthropic.json"]        # optional: budgets this matrix also counts against
    max_cost = { nautiloid = 5.0 }                    # USD per run of a scenario: the reserve and a paid run's cap;
                                                      # "none": what the budget files have left as the run starts

With `shared`, `file` is this matrix's own share: a job starts only if it fits every file, and its cost goes into
every file (bench.matrix).

Cells that differ by model (e.g. 3 paid runs × 2 conditions plus 1 subscription run) go in `[[group]]` tables, each
with its own models, scenarios, conditions and repeats, instead of the top-level four. The groups' jobs merge
repeat-major (every group's repeat 1 first). A group may have a `[group.budget]` of its own: `max_cost` for its
scenarios (over the top level's) and `shared`, budget files its jobs also count against (on top of `file` and the
top level's `shared`): a matrix of several models gives each model its own reserves and its own API's budgets.

`order = "cell"` runs every repeat of a (model, scenario, condition) cell before the next cell, the cells in the file's
order (groups, then models, scenarios, conditions as listed): a budget that runs out leaves whole cells, the last
one short at most, instead of every cell short of its repeats.

Each profile is checked as the run will load it (bg3harness.profiles.load). One whose status is "unsupported" is
refused; one that has never played live ("offline", the default) only with allow_unverified.

A scenario that isn't ready (bench.scenario.not_ready: a save start without its save, or start.not_ready) gets no
jobs: plan and run list it as skipped with the reason.

`ticket = "required"` makes every attempt take a ticket from the site ($BG3BENCH_SITE, else the URL `bg3bench login`
saved) with the site token from its file. A refused ticket stops the matrix before the run, as a refused start does.
Without the key, tickets are automatic (CONTRACT.md revision 2: optional): when the suite's release has `tickets`, a
site token is saved, a site URL is known and the runner names its run dir, each attempt takes a ticket, and one it
can't get (site down, a rate limit) plays without, with a warning on stderr. One the site refuses for every run of the
suite (not open yet, closed, no tickets; a banned account, terms not accepted, a saved token it doesn't take:
tickets.FINAL) stops the matrix before the run, as a required one does. Otherwise the matrix plays as it always did; the site takes a run
without a ticket into review, without the ticketed badge.

- plan: a dry run. The jobs as a table, the reserve, the budget left, the skipped scenarios and what a session run
  (conditions.session_gaps, per client) lacks for each condition (with `--runner legacy`: what play.py and the
  legacy runner lack instead), each refusal with the key or file that fixes it, and what this machine still lacks
  for the jobs (setup_needs: the game, bg3le and the input shim as the doctor checks them, the start save and its
  .lsv, the API key, pi, the site login), each with its fix; writes nothing.
  run refuses with every fix at once (run_refusals), not one per attempt. Exit 2 on a refusal, else 0 (also with
  missing lines: tools/pi/test_pilot.py plays the plan on any machine).
- run: writes the plan (or keeps the same one) and runs it until done or a stop. `--runner session` (the default):
  each job is one run_session (adapters/session_run.py; the v2 scenario goes to the RunHost the caller passes in as
  `main(host=...)`: the harness has none to offer yet, so the CLI alone refuses it); a job whose condition the session
  can't play exactly through its client is refused unless allow_gaps, and its runs are labelled pilot in
  result.json. `--runner legacy` (the fallback
  until Phase D): each scenario is resolved (bg3bench.scenario.resolve: the runner's v1 shape plus game_settings and
  timing; a goal that isn't one milestone is refused), written to runtime/matrix/<name>/scenarios/ and played by
  play.py run --scenario-file (adapters/legacy_cli.py); a condition play.py lacks is refused unless allow_gaps.
  With its own runner (no run_one passed in), run refuses before its first job while setup_needs names anything
  for the jobs it still plays (jobs_to_play: a finished job's key no longer matters), so a start that would fail
  uses no attempt and no ticket. A run that would be submitted (it takes tickets: ticket = "required", or automatic
  on a logged-in machine) on a bg3le other than the one the suite's release pins is refused the same way, as the
  site would reject it (P02, bg3bench.bg3le_pin); `--local` plays it as a local run that takes no ticket, with a
  warning, as a machine that isn't logged in does. It prints each run's folder as the run starts and ends,
  with the `bg3bench submit` command once the run is finished. A job that gave up gets a `next:` line naming the
  command that plays it again: the same with `--retry-gave-up`; a matrix that finishes with a job that gave up
  exits 1.
- resume: run, for a matrix that already has a queue (refused otherwise).
- status: the jobs' state from the queue: status, attempts, the last result.

`start-states [...]` (no matrix) records the save scenarios' start-state fingerprints on the caller's host without a
model (bg3bench.submission.start_states).
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TextIO, cast

from bg3ai import hostos
from bg3harness import client_setup, diskguard, pi_client, profiles, steam_paths

from bg3bench import bg3le_pin, conditions, costcap, matrix, saves, scenario, suite, tickets
from bg3bench.adapters import legacy_cli, play_flags, session_run
from bg3bench.submission import start_states
from bg3bench.submission.pack import RELEASES
from bg3bench.submission.pack import requires_ticket as takes_tickets

BUDGET = "runtime/budget.json"
SESSIONS = Path("runtime/sessions")
SCENARIOS = Path("packages/bench/scenarios")  # the v2 set
GROUP_KEYS = ("models", "scenarios", "conditions", "repeats")
ORDERS = ("repeat", "cell")
TICKET_REQUIRED = "required"
START_STATES = "start-states"
PI_DIR = Path("tools/pi")  # the pinned pi a pi client plays through (pi_client.pi_program)


class MatrixFileError(ValueError):
    pass


class UnverifiedProfile(MatrixFileError):
    """A profile that never played live ("offline") in a matrix without allow_unverified."""


def _list(raw: dict, key: str, path: Path) -> list[str]:
    v = raw.get(key)
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
        raise MatrixFileError(f"{path}: {key} must be a non-empty list of strings")
    return v


def load_profile(path: Path, allow_unverified: bool = False) -> dict:
    """A client profile (profiles/*.toml) as a matrix model: {"slug", "client", "effort", "profile"}."""
    try:
        p = profiles.load(path)
    except OSError as e:
        raise MatrixFileError(f"{path}: {e}") from None
    except profiles.ProfileError as e:  # it names the file
        raise MatrixFileError(str(e)) from None
    if p.status == "unsupported":
        raise MatrixFileError(f"{path}: profile status {p.status!r}")
    if p.status != "verified" and not allow_unverified:
        raise UnverifiedProfile(f"{path}: profile status {p.status!r} (allow_unverified = true runs it)")
    return {"slug": p.model, "client": p.client, "effort": p.effort, "profile": str(path)}


def _scenarios(raw: dict, path: Path, repo: Path) -> list[str]:
    """One grid's (the top level's or a [[group]]'s) repeats and scenarios, checked; its scenarios."""
    repeats = raw.get("repeats", 1)
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
        raise MatrixFileError(f"{path}: repeats must be an integer >= 1")
    scenarios = _list(raw, "scenarios", path)
    for s in scenarios:
        if not (repo / SCENARIOS / f"{s}.json").is_file():
            raise MatrixFileError(f"{path}: no scenario {s!r} ({SCENARIOS}/{s}.json)")
    return scenarios


def _load(name: str, path: Path, repo: Path) -> dict:
    try:
        return scenario.load(repo / SCENARIOS / f"{name}.json")
    except scenario.ScenarioError as e:
        raise MatrixFileError(f"{path}: {e}") from None


def resolved(m: dict) -> dict[str, dict]:
    """Each scenario with jobs as the legacy runner reads it (scenario.resolve); a goal it can't stop at raises."""
    try:
        return {s: scenario.resolve(sc) for s, sc in m["scenarios"].items() if s not in m["skipped"]}
    except scenario.ScenarioError as e:
        raise MatrixFileError(f"{m['path']}: {e}") from None


def _budget(budget: object, path: Path, where: str) -> tuple[dict, list[str]]:
    """A [budget] table's (the top level's or a group's) max_cost and shared, checked."""
    if not isinstance(budget, dict):
        raise MatrixFileError(f"{path}: {where} must be a table")
    if where != "budget" and (extra := sorted(set(budget) - {"max_cost", "shared"})):
        raise MatrixFileError(f"{path}: {where} takes max_cost and shared only, not {', '.join(extra)}")
    max_cost = budget.get("max_cost", {})
    if not isinstance(max_cost, dict) or not all(
        v == costcap.NONE or isinstance(v, int | float) and not isinstance(v, bool) and v > 0 for v in max_cost.values()
    ):
        raise MatrixFileError(f'{path}: {where}.max_cost maps scenarios to USD > 0 or "none"')
    shared = budget.get("shared", [])
    if not isinstance(shared, list) or not all(isinstance(f, str) and f for f in shared):
        raise MatrixFileError(f"{path}: {where}.shared lists budget files")
    return max_cost, shared


def _group(
    raw: dict, path: Path, repo: Path, max_cost: dict, allow_unverified: bool, unverified: list[str] | None = None
) -> tuple[list[dict], list[str]]:
    """One grid's jobs and conditions (after _scenarios checked it). unverified: see load."""
    scenarios, repeats = raw["scenarios"], raw.get("repeats", 1)
    models = []
    for p in _list(raw, "models", path):
        try:
            models.append(load_profile(repo / p, allow_unverified))
        except UnverifiedProfile as e:
            if unverified is None:
                raise
            if str(e) not in unverified:
                unverified.append(str(e))
            models.append(load_profile(repo / p, allow_unverified=True))
    conds = _list(raw, "conditions", path)
    for c in conds:
        play_flags.entry(c)  # a malformed condition id raises here
    try:
        jobs = matrix.plan(
            models,
            scenarios,
            conds,
            repeats,
            max_cost={k: v if v == costcap.NONE else float(v) for k, v in max_cost.items()},
        )
    except ValueError as e:
        raise MatrixFileError(f"{path}: {e}") from None
    return jobs, conds


def load(path: str | Path, repo: Path, unverified: list[str] | None = None) -> dict:
    """The matrix file -> {"name", "path", "jobs", "budget", "conditions", "allow_gaps", "scenarios", "skipped"}
    (scenarios: name -> the v2 scenario, scenario.load; skipped: name -> why it isn't ready, its jobs left out);
    checks profiles and scenarios. unverified: given a list, each never-played-live profile the file doesn't allow
    is added to it as its refusal (and its jobs are planned) instead of raising, so the CLI names every fix at once."""
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise MatrixFileError(f"{path}: {e}") from None
    name = raw.get("name")
    if not isinstance(name, str) or not name or name != matrix._slug(name):
        raise MatrixFileError(f"{path}: name must be a non-empty slug")
    budget = raw.get("budget", {})
    max_cost, shared = _budget(budget, path, "budget")
    own = budget.get("file", BUDGET)
    if own in shared or len(set(shared)) != len(shared):
        raise MatrixFileError(f"{path}: budget.shared lists a budget file twice")
    groups = raw.get("group")
    if groups is None:
        groups = [raw]
    elif (
        not isinstance(groups, list)
        or not groups
        or any(k in raw for k in GROUP_KEYS)
        or not all(isinstance(g, dict) for g in groups)
    ):
        raise MatrixFileError(f"{path}: give either [[group]] tables or top-level {', '.join(GROUP_KEYS)}")
    named = {s for g in groups for s in _scenarios(g, path, repo)}
    if unknown := sorted(set(max_cost) - named):
        raise MatrixFileError(f"{path}: budget.max_cost names scenarios not in the matrix: {unknown}")
    loaded = {s: _load(s, path, repo) for s in sorted(named)}
    skipped = {s: why for s, sc in loaded.items() if (why := scenario.not_ready(sc))}
    jobs, conds = [], []
    for i, g in enumerate(groups):
        g_max, g_shared = ({}, []) if g is raw else _budget(g.get("budget", {}), path, f"group[{i}].budget")
        if unknown := sorted(set(g_max) - set(g["scenarios"])):
            raise MatrixFileError(f"{path}: group[{i}].budget.max_cost names scenarios not in the group: {unknown}")
        if set(g_shared) & {own, *shared} or len(set(g_shared)) != len(g_shared):
            raise MatrixFileError(f"{path}: group[{i}].budget.shared lists a budget file twice")
        g_jobs, g_conds = _group(g, path, repo, {**max_cost, **g_max}, raw.get("allow_unverified") is True, unverified)
        for j in g_jobs if g_shared else ():
            j["shared"] = [str(repo / f) for f in g_shared]
        jobs += g_jobs
        conds += [c for c in g_conds if c not in conds]
    if len({j["id"] for j in jobs}) != len(jobs):
        raise MatrixFileError(f"{path}: duplicate jobs: two groups share a model, scenario and condition")
    jobs = [j for j in jobs if j["scenario"] not in skipped]
    order = raw.get("order", "repeat")
    if order not in ORDERS:
        raise MatrixFileError(f"{path}: order must be one of {', '.join(ORDERS)}")
    if order == "cell":
        cells = {(j["model"], j["scenario"], j["condition"]): i for i, j in reversed(list(enumerate(jobs)))}
        jobs.sort(key=lambda j: (cells[j["model"], j["scenario"], j["condition"]], j["repeat"]))
    else:
        jobs.sort(key=lambda j: j["repeat"])  # stable: repeat-major across groups
    ticket = raw.get("ticket")
    if ticket not in (None, TICKET_REQUIRED):
        raise MatrixFileError(f"{path}: ticket must be {TICKET_REQUIRED!r} or left out")
    for j in jobs:
        if j["client"] in matrix.PAID_CLIENTS and j["max_cost"] is None:
            raise MatrixFileError(f"{path}: {j['client']} spends money: give budget.max_cost for {j['scenario']}")
    return {
        "name": name,
        "path": path,
        "jobs": jobs,
        "budget": repo / own,
        "shared": [repo / f for f in shared],
        "conditions": conds,
        "allow_gaps": bool(raw.get("allow_gaps", False)),
        "scenarios": loaded,
        "skipped": skipped,
        "ticket": ticket,
    }


def write_scenarios(root: Path, resolved: dict[str, dict]) -> dict[str, Path]:
    """Each resolved scenario as root/scenarios/<name>.json (what play.py run --scenario-file reads)."""
    (root / "scenarios").mkdir(parents=True, exist_ok=True)
    files = {}
    for name, sc in resolved.items():
        files[name] = root / "scenarios" / f"{name}.json"
        files[name].write_text(json.dumps(sc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return files


def _table(rows: list[list[str]], out: TextIO) -> None:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip(), file=out)


def _usd(x: float | str | None) -> str:
    return "-" if x is None else x if isinstance(x, str) else f"${x:.2f}"


GAPS_FIX = "allow_gaps = true runs it as a pilot"
BUDGET_FIX = (
    'write {"cap": USD, "spent": 0} to it (a subscription client such as claude is never charged: a cap of 0 runs it)'
)


def _budget_files(m: dict) -> list[Path]:
    """The budget files the matrix's jobs are checked against: its own, its shared ones, its groups' shared ones."""
    return list(dict.fromkeys([m["budget"], *m["shared"], *(Path(f) for j in m["jobs"] for f in j.get("shared", ()))]))


def run_refusals(m: dict, unverified: Sequence[str], runner: str, dotenv: Path | None = None) -> list[str]:
    """Everything that makes `run` refuse this matrix before its first job, each with the key or file that fixes it:
    profiles that never played live, conditions a session run can't play exactly (the session runner; the legacy
    one refuses its own gaps through play_flags), budget files that are missing or broken (QA Q1-16: one
    refusal per attempt, the budget's without a hint), and a .env file that can't be read (before a ticket is taken:
    each run reads it)."""
    out = list(unverified)
    if dotenv is not None:
        try:
            client_setup.read_dotenv(dotenv)
        except client_setup.SetupRefused as e:
            out.append(str(e))
    if runner == "session" and not m["allow_gaps"]:
        gapped = sorted({j["condition"] for j in m["jobs"] if conditions.session_gaps(j["condition"], j["client"])})
        if gapped:
            out.append(f"a session run can't play {', '.join(gapped)} exactly (bench plan says why): set "
                       "allow_gaps = true for a pilot")  # fmt: skip
    for path in _budget_files(m):
        try:
            matrix.read_budget(path)
        except (OSError, ValueError) as e:
            out.append(f"budget {path}: unreadable ({e}): {BUDGET_FIX}")
    return out


def setup_needs(m: dict, repo: Path, environ: Mapping[str, str], local: bool = False) -> list[str]:
    """What this machine lacks that the matrix's runs need, found as the runner finds it, each with its fix (QA Q7-04:
    the plan named only the budget file; plan also names a missing site login, login_problem): a start save not in
    the Story folder (steam_paths.saves_dir) or one whose .lsv isn't the scenario's save_sha1 (saves.json's),
    the game, bg3le and the input shim (game_needs), a profile's API key neither in the environment nor in the repo's .env
    (client_setup.api_key_env), pi not installed. Never a key's value."""
    out = game_needs(repo, environ, submitted(m, environ, local))
    story = saves.DirStory(steam_paths.saves_dir(environ))
    tag = suite.suite_version()
    published = saves.load().get(tag, {})

    def get(save: str) -> str:  # review-197 nit 3: a save the suite doesn't publish has no download on the site
        if save in published:
            return f"download {save}.zip from the site's Submit page, then run bg3bench saves install <the zip>"
        return (
            f"the site has no download for it: {save} is not one of {tag}'s published saves (packages/bench/saves.json); "
            "put that save in the folder yourself, or leave the scenario out of the matrix"
        )

    for name in dict.fromkeys(j["scenario"] for j in m["jobs"]):
        start = m["scenarios"][name]["start"]
        if start["kind"] != "save":
            continue
        if not story.exists():
            out.append(f"no Story save folder at {story.root} (start save {start['save']}): the run's start fails; "
                       f"{saves.NO_STORY_STEP}")  # fmt: skip
        elif start["save"] not in story.folders():
            out.append(
                f"start save {start['save']} (scenario {name}) is not in the Story save folder {story.root}: the run's "
                f"start fails; {get(start['save'])}"
            )
        elif (got := story.lsv_sha1(start["save"])) is None or got != (start.get("save_sha1") or got):
            # walk 2 M4: an empty folder of that name passed, and the runner, finding no save in it, left the game at
            # the main menu as for a new game; another save's .lsv would load and play from the wrong start
            held = "holds no single .lsv" if got is None else f"holds a .lsv of sha1 {got}, not {start['save_sha1']}"
            out.append(
                f"start save {start['save']} (scenario {name}) in {story.root} {held}: the run would not start from "
                f"the published save; move that folder out of {story.root}, {get(start['save'])}"
            )
    dotenv = repo / ".env"
    try:
        client_setup.read_dotenv(dotenv)  # a run reads it whatever the env holds (tickets.literals)
        profs = dict.fromkeys(j["profile"] for j in m["jobs"] if j["profile"])
    except client_setup.SetupRefused as e:
        out.append(f"{e}: the run's start fails")
        profs = {}
    for path in profs:
        prof = profiles.load(Path(path))
        try:
            client_setup.api_key_env(prof, environ, dotenv)  # the value stays here: only the refusal is shown
        except client_setup.SetupRefused as e:
            key = prof.endpoint.api_key_env if prof.endpoint else "the key"  # a refusal means an endpoint
            out.append(f"{e}: the run's start fails; put {key}=<your key> in {dotenv}")
    pi_profiles = sorted({Path(j["profile"]).name for j in m["jobs"] if j["client"] == "pi" and j["profile"]})
    if pi_profiles and (why := pi_problem(repo, environ)) is not None:
        from bg3harness.doctor import NODE

        npm = "npm.cmd" if hostos.WINDOWS else "npm"  # Windows PowerShell's default policy refuses npm's npm.ps1
        out.append(
            f"pi doesn't start ({why}), which {', '.join(pi_profiles)} plays through: the run's start fails; in "
            f"tools/pi run {npm} ci --ignore-scripts (Node.js {NODE} or newer)"
        )
    return out


def game_needs(repo: Path, environ: Mapping[str, str], submitted: bool = False) -> list[str]:
    """The doctor's FAIL lines, each with its fix, for the game a run launches (walk 2 M4: with no game, bg3le or shim,
    `bench run` made the run's folders, snapshot and movie skipper, then the launch refused for "Steam"): the
    install, the native build and its sniper runtime, bg3le (stale too, unless $BG3AI_ALLOW_STALE_BG3LE=1, as the
    launcher allows) and the input shim. bg3harness.preflight's and doctor's own checks and fixes, run with
    `environ`; on Windows the install only, as the doctor checks the rest there in bg3harness.doctor_windows."""
    from bg3harness import bg3le_buildinfo, doctor, game_fingerprint, preflight

    platform = "win32" if hostos.WINDOWS else "linux"
    ctx = doctor.Ctx(repo=repo, steam=steam_paths, bg3le=bg3le_buildinfo, env=dict(environ), platform=platform)
    _, state = preflight.app_state(ctx)
    exe = steam_paths.game_dir(ctx.env, ctx.home) / game_fingerprint.exe_for(platform)
    # review-197 F2: a game folder without a Steam manifest (a download_depot copy) only gets a warning from the
    # launchers that they can't tell its build, so it is no refusal for a local run; nit 2: and its paks aren't
    # fingerprinted. A run that will be submitted keeps the full check: P02 would reject another build after the
    # ticket and the model spend (review-hotfix11-prep 4th S5)
    found = [] if not submitted and not state and exe.is_file() else preflight.check_install(ctx)
    if ctx.platform != "win32":
        found += preflight.check_native(ctx) + preflight.check_bg3le(ctx)
    out = []
    # review-197 nit 1: with the install line failing, the native line's fix (untick Proton) is noise
    no_install = any(name == "install" and status == preflight.FAIL for status, name, _ in found)
    for status, name, detail in found:
        if (
            status != preflight.FAIL
            or (name == "native" and no_install)
            or (name == "bg3le" and detail.startswith("stale") and environ.get("BG3AI_ALLOW_STALE_BG3LE") == "1")
        ):
            continue
        out.append(f"{detail}: the run can't launch the game; {doctor.PREFLIGHT_FIXES[name](ctx, detail)}")
    if ctx.platform != "win32" and (shim := doctor.check_shim(ctx)).status == preflight.FAIL:
        out.append(f"{shim.detail}: the run can't launch the game; {shim.fix}")
    return out


def pi_problem(repo: Path, environ: Mapping[str, str]) -> str | None:
    """Why a run couldn't start pi the way it does (pi_client.pi_program: on Windows node with the package's bin
    script, else npm's .bin/pi, which runs node too): no node on the environment's PATH, pi not installed, or a
    partial install. None: it can. Nothing is run."""
    path = environ.get("PATH")
    if not path or shutil.which("node", path=path) is None:
        return "no node on PATH"
    pi_dir = repo / PI_DIR
    argv = pi_client.pi_program(environ, pi_dir=pi_dir)
    if argv[0] == "node":
        return None if Path(argv[1]).is_file() else f"no {argv[1]}: a partial install"
    if hostos.WINDOWS:  # pi_program's .bin/pi: the package's package.json isn't there
        return f"no {pi_dir / 'node_modules' / pi_client.PI_PACKAGE / 'package.json'}: not installed"
    return None if Path(argv[0]).is_file() else f"no {argv[0]}"


def login_problem(environ: Mapping[str, str]) -> str | None:
    """Why this machine can't take tickets (no valid site URL, no site token or one saved for another site), None: it
    is logged in."""
    try:
        _, token = tickets.saved_login(environ)
    except ValueError as e:
        return str(e)
    return None if token is not None else f"no site token in {tickets.config_dir(environ) / tickets.SITE_TOKEN}"


def submitted(m: dict, environ: Mapping[str, str], local: bool = False) -> bool:
    """Whether a session run of the matrix would be submitted: it takes tickets (ticket = "required", or automatic:
    the suite takes them and this machine is logged in, auto_tickets), unless --local plays it as a local run."""
    if local:
        return False
    return bool(m["ticket"]) or (takes_tickets(suite.suite_version()) and login_problem(environ) is None)


def bg3le_problem(repo: Path, environ: Mapping[str, str]) -> str | None:
    """Why the site would reject a run played with this machine's bg3le (P02: not the sha256 the installed suite's
    release pins), or None (bg3le_pin.mismatch)."""
    tag = suite.suite_version()
    return bg3le_pin.mismatch(repo, environ, bg3le_pin.release_sha256(RELEASES / f"{tag}.json"), tag, "P02")


def bg3le_next() -> str | None:
    """What gets this machine the installed suite's bg3le (bg3le_pin.next_step; None while its pin is a placeholder)."""
    return bg3le_pin.next_step(bg3le_pin.release_sha256(RELEASES / f"{suite.suite_version()}.json"))


LOCAL_FIX = "to play a local run you won't submit, run the same command with --local"


def login_line(
    m: dict, environ: Mapping[str, str], runner: str, local: bool = False, unpinned: bool = False
) -> str | None:
    """The plan's line for a machine not logged in to the site when `runner`'s runs take tickets (the session runner:
    ticket = "required", or the suite takes them, auto_tickets), with what happens to the run; None otherwise, and
    for a run that is local anyway (`local`: --local, or `unpinned`: a bg3le the release doesn't pin, which the plan's
    bg3le line names). A token saved for another site refuses the run unless it is --local (review-201 F1)."""
    if runner != "session" or not (m["ticket"] or takes_tickets(suite.suite_version())):
        return None
    # review-201 F1: refused before anything plays, whatever `ticket`; --local takes no token
    if not local and (other := tickets.other_site(environ)) is not None:
        return f"{other}: run refuses to start; {other.fix}"
    if (local or unpinned) and not m["ticket"]:  # walk 3 M3: "the site takes it into review" beside "a local run"
        return None
    if (why := login_problem(environ)) is None:
        return None
    what = ('run refuses to start (ticket = "required")' if m["ticket"]
            else "the run plays without a ticket and the site takes it into review")  # fmt: skip
    return f"not logged in to the site ({why}): {what}; {tickets.LOGIN_STEP}"


def print_plan(m: dict, out: TextIO, runner: str = "session") -> None:
    """The plan of `runner`'s run: the legacy runner's own refusals (play.py's gaps, a goal it can't stop at) only
    under it (QA Q7-05: under the default runner they read as this run's refusals)."""
    jobs = m["jobs"]
    paid = [j for j in jobs if j["client"] in matrix.PAID_CLIENTS]
    # max_cost: a paid run's cap; reserve: what the budget holds back for it. A subscription run is never charged and
    # not capped by it (run_host.options_for: only its scenario's own caps.max_cost), so both are "-"
    rows = [["job", "client", "effort", "profile", "scenario", "condition", "max_cost", "reserve"]]
    rows += [
        [
            j["id"],
            j["client"],
            j["effort"] or "-",
            Path(j["profile"]).name if j["profile"] else "-",
            j["scenario"],
            j["condition"],
            _usd(j["max_cost"]) if j in paid else "-",
            _usd(j["max_cost"]) if j in paid else "-",
        ]
        for j in jobs
    ]
    _table(rows, out)
    reserve = sum(j["max_cost"] for j in paid if j["max_cost"] != costcap.NONE)
    uncapped = sum(j["max_cost"] == costcap.NONE for j in paid)
    left = f" + {uncapped} capped at what the budget has left as each starts" if uncapped else ""
    print(
        f"\n{len(jobs)} job{'' if len(jobs) == 1 else 's'} ({len(paid)} paid), reserve {_usd(reserve)}{left}", file=out
    )
    for path in _budget_files(m):
        try:
            b = matrix.read_budget(path)
            print(f"budget {path}: {_usd(b['spent'])} of {_usd(b['cap'])} spent", file=out)
        except (OSError, ValueError) as e:
            print(f"budget {path}: unreadable ({e}): run refuses to start; {BUDGET_FIX}", file=out)
    if m["ticket"]:
        print(f"each run takes a ticket from the site (${tickets.SITE_ENV}); a refused one stops the matrix", file=out)
    for name, why in m["skipped"].items():
        print(f"scenario {name}: skipped, not ready: {why}", file=out)
    fix = "" if m["allow_gaps"] else f" ({GAPS_FIX})"
    for c, client in sorted({(j["condition"], j["client"]) for j in m["jobs"]}):
        if gaps := conditions.session_gaps(c, client):
            how = "a pilot (allow_gaps)" if m["allow_gaps"] else "refused by run"
            print(f"condition {c} through {client}: {how}; a session run lacks " + "; ".join(gaps) + fix, file=out)
    if runner != "legacy":
        return
    for c in m["conditions"]:
        gaps = play_flags.entry(c).gaps
        if gaps:
            how = "a pilot (allow_gaps)" if m["allow_gaps"] else "refused by run --runner legacy"
            print(f"condition {c}: {how}; play.py lacks " + "; ".join(gaps) + fix, file=out)
    for name, sc in m["scenarios"].items():
        if name in m["skipped"]:
            continue
        try:
            scenario.resolve(sc)
        except scenario.ScenarioError as e:
            print(f"scenario {name}: refused by run --runner legacy ({e})", file=out)


def print_status(mx: matrix.Matrix, out: TextIO) -> None:
    rows = [["job", "status", "attempts", "last"]]
    for jid, st in mx.state().items():
        last = st["attempts"][-1]["result"] if st["attempts"] else None
        if last is None:
            text = "running or interrupted" if st["attempts"] else "-"
        elif not last["valid"]:
            text = f"invalid: {last['invalid_reason']}"
        else:
            if last["passed"] is None:  # a maximise run: its score, not a pass
                verdict = "score " + ("?" if last.get("score") is None else f"{last['score']:+g}")
            else:
                verdict = "pass" if last["passed"] else "fail"
            text = f"{verdict} {_usd(last['cost_usd'])} {last['run_id']}"
        # a refused start (matrix.RunResult.refused) is in the queue but is not an attempt (NEXT says so)
        runs = sum(not (a["result"] or {}).get("refused") for a in st["attempts"])
        rows.append([jid, st["status"], str(runs), text])
    _table(rows, out)


# what a person does after a stop of this kind (the stop's text names what to fix)
SETUP_FIX = "fix each missing line above on this machine, then run the same command again"
NEXT = {
    matrix.REFUSED: "fix what it names on this machine, then run the same command again: the job resumes (a refused "
    "start is not an attempt)",
    matrix.SETUP: "fix what it names on this machine, then run the same command again: the job resumes with its next "
    "attempt",
}


def print_stop(mx: matrix.Matrix, stop: str, out: TextIO, again: str = "") -> None:
    """The stop, after the cause of each unfinished job's invalid last attempt (result.json's invalid_cause), and for
    a stop a person must fix a `next:` line (QA Q7-18: the console said only `gave_up 3 invalid: harness_failure`;
    the cause, WinError 193, was only in result.json and the events log). Jobs that gave up get a `next:` line with
    `again`, the command that plays them again (QA walk-1213 M2: the same command again played nothing)."""
    gave_up = []
    for jid, st in mx.state().items():
        last = st["attempts"][-1]["result"] if st["attempts"] else None
        if last is not None and not last["valid"] and st["status"] != "done":
            for c in last.get("invalid_cause") or ():
                print(f"{jid}: {c['kind']}: {c['detail']}", file=out)
        if st["status"] == "gave_up":
            gave_up.append(jid)
    print(f"\nstopped: {stop}", file=out)
    if (step := NEXT.get(stop.split(":", 1)[0])) is not None:
        print(f"next: {step}", file=out)
    if gave_up and again:
        print(f"next: {', '.join(gave_up)} gave up after {mx.max_reruns + 1} invalid attempts (the last one's reason "
              f"is above); the same command again doesn't play {'them' if len(gave_up) > 1 else 'it'}. Fix the cause, "
              f"then play {'them' if len(gave_up) > 1 else 'it'} again with: {again}", file=out)  # fmt: skip


def jobs_to_play(m: dict, root: Path, retry: bool, now: Callable[[], float], sleep: Callable[[float], None]) -> list:
    """The plan's jobs a run or resume still plays: all of them without a queue (or with another plan's, which
    create refuses), else the pending and interrupted ones, and with `retry` (--retry-gave-up) the ones that gave up
    (review 185 F4: a finished job's key or save no longer matters)."""
    if not (root / "queue.jsonl").is_file():
        return m["jobs"]
    try:
        state = matrix.Matrix(root, _no_run, m["budget"], now=now, sleep=sleep).state()
    except ValueError:
        return m["jobs"]
    wanted = {"pending", "interrupted", *(("gave_up",) if retry else ())}
    return [j for j in m["jobs"] if j["id"] not in state or state[j["id"]]["status"] in wanted]


def again_command(args: argparse.Namespace) -> str:
    """The command that plays the matrix's gave_up jobs again, as the docs run it (from the repo's folder)."""
    runner = " --runner legacy" if args.runner == "legacy" else ""
    matrix_arg = args.matrix if hostos.WINDOWS else shlex.quote(str(args.matrix))  # cmd has no '...' quoting
    return f"uv run python runner/play.py bench run --matrix {matrix_arg}{runner} --retry-gave-up"


def shown(path: Path) -> str:
    """A run folder as `bg3bench submit` takes it: relative to the working folder (the repo's, as the docs run the
    commands) when it is under it, else whole."""
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


# pin-15 (2026-12-16): two machines logged in to one account played the same job before either had submitted, both
# runs took <series>-r001, and the site refused the second (D01). plan and run say it; bg3bench submit checks it.
ONE_MACHINE = (
    "play a job on one machine at a time: a run without a site ticket numbers from this checkout and your submitted "
    "runs, so two machines logged in to one account that play the same job before either run is submitted can give "
    "both runs the same run id, and the site refuses the second (D01)"
)
PLAN_RUN_ID = "(after this checkout's runs; bench run also counts your account's runs on the site)"


class Announced:
    """run_one that prints each run's folder as it starts and as it ends (QA walk-1213 M3: bench run never named
    it, and the docs' run ids didn't match the folders), with the submit command once the folder holds a finished
    run (manifest.json and result.json, what submit packs). `ids`: the run id a job's run plays as (the session
    runner's), printed with its folder (pin-15)."""

    def __init__(self, run_one: tickets.Inner, out: TextIO, ids: Callable[[dict], str] | None = None) -> None:
        self.inner, self.out, self.ids = run_one, out, ids

    def run_dir(self, job: dict) -> Path:
        return self.inner.run_dir(job)

    def __call__(self, job: dict) -> matrix.RunResult:
        run_dir = self.inner.run_dir(job)
        folder = shown(run_dir)
        rid = f" {self.ids(job)}" if self.ids is not None else ""
        print(f"{job['id']}: playing{rid} in {folder}", file=self.out, flush=True)
        result = self.inner(job)
        if (run_dir / "manifest.json").is_file() and (run_dir / "result.json").is_file():
            print(f"{job['id']}: ended in {folder}; to submit it: uv run bg3bench submit {folder}", file=self.out)
        else:
            print(f"{job['id']}: ended in {folder} without a finished run (nothing to submit)", file=self.out)
        return result


def _no_run(job: dict) -> matrix.RunResult:  # pragma: no cover - status never runs a job
    raise AssertionError("status runs nothing")


def auto_tickets(run_one: object, environ: Mapping[str, str]) -> bool:
    """A matrix file without `ticket` still takes tickets when it can: the suite takes them, this machine is logged in
    (a token file and a site URL) and the runner names its run dir (the legacy one doesn't)."""
    if not takes_tickets(suite.suite_version()) or getattr(run_one, "run_dir", None) is None:
        return False
    return login_problem(environ) is None


def main(
    argv: Sequence[str] | None = None,
    *,
    repo: Path = legacy_cli.REPO,
    run_one: matrix.RunOne | None = None,
    host: session_run.RunHost | None = None,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    out: TextIO = sys.stdout,
    environ: Mapping[str, str] = os.environ,
    urlopen: tickets.Open | None = None,
    before_play: Callable[[], None] | None = None,
) -> int:
    """before_play: called once, after the setup and bg3le refusals and before the queue, a ticket or a job (play.py
    bench takes runtime/runner.lock and starts the cutscene skipper and the RAM watchdog there: review-197 F3)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == [START_STATES]:
        live = cast(start_states.LiveHost, host) if host is not None else None
        if before_play is not None:
            before_play()
        return start_states.main(argv[1:], repo=repo, host=live, sleep=sleep, out=out)
    ap = argparse.ArgumentParser(prog="python -m bg3bench.matrix", description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("plan", "run", "status", "resume"))
    ap.add_argument("--matrix", required=True, metavar="TOML")
    ap.add_argument("--runner", choices=("session", "legacy"), default="session")
    ap.add_argument("--retry-gave-up", action="store_true", help="run/resume: play the jobs that gave up again")
    ap.add_argument(
        "--local", action="store_true",
        help="run/resume: a local run you won't submit: it takes no ticket and may play a bg3le the release doesn't pin",
    )  # fmt: skip
    args = ap.parse_args(argv)
    unverified: list[str] = []
    try:
        m = load(args.matrix, repo, unverified)
    except (MatrixFileError, ValueError) as e:
        print(f"refusing: {e}", file=sys.stderr)
        return 2
    if args.command == "plan":
        print_plan(m, out, args.runner)
        if args.runner == "session":
            # no host and no Story folder: run_id reads only this checkout's sessions/
            ids = session_run.SessionRun(m["name"], cast(session_run.RunHost, None), scenarios=m["scenarios"],
                                         sessions=repo / SESSIONS, save_sha1=lambda save: None)  # fmt: skip
            for j in m["jobs"]:
                print(f"{j['id']}: next run {ids.run_id(j)} {PLAN_RUN_ID}", file=out)
            if not args.local:
                print(f"note: {ONE_MACHINE}", file=out)
        for need in setup_needs(m, repo, environ, args.local):
            print(f"missing: {need}", file=out)
        bg3le_why = bg3le_problem(repo, environ)
        if (line := login_line(m, environ, args.runner, args.local, bg3le_why is not None)) is not None:
            print(line, file=out)
        if (why := bg3le_why) is not None:
            sub = args.runner == "session" and submitted(m, environ, args.local)
            what = (f"run refuses to start (its runs take tickets); {LOCAL_FIX}" if sub
                    else "a local run: bg3bench submit refuses it")  # fmt: skip
            print(f"bg3le: {why}: {what}" + (f"; {nxt}" if (nxt := bg3le_next()) else ""), file=out)
        for why in unverified:
            print(f"refusing: {why}", file=sys.stderr)
        return 2 if unverified else 0  # tools/pi/test_pilot.py: a plan with missing lines is still 0
    if args.command == "status" and unverified:
        print(f"refusing: {'; '.join(unverified)}", file=sys.stderr)
        return 2
    root = repo / "runtime" / "matrix" / m["name"]
    if args.command in ("status", "resume") and not (root / "queue.jsonl").is_file():
        print(f"refusing: matrix {m['name']} has no queue ({root / 'queue.jsonl'}): run it first", file=sys.stderr)
        return 2
    if args.command == "status":
        print_status(matrix.Matrix(root, _no_run, m["budget"], now=now, sleep=sleep), out)
        return 0
    for name, why in m["skipped"].items():
        print(f"scenario {name}: skipped, not ready: {why}", file=out)
    if not m["jobs"]:
        print(f"refusing: matrix {m['name']} has no job: no scenario of it is ready", file=sys.stderr)
        return 2
    if run_one is None and args.runner == "session" and host is None:
        print("refusing: no run_session host (the harness has none yet): use --runner legacy", file=sys.stderr)
        return 2
    if refusals := run_refusals(m, unverified, args.runner if run_one is None else "given", repo / ".env"):
        print("refusing: this matrix can't run yet; each line names its fix:", file=sys.stderr)
        for why in refusals:
            print(f"  {why}", file=sys.stderr)
        return 2
    todo = {**m, "jobs": jobs_to_play(m, root, args.retry_gave_up, now, sleep)}
    if run_one is None and (
        needs := setup_needs(todo, repo, environ, args.local)
    ):  # a given run_one: the caller's own setup
        # QA walk-1213 M2: each job's start failed on what plan names, three attempts each, a ticket each when logged
        # in, and the job ended gave_up with exit 0; refused here, nothing is written and no ticket is taken
        print("refusing: this machine can't start this matrix's runs yet; nothing played, no attempt was used:",
              file=sys.stderr)  # fmt: skip
        for need in needs:
            print(f"missing: {need}", file=sys.stderr)
        print(f"next: {SETUP_FIX}", file=sys.stderr)
        return 2
    if args.local and m["ticket"]:
        print('refusing: --local takes no ticket, and this matrix has ticket = "required": drop one of the two',
              file=sys.stderr)  # fmt: skip
        return 2
    other = tickets.other_site(environ) if args.runner == "session" and not args.local else None
    if other is not None and (m["ticket"] or takes_tickets(suite.suite_version())):
        # review-201 F1: its runs would take tickets, and the token isn't for this site. Without it an automatic matrix
        # played every run without one, a required one said "no site token"; refused before anything is played
        print(f"refusing: {other}; nothing played, no attempt was used", file=sys.stderr)
        print(f"next: {other.fix}", file=sys.stderr)
        return 2
    if run_one is None and (why := bg3le_problem(repo, environ)) is not None:
        if args.runner == "session" and submitted(m, environ, args.local):  # before its first ticket and model call
            print(f"refusing: {why}; nothing played, no ticket was taken", file=sys.stderr)
            print(f"next: {f'{nxt}; ' if (nxt := bg3le_next()) else ''}{LOCAL_FIX}", file=sys.stderr)
            return 2
        print(f"warning: {why}; this is a local run: bg3bench submit refuses it", file=sys.stderr)
    if before_play is not None:
        before_play()
    if run_one is None and args.runner == "session":
        run_one = session_run.SessionRun(m["name"], host, scenarios=m["scenarios"], sessions=repo / SESSIONS)
    elif run_one is None:
        try:
            flags, env = play_flags.table(m["conditions"], allow_gaps=m["allow_gaps"])
            files = write_scenarios(root, resolved(m))
        except ValueError as e:
            print(f"refusing: {e}", file=sys.stderr)
            return 2
        run_one = legacy_cli.LegacyCli(m["name"], flags, scenario_files=files, condition_env=env, repo=repo)
    session = run_one if isinstance(run_one, session_run.SessionRun) else None
    ticketed: tickets.Ticketed | None = None
    if m["ticket"]:
        if getattr(run_one, "run_dir", None) is None:  # the legacy runner: its run dir is play.py's to choose
            print("refusing: a ticketed matrix needs --runner session", file=sys.stderr)
            return 2
        try:
            run_one = ticketed = tickets.from_env(cast(tickets.Inner, run_one), repo, environ, urlopen, now)
        except ValueError as e:
            print(f"refusing: {e}", file=sys.stderr)
            return 2
    elif not args.local and auto_tickets(run_one, environ):
        run_one = ticketed = tickets.from_env(cast(tickets.Inner, run_one), repo, environ, urlopen, now, optional=True)
    if session is not None and ticketed is not None:
        # QA Q8-03: a job that takes a site ticket numbers its series after the account's highest run on the site too.
        # Only such a job asks: the series names the matrix, and the site hears of a ticketed attempt anyway.
        session.site_highest = tickets.run_numbers(environ, urlopen, lambda line: print(line, file=out, flush=True))
        session.reserve = ticketed.reserve  # pin-16: the ticket reserves the run's number on the site
    stopped = (lambda: getattr(host, "stopped", False) is True) if host is not None else None  # the live host's stop
    runtime = repo / "runtime" if (repo / "runtime").is_dir() else repo  # where the run's files go

    def disk(job: dict) -> str | None:  # the job's recording and video must fit (bg3harness.diskguard)
        return diskguard.start_refusal(runtime, m["scenarios"][job["scenario"]]["caps"]["run_hours"] * 60)

    if hasattr(run_one, "run_dir"):  # the legacy runner names no run dir
        run_one = Announced(cast(tickets.Inner, run_one), out, session.run_id if session is not None else None)
    if session is not None and not args.local:
        print(f"note: {ONE_MACHINE}", file=out)
    mx = matrix.Matrix(root, run_one, m["budget"], now=now, sleep=sleep, stopped=stopped, disk=disk, shared=m["shared"])
    try:
        mx.create(m["name"], m["jobs"])
    except ValueError as e:
        print(f"refusing: {e}", file=sys.stderr)
        return 2
    if ticketed is not None:
        ticketed.close_interrupted(mx.state())
    if args.retry_gave_up:
        for jid in mx.retry_gave_up():
            print(f"{jid}: played again (it gave up before)", file=out)
    stop = mx.run()
    print_status(mx, out)
    print_stop(mx, stop, out, again=again_command(args))
    gave_up = any(st["status"] == "gave_up" for st in mx.state().values())  # review 185 F2: not a clean finish
    return 0 if stop == matrix.FINISHED and not gave_up else 1
