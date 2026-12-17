# pyright: basic
"""bg3bench start: a guided walk in the terminal from a fresh clone (after the README's clone and `uv sync`) to a
submitted bench run, one screen per step (packages/bench/docs/SUBMIT.md, "The easy way").

    1 checks   the doctor's rows that aren't PASS, each with its fix; offers to install pi (npm ci in tools/pi)
    2 model    a verified pi profile (a run that counts on the suite), its scenario and max_cost (US dollars or none;
               the suggestion, costcap's rule where no matrix caps it, is the floor for a measured model); a missing
               API key is pasted (hidden) into the repo's .env, as the panel's Settings write it
    3 budget   runtime/budget.json: offers {"cap": ..., "spent": 0}; an existing one is only read
    4 save     the scenario's start save: downloaded from the site (its /api/config names the saves' storage) and
               installed with `saves install`'s checks (size, sha256 and .lsv sha1 against packages/bench/saves.json)
    5 login    `bg3bench login` (the token pasted hidden)
    6 plan     `bench plan` of the matrix this writes under runtime/start/, this checkout's code digest against the
               release's code pin, then asks before anything is spent
    7 play     `play.py bench run` of that matrix (it records the evidence video)
    8 submit   `bg3bench submit` of the run: the video, YouTube, the upload; again: the submission's status

Run it again at any time: each step checks the machine (not a log of what was done) and goes on when it is done. Its
choices are kept in runtime/start/state.json, which never holds a secret; nothing here prints one. Ctrl-C stops it
between writes, and a run in progress stops as its own command stops on Ctrl-C.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tomllib
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from bg3ai import hostos
from bg3harness import client_setup, profiles, spend, steam_paths
from bg3harness import pins as harness_pins

from bg3bench import costcap, guided, matrix, matrix_cli, saves, scenario, suite, tickets
from bg3bench.adapters import legacy_cli
from bg3bench.serve import settings

Json = dict[str, Any]
EXAMPLE = Path("packages/bench/matrices/community-v013.toml")  # the ready example: its profile and scenario are default
# matrices whose max_cost gives a choice's suggestion, in this order, and the factor on their value: community-v013's is
# a suggestion already (doubled, D265); launch-v1's record what our runs used, so the suggestion is twice that
COST_SOURCES = (("community-v013.toml", 1), ("launch-v1-*.toml", 2))
STATE = Path("runtime/start/state.json")
BUDGET = Path(matrix_cli.BUDGET)
DEFAULT_CAP = 3.0  # SUBMIT.md step 2's example: room for a second attempt of community-v013's $1.40
AGAIN = "run `uv run bg3bench start` again"
NPM_QUIET = ("--ignore-scripts", "--no-audit", "--no-fund", "--loglevel=error", "--no-progress")


class Stop(Exception):
    """A step that can't be done now: the message says what to do."""


def _run(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
    """A command in the foreground. Ctrl-C reaches it from the terminal too: wait for it to stop on its own (a run
    closes its game and records its end) instead of killing it."""
    p = subprocess.Popen(list(argv), cwd=cwd, env=dict(env))
    while True:
        try:
            return p.wait()
        except KeyboardInterrupt:
            print("\nwaiting for the command to stop ...", flush=True)


def _fetch(url: str, environ: Mapping[str, str]) -> bytes:
    req = urllib.request.Request(url, headers=tickets.access_headers(environ))
    with urllib.request.urlopen(req, timeout=60) as r:  # the site's and its storage's https URLs
        return r.read(saves.MAX_ZIP_BYTES + 1)


def _ask(prompt: str) -> str:
    return guided.ask_line(prompt, sys.stdout).strip()


def _doctor() -> list[Any]:
    from bg3harness import doctor

    return doctor.doctor()


def _cli(argv: Sequence[str], getpass: Callable[[str], str], environ: Mapping[str, str]) -> int:
    from bg3bench import cli

    return cli.main(list(argv), deps=cli.Deps(getpass=getpass, environ=dict(environ)))


def _secret(prompt: str) -> str:
    from bg3bench.cli import read_secret

    return read_secret(prompt)


@dataclass
class Wizard:
    """What the steps reach outside this process; tests swap them."""

    out: TextIO
    repo: Path = legacy_cli.REPO
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    ask: Callable[[str], str] = _ask
    getpass: Callable[[str], str] = _secret
    run: Callable[[Sequence[str], Path, Mapping[str, str]], int] = _run
    fetch: Callable[[str, Mapping[str, str]], bytes] = _fetch
    doctor: Callable[[], list[Any]] = _doctor
    cli: Callable[[Sequence[str], Callable[[str], str], Mapping[str, str]], int] = _cli
    open_page: Callable[[str], None] = guided.open_page
    windows: bool = hostos.WINDOWS
    python: str = sys.executable
    ignored: Callable[[Path], bool] = settings.git_ignored
    steam: Callable[[], tuple[bool, str]] = steam_paths.launch_ok  # off Windows: may the launcher start the game?
    steam_running: Callable[[], bool] = steam_paths.steam_running
    offline_required: Callable[[], tuple[bool, str]] = steam_paths.offline_required
    code: Callable[[Path], str | None] = harness_pins.code_digest  # what P02 compares with the release's code pin
    state: Json = field(default_factory=dict)

    def say(self, *lines: str) -> None:
        for ln in lines:
            print(ln, file=self.out, flush=True)

    def yes(self, question: str, default: bool = True) -> bool:
        a = self.ask(f"{question} [{'Y/n' if default else 'y/N'}] ").lower()
        return default if not a else a in ("y", "yes")

    def save_state(self) -> None:
        p = self.repo / STATE
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, p)  # a Ctrl-C leaves the old file or the new one, never half of one


def load_state(repo: Path) -> Json:
    try:
        doc = json.loads((repo / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# ------------------------------------------------------------------------------------------------------- 1 checks


def step_checks(w: Wizard) -> None:
    checks = w.doctor()
    bad = [c for c in checks if c.status != "PASS"]
    w.say(f"{len(checks) - len(bad)} of {len(checks)} checks pass.")
    for c in bad:
        w.say(f"  {c.status} {c.name}: {c.detail}", *([f"       fix: {c.fix}"] if c.fix else []))
    if any(c.name == "pi" and c.status != "PASS" for c in bad) and not any(
        c.name == "node" and c.status != "PASS" for c in bad
    ):
        npm = "npm.cmd" if w.windows else "npm"  # Windows PowerShell refuses npm.ps1 (doctor's fix says the same)
        if w.yes(f"Install pi now ({npm} ci --ignore-scripts in tools/pi)?"):
            # no audit or funding report: npm's advisories for pi's locked tree aren't the newcomer's to act on;
            # errors only, no spinner: live-19 saw a deprecation warn and raw cursor escapes in the middle of the steps
            rc = w.run([npm, "ci", *NPM_QUIET], w.repo / matrix_cli.PI_DIR, w.environ)
            w.say("pi installed." if rc == 0 else f"{npm} ci ended with exit {rc}: see its output above.")
    if not w.windows and any(c.name == "steam" for c in bad):  # step 6 checks it (the Linux launcher needs it)
        w.say("Steam must be running before step 6.")
    if any(c.status == "FAIL" for c in bad):
        w.say("A FAIL above stops the run at step 6 or 7; the steps before it can be done now.")
        if not w.yes("Go on with the other steps?"):
            raise Stop(f"fix the FAIL lines, then {AGAIN}")


# -------------------------------------------------------------------------------------------------------- 2 model


@dataclass(frozen=True)
class Choice:
    path: str  # repo-relative, with / (the matrix file's models entry on Windows too)
    profile: profiles.Profile


def served(prof: profiles.Profile) -> str:
    """The model id the endpoint is sent and the endpoint's host: deepseek-flash from api.deepseek.com."""
    host = urllib.parse.urlsplit(prof.endpoint.base_url).hostname if prof.endpoint else None
    return f"{prof.model} from {host}" if host else prof.model


def choices(repo: Path) -> tuple[list[Choice], list[str]]:
    """(the pi profiles a counted run can play: status verified; the others' names with why they aren't offered)."""
    ok, other = [], []
    for p in sorted((repo / "profiles").glob("*.toml")):
        try:
            prof = profiles.load(p)
        except (OSError, profiles.ProfileError):
            continue
        rel = p.relative_to(repo).as_posix()
        if prof.client == "pi" and prof.status == "verified":
            ok.append(Choice(rel, prof))
        elif prof.client == "claude" and prof.status == "verified":
            other.append(f"{p.name}: pilot (Claude Code plays its own prompt file): the site refuses it")
        elif prof.client == "pi":
            other.append(f"{p.name}: {served(prof)}: status {prof.status}, not a verified profile")
    return ok, other


def example(repo: Path) -> tuple[str, str]:
    """community-v013's profile and scenario."""
    raw = tomllib.loads((repo / EXAMPLE).read_text(encoding="utf-8"))
    return raw["models"][0], raw["scenarios"][0]


def known_cost(repo: Path, profile: str, scen: str) -> tuple[float, str] | None:
    """(the suggested max_cost, the matrix it comes from) of the first matrix of COST_SOURCES that plays only `profile`
    and caps `scen`, times its factor; None when none does."""
    for pattern, factor in COST_SOURCES:
        for p in sorted((repo / EXAMPLE.parent).glob(pattern)):
            raw = tomllib.loads(p.read_text(encoding="utf-8"))  # tracked matrices: CI loads every one
            cost = ((raw.get("budget") or {}).get("max_cost") or {}).get(scen)
            if raw.get("models") == [profile] and isinstance(cost, (int, float)) and not isinstance(cost, bool):
                return round(factor * float(cost), 2), p.name + (", doubled" if factor == 2 else "")
    return None


def suggestion(repo: Path, profile: str, scen: str) -> tuple[costcap.Suggestion, str]:
    """A run's suggested max_cost and where it comes from: a matrix of COST_SOURCES (known_cost), else the rule for any
    model (costcap.suggest, D276 b) on the scenario's time cap. A floor only for a model bench-v0.11 measured."""
    prof = profiles.load(repo / profile)
    if (known := known_cost(repo, profile, scen)) is not None:
        return costcap.Suggestion(known[0], costcap.measured(f"{prof.client}/{prof.model}"), "matrix"), known[1]
    minutes = scenario.load(repo / matrix_cli.SCENARIOS / f"{scen}.json")["caps"]["run_hours"] * 60
    s = costcap.suggest(prof, minutes)
    why = {
        "measured": f"{costcap.FACTOR} x this model's highest cost a minute in bench-v0.11, over {minutes:g} minutes",
        "priced": f"from the profile's prices: {costcap.FACTOR} x the dearest token mix a minute we measured, over "
        f"{minutes:g} minutes; we never ran this model",
        "unpriced": "the profile's prices are all 0",
    }
    return s, why[s.source]


def cap_text(max_cost: costcap.Cap) -> str:
    return "none (what the budget file has left)" if max_cost == costcap.NONE else f"${float(max_cost):.2f}"


def cap_need(w: Wizard) -> float:
    """What a run of the choice holds back in the budget: its cap; for none, the suggestion (0 without one)."""
    if (cap := w.state["max_cost"]) != costcap.NONE:
        return float(cap)
    return suggestion(w.repo, w.state["profile"], w.state["scenario"])[0].usd or 0.0


def playable(repo: Path) -> list[str]:
    """The suite's scenarios with a published start save that are ready to play (so step 4 always has a save)."""
    out = []
    for s in saves.load().get(suite.suite_version(), {}).values():
        for name in s.scenarios:
            sc = scenario.load(repo / matrix_cli.SCENARIOS / f"{name}.json")  # saves.json names only real ones
            if scenario.not_ready(sc) is None and name not in out:
                out.append(name)
    return sorted(out)


def _pick(w: Wizard, what: str, names: list[str], default: str, labels: list[str] | None = None) -> str:
    for i, n in enumerate(labels or names, 1):
        w.say(f"  {i:2}  {n}")
    while True:
        a = w.ask(f"{what} (number, Enter for {default}): ")
        if not a:
            return default
        if a.isdigit() and 1 <= int(a) <= len(names):
            return names[int(a) - 1]
        w.say(f"  give a number from 1 to {len(names)}")


def _number(w: Wizard, prompt: str, default: float | None, minimum: float = 0.0) -> float:
    while True:
        a = w.ask(prompt)
        if not a and default is not None:
            return default
        try:
            v = float(a.lstrip("$"))
        except ValueError:
            v = -1.0
        if math.isfinite(v) and v > minimum:
            return round(v, 2)
        w.say(f"  give a number of US dollars above {minimum:g}")


def key_missing(w: Wizard, prof: profiles.Profile) -> str | None:
    """The profile's key variable when neither the environment nor the repo's .env sets it (never its value)."""
    try:
        client_setup.api_key_env(prof, w.environ, w.repo / ".env")
    except client_setup.SetupRefused:
        return prof.endpoint.api_key_env if prof.endpoint else None
    return None


def step_model(w: Wizard) -> None:
    ok, other = choices(w.repo)
    ex_profile, ex_scenario = example(w.repo)
    st = w.state
    if st.get("profile") and st.get("scenario") and st.get("max_cost"):
        w.say(f"Chosen: {st['profile']} on {st['scenario']}, max_cost {cap_text(st['max_cost'])} a run.")
        if not w.yes("Keep it?"):
            st.clear()
    if not st.get("profile"):
        w.say("The model you benchmark: one of the verified pi profiles (any other needs allow_unverified, SUBMIT.md).")
        names = [c.path for c in ok]
        labels = [f"{c.path}: {served(c.profile)}, key {c.profile.endpoint.api_key_env if c.profile.endpoint else '-'}"
                  for c in ok]  # fmt: skip
        st["profile"] = _pick(w, "Profile", names, ex_profile if ex_profile in names else names[0], labels)
        if other:  # after the pick (live-11: the list of 7 came before the 4 it offers)
            w.say("Not offered here (packages/bench/docs/SUBMIT.md says how to play them):", *(f"  {o}" for o in other))
        scen = playable(w.repo)
        w.say("The scenario it plays:")
        st["scenario"] = _pick(w, "Scenario", scen, ex_scenario if ex_scenario in scen else scen[0])
        sug, why = suggestion(w.repo, st["profile"], st["scenario"])
        if sug.usd is None:
            line = f"  No suggestion ({why}): Enter takes none."
        else:
            line = f"  ${sug.usd:.2f} is the suggestion for this profile on {st['scenario']} ({why})" + (
                ", and the lowest cap allowed." if sug.floor else ", not a lower limit."
            )
        w.say(
            "max_cost is the run's cap in US dollars: the run stops there and counts as a fail (over_budget), so it "
            "must cover the whole scenario.",
            line,
            "  none: the run stops only at what your budget file has left.",
        )
        st["max_cost"] = costcap.ask(w.ask, w.say, "max_cost", sug.default, sug.lowest)
        st.pop("matrix", None)  # another choice: another matrix (step 6 names it)
        w.save_state()
    prof = profiles.load(w.repo / st["profile"])
    name = key_missing(w, prof)
    if name is None:
        w.say(f"API key: {prof.endpoint.api_key_env if prof.endpoint else 'none needed'} is set.")
        return
    dotenv = w.repo / ".env"
    w.say(f"{name} is set neither in the environment nor in {dotenv}.")
    if not w.yes(f"Paste it now? It goes into {dotenv} and isn't shown."):
        raise Stop(f"put {name}=<your key> in {dotenv}, then {AGAIN}")
    s = settings.Settings(dotenv, tickets.config_dir(w.environ), lambda: [name], ignored=w.ignored)
    try:
        s.set_key(name, w.getpass(f"{name}: ").strip())
    except settings.SettingsError as e:
        raise Stop(f"not saved: {e}; {AGAIN}") from None
    w.say(f"Saved {name} in {dotenv}.")


# ------------------------------------------------------------------------------------------------------- 3 budget


def default_cap(max_cost: float) -> float:
    """SUBMIT.md's $1.50, or room for two attempts of a dearer run (an invalid one is played again)."""
    return max(DEFAULT_CAP, math.ceil(2 * max_cost * 10) / 10)


def step_budget(w: Wizard) -> None:
    path, need = w.repo / BUDGET, cap_need(w)
    try:
        b = spend.read_budget(path)
    except spend.BudgetError as e:
        raise Stop(f'{e}: fix the file (for example {{"cap": {default_cap(need)}, "spent": 0}}), then {AGAIN}')
    if b is not None:
        left = round(b["cap"] - b["spent"], 6)
        w.say(f"{BUDGET}: ${b['spent']:.2f} of ${b['cap']:.2f} spent, ${left:.2f} free; a run holds back ${need:.2f}.")
        if left < need:
            raise Stop(f"raise cap in {path} (a live budget changes only by editing it), then {AGAIN}")
        return
    cap = default_cap(need)
    w.say(
        f"{BUDGET} caps what every paid run on this computer may spend. There is none yet.",
        f"Each attempt holds back ${need:.2f}; an invalid run is played again, so ${cap:.2f} leaves room for two.",
    )
    cap = _number(w, f"Cap in US dollars (Enter for {cap:.2f}): ", cap, minimum=need - 0.005)
    path.parent.mkdir(parents=True, exist_ok=True)
    spend.ensure_budget(path, cap)
    w.say(f'Wrote {path}: {{"cap": {cap:g}, "spent": 0}}.')


# --------------------------------------------------------------------------------------------------------- 4 save


@dataclass(frozen=True)
class Downloads:
    """saves.Store over the site's storage (its /api/config's saves_base_url)."""

    base: str
    fetch: Callable[[str], bytes]

    def get(self, key: str) -> bytes:
        return self.fetch(f"{self.base.rstrip('/')}/{key}")


def site(w: Wizard) -> str:
    """The site of `bg3bench login` or $BG3BENCH_SITE, else the public one."""
    return tickets.site_url(w.environ) or tickets.PUBLIC_SITE


def step_save(w: Wizard) -> None:
    from bg3bench.cli import INSTALLED_SAVES

    sc = scenario.load(w.repo / matrix_cli.SCENARIOS / f"{w.state['scenario']}.json")
    start = sc["start"]  # a save start: step 2 offers only scenarios with a published save (playable)
    name, tag = start["save"], suite.suite_version()
    index = saves.load().get(tag, {})
    story = steam_paths.saves_dir(w.environ)
    s = saves.Saves(index, saves.DirStory(story), saves.FileRecord(tickets.config_dir(w.environ) / INSTALLED_SAVES))
    got = s.status(name, start.get("save_sha1"))
    if got["status"] in ("installed", "stray"):
        w.say(f"Start save {name} is in {story}: {got['detail']}.")
        return
    if got["status"] == "wrong_hash":
        raise Stop(f"{story / name}: {got['detail']}: move that folder out of {story}, then {AGAIN}")
    if not story.is_dir():
        raise Stop(f"no Story save folder at {story}: {saves.NO_STORY_STEP}")
    if got["status"] != "missing":  # unknown: not a published save of this suite
        raise Stop(f"{name}: {got['detail']}")
    size = f"{(index[name].bytes or 0) / 1e6:.0f} MB"
    w.say(f"Start save {name} is not in {story}.")
    if not w.yes(f"Download it ({size}) from {site(w)} and install it?"):
        raise Stop(
            f"download {name}.zip from {site(w)}/submit, run `uv run bg3bench saves install <the zip>`, then {AGAIN}"
        )
    try:
        cfg = json.loads(w.fetch(f"{site(w)}/api/config", w.environ))
        base = cfg.get("saves_base_url") if isinstance(cfg, dict) else None
        if not base:
            raise Stop(f"{site(w)} names no download place for saves yet: try again later")
        done = s.install(name, Downloads(base, lambda url: w.fetch(url, w.environ)))
    except (OSError, ValueError) as e:  # saves.SavesError is a ValueError: its message says what differs
        raise Stop(f"not installed: {e}; {AGAIN}") from None
    w.say(f"{done}: {name} (size, sha256 and the .lsv's sha1 match packages/bench/saves.json).")


# -------------------------------------------------------------------------------------------------------- 5 login


def step_login(w: Wizard) -> None:
    why = matrix_cli.login_problem(w.environ)
    if why is None:
        w.say(f"Logged in to {tickets.site_url(w.environ)}.")
        return
    first = tickets.site_url(w.environ) is None and not (tickets.config_dir(w.environ) / tickets.SITE_TOKEN).exists()
    w.say(
        "Not logged in to the site yet." if first else f"Not logged in to the site ({why}).",
        "The run takes its ticket from the site with this login.",
    )
    a = w.ask(f"Site (Enter for {tickets.PUBLIC_SITE}): ")
    base = a or tickets.PUBLIC_SITE
    try:
        w.open_page(f"{base}/account")
        w.say(f"Opened {base}/account in your browser.")
    except OSError:
        pass  # login's own first line says to open it
    if w.cli(["login", "--site", base], w.getpass, w.environ) != 0:
        raise Stop(f"the login above failed: {AGAIN}")


# --------------------------------------------------------------------------------------------------------- 6 plan


def matrix_text(name: str, profile: str, scen: str, max_cost: costcap.Cap, offline: bool) -> str:
    return (
        f"# Written by `bg3bench start` ({STATE}): one run of {profile} on {scen}, like {EXAMPLE.name}.\n"
        f'name = "{name}"\n'
        "allow_gaps = false\n"
        f"allow_unverified = {'true' if offline else 'false'}\n"
        f'models = ["{profile}"]\n'
        f'scenarios = ["{scen}"]\n'
        'conditions = ["rules"]\n'
        "repeats = 1\n\n"
        "[budget]\n"
        f"max_cost = {{ {scen} = {json.dumps(max_cost)} }}\n"
    )


def matrix_path(w: Wizard) -> Path:
    """runtime/start/<name>.toml for the current choice: the name the state keeps, else the first start-<n> with no
    matrix folder yet (a matrix keeps its plan: another choice under an old name would be refused)."""
    name = w.state.get("matrix")
    if not name:
        n = 1
        while (w.repo / "runtime" / "matrix" / f"start-{n}").exists() or (
            w.repo / f"runtime/start/start-{n}.toml"
        ).exists():
            n += 1
        name = w.state["matrix"] = f"start-{n}"
        w.save_state()
    p = w.repo / "runtime" / "start" / f"{name}.toml"
    prof = profiles.load(w.repo / w.state["profile"])
    text = matrix_text(name, w.state["profile"], w.state["scenario"], w.state["max_cost"], prof.status != "verified")
    if not p.is_file() or p.read_text(encoding="utf-8") != text:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
    return p


def job_state(w: Wizard) -> Json | None:
    """The matrix's one job as matrix.Matrix.state() folds it, None before it was first played."""
    root = w.repo / "runtime" / "matrix" / w.state["matrix"]
    if not (root / "queue.jsonl").is_file():
        return None
    st = matrix.Matrix(root, matrix_cli._no_run, w.repo / BUDGET, now=lambda: 0.0, sleep=lambda s: None).state()
    return next(iter(st.values()), None)


def steam_fix(w: Wizard, said: str) -> str:
    """What to do about a Steam the launcher refuses: start it (in offline mode where this machine requires that), or
    where it runs online on such a machine, launch_ok's `said` and restart it offline (live-19 A)."""
    if w.steam_running():
        return f"{said}: restart Steam in offline mode (docs/SETUP.md)"
    if w.offline_required()[0]:
        return "not running: start Steam in offline mode and leave it running (this machine requires it, docs/SETUP.md)"
    return "not running: start Steam and leave it running"


def code_problem(w: Wizard) -> str | None:
    """Prints this checkout's code digest against the installed suite's release code pin (the README says a run from
    main counts while they are equal, live-19 D); why the site would reject the run (P02) when they differ, or None."""
    tag = suite.suite_version()
    want = (json.loads((matrix_cli.RELEASES / f"{tag}.json").read_text(encoding="utf-8")).get("pins") or {}).get(
        "code_sha1"
    )
    if not want:  # a release before code pins
        return None
    code = w.code(w.repo)
    if code == want:
        w.say(f"Code digest {code}: the same as {tag}'s code pin.")
        return None
    if code is not None and code in suite.code_exceptions(tag):
        w.say(f"Code digest {code}: not {tag}'s code pin ({want}), but one its suite.json lets count.")
        return None
    return (
        f"code: this checkout's code digest ({code or 'none: not a git checkout'}) is not {tag}'s code pin ({want}), "
        f"so the site would reject the run (P02): check out the tag {tag} and follow packages/bench/docs/SUBMIT.md"
    )


def step_plan(w: Wizard) -> None:
    p = matrix_path(w)
    rel = p.relative_to(w.repo).as_posix()
    js = job_state(w)
    if js is not None and js["status"] == "done":
        w.say(f"{rel} has played its run.")
        return
    if matrix_cli.main(["plan", "--matrix", str(p)], repo=w.repo, out=w.out, environ=w.environ) != 0:
        raise Stop(f"the plan above refuses: {AGAIN} after fixing it")
    m = matrix_cli.load(p, w.repo)
    blockers = matrix_cli.setup_needs(m, w.repo, w.environ)
    if (why := matrix_cli.bg3le_problem(w.repo, w.environ)) is not None:
        blockers.append(f"bg3le: {why}")
    if (why := matrix_cli.login_problem(w.environ)) is not None:
        blockers.append(f"not logged in: {why}")
    if (why := code_problem(w)) is not None:
        blockers.append(why)
        w.say(why)
    if not w.windows:  # live-11: "Play it now?" with no Steam, then the launch refused ("Steam not ready")
        ready, said = w.steam()
        if not ready:
            blockers.append(f"Steam: {steam_fix(w, said)}")
            w.say(f"missing: {blockers[-1]}")
    if blockers:
        n = len(blockers)
        raise Stop(f"{n} {'thing above stops' if n == 1 else 'things above stop'} the run (each line names its fix): "
                   f"fix {'it' if n == 1 else 'them'}, then {AGAIN}")  # fmt: skip
    w.say(
        f"Ready: 1 run of {w.state['profile']} on {w.state['scenario']}; it may spend up to {cap_text(w.state['max_cost'])} "
        "(a little more if its last call ends past the cap), and again for each attempt an invalid run needs.",
        "Submit every valid run of a cell or none of them (the site's terms): picking the best of several attempts "
        "is a false submission.",
    )
    if not w.yes("Play it now? This starts the game and spends money.", default=False):
        raise Stop(f"nothing was played: {AGAIN} when you want to play it")
    w.state["confirmed"] = w.state["matrix"]
    w.save_state()


# --------------------------------------------------------------------------------------------------------- 7 play


def step_play(w: Wizard) -> None:
    js = job_state(w)
    rel = (w.repo / "runtime" / "start" / f"{w.state['matrix']}.toml").relative_to(w.repo).as_posix()
    if js is not None and js["status"] == "gave_up":
        raise Stop(
            f"its job gave up after {len(js['attempts'])} attempts (their lines say why); to play it again: "
            f"uv run python runner/play.py bench run --matrix {rel} --retry-gave-up"
        )
    if js is None or js["status"] != "done":
        if w.state.get("confirmed") != w.state.get("matrix"):
            raise Stop(f"step 6 wasn't confirmed: {AGAIN}")
        env = dict(w.environ)
        if env.pop("BG3AI_BENCH_RECORD", None) == "0":
            w.say("BG3AI_BENCH_RECORD=0 is set: ignored here, a run you submit needs its video.")
        w.say(f"Playing: python runner/play.py bench run --matrix {rel}", "Leave the game window alone while it plays.")
        rc = w.run([w.python, "runner/play.py", "bench", "run", "--matrix", rel], w.repo, env)
        js = job_state(w)
        if js is None or js["status"] != "done":
            status = js["status"] if js else "not started"
            raise Stop(
                f"the run didn't end valid ({status}, exit {rc}): its lines above say why; {AGAIN} to play again"
            )
    w.state["run_dir"] = str(run_dir(w, js))
    w.save_state()
    w.say(f"Run done: {w.state['run_dir']}")


def run_dir(w: Wizard, js: Json) -> Path:
    """The folder of the job's valid attempt (the matrix's start record names it)."""
    for a in reversed(js["attempts"]):
        if a["result"] and a["result"]["valid"] and a.get("run_dir"):
            d = Path(a["run_dir"])
            return d if d.is_absolute() else w.repo / d
    raise Stop("the matrix records no folder for its valid run: run `uv run bg3bench submit runtime/sessions/<run>`")


# ------------------------------------------------------------------------------------------------------- 8 submit


def step_submit(w: Wizard) -> None:
    d = w.state["run_dir"]
    w.say(
        "bg3bench submit packs and checks the run, renders its evidence video and opens YouTube's upload page.",
        "Upload the video to your own channel, unlisted or public, with embedding on, and keep the title it gives you",
        "(it holds the run id). YouTube takes videos over 15 minutes only from a phone-verified account.",
        "Paste the video's URL when it asks; Enter without one stops there, and this command goes on from there.",
    )
    if w.cli(["submit", d], w.getpass, w.environ) != 0:
        raise Stop(f"submit stopped: its next: line says what to do; {AGAIN} after that")


STEPS: tuple[tuple[str, Callable[[Wizard], None]], ...] = (
    ("Check this computer", step_checks),
    ("The model you benchmark", step_model),
    ("The budget", step_budget),
    ("The start save", step_save),
    ("Log in to the site", step_login),
    ("The plan and its cost", step_plan),
    ("Play the run (it records the video)", step_play),
    ("Upload the video and submit", step_submit),
)


def main(w: Wizard | None = None) -> int:
    w = w or Wizard(out=sys.stdout)
    w.state = load_state(w.repo)
    w.say("bg3bench start: from this checkout to a submitted run. Run it again at any time to go on.")
    try:
        for i, (title, step) in enumerate(STEPS, 1):
            w.say("", f"== Step {i} of {len(STEPS)}: {title}")
            step(w)
    except Stop as e:
        w.say("", f"Stopped at step {i}: {e}")
        return 1
    except KeyboardInterrupt:
        w.say("", f"Stopped (Ctrl-C). What is done stays done: {AGAIN} to go on.")
        return 130
    except client_setup.SetupRefused as e:  # a .env that isn't UTF-8 and the like: it says what to fix
        w.say("", f"Stopped: {e}; {AGAIN}")
        return 1
    w.say("", "Done. The status page above shows the site's checks; this command shows it again.")
    return 0
