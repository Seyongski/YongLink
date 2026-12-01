"""No live servers, credentials or user workspaces. Phase B only."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools.t018_mcp import (Cancelled, MAX_FRAME, McpClient, ProtocolError,
                            RpcError, VERSION, decode, encode)
from tools.tool_broker import McpManager, ToolBroker, ToolSpec, sha


def result(rid, value):
    return encode({"jsonrpc": "2.0", "id": rid, "result": value})


def init(version=VERSION):
    return result(1, {"protocolVersion": version, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fixture", "version": "1"}})


def catalog(rid=2, cursor=None):
    page = {"tools": [{"name": "read", "inputSchema": {"type": "object"}}]}
    if cursor is not None:
        page["nextCursor"] = cursor
    return result(rid, page)


class FakeTransport:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.sent = []
        self.closed = False

    def send(self, data, deadline, cancel=None):
        self.sent.append(json.loads(data))

    def receive(self, deadline, cancel=None):
        frame = next(self.frames)
        if isinstance(frame, BaseException):
            raise frame
        return frame

    def close(self):
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def client(self, *frames):
        transport = FakeTransport(frames)
        client = McpClient(transport)
        self.addCleanup(client.close)
        return client, transport

    def test_handshake_pagination_call(self):
        c, t = self.client(init(), catalog(cursor="more"),
            result(3, {"tools": [{"name": "other", "inputSchema": {"type": "object"}}]}),
            result(4, {"content": [{"type": "text", "text": "fixture"}]}))
        self.assertEqual(c.list_tools(), ["read", "other"])
        self.assertEqual(c.call_tool("read", {"path": "x"})["content"][0]["text"], "fixture")
        self.assertEqual([m["method"] for m in t.sent],
                         ["initialize", "notifications/initialized", "tools/list", "tools/list", "tools/call"])
        self.assertEqual(t.sent[3]["params"], {"cursor": "more"})
        self.assertNotIn("id", t.sent[1])
        self.assertEqual(t.sent[0]["params"]["capabilities"], {})

    def test_version_mismatch(self):
        c, t = self.client(init("2026-07-28"))
        with self.assertRaises(ProtocolError):
            c.list_tools()
        self.assertTrue(t.closed)

    def test_frame_rejection(self):
        for frame in (b'{}\n', b'{"jsonrpc":"2.0","id":1,"id":2}\n',
                      b'{"jsonrpc":"2.0","n":NaN}\n', b'{"jsonrpc":"2.0","n":1e999}\n',
                      b'\xff\n', b'x' * MAX_FRAME + b'\n', b'{"jsonrpc":"2.0"}'):
            with self.subTest(frame=frame[:30]), self.assertRaises(ProtocolError):
                decode(frame)

    def test_invalid_response_and_result(self):
        for frame in (result(99, {}), result(3, {"content": "bad"}),
                      result(3, {"content": [], "isError": "yes"})):
            c, t = self.client(init(), catalog(), frame)
            c.list_tools()
            with self.assertRaises(ProtocolError):
                c.call_tool("read", {})
            self.assertTrue(t.closed)

    def test_rpc_and_tool_error_separate(self):
        c, t = self.client(init(), catalog(),
            encode({"jsonrpc": "2.0", "id": 3, "error": {"code": -32602, "message": "private"}}),
            result(4, {"content": [], "isError": True}))
        c.list_tools()
        with self.assertRaises(RpcError) as cm:
            c.call_tool("read", {})
        self.assertNotIn("private", str(cm.exception))
        self.assertEqual(cm.exception.code, -32602)
        self.assertFalse(t.closed)
        self.assertTrue(c.call_tool("read", {})["isError"])

    def test_timeout_and_cancel(self):
        for error in (TimeoutError("fixture"), Cancelled("fixture")):
            c, t = self.client(init(), catalog(), error)
            c.list_tools()
            with self.assertRaises(type(error)):
                c.call_tool("read", {})
            self.assertEqual(t.sent[-1]["method"], "notifications/cancelled")
            self.assertEqual(t.sent[-1]["params"]["requestId"], 3)
            self.assertTrue(t.closed)

    def test_initialize_timeout_no_cancel_notification(self):
        c, t = self.client(TimeoutError("fixture"))
        with self.assertRaises(TimeoutError):
            c.list_tools()
        self.assertEqual(len(t.sent), 1)
        self.assertTrue(t.closed)

    def test_server_requests_denied_and_ping(self):
        request = lambda rid, method: encode({"jsonrpc": "2.0", "id": rid, "method": method})
        c, t = self.client(init(), catalog(), request("s", "sampling/createMessage"),
                           request("p", "ping"), result(3, {"content": []}))
        c.list_tools()
        c.call_tool("read", {})
        self.assertEqual(t.sent[-2]["error"]["code"], -32601)
        self.assertEqual(t.sent[-1]["result"], {})

    def test_changed_catalog_requires_reconnect(self):
        c, t = self.client(init(), catalog(),
            encode({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}))
        c.list_tools()
        with self.assertRaises(ProtocolError):
            c.call_tool("read", {})
        self.assertTrue(t.closed)

    def test_duplicate_catalog(self):
        c, t = self.client(init(), catalog(cursor="again"), catalog(3))
        with self.assertRaises(ProtocolError):
            c.list_tools()
        self.assertTrue(t.closed)


class BrokerProtocolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "a.txt").write_text("fixture", encoding="utf-8")
        self.m = McpManager()
        self.b = ToolBroker(self.m)
        self.t = FakeTransport([init(), catalog(), result(3, {"content": []})])
        self.m.connect("fixture", McpClient(self.t), [ToolSpec("read", "read_file")], approved=True)
        self.addCleanup(self.m.disconnect, "fixture")
        self.args = {"path": "a.txt"}

    def grant(self, job="job"):
        p = self.b.preview(job, "fixture", "read", self.args, self.root)
        return self.b.authorize(job, "fixture", "read", self.args, self.root,
                                expected_sha256=sha(p), approved=True)

    def invoke(self, token, job="job", **kwargs):
        return self.b.invoke(token, job, "fixture", "read", self.args, self.root, **kwargs)

    def test_broker_rpc_and_revocation(self):
        first, second = self.grant(), self.grant("other")
        self.b.revoke(job="job")
        with self.assertRaises(PermissionError):
            self.invoke(first)
        self.assertEqual(self.invoke(second, "other")["trust"], "untrusted_tool_data")
        self.assertEqual(len(self.t.sent), 4)

    def test_expired_and_pre_cancelled(self):
        with patch("tools.tool_broker.time.monotonic", return_value=1):
            token = self.grant()
        with patch("tools.tool_broker.time.monotonic", return_value=122):
            with self.assertRaises(PermissionError):
                self.invoke(token)
        event = threading.Event()
        event.set()
        with self.assertRaises(PermissionError):
            self.invoke(self.grant(), cancel=event)
        self.assertEqual(len(self.t.sent), 3)

    def test_separate_effects(self):
        for effect in ("write_file", "terminal", "network"):
            with self.assertRaises(PermissionError):
                self.m.connect("blocked", McpClient(FakeTransport([])),
                               [ToolSpec("x", effect)], approved=True)
            self.assertEqual(self.m.permissions()[effect], "blocked_os_isolation_unverified")

    def test_path_devices_and_hardlink(self):
        for path in ("NUL.txt", "COM1", "a.txt:stream", "a.txt\x00", "../a.txt", "a.txt."):
            with self.assertRaises(PermissionError):
                self.b.preview("job", "fixture", "read", {"path": path}, self.root)
        try:
            os.link(self.root / "a.txt", self.root / "alias.txt")
        except OSError:
            self.skipTest("fixture filesystem lacks hardlinks")
        with self.assertRaises(PermissionError):
            self.b.preview("job", "fixture", "read", self.args, self.root)

    def test_disconnect_revokes_generation(self):
        token = self.grant()
        self.m.disconnect("fixture")
        with self.assertRaises(PermissionError):
            self.invoke(token)
        self.assertTrue(self.t.closed)

    def test_active_revoke(self):
        entered, release = threading.Event(), threading.Event()
        base = self.t.receive
        def receive(deadline, cancel=None):
            entered.set()
            if not release.wait(2):
                raise TimeoutError("fixture synchronization")
            if cancel.is_set():
                raise Cancelled("fixture")
            return base(deadline, cancel)
        self.t.receive = receive
        errors = []
        token = self.grant()
        def run():
            try:
                self.invoke(token)
            except Exception as e:
                errors.append(e)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.b.revoke(job="job")
        finally:
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertTrue(self.t.closed)
        self.assertEqual(self.m.catalog(), [])


@unittest.skipUnless(os.name == "nt", "Windows fixed fixture")
class StdioFixtureTests(unittest.TestCase):
    def test_real_stdio_fixture_lifecycle(self):
        m = McpManager()
        with self.assertRaises(PermissionError):
            m.connect_fixture("fixture")
        m.connect_fixture("fixture", approved=True)
        self.addCleanup(m.disconnect, "fixture")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.txt").write_text("not sent", encoding="utf-8")
            b = ToolBroker(m)
            args = {"path": "a.txt"}
            p = b.preview("job", "fixture", "read", args, root)
            token = b.authorize("job", "fixture", "read", args, root,
                                expected_sha256=sha(p), approved=True)
            out = b.invoke(token, "job", "fixture", "read", args, root)
            self.assertEqual(out["result"]["content"][0]["text"], "synthetic fixture only")
        m.disconnect("fixture")
        self.assertEqual(m.catalog(), [])
