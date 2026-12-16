"""The LuaDebug client completes bg3se's handshake (Windows Script Extender v33).

bg3se's DebugMessageHandler::SendConnectResponse (BG3Extender/Lua/Debugger/LuaDebugMessages.cpp, main 2026-12-01)
never sets reply_seq_no, then disconnects a client that asked for another protocol version than 5. bg3le echoes the
request's seq. Live on Windows 2026-12-03 the client (asking 4 first) got "server closed the connection", and asking 5
timed out with "no connect response": the reply went to seq 0. Next, HandleMessage drops the client unless every
message's seq_no is exactly 1, 2, 3, ... on that connection ("Incorrect sequence number in message; expected 2,
got 0": our UpdateSettings had no seq). Then a statement ("return ...") must name frame -1 (global), else "Statement
evaluation within a specific stack frame is not supported". The fake below answers exactly as bg3se does.

  uv run --project bridge python -m unittest bridge/tests/test_luadebug_bg3se.py -v
"""

from __future__ import annotations

import socket
import struct
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bg3ai.luadebug import SERVER_UNLOADED, LuaDebugClient, LuaDebugError, _bytes_field, _fields, _first, _uint_field

BG3SE_VERSION = 5


def _b(msg: dict, num: int) -> bytes:
    v = _first(msg, num, b"")
    return v if isinstance(v, bytes) else b""


def _u(msg: dict, num: int) -> int:
    v = _first(msg, num, 0)
    return v if isinstance(v, int) else 0


class FakeBg3se:
    """One client at a time, like bg3se. Connect: reply without reply_seq_no, drop on a version mismatch.
    Evaluate: answer with reply_seq_no and a string value (the expression echoed)."""

    def __init__(self, server_loaded: bool | None = None) -> None:
        self.server_loaded = server_loaded  # None: no BkContextUpdated (as before); else sent after the connect
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.versions: list[int] = []
        self.dropped: list[str] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self.sock.close()

    def _accept(self) -> None:
        while True:
            try:
                fd, _ = self.sock.accept()
            except OSError:
                return
            self._client(fd)  # one client at a time

    @staticmethod
    def _recv(fd: socket.socket, n: int) -> bytes | None:
        buf = b""
        while len(buf) < n:
            chunk = fd.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    @staticmethod
    def _send(fd: socket.socket, msg: bytes) -> None:
        fd.sendall(struct.pack("<I", len(msg) + 4) + msg)

    def _client(self, fd: socket.socket) -> None:
        expected = 1  # inboundSeq_, per connection
        with fd:
            while True:
                head = self._recv(fd, 4)
                if head is None:
                    return
                (total,) = struct.unpack("<I", head)
                body = self._recv(fd, total - 4) if total > 4 else b""
                if body is None:
                    return
                msg = _fields(body)
                seq = _u(msg, 1)
                if seq != expected:
                    self.dropped.append(f"expected {expected}, got {seq}")
                    return
                expected += 1
                if 3 in msg:  # DbgConnectRequest
                    version = _u(_fields(_b(msg, 3)), 1)
                    self.versions.append(version)
                    self._send(fd, _bytes_field(3, _uint_field(1, BG3SE_VERSION)))  # no reply_seq_no
                    if version != BG3SE_VERSION:
                        return  # intf_.Disconnect()
                    if self.server_loaded is not None:  # BkContextUpdated{SERVER (0, absent), LOADED 1 / UNLOADED 0}
                        self._send(fd, _bytes_field(6, _uint_field(2, 1) if self.server_loaded else b""))
                elif 7 in msg:  # DbgEvaluate
                    ev = _fields(_b(msg, 7))
                    if _u(ev, 1) == 0 and self.server_loaded is False:
                        continue  # queued for a ServerTick that never comes at the menu: no answer
                    expr = _b(ev, 2)
                    frame = _u(ev, 3)  # int32 on the wire: -1 arrives as 2**64 - 1, absent as 0
                    if not _u(ev, 4) & 1 and expr.lstrip().startswith(b"local"):  # compiled as "return " + expr
                        err = b"[string \"return local R=...\"]:1: unexpected symbol near 'local'"
                        self._send(fd, _uint_field(2, seq) + _bytes_field(5, _bytes_field(2, err)))
                        continue
                    if _u(ev, 4) & 1 and frame != (1 << 64) - 1:  # EvaluateAsStatement outside frame -1
                        err = b"Statement evaluation within a specific stack frame is not supported"
                        self._send(fd, _uint_field(2, seq) + _bytes_field(5, _bytes_field(2, err)))
                        continue
                    value = _uint_field(1, 4) + _bytes_field(5, expr)  # MsgValue{type STRING, stringval}
                    self._send(fd, _uint_field(2, seq) + _bytes_field(5, _bytes_field(1, value)))


class ServerState(unittest.TestCase):
    """QA live 2026-12-04: at the splash every bridge call waited out 12 s evals: bg3se queues a server evaluate for a
    ServerTick that only a loaded game runs, and never answers it; it says so with BkContextUpdated on connect."""

    def client(self, loaded: bool | None) -> LuaDebugClient:
        fake = FakeBg3se(server_loaded=loaded)
        self.addCleanup(fake.close)
        c = LuaDebugClient(port=fake.port, protocol_version=BG3SE_VERSION, connect_timeout=2.0)
        self.addCleanup(c.close)
        c.connect()
        return c

    def test_a_server_eval_without_a_server_state_is_refused_at_once(self):
        c = self.client(loaded=False)
        for _ in range(2):  # the first may be sent before the update arrives: failed when it does
            with self.assertRaisesRegex(LuaDebugError, "runs once a save is loaded") as e:
                c.evaluate("return 1", context="server", timeout=5.0)
            self.assertEqual(str(e.exception), SERVER_UNLOADED)
        self.assertEqual(c.evaluate("return 2", context="client", timeout=2.0), "return 2")
        self.assertIs(c.server_loaded, False)

    def test_a_game_at_the_splash_answers_client_reads_and_refuses_server_ones_at_once(self):
        from bg3ai.game import Game, ServerUnloaded

        fake = FakeBg3se(server_loaded=False)
        self.addCleanup(fake.close)
        g = Game(port=fake.port, pool_max=1)
        self.addCleanup(g.close)
        with self.assertRaises(ServerUnloaded):  # was: "game did not answer" after the whole timeout
            g.eval("return 1", context="server", timeout=5.0)
        self.assertEqual(g.eval("return 2", context="client", timeout=5.0), "return 2")

    def test_a_loaded_server_and_bg3le_are_asked_as_before(self):
        self.assertEqual(self.client(loaded=True).evaluate("return 3", context="server", timeout=2.0), "return 3")
        self.assertEqual(self.client(loaded=None).evaluate("return 4", context="server", timeout=2.0), "return 4")


class Bg3seHandshake(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeBg3se()
        self.addCleanup(self.fake.close)

    def test_default_client_negotiates_version_5(self):
        client = LuaDebugClient(port=self.fake.port, connect_timeout=2.0)
        self.addCleanup(client.close)
        self.assertEqual(client.connect(), BG3SE_VERSION)
        self.assertEqual(self.fake.versions, [4, 5])

    def test_client_asking_5_connects(self):
        client = LuaDebugClient(port=self.fake.port, protocol_version=BG3SE_VERSION, connect_timeout=2.0)
        self.addCleanup(client.close)
        self.assertEqual(client.connect(), BG3SE_VERSION)
        self.assertEqual(client.evaluate("return 1+1", timeout=2.0), "return 1+1")
        self.assertEqual(self.fake.dropped, [])

    def test_one_line_chunk_starting_with_local_is_a_statement(self):
        # game.py multi(): "local R=Mods.BG3AI.BG3AI.rpc return '['..R(...)..']'" (live 2026-12-03: every read tool
        # failed with "unexpected symbol near 'local'" on bg3se, which compiles a non-statement as "return " + code)
        client = LuaDebugClient(port=self.fake.port, protocol_version=BG3SE_VERSION, connect_timeout=2.0)
        self.addCleanup(client.close)
        client.connect()
        code = "local R=Mods.BG3AI.BG3AI.rpc return '['..R('x')..']'"
        self.assertEqual(client.evaluate(code, timeout=2.0), code)

    def test_seq_restarts_on_the_reconnect_after_negotiation(self):
        client = LuaDebugClient(port=self.fake.port, connect_timeout=2.0)
        self.addCleanup(client.close)
        client.connect()
        self.assertEqual(client.evaluate("return 2", timeout=2.0), "return 2")
        self.assertEqual(self.fake.dropped, [])

    def test_concurrent_evaluations_keep_seq_order(self):
        client = LuaDebugClient(port=self.fake.port, protocol_version=BG3SE_VERSION, connect_timeout=2.0)
        self.addCleanup(client.close)
        client.connect()
        results: list[str] = []

        def work(i: int) -> None:
            for j in range(25):
                results.append(client.evaluate(f"return {i * 100 + j}", timeout=5.0))

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.fake.dropped, [])
        self.assertEqual(len(results), 200)

    def test_a_connect_reply_read_before_the_send_returns_still_connects(self):
        # bg3se's connect reply has no reply_seq_no, so it is matched to the connect's seq. The reader thread can
        # dispatch it before _request returns (CI run 48503739190: "no connect response" after 2 s): here _request
        # returns only once the reader has dispatched the reply.
        client = LuaDebugClient(port=self.fake.port, protocol_version=BG3SE_VERSION, connect_timeout=2.0)
        self.addCleanup(client.close)
        dispatched = threading.Event()
        real_dispatch, real_request = client._dispatch, client._request

        def dispatch(msg: dict) -> None:
            real_dispatch(msg)
            dispatched.set()

        def request(payload: bytes, server: bool = False):
            pending = real_request(payload, server)
            dispatched.wait(2.0)
            return pending

        client._dispatch, client._request = dispatch, request
        self.assertEqual(client.connect(), BG3SE_VERSION)


if __name__ == "__main__":
    unittest.main()
