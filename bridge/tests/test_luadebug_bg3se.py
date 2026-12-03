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

from bg3ai.luadebug import LuaDebugClient, _bytes_field, _fields, _first, _uint_field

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

    def __init__(self) -> None:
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
                elif 7 in msg:  # DbgEvaluate
                    ev = _fields(_b(msg, 7))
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


if __name__ == "__main__":
    unittest.main()
