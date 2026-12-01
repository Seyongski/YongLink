"""Local process and durable store tests; all provider identities are synthetic."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from tools import tf02_executors as tf
from tools import activation_a03_executors as a
from tools.execution_manager import ExecutionManager
from tools.execution_queue import ExecutionQueue
from tools.provider_registry import ProviderRegistry
from tools.t017_dispatch import enqueue_runtime, dispatch_runtime, runtime_receipt
from tools.usage_manager import UsageManager


CATALOG = Path(__file__).resolve().parents[1]/"providers/catalog.json"


class NativeContractTests(unittest.TestCase):
    def test_production_object_deny_and_bootstrap_contract(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            usage = UsageManager(root/"usage.sqlite3", collector=lambda _: None)
            host = SimpleNamespace(manager=None, queue=ExecutionQueue(root/"execution-queue.sqlite3"))
            executor = tf.NativeExecutor(ProviderRegistry.load(CATALOG))
            host.manager = executor.make_manager(usage, host)
            self.assertIs(host.manager.usage, usage)
            self.assertIsInstance(host.manager.executor_registry, a.ExecutorRegistry)
            self.assertFalse(executor.authorize_text(SimpleNamespace(stage="plan"),
                        {"request":{"provider":"codex","account":"slot","model":"m"}}))
            self.assertFalse(executor.reconcile_global(host))
            self.assertFalse(executor.verify_absent("owner","digest",host))
            self.assertFalse(executor.verify_terminal(None,{},{}))
            self.assertFalse(executor.verify_output(None,{}, {},{}))
            with self.assertRaises(RuntimeError):
                executor.collector("codex")
            with self.assertRaises(PermissionError):
                host.manager.run("codex","slot","m","text",root,approved=True)
            with self.assertRaises(PermissionError):
                executor.refresh_metadata("codex","slot",root,grant_ref="none",cancel=threading.Event())
            with self.assertRaises(RuntimeError):
                executor.make_manager(usage,host)

    def test_stream_final_consistency(self):
        parser = a.ObservedEventParser("antigravity-cli","fixture")
        self.assertEqual(parser.feed({"event":"text_delta","text":"Hello "})["text"],"Hello ")
        parser.feed({"event":"text_delta","text":"world"})
        self.assertEqual(parser.feed({"event":"result","result":{"status":"SUCCESS","usage":{}}})["text"],"Hello world")
        self.assertFalse(parser.policy_violation)
        parser = a.ObservedEventParser("antigravity-cli","fixture")
        parser.feed({"event":"text_delta","text":"Hello"})
        parser.feed({"event":"result","result":{"status":"SUCCESS","response":"different"}})
        self.assertTrue(parser.policy_violation)
        parser = a.ObservedEventParser("antigravity-cli","fixture")
        parser.feed({"event":"text_delta","text":"a"*40000})
        parser.feed({"event":"text_delta","text":"b"*30000})
        self.assertTrue(parser.policy_violation)

    def test_stale_snapshot_cleared_when_profile_disappears(self):
        obs = tf.NativeObservations(metadata_gate=lambda *_:True)
        p = tf.NativeProfile("codex","a"*64,"fixture.exe","b"*64)
        with tempfile.TemporaryDirectory() as temp, patch.object(tf,"profile",return_value=p) as prof, \
             patch.object(tf,"_codex_metadata",return_value=((("m","Model"),),None,None,None,())):
            obs.refresh("codex","slot",temp,cancel=threading.Event())
            prof.return_value=None
            with self.assertRaises(FileNotFoundError):
                obs.refresh("codex","slot",temp,cancel=threading.Event())
            prof.return_value=p
            self.assertIsNone(obs.current("codex","slot"))


@unittest.skipUnless(os.name=="nt","Windows native guard")
class GuardedFixtures(unittest.TestCase):
    def test_actual_metadata_rpc_and_cancel_timeout_cleanup(self):
        # Real local stdio process, no installed provider spawned.
        code = ("import json,sys; "
                "r=json.loads(sys.stdin.readline()); "
                "print(json.dumps({'id':r['id'],'result':{'data':[{'model':'fixture'}]}}),flush=True)")
        with tempfile.TemporaryDirectory() as temp:
            cancel=threading.Event()
            with tf._MetadataProcess([sys.executable,"-B","-c",code],temp,time.monotonic()+10,cancel,interactive=True) as proc:
                self.assertEqual(proc.rpc(1,"model/list")["data"][0]["model"],"fixture")
            self.assertIsNotNone(proc.p.poll())
            self.assertFalse(proc.reader.is_alive())
            self.assertFalse(proc.writer.is_alive())
            for mode in ("cancel","timeout"):
                cancel.clear()
                with self.assertRaises(TimeoutError):
                    with tf._MetadataProcess([sys.executable,"-B","-c","import time;time.sleep(30)"],
                        temp,time.monotonic()+(.5 if mode=="timeout" else 10),cancel,interactive=True) as proc:
                        if mode=="cancel":
                            cancel.set()
                        proc.line()
                self.assertIsNotNone(proc.p.poll())
                self.assertFalse(proc.reader.is_alive())
                print("TF02_METADATA_FIXTURE",mode,"reaped",proc.p.returncode,flush=True)

    def test_actual_a03_a06_queue_receipt_and_no_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            qroot=root/"execution-queue";qroot.mkdir()
            q=ExecutionQueue(qroot/"execution-queue.sqlite3",enable_generation=True)
            usage=UsageManager(root/"usage.sqlite3",collector=Mock(side_effect=AssertionError("no probe")))
            exe=Path(sys.executable).resolve()
            with exe.open("rb") as f:
                binary=hashlib.file_digest(f,"sha256").hexdigest()
            request=dict(provider="codex",account="fixture-slot",model="fixture-model",
                         prompt="fixture only",workspace=str(root),timeout=10)
            cap=a.Capability("codex","fixture-slot","fixture-model","chatgpt_subscription",
                             True,True,True,True,"subscription",True,True,True,
                             "synthetic-observation",time.time()+120,binary_sha256=binary,
                             no_paid_fallback_verified=True,request_limit=1,timeout_limit_seconds=10,
                             no_hidden_retry_verified=True,provider_deadline_verified=True,
                             qualification_id="synthetic-fixture")
            # The local process emits explicitly synthetic terminal telemetry.
            # This verifier is NEVER installed in production NativeExecutor.
            def verifier(req,binding,c,event,status):
                if (status=="completed" and event.get("fixture_actual_model")==req.model
                        and event.get("fixture_account")==req.account):
                    return a.CliTerminalEvidence(binding.execution_id,*req.identity,status,"synthetic-proof")
                return None
            registry=a.ExecutorRegistry(ProviderRegistry.load(CATALOG),
                        observe=lambda *_:cap,authorize=lambda *_:True,cli_terminal_verifier=verifier)
            manager=ExecutionManager(usage,executor_registry=registry)
            scope=dict(project_id="p",graph_id="g",task_id="t",stage="plan",attempt_id="a",
                       approval_digest="a"*64,stage_generation=0,predecessor_receipt=None)
            allow=lambda op,e:True # synthetic scheduler/host scope only
            ref=lambda *args:None
            job="1"*32
            row=enqueue_runtime(q,usage.path,job,request,scope,request_id="enq",
                                authorize=allow,resolve_reference=ref)
            events=[
                {"type":"item.completed","item":{"type":"agent_message","text":"fixture output"}},
                {"type":"turn.completed","usage":{"input_tokens":3},"fixture_actual_model":"fixture-model",
                 "fixture_account":"fixture-slot"}]
            code="import json; [print(json.dumps(x),flush=True) for x in "+repr(events)+"]"
            # Keep production guarded run_process, parser, receipt, manager and SQLite.
            outputs=[]; observed=[]
            kwargs=dict(request_id="claim",expected_revision=row["revision"],reservation_id="r",
                        execution_id="e",authorize=allow,resolve_reference=ref,
                        start_reserved=lambda ev:dict(result=ev["execution_id"],revision=1,replayed=False),
                        on_result=outputs.append,emit=observed.append)
            with patch.object(a,"build_command",return_value=([str(exe),"-B","-c",code],None)) as command, \
                 patch.object(a,"preflight"):
                done=dispatch_runtime(q,job,request,manager,**kwargs)
                self.assertEqual(done["state"],"completed")
                self.assertEqual(dispatch_runtime(q,job,request,manager,**kwargs)["state"],"completed")
                command.assert_called_once()
            result=runtime_receipt(q,job,usage.path,authorize=allow)
            self.assertEqual(result["adapter_evidence"]["terminal_evidence_id"],"synthetic-proof")
            self.assertEqual(result["usage"]["tokens"]["input_tokens"],3)
            self.assertIsNone(result["usage"]["tokens"]["total_tokens"])
            self.assertEqual(len(outputs),1)
            self.assertTrue(outputs[0]["output_complete"])
            self.assertEqual(outputs[0]["output_text"],"fixture output")
            with usage.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],1)
            print("TF02_DURABLE_FIXTURE one execution, one usage, replay did not launch",flush=True)


if __name__=="__main__":
    unittest.main()
