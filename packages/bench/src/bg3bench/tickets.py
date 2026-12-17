"""Run tickets, the client side: the matrix process asks the site for a ticket before each run and reports while it plays.

`Ticketed(run_one)` wraps a matrix's run_one (matrix.py's loop doesn't change). Before the run it takes a ticket from
the site and writes <run_dir>/ticket.json; while the run plays a daemon thread sends a beat every `beat_s` seconds (how
far each record stream has got and the root over those lines, ticket_hash); when run_one returns it sends the end.

Nothing here can stop a run or block the game. Taking the ticket is the one step that can refuse: no token, the site
down or refusing, or a clock over MAX_CLOCK_S off give `RunResult(refused=True)`, the matrix's path for a start refused
before any play (no attempt, $0, the matrix stops and a later `bench run` resumes). An `optional` Ticketed (the
matrix's automatic tickets, CONTRACT.md revision 2: tickets are optional) plays the run without a ticket instead and
says why through `warn`: the site takes such a run into review, without the ticketed badge. A refusal the site gives
every run of the cell (FINAL: the suite isn't open, is closed or takes no tickets, the account is banned or hasn't
accepted the current terms; or a 401, the saved token isn't the site's) refuses the start there too, with the site's
sentence: played, the run couldn't be submitted. From then on every failure goes to
ticket.beats.jsonl: each request has one try and a 10 s timeout, a lost beat is covered by the next (they are
cumulative), and a 401 or 410 stops the beats while the run plays on. An end that can't be delivered stays in
ticket.json, and `deliver_end` tries again (a matrix restart, Validate, Upload).

The site token comes from its file, read by this process only: it isn't put in the run's environment. What leaves the
machine is the cell, line counts, roots and a reason from REASONS: never a path, a message or a score.

ticket.json and ticket.beats.jsonl stay in the run dir and never go in a bundle (pack.bundle_files selects by name).
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlencode, urlparse

from bg3harness.client_setup import read_dotenv

from bg3bench import matrix, suite
from bg3bench.submission import scrub, ticket_hash

Json = dict[str, Any]
Open = Callable[..., Any]

TICKET_FILE = "ticket.json"
BEATS_FILE = "ticket.beats.jsonl"
TIMEOUT_S = 10.0
# GET /api/me/runs?series=: the account's highest run number of a series (run_numbers); an attempt's start waits this
# at most, once; a highest past RUNS_MAX is no run of ours (a crafted id), so it doesn't count
RUNS_PATH, RUNS_TIMEOUT_S, RUNS_MAX = "/api/me/runs", 3.0, 99999
MAX_CLOCK_S = 60  # the machine's clock against the site's when the ticket is issued
JOIN_S = TIMEOUT_S + 5  # how long the end waits for a beat that is still being sent
SITE_ENV = "BG3BENCH_SITE"
CONFIG_ENV = "BG3BENCH_CONFIG_DIR"  # where the panel keeps the site token (its --config-dir)
SITE_TOKEN = "site-token"
SITE_FILE = "site"  # the site's URL, saved by `bg3bench login`: $BG3BENCH_SITE wins
GIVE_SITE = ", the address your browser shows on the site"
PUBLIC_SITE = "https://benchmark.bogdantruta.com"  # named in hints only: --site has no default (D176)
# the one next step for a computer that knows no site, wherever it is refused or planned (walk-1213 m3, m4)
LOGIN_STEP = f"run `uv run bg3bench login --site {PUBLIC_SITE}`, or with another site's https:// address{GIVE_SITE}"
ACCESS_ID_ENV, ACCESS_SECRET_ENV = "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEX64 = re.compile(r"[0-9a-f]{64}")
# The site's reasons. An invalid run's free-text reason maps onto them (reason_of), so no path or message reaches it.
REASONS = (
    "harness_failure",
    "runner_error",
    "artifacts_failed",
    "error",
    "interrupted",
    "operator",
    "off_route",
    "unseeded",
    "foreign_save",
    "refused",
)
TERMS_NOT_ACCEPTED = "terms_not_accepted"  # the site's refusal while the account is on older terms (/welcome)
# The site's ticket refusals that hold for every run of the cell (the website's src/tickets.ts issue, src/tokens.ts),
# each with what to do: a run played without a ticket after one of these can't be submitted (round 2026-12-13: it was
# played anyway, an hour and its money, and rejected at upload). Anything else, an optional ticket plays without.
FINAL = {
    "suite_not_open": "run the same command again once {site}/submit says the suite is open",
    "suite_closed": "a new run of this suite can't be submitted; {site}/submit names the suite that takes runs",
    "suite_not_ticketed": "a run of this suite can't be submitted; {site}/submit names the suites that take runs",
    "banned": "this account can't submit runs",
    TERMS_NOT_ACCEPTED: "accept the current terms on {site}/welcome, then run the same command again",
}
LOGIN_AGAIN = "run `uv run bg3bench login` again, then the same command"  # a 401 on issue: FINAL too, whatever its code
# a 401 to the token a matrix read at its start (from_env): a login since then counts from its next start (review-201 F3)
HELD_LOGIN_AGAIN = (
    "run `uv run bg3bench login` again if you haven't yet, then the same command again: it starts with the new login"
)
SENTENCE_MAX = 300  # the site's sentence as printed: its printable characters, cut to this many
STOP_BEATS = (401, 410)  # revoked, closed or expired: no later beat can land


class Final(str):
    """Why there is no ticket, when the site refused it for every run of the cell (FINAL): no run plays."""


def _sentence(message: object) -> str:
    """The site's error sentence for a person to read: printable characters only, at most SENTENCE_MAX."""
    return "".join(c for c in message if c.isprintable())[:SENTENCE_MAX] if isinstance(message, str) else ""


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """The ticket routes never redirect. A followed POST becomes a GET elsewhere that carries the token and the Access
    secret, and its 200 reads as a delivered end."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


open_url: Open = urlrequest.build_opener(_NoRedirect).open


def base_url(url: str | None) -> str:
    """The site's base URL: https, or http on this machine only (a local copy of the site). ValueError otherwise."""
    if not url:
        raise ValueError(f"no site URL (--site or ${SITE_ENV})")
    u = urlparse(url)
    local = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")
    if not (u.scheme == "https" or local) or not u.hostname or u.path not in ("", "/") or u.query:
        raise ValueError(f"bad site URL {url!r}: https://<host> only")
    return f"{u.scheme}://{u.netloc}"


def access_headers(environ: Mapping[str, str]) -> dict[str, str]:
    """The Access service token for a site behind Cloudflare Access (staging): both variables or neither."""
    cid, secret = environ.get(ACCESS_ID_ENV), environ.get(ACCESS_SECRET_ENV)
    return {"CF-Access-Client-Id": cid, "CF-Access-Client-Secret": secret} if cid and secret else {}


def config_dir(environ: Mapping[str, str]) -> Path:
    return Path(environ.get(CONFIG_ENV) or Path.home() / ".config" / "bg3bench")


def site_url(environ: Mapping[str, str]) -> str | None:
    """The site's URL: $BG3BENCH_SITE, else the one `bg3bench login` saved in the config dir; None: neither."""
    return environ.get(SITE_ENV) or read_token(config_dir(environ) / SITE_FILE)


class OtherSite(ValueError):
    """The saved token is for another site than the one in use: `bg3bench login` saved it with another site, or the
    panel's Settings saved it for its own --site. A run that would take a ticket refuses to start (review-201 F1)."""

    def __init__(self, path: Path, saved: str, base: str):
        super().__init__(f"the token in {path} is for {saved}, not {base}")
        self.fix = f"run `uv run bg3bench login --site {base}`, or drop --site and ${SITE_ENV} to use {saved}"


def saved_login(environ: Mapping[str, str]) -> tuple[str, str | None]:
    """The site this machine takes tickets from and its token, read together, once (review-200 R1: a matrix fixed its
    site at its start and read the token at each run, so a `bg3bench login --site B` sent B's token to the matrix's
    site A). A token goes only to the site it was saved for, the saved site: OtherSite when $BG3BENCH_SITE names
    another one; with no saved site the token goes to the site in use. ValueError: no or a bad site URL. Not covered:
    a read between login's two writes (the token, then the site)."""
    cfg = config_dir(environ)
    saved = read_token(cfg / SITE_FILE)
    base = base_url(environ.get(SITE_ENV) or saved)
    token = read_token(cfg / SITE_TOKEN)
    if token is not None and saved is not None and not same_site(saved, base):
        raise OtherSite(cfg / SITE_TOKEN, saved, base)
    return base, token


def other_site(environ: Mapping[str, str]) -> OtherSite | None:
    """The saved token is for another site than the one in use (OtherSite), None: it isn't, or there is no usable
    site URL or token."""
    try:
        saved_login(environ)
    except OtherSite as e:
        return e
    except ValueError:
        return None
    return None


def same_site(url: str, other: str) -> bool:
    """Whether two site URLs name one site: the scheme, the host in any case, the port (443 and 80 by default)."""

    def key(u: str) -> tuple[str, str | None, int | None]:
        parts = urlparse(base_url(u))
        return parts.scheme, parts.hostname, parts.port or {"https": 443, "http": 80}[parts.scheme]

    try:
        return key(url) == key(other)
    except ValueError:
        return False


def read_token(path: Path) -> str | None:
    """A saved token or site URL; None: no such file, unreadable, empty, or not UTF-8 text (bg3bench login never
    writes one: review-200 F2, the panel and the CLI ended in a traceback)."""
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def literals(dotenv: Path, token: str | None) -> list[str]:
    """Values the scrub replaces verbatim, the same whenever a run's lines are scrubbed: the .env values, the token."""
    return [v for v in read_dotenv(dotenv).values() if v] + ([token] if token else [])


def reason_of(result: matrix.RunResult) -> str | None:
    """A run's reason from REASONS (None: valid). The free text after its first word never leaves the machine."""
    if result.valid:
        return None
    if result.refused:
        return "refused"
    why = result.invalid_reason or ""
    if why.startswith("artifacts failed"):
        return "artifacts_failed"
    if why.startswith("start failed"):
        return "runner_error"
    word = re.match(r"[a-z_]+", why)
    return word.group(0) if word and word.group(0) in REASONS else "error"


def outcome_of(result: matrix.RunResult) -> str:
    return "valid" if result.valid else "not_played" if result.refused else "invalid"


@dataclass(frozen=True)
class Site:
    """The site's ticket routes (standard library). Each call is one try, over in TIMEOUT_S; a site that doesn't answer
    raises."""

    base: str
    urlopen: Open = open_url
    headers: Mapping[str, str] = field(default_factory=dict[str, str])
    prefix: str = "/api/tickets"  # the routes' root (a community arena match: /api/community-arena/tickets)

    def _send(self, req: urlrequest.Request, timeout: float) -> tuple[int, bytes]:
        try:
            with self.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urlerror.HTTPError as e:
            return e.code, e.read()

    def _post(self, token: str, path: str, doc: Mapping[str, Any]) -> tuple[int, Json]:
        req = urlrequest.Request(
            f"{self.base}{path}",
            data=json.dumps(doc).encode(),
            method="POST",
            headers={
                **self.headers,
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        return self._answer(req, TIMEOUT_S)

    def _answer(self, req: urlrequest.Request, timeout: float) -> tuple[int, Json]:
        out: list[tuple[int, bytes] | Exception] = []

        def send() -> None:
            try:
                out.append(self._send(req, timeout))
            except Exception as e:  # noqa: BLE001 - raised below, on the caller's thread
                out.append(e)

        # urlopen's timeout is per socket read: a site that keeps sending would hold the end, and the matrix, for as long
        # as it likes
        thread = threading.Thread(target=send, name="ticket-request", daemon=True)
        thread.start()
        thread.join(timeout)
        if not out:
            raise TimeoutError(f"no whole answer in {timeout} s")
        if isinstance(out[0], Exception):
            raise out[0]
        status, raw = out[0]
        try:
            body: Any = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        return status, cast(Json, body) if isinstance(body, dict) else {}

    def issue(self, token: str, cell: Mapping[str, Any]) -> tuple[int, Json]:
        return self._post(token, self.prefix, cell)

    def beat(self, token: str, ticket_id: str, doc: Mapping[str, Any]) -> int:
        return self._post(token, f"{self.prefix}/{ticket_id}/beat", doc)[0]

    def end(self, token: str, ticket_id: str, doc: Mapping[str, Any]) -> int:
        return self._post(token, f"{self.prefix}/{ticket_id}/end", doc)[0]

    def highest_run(self, token: str, series: str) -> tuple[int, Json]:
        """GET /api/me/runs?series=<series>: 200 {"series", "highest": the highest N of this account's run ids
        <series>-r<N> that still hold their id on the site, null: none}. Over in RUNS_TIMEOUT_S."""
        url = f"{self.base}{RUNS_PATH}?{urlencode({'series': series})}"
        auth = {**self.headers, "Authorization": f"Bearer {token}", "Accept": "application/json"}
        return self._answer(urlrequest.Request(url, method="GET", headers=auth), RUNS_TIMEOUT_S)


class Tail:
    """A run dir's record streams as they grow: complete new lines, scrubbed and fed to one running hash per stream. A
    stream's file may appear at any time, a partial last line waits, and a line the scrub can't read (not JSON) holds
    its stream there, because pack couldn't read it either. `streams`: which file names are record streams."""

    def __init__(
        self, run_dir: Path, nonce: str, values: Sequence[str], streams: Callable[[str], bool] = ticket_hash.is_stream
    ) -> None:
        self.run_dir, self.nonce, self.streams = run_dir, nonce, streams
        self.scrubber = scrub.Scrubber(values)
        self.hashes: dict[str, ticket_hash.RunningHash] = {}
        self.offsets: dict[str, int] = {}

    def read(self) -> tuple[dict[str, int], str]:
        """Read what is new: ({stream: complete lines}, the root over them)."""
        for p in sorted(self.run_dir.iterdir()):
            if self.streams(p.name) and p.is_file():
                self._feed(p)
        entries = [(n, h.lines, h.hexdigest()) for n, h in self.hashes.items()]
        return {n: h.lines for n, h in self.hashes.items()}, ticket_hash.root(entries)

    def _feed(self, path: Path) -> None:
        h = self.hashes.setdefault(path.name, ticket_hash.RunningHash(self.nonce, path.name))
        offset = self.offsets.get(path.name, 0)
        with path.open("rb") as f:
            f.seek(offset)
            data = f.read()
        for line in ticket_hash.complete_lines(data):
            try:
                scrubbed = self.scrubber.line(line.decode())
            except ValueError:
                break
            h.feed(scrubbed.encode())
            offset += len(line) + 1
        self.offsets[path.name] = offset


def _read_json(path: Path) -> Json | None:
    try:
        doc: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast(Json, doc) if isinstance(doc, dict) else None


def _write_json(path: Path, doc: Mapping[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _log(run_dir: Path, now: float, rec: Mapping[str, Any]) -> None:
    """What was sent and the answer, for the panel to show. A failed write is dropped: it never reaches the run."""
    try:
        with (run_dir / BEATS_FILE).open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(now, 3), **rec}) + "\n")
    except OSError:
        pass


def _send_end(site: Site, token: str, run_dir: Path, ticket: Json, doc: Json, now: float) -> bool:
    """Send an end and keep it in ticket.json with whether it was delivered."""
    try:
        status = site.end(token, ticket["id"], doc)
    except Exception as e:  # noqa: BLE001 - nothing in the ticket path reaches the run
        status = None
        _log(run_dir, now, {"seq": doc["seq"], "kind": "end", "error": type(e).__name__})
    else:
        _log(run_dir, now, {"seq": doc["seq"], "kind": "end", "status": status})
    delivered = status == 200
    try:
        _write_json(run_dir / TICKET_FILE, {**ticket, "end": {**doc, "delivered": delivered}})
    except OSError as e:
        _log(run_dir, now, {"kind": "ticket.json", "error": type(e).__name__})
    return delivered


class Beats:
    """One run's ticket while it plays. `tick` sends one beat and `finish` the end; neither raises."""

    def __init__(
        self,
        run_dir: Path,
        ticket: Json,
        site: Site,
        token: str,
        values: Sequence[str],
        now: Callable[[], float],
        streams: Callable[[str], bool] = ticket_hash.is_stream,
    ) -> None:
        self.run_dir, self.site, self.token, self.now = run_dir, site, token, now
        self.ticket: Json = ticket
        self.tail = Tail(run_dir, ticket["nonce"], values, streams)
        self.seq = 0
        self.stopped = False
        self.lock = threading.Lock()  # one beat at a time; held while one is out, for the end to see

    def tick(self) -> None:
        with self.lock:
            if self.stopped:
                return
            seq = self.seq
            try:
                lines, root = self.tail.read()
                if not any(lines.values()):  # still launching: a ticket with a beat can no longer end not_played
                    return
                self.seq = seq + 1
                status = self.site.beat(self.token, self.ticket["id"], {"seq": seq, "lines": lines, "root": root})
            except Exception as e:  # noqa: BLE001 - the next beat covers this one; the run plays on
                _log(self.run_dir, self.now(), {"seq": seq, "error": type(e).__name__})
                return
            _log(self.run_dir, self.now(), {"seq": seq, "lines": lines, "root": root, "status": status})
            if status in STOP_BEATS and not self.stopped:  # stopped: the end came first, and ticket.json keeps it
                self.stopped = True
                self._note_stopped(status)

    def _note_stopped(self, status: int) -> None:
        self.ticket = {**self.ticket, "beats_stopped": status}  # the panel says this run can't be submitted
        try:
            _write_json(self.run_dir / TICKET_FILE, self.ticket)
        except OSError as e:
            _log(self.run_dir, self.now(), {"kind": "ticket.json", "error": type(e).__name__})

    def finish(self, outcome: str, reason: str | None) -> None:
        """After halt, which has waited JOIN_S: a beat that still holds the lock isn't coming back, and the end goes."""
        locked = self.lock.acquire(blocking=False)
        try:
            self.stopped = True
            try:
                lines, root = self.tail.read()
            except Exception as e:  # noqa: BLE001 - a run dir gone: deliver_end tries from the files, if any come back
                _log(self.run_dir, self.now(), {"kind": "end", "error": type(e).__name__})
                return
            doc: Json = {"seq": self.seq, "lines": lines, "root": root, "outcome": outcome, "reason": reason}
            _send_end(self.site, self.token, self.run_dir, self.ticket, doc, self.now())
        finally:
            if locked:
                self.lock.release()


def thread_beats(tick: Callable[[], None], every: float) -> Callable[[], None]:
    """Call tick every `every` seconds on a daemon thread; returns what stops it. A thread that dies leaves a long gap."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(every):
            tick()

    thread = threading.Thread(target=loop, name="ticket-beats", daemon=True)
    thread.start()

    def halt() -> None:
        stop.set()
        thread.join(JOIN_S)

    return halt


def _last_seq(run_dir: Path) -> int:
    try:
        rows = (run_dir / BEATS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return -1
    seqs: list[int] = []
    for row in rows:
        try:
            seq = json.loads(row).get("seq")
        except (ValueError, AttributeError):
            continue
        if isinstance(seq, int):
            seqs.append(seq)
    return max(seqs, default=-1)


def deliver_end(
    run_dir: Path,
    site: Site,
    token: str | None,
    values: Sequence[str],
    now: Callable[[], float] = time.time,
    *,
    close: bool = False,
    streams: Callable[[str], bool] = ticket_hash.is_stream,
) -> bool | None:
    """Try again to tell the site how a run ended, from its ticket.json: the end kept there. With `close` (a matrix
    restart, whose queue shows that the attempt never ended) a run with no end kept sends an `interrupted` one over the
    lines the files hold. True when the site has the end, False when it hasn't, None when the run has no ticket.
    Never raises."""
    ticket = _read_json(run_dir / TICKET_FILE)
    if ticket is None:
        return None
    kept = ticket.get("end")
    if isinstance(kept, dict) and cast(Json, kept).get("delivered"):
        return True
    if not token:
        return False
    if isinstance(kept, dict):
        doc = {k: v for k, v in cast(Json, kept).items() if k != "delivered"}
    elif not close:
        return False
    else:
        try:
            lines, root = Tail(run_dir, ticket["nonce"], values, streams).read()
        except Exception as e:  # noqa: BLE001 - the files can't be read: the ticket stays "no result"
            _log(run_dir, now(), {"kind": "end", "error": type(e).__name__})
            return False
        # + 2: a crash can lose the log line of a beat that did land, and the site keeps beats in arrival order anyway
        doc = {
            "seq": _last_seq(run_dir) + 2,
            "lines": lines,
            "root": root,
            "outcome": "invalid",
            "reason": "interrupted",
        }
    return _send_end(site, token, run_dir, ticket, doc, now())


class Inner(Protocol):
    """What Ticketed wraps: a run_one that names the directory its next run plays in."""

    def __call__(self, job: dict[str, Any]) -> matrix.RunResult: ...

    def run_dir(self, job: dict[str, Any]) -> Path: ...


class Ticketed:
    """run_one with a ticket per attempt. Keeps run_dir, which the matrix's loop reads for its start record. `streams`:
    the record streams its beats cover (a subclass's, bg3bench.arena_play's for an arena match)."""

    streams: Callable[[str], bool] = staticmethod(ticket_hash.is_stream)
    reason: Callable[[matrix.RunResult], str | None] = staticmethod(reason_of)  # the end's reason
    holder, held_step = "this matrix", HELD_LOGIN_AGAIN  # a 401 to a held token: what read it, and what to do

    def __init__(
        self,
        run_one: Inner,
        site: Site,
        *,
        token: Callable[[], str | None],
        values: Callable[[str | None], Sequence[str]],
        suite_tag: str | None = None,
        now: Callable[[], float] = time.time,
        start_beats: Callable[[Callable[[], None], float], Callable[[], None]] = thread_beats,
        optional: bool = False,
        warn: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr, flush=True),
        held: bool = False,
    ) -> None:
        self.run_one, self.site, self.token, self.values = run_one, site, token, values
        self.held = held  # the token was read once, at the matrix's start (from_env)
        self.suite = suite_tag or suite.suite_version()
        self.now, self.start_beats = now, start_beats
        self.optional, self.warn = optional, warn
        self._reserved: Json | str | None = None  # the attempt's ticket reserve asked, or why there is none

    def run_dir(self, job: dict[str, Any]) -> Path:
        return self.run_one.run_dir(job)

    def _refused(self, why: str, job: dict[str, Any]) -> matrix.RunResult:
        if self.optional and not isinstance(why, Final):
            self.warn(f"{job.get('id', 'run')}: no ticket ({why}): it plays without a ticket and the site reviews it")
            return self.run_one(job)
        return matrix.RunResult(None, False, False, 0.0, f"ticket refused: {why}", True, refused=True)

    def cell(self, job: Mapping[str, Any]) -> Json:
        """What the ticket is asked for: the run's cell."""
        return {
            "suite": self.suite,
            "scenario": job["scenario"],
            "model_slug": job["model"],
            "client": job["client"],
            "condition": job["condition"],
        }

    def accept(self, body: Json, cell: Json) -> Json | str:
        """The ticket to keep from the site's 201 answer, or why it isn't one. `run`: the run number it reserved."""
        fields = ("issued_at", "expires_at", "beat_s")
        run = body.get("run")
        if (
            not UUID.fullmatch(str(body.get("id")))
            or not HEX64.fullmatch(str(body.get("nonce")))
            or not all(type(body.get(k)) is int for k in fields)
            or body["beat_s"] < 1
            or (run is not None and not (type(run) is int and 1 <= run <= RUNS_MAX))
        ):
            return "the site's answer isn't a ticket"
        kept = {k: body[k] for k in ("id", "nonce", *fields)} | {"site": self.site.base, "cell": cell}
        return kept if run is None else kept | {"run": run}

    def reserve(self, job: Mapping[str, Any], series: str, first: int) -> int | None:
        """SessionRun's reserve (pin-16): the attempt's ticket, asked as its run is numbered with the series and the
        first number free in this checkout, so the site reserves the run's number and answers it. Kept for __call__,
        which then asks no other. The number, or None: no token, no ticket, or a site that reserves none (bench-v0.13's
        sites), and the run numbers as before."""
        token = self.token()
        if not token:
            return None
        self._reserved = ticket = self._issue(job, token, {"series": series, "min_run": first})
        run = ticket.get("run") if isinstance(ticket, dict) else None
        return run if isinstance(run, int) and run >= first else None

    def _issue(self, job: Mapping[str, Any], token: str, ask: Json | None = None) -> Json | str:
        """A usable ticket from the site, or why there is none. `ask`: the run number's series and first free one."""
        cell = self.cell(job)
        try:
            status, body = self.site.issue(token, cell | (ask or {}))
        except Exception as e:  # noqa: BLE001 - offline or the site down: resume when fixed
            return f"the site didn't answer: {type(e).__name__}"
        if status != 201:
            err: Any = body.get("error")
            code = cast(Json, err).get("code") if isinstance(err, dict) else None
            said = _sentence(cast(Json, err).get("message") if isinstance(err, dict) else None)
            what = f"HTTP {status}{f' ({code})' if code else ''}{f': {said}' if said else ''}"
            if status == 401:  # the saved token is bad, revoked, expired or another site's: a person logs in again
                if self.held:
                    return Final(f"the site no longer accepts the token {self.holder} started with ({what}); nothing "
                                 f"played: {self.held_step}")  # fmt: skip
                return Final(f"the site doesn't know the saved token ({what}); nothing played: {LOGIN_AGAIN}")
            why = f"the site answered {what}"
            step = FINAL.get(code) if isinstance(code, str) else None
            return Final(f"{why}; nothing played: {step.format(site=self.site.base)}") if step else why
        return self.accept(body, cell)

    def _not_played(self, ticket: Json, token: str, why: str, job: dict[str, Any]) -> matrix.RunResult:
        """The ticket exists and nothing will play under it: it ends not_played and counts as no attempt."""
        doc: Json = {"seq": 0, "lines": {}, "root": ticket_hash.root([]), "outcome": "not_played", "reason": "refused"}
        try:
            self.site.end(token, ticket["id"], doc)
        except Exception:  # noqa: BLE001, S110 - the run is refused either way; the open ticket shows as "no result"
            pass
        return self._refused(why, job)

    def __call__(self, job: dict[str, Any]) -> matrix.RunResult:
        run_dir = self.run_dir(job)  # a SessionRun numbering the run asks reserve: the ticket is then already here
        reserved, self._reserved = self._reserved, None
        # a reused dir (an attempt killed before facts.jsonl) holds that attempt's ticket and beat log; a matrix restart
        # sent its late end before this (close_interrupted), and this attempt mustn't carry them on
        for name in (TICKET_FILE, BEATS_FILE) if run_dir.is_dir() else ():
            (run_dir / name).unlink(missing_ok=True)
        token = self.token()
        if not token:
            return self._refused("no site token: run `uv run bg3bench login` or save one in the panel's Settings", job)
        ticket = reserved if reserved is not None else self._issue(job, token)
        if isinstance(ticket, str):
            return self._refused(ticket, job)
        off = ticket["issued_at"] - self.now()
        if abs(off) > MAX_CLOCK_S:
            return self._not_played(ticket, token, f"this machine's clock is {abs(off):.0f} s off the site's", job)
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            _write_json(run_dir / TICKET_FILE, ticket)
            values = self.values(token)
        except OSError as e:
            return self._not_played(ticket, token, f"can't write {TICKET_FILE}: {type(e).__name__}", job)
        beats = Beats(run_dir, ticket, self.site, token, values, self.now, self.streams)
        halt = self.start_beats(beats.tick, ticket["beat_s"])
        try:
            result = self.run_one(job)
        except Exception:
            halt()
            beats.finish("invalid", "error")
            raise
        except BaseException:  # a second signal: no result is recorded, a matrix restart sends `interrupted`
            halt()
            raise
        halt()
        beats.finish(outcome_of(result), self.reason(result))
        return result

    def close_interrupted(self, jobs: Mapping[str, Mapping[str, Any]]) -> None:
        """A matrix restart: each attempt its queue shows as started and never ended sends its late end."""
        for st in jobs.values():
            run_dir = st["attempts"][-1]["run_dir"] if st["status"] == "interrupted" else None
            if run_dir:
                token = self.token()
                deliver_end(
                    Path(run_dir), self.site, token, self.values(token), self.now, close=True, streams=self.streams
                )


def view(run_dir: Path) -> Json | None:
    """A run's ticket as the panel shows it (no nonce), or None: {"id", "issued_at", "expires_at", "beats_sent",
    "beats_landed", "beats_stopped", "end": {"outcome", "reason", "delivered"} or None}."""
    ticket = _read_json(run_dir / TICKET_FILE)
    if ticket is None:
        return None
    sent = landed = 0
    try:
        rows = (run_dir / BEATS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        rows = []
    for row in rows:
        try:
            rec: Any = json.loads(row)
        except ValueError:
            continue
        if isinstance(rec, dict) and "kind" not in rec:
            sent += 1
            landed += cast(Json, rec).get("status") == 204
    end: Any = ticket.get("end")
    return {
        "id": ticket.get("id"),
        "issued_at": ticket.get("issued_at"),
        "expires_at": ticket.get("expires_at"),
        "beats_sent": sent,
        "beats_landed": landed,
        "beats_stopped": ticket.get("beats_stopped"),
        "end": {k: cast(Json, end).get(k) for k in ("outcome", "reason", "delivered")}
        if isinstance(end, dict)
        else None,
    }


def http_site(base: str, environ: Mapping[str, str], urlopen: Open | None = None) -> Site:
    return Site(base, urlopen or open_url, access_headers(environ))


def run_numbers(
    environ: Mapping[str, str], urlopen: Open | None = None, say: Callable[[str], None] = print
) -> Callable[[str], int | None] | None:
    """SessionRun's site_highest: the account's highest run number of a series on the site (Site.highest_run, QA
    Q8-03: a new clone or a wiped runtime/ numbered a series from r001 again, and the site refused the run as one the
    account had sent already, D01). Only the series is sent; the answer is this account's. None: this machine isn't
    logged in (no site URL or no token), so nothing is asked. Any problem (no whole answer in RUNS_TIMEOUT_S, a status
    other than 200, a body that isn't this series' {"series", "highest": an int, not a bool, 0..RUNS_MAX, or null},
    a series the site's pattern refuses) answers None after one line:
    the run numbers from this machine's runs, as before. One try, no retry. Not covered: two installs playing the same
    series at once, or a run sent but not validated yet (it holds no id on the site until then): D01 still refuses
    the second run, and its next: line says what to do."""
    try:
        base, token = saved_login(environ)
    except ValueError:
        return None
    if token is None:
        return None
    site = http_site(base, environ, urlopen)
    return lambda series: site_highest(site, token, series, say, "numbering from this machine's runs")


def site_highest(site: Site, token: str, series: str, say: Callable[[str], None], then: str) -> int | None:
    """The account's highest run number of `series` on the site (Site.highest_run), checked as run_numbers says; any
    problem answers None after one line ending with `then`, what the caller does without it."""
    try:
        status, body = site.highest_run(token, series)
    except Exception as e:  # noqa: BLE001 - neither a run's start nor a submit fails on this
        why = type(e).__name__
    else:
        h = body.get("highest")
        ok = (h is None and "highest" in body) or (type(h) is int and 0 <= h <= RUNS_MAX)
        if status == 200 and body.get("series") == series and ok:
            return h
        why = f"HTTP {status}" if status != 200 else "a bad answer"
    say(f"run numbers: the site's highest run of {series} is unknown ({why}): {then}")
    return None


def from_env(
    run_one: Inner,
    repo: Path,
    environ: Mapping[str, str],
    urlopen: Open | None = None,
    now: Callable[[], float] = time.time,
    *,
    optional: bool = False,
) -> Ticketed:
    """Ticketed against the site this machine was told about with its token, both read at the matrix's start
    (saved_login). ValueError for a missing or bad URL, OtherSite for a token saved for another site."""
    base, token = saved_login(environ)
    return Ticketed(
        run_one,
        http_site(base, environ, urlopen),
        token=lambda: token,
        held=True,
        values=lambda t: literals(repo / ".env", t),
        now=now,
        optional=optional,
    )
