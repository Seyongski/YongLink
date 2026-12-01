"""Correction domain and exact local recovery. No actual provider I/O."""
import json
import hashlib
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tools.tf01_domain import RuntimeDomain, ConsentBroker, bind_production_domain
from tools.tf01_workflow import bootstrap_native
from tools.t023_wiring import Blocked, fingerprint
from tools.activation_a01_authority import Authority

CATALOG=Path(__file__).resolve().parents[1]/"providers/catalog.json"

@unittest.skipUnless(os.name=="nt" and os.environ.get("TF01_CORRECTION_FIXTURE")=="1","exact integrated disposable profile")
class DomainTests(unittest.TestCase):
    def test_migration_two_projects_replay_stale_scope_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            catalog=root/"catalog.dpapi"
            agents=[dict(provider_id="codex",account_slot="a",model_id="fixture-model",label="Codex",eligible=True),
                    dict(provider_id="antigravity-cli",account_slot="b",model_id="fixture-v",label="Antigravity",eligible=True)]
            accounts={"codex":"a","antigravity-cli":"b"}
            roles={"planner":[agents[0]],"worker":[agents[0]],"validator":[agents[1]]}
            budget=dict(attempt_limit=3,token_target=100,planner_attempts=1,worker_attempts=1,validator_attempts=1,reserve_attempts=0,estimated_input_per_attempt=1,estimated_output_per_attempt=2)
            payload=dict(name="Legacy",goal="Inventory",profile="text",workspace="",base_branch="",base_sha="",mode="review",roles=roles,budget=budget)
            legacy_id="a"*32
            legacy=dict(payload,id=legacy_id,state="draft",graph_id=None,revision=7)
            raw=Authority.seal({"Version":7,"Projects":{legacy_id:legacy},"Receipts":{"legacy-rid":{"Digest":"A"*64,"ProjectId":legacy_id}}})
            catalog.write_bytes(raw)
            decision=object()
            broker=ConsentBroker(lambda scope,sha,d:d is decision)
            def open_host(create):
                host,_=bootstrap_native(root,catalog_path=CATALOG,human=broker.confirm,verify_workspace=lambda r:Path(r.workspace).resolve()==root,create=create)
                domain,adapter=bind_production_domain(host,catalog_snapshot=lambda:dict(accounts=accounts.copy(),agents=[a for a in agents if a["provider_id"] in accounts]),
                    workspace_for=lambda pid:root,take_consent=broker.take,legacy_catalog=catalog,
                    cutover_verified=lambda p:p==catalog,expected_legacy_sha256=hashlib.sha256(raw).hexdigest(),timeout=10,policy_ttl=300)
                return host,domain,adapter
            host,domain,adapter=open_host(True)
            try:
                def command(action,rid,pid,p,rev=None):
                    req=dict(project_id=pid,request_id=rid,expected_revision=domain.ui_revision() if rev is None else rev,payload=p)
                    return req,fingerprint([action,req])
                self.assertEqual(domain.ui_scope()["projects"][0]["id"],legacy_id)
                self.assertGreaterEqual(domain.ui_revision(),7)
                self.assertEqual(domain.import_receipt()["project_ids"],[legacy_id])
                self.assertEqual(domain.import_receipt()["receipt_ids"],["legacy-rid"])
                req,d=command("project.save_draft","save2",None,dict(payload,name="Second"))
                result=domain.ui_command("project.save_draft",req,d)
                pid=result["data"]["project"]["id"]
                self.assertNotEqual(pid,legacy_id)
                self.assertEqual(len(domain.ui_scope()["projects"]),2)
                self.assertEqual(domain.ui_command("project.save_draft",req,d)["data"]["project"]["id"],pid)
                with self.assertRaises(Blocked):domain.ui_command("project.save_draft",req,"changed")
                stale,sd=command("project.save_draft","stale",pid,payload,rev=0)
                with self.assertRaises(Blocked):domain.ui_command("project.save_draft",stale,sd)
                old,od=command("project.save_draft","legacy-rid",legacy_id,payload)
                with self.assertRaises(Blocked):domain.ui_command("project.save_draft",old,od)
                req,d=command("policy.prepare","prepare",pid,{"mode":"manual_step_v1"})
                original=domain.planner.prepare
                def loss(*a,**k):
                    original(*a,**k)
                    raise RuntimeError("synthetic lost response after prepare commit")
                with patch.object(domain.planner,"prepare",side_effect=loss):
                    with self.assertRaises(RuntimeError):domain.ui_command("policy.prepare",req,d)
                prepared=domain.ui_command("policy.prepare",req,d)["data"]["project"]["prepared_plan_request_id"]
                self.assertEqual(prepared,host.authority.planner_request(pid)["request_id"])
                opts=domain._state()[2]["options"][pid]
                review=domain.planner.review(pid,prepared,**opts)
                approve,ad=command("policy.approve","approve",pid,dict(opts,plan_request_id=prepared,
                    review_sha256=review["review_sha256"],ledger_revision=review["ledger_revision"]))
                scope=domain.consent_scope("policy.approve",approve)
                with self.assertRaises(PermissionError):broker.accept(scope,True,command_digest=ad)
                broker.accept(scope,decision,command_digest=ad)
                original=domain.planner.approve_policy
                def approve_loss(*a,**k):
                    original(*a,**k)
                    raise RuntimeError("synthetic lost policy reply")
                with patch.object(domain.planner,"approve_policy",side_effect=approve_loss):
                    with self.assertRaises(RuntimeError):domain.ui_command("policy.approve",approve,ad)
                self.assertTrue(domain.ui_command("policy.approve",approve,ad)["data"]["replayed"])
                self.assertFalse(domain.planner.preflight(pid,prepared)["eligible"])
                self.assertIsNone(host.ledger.recovery_record())
                self.assertEqual(catalog.read_bytes(),raw)
                # Account loss hides both projects and denies exact ID reads.
                accounts.pop("antigravity-cli")
                self.assertEqual(domain.ui_scope()["projects"],[])
                with self.assertRaises(PermissionError):domain.ui_graph(pid)
                accounts["antigravity-cli"]="b"
                before=domain.ui_revision()
            finally:host.shutdown()
            host,domain,adapter=open_host(False)
            try:
                self.assertGreaterEqual(domain.ui_revision(),before)
                self.assertEqual(domain._project(pid)["prepared_plan_request_id"],prepared)
                self.assertEqual(len(domain.ui_scope()["projects"]),2)
                self.assertEqual(catalog.read_bytes(),raw)
                self.assertIsNone(host.ledger.recovery_record())
                with host.manager.usage.db() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)
            finally:host.shutdown()

@unittest.skipUnless(os.name=="nt","Windows DPAPI")
class QueueCancellationTests(unittest.TestCase):
    def test_queue_only_stop_and_cancelled_receipt(self):
        from test_tf01_workflow import NoExecution, Policy, config
        from tools.activation_a01_host import RuntimeHost
        from tools.execution_queue import ExecutionQueue, request_digest
        from tools.usage_manager import UsageManager
        from tools.t020_scheduler import RuntimeLedger
        from tools.t019_development import RuntimeStore
        from tools.tf01_workflow import TextWorkflow
        from tools.t023_wiring import Attempt
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            (root/"execution-queue").mkdir()
            queue=ExecutionQueue(root/"execution-queue"/"execution-queue.sqlite3")
            executor,policy=NoExecution(),Policy()
            usage=UsageManager(root/"usage.sqlite3",collector=executor.collector)
            ledger=RuntimeLedger(root/"t023-runtime-scheduler.sqlite3",policy.verify_ledger,create=True)
            proof=object()
            workflow=TextWorkflow(RuntimeStore(root/"runtime-graph.sqlite3"),policy,executor,lambda s,p:p is proof)
            host=RuntimeHost(root/"runtime-host",queue,ledger,executor.make_manager(usage,None),workflow)
            workflow.host=host
            host.initialize()
            try:
                host.set_enabled(True,0); host.lifecycle("p","start",0)
                req=dict(provider="codex",account="a",model="fixture-planner",prompt="inventory",workspace=str(root),timeout=10)
                a=Attempt("p","g","planner","plan",uuid.uuid4().hex,request_digest(req))
                scope={k:getattr(a,k) for k in ("project_id","graph_id","task_id","stage","attempt_id")}
                spec=dict(scope,queue_job_id=uuid.uuid4().hex,request_sha256=a.request_sha,provider="codex",account="a",model="fixture-planner",subscription_only=True,priority=0)
                m=dict(request=req,scope=scope,spec=spec,execution_id=uuid.uuid4().hex,plan_config=config())
                host.request_planner(a,m,proof,time.time()+120)
                self.assertTrue(host.tick())
                self.assertEqual(host.journal.record(a.attempt_id)[1],1)
                host.lifecycle("p","stop",1)
                self.assertTrue(host.tick())
                row=host.journal.record(a.attempt_id)
                self.assertEqual(row[1:3],(6,False))
                self.assertTrue(row[3]["no_effect_verified"])
                self.assertEqual(queue.runtime_get(spec["queue_job_id"])["state"],"cancelled")
                self.assertIsNone(ledger.recovery_record())
                with usage.db() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)
            finally:host.shutdown()


@unittest.skipUnless(os.name=="nt" and os.environ.get("TF01_CORRECTION_FIXTURE")=="1","exact integrated disposable profile")
class DomainProcessTests(unittest.TestCase):
    def test_production_domain_local_process_request_loss_and_reopen(self):
        """Actual A03/A06 registry + TF03 policy + RuntimeDomain; synthetic I/O."""
        import datetime as dt
        import sys
        from tools import activation_a03_executors as a
        from tools.execution_manager import ExecutionManager
        from tools.provider_registry import ProviderRegistry
        from tools.tf01_workflow import bootstrap
        from tools.tf03_service import PolicyService
        from tools.t023_wiring import STEPS
        from tools.t023_wiring_facade import dispatch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            exe=Path(sys.executable).resolve()
            with exe.open("rb") as f:binary=hashlib.file_digest(f,"sha256").hexdigest()
            now=int(time.time())
            cap=a.Capability("codex","fixture-slot","fixture-model","chatgpt_subscription",
                True,True,True,True,"subscription",True,True,True,"fixture-observation",
                now+600,binary_sha256=binary,quota_unit="percent",no_paid_fallback_verified=True,
                request_limit=1,timeout_limit_seconds=10,no_hidden_retry_verified=True,
                provider_deadline_verified=True,qualification_id="fixture")
            stamp=lambda t:dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()
            obs={"status":"cached","snapshot":{"provider":"codex","account":"fixture-slot",
                "snapshot_id":1,"observed_at":stamp(now),"buckets":[{"pool":"fixture","window":"primary","metric":"percent","remaining":75,
                "window_minutes":300,"reset_at":stamp(now+600)}]}}
            plan=json.dumps([{"id":"task","depends":[],"paths":[],"writer":"w","reviewer":"v"}])
            class Executor:
                def readiness(self,*args):return {"eligible":args==cap.identity,"reasons":["fixture_future_role_unqualified"]}
                def collector(self,*args):raise AssertionError("No native quota probe")
                def make_manager(self,usage,host):
                    def terminal(req,binding,c,event,status):
                        if status=="completed" and event.get("fixture_actual_model")==req.model and event.get("fixture_account")==req.account:
                            return a.CliTerminalEvidence(binding.execution_id,*req.identity,status,"synthetic-proof")
                    def authorize(req,binding,c,phase):
                        return (c==cap and binding.execution_id==host.authority.material(binding.attempt_id)["execution_id"]
                            and host.authority.lease() is not None and binding.request_sha256==req.sha256)
                    registry=a.ExecutorRegistry(ProviderRegistry.load(CATALOG),observe=lambda *_:cap,
                        authorize=authorize,cli_terminal_verifier=terminal)
                    return ExecutionManager(usage,executor_registry=registry)
                def authorize_text(self,attempt,m):return attempt.stage=="plan" and a.Request(**m["request"]).identity==cap.identity
                def reconcile_global(self,host):return True # explicit synthetic cross-route proof
                def verify_absent(self,*args):return False
                def verify_terminal(self,attempt,r,m):
                    return (r.get("process_absent") is True and r.get("adapter_evidence",{}).get("terminal_evidence_id")=="synthetic-proof"
                        and r.get("request_sha256")==attempt.request_sha and r.get("execution_id")==m["execution_id"])
                def verify_output(self,attempt,r,result,m):return self.verify_terminal(attempt,r,m) and result.get("output_text")==plan
            agents=[dict(provider_id="codex",account_slot="fixture-slot",model_id="fixture-model",label="Codex",eligible=True),
                    dict(provider_id="antigravity-cli",account_slot="fixture-slot",model_id="validator",label="Antigravity",eligible=True)]
            decision=object()
            broker=ConsentBroker(lambda scope,sha,d:d is decision)
            def open_host(create):
                ex=Executor()
                policy=PolicyService(ex,verify_workspace=lambda r:Path(r.workspace).resolve()==root,
                    qualified_observation=lambda req:(cap,obs))
                host=bootstrap(root,policy=policy,executor=ex,human=broker.confirm,create=create,start_loop=False)
                domain,adapter=bind_production_domain(host,catalog_snapshot=lambda:dict(accounts={"codex":"fixture-slot","antigravity-cli":"fixture-slot"},agents=agents),
                    workspace_for=lambda pid:root,take_consent=broker.take,legacy_catalog=root/"catalog.dpapi",
                    expected_legacy_sha256=hashlib.sha256(b"").hexdigest(),cutover_verified=lambda path:path==root/"catalog.dpapi",
                    timeout=10,policy_ttl=480)
                return host,domain,adapter
            host,domain,adapter=open_host(True)
            try:
                def req(rid,pid,p):
                    return dict(project_id=pid,request_id=rid,expected_revision=domain.ui_revision(),payload=p)
                def call(action,r):
                    response=dispatch(action,r,adapter)
                    self.assertTrue(response["ok"],response)
                    return response["data"]
                roles={"planner":[agents[0]],"worker":[agents[0]],"validator":[agents[1]]}
                budget=dict(attempt_limit=3,token_target=100,planner_attempts=1,worker_attempts=1,validator_attempts=1,reserve_attempts=0,estimated_input_per_attempt=1,estimated_output_per_attempt=2)
                payload=dict(name="Local process",goal="Inventory",profile="text",workspace="",base_branch="",base_sha="",mode="review",roles=roles,budget=budget)
                pid=call("project.save_draft",req("save",None,payload))["project"]["id"]
                rid=call("policy.prepare",req("prepare",pid,{"mode":"manual_step_v1"}))["project"]["prepared_plan_request_id"]
                review=call("policy.review",{"project_id":pid,"payload":{"plan_request_id":rid}})
                opts={k:review[k] for k in ("mode","limits","expires_at","review_sha256","ledger_revision")}
                approval=req("policy",pid,dict(opts,plan_request_id=rid))
                broker.accept(domain.consent_scope("policy.approve",approval),decision,command_digest=fingerprint(["policy.approve",approval]))
                call("policy.approve",approval)
                domain.planner.ingest_verified(pid,rid,observation_request_id="ingest",expected_revision=host.ledger.status()["revision"])
                self.assertTrue(domain.planner.preflight(pid,rid)["eligible"])
                host.set_enabled(True,0);host.lifecycle(pid,"start",0)
                launch=req(rid,pid,{"intent":"request_plan"})
                broker.accept(domain.consent_scope("plan.request",launch),decision,command_digest=fingerprint(["plan.request",launch]))
                original=domain.planner.request
                def lose_reply(*args,**kwargs):
                    original(*args,**kwargs)
                    raise RuntimeError("lost command reply after journal commit")
                with patch.object(domain.planner,"request",side_effect=lose_reply):
                    failed=dispatch("plan.request",launch,adapter)
                    self.assertFalse(failed["ok"])
                # The same command is reconciled without consuming another proof.
                self.assertTrue(call("plan.request",launch)["replayed"])
                self.assertEqual(domain.command_status(pid,rid,fingerprint(["plan.request",launch]))["data"]["state"],"committed")
                events=[{"type":"item.completed","item":{"type":"agent_message","text":plan}},
                        {"type":"turn.completed","usage":{"input_tokens":3},"fixture_actual_model":"fixture-model","fixture_account":"fixture-slot"}]
                script=root/"transport.py"
                script.write_text("import json; [print(json.dumps(x),flush=True) for x in "+repr(events)+"]",encoding="utf-8")
                with patch.object(a,"build_command",return_value=([str(exe),"-B",str(script)],None)) as command, patch.object(a,"preflight"):
                    for i in range(len(STEPS)): self.assertTrue(host.tick(),f"step {i}")
                    command.assert_called_once()
                status=call("plan.get",{"project_id":pid,"payload":{"plan_request_id":rid}})
                self.assertEqual(status["state"],"completed")
                self.assertEqual(status["actual_model"],"fixture-model")
                self.assertIsNone(status["usage"]["observed_tokens"])
                self.assertFalse(domain.ui_capabilities()["plan.approve_start"])
                self.assertEqual(host.workflow.project_graph(pid).ready(),[])
                self.assertEqual(call("graph.get",{"project_id":pid})["plan_sha"],status["plan_sha"])
                with host.manager.usage.db() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],1)
                rev=domain.ui_revision()
            finally:host.shutdown()
            host,domain,adapter=open_host(False)
            try:
                self.assertGreaterEqual(domain.ui_revision(),rev)
                self.assertEqual(domain.planner.status(pid,rid)["plan_sha"],status["plan_sha"])
                self.assertEqual(domain.ui_command("plan.request",launch,fingerprint(["plan.request",launch]))["data"]["project"]["graph_id"],status["graph_id"])
                with host.manager.usage.db() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],1)
                self.assertFalse(domain.ui_capabilities()["plan.approve_start"])
            finally:host.shutdown()


def _crash_domain(root, create):
    agents=[dict(provider_id="codex",account_slot="a",model_id="fixture-model",label="Codex",eligible=True),
            dict(provider_id="antigravity-cli",account_slot="b",model_id="fixture-v",label="Antigravity",eligible=True)]
    # This fixture never grants authority or launches a model.
    broker=ConsentBroker(lambda scope,sha,d:False)
    host,_=bootstrap_native(root,catalog_path=CATALOG,human=broker.confirm,
        verify_workspace=lambda r:Path(r.workspace).resolve()==root,create=create)
    domain,adapter=bind_production_domain(host,catalog_snapshot=lambda:dict(accounts={"codex":"a","antigravity-cli":"b"},agents=agents),
        workspace_for=lambda pid:root,take_consent=broker.take,legacy_catalog=root/"catalog.dpapi",
        expected_legacy_sha256=hashlib.sha256(b"").hexdigest(),cutover_verified=lambda p:p==root/"catalog.dpapi",
        timeout=10,policy_ttl=300)
    return host,domain,adapter,agents


def _force_exit_after_prepare(root):
    root=Path(root).resolve()
    host,domain,adapter,agents=_crash_domain(root,True)
    try:
        payload=dict(name="Crash",goal="Inventory",profile="text",workspace="",base_branch="",base_sha="",mode="review",
            roles={"planner":[agents[0]],"worker":[agents[0]],"validator":[agents[1]]},
            budget={"attempt_limit":3,"token_target":100})
        save=dict(project_id=None,request_id="save-crash",expected_revision=domain.ui_revision(),payload=payload)
        pid=domain.ui_command("project.save_draft",save,fingerprint(["project.save_draft",save]))["data"]["project"]["id"]
        req=dict(project_id=pid,request_id="prepare-crash",expected_revision=domain.ui_revision(),payload={"mode":"manual_step_v1"})
        (root/"test-command.json").write_text(json.dumps(req),encoding="utf-8")
        original=domain.planner.prepare
        def crash(*args,**kwargs):
            original(*args,**kwargs)
            # OS exits without Python cleanup, before domain receipt commit.
            os._exit(73)
        with patch.object(domain.planner,"prepare",side_effect=crash):
            domain.ui_command("policy.prepare",req,fingerprint(["policy.prepare",req]))
    finally:host.shutdown()


@unittest.skipUnless(os.name=="nt" and os.environ.get("TF01_CORRECTION_FIXTURE")=="1","exact integrated disposable profile")
class DomainHardExitTests(unittest.TestCase):
    def test_force_exit_after_prepare_reconcile_on_new_process(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            code="import sys;sys.path.insert(0,'tests');from test_tf01_correction import _force_exit_after_prepare;_force_exit_after_prepare(sys.argv[1])"
            child=subprocess.run([sys.executable,"-B","-c",code,str(root)],stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=120)
            self.assertEqual(child.returncode,73,child.stderr.decode("utf-8","replace"))
            req=json.loads((root/"test-command.json").read_text(encoding="utf-8"))
            host,domain,adapter,_=_crash_domain(root,False)
            try:
                receipt=domain.command_status(req["project_id"],req["request_id"],fingerprint(["policy.prepare",req]))
                self.assertEqual(receipt["data"]["state"],"committed")
                result=domain.ui_command("policy.prepare",req,fingerprint(["policy.prepare",req]))
                self.assertTrue(result["data"]["replayed"])
                rid=result["data"]["project"]["prepared_plan_request_id"]
                self.assertEqual(host.authority.planner_request(req["project_id"])["request_id"],rid)
                self.assertFalse(host.journal.in_progress())
                self.assertIsNone(host.ledger.recovery_record())
                with host.manager.usage.db() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)
            finally:host.shutdown()


@unittest.skipUnless(os.name=="nt" and os.environ.get("TF01_CORRECTION_FIXTURE")=="1","exact integrated disposable profile")
class DomainCancelTests(unittest.TestCase):
    def test_tf04_planner_cancel_before_queue_with_execution_gate_busy(self):
        """Exact C# plan.cancel DTO; stop signal does not wait on provider gate."""
        from test_tf01_workflow import NoExecution,Policy
        from tools.tf01_workflow import bootstrap
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            class Executor(NoExecution):
                def readiness(self,*args):return {"eligible":False,"reasons":["fixture"]}
            ex=Executor()
            proof=object()
            host=bootstrap(root,policy=Policy(),executor=ex,human=lambda scope,p:p is proof,
                create=True,start_loop=False)
            agents=[dict(provider_id="codex",account_slot="a",model_id="fixture-planner",label="Codex",eligible=True),
                    dict(provider_id="antigravity-cli",account_slot="b",model_id="fixture-v",label="Antigravity",eligible=True)]
            domain,adapter=bind_production_domain(host,catalog_snapshot=lambda:dict(accounts={"codex":"a","antigravity-cli":"b"},agents=agents),
                workspace_for=lambda pid:root,take_consent=lambda *_:None,legacy_catalog=root/"catalog.dpapi",
                expected_legacy_sha256=hashlib.sha256(b"").hexdigest(),cutover_verified=lambda p:p==root/"catalog.dpapi",timeout=10,policy_ttl=300)
            try:
                payload=dict(name="Cancel",goal="Inventory",profile="text",workspace="",base_branch="",base_sha="",mode="review",
                    roles={"planner":[agents[0]],"worker":[agents[0]],"validator":[agents[1]]},budget={"attempt_limit":3,"token_target":100})
                save=dict(project_id=None,request_id="save",expected_revision=domain.ui_revision(),payload=payload)
                pid=domain.ui_command("project.save_draft",save,fingerprint(["project.save_draft",save]))["data"]["project"]["id"]
                prepare=dict(project_id=pid,request_id="prepare",expected_revision=domain.ui_revision(),payload={"mode":"manual_step_v1"})
                rid=domain.ui_command("policy.prepare",prepare,fingerprint(["policy.prepare",prepare]))["data"]["project"]["prepared_plan_request_id"]
                m=domain.planner._proposal(pid,rid)
                a=domain.planner._attempt(m)
                host.set_enabled(True,0);host.lifecycle(pid,"start",0)
                host.request_planner(a,m,proof,time.time()+120)  # explicit synthetic authority only
                req=dict(project_id=pid,job_id=m["spec"]["queue_job_id"],attempt_id=a.attempt_id,
                         expected_revision=domain.ui_revision(),request_id="stop",payload={"plan_request_id":rid})
                wrong=dict(req,attempt_id="other",request_id="wrong")
                with self.assertRaises(Blocked):domain.ui_command("queue.cancel",wrong,fingerprint(["queue.cancel",wrong]))
                ready=threading.Event();done=threading.Event()
                def occupied():
                    with host.execution_gate():
                        ready.set()
                        done.wait(30)
                thread=threading.Thread(target=occupied)
                thread.start()
                self.assertTrue(ready.wait(10))
                try:
                    result=domain.ui_command("queue.cancel",req,fingerprint(["queue.cancel",req]))
                    self.assertTrue(result["ok"])
                    self.assertEqual(host.authority.project(pid)[0],"stopping")
                finally:
                    done.set()
                    thread.join(30)
                self.assertFalse(thread.is_alive())
                self.assertTrue(host.tick())
                self.assertEqual(domain.planner.status(pid,rid)["state"],"cancelled")
                self.assertTrue(domain.planner.status(pid,rid)["no_effect_verified"])
                self.assertEqual(domain.command_status(pid,"stop",fingerprint(["queue.cancel",req]))["data"]["state"],"committed")
                with host.manager.usage.db() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],0)
            finally:host.shutdown()
