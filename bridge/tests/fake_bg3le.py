"""A fake bg3le Lua debug server for offline latency and concurrency tests.

It copies the parts of third_party/bg3le/src/debug_server.cpp that set read latency:
* each connection is served by its own thread, one eval at a time (handle_client waits for its job);
* evals from every connection go into one queue that the game drains once per tick: the server context
  on the "story thread" (server_tick_s), the client context on the client thread (client_tick_s);
  every queued eval runs in that tick, one after another (pump_where), each costing its op's `cost_s`.
Lua isn't run: the two expression shapes the bridge sends are parsed instead, a single
`return Mods.BG3AI.BG3AI.rpc([=[json]=])` and Game.multi's `local R=... return '['..R([=[json]=])..','..']'`.
Ops are Python callables; events.since is built in (emit() adds events). The bridge's bg3se wrapping of a client op
(`rpc_defer(function() <code> end)`, then `rpc_take(<ticket>, true)` / `rpc_drop(<ticket>)`) runs <code> at the next
client tick (Ext.UI.Defer runs at the UI's next update); `client_ops` lists (op, ran inside Defer) per client op.
"""

from __future__ import annotations

import json
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bg3ai.luadebug import _bytes_field, _fields, _first, _uint_field  # noqa: E402

_SINGLE = re.compile(r"^return Mods\.BG3AI\.BG3AI\.rpc\(\[(=*)\[(.*)\]\1\]\)$", re.S)
_MULTI_PART = re.compile(r"R\(\[(=*)\[(.*?)\]\1\]\)", re.S)
_DEFER = re.compile(r"^return Mods\.BG3AI\.BG3AI\.rpc_defer\(function\(\) (.*) end\)$", re.S)
_TAKE = re.compile(r"^return Mods\.BG3AI\.BG3AI\.rpc_take\((\d+), true\)$")
_DROP = re.compile(r"^return Mods\.BG3AI\.BG3AI\.rpc_drop\((\d+)\)$")


class _Job:
    __slots__ = ("code", "client", "done", "result", "error")

    def __init__(self, code: str, client: bool):
        self.code, self.client, self.done, self.result, self.error = code, client, False, "", ""


class FakeBg3le:
    def __init__(self, server_tick_s: float = 0.030, client_tick_s: float = 0.016, max_conns: int = 0,
                 status_lines: int = 0, leak_failed_replay: bool = False, protocol: int = 4):
        self.server_tick_s, self.client_tick_s, self.max_conns = server_tick_s, client_tick_s, max_conns
        # 4 = bg3le (answers 4 to any version), a thread per client. 5 = bg3se: answers 5, then drops a client that
        # asked for another version, and serves one client at a time (DebugInterface.cpp SocketInterface::Run: accept,
        # that client's message loop until it leaves, then the next accept); the others wait in the listen backlog.
        self.protocol = protocol
        self.handshakes: list[int] = []  # the version each client asked for
        # bg3le replays its recent status lines (DebugOutput) to every new client before reading anything;
        # unpatched (no patches/bg3le/0004) it returns when that send fails without closing the fd or
        # dropping the client: leak_failed_replay=True keeps such a client counted in `conns`, like that.
        self.status_lines, self.leak_failed_replay = status_lines, leak_failed_replay
        self.leaked = 0
        self.ops: dict = {}          # op -> fn(args, ctx) -> result (raise to fail)
        self.cost_s: dict = {}       # op -> simulated Lua time inside the tick
        self.events = {"server": [], "client": []}
        self.seq = {"server": 0, "client": 0}
        self.evals: list[tuple[str, float]] = []   # (ctx, tick time) per eval run
        self.client_ops: list[tuple[str, bool]] = []  # (op, ran inside Defer) per client-context op
        self.defer_wait_ticks = 1  # client ticks before a deferred op runs (the UI's next update)
        self._in_defer = False
        self._next_ticket = 0
        self._tickets: dict[int, tuple[str, str] | None] = {}  # ticket -> ("ok"|"err", text), None while it waits
        self._deferred: list[tuple[int, str, int]] = []  # (ticket, code, client ticks left)
        self.conns = 0
        self.peak_conns = 0
        self._q: list[_Job] = []
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self.op("sys.ping", lambda a, c: "pong")

    # ---- setup ----

    def op(self, name: str, fn, cost_s: float = 0.0) -> None:
        self.ops[name], self.cost_s[name] = fn, cost_s

    def emit(self, ctx: str, kind: str, **kw) -> int:
        with self._cv:
            self.seq[ctx] += 1
            self.events[ctx].append({"seq": self.seq[ctx], "kind": kind, **kw})
            return self.seq[ctx]

    def start(self) -> "FakeBg3le":
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._tick, args=(False, self.server_tick_s), daemon=True).start()
        threading.Thread(target=self._tick, args=(True, self.client_tick_s), daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass

    # ---- the game side: one pump per tick ----

    def _tick(self, client: bool, period: float) -> None:
        ctx = "client" if client else "server"
        while not self._stop.is_set():
            time.sleep(period)
            if client:
                self._run_deferred()
            with self._cv:
                mine = [j for j in self._q if j.client == client]
                self._q = [j for j in self._q if j.client != client]
            for j in mine:
                try:
                    j.result = self._run(j.code, ctx)
                except Exception as e:  # noqa: BLE001
                    j.error = str(e)
                with self._cv:
                    j.done = True
                    self.evals.append((ctx, time.monotonic()))
                    self._cv.notify_all()

    def _run_deferred(self) -> None:
        with self._cv:
            due = [(t, c) for t, c, n in self._deferred if n <= 1]
            self._deferred = [(t, c, n - 1) for t, c, n in self._deferred if n > 1]
        for t, code in due:
            if t not in self._tickets:
                continue  # dropped
            self._in_defer = True
            try:
                self._tickets[t] = ("ok", self._run(code, "client"))
            except Exception as e:  # noqa: BLE001
                self._tickets[t] = ("err", str(e))
            finally:
                self._in_defer = False

    def _rpc(self, payload: str, ctx: str) -> str:
        req = json.loads(payload)
        op, args = req["op"], req.get("args") or {}
        if ctx == "client":
            self.client_ops.append((op, self._in_defer))
        if op == "events.since":
            with self._cv:
                since, limit = args.get("seq", 0), args.get("limit", 200)
                out = [e for e in self.events[ctx] if e["seq"] > since][:limit]
                res = {"latest": self.seq[ctx], "events": out}
            return json.dumps({"ok": True, "result": res})
        fn = self.ops.get(op)
        if fn is None:
            return json.dumps({"ok": False, "error": f"unknown op {op}"})
        time.sleep(self.cost_s.get(op, 0.0))
        try:
            return json.dumps({"ok": True, "result": fn(args, ctx)})
        except Exception as e:  # noqa: BLE001
            return json.dumps({"ok": False, "error": str(e)})

    def _run(self, code: str, ctx: str) -> str:
        if ctx == "client" and (d := _DEFER.match(code.strip())):
            self._next_ticket += 1
            t = self._next_ticket
            self._tickets[t] = None
            with self._cv:
                self._deferred.append((t, d.group(1), self.defer_wait_ticks))
            return json.dumps({"ok": True, "ticket": t})
        if ctx == "client" and (m := _TAKE.match(code.strip()) or _DROP.match(code.strip())):
            t = int(m.group(1))
            if m.re is _DROP:
                self._tickets.pop(t, None)
                return "nil"
            if t not in self._tickets:
                raise RuntimeError(f"no such ticket {t}")
            got = self._tickets[t]
            if got is None:
                return "pending"
            del self._tickets[t]
            if got[0] == "err":
                raise RuntimeError(got[1])
            return got[1]
        m = _SINGLE.match(code.strip())
        if m:
            return self._rpc(m.group(2), ctx)
        if code.startswith("local R=Mods.BG3AI.BG3AI.rpc"):
            return "[" + ",".join(self._rpc(p.group(2), ctx) for p in _MULTI_PART.finditer(code)) + "]"
        if "GetGameState" in code:
            return "Running"
        raise RuntimeError(f"fake bg3le can't run: {code[:80]}")

    # ---- the debug server side: a thread per connection, one eval at a time ----

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                fd, _ = self._sock.accept()
            except OSError:
                return
            if self.max_conns and self.conns >= self.max_conns:
                fd.close()  # like a debugger that takes one client
                continue
            try:
                fd.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass  # the peer already hung up (a port probe): the client thread sees it
            if self.protocol == 5:
                self._client(fd)
            else:
                threading.Thread(target=self._client, args=(fd,), daemon=True).start()

    @staticmethod
    def _recv(fd, n):
        buf = b""
        while len(buf) < n:
            c = fd.recv(n - len(buf))
            if not c:
                return None
            buf += c
        return buf

    @staticmethod
    def _send(fd, msg: bytes) -> None:
        fd.sendall(struct.pack("<I", len(msg) + 4) + msg)

    def _client(self, fd) -> None:
        with self._cv:
            self.conns += 1
            self.peak_conns = max(self.peak_conns, self.conns)
        try:
            for i in range(self.status_lines):
                try:
                    self._send(fd, _bytes_field(8, _bytes_field(1, f"status line {i} ".ljust(120, ".").encode())))
                except OSError:
                    if self.leak_failed_replay:
                        with self._cv:
                            self.conns += 1  # cancels the finally's decrement: the slot stays taken
                            self.leaked += 1
                    return
            while True:
                h = self._recv(fd, 4)
                if h is None:
                    return
                (total,) = struct.unpack("<I", h)
                body = self._recv(fd, total - 4) if total > 4 else b""
                if body is None:
                    return
                msg = _fields(body)
                seq = _first(msg, 1, 0)
                if 3 in msg:  # connect
                    asked = _first(_fields(_first(msg, 3, b"")), 1, 0)
                    self.handshakes.append(asked)
                    self._send(fd, _uint_field(2, seq) + _bytes_field(3, _uint_field(1, self.protocol)))
                    if self.protocol == 5 and asked != 5:
                        return
                    continue
                if 7 not in msg:
                    continue  # updateSettings & co: ignored, like bg3le
                ev = _fields(_first(msg, 7))
                job = _Job(_first(ev, 2, b"").decode(), bool(_first(ev, 1, 0)))
                with self._cv:
                    self._q.append(job)
                    self._cv.wait_for(lambda: job.done, timeout=10)
                value = _uint_field(1, 4) + _bytes_field(5, job.result.encode())
                resp = _bytes_field(1, value) + (_bytes_field(2, job.error.encode()) if job.error else b"")
                self._send(fd, _uint_field(2, seq) + _bytes_field(5, resp))
        except OSError:
            return
        finally:
            with self._cv:
                self.conns -= 1
            fd.close()
