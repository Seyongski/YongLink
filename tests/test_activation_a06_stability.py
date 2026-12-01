"""A06 Phase A test source. Temporary DBs, synthetic registry, no real AI."""
from contextlib import contextmanager, closing
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.execution_manager import ExecutionManager
from tools.execution_queue import ExecutionQueue, request_digest
from tools.t017_dispatch import enqueue_runtime, dispatch_runtime, runtime_receipt, recover_runtime
from tools.usage_manager import UsageManager
from tools.activation_a06_diagnostics import capture_timings
from test_usage_manager import codex


class DurableTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.usage=UsageManager(self.root/"usage.sqlite3",lambda _:codex())
        self.calls=0
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            self.calls+=1
            parser.feed({"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":1}})
            return "completed"
        self.manager=ExecutionManager(self.usage,runner,lambda *a:None)
        mock=patch("tools.execution_manager.resolve_codex",return_value="fixture.exe")
        mock.start();self.addCleanup(mock.stop)
    def run_job(self,job="job"):
        return self.manager.run("codex","fixture",None,"fixture",self.root,approved=True,job_id=job)
    def test_usage_and_execution_commit_together(self):
        # Abort terminal execution UPDATE after the task UPDATE. Both must roll back.
        with self.usage.db() as c:
            c.execute("""CREATE TRIGGER fail_terminal BEFORE UPDATE ON execution_jobs
                WHEN NEW.status='completed' BEGIN SELECT RAISE(ABORT,'fixture terminal write'); END""")
        result=self.run_job()
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["error"],"usage_finalization_failed")
        self.assertEqual(result["usage_report"]["status"],"running")
        with self.assertRaises(RuntimeError):self.run_job("next")
        self.assertEqual(self.calls,1)
    def test_committed_terminal_not_overwritten_by_post_commit_exception(self):
        finish=self.usage.finish_task
        def fail_after_commit(*a,**kw):
            finish(*a,**kw)
            raise OSError("fixture after commit")
        with patch.object(self.usage,"finish_task",side_effect=fail_after_commit):
            result=self.run_job()
        self.assertEqual(result["status"],"completed")
        self.assertIsNone(result["error"])
        self.assertEqual(result["usage_report"]["status"],"completed")
        self.assertEqual(self.calls,1)
    def test_normal_usage_binding_survives_interrupted_running_update(self):
        update=self.manager._update
        def fail_running(job,status,*a,**kw):
            if status=="running":raise OSError("fixture")
            return update(job,status,*a,**kw)
        with patch.object(self.manager,"_update",side_effect=fail_running):
            result=self.run_job()
        self.assertEqual(self.calls,0)
        self.assertIsNotNone(result["usage_id"])
        self.assertEqual(result["usage_report"]["status"],"failed")
    def test_manual_gate_denial_before_auth(self):
        @contextmanager
        def gate(request,route):
            self.assertEqual(route,"job")
            yield lambda evidence:False
        self.manager.manual_gate=gate
        from tools.execution_manager import PreflightFailure
        with self.assertRaises(PreflightFailure):self.run_job()
        self.assertEqual(self.calls,0)
    def test_diagnostic_phases_and_no_schema_write_on_reopen(self):
        p=self.root/"execution-queue.sqlite3"
        q=ExecutionQueue(p)
        with capture_timings() as samples:
            q.enqueue("job","a"*64,approved=True,job_id="job")
            self.run_job()
            ExecutionManager(self.usage,self.manager.runner,lambda *a:None)
        phases={r["phase"] for r in samples}
        self.assertTrue({"queue.begin_immediate","queue.commit","usage.commit","usage.context_exit_after_commit"}<=phases)
        self.assertTrue(all(r["ns"]>=0 for r in samples))


# Standalone A06 Phase B uses a deliberately synthetic version-1 A03 module.
# Phase C must replace this with actual merged ExecutorRegistry and host ports.
@dataclass(frozen=True)
class Request:
    provider:str
    account:str
    model:str
    prompt:str
    workspace:str
    timeout:int
    @property
    def identity(self):return (self.provider,self.account,self.model)
    @property
    def sha256(self):return request_digest(vars(self),runtime=True)

@dataclass(frozen=True)
class Binding:
    request_sha256:str
    approval_sha256:str
    execution_id:str
    origin:str
    project_id:str
    graph_id:str
    task_id:str
    stage:str
    stage_generation:int
    attempt_id:str
    queue_job_id:str
    reservation_id:str

@dataclass
class Receipt:
    binding:Binding
    identity:tuple
    status:str="completed"
    invoked:bool=True
    terminal_verified:bool=True
    actual_model:str="model"
    source:str="official_siwc_responses"
    terminal_evidence_id:str="fixture-proof"
    def usage(self):
        return {"provider":self.identity[0],"model_id":self.actual_model,"source":self.source,"tokens":{"input_tokens":3}}

class ExecutorRegistry:
    def __init__(self):self.calls=0;self.uncertain=False
    def execute(self,request,binding,*,cancel,emit):
        self.calls+=1
        emit({"type":"text_delta","text":"fixture result"})
        return Receipt(binding,request.identity,terminal_verified=not self.uncertain)

class GenerationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        qroot=self.root/"execution-queue";qroot.mkdir()
        p=qroot/"execution-queue.sqlite3"
        ExecutionQueue(p)
        self.q=ExecutionQueue(p,enable_generation=True)
        self.assertTrue(self.q.generation_enabled)
        self.usage=UsageManager(self.root/"usage.sqlite3",self.no_probe)
        self.registry=ExecutorRegistry()
        self.manager=ExecutionManager(self.usage,executor_registry=self.registry)
        module=ModuleType("tools.activation_a03_executors")
        for name in ("Request","Binding","Receipt","ExecutorRegistry"):
            setattr(module,name,globals()[name])
        module.SOURCES={"chatgpt":"official_siwc_responses"}
        mock=patch.dict(sys.modules,{module.__name__:module});mock.start();self.addCleanup(mock.stop)
        self.req=dict(provider="chatgpt",account="siwc-"+"a"*64,model="model",prompt="fixture",
                      workspace=str(self.root),timeout=30)
        self.allow=lambda op,e:True # synthetic only
        self.ref=lambda *a:None
    def no_probe(self,_):raise AssertionError("adapter path must not run legacy quota probe")
    def register(self,n,stage="implement",generation=0,predecessor=None,receipt=None,revision=None):
        job=str(n)*32
        scope=dict(project_id="p",graph_id="g",task_id="t",stage=stage,attempt_id="a"+str(n),
                   approval_digest=str(n)*64,stage_generation=generation,predecessor_receipt=receipt)
        return enqueue_runtime(self.q,self.usage.path,job,self.req,scope,request_id="enq"+str(n),
            authorize=self.allow,resolve_reference=self.ref,predecessor=predecessor,expected_revision=revision)
    def dispatch(self,n,row,**kwargs):
        args=dict(request_id="claim"+str(n),expected_revision=row["revision"],reservation_id="r"+str(n),
                  execution_id="e"+str(n),authorize=self.allow,resolve_reference=self.ref,
                  start_reserved=lambda e:dict(result=e["execution_id"],revision=1,replayed=False))
        args.update(kwargs)
        return dispatch_runtime(self.q,str(n)*32,self.req,self.manager,**args)
    def receipt(self,n):
        return runtime_receipt(self.q,str(n)*32,self.usage.path,authorize=self.allow)
    def test_v3_backup_and_reopen(self):
        self.assertTrue(ExecutionQueue(self.q.path).generation_enabled)
        backups=list(self.q.path.parent.glob(self.q.path.name+".a06-v2-*.bak"))
        self.assertEqual(len(backups),1)
        with closing(sqlite3.connect(backups[0])) as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0],2)
            self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0],"ok")
    def test_completed_predecessor_repair_and_replay(self):
        row=self.register(1);outputs=[]
        self.assertEqual(self.dispatch(1,row,on_result=outputs.append)["state"],"completed")
        self.assertTrue(outputs[0]["output_complete"])
        prior=self.receipt(1)
        self.assertEqual(prior["accounting"],"official_fields_present")
        self.assertEqual(prior["stage_generation"],0)
        ev=prior["adapter_evidence"]
        self.assertTrue(ev["provider_invoked"])
        self.assertTrue(ev["terminal_verified"])
        self.assertEqual(ev["terminal_evidence_id"],"fixture-proof")
        self.assertEqual(ev["request_sha256"],prior["request_sha256"])
        self.assertGreater(ev["registry_elapsed_ns"],0)
        self.assertIsNone(ev["observed_requests"])
        with self.assertRaises(PermissionError):
            self.register(2,"repair",1,"1"*32,"f"*64,prior["revision"])
        next_row=self.register(2,"repair",1,"1"*32,prior["receipt_id"],prior["revision"])
        self.assertEqual(self.dispatch(2,next_row)["state"],"completed")
        self.assertEqual(self.dispatch(2,next_row)["state"],"completed")
        self.assertEqual(self.registry.calls,2)
        self.assertNotEqual(self.receipt(2)["usage_id"],prior["usage_id"])
        self.assertEqual(self.receipt(2)["predecessor_receipt"],prior["receipt_id"])
    def test_unknown_terminal_quarantines_and_blocks_replay(self):
        row=self.register(1);self.registry.uncertain=True
        result=self.dispatch(1,row)
        self.assertEqual(result["state"],"interrupted")
        self.assertEqual(self.dispatch(1,row)["state"],"interrupted")
        self.assertEqual(self.registry.calls,1)
        with self.assertRaises(RuntimeError):self.receipt(1)
        with self.assertRaises(RuntimeError):
            recover_runtime(self.q,"1"*32,self.usage.path,request_id="recover",expected_revision=result["revision"],authorize=self.allow)
    def test_revocation_and_missing_registry(self):
        row=self.register(1)
        self.manager.executor_registry=None
        with self.assertRaises(PermissionError):self.dispatch(1,row)
        self.assertEqual(self.q.runtime_get("1"*32)["state"],"queued")
        self.manager.executor_registry=self.registry
        result=self.dispatch(1,row,authorize=lambda op,e:op!="launch")
        self.assertEqual(result["state"],"failed")
        self.assertEqual(self.registry.calls,0)
        ev=self.receipt(1)["adapter_evidence"]
        self.assertFalse(ev["registry_called"])
        self.assertFalse(ev["provider_invoked"])
        self.assertIsNone(ev["terminal_verified"])
    def test_historical_split_commit_recovery_requires_verified_absence(self):
        row=self.register(1)
        # Simulate crash after old usage terminal write but before execution
        # terminal write; no actual provider replay is allowed.
        claim=self.q.claim("1"*32,request_digest(self.req,runtime=True),approved=True,
                           runtime=(row["revision"],"r1","claim1","e1"))
        self.q.checkpoint("1"*32,claim["lease"],"dispatching")
        ctx=dict(origin="collaboration",project_id="p",graph_id="g",task_id="t",stage="implement",
                 attempt_id="a1",queue_job_id="1"*32,execution_id="e1",reservation_id="r1")
        task=self.usage.begin_adapter_task("chatgpt",self.req["account"],"model",context=ctx)
        self.manager._update("e1","finalizing",task)
        # Historical direct task-only commit, using old accepted source.
        self.usage.finish_task(task,{},status="completed",refresh=False)
        blocked=self.q.finish("1"*32,claim["lease"],"interrupted",usage_id=task)
        current=self.q.runtime_get("1"*32)
        self.assertEqual(blocked["state"],"interrupted")
        args=dict(request_id="recover1",expected_revision=current["revision"],authorize=self.allow)
        with self.assertRaises(RuntimeError):
            recover_runtime(self.q,"1"*32,self.usage.path,**args,verify_finalization=lambda e:False)
        recovered=recover_runtime(self.q,"1"*32,self.usage.path,**args,
            verify_finalization=lambda e:e["execution"]["id"]=="e1" and e["usage"]["id"]==task)
        self.assertEqual(recovered["state"],"completed")
        self.assertEqual(self.registry.calls,0)
        self.assertEqual(self.receipt(1)["usage_id"],task)
    def test_legacy_chatgpt_hash_denied(self):
        with self.assertRaises(ValueError):request_digest(self.req)
        self.assertEqual(len(request_digest(self.req,runtime=True)),64)

if __name__=="__main__":unittest.main()
