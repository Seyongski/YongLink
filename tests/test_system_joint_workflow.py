"""Offline joint contract test. All edits, accounts, quota, approval and
provider responses are fixed trusted fixtures; no real AI or guest execution.
The adapter here is test-only, not an OS sandbox or a production orchestrator.
"""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.ai_scheduler import Slot, Work
from tools.execution_queue import ExecutionQueue, request_digest, run_one
from tools.execution_manager import ExecutionManager
from tools.system_graph_fixture import _Memory
from tools.t019_development import Agent, Task, Controller, Receipt, digest
from tools.t019_candidates import propose, stage, verify
from tools.t020_scheduler import Ledger, fingerprint
from tools.tool_broker import McpManager, ToolBroker, sha
from tools.usage_manager import UsageManager
from tools.worktree_review import git
from test_usage_manager import codex, agy

ORIGINAL=b"def value():\n    return 1\n"
EXPECTED=b"def value():\n    return 2\n"
TEST=b"from calc import value\nimport unittest\nclass Check(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(value(),2)\n"
SCRIPT="import pathlib,sys,unittest; p=pathlib.Path.cwd(); sys.path.insert(0,str(p)); compile((p/'calc.py').read_bytes(),'calc.py','exec'); r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover(str(p),pattern='test_calc.py')); sys.exit(0 if r.testsRun==1 and r.wasSuccessful() else 1)"

class JointWorkflow(unittest.TestCase):
    def test_new_queue_ledger_controller_mcp_and_candidate(self):
        with tempfile.TemporaryDirectory(prefix="YongLink-joint-fixture-") as tmp:
            root=Path(tmp).resolve()
            repo=root/"project";repo.mkdir()
            git(repo,"init","-b","feature/fixture")
            git(repo,"config","core.autocrlf","false")
            (repo/"calc.py").write_bytes(ORIGINAL)
            (repo/"test_calc.py").write_bytes(TEST)
            git(repo,"add","calc.py","test_calc.py")
            git(repo,"-c","user.name=Fixture","-c","user.email=fixture@local.invalid","commit","-m","fixture base")
            base=git(repo,"rev-parse","HEAD").decode().strip()
            paths=("calc.py",)
            q=ExecutionQueue(root/"execution-queue.sqlite3")
            usage=UsageManager(root/"usage.sqlite3",lambda p:codex() if p=="codex" else agy())
            calls=[]
            def runner(args,stdin,workspace,timeout,cancel,parser,emit):
                calls.append(parser.provider)
                if parser.provider=="codex":
                    emit(parser.feed({"type":"turn.completed","usage":{"input_tokens":3,"output_tokens":2}}))
                else:
                    emit(parser.feed({"event":"result","result":{"status":"SUCCESS","response":"fixture review","usage":{"total_tokens":5}}}))
                return "completed"
            manager=ExecutionManager(usage,runner,lambda *a:None)
            slots=(Slot("writer","codex","fixture-a","fixture-model","p1","requests"),
                   Slot("reviewer","antigravity-cli","fixture-b","fixture-model","p2","requests"))
            clock=2000000000
            ledger=Ledger(root/"t020-reservations.sqlite3",slots,{"requests":2},create=True,clock=lambda:clock)
            def stamp(t):return datetime.fromtimestamp(t,timezone.utc).isoformat()
            for s in slots:
                obs={"status":"fresh","snapshot":{"provider":s.provider,"account":s.account,"snapshot_id":1,
                     "observed_at":stamp(clock),"buckets":[{"pool":"synthetic","window":"primary","window_minutes":5,
                     "remaining":5,"metric":"requests","reset_at":stamp(clock+300)}]}}
                self.assertTrue(ledger.ingest(s.pool,obs))
            # Actual bounded stdio transport + broker; static synthetic response.
            m=McpManager();b=ToolBroker(m);m.connect_fixture("fixture",approved=True)
            try:
                args={"path":"calc.py"}
                pre=b.preview("fixture-job","fixture","read",args,repo)
                grant=b.authorize("fixture-job","fixture","read",args,repo,expected_sha256=sha(pre),approved=True)
                self.assertEqual(b.invoke(grant,"fixture-job","fixture","read",args,repo)["trust"],"untrusted_tool_data")
                with self.assertRaises(PermissionError):b.invoke(grant,"fixture-job","fixture","read",args,repo)
            finally:
                b.revoke(server="fixture");m.disconnect("fixture")
            self.assertFalse(m.catalog())
            requests={stage_name:dict(provider=s.provider,account=s.account,model=s.model,prompt="synthetic "+stage_name,workspace=str(repo),timeout=30)
                      for stage_name,s in zip(("implement","review"),slots)}
            request_set=digest({k:request_digest(v) for k,v in requests.items()})
            testcase=self
            class Adapter:
                def __init__(self):self.res={};self.candidate=None;self.patch=None;self.tested=None
                def reserve(self,p,attempt):
                    testcase.assertEqual(p["request_sha256"],request_set)
                    r=requests[p["stage"]];rd=request_digest(r)
                    testcase.assertEqual(p["agent"],{k:r[k] for k in ("provider","account","model")})
                    slot="writer" if p["stage"]=="implement" else "reviewer"
                    w=Work(attempt,0,"requests",1,(slot,),2)
                    spec={"work":asdict(w),"request_sha256":rd,"not_before":0}
                    ledger.submit(w,rd,expected_sha256=fingerprint(spec),approved=True)
                    plan=ledger.preview()
                    testcase.assertEqual(plan["job"],attempt)
                    tok,plan=ledger.reserve(expected_sha256=fingerprint(plan),approved=True)
                    reservation=digest(tok)
                    self.res[attempt]=dict(token=tok,plan=plan,request=r,rd=rd,reservation=reservation)
                    return reservation
                def execute(self,p,attempt,reservation):
                    rec=self.res[attempt];testcase.assertEqual(rec["reservation"],reservation)
                    req=rec["request"]
                    q.enqueue(attempt,rec["rd"],job_id=attempt,approved=True)
                    class BoundManager:
                        def run(_,provider,account,model,prompt,workspace,**kw):
                            testcase.assertEqual(request_digest(dict(provider=provider,account=account,model=model,prompt=prompt,workspace=workspace,timeout=kw["timeout"])),rec["rd"])
                            eid=kw["job_id"]
                            testcase.assertEqual(q.get(attempt)["execution_id"],eid)
                            ledger.start(attempt,rec["token"],execution_id=eid,request_sha256=rec["rd"],
                                         expected_sha256=fingerprint(rec["plan"]),approved=True)
                            return manager.run(provider,account,model,prompt,workspace,**kw)
                    row=run_one(q,attempt,req,BoundManager(),approved=True)
                    testcase.assertEqual(row["state"],"completed")
                    testcase.assertEqual(manager.get(row["execution_id"])["usage_id"],row["usage_id"])
                    rec["row"]=row
                    evidence=digest({"execution":row["execution_id"],"usage":row["usage_id"],"fixture":True})
                    if p["stage"]=="implement":
                        self.patch=propose(repo,"feature/fixture",base,paths,[{"path":"calc.py","old":"return 1","new":"return 2"}])
                        return Receipt(True,evidence,proposal=self.patch["sha256"],usage_id=row["usage_id"])
                    self.check_candidate()
                    return Receipt(True,evidence,candidate=self.candidate["sha256"],worktree_ref=self.ref,usage_id=row["usage_id"])
                def release(self,reservation,attempt):
                    rec=self.res[attempt];testcase.assertEqual(rec["reservation"],reservation)
                    row=rec["row"];testcase.assertEqual(q.get(attempt)["state"],"completed")
                    # Verified test-only runner is synchronous; no real provider child exists.
                    ledger.finish(attempt,rec["token"],execution_id=row["execution_id"],status="completed",
                                  confirmed_no_worker=True,usage_id=row["usage_id"])
                def stage(self,p,attempt):
                    self.candidate=stage(repo,"feature/fixture",base,paths,self.patch["patch"],
                                         expected_patch=self.patch["sha256"],candidate_root=root)
                    self.wt=Path(self.candidate["candidate"])
                    self.ref=digest(str(self.wt))
                    self.check_candidate()
                    return Receipt(True,digest("fixture stage"),candidate=self.candidate["sha256"],
                                   proposal=self.patch["sha256"],worktree_ref=self.ref)
                def check_candidate(self):
                    verify(repo,"feature/fixture",base,paths,self.wt,self.candidate["sha256"])
                    testcase.assertEqual((repo/"calc.py").read_bytes(),ORIGINAL)
                    testcase.assertEqual((self.wt/"calc.py").read_bytes(),EXPECTED)
                    testcase.assertEqual((self.wt/"test_calc.py").read_bytes(),TEST)
                def sandbox_ready(self,p):
                    # Only the exact authored fixture may run in this test.
                    # NOT evidence of OS isolation; never enable live execution.
                    self.check_candidate()
                    return True
                def test(self,p,attempt):
                    self.check_candidate()
                    result=subprocess.run([sys.executable,"-I","-B","-c",SCRIPT],cwd=self.wt,
                                          stdin=subprocess.DEVNULL,capture_output=True,timeout=30)
                    testcase.assertEqual(result.returncode,0,result.stderr.decode(errors="replace"))
                    self.tested=self.candidate["sha256"]
                    return Receipt(True,digest(result.stderr.hex()),candidate=self.tested,worktree_ref=self.ref)
                def merge(self,p,attempt):
                    self.check_candidate()
                    testcase.assertEqual(self.tested,self.candidate["sha256"])
                    # Real local FF-only merge of trusted authored fixture only.
                    git(self.wt,"add","calc.py")
                    git(self.wt,"-c","user.name=Fixture","-c","user.email=fixture@local.invalid","commit","-m","approved fixture change")
                    head=git(self.wt,"rev-parse","HEAD").decode().strip()
                    git(repo,"merge","--ff-only",head)
                    testcase.assertEqual((repo/"calc.py").read_bytes(),EXPECTED)
                    return Receipt(True,digest(head),candidate=self.tested,worktree_ref=self.ref)
                def cancel(self,attempt):raise AssertionError("unexpected cancel")
            a=Adapter()
            task=Task("one",(),paths,Agent(slots[0].provider,slots[0].account,slots[0].model),
                      Agent(slots[1].provider,slots[1].account,slots[1].model),request_set)
            g=Controller.create(_Memory(),a,[task],repo_ref=digest("joint fixture"),branch="feature/fixture",
                                base=base,profile="python",attempt_limit=5)
            try:
                with patch("tools.execution_manager.resolve_codex",return_value="fixture-codex.exe"),patch("tools.execution_manager.resolve_agy",return_value="fixture-agy.exe"):
                    for name in ("implement","stage","review","test","merge"):
                        preview=g.preview("one",name)
                        with self.assertRaises(PermissionError):
                            g.run("one",name,approved_digest="0"*64)
                        if name=="review":self.assertNotIn(("one","merge"),g.ready())
                        g.run("one",name,approved_digest=digest(preview))
                self.assertTrue(g.status()["merged"])
                self.assertEqual(calls,["codex","antigravity-cli"])
                self.assertEqual(ledger.status()["budget_remaining"],{"requests":0})
                self.assertEqual([r["state"] for r in ledger.status()["jobs"]],["completed","completed"])
                self.assertEqual(len(q.list_jobs()),2)
                self.assertTrue(all(r["state"]=="completed" for r in q.list_jobs()))
                self.assertIsNone(ledger.preview())
            finally:
                if a.candidate is not None:git(repo,"worktree","remove","--force",str(a.wt))
