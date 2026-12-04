"""An in-process stand-in for the website's ticket and submission routes, for the community E2E tests (tests only).

It speaks HTTP on 127.0.0.1 (a real socket, so bg3bench's own client code is what talks to it) and mirrors the
Worker's rules that the bench side can meet: src/tickets.ts (issue, beat, end: a ticketed suite, the cell's fields,
one open ticket per user kept, beats at most every BEAT_MIN_SPACING_S, seq rising, an end that wins once, the stored
time is the site's clock) and src/submissions.ts (POST /api/submissions: application/gzip, Content-Length, the archive
sha256 in X-Archive-Sha256 checked against the body, the size cap, the same archive twice -> 409; GET
/api/submissions/<id>). GET /api/internal/tickets/<id> answers the document the validator job checks a bundle against
(src/internal.ts `ticket`), without the job's signature and lease.

The clock is `site.clock` (a FakeClock the replay shares, or the real one): every stored time comes from it, as the
Worker's come from its own `Date.now()`.

What it does not model (the website E2E covers them): sign-in, terms, account age, bans, rate limits, the validator
queue and verdicts, T02 (a ticket's owner and its reuse by another submission), the board.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

Json = dict[str, Any]

TICKET_TTL_S = 6 * 3600
BEAT_S = 60
BEAT_MIN_SPACING_S = 50
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024 + 256 * 1024
FIELDS = ("suite", "scenario", "model_slug", "client", "condition")
FIELD_RE = re.compile(r"[A-Za-z0-9_./:~+@-]{1,200}")
STREAM_RE = re.compile(r"(?:facts\.jsonl|rolls\.jsonl|S\d{3,}(?:-[rc]\d+)?\.events\.jsonl)")
ROOT_RE = re.compile(r"[0-9a-f]{64}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
OUTCOMES = ("valid", "invalid", "not_played")


class FakeClock:
    """Seconds since the epoch that move only when told: `sleep` advances them."""

    def __init__(self, t: float) -> None:
        self.t = float(t)

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class RealClock:
    def now(self) -> float:
        return time.time()

    def sleep(self, s: float) -> None:
        time.sleep(s)


@dataclass
class Ticket:
    id: str
    user: str
    cell: dict[str, str]
    nonce: str
    issued_at: int
    expires_at: int
    status: str = "open"
    outcome: str | None = None
    ended_at: int | None = None
    last_seq: int = -1
    last_at: int | None = None
    beats: list[Json] = field(default_factory=list[Json])

    def doc(self) -> Json:
        """What GET /api/internal/tickets/<id> answers (src/internal.ts's json_object)."""
        return {
            "id": self.id,
            "nonce": self.nonce,
            **self.cell,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "ended_at": self.ended_at,
            "status": self.status,
            "outcome": self.outcome,
            "beats": [dict(b) for b in self.beats],
        }


@dataclass
class Submission:
    id: str
    user: str
    archive: bytes
    sha256: str
    status: str = "queued"


class _Error(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


class FakeSite:
    """The state and the routes. `tokens` maps a bearer token to its user."""

    def __init__(self, clock: FakeClock | RealClock, ticket_suites: tuple[str, ...] = ("bench-v0.11",)) -> None:
        self.clock = clock
        self.ticket_suites = set(ticket_suites)
        self.tokens: dict[str, str] = {}
        self.tickets: dict[str, Ticket] = {}
        self.submissions: dict[str, Submission] = {}
        self.requests: list[tuple[str, str, int]] = []  # (method, path, status), for the tests to read
        self.lock = threading.Lock()

    def add_user(self, user: str) -> str:
        token = "bgb_" + secrets.token_hex(20)  # the site's shape (src/tokens.ts TOKEN_RE)
        self.tokens[token] = user
        return token

    def ticket_doc(self, ticket_id: str) -> Json:
        return self.tickets[ticket_id].doc()

    # ------------------------------------------------------------------------------------------------ routes

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> tuple[int, Json | None]:
        with self.lock:
            try:
                return self._route(method, path, headers, body)
            except _Error as e:
                return e.status, {"error": {"code": e.code, "message": str(e)}}

    def _user(self, headers: Any) -> str:
        auth = headers.get("Authorization") or ""
        user = self.tokens.get(auth.removeprefix("Bearer ")) if auth.startswith("Bearer ") else None
        if user is None:
            raise _Error(401, "unauthorized", "a valid token is required")
        return user

    def _route(self, method: str, path: str, headers: Any, body: bytes) -> tuple[int, Json | None]:
        path = path.split("?", 1)[0]
        if method == "POST" and path == "/api/tickets":
            return self._issue(self._user(headers), _json(body))
        if method == "POST" and (m := re.fullmatch(r"/api/tickets/([^/]+)/(beat|end)", path)):
            user, doc = self._user(headers), _json(body)
            return self._beat(user, m[1], doc) if m[2] == "beat" else self._end(user, m[1], doc)
        if method == "POST" and path == "/api/submissions":
            return self._submit(self._user(headers), headers, body)
        if method == "GET" and (m := re.fullmatch(r"/api/submissions/([^/]+)", path)):
            user = self._user(headers)  # the site authenticates first (submissions.ts status: requireTokenOrSession)
            sub = self.submissions.get(m[1])
            if sub is None or sub.user != user:
                raise _Error(404, "not_found", "no such submission")
            return 200, {"id": sub.id, "status": sub.status, "status_reason": None, "flags": [], "checks": []}
        if method == "GET" and (m := re.fullmatch(r"/api/internal/tickets/([^/]+)", path)):
            if m[1] not in self.tickets:
                raise _Error(404, "no_such_ticket", "no such ticket")
            return 200, self.ticket_doc(m[1])
        raise _Error(404, "not_found", "no such endpoint")

    def _issue(self, user: str, body: Json) -> tuple[int, Json]:
        cell: dict[str, str] = {}
        for f in FIELDS:
            v = body.get(f)
            if not isinstance(v, str) or not FIELD_RE.fullmatch(v):
                raise _Error(400, "bad_request", f"bad {f}")
            cell[f] = v
        if cell["suite"] not in self.ticket_suites:
            raise _Error(422, "suite_not_ticketed", "this suite doesn't use tickets")
        now = int(self.clock.now())
        mine = sorted(
            (x for x in self.tickets.values() if x.user == user and x.status == "open"), key=lambda x: x.issued_at
        )
        for old in mine[:-1]:  # a new ticket closes all but the newest open one: at most two (two machines)
            old.status = "superseded"
        t = Ticket(str(uuid.uuid4()), user, cell, secrets.token_hex(32), now, now + TICKET_TTL_S)
        self.tickets[t.id] = t
        return 201, {
            "id": t.id,
            "nonce": t.nonce,
            "issued_at": t.issued_at,
            "expires_at": t.expires_at,
            "beat_s": BEAT_S,
        }

    def _commit(self, body: Json) -> tuple[int, dict[str, int], str]:
        seq, root = body.get("seq"), body.get("root")
        lines: Any = body.get("lines")
        if type(seq) is not int or seq < 0:
            raise _Error(400, "bad_request", "seq must be a non-negative integer")
        if not isinstance(lines, dict) or not all(
            STREAM_RE.fullmatch(str(n)) and type(c) is int and c >= 0 for n, c in cast(Json, lines).items()
        ):
            raise _Error(400, "bad_request", "lines must be an object of file name to line count")
        if not isinstance(root, str) or not ROOT_RE.fullmatch(root):
            raise _Error(400, "bad_request", "root must be 64 hex")
        return seq, cast(dict[str, int], lines), root

    def _owned(self, user: str, ticket_id: str) -> Ticket:
        t = self.tickets.get(ticket_id)
        if t is None or t.user != user:
            raise _Error(404, "not_found", "no such ticket")
        return t

    def _beat(self, user: str, ticket_id: str, body: Json) -> tuple[int, None]:
        seq, lines, root = self._commit(body)
        t = self._owned(user, ticket_id)
        now = int(self.clock.now())
        if t.status != "open" or t.expires_at <= now:
            raise _Error(410, "ticket_closed", "this ticket is closed")
        if seq <= t.last_seq:
            return 204, None
        if t.last_at is not None and now - t.last_at < BEAT_MIN_SPACING_S:
            raise _Error(429, "too_soon", "the next beat is due later")
        t.beats.append({"s": seq, "a": now, "l": lines, "r": root})
        t.last_seq, t.last_at = seq, now
        return 204, None

    def _end(self, user: str, ticket_id: str, body: Json) -> tuple[int, Json]:
        seq, lines, root = self._commit(body)
        outcome = body.get("outcome")
        if outcome not in OUTCOMES:
            raise _Error(400, "bad_request", "outcome must be valid, invalid or not_played")
        t = self._owned(user, ticket_id)
        if t.status == "ended":
            return 200, {"status": "ended"}
        if outcome == "not_played" and t.last_at is not None:
            raise _Error(409, "ticket_played", "this ticket holds a beat, so its run was played")
        now = int(self.clock.now())
        t.status, t.outcome, t.ended_at = "ended", outcome, now
        t.beats.append({"s": seq, "a": now, "l": lines, "r": root, "e": 1})
        t.last_seq = max(t.last_seq, seq)
        return 200, {"status": "ended"}

    def _submit(self, user: str, headers: Any, body: bytes) -> tuple[int, Json]:
        if not re.match(r"application/gzip\s*(;|$)", headers.get("Content-Type") or "", re.IGNORECASE):
            raise _Error(400, "bad_request", "send the bundle archive (bundle.tar.gz) as application/gzip")
        if len(body) > MAX_ARCHIVE_BYTES:
            raise _Error(413, "too_large", f"the archive is over {MAX_ARCHIVE_BYTES} bytes")
        sha = headers.get("X-Archive-Sha256") or ""
        if not SHA256_RE.fullmatch(sha):
            raise _Error(400, "bad_request", "send the archive's sha256 (64 lowercase hex) in X-Archive-Sha256")
        if hashlib.sha256(body).hexdigest() != sha:  # R2's check of the stored bytes
            raise _Error(400, "checksum_mismatch", "the archive's sha256 isn't X-Archive-Sha256")
        if any(s.sha256 == sha for s in self.submissions.values()):
            raise _Error(409, "duplicate", "this bundle was submitted already")
        sub = Submission(str(uuid.uuid4()), user, body, sha)
        self.submissions[sub.id] = sub
        return 202, {"id": sub.id, "status": "queued", "archive_sha256": sha, "flags": []}


def _json(body: bytes) -> Json:
    try:
        doc: Any = json.loads(body or b"{}")
    except ValueError:
        raise _Error(400, "bad_request", "the body isn't JSON") from None
    if not isinstance(doc, dict):
        raise _Error(400, "bad_request", "the body isn't a JSON object")
    return cast(Json, doc)


def _handler(site: FakeSite) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            status, doc = site.handle(self.command, self.path, self.headers, body)
            site.requests.append((self.command, self.path.split("?", 1)[0], status))
            raw = json.dumps(doc).encode() if doc is not None else b""
            self.send_response(status)
            if raw:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = _serve

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return Handler


@contextmanager
def serving(site: FakeSite) -> Generator[str]:
    """Serve `site` on a free 127.0.0.1 port while the block runs; yields its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(site))
    thread = threading.Thread(target=server.serve_forever, name="fake-site", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
