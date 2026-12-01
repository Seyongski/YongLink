"""Disposable peer overlay only. Never invoke actual provider/credentials."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tools import activation_a03_executors as a
from tools.execution_manager import ExecutionManager
from tools.provider_registry import ProviderRegistry
from tools.tf01_workflow import bootstrap, bootstrap_native, PlannerDomain, TextWorkflow
from tools.t023_wiring import STEPS, Attempt

CATALOG=Path(__file__).resolve().parents[1]/"providers/catalog.json"
PROOF=object()

def plan_config():
    return dict(agents={"w":{"provider":"codex","account":"fixture-slot","model":"worker"},
                        "v":{"provider":"antigravity-cli","account":"fixture-slot","model":"validator"}},
        requests={"task":"b"*64},worker_aliases=["w"],validator_aliases=["v"],budget_ref="c"*64)


@unittest.skipUnless(os.environ.get("TF01_PEER_FIXTURE")=="1", "explicit disposable exact-peer overlay only")
class PeerTests(unittest.TestCase):
    def test_native_real_negative_and_policy_grant(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            host,domain=bootstrap_native(root,catalog_path=CATALOG,
                verify_workspace=lambda r:Path(r.workspace).resolve()==root,
                human=lambda scope,p:p is PROOF,create=True)
            policy=host.workflow.policy
            try:
                domain.prepare("p","native-request",description="inventory",plan_config=plan_config(),
                    provider="codex",account="fixture-slot",model="fixture-model",workspace=str(root),
                    timeout=10,token_target=100)
                m=domain._proposal("p","native-request")
                options=dict(mode="manual_step_v1",limits={"requests":1,"time_seconds":10},expires_at=int(time.time())+300)
                before=policy.review(m,**options)
                self.assertTrue(before["policy_review_available"])
                self.assertFalse(before["provider_qualified"])
                with host.execution_gate():
                    result=policy.approve_policy(m,**options,review_sha256=before["review_sha256"],
                        expected_revision=before["ledger_revision"],request_id="policy",proof=PROOF)
                self.assertTrue(result["policy_approval_current"])
                self.assertFalse(policy.planner_preflight(m)["m1_ready"])
                self.assertFalse(policy.planner_preflight(m)["m2_ready"])
                with self.assertRaises(PermissionError):policy.bind_planner(m)
                with host.manager.usage.db() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)
                self.assertIsNone(host.ledger.recovery_record())
                print("NATIVE_GATE:",policy.planner_preflight(m)["reason_codes"],flush=True)
            finally:
                host.shutdown()

    def test_local_process_planner_settlement_reopen(self):
        from tools.tf03_service import PolicyService
        plan=json.dumps([{"id":"task","depends":[],"paths":[],"writer":"w","reviewer":"v"}])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            exe=Path(sys.executable).resolve()
            with exe.open("rb") as f: binary=hashlib.file_digest(f,"sha256").hexdigest()
            now=time.time()
            cap=a.Capability("codex","fixture-slot","fixture-model","chatgpt_subscription",
                True,True,True,True,"subscription",True,True,True,"fixture-observation",
                int(now)+300,binary_sha256=binary,quota_unit="percent",
                no_paid_fallback_verified=True,request_limit=1,timeout_limit_seconds=10,
                no_hidden_retry_verified=True,provider_deadline_verified=True,qualification_id="fixture")
            stamp=lambda t:dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()
            obs={"status":"cached","snapshot":{"provider":"codex","account":"fixture-slot",
                "snapshot_id":1,"observed_at":stamp(now),"buckets":[
                    {"pool":"fixture","window":"primary","metric":"percent","remaining":75,
                     "window_minutes":300,"reset_at":stamp(now+600)}]}}
            class FixtureExecutor:
                def readiness(self,*args):return {"eligible":args==cap.identity,"reasons":[]}
                def collector(self,*args):raise AssertionError("unexpected real quota probe")
                def make_manager(self,usage,host):
                    self.host=host
                    def terminal(req,binding,c,event,status):
                        if (status=="completed" and event.get("fixture_actual_model")==req.model
                                and event.get("fixture_account")==req.account):
                            return a.CliTerminalEvidence(binding.execution_id,*req.identity,status,"synthetic-proof")
                        return None
                    def authorize(req,binding,c,phase):
                        return (c==cap and binding.execution_id==host.authority.material(binding.attempt_id)["execution_id"]
                                and host.authority.lease() is not None
                                and binding.request_sha256==req.sha256)
                    registry=a.ExecutorRegistry(ProviderRegistry.load(CATALOG),observe=lambda *_:cap,
                        authorize=authorize,cli_terminal_verifier=terminal)
                    return ExecutionManager(usage,executor_registry=registry)
                def authorize_text(self,attempt,m):return attempt.stage=="plan" and a.Request(**m["request"]).identity==cap.identity
                def reconcile_global(self,host):return True # fixture only; real transport not qualified
                def verify_absent(self,*args):return False
                def verify_terminal(self,attempt,r,m):
                    return (r.get("process_absent") is True and r.get("adapter_evidence",{}).get("terminal_evidence_id")=="synthetic-proof"
                        and r.get("request_sha256")==attempt.request_sha and r.get("execution_id")==m["execution_id"])
                def verify_output(self,attempt,r,result,m):
                    return self.verify_terminal(attempt,r,m) and result.get("output_text")==plan
            def open_host(create,verified_usage):
                executor=FixtureExecutor()
                policy=PolicyService(executor,verify_workspace=lambda r:Path(r.workspace).resolve()==root,
                    qualified_observation=lambda req:(cap,obs),verify_usage=verified_usage)
                host=bootstrap(root,policy=policy,executor=executor,human=lambda scope,p:p is PROOF,
                    create=create,start_loop=False)
                return host,policy
            host,policy=open_host(True,None)
            try:
                domain=PlannerDomain(host)
                first=domain.prepare("p","request-1",description="inventory",plan_config=plan_config(),
                    provider="codex",account="fixture-slot",model="fixture-model",workspace=str(root),
                    timeout=10,token_target=100)
                self.assertEqual(first["state"],"not_dispatched")
                self.assertEqual(first,domain.prepare("p","request-1",description="inventory",plan_config=plan_config(),
                    provider="codex",account="fixture-slot",model="fixture-model",workspace=str(root),
                    timeout=10,token_target=100))
                m=domain._proposal("p","request-1")
                attempt=domain._attempt(m)
                opts=dict(mode="manual_step_v1",limits={"requests":1,"time_seconds":10},expires_at=int(now)+300)
                before=domain.review("p","request-1",**opts)
                domain.approve_policy("p","request-1",**opts,review_sha256=before["review_sha256"],
                    expected_revision=before["ledger_revision"],policy_request_id="policy",proof=PROOF)
                domain.ingest_verified("p","request-1",observation_request_id="ingest",
                    expected_revision=host.ledger.status()["revision"])
                pre=domain.preflight("p","request-1")
                self.assertTrue(pre["planner_confirmation_available"],pre)
                self.assertFalse(pre["planner_request_authorized"])
                self.assertFalse(pre["m2_ready"])
                host.set_enabled(True,0);host.lifecycle("p","start",0)
                scope=domain.confirmation_scope("p","request-1",int(now)+180)
                self.assertEqual(scope["purpose"],"planner")
                with self.assertRaises(PermissionError):domain.request("p","request-1",proof=True,expires_at=int(now)+180)
                accepted=domain.request("p","request-1",proof=PROOF,expires_at=int(now)+180)
                self.assertEqual(accepted["attempt_id"],first["attempt_id"])
                self.assertEqual(domain.request("p","request-1",proof=PROOF,expires_at=int(now)+180),accepted)
                ref=host.material(attempt)["grant_ref"]
                self.assertNotEqual(ref,host.ledger.policy_snapshot("p")["campaign"]["approval_sha256"])
                events=[{"type":"item.completed","item":{"type":"agent_message","text":plan}},
                    {"type":"turn.completed","usage":{"input_tokens":3},"fixture_actual_model":"fixture-model","fixture_account":"fixture-slot"}]
                code="import json; [print(json.dumps(x),flush=True) for x in "+repr(events)+"]"
                fixture_script=root/"fixture_transport.py"
                fixture_script.write_text(code,encoding="utf-8")
                original_run=a.run_process
                import tools.execution_manager as em
                original_spawn=em.spawn_guarded
                def diagnostic_run(*args,**kwargs):
                    try:
                        errors=root/"fixture-stderr.log"
                        with errors.open("w+b") as f:
                            def spawn(*aa,**kk):
                                kk["stderr"]=f
                                return original_spawn(*aa,**kk)
                            with patch.object(em,"spawn_guarded",side_effect=spawn):
                                status=original_run(*args,**kwargs)
                            f.seek(0)
                            print("FIXTURE_STDERR",f.read().decode("utf-8","replace"),flush=True)
                        parser=args[5]
                        print("PROCESS_DIAGNOSTIC",status,"final",parser.final,"terminal",parser.terminal_event,
                              "policy_violation",parser.policy_violation,flush=True)
                        return status
                    except Exception as exc:
                        import traceback
                        traceback.print_exc()
                        raise
                with patch.object(a,"build_command",return_value=([str(exe),"-B",str(fixture_script)],None)) as command, patch.object(a,"preflight"), patch.object(a,"run_process",side_effect=diagnostic_run):
                    for i in range(len(STEPS)):
                        try:
                            self.assertTrue(host.tick(),f"step {i}")
                        except Exception:
                            print("FAILED_STEP",i,"build_calls",command.call_count,flush=True)
                            print("QUEUE",host.queue.runtime_get(m["spec"]["queue_job_id"]),flush=True)
                            print("LEDGER",host.ledger.status(),flush=True)
                            with host.manager.usage.db() as db:
                                print("EXECUTIONS",[dict(x) for x in db.execute("SELECT * FROM execution_jobs")],flush=True)
                                print("TASKS",[dict(x) for x in db.execute("SELECT * FROM tasks")],flush=True)
                            raise
                    command.assert_called_once()
                record=host.journal.planner_for_project("p")
                self.assertEqual(record[1],6)
                graph=host.workflow.project_graph("p")
                self.assertIsNotNone(graph)
                self.assertEqual(graph.ready(),[])
                status=domain.status("p","request-1")
                self.assertEqual(status["state"],"completed")
                self.assertEqual(status["graph_id"],graph.id)
                self.assertEqual(status["plan_sha"],graph.status()["plan_digest"])
                self.assertEqual(status["actual_model"],"fixture-model")
                self.assertEqual(status["usage"]["observed_tokens"],None)
                self.assertEqual(domain.request("p","request-1",proof=PROOF,expires_at=int(now)+180),status)
                s=host.ledger.policy_snapshot("p",attempt_id=attempt.attempt_id)
                self.assertEqual(s["job"]["state"],"completed")
                self.assertEqual(s["job"]["execution_id"],m["execution_id"])
                self.assertIsNone(s["job"]["observed"])
                self.assertTrue(s["campaign"]["accounting_blocked"])
                with host.manager.usage.db() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],1)
                self.assertFalse(policy.authorize_plan({},{}))
                print("LOCAL_PROCESS: exact Planner receipt; unknown count/time blocked; one usage; M2 denied",flush=True)
            finally:
                host.shutdown()
            # Reopen actual persistent stores, verify late fixture usage without replay.
            host,policy=open_host(False,lambda attempt,r,m:{"requests":1,"time_seconds":3,"tokens":3}
                if r.get("adapter_evidence",{}).get("terminal_evidence_id")=="synthetic-proof" else None)
            try:
                self.assertTrue(host.ledger.policy_snapshot("p")["campaign"]["accounting_blocked"])
                with host.execution_gate():
                    owner=host.authority.acquire({"route":"runtime-host"},recovery=True)
                    host._active_owner=owner
                    try:
                        policy.reconcile_verified_usage(attempt,request_id="late",expected_revision=host.ledger.status()["revision"])
                        with self.assertRaises(PermissionError):
                            policy.reconcile_verified_usage(attempt,request_id="late-again",expected_revision=host.ledger.status()["revision"])
                    finally:
                        host._active_owner=None;host.authority.release(owner)
                s=host.ledger.policy_snapshot("p",attempt_id=attempt.attempt_id)
                self.assertFalse(s["campaign"]["accounting_blocked"])
                self.assertEqual(s["job"]["observed"],{"requests":1,"time_seconds":3,"tokens":3})
                self.assertEqual(s["campaign"]["charged"],{"requests":1,"time_seconds":10})
                self.assertFalse(policy.planner_preflight(m)["eligible"])
                self.assertFalse(policy.authorize_stage({},{}))
                status=PlannerDomain(host).status("p","request-1")
                self.assertEqual(status["state"],"completed")
                self.assertEqual(status["usage"]["observed_tokens"],3)
                print("REOPEN: exact receipt reconciliation, charged cap preserved, no second launch",flush=True)
            finally:
                host.shutdown()

if __name__=="__main__":unittest.main(verbosity=2)
