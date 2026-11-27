import contextlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from tools.ui_bridge import handle, read_request, read_controls
from tools.usage_manager import UsageManager
from test_usage_manager import agy, codex

class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.usage=UsageManager(Path(self.tmp.name)/"usage.db",lambda p:codex() if p=="codex" else agy())
    def call(self,req,**kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            handle(dict(version=1,**req),usage=self.usage,**kwargs)
        return [json.loads(line) for line in out.getvalue().splitlines()]
    def test_refresh_latest(self):
        r=self.call({"action":"refresh","force":True})[0]
        self.assertEqual(r["type"],"quotas")
        self.assertEqual(len(r["data"]["codex"]["snapshot"]["buckets"]),2)
        self.assertEqual(self.call({"action":"latest"})[0]["data"]["codex"]["status"],"cached")
    def test_model_list(self):
        with patch("tools.ui_bridge.models",return_value=[{"id":"example","name":"예제"}]):
            r=self.call({"action":"models","provider":"codex"})
        self.assertEqual(r[0]["items"][0]["name"],"예제")
    def test_reject_unapproved(self):
        with self.assertRaises(PermissionError):self.call({"action":"run"})
    def test_invalid_version(self):
        with self.assertRaises(ValueError):handle({"version":2},usage=self.usage)
    def test_run_cancellation_and_events(self):
        cancel=threading.Event()
        cancel.set()
        class Fake:
            def run(self,provider,account,model,prompt,workspace,**kw):
                assert prompt=="안녕하세요"
                assert kw["cancel"] is cancel and kw["approved"] is True
                kw["emit"]({"type":"status","status":"cancelled"})
                return {"provider":provider,"status":"cancelled"}
        r=self.call({"action":"run","provider":"antigravity-cli","model":"example","prompt":"안녕하세요","workspace":".","approved":True},execution=Fake(),cancel=cancel)
        self.assertEqual([x["type"] for x in r],["execution","report"])
        self.assertNotIn("안녕하세요",json.dumps(r,ensure_ascii=False))
    def test_history_empty(self):
        self.assertEqual(self.call({"action":"history"})[0]["items"],[])
    def test_early_cancel_same_pipe_chunk(self):
        raw=b'{"version":1,"action":"run"}\n{"action":"cancel"}\n'
        req,pending=read_request(io.BytesIO(raw).read)
        self.assertEqual(req["action"],"run")
        self.assertIn(b"cancel",pending)
        cancel=threading.Event()
        def read(_):
            self.assertTrue(cancel.is_set())
            return b""
        read_controls(read,pending,cancel)
        self.assertTrue(cancel.is_set())
    def test_empty_connections_no_probe(self):
        self.usage.collector=lambda _:self.fail("unexpected probe")
        r=self.call({"action":"refresh","providers":[],"force":True})
        self.assertEqual(r[0]["data"],{})
        self.assertEqual(self.call({"action":"history","providers":[]})[0]["items"],[])
    def test_selected_provider_only(self):
        seen=[]
        self.usage.collector=lambda p:seen.append(p) or codex()
        result=self.call({"action":"refresh","providers":["codex"],"force":True})[0]["data"]
        self.assertEqual(seen,["codex"])
        self.assertEqual(list(result),["codex"])
    def test_invalid_provider_filter(self):
        for values in [["claude-code"],["codex","codex"],"codex"]:
            with self.assertRaises(ValueError):self.call({"action":"refresh","providers":values})
    def test_cli_detection_no_auth_or_quota(self):
        self.usage.collector=lambda _:self.fail("unexpected quota probe")
        with patch("tools.ui_bridge.resolve_codex",return_value="codex.exe"),patch("tools.ui_bridge.resolve_agy",return_value=None):
            self.assertEqual(self.call({"action":"detect_cli"})[0],{"type":"cli_status","data":{"codex":{"installed":True},"antigravity-cli":{"installed":False}}})
