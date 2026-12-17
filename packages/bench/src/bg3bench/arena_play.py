# pyright: basic
"""`bg3bench arena --pair X.toml Y.toml`: one pairing of the community arena (bg3bench.community_arena), played here.

A pairing is two matches on one seed with the sides swapped: match 1 has X on side A, match 2 X on side B. Each match
takes its own ticket from the site (`/api/community-arena/tickets`) before the game starts; match 1's ticket names the
pairing and the seed the site drew, match 2 asks with that pairing and gets the same seed. Its beats cover facts.jsonl,
rolls.jsonl and both sides' events logs (ticket_hash.is_arena_stream). A refused ticket starts nothing: there is no
ticket-less arena match. A match 1 that ended invalid ends the pairing (it can't count) and match 2 isn't played,
except in a plumbing pairing (a scripted side, `--plumbing`), where the scripted end every scripted match has is the
expected end: both matches play.

Each match is `runner/play.py arena` in a process of its own, as a match on this machine is played anyway (the same
runner, launcher, recorder and paths a bench run uses, on Windows too): `--arena <pairing dir>/arena/<arena>.json`, the
released arena file with only the seed changed, `--max-cost` = the match's cap when a side is paid: the release's
max_cost_per_match (v1, v2), else the submitter's (`--cap X Y`, match_cap: the two sides' caps together, each at least
its player's suggestion where that is a floor; `none` = half of what runtime/budget.json has left). That cap goes into
pairing.json and each match's ticket request (max_cost, uncapped), the same for both matches, with each side's
suggestion (`suggested`). A release with open_players (v3) seats any pi model too (CommunityRelease.suggestion).

Folders, under <runtime>/sessions/: `<out>/` holds pairing.json and the arena file; the matches play in `<out>~m1/` and
`<out>~m2/` (their ticket.json and ticket.beats.jsonl stay there, never bundled). `bg3bench submit <out>` submits both.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bg3harness import profiles, spend

from bg3bench import costcap, matrix, tickets
from bg3bench.community_arena import SCRIPTED, SCRIPTED_PLAYER, CommunityRelease
from bg3bench.submission import ticket_hash

Json = dict[str, Any]

TICKETS_PREFIX = "/api/community-arena/tickets"
PAIRING = "pairing.json"
PAIRING_SCHEMA = "bg3bench.arena_pairing.v1"
MATCHES = ("m1", "m2")
REFUSED_EXIT = 2  # play.py arena: refused before the match played
# The site's grace (website src/arena/releases.ts GRACE_S): a started ticket still unsubmitted this long after it
# expired leaves its submitter out of the community ratings.
GRACE_H = 48
MAX_MATCH_CAP = 1000.0  # USD: the site's ceiling on a ticket's max_cost (a "none" cap is cut to it)


class ArenaPlayError(ValueError):
    pass


@dataclass(frozen=True)
class Seat:
    """One side's player: its profile as play.py arena takes it (a path, or `scripted`), name and profile digest;
    `unverified` when its profile's status isn't verified, which the release allows only for an arena allowlist entry
    (its `players` entry with verified false) or a player it doesn't list (open_players): play.py arena then needs
    --allow-unverified. `suggestion`: its cap's (a release with the submitter's caps)."""

    profile: str
    player: str
    digest: str | None
    client: str
    unverified: bool = False
    suggestion: costcap.Suggestion | None = None

    @property
    def floor(self) -> float | None:
        return self.suggestion.lowest if self.suggestion else None

    @property
    def paid(self) -> bool:
        return spend.is_paid(self.client)


def seat(ref: str, rel: CommunityRelease, repo: Path, *, plumbing: bool = False) -> Seat:
    """The side a profile plays in `rel` (ArenaPlayError when the release doesn't allow it). A profile inside the repo is
    named by its path from the repo, so the match's arena.json names no home folder."""
    capped = rel.max_cost_per_match is None  # the submitter's caps: each side has a suggestion
    if ref == SCRIPTED:
        if why := rel.player_problem(SCRIPTED_PLAYER, None, plumbing=plumbing):
            raise ArenaPlayError(why)
        return Seat(
            SCRIPTED, SCRIPTED_PLAYER, None, SCRIPTED, suggestion=rel.suggestion(SCRIPTED_PLAYER) if capped else None
        )
    path = Path(ref) if Path(ref).is_file() else repo / ref
    try:
        p = profiles.load(path)
    except (OSError, profiles.ProfileError) as e:
        raise ArenaPlayError(f"{ref}: {e}") from None
    digest = profiles.digest(p)
    player = f"{p.client}/{p.model}"  # bg3bench.arena_matrix.player: what arena_start's sides name
    if why := rel.player_problem(player, digest, plumbing=plumbing):
        raise ArenaPlayError(f"{ref}: {why}")
    # play.py arena refuses an unverified profile without --allow-unverified (matrix_cli.load_profile), after the
    # ticket: so it is decided here, before any ticket. The status isn't part of the digest.
    allowlisted = not rel.listed(player) or rel.players[player].get("verified") is False
    if p.status == "unsupported" or (p.status != "verified" and not allowlisted):
        raise ArenaPlayError(f"{ref}: profile status {p.status!r}; {rel.name} plays {player} only verified")
    resolved = path.resolve()
    shown = resolved.relative_to(repo.resolve()).as_posix() if resolved.is_relative_to(repo.resolve()) else str(path)
    sug = rel.suggestion(player, p) if rel.max_cost_per_match is None else None
    return Seat(shown, player, digest, p.client, unverified=p.status != "verified", suggestion=sug)


def match_names(out: str) -> dict[str, str]:
    return {m: f"{out}~{m}" for m in MATCHES}


@dataclass(frozen=True)
class MatchCap:
    """A pairing's money cap per match, the submitter's: `caps` {"X", "Y"} as given (USD or "none"), `max_cost` the
    match's cap (both sides together), `uncapped` when a side said none."""

    caps: dict[str, costcap.Cap]
    max_cost: float
    uncapped: bool


def match_cap(rel: CommunityRelease, seats: Sequence[Seat], given: Sequence[str | float], runtime: Path) -> MatchCap:
    """The match's cap from each side's (ArenaPlayError when one is under its player's floor, its suggestion for a
    measured model, or the whole is). `none` on a side: the match's cap is half of what runtime/budget.json has left
    now (a pairing's two matches), cut to the cent and to MAX_MATCH_CAP, and it must still reach the floors."""
    caps: dict[str, costcap.Cap] = {}
    for name, s, g in zip(("X", "Y"), seats, given, strict=True):
        try:
            caps[name] = costcap.parse(g, s.floor)
        except costcap.CapError as e:
            raise ArenaPlayError(f"{s.player}'s cap: {e}") from None
    parts = [(s.floor or 0.0) if c == costcap.NONE else float(c) for c, s in zip(caps.values(), seats)]
    floor = round(sum(parts), 6)
    if costcap.NONE not in caps.values():
        total = round(sum(float(c) for c in caps.values()), 6)
        if total > MAX_MATCH_CAP:
            raise ArenaPlayError(f"the match's cap ${total:g} is over ${MAX_MATCH_CAP:g}, the most the site takes")
        return MatchCap(caps, total, False)
    try:
        budget = spend.read_budget(runtime / "budget.json")
    except spend.BudgetError as e:
        raise ArenaPlayError(str(e)) from None
    if budget is None:
        raise ArenaPlayError(f"a cap of none stops at the global budget: write {{\"cap\": <USD>, \"spent\": 0}} to "
                             f"{runtime / 'budget.json'}")  # fmt: skip
    total = min(costcap.floor_cents((budget["cap"] - budget["spent"]) / 2), MAX_MATCH_CAP)
    if total + costcap.SLACK < floor:
        raise ArenaPlayError(
            f"a cap of none gives each match half of what {runtime / 'budget.json'} has left, ${total:.2f}, under the "
            f"${floor:.2f} these caps need (the suggested caps are the lowest allowed): raise its cap"
        )
    return MatchCap(caps, total, True)


def budget_refusal(seats: Sequence[Seat], cap: float, runtime: Path) -> str | None:
    """A paid side needs runtime/budget.json with both matches' caps left (2 x `cap`, D-v), checked before any ticket
    is taken: with one cap left, match 1 would play and match 2 be refused, a pairing that can never count."""
    if not any(s.paid for s in seats):
        return None
    try:
        budget = spend.read_budget(runtime / "budget.json")
    except spend.BudgetError as e:
        return str(e)
    need = round(2 * cap, 6)
    if budget is None:
        return (
            f"a paid side needs a global budget with ${need:.2f} left (a pairing's two matches, 2 x ${cap:g}): write "
            f'{{"cap": {need:.2f}, "spent": 0}} to {runtime / "budget.json"}'
        )
    left = round(budget["cap"] - budget["spent"], 6)
    if left < need:
        # cents: what is left rounded down, the raise rounded up, so a shortfall under half a cent still shows
        has, short = math.floor(round(max(left, 0) * 100, 6)) / 100, math.ceil(round((need - left) * 100, 6)) / 100
        return (
            f"the global budget in {runtime / 'budget.json'} has ${has:.2f} left, less than the ${need:.2f} a "
            f"pairing's two matches need (2 x ${cap:g}): raise its cap by ${short:.2f}"
        )
    return None


Run = Callable[..., Any]


@dataclass
class MatchRun:
    """run_one for tickets.Ticketed: one match through `runner/play.py arena`, on the seed in its ticket.json."""

    rel: CommunityRelease
    repo: Path
    runtime: Path
    pairing_dir: Path
    run: Run = subprocess.run
    python: str = sys.executable
    environ: Mapping[str, str] | None = None

    def run_dir(self, job: Mapping[str, Any]) -> Path:
        return self.runtime / "sessions" / job["name"]

    def arena_file(self, seed: int) -> Path:
        """The released arena file with only its seed changed, named as the arena (bg3bench.arena.load wants that)."""
        self.rel.arena()  # its file is the released one (sha256)
        doc = json.loads(self.rel.arena_path().read_text(encoding="utf-8"))
        path = self.pairing_dir / "arena" / f"{self.rel.arena_name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**doc, "seed": seed}, indent=1) + "\n", encoding="utf-8")
        return path

    def command(self, job: Mapping[str, Any], arena_file: Path) -> list[str]:
        a, b = job["A"], job["B"]
        cmd = [self.python, str(self.repo / "runner" / "play.py"), "arena", "--arena", str(arena_file)]
        cmd += ["--a", a.profile, "--b", b.profile, "--out", job["name"]]
        if a.unverified or b.unverified:  # only an allowlist entry or an unlisted player gets here unverified (seat)
            cmd += ["--allow-unverified"]
        if a.paid or b.paid:
            cmd += ["--max-cost", f"{job.get('max_cost') or self.rel.max_cost_per_match:g}"]
        return cmd

    def __call__(self, job: dict[str, Any]) -> matrix.RunResult:
        d = self.run_dir(job)
        ticket = json.loads((d / tickets.TICKET_FILE).read_text(encoding="utf-8"))
        env = {**(os.environ if self.environ is None else self.environ), "BG3AI_RUNTIME": str(self.runtime)}
        rc = self.run(self.command(job, self.arena_file(ticket["seed"])), cwd=self.repo, env=env, check=False)
        return result_of(getattr(rc, "returncode", rc), d)


def result_of(returncode: int, run_dir: Path) -> matrix.RunResult:
    """A match's RunResult from play.py arena's exit code and its arena.json."""
    if returncode == REFUSED_EXIT:
        return matrix.RunResult(None, False, False, 0.0, "refused: play.py arena refused the match", True, refused=True)
    try:
        doc = json.loads((run_dir / "arena.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return matrix.RunResult(
            run_dir.name, False, False, None, "harness_failure: the match wrote no arena.json", True
        )
    cost = round(sum(v or 0.0 for v in (doc.get("costs") or {}).values()), 6)
    invalid = doc.get("invalid")
    if invalid is None and doc.get("end") is None:
        invalid = "harness_failure: the match has no end"
    return matrix.RunResult(run_dir.name, invalid is None, None, cost, None if invalid is None else str(invalid), True)


# arena.json `invalid`'s first word -> the arena ticket's end reason (the site's list: the run reasons without
# off_route, unseeded and foreign_save, plus client_fault and over_budget)
ARENA_REASONS = {
    "client_fault": "client_fault",
    "over_budget": "over_budget",
    "fault": "harness_failure",
    "harness_failure": "harness_failure",
    "abort": "operator",
}


def arena_reason(result: matrix.RunResult) -> str | None:
    """A match's end reason (None: valid, or a plumbing test's scripted end). Only the first word of arena.json's
    `invalid` is read."""
    if result.valid or plumbing_end(result):
        return None  # a scripted end is no failure, and the site's list has no word for it (AB-10): no reason
    if result.refused:
        return "refused"
    word = (result.invalid_reason or "").split(":")[0].split()[0] if (result.invalid_reason or "").strip() else ""
    return ARENA_REASONS.get(word, "error")


def plumbing_end(result: matrix.RunResult) -> bool:
    """The match ended as every match with a scripted side does (bg3harness.arena.match: invalid "scripted: ...", never
    graded) and nothing else made it invalid."""
    return not result.valid and not result.refused and (result.invalid_reason or "").startswith(f"{SCRIPTED}:")


class ArenaTicketed(tickets.Ticketed):
    """A match's ticket from the community arena's routes: the request names the release, the match and both sides;
    the answer is a run ticket's fields plus the pairing and the seed."""

    streams = staticmethod(ticket_hash.is_arena_stream)
    reason = staticmethod(arena_reason)
    # a 401 at match 2: the same command with the same --out refuses, its dir holds match 1 (review-202 N2)
    holder = "this pairing"
    held_step = (
        "run `uv run bg3bench login` again if you haven't yet, then `uv run bg3bench arena` with another --out: a new pairing starts"
        " with the new login"
    )

    def __init__(self, run_one: MatchRun, site: tickets.Site, **kw: Any) -> None:
        super().__init__(run_one, site, suite_tag=run_one.rel.name, optional=False, **kw)
        self.rel = run_one.rel

    def cell(self, job: Mapping[str, Any]) -> Json:
        a, b = job["A"], job["B"]
        req: Json = {
            "kind": "arena",
            "release": self.rel.name,
            "arena": self.rel.arena_name,
            "match": job["match"],
            "side_a": a.player,
            "side_b": b.player,
            "digests": {"A": a.digest, "B": b.digest},
        }
        if self.rel.max_cost_per_match is None:  # v3: the submitter's cap goes to the site (v1, v2: never)
            req |= {"max_cost": job["max_cost"], "uncapped": job["uncapped"], "suggested": suggested(a, b)}
        return req | ({"pairing": job["pairing"]} if job.get("pairing") else {})

    def accept(self, body: Json, cell: Json) -> Json | str:
        ticket = super().accept(body, cell)
        if isinstance(ticket, str):
            return ticket
        pairing, seed = body.get("pairing"), body.get("seed")
        if not tickets.UUID.fullmatch(str(pairing)) or type(seed) is not int or seed not in self.rel.seeds():
            return "the site's answer names no pairing or no seed of this release"
        if cell.get("pairing") and pairing != cell["pairing"]:
            return "the site's answer names another pairing"
        return ticket | {"pairing": pairing, "seed": seed}


def suggested(a: Seat, b: Seat) -> Json:
    """Each side's suggestion as a v3 ticket request and pairing.json carry it: {"A": {usd, floor, source}, "B"}, null
    for a scripted side (ARENA-V3-CAP.md 7.1: the site takes no other shape for it)."""
    return {
        s: None if seat.suggestion is None or seat.client == SCRIPTED else
        {"usd": seat.suggestion.usd, "floor": seat.suggestion.floor, "source": seat.suggestion.source}
        for s, seat in (("A", a), ("B", b))
    }  # fmt: skip


def submit_by(expires_at: float) -> str:
    """The submit deadline of a ticket that expires at `expires_at` (epoch s): GRACE_H later, in UTC."""
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(expires_at + GRACE_H * 3600))


def play_pairing(
    ticketed: ArenaTicketed,
    x: Seat,
    y: Seat,
    out: str,
    *,
    say: Callable[[str], None],
    now: Callable[[], float] = time.time,
    cap: MatchCap | None = None,
) -> int:
    """Play the pairing: 0 both matches valid (a plumbing pairing: both ended as plumbing tests), 1 a match ended
    invalid, 2 refused before a match played. `cap`: the submitter's (match_cap), which a release without its own
    max_cost_per_match needs and one with it never takes."""
    runner: MatchRun = ticketed.run_one  # type: ignore[assignment]
    pdir = runner.pairing_dir
    if (pdir / PAIRING).exists():
        raise ArenaPlayError(f"{pdir} holds a pairing already: pass another --out")
    if (cap is None) != (runner.rel.max_cost_per_match is not None):
        raise ArenaPlayError(f"{runner.rel.name}: " + ("give each side's cap (--cap X Y)" if cap is None else
                             "the release fixes the cap per match: leave --cap out"))  # fmt: skip
    max_cost = cap.max_cost if cap else runner.rel.max_cost_per_match
    assert max_cost is not None
    if why := budget_refusal((x, y), max_cost, runner.runtime):
        raise ArenaPlayError(why)
    if cap is not None:  # only the match's cap is enforced (review S2): the sides' caps are its parts
        say(f"Cap: ${max_cost:.2f} a match, both sides together" + (" (none: half of what the budget file has left)"
            if cap.uncapped else f" (X ${float(cap.caps['X']):.2f} + Y ${float(cap.caps['Y']):.2f})"))  # fmt: skip
    names = match_names(out)
    plumbing = SCRIPTED in (x.client, y.client)  # seat allows a scripted side only with --plumbing
    pairing: str | None = None
    expires: list[float] = []  # each ticket's expires_at: the first one sets the submit deadline
    for i, m in enumerate(MATCHES, 1):
        a, b = (x, y) if i == 1 else (y, x)
        job = {"id": f"{out} {m}", "name": names[m], "match": i, "A": a, "B": b, "pairing": pairing}
        if cap is not None:
            job |= {"max_cost": cap.max_cost, "uncapped": cap.uncapped}
        say(f"{m}: A {a.player} vs B {b.player}")
        result = ticketed(job)
        ticket = _read_json(runner.run_dir(job) / tickets.TICKET_FILE)
        earlier = list(expires)  # the tickets of the matches before this one
        if ticket is not None and isinstance(ticket.get("expires_at"), (int, float)):
            expires.append(ticket["expires_at"])
        if i == 1 and ticket is not None and "pairing" in ticket:
            pairing = ticket["pairing"]
            pdir.mkdir(parents=True, exist_ok=True)
            doc = {
                "schema": PAIRING_SCHEMA,
                "release": runner.rel.name,
                "pairing": pairing,
                "seed": ticket["seed"],
                "players": {"X": x.player, "Y": y.player},
                "matches": names,
                "created": round(now(), 3),
            }
            if cap is not None:
                doc |= {"caps": cap.caps, "max_cost": cap.max_cost, "uncapped": cap.uncapped,
                        "suggested": dict(zip(("X", "Y"), suggested(x, y).values(), strict=True))}  # fmt: skip
            (pdir / PAIRING).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        if result.refused:
            # a refused match played nothing and its ticket (if any) ends not_played, which the site doesn't count as
            # started: only an earlier match's ticket is left to submit
            then = f". Submit what was ticketed: bg3bench submit {pdir}{_deadline(earlier)}" if earlier else ""
            say(f"{m}: refused, nothing played: {result.invalid_reason}{then}")
            return 2
        if plumbing and plumbing_end(result):
            say(f"{m}: ended as a plumbing test ({result.invalid_reason}), never graded")
            continue
        if not result.valid:
            say(
                f"{m}: ended invalid ({result.invalid_reason}), so this pairing can't count"
                + (" and match 2 isn't played" if i == 1 else "")
                + f". Submit what was ticketed anyway: bg3bench submit {pdir}{_deadline(expires)}"
            )
            return 1
        say(f"{m}: valid, ${result.cost_usd or 0:.4f}")
    if plumbing:
        say(
            f"Pairing {pairing} played, a plumbing test that is never counted. Next: bg3bench submit {pdir} --plumbing"
            + _deadline(expires)
        )
        return 0
    say(f"Pairing {pairing} played. Next: bg3bench submit {pdir}{_deadline(expires)}")
    return 0


def _deadline(expires: Sequence[float]) -> str:
    """The end message's deadline clause, from the earliest ticket (Q10-04)."""
    when = f", by {submit_by(min(expires))}" if expires else ""
    return (
        f"{when}: a started match's ticket still unsubmitted {GRACE_H} hours after it expired keeps you out of the "
        "community ratings."
    )


def _read_json(path: Path) -> Json | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def is_match_dir(d: Path) -> bool:
    return (d / "arena.json").is_file() or ((d / "facts.jsonl").is_file() and (d / "A.events.jsonl").is_file())
