import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools.gemini_adapter import credential, discover, GeminiEvents, run, QUALIFIED_VERSIONS
from tools.ui_bridge import handle
from tools.usage_manager import UsageManager

class GeminiAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.env={"GEMINI_API_KEY":"fixture-secret"}
        self.key,self.slot=credential(self.env)
        self.usage=UsageManager(self.root/"usage.db",collector=lambda _:self.fail("unexpected quota probe"))
        self.fixture=self.root/"fixture.py"
        self.fixture.write_text(
            "import json,sys,os\n"
            "prompt=sys.stdin.read()\n"
            "assert os.environ['GEMINI_API_KEY']=='fixture-secret'\n"
            "assert 'OPENAI_API_KEY' not in os.environ and 'GOOGLE_API_KEY' not in os.environ\n"
            "assert 'previous context' in prompt\n"
            "assert not os.path.exists('.gemini')\n"
            "for e in "+repr([
                {"type":"init","session_id":"fixture","model":"gemini-fixture"},
                {"type":"message","role":"user","content":"do not display"},
                {"type":"message","role":"assistant","content":"안녕","delta":True},
                {"type":"message","role":"assistant","content":"하세요","delta":True},
                {"type":"result","status":"success","stats":{"input_tokens":12,"output_tokens":4,"cached":2,"total_tokens":16,"tool_calls":0}},
            ])+": print(json.dumps(e),flush=True)\n",encoding="utf-8")
        self.resolve=lambda env:(sys.executable,str(self.fixture),"fixture")
    def run_fixture(self,**kwargs):
        opts=dict(approved=True,resolver=self.resolve,environ=self.env,qualified={"fixture"},timeout=10)
        opts.update(kwargs)
        return run(self.usage,self.slot,"gemini-fixture","previous context\nnew request",**opts)
    def test_models_auth_pagination_filter(self):
        def fetch(key,page):
            self.assertEqual(key,self.key)
            return {"models":[{"name":"models/gemini-fixture","displayName":"Fixture","supportedGenerationMethods":["generateContent"]},
                {"name":"models/embedding-001","supportedGenerationMethods":["embedContent"]}],"nextPageToken":"next"} if not page else {"models":[{"name":"models/gemini-second","supportedGenerationMethods":["generateContent"]}]}
        r=discover(self.env,fetch,self.resolve)
        self.assertEqual(r["account"],self.slot)
        self.assertEqual([x["id"] for x in r["models"]],["gemini-fixture","gemini-second"])
        self.assertFalse(r["execution_enabled"])
        self.assertNotIn(self.key,json.dumps(r))
    def test_missing_key_and_cli(self):
        with self.assertRaises(PermissionError):discover({},lambda *_:self.fail("network"),self.resolve)
        with self.assertRaises(FileNotFoundError):discover(self.env,lambda *_:self.fail("network"),lambda _:(None,None,None))
    def test_real_fixture_subprocess_and_tokens(self):
        events=[]
        r=self.run_fixture(emit=events.append)
        self.assertEqual(r["status"],"completed")
        self.assertEqual([e["text"] for e in events if e["type"]=="message"][-1],"안녕하세요")
        t=r["usage_report"]
        self.assertEqual(t["usage"]["tokens"]["input_tokens"],12)
        self.assertEqual(t["usage"]["tokens"]["cache_read_tokens"],2)
        self.assertEqual(t["usage"]["tokens"]["total_tokens"],16)
        self.assertIsNone(t["usage"]["tokens"]["thinking_tokens"])
        self.assertEqual(t["report"]["quota_deltas"],[])
        self.assertIsNone(t["before_id"]);self.assertIsNone(t["after_id"])
        self.assertNotIn("previous context",json.dumps(t))
        self.assertNotIn(self.key,json.dumps(t))
    def test_live_gate_and_approval(self):
        self.assertFalse(QUALIFIED_VERSIONS)
        with self.assertRaises(PermissionError):self.run_fixture(qualified=QUALIFIED_VERSIONS)
        with self.assertRaises(PermissionError):self.run_fixture(approved=False)
        with self.assertRaises(PermissionError):self.run_fixture(environ={"GEMINI_API_KEY":"different-fixture"})
    def test_cancel_no_launch(self):
        cancel=threading.Event();cancel.set()
        r=self.run_fixture(cancel=cancel,runner=lambda *a,**k:self.fail("unexpected launch"))
        self.assertEqual(r["status"],"cancelled")
        self.assertIsNone(r["usage_report"]["usage"]["tokens"]["total_tokens"])
    def test_tool_events_and_incomplete_rejected(self):
        for events in ([{"type":"init","session_id":"fixture"},{"type":"tool_use"},{"type":"result","status":"success","stats":{"tool_calls":1}}],
                       [{"type":"init","session_id":"fixture"},{"type":"message","role":"assistant","content":"partial","delta":True}]):
            def runner(args,stdin,work,timeout,cancel,parser,emit,**kw):
                for e in events:
                    v=parser.feed(e)
                    if v:emit(v)
                return "completed"
            self.assertEqual(self.run_fixture(runner=runner)["status"],"failed")
    def test_missing_usage_is_null(self):
        p=GeminiEvents("gemini-fixture")
        p.feed({"type":"init","session_id":"fixture"})
        p.feed({"type":"result","status":"success"})
        self.assertFalse(p.failed)
        self.assertTrue(all(v is None for v in p.final["tokens"].values()))
    def test_api_model_ipc_approval_and_history_isolation(self):
        with self.assertRaises(PermissionError):handle({"version":1,"action":"gemini_models"},usage=self.usage)
        with patch("tools.gemini_adapter.discover",return_value={"account":self.slot,"models":[],"execution_enabled":False}):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                handle({"version":1,"action":"gemini_models","approved":True},usage=self.usage)
            self.assertEqual(json.loads(out.getvalue())["type"],"gemini_models")
        self.run_fixture()
        for slot,count in ((self.slot,1),("gemini-key-"+"f"*64,0)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                handle({"version":1,"action":"history","accounts":{"gemini-cli":slot},"providers":["gemini-cli"]},usage=self.usage)
            self.assertEqual(len(json.loads(out.getvalue())["items"]),count)
        with self.assertRaises(ValueError):handle({"version":1,"action":"refresh","providers":["gemini-cli"]},usage=self.usage)
    def test_bridge_run_blocks_unqualified(self):
        with patch("tools.gemini_adapter.resolve",self.resolve):
            with self.assertRaises(PermissionError):
                handle({"version":1,"action":"run","provider":"gemini-cli","accounts":{"gemini-cli":self.slot},"model":"gemini-fixture","prompt":"test","approved":True},usage=self.usage)
