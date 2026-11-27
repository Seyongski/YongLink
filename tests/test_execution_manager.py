import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import sys
from tools.execution_manager import ExecutionManager, EventParser, build_command, run_process
from tools.usage_manager import UsageManager
from test_usage_manager import agy, codex

class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.usage=UsageManager(self.root/"usage.sqlite3",lambda p: codex() if p=="codex" else agy())
        self.calls=0
        self.events=[]
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            self.calls+=1
            event={"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":4,"cached_input_tokens":2}}
            if parser.provider=="antigravity-cli":
                event={"event":"result","result":{"status":"SUCCESS","response":"OK","usage":{"input_tokens":12,"output_tokens":4,"thinking_tokens":3,"cache_read_tokens":1,"total_tokens":19}}}
            emit(parser.feed(event))
            return "completed"
        self.manager=ExecutionManager(self.usage,runner,lambda *a:None)
        self.patch=patch("tools.execution_manager.resolve_agy",return_value="agy.exe")
        self.patch.start(); self.addCleanup(self.patch.stop)
        self.patch2=patch("tools.execution_manager.resolve_codex",return_value="codex.exe")
        self.patch2.start(); self.addCleanup(self.patch2.stop)
    def run_job(self,provider="codex",**kwargs):
        return self.manager.run(provider,"local",None,"reply OK",self.root,approved=True,emit=self.events.append,**kwargs)
    def test_codex_report(self):
        r=self.run_job()
        self.assertEqual(r["status"],"completed")
        self.assertEqual(r["usage_report"]["usage"]["tokens"]["cache_read_tokens"],2)
        self.assertIsNone(r["usage_report"]["usage"]["tokens"]["thinking_tokens"])
        self.assertEqual([e["status"] for e in self.events if e["type"]=="status"],["queued","running","finalizing","completed"])
    def test_ants_report(self):
        r=self.run_job("antigravity-cli")
        self.assertEqual(r["usage_report"]["usage"]["tokens"]["thinking_tokens"],3)
        self.assertEqual(r["provider"],"antigravity-cli")
    def test_approval(self):
        with self.assertRaises(PermissionError): self.manager.run("codex","local",None,"hi",self.root)
        self.assertEqual(self.calls,0)
    def test_idempotent(self):
        self.run_job(job_id="job-one")
        with self.assertRaises(RuntimeError): self.run_job(job_id="job-one")
        self.assertEqual(self.calls,1)
    def test_cancel_before(self):
        c=threading.Event(); c.set()
        self.assertEqual(self.run_job(cancel=c)["status"],"cancelled")
        self.assertEqual(self.calls,0)
    def test_single_active_and_recovery(self):
        with self.usage.db() as c:
            c.execute("INSERT INTO execution_jobs(id,provider,account,status,created_at,updated_at) VALUES('old','codex','local','running','x','x')")
        with self.assertRaises(RuntimeError): self.run_job()
        with self.assertRaises(PermissionError): self.manager.recover_interrupted()
        self.assertEqual(self.manager.recover_interrupted(confirmed_no_worker=True),1)
        self.assertEqual(self.manager.get("old")["error"],"interrupted_no_retry")
        self.assertEqual(self.run_job()["status"],"completed")
    def test_quota_unavailable(self):
        self.usage.collector=lambda _:{"status":"error"}
        r=self.run_job()
        self.assertEqual(r["error"],"quota_preflight_unavailable")
        self.assertEqual(self.calls,0)
    def test_runner_error(self):
        def fail(*args): raise RuntimeError("private")
        self.manager.runner=fail
        r=self.run_job()
        self.assertEqual(r["status"],"failed")
        self.assertEqual(r["usage_report"]["status"],"failed")
        self.assertNotIn("private",json.dumps(r))
    def test_safe_arguments(self):
        args,stdin=build_command("codex","gpt-6","hello",self.root,30,codex="codex.exe")
        self.assertIn("read-only",args); self.assertEqual(stdin,"hello")
        args,stdin=build_command("antigravity-cli","model","--dangerously-skip-permissions",self.root,30,agy="agy.exe")
        self.assertEqual(args[-1],"--print=--dangerously-skip-permissions")
        self.assertIn("--sandbox",args)
        with self.assertRaises(ValueError): build_command("codex","--bad","hi",self.root,30,codex="codex.exe")
    def test_parser_ignores_thinking(self):
        p=EventParser("antigravity-cli",None)
        self.assertIsNone(p.feed({"event":"thinking","text":"private"}))
        p.feed({"event":"result","result":{"status":"ERROR"}})
        self.assertTrue(p.failed)
    def test_real_subprocess_json(self):
        p=EventParser("codex",None)
        script="import json; print(json.dumps({'type':'turn.completed','usage':{'input_tokens':3}}),flush=True)"
        self.assertEqual(run_process([sys.executable,"-c",script],None,str(self.root),5,threading.Event(),p,lambda _:None),"completed")
        self.assertEqual(p.final["tokens"]["input_tokens"],3)
    def test_real_subprocess_cancel(self):
        p=EventParser("codex",None)
        c=threading.Event()
        timer=threading.Timer(.3,c.set); timer.start()
        try:
            self.assertEqual(run_process([sys.executable,"-c","import time; time.sleep(30)"],None,str(self.root),5,c,p,lambda _:None),"cancelled")
        finally: timer.cancel()
    def test_real_subprocess_missing_final(self):
        p=EventParser("codex",None)
        self.assertEqual(run_process([sys.executable,"-c","print('not JSON')"],None,str(self.root),5,threading.Event(),p,lambda _:None),"failed")
    def test_real_subprocess_timeout(self):
        p=EventParser("codex",None)
        self.assertEqual(run_process([sys.executable,"-c","import time; time.sleep(30)"],None,str(self.root),1,threading.Event(),p,lambda _:None),"failed")
