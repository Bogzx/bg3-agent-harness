"""RPC access to the BG3AI mod running inside the game.

Every call evaluates `return Mods.BG3AI.BG3AI.rpc([==[<json>]==])` in the server or client Lua
context through the LuaDebug channel (see docs/PROTOCOL.md) and decodes the JSON reply.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import busywait, jobpush, rpc_record, sideview
from .luadebug import BG3LE_PROTOCOL_VERSION, BG3SE_PROTOCOL_VERSION, LuaDebugClient, LuaDebugError

RPC_EXPR = "return Mods.BG3AI.BG3AI.rpc([{eq}[{payload}]{eq}])"


class GameError(Exception):
    """The game refused or failed an operation; the message is fit to show the agent."""


# Lua errors that only mean the mod (or the server context) isn't loaded yet: during a load or right after boot.
_BOOTING = re.compile(r"index a nil value \((?:field|global) '(?:BG3AI|Mods)'\)|runs once a save is loaded")


class NotReady(GameError):
    """The game (or the requested Lua context) isn't available right now."""


class EngineLoading(NotReady):
    """bg3se refused the eval with EVAL_ENGINE_NOT_READY: the game is loading (a new game, a save). A started job's
    poll waits it out until the job's own deadline."""


def _long_bracket(payload: str, fn: str | None = None) -> str:
    """The eval expression for one rpc payload, or with fn just `fn([=[payload]=])` (for multi())."""
    eq = "="
    while f"]{eq}]" in payload:
        eq += "="
    if fn:
        return f"{fn}([{eq}[{payload}]{eq}])"
    return RPC_EXPR.format(eq=eq, payload=payload)


@dataclass
class JobResult:
    status: str  # done | failed | interrupted | timeout | still_running
    result: Any = None
    error: str | None = None
    events: list[dict] = field(default_factory=list)
    elapsed_ms: int = 0


# A23 (S086 05:17:45 hang; S072/S077/S078 crashes, impl-setup S17/S21): a rest/travel transition the game runs after
# our click on its Yes/No box. Any client-context eval during it puts our Lua on the client Tick while the game's UI
# thread tears the box down (every UI read waited out bg3le's 50 ms frame-lock timeout: 954 of them, then the story
# thread stopped answering). While held, every client-context eval of this process (tools, the skipper, metrics,
# delta reads) is refused at once with NotReady; server evals go on. hold_client() at the click, release_client()
# once the server says the transition is over; the hold expires by itself (a crash in between can't wedge it).
CLIENT_HOLD: dict[str, Any] = {"until": 0.0, "why": ""}


def hold_client(seconds: float, why: str) -> None:
    CLIENT_HOLD["until"], CLIENT_HOLD["why"] = time.monotonic() + seconds, why


def release_client() -> None:
    CLIENT_HOLD["until"] = 0.0


def client_held() -> str:
    """Why client evals are held right now, or ''."""
    return CLIENT_HOLD["why"] if time.monotonic() < CLIENT_HOLD["until"] else ""


POOL_MAX = 4  # the default pool; the server passes settings.rpc_conns ($BG3AI_RPC_CONNS)
# bg3se (protocol 5) serves one debugger client at a time (DebugInterface.cpp SocketInterface::Run: accept, then that
# client's message loop until it leaves) and prints no job marks to a second listener: one connection, polling.
BG3SE_POOL = 1
# ... and other processes (the runner's checks, its movie skipper) need that client slot too. A bg3se connection is
# kept while evals come back to back (a tool's burst: milliseconds apart; a kept connection costs 0.07 ms per eval,
# a new one 33 ms, one game tick: live 2026-12-03) and closed once idle for BG3SE_IDLE_S (tool calls are seconds
# apart), or when released after BG3SE_HOLD_S open: readers polling faster than the idle time (the movie skipper,
# 150 ms) or a job's 0.1 s polls would hold it forever. A client waiting in bg3se's backlog then gets the slot
# within about BG3SE_HOLD_S, for at most one reconnect tick per second of steady use.
BG3SE_IDLE_S = 0.3
BG3SE_HOLD_S = 1.0
RECORD = rpc_record.from_env()  # BG3AI_RPC_RECORD=<file>: every eval and its answer as a fixture line
# After a refused connect the pool stays at the connections that worked for this long, then tries to grow again
# (a load or the game's boot refuses connections for a while; bg3se takes one for good and refuses again).
POOL_RETRY_S = 30.0
# bg3se's Noesis rule: UI objects are read inside an Ext.UI.Defer callback (REVIEW-mod S2: the bridge's synchronous
# client ops walked the UI from the debugger eval, the crash class bg3se warns about, and a press there reported
# success before it ran, S3). On bg3se a client-context BG3AI op is sent as `rpc_defer(function() <the op's eval>
# end)`: the mod runs it at the UI's next update and the bridge polls `rpc_take(<ticket>, true)` every DEFER_POLL_S
# (an eval on a kept bg3se connection answers in 0.07 ms, so the wait is the UI's next update, not the polls).
DEFER_POLL_S = 0.004
_MOD_RPC = ("return Mods.BG3AI.BG3AI.rpc(", "local R=Mods.BG3AI.BG3AI.rpc ")


_SHARED: dict[int, "Game"] = {}
_SHARED_LOCK = threading.Lock()


def shared(port: int = 9998) -> "Game":
    """This process's one Game for `port` outside the MCP server: the runner's movie skipper (skipper.start_background)
    and, once a handshake saw bg3se, the harness's lua_eval. On bg3se it keeps no connection between evals (idle and
    hold time 0): the runner's skipper polls every 150 ms for the runner's whole life, under the bridge's idle time, so
    a kept connection would hold bg3se's one slot to the hold cap and every agent tool call would wait ~1 s for it.
    Closing costs the skipper one connect per poll (~33 ms on the game's side); bg3le keeps its pool."""
    with _SHARED_LOCK:
        if port not in _SHARED:
            g = _SHARED[port] = Game(port=port)
            g.idle_s = g.hold_s = 0.0
        return _SHARED[port]


class Game:
    """RPCs over a small pool of LuaDebug connections.

    bg3le serves each connection on its own thread, one eval at a time, but runs every queued eval of
    every connection in the same game tick (debug_server.cpp pump_where). One shared connection behind a
    lock made each read wait for whatever another thread had in flight (a queue worker's job.poll, a
    wait_for poll), so S009's reads took ~155 ms with a queue running vs ~60 ms without. Each eval now
    takes an idle connection (opening one up to pool_max), so concurrent RPCs run in the same tick.
    pool_max=1 (BG3AI_RPC_CONNS=1) brings back the single serialised connection.
    job_push: wait on the mod's job-finished prints (jobpush.py; BG3AI_JOB_PUSH=0 polls instead).
    Either one None (the default): set by the first handshake. bg3le (protocol 4) gets POOL_MAX connections and
    push; bg3se (protocol 5) gets BG3SE_POOL and polling. Until that handshake: POOL_MAX and push.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 9998, pool_max: int | None = None,
                 job_push: bool | None = None, side: str | None = None):
        self.host = host
        # The team this server plays in a two-team match (settings.side, $BG3AI_SIDE): sent with every op (envelope).
        self.side = side
        self._team: set[str] | None = None  # its characters' names, read once per match (_team_names)
        self.port = port
        self.pool_max = self.pool_cap = pool_max or POOL_MAX
        self._by_protocol = {"pool": pool_max is None, "push": job_push is None}  # still to be set by a handshake
        # The server's protocol once a handshake saw it. bg3se (5) serves one client at a time, and a second Game
        # (another process, or a reader with its own Game) gets no handshake while any connection stays open: so on
        # bg3se a connection is closed when idle or held too long (BG3SE_IDLE_S / BG3SE_HOLD_S, _reap_idle).
        self.protocol: int | None = None
        self.idle_s, self.hold_s = BG3SE_IDLE_S, BG3SE_HOLD_S
        self.connect_timeout = 3.0  # a connect's wait for the handshake (bg3se: while another client has the slot)
        self._born: dict[int, float] = {}  # id(client) -> when it connected (bg3se's hold cap)
        self._last_use = 0.0  # when an eval last released a bg3se connection (monotonic)
        self._reap_wake = threading.Event()
        self._reaper: threading.Thread | None = None
        self._shrunk_at: float | None = None  # when a refused connect lowered pool_max below pool_cap
        self.now = time.monotonic  # the pool's clock (tests pass a fake one)
        self._idle: list[LuaDebugClient] = []
        self._open_n = 0
        # close() starts a new generation: a connection opened before it (in flight at the close) is closed when
        # released, also after a later RPC reopened the pool. id(client) -> its generation.
        self._gen = 0
        self._gen_of: dict[int, int] = {}
        self._cond = threading.Condition()
        # Last event seq consumed per context, so every tool can report "what happened since".
        self.event_seq = {"server": 0, "client": 0}
        # Taken from the ring's latest seq before this process's first game call (sync_events).
        self._ev_synced = self._ev_syncing = False
        self._ev_sync_lock = threading.RLock()
        # Events already consumed by read() (events.since folded into a read's own eval), handed out by
        # the next drain_events() of that context before it asks the game for more.
        self._ev_locks = {"server": threading.RLock(), "client": threading.RLock()}  # per context
        self._stash: dict[str, list[dict]] = {"server": [], "client": []}
        # The stash has its own lock: a background drain holds _ev_locks for a whole tick, and a fresh
        # drain_events() must hand out the stash without waiting for it.
        self._stash_lock = threading.Lock()
        self._bg_drain: dict[str, threading.Thread | None] = {"server": None, "client": None}
        # .fresh: contexts whose events this tool's read() drained (or is draining in the background).
        # Shared with parallel()'s helper threads, so _events_text's per-context drains see it too.
        self._tl = threading.local()
        # Optional metrics.Recorder: gets every RPC's and job's wall-clock interval (set by the MCP server).
        self.metrics = None
        self.job_push = True if job_push is None else job_push

    # ---- connection pool ----

    def _new_client(self) -> LuaDebugClient:
        client = LuaDebugClient(self.host, self.port, connect_timeout=self.connect_timeout,
                                protocol_version=self.protocol or BG3LE_PROTOCOL_VERSION)
        try:
            version = client.connect()
        except BaseException:
            client.close()
            raise
        self._fit_protocol(version)
        return client

    def _fit_protocol(self, version: int) -> None:
        """The defaults left to the handshake (pool_max / job_push None): bg3se's one client and no push."""
        with self._cond:
            self.protocol = version
            if self._by_protocol["pool"] and version >= BG3SE_PROTOCOL_VERSION:
                self.pool_max = self.pool_cap = BG3SE_POOL
                self._shrunk_at = None
            if self._by_protocol["push"] and version >= BG3SE_PROTOCOL_VERSION:
                self.job_push = False
            self._by_protocol = {"pool": False, "push": False}

    def _deferred(self, client: LuaDebugClient, code: str, timeout: float) -> str:
        """bg3se: one client op inside Ext.UI.Defer (DEFER_POLL_S). Its answer, or the mod's own error raised as the
        eval's LuaDebugError; NotReady when the UI didn't run it within the timeout (the op is dropped, so it can't
        act later)."""
        deadline = time.monotonic() + timeout
        raw = client.evaluate(f"return Mods.BG3AI.BG3AI.rpc_defer(function() {code} end)", context="client",
                              timeout=timeout)  # fmt: skip
        if raw in ("", "nil"):
            return raw  # the mod isn't loaded (NotReady at the caller)
        ticket = int(json.loads(raw)["ticket"])
        take = f"return Mods.BG3AI.BG3AI.rpc_take({ticket}, true)"
        while (left := deadline - time.monotonic()) > 0:
            out = client.evaluate(take, context="client", timeout=left)
            if out != "pending":
                return out
            time.sleep(DEFER_POLL_S)
        try:  # best effort: a callback that runs after this does nothing
            client.evaluate(f"return Mods.BG3AI.BG3AI.rpc_drop({ticket})", context="client", timeout=2.0)
        except (OSError, LuaDebugError):
            pass
        raise NotReady(f"the game's UI didn't run the call within {timeout:g} s (it may be loading or minimized)")

    def _acquire(self) -> LuaDebugClient:
        while True:
            with self._cond:
                if self._shrunk_at is not None and self.now() - self._shrunk_at >= POOL_RETRY_S:
                    self.pool_max, self._shrunk_at = self.pool_cap, None
                while True:
                    while self._idle:
                        c = self._idle.pop()
                        if c.connected:
                            return c
                        self._open_n -= 1
                        self._gen_of.pop(id(c), None)
                    if self._open_n < self.pool_max:
                        self._open_n += 1
                        gen = self._gen  # a close() while it connects makes this one stale too
                        break
                    self._cond.wait()
            try:
                c = self._new_client()
            except OSError as e:
                with self._cond:
                    self._open_n -= 1
                    self._cond.notify()
                    if self._open_n > 0:
                        # The game takes fewer connections than we wanted (bg3se allows one): use those.
                        self.pool_max, self._shrunk_at = self._open_n, self.now()
                        continue
                raise NotReady(f"game not reachable on {self.host}:{self.port} ({e}); is it running?") from e
            with self._cond:
                self._gen_of[id(c)] = gen
                self._born[id(c)] = self.now()
            return c

    def handshake(self) -> None:
        """Connect once when the pool is still left to the game's protocol, so pool_cap says what the game serves
        (bg3se: one client). The connection stays in the pool. Raises NotReady when the game doesn't answer."""
        with self._cond:
            undecided = self._by_protocol["pool"]
        if undecided:
            self._release(self._acquire())

    @property
    def open_connections(self) -> int:
        """LuaDebug connections this Game holds open (idle + in flight); never more than pool_max."""
        with self._cond:
            return self._open_n

    def _release(self, client: LuaDebugClient, ok: bool = True) -> None:
        with self._cond:
            keep = ok and client.connected and self._gen_of.get(id(client)) == self._gen
            one_client = (self.protocol or 0) >= BG3SE_PROTOCOL_VERSION
            if keep and one_client:
                self._last_use = now = self.now()
                keep = now - self._born.get(id(client), now) < self.hold_s
            if keep:
                self._idle.append(client)
                if one_client:
                    self._wake_reaper()
            else:
                self._open_n -= 1
                self._gen_of.pop(id(client), None)
                self._born.pop(id(client), None)
                client.close()
            self._cond.notify()

    def _wake_reaper(self) -> None:
        """(Under _cond.) The idle timer of bg3se's kept connection: started once, woken at every release."""
        if self._reaper is None:
            self._reaper = threading.Thread(target=self._reap_idle, name="luadebug-idle", daemon=True)
            self._reaper.start()
        self._reap_wake.set()

    def _reap_idle(self) -> None:
        """The reaper thread: _reap_due whenever a release woke it or the idle time it named has passed."""
        while True:
            due = self._reap_due(self.now())
            # State decides, not the event: a release between the read and the wait only makes the wait short.
            self._reap_wake.wait(None if due is None else max(due - self.now(), 0.0))
            self._reap_wake.clear()

    def _reap_due(self, now: float) -> float | None:
        """Closes the idle connections when no eval released one for idle_s by `now` (bg3se: frees its one client
        slot). Returns when to look again: the idle deadline, or None when nothing is idle."""
        with self._cond:
            if not self._idle:
                return None
            if now < self._last_use + self.idle_s:
                return self._last_use + self.idle_s
            idle, self._idle = self._idle, []
            self._open_n -= len(idle)
            for c in idle:
                self._gen_of.pop(id(c), None)
                self._born.pop(id(c), None)
        for c in idle:
            c.close()
        return None

    def close(self) -> None:
        """Close every connection (in-flight ones as they finish). A later RPC reopens the pool."""
        with self._cond:
            self._gen += 1
            idle, self._idle = self._idle, []
            self._open_n -= len(idle)
            for c in idle:
                self._gen_of.pop(id(c), None)
                self._born.pop(id(c), None)
        for c in idle:
            c.close()

    def eval(self, code: str, context: str = "client", timeout: float = 12.0) -> str:
        held = context == "client" and client_held()
        if held:
            raise NotReady(f"the game's UI is held: {held}; the result shows when it is over")
        self.sync_events()
        for attempt in range(2):
            client = self._acquire()
            ok = False
            t0 = RECORD.now() if RECORD else 0.0
            try:
                if context == "client" and (client.server_version or 0) >= BG3SE_PROTOCOL_VERSION \
                        and code.startswith(_MOD_RPC):  # fmt: skip
                    out = self._deferred(client, code, timeout)
                else:
                    out = client.evaluate(code, context=context, timeout=timeout)
                ok = True
                if RECORD:
                    RECORD.record(code, context, t0, RECORD.now(), result=out)
                return out
            except ConnectionError:
                if attempt:
                    raise NotReady("lost connection to the game")
            except TimeoutError as e:
                raise NotReady(f"game did not answer ({e}); it may be loading or frozen") from e
            except LuaDebugError as e:
                ok = True  # the connection is fine; the Lua failed
                msg = str(e)
                if RECORD:
                    RECORD.record(code, context, t0, RECORD.now(), error=msg)
                if msg == "EVAL_ENGINE_NOT_READY":  # bg3se (Windows) during a load: no Lua text, a status code
                    raise EngineLoading("the game is loading (it refused the call: EVAL_ENGINE_NOT_READY); a job "
                                        "already started goes on") from e
                if "not loaded" in msg or "story thread" in msg or "no session" in msg.lower():
                    raise NotReady(msg) from e
                if _BOOTING.search(msg):
                    # Pass 4 (10:29, 10:43): right after a load/boot the mod's Lua isn't up yet ("attempt to
                    # index a nil value (field 'BG3AI')", "server context runs once a save is loaded"); the raw
                    # Lua text reached the agent. Same NotReady as a load in progress.
                    raise NotReady("the game is still loading, or at the main menu (the mod isn't up yet): the mod answers "
                                   "once the game has loaded") from e
                raise GameError(msg) from e
            finally:
                self._release(client, ok)
        raise NotReady("unreachable")

    def eval_raw(self, code: str, context: str = "client", timeout: float = 12.0) -> str:
        """One eval with the LuaDebug client's own errors (LuaDebugError, TimeoutError, ConnectionError) and none of
        eval()'s event sync, UI hold or error mapping: the harness's lua_eval on bg3se, on this process's one
        connection (shared()). A connect that gets no handshake (another process has bg3se's one slot) is tried
        again until `timeout` has passed; a refused one fails at once. A failed connect raises its OSError
        (ConnectionRefusedError, TimeoutError), as a connection of its own did: callers catch OSError (game_side's
        menu load falls back to --load on it)."""
        end = self.now() + timeout
        while True:
            try:
                client = self._acquire()
                break
            except NotReady as e:
                if isinstance(e.__cause__, TimeoutError) and self.now() < end:
                    continue
                if isinstance(e.__cause__, OSError):
                    raise e.__cause__ from None
                raise
        ok = False
        try:
            out = client.evaluate(code, context=context, timeout=max(end - self.now(), 1.0))
            ok = True
            return out
        except LuaDebugError:
            ok = True  # the connection is fine; the Lua failed
            raise
        finally:
            self._release(client, ok)

    def parallel(self, *thunks: Callable[[], Any]) -> list[Any]:
        """Run independent RPC thunks at once (each on its own pooled connection, so in one game tick);
        returns their results in order, re-raising the first exception."""
        if len(thunks) <= 1 or self.pool_max <= 1:
            return [t() for t in thunks]
        owner = getattr(self.metrics, "owner_token", None)
        token = owner() if owner else None
        fresh = self._fresh()  # the tool's state, not the helper thread's (live: one extra tick per read)
        out: list[Any] = [None] * len(thunks)
        errs: list[BaseException | None] = [None] * len(thunks)

        def run(i, t):
            if token is not None:
                self.metrics.adopt(token)
            mine = getattr(self._tl, "fresh", None)
            self._tl.fresh = fresh
            try:
                out[i] = t()
            except BaseException as e:  # noqa: BLE001 - re-raised in the caller's thread
                errs[i] = e
            finally:
                self._tl.fresh = mine
                if token is not None:
                    self.metrics.adopt(None)

        threads = [threading.Thread(target=run, args=(i, t), daemon=True) for i, t in enumerate(thunks[1:], 1)]
        for th in threads:
            th.start()
        run(0, thunks[0])
        for th in threads:
            th.join()
        for e in errs:
            if e is not None:
                raise e
        return out

    # ---- rpc ----

    # bg3le's busy UI (busywait.py): a client op is asked again after the mod's cooldown; injectable for tests
    _busy_clock = staticmethod(time.monotonic)
    _busy_sleep = staticmethod(time.sleep)

    def envelope(self, op: str, args: dict | None) -> str:
        """The JSON request for one mod op: {"op", "args"}, plus "side" when this server plays a side (the mod then
        answers from that team's view and refuses acting out of its turn or with the other team's characters)."""
        req: dict[str, Any] = {"op": op, "args": args or {}}
        if self.side:
            req["side"] = self.side
        return json.dumps(req, separators=(",", ":"))

    def _view(self, op: str, result: Any) -> Any:
        """A reply as this server's side sees it: with a side, ui.state leaves out the other side's reaction prompt
        (sideview.py); without one, the reply as it came."""
        if self.side and op == "ui.state":
            return sideview.ui_view(result, self._team_names)
        return result

    def _team_names(self, fresh: bool = False) -> set[str]:
        """This side's character names: read once (a team doesn't change in a match), again only when `fresh` (a
        name the cached set misses)."""
        if self._team is None or fresh:
            st = self.try_rpc("state.status") or {}
            names = {r["name"] for r in st.get("party") or [] if isinstance(r, dict) and isinstance(r.get("name"), str)}
            if names:
                self._team = names
            return names
        return self._team

    def rpc(self, op: str, args: dict[str, Any] | None = None, context: str = "server", timeout: float = 12.0) -> Any:
        if context != "client":
            return self._rpc_once(op, args, context, timeout)
        res, waited = busywait.call(lambda: self._rpc_once(op, args, context, timeout), self._busy_clock,
                                    self._busy_sleep, GameError, after_press_ok=op in busywait.RETRY_OPS)
        if waited > 0:
            self._tl.busy_s = getattr(self._tl, "busy_s", 0.0) + waited
        return res

    def busy_waited(self) -> float:
        """Seconds this thread's client calls waited for a busy UI since the tool call began (begin_tool)."""
        return getattr(self._tl, "busy_s", 0.0)

    def _rpc_once(self, op: str, args: dict | None, context: str, timeout: float) -> Any:
        payload = self.envelope(op, args)
        t0 = time.time()
        try:
            raw = self.eval(_long_bracket(payload), context=context, timeout=timeout)
        finally:
            if self.metrics is not None:
                self.metrics.rpc_done(op, t0, time.time())
        if raw in ("", "nil"):
            raise NotReady(f"BG3AI mod is not loaded in the {context} context")
        try:
            reply = json.loads(raw)
        except json.JSONDecodeError as e:
            raise GameError(f"bad reply from mod: {raw[:200]}") from e
        if not reply.get("ok"):
            raise GameError(reply.get("error") or "unknown error")
        return self._view(op, reply.get("result"))

    def try_rpc(self, op: str, args: dict | None = None, context: str = "server", default: Any = None) -> Any:
        try:
            return self.rpc(op, args, context)
        except GameError:
            return default

    # ---- events ----

    EVENT_LIMIT = 300
    _ev_synced = True   # a Game built without __init__ (tests) never syncs

    def sync_events(self) -> None:
        """Once per process, before its first game call: start both contexts' cursors at the ring's latest seq.
        The ring outlives bridge processes: from seq 0 a new one replayed the last session's events as new
        (S084's Bhaal fight was debriefed again by check_all's 5 check processes and by S085's first tool
        result). A context that can't answer yet (no save loaded) keeps 0: its ring starts fresh."""
        if self._ev_synced:
            return
        with self._ev_sync_lock:   # other threads wait here until it's done (read()'s parallel drains)
            if self._ev_synced or self._ev_syncing:   # syncing: the sync's own RPCs come back through eval()
                return
            self._ev_syncing = True
            try:
                for ctx in ("server", "client"):
                    try:
                        res = self.rpc("events.since", {"seq": 10**12, "limit": 1}, ctx)
                    except (NotReady, GameError):
                        continue
                    if isinstance(res, dict):
                        self.event_seq[ctx] = max(self.event_seq[ctx], int(res.get("latest") or 0))
            finally:
                self._ev_synced = True
    # Contexts whose events a read() without ops there drains in the background (see read()).
    LAZY_EVENTS = ("client",)

    def _take_events(self, context: str, res: Any, limit: int) -> tuple[list[dict], bool]:
        """Consume one events.since reply (caller holds the context's lock). Returns (events, complete)."""
        if not isinstance(res, dict):
            return [], False  # the op failed: not drained
        evs = (res.get("events") or []) if isinstance(res, dict) else []
        if evs:
            self.event_seq[context] = evs[-1]["seq"]
        if len(evs) < limit:
            # Ring buffer may have been reset (hot reload / new session): resync.
            if res.get("latest", 0) < self.event_seq[context]:
                self.event_seq[context] = res.get("latest", 0)
            return evs, True
        return evs, False

    def drain_events(self, context: str = "server", limit: int = EVENT_LIMIT) -> list[dict]:
        self.sync_events()   # before the seq below is read
        fresh = self._fresh()
        if context in fresh:
            # This tool's read() drained the context in the same eval as its data (or is still draining it
            # in the background, which stashes for the next tool): no new RPC, and no wait.
            fresh.discard(context)
            with self._stash_lock:
                out, self._stash[context] = self._stash[context], []
            return out
        with self._ev_locks[context]:  # waits for a background drain of this context, if one is running
            with self._stash_lock:
                out, self._stash[context] = self._stash[context], []
            while True:
                res = self.rpc("events.since", {"seq": self.event_seq[context], "limit": limit}, context)
                evs, complete = self._take_events(context, res, limit)
                out.extend(evs)
                if complete or not isinstance(res, dict):
                    return out

    def drain_events_bounded(self, context: str, max_wait: float) -> list[dict]:
        """drain_events() that waits at most max_wait s for the context's tick. A dialogue's end stalls the
        server thread 0.6-0.9 s (S025/S026: events.since 650-934 ms inside dialogue_advance, the 1 Hz sampler
        skipped a beat each time); the result needn't wait for it: a drain still running stashes its events
        and the next tool's drain hands them out."""
        fresh = self._fresh()
        if context in fresh:
            return self.drain_events(context)
        self._drain_in_background(context)
        with self._stash_lock:
            t = self._bg_drain[context]
        if t is not None:
            t.join(max_wait)
        with self._stash_lock:
            out, self._stash[context] = self._stash[context], []
        return out

    def stashed_events(self, context: str) -> list[dict]:
        """Events read() consumed that no drain_events() has handed out yet (peek, not consumed)."""
        with self._stash_lock:
            return list(self._stash[context])

    def begin_tool(self) -> None:
        """A new tool call on this thread: forget which contexts an earlier read() drained."""
        self._tl.fresh = set()
        self._tl.busy_s = 0.0

    def _fresh(self) -> set:
        if getattr(self._tl, "fresh", None) is None:
            self._tl.fresh = set()
        return self._tl.fresh

    def _mark_fresh(self, context: str) -> None:
        self._fresh().add(context)

    def _drain_in_background(self, context: str) -> None:
        """Drain `context`'s events into the stash without making the caller wait for its tick (the client
        context only runs once a rendered frame: ~46 ms on the 2nd machine's iGPU, vs ~25 ms for the
        server). At most one such drain per context is in flight; the next tool's drain_events() gets them."""
        with self._stash_lock:
            t = self._bg_drain[context]
            if t is not None and t.is_alive():
                return

            def run():
                try:
                    self._multi([], context, True)
                except Exception:  # noqa: BLE001 - best effort; the next drain_events() retries
                    pass

            t = threading.Thread(target=run, daemon=True, name=f"bg3ai-drain-{context}")
            self._bg_drain[context] = t
            t.start()

    def multi(self, calls: list[tuple[str, dict]], context: str = "server", events: bool = False,
              timeout: float = 12.0) -> list[Any]:
        """Several mod ops in ONE eval (one game tick instead of n). Each slot is the op's result, or None
        if that op failed. events=True also drains this context's events in the same eval: they're stashed
        for this thread's next drain_events(context), so the tool's EVENTS section costs no extra tick."""
        out, _errs, complete = self._multi(calls, context, events, timeout)
        if complete:
            self._mark_fresh(context)
        return out

    def _multi(self, calls, context: str, events: bool, timeout: float = 12.0) -> tuple[list, list, bool]:
        """multi() without touching the calling thread's state: (results, per-op error or None,
        events fully drained)."""
        calls = list(calls)
        self.sync_events()   # before the seq below is read
        if events:
            # Under the context's lock the seq can't move between building the call and consuming its reply.
            self._ev_locks[context].acquire()
            calls.append(("events.since", {"seq": self.event_seq[context], "limit": self.EVENT_LIMIT}))
        try:
            if not calls:
                return [], [], False
            parts = [_long_bracket(self.envelope(op, args), "R") for op, args in calls]
            code = "local R=Mods.BG3AI.BG3AI.rpc return '['.." + "..','..".join(parts) + "..']'"
            t0 = time.time()
            try:
                raw = self.eval(code, context=context, timeout=timeout)
            finally:
                if self.metrics is not None:
                    self.metrics.rpc_done("+".join(op for op, _ in calls), t0, time.time())
            if raw in ("", "nil"):
                raise NotReady(f"BG3AI mod is not loaded in the {context} context")
            try:
                replies = json.loads(raw)
            except json.JSONDecodeError as e:
                raise GameError(f"bad reply from mod: {raw[:200]}") from e
            ops = [op for op, _ in calls]
            out = [self._view(ops[i] if i < len(ops) else "", r.get("result")) if isinstance(r, dict) and r.get("ok")
                   else None for i, r in enumerate(replies)]
            errs = [None if isinstance(r, dict) and r.get("ok") else
                    ((r.get("error") if isinstance(r, dict) else None) or "unknown error") for r in replies]
            complete = False
            if events:
                errs.pop()
                evs, complete = self._take_events(context, out.pop(), self.EVENT_LIMIT)
                with self._stash_lock:
                    self._stash[context].extend(evs)
            return out, errs, complete
        finally:
            if events:
                self._ev_locks[context].release()

    def read(self, server: list[tuple[str, dict]] = (), client: list[tuple[str, dict]] = (),
             events: bool = True, soft: tuple = ("client",), strict: bool = False) -> tuple[list[Any], list[Any]]:
        """An observation in one game tick: the server ops in one eval and the client ops in another, run
        in parallel on two connections, each also draining its context's events (events=True) so the
        tool's EVENTS section needs no further RPC. Returns (server results, client results); a failed op
        is None, or with strict=True raises GameError with the mod's message (like rpc()).
        A context in `soft` whose eval fails (GameError/NotReady) gives None slots instead of raising, the
        way try_rpc("ui.state") did; the others raise."""
        jobs = {"server": list(server), "client": list(client)}
        ctxs = [c for c in ("server", "client") if jobs[c] or events]
        if events:
            # A context with no ops here only has events to give: don't make the read wait for its tick.
            for c in [c for c in ctxs if not jobs[c] and c in self.LAZY_EVENTS and len(ctxs) > 1]:
                self._drain_in_background(c)
                self._mark_fresh(c)
                ctxs.remove(c)

        def one(c):
            try:
                return self._multi(jobs[c], c, events)
            except GameError:
                if c not in soft:
                    raise
                return [None] * len(jobs[c]), [None] * len(jobs[c]), False

        got = dict(zip(ctxs, self.parallel(*[(lambda c=c: one(c)) for c in ctxs])))
        if "client" in got:
            self._busy_reask(jobs["client"], *got["client"][:2])
        for c, (_, _, complete) in got.items():
            if complete:
                self._mark_fresh(c)
        if strict:
            for c in ctxs:
                err = next((e for e in got[c][1] if e), None)
                if err:
                    raise GameError(err)
        return (got["server"][0] if "server" in got else [None] * len(jobs["server"]),
                got["client"][0] if "client" in got else [None] * len(jobs["client"]))

    def _busy_reask(self, ops: list[tuple[str, dict]], res: list[Any], errs: list[Any]) -> None:
        """A client op of a read() that met the busy UI is asked again the way rpc() asks it (busywait.py), in
        place: without this a busy ui.state left get_status with no screen line and no word of why."""
        for i, (op, args) in enumerate(ops):
            if errs[i] and op in busywait.RETRY_OPS and busywait.is_busy(str(errs[i])):
                try:
                    res[i], errs[i] = self.rpc(op, args, "client"), None
                except GameError as e:
                    errs[i] = str(e)

    def read1(self, op: str, args: dict | None = None, context: str = "server") -> Any:
        """rpc(op) plus both contexts' events in the same game tick (see read()); raises like rpc()."""
        s, c = self.read([(op, args or {})] if context == "server" else [],
                         [(op, args or {})] if context == "client" else [],
                         soft=("client",) if context == "server" else ("server",), strict=True)
        return (s if context == "server" else c)[0]

    def skip_events(self, context: str = "server") -> None:
        res = self.rpc("events.since", {"seq": 10**12, "limit": 1}, context)
        with self._ev_locks[context]:
            self.event_seq[context] = res.get("latest", 0)
            with self._stash_lock:
                self._stash[context] = []

    # ---- jobs ----

    def run_job(self, op: str, args: dict, context: str = "server", wait_s: float = 25.0,
                poll_s: float = 0.1, on_start=None) -> JobResult:
        """Start an action op that returns {job}, then poll until it settles or wait_s passes.
        on_start(context, job_id) runs once the job exists (the action queue uses it to cancel)."""
        t0 = time.time()
        if op == "act.select" and context == "server":
            r = self._select(args, wait_s, poll_s, on_start)
        else:
            r = self._run_job(op, args, context, wait_s, poll_s, on_start)
        if self.metrics is not None and (r.elapsed_ms or r.status == "still_running"):  # a real job, not an instant op
            self.metrics.job_done(op, t0, time.time(), r.status)
        return r

    def _push(self) -> "jobpush.JobPush | None":
        """The job-finished listener when it works (it has heard a mark), else None (plain polling)."""
        if not self.job_push:
            return None
        jp = jobpush.shared(self.host, self.port)
        jp.ensure()
        return jp if jp.usable else None

    def _wait_job(self, job_id: int, context: str, since: float, deadline: float, poll_s: float,
                  wait: bool) -> tuple[JobResult | None, float]:
        """(wait +) one poll: with push, block until the finish mark newer than `since` (or
        PUSH_FALLBACK_S); without push, sleep poll_s. wait=False polls at once. Returns (the settled
        result or None while running, the time just before the poll = the next `since`)."""
        if wait:
            push = self._push()
            if push is not None:
                push.wait(context, job_id, since, min(jobpush.PUSH_FALLBACK_S, max(0.0, deadline - time.monotonic())))
            else:
                time.sleep(poll_s)
        polled_at = time.monotonic()
        try:
            view = self.rpc("job.poll", {"id": job_id}, context)
        except EngineLoading:  # the job's own load (new_game: 22:23 on Windows, FAILED after 15 s while it loaded)
            if time.monotonic() > deadline:
                return JobResult("still_running", {"job": job_id}), polled_at
            return None, polled_at
        if view["status"] != "running":
            return JobResult(view["status"], view.get("result"), view.get("error"),
                             elapsed_ms=view.get("elapsed_ms", 0)), polled_at
        if time.monotonic() > deadline:
            return JobResult("still_running", {"job": job_id}, elapsed_ms=view.get("elapsed_ms", 0)), polled_at
        return None, polled_at

    def _run_job(self, op: str, args: dict, context: str, wait_s: float, poll_s: float,
                 on_start=None) -> JobResult:
        since = time.monotonic()  # a finish mark after this is this job's (ids restart after a load)
        started = self.rpc(op, args, context)
        if not isinstance(started, dict) or "job" not in started:
            # Instant op: no job, just a result.
            return JobResult("done", result=started)
        job_id = started["job"]
        if started.get("status") not in (None, "running"):
            # Settled during the call (refusal, nothing to do): no poll needed.
            return JobResult(started["status"], started.get("result"), started.get("error"))
        if on_start is not None:
            on_start(context, job_id)
        deadline = time.monotonic() + wait_s
        # With push the first wait is for this job's mark (it may land before on_start even ran); without
        # it, poll at once as before.
        wait = self._push() is not None
        while True:
            r, since = self._wait_job(job_id, context, since, deadline, poll_s, wait)
            if r is not None:
                return r
            wait = True

    # A16 (S074 23:06:52, bg3le 25512.4): act.select was done on the server in 1 ms (its own view already showed
    # Claude) while the HUD kept another member selected; ui.reactions refused, and the second act.select was the same
    # no-op. The client's ClientControl is what the HUD and every ui.* op act on: act.select is done once the client
    # shows the character.
    SELECT_FOLLOW_S = 1.0  # a real selection change reaches the client a frame or two later

    def hud_selected(self) -> str | None:
        """The character the HUD has selected (the client's ClientControl), or None when it can't be read. With a
        side, a reply without a uuid is the other side's character holding the HUD: sideview.HUD_OTHER_SIDE."""
        try:
            got = self.rpc("ui.selected", context="client")
        except GameError:
            return None
        if self.side and isinstance(got, dict) and not got.get("uuid"):
            return sideview.HUD_OTHER_SIDE
        return got.get("uuid") if isinstance(got, dict) else None

    def _hud_follows(self, char: str) -> bool:
        """Does the HUD show `char` within SELECT_FOLLOW_S? An unreadable client counts as yes (the server's word)."""
        deadline = time.monotonic() + self.SELECT_FOLLOW_S
        while True:
            u = self.hud_selected()
            if u is None or u[-36:] == char[-36:]:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def _select(self, args: dict, wait_s: float, poll_s: float, on_start=None) -> JobResult:
        char = str(args.get("char") or "")
        r = self._run_job("act.select", args, "server", wait_s, poll_s, on_start)
        if r.status != "done" or not char or self._hud_follows(char):
            return r
        # The server's order was a no-op (its current character already): select another member and wait for the
        # HUD to show them, then this one again, as a player clicks another portrait and back.
        st = self.try_rpc("state.status") or {}
        rows = st.get("party") if isinstance(st, dict) else None
        via = next((p["uuid"] for p in rows or [] if isinstance(p, dict) and p.get("uuid")
                    and p["uuid"][-36:] != char[-36:] and not p.get("dead") and not p.get("downed")), None)
        via_ok = bool(via) and self._run_job("act.select", {"char": via}, "server", wait_s, poll_s,
                                             on_start).status == "done"
        if via_ok:
            self._hud_follows(via)
            r = self._run_job("act.select", args, "server", wait_s, poll_s, on_start)
            if r.status == "done" and self._hud_follows(char):
                return JobResult("done", {**(r.result if isinstance(r.result, dict) else {}), "via": via}, None,
                                 r.events, r.elapsed_ms)
        if r.status != "done":
            return r
        holder = self.hud_selected()
        kept = "the other side's character" if holder == sideview.HUD_OTHER_SIDE else "another member"
        return JobResult("failed", {"holder": holder, "via": via}, f"the HUD kept {kept} selected (act.select "
                         "was done on the server" + ("; selecting another member and back didn't move it either)"
                                                     if via_ok else ")"), r.events, r.elapsed_ms)

    def poll_job(self, job_id: int, context: str = "server", wait_s: float = 25.0) -> JobResult:
        """Wait on a job someone else started (wait_for): the first poll is at once (it may be done)."""
        deadline = time.monotonic() + wait_s
        since, wait = time.monotonic(), False
        while True:
            r, since = self._wait_job(job_id, context, since, deadline, 0.15, wait)
            if r is not None:
                return r
            wait = True

    # ---- readiness ----

    def game_state(self) -> str:
        return self.eval("return tostring(Ext.Utils.GetGameState())", "client", timeout=5.0)

    def server_ready(self) -> bool:
        try:
            self.rpc("sys.ping", context="server", timeout=5.0)
            return True
        except GameError:
            return False
