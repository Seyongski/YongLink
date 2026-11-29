import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from tools.claude_adapter import credential, discover, readiness, ClaudeEvents, run, QUALIFIED_HASHES
from tools.execution_manager import run_process
from tools.usage_manager import UsageManager
from tools.ui_bridge import handle

INIT={"type":"system","subtype":"init","session_id":"fixture","model":"claude-fixture","tools":[],"mcp_servers":[]}
DELTA={"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"안녕"}}}
FINAL={"type":"result","subtype":"success","is_error":False,"result":"안녕하세요","usage":{"input_tokens":12,"output_tokens":4,"cache_read_input_tokens":2,"cache_creation_input_tokens":3}}
class ClaudeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.env={"ANTHROPIC_API_KEY":"fixture-secret"}
        self.key,self.slot=credential(self.env)
        self.usage=UsageManager(self.root/"usage.db",collector=lambda _:self.fail("quota probe"))
        self.exe=sys.executable
        with open(self.exe,"rb") as f:self.digest=hashlib.file_digest(f,"sha256").hexdigest()
        self.script=self.root/"fixture.py"
        self.script.write_text("import sys,os,json\nassert sys.stdin.read()=='fixture prompt'\nassert os.environ['ANTHROPIC_API_KEY']=='fixture-secret'\nassert 'CLAUDE_CODE_OAUTH_TOKEN' not in os.environ\nfor e in "+repr([INIT,DELTA,FINAL])+": print(json.dumps(e),flush=True)\n",encoding="utf-8")
    def execute(self,**kwargs):
        def runner(args,stdin,work,timeout,cancel,parser,emit,**kw):
            self.assertIn("--bare",args);self.assertIn("--strict-mcp-config",args);self.assertEqual(args[args.index("--tools")+1],"")
            return run_process([self.exe,str(self.script)],stdin,work,timeout,cancel,parser,emit,**kw)
        opts=dict(approved=True,env=self.env,resolver=lambda _:self.exe,qualified={self.digest},runner=runner,timeout=10)
        opts.update(kwargs)
        return run(self.usage,self.slot,"claude-fixture","fixture prompt",**opts)
    def test_discovery(self):
        def fetch(key,page):
            self.assertEqual(key,self.key)
            return {"data":[{"id":"claude-first","type":"model","display_name":"First"},{"id":"other","type":"model"}],"has_more":True,"last_id":"claude-first"} if not page else {"data":[{"id":"claude-second","type":"model"}],"has_more":False}
        r=discover(self.env,fetch,lambda _:None)
        self.assertEqual([x["id"] for x in r["models"]],["claude-first","claude-second"])
        self.assertFalse(r["execution_enabled"]);self.assertNotIn(self.key,json.dumps(r))
    def test_readiness_and_missing_key(self):
        self.assertFalse(readiness({},lambda _:None)["cli_installed"])
        with self.assertRaises(PermissionError):discover({},lambda *_:self.fail("network"))
    def test_subprocess_and_usage(self):
        events=[];r=self.execute(emit=events.append)
        self.assertEqual(r["status"],"completed")
        self.assertEqual([e["text"] for e in events if e["type"]=="message"],["안녕","안녕하세요"])
        u=r["usage_report"]["usage"];t=u["tokens"]
        self.assertEqual((t["input_tokens"],t["output_tokens"],t["cache_read_tokens"],u["cache_creation_input_tokens"]),(12,4,2,3))
        self.assertIsNone(t["total_tokens"]);self.assertIsNone(t["thinking_tokens"])
        self.assertNotIn(self.key,json.dumps(r));self.assertNotIn("fixture prompt",json.dumps(r))
    def test_live_gate(self):
        self.assertFalse(QUALIFIED_HASHES)
        for kw in ({"approved":False},{"qualified":set()},{"qualified":{"bad"}},{"env":{"ANTHROPIC_API_KEY":"other"}}):
            with self.assertRaises(PermissionError):self.execute(**kw)
    def test_cancel(self):
        c=threading.Event();c.set()
        self.assertEqual(self.execute(cancel=c,runner=lambda *a,**k:self.fail("launch"))["status"],"cancelled")
    def test_fail_closed_events(self):
        for events in ([INIT,{"type":"assistant","message":{"model":"claude-fixture","content":[{"type":"tool_use"}]}},FINAL],[INIT,DELTA],[dict(INIT,tools=["Bash"]),FINAL],[INIT,dict(FINAL,is_error=True)],[INIT,FINAL,FINAL]):
            def runner(args,stdin,work,timeout,cancel,parser,emit,**kw):
                for e in events:parser.feed(e)
                return "completed"
            self.assertEqual(self.execute(runner=runner)["status"],"failed")
    def test_bridge(self):
        with self.assertRaises(PermissionError):handle({"version":1,"action":"claude_models"},usage=self.usage)
        with self.assertRaises(PermissionError):handle({"version":1,"action":"run","provider":"claude-code","accounts":{"claude-code":self.slot},"model":"claude-fixture","prompt":"fixture","approved":True},usage=self.usage)
        self.execute()
        for slot,count in ((self.slot,1),("claude-key-"+"a"*64,0)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                handle({"version":1,"action":"history","providers":["claude-code"],"accounts":{"claude-code":slot}},usage=self.usage)
            self.assertEqual(len(json.loads(out.getvalue())["items"]),count)
        with self.assertRaises(ValueError):handle({"version":1,"action":"refresh","providers":["claude-code"]},usage=self.usage)
