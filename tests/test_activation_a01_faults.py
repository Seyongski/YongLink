"""Disposable Windows SQLite/DPAPI/process integration. No live AI or user DB."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from tools.activation_a01_host import RuntimeHost
from tools.activation_a01_authority import Authority
from tools.t023_wiring import Attempt, Blocked, Journal, STEPS
from tools.execution_queue import request_digest, ExecutionQueue
from tools.t023_wiring_peers import bound_request_digest

CHILD = """
import sys, os
from pathlib import Path
from types import SimpleNamespace
from tools.activation_a01_host import RuntimeHost
root=Path(sys.argv[1])
h=RuntimeHost(root,None,None,SimpleNamespace(usage=SimpleNamespace(path=root/'usage.db')),None)
h.initialize()
h.authority.set_enabled(True,0)
owner=h.authority.acquire({'route':'manual-fixture'})
h.authority.put_result('fixture',{'text':'protected-terminal'})
print('READY',flush=True)
sys.stdin.read()
"""
FAULT = """
import sys, os, json
from pathlib import Path
from tools.t023_wiring import Attempt, Journal, STEPS
root=Path(sys.argv[1]); phase=sys.argv[2]; boundary=sys.argv[3]
a=Attempt('p','g','t','plan','a','a'*64)
class Ports:
 def authorized(self,a): return True
 def ready(self): return [a]
 def reconcile_global(self): return True
 def __getattr__(self,name):
  def effect(attempt,links):
   if name==phase and boundary=='intent': os._exit(73)
   r=dict(links,attempt_id=a.attempt_id,request_sha=a.request_sha,process_absent=True)
   r.update({k:'fixture-'+k for k in dict(STEPS)[name]})
   if name=='execute': r.update(kind='execution',terminal_state='completed',execution_id=links['prepared_execution_id'])
   with (root/(name+'.json')).open('x') as f:
    json.dump(r,f); f.flush(); os.fsync(f.fileno())
   if name==phase and boundary=='effect': os._exit(73)
   return r
  return effect
j=Journal(root/'journal.db',Ports()); j.initialize()
for name,_ in STEPS:
 j.advance()
 if name==phase and boundary=='receipt': os._exit(73)
"""

@unittest.skipUnless(os.name=="nt","Windows DPAPI and OS gate")
class FaultTests(unittest.TestCase):
    def test_independent_process_and_crash_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            proc=subprocess.Popen([sys.executable,"-B","-c",CHILD,str(root)],
                                  stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE,text=True)
            host=RuntimeHost(root,None,None,SimpleNamespace(usage=SimpleNamespace(path=root/"usage.db")),None)
            try:
                # Readiness wait bounded by subprocess timeout via a helper thread.
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(1) as pool:
                    future=pool.submit(proc.stdout.readline)
                    try: self.assertEqual(future.result(timeout=20).strip(),"READY")
                    except BaseException:
                        proc.kill()
                        raise
                with self.assertRaises(OSError): host.initialize()
            finally:
                if proc.poll() is None: proc.kill()
                proc.communicate(timeout=10)
            host.initialize()
            try:
                self.assertEqual(host.authority.result("fixture"),{"text":"protected-terminal"})
                stale=host.authority.lease()
                self.assertIsNotNone(stale)
                with self.assertRaises(Blocked): host.authority.acquire({"route":"collaboration"})
                with self.assertRaises(Blocked): host.authority.recover_lease(stale[0],lambda *_:False)
                # Child was actually killed and joined; no external provider in fixture.
                host.authority.recover_lease(stale[0],lambda *_:proc.poll() is not None)
                owner=host.authority.acquire({"route":"collaboration"})
                host.authority.release(owner)
            finally: host.shutdown()

    def test_manual_manager_gate_binding_and_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            proof=object()
            class W:
                def confirm_human(self,scope,p): return p is proof
                def reconcile_global(self,h): return True
                def verify_absent(self,*args): return True
            host=RuntimeHost(root,None,None,SimpleNamespace(usage=SimpleNamespace(path=root/"usage.db")),W(),clock=lambda:100)
            host.initialize()
            try:
                host.set_enabled(True,0)
                request=dict(provider="codex",account="a",model="m",prompt="synthetic",workspace=str(root),timeout=30)
                binding=dict(route_id="route",request_sha256=request_digest(request),
                             **{k:request[k] for k in ("provider","account","model","workspace")})
                ref=host.issue_grant(dict(purpose="manual",project_id="p",binding=binding,expires_at=200),proof)
                evidence=dict(binding,execution_id="exec")
                evidence.pop("route_id")
                def verify(route,e):
                    return route=="route" and e.get("execution_id")=="exec"
                with host.manager_manual_gate(request,"route",grant_ref=ref,verify_execution=verify) as check:
                    self.assertTrue(check(evidence))
                    self.assertFalse(check(dict(evidence,model="changed")))
                    self.assertFalse(check(dict(evidence,execution_id="changed")))
                    with self.assertRaises(Blocked): host.tick()
                    host.revoke(ref)
                    self.assertFalse(check(evidence))
                self.assertIsNone(host.authority.lease())
            finally: host.shutdown()

    def test_hard_exit_boundaries(self):
        # Each subprocess owns a separate database and durable simulated peer
        # receipt. Real abrupt termination; simulated effect, not provider call.
        a=Attempt("p","g","t","plan","a","a"*64)
        for phase,boundary in (("enqueue","intent"),("execute","effect"),
                               ("execute","receipt"),("apply","effect")):
            with self.subTest(phase=phase,boundary=boundary), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                run=subprocess.run([sys.executable,"-B","-c",FAULT,str(root),phase,boundary],
                                   timeout=60,stdin=subprocess.DEVNULL,capture_output=True,text=True)
                self.assertEqual(run.returncode,73,run.stderr)
                class Ports:
                    def authorized(self,attempt): return True
                    def ready(self): return [a]
                    def reconcile_global(self): return True
                    def recover(self,attempt,name,links):
                        path=root/(name+".json")
                        return json.loads(path.read_text()) if path.exists() else None
                    def __getattr__(self,name):
                        def no_replay(*args): raise AssertionError("unexpected effect replay "+name)
                        return no_replay
                j=Journal(root/"journal.db",Ports())
                if boundary=="intent":
                    with self.assertRaises(Blocked): j.reconcile()
                    with self.assertRaises(Blocked): j.advance()
                else:
                    j.reconcile()
                    self.assertIsNone(j._pending())
                    if phase=="apply": self.assertFalse(j.in_progress())
                    else: self.assertEqual(j.next_unfinished()[1],4)

    def test_generation_mismatch_and_missing_api(self):
        request=dict(provider="codex",account="a",model="m",prompt="p",workspace="w",timeout=30)
        scope=dict(stage_generation=1,predecessor_receipt="a"*64)
        with self.assertRaises(Blocked):
            bound_request_digest(request,{"activation":{"stage_generation":0,"predecessor_receipt":"a"*64}},scope)
        with self.assertRaises(Blocked):
            bound_request_digest(request,{"activation":{"stage_generation":1,"predecessor_receipt":"b"*64}},scope)
        # On this independent BASE old queue API cannot accept generation.
        with patch("tools.execution_queue.request_digest", side_effect=TypeError("old API")):
            with self.assertRaises(Blocked):
                bound_request_digest(request,{"activation":dict(scope)},scope)

    def test_actual_host_planner_pause_resume_and_output(self):
        self._planner_flow(False)

    def test_actual_reserved_stop_after_revoke(self):
        self._planner_flow(True)

    def _planner_flow(self, cancel_before_launch):
        from tools.execution_manager import ExecutionManager
        from tools.usage_manager import UsageManager, now as usage_now
        from tools.t020_scheduler import RuntimeLedger
        from tools.t017_dispatch import runtime_receipt
        from tools.t019_development import RuntimeGraph, RuntimeStore, Agent
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            (root/"execution-queue").mkdir()
            queue=ExecutionQueue(root/"execution-queue"/"execution-queue.sqlite3")
            def collector(provider):
                bucket={"limitId":"codex","primary":{"usedPercent":10,"windowDurationMins":300,"resetsAt":4070000000},"secondary":{"usedPercent":20,"windowDurationMins":10080,"resetsAt":4070000000},"credits":{"hasCredits":False,"unlimited":False,"balance":"0"}}
                return {"status":"ok","observedAt":usage_now(),"rateLimits":bucket,"rateLimitsByLimitId":{"codex":bucket}}
            usage=UsageManager(root/"usage.sqlite3",collector)
            calls=[]
            plan=json.dumps([{"id":"a","depends":[],"paths":["a.py"],"writer":"w","reviewer":"v"}])
            def runner(args,stdin,cwd,timeout,cancel,parser,emit):
                calls.append("planner")
                emit(parser.feed({"type":"item.completed","item":{"type":"agent_message","text":plan}}))
                emit(parser.feed({"type":"turn.completed","usage":{"input_tokens":3,"output_tokens":2}}))
                return "completed"
            manager=ExecutionManager(usage,runner,lambda *args:None)
            proof=object()
            now=2000000000
            ledger=RuntimeLedger(root/"t023-runtime-scheduler.sqlite3",lambda op,scope,evidence:evidence is proof,create=True,clock=lambda:now)
            def args():
                return dict(request_id=uuid.uuid4().hex,expected_revision=ledger.status()["revision"],evidence=proof)
            ledger.campaign("p",{"requests":10,"tokens":1000},"a"*64,**args())
            stamp=lambda off:dt.datetime.fromtimestamp(now+off,dt.timezone.utc).isoformat()
            ledger.ingest("codex","planner",{"status":"cached","snapshot":{"provider":"codex","account":"planner","snapshot_id":1,"observed_at":stamp(0),"buckets":[{"pool":"fixture","window":"primary","metric":"requests","remaining":10,"window_minutes":5,"reset_at":stamp(120)}]}},**args())
            class W:
                graph=None
                receipt=None
                def confirm_human(self,scope,p): return p is proof
                def authorize_material(self,a,m,g): return a.stage=="plan" and g["purpose"]=="planner"
                def next_material(self,p,h): return None
                def reconcile_global(self,h): return True # no external provider; fixture only
                def verify_absent(self,*args): return True
                def can_finish(self,p,h): return False
                def stop_project(self,p,h): pass
                def ledger_evidence(self,*args): return proof
                def verify_terminal(self,a,r,m): return r["process_absent"] and r["request_sha256"]==a.request_sha
                def verified_observed(self,a,r): return None
                def persist_result(self,*args): pass
                def authorize_graph(self,action,payload,grant): return action=="plan" and grant["binding"]==payload
                def verify_graph_receipt(self,intent,receipt,h): return self.receipt==receipt
                def recover_evidence(self,*args): return None
                def apply_graph(self,a,links,h):
                    assert ledger.recovery_record() is None
                    r=runtime_receipt(queue,links["queue_job_id"],usage.path,authorize=lambda op,row:h.authorize_queue(a,op,row))
                    if cancel_before_launch:
                        assert r["kind"]=="not_dispatched" and r["usage_id"] is None
                        assert r["execution_id"] is None and r["terminal_state"]=="cancelled"
                        return r["receipt_id"]
                    terminal=h.result(a)
                    assert terminal["output_text"]==plan
                    intent=dict(project_id="p",graph_id="g",task_id="planner",stage="planner",
                                attempt_id=a.attempt_id,request_digest="d"*64,base_sha="e"*40)
                    rec=dict(intent,**{k:r[k] for k in ("receipt_id","queue_job_id","execution_id","usage_id","reservation_id")},
                             passed=True,evidence=r["receipt_id"],output_sha256=hashlib.sha256(plan.encode()).hexdigest())
                    self.receipt=rec
                    self.graph=RuntimeGraph.create(RuntimeStore(root/"graph.db"),h,project_id="p",graph_id="g",planner_text=terminal["output_text"],
                        agents={"w":Agent("codex","worker","fixture-model"),"v":Agent("antigravity-cli","validator","fixture-model")},
                        requests={"a":"c"*64},allowed_paths=["a.py"],repo_ref="f"*64,branch="fixture/a01",base="e"*40,profile="python",budget_ref="a"*64,
                        planner_receipt=rec,planner_intent=intent,worker_aliases=["w"],validator_aliases=["v"])
                    return r["receipt_id"]
            w=W()
            host=RuntimeHost(root/"host",queue,ledger,manager,w,clock=lambda:now)
            host.initialize()
            try:
                host.set_enabled(True,0)
                host.lifecycle("p","start",0)
                req=dict(provider="codex",account="planner",model="fixture-model",prompt="synthetic planner",workspace=str(root),timeout=30)
                sha=request_digest(req)
                a=Attempt("p","g","planner","plan",uuid.uuid4().hex,sha)
                spec=dict(project_id="p",graph_id="g",task_id="planner",stage="plan",attempt_id=a.attempt_id,queue_job_id=uuid.uuid4().hex,
                    request_sha256=sha,campaign_approval_sha256="a"*64,provider="codex",account="planner",model="fixture-model",
                    subscription_only=True,caps={"requests":1,"tokens":100},quota_costs={"requests":1},priority=0,not_before=0)
                m=dict(request=req,spec=spec,scope={k:spec[k] for k in ("project_id","graph_id","task_id","stage","attempt_id")},execution_id=uuid.uuid4().hex)
                grant=host.request_planner(a,m,proof,now+100)
                host.lifecycle("p","pause",1)
                self.assertFalse(host.tick())
                self.assertIsNone(host.authority.lease())
                self.assertEqual(calls,[])
                host.lifecycle("p","resume",2)
                if cancel_before_launch:
                    self.assertTrue(host.tick())  # queue registration
                    self.assertTrue(host.tick())  # actual reservation
                    self.assertEqual(ledger.recovery_record()["state"],"reserved")
                    host.revoke(grant)
                    self.assertFalse(host.authorized(a))
                    host.lifecycle("p","stop",3)
                    for _ in range(4): self.assertTrue(host.tick())
                    self.assertFalse(host.journal.in_progress())
                    self.assertIsNone(ledger.recovery_record())
                    self.assertEqual(calls,[])
                    self.assertIsNone(w.graph)
                    self.assertEqual(ledger.status()["projects"]["p"]["unknown_attempts"],0)
                    row=queue.runtime_get(m["spec"]["queue_job_id"])
                    self.assertEqual(row["state"],"cancelled")
                    self.assertIsNone(row["usage_id"])
                    return
                with patch("tools.execution_manager.resolve_codex",return_value="fixture.exe"):
                    import time
                    for phase,_ in STEPS:
                        start=time.perf_counter()
                        self.assertTrue(host.tick())
                        print("ACTUAL_TEMP_STORE_TICK",phase,round((time.perf_counter()-start)*1000,3),"ms",flush=True)
                self.assertEqual(calls,["planner"])
                self.assertEqual(host.result(a)["output_text"],plan)
                self.assertFalse(host.journal.in_progress())
                self.assertEqual(w.graph.ready(),[])
                preview=w.graph.approval_preview()
                self.assertFalse(host.authorize("plan",preview,grant))
                host.approve_plan(w.graph,proof,now+100,request_id=uuid.uuid4().hex,expected_version=preview["version"])
                self.assertEqual(w.graph.ready(),[("a","implement")])
                host.lifecycle("p","stop",3)
                self.assertEqual(host.authority.project("p")[0],"stopping")
                self.assertFalse(host.tick())
            finally: host.shutdown()
            self.assertEqual(calls,["planner"])
