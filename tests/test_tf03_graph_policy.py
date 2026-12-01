"""Exact integrated TF01+TF02 peers, real temp DB, synthetic local transport only."""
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
from tools.tf03_service import PolicyService

CATALOG = Path(__file__).resolve().parents[1] / "providers/catalog.json"
PROOF = object()


@unittest.skipUnless(os.name == "nt" and os.environ.get("TF01_PEER_FIXTURE") == "1",
                     "explicit disposable exact integrated Windows fixture")
class GraphPolicyTests(unittest.TestCase):
    def setUp(self):
        from tools.tf01_workflow import bootstrap, PlannerDomain
        self.bootstrap, self.Domain = bootstrap, PlannerDomain
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.exe = Path(sys.executable).resolve()
        with self.exe.open("rb") as f:
            self.binary = hashlib.file_digest(f, "sha256").hexdigest()
        self.expiry = int(time.time()) + 600
        self.tasks = {"a": "Write a short inventory note", "b": "Summarize the inventory note"}
        self.config = dict(agents={
            "w": dict(provider="codex", account="slot-w", model="fixture-worker"),
            "v": dict(provider="antigravity-cli", account="slot-v", model="fixture-validator")},
            requests={k: hashlib.sha256(v.encode()).hexdigest() for k,v in self.tasks.items()},
            worker_aliases=["w"], validator_aliases=["v"], budget_ref="b"*64)
        self.plan = json.dumps([
            {"id":"a","depends":[],"paths":[],"writer":"w","reviewer":"v"},
            {"id":"b","depends":["a"],"paths":[],"writer":"w","reviewer":"v"}])
        self.identities = [("codex","slot-p","fixture-planner"),
                           ("codex","slot-w","fixture-worker"),
                           ("antigravity-cli","slot-v","fixture-validator")]
        self.observations = {}
        self.counter = 0
        self.usage_available = False
        self.review_pass = True
        self.launches = []
        self.host = None
        self.addCleanup(self.close)
        for identity in self.identities:
            self.refresh(identity)
        self.open(True)

    def refresh(self, identity):
        provider,account,model = identity
        now=time.time()
        self.counter+=1
        cap=a.Capability(provider,account,model,a.ROUTES[provider][1],
            True,True,True,True,"subscription",True,True,True,
            "fixture-obs-"+str(self.counter),self.expiry,binary_sha256=self.binary,
            quota_unit="percent",no_paid_fallback_verified=True,request_limit=1,
            timeout_limit_seconds=10,no_hidden_retry_verified=True,
            provider_deadline_verified=True,qualification_id="fixture")
        stamp=lambda off:dt.datetime.fromtimestamp(now+off,dt.timezone.utc).isoformat()
        obs={"status":"cached","snapshot":{"provider":provider,"account":account,
            "snapshot_id":self.counter,"observed_at":stamp(0),"buckets":[
                {"pool":"pool-"+account,"window":"primary","metric":"percent","remaining":75,
                 "window_minutes":300,"reset_at":stamp(900)}]}}
        self.observations[identity]=(cap,obs)

    def close(self):
        if self.host is not None:
            self.host.shutdown()
            self.host=None

    def open(self, create):
        t=self
        class Executor:
            def readiness(self,*identity):
                return {"eligible":identity in t.observations,"reasons":["fixture_unknown"]}

            def collector(self,*args):
                raise AssertionError("no implicit provider probe")

            def make_manager(self,usage,host):
                def observe(req,binding):
                    return t.observations[req.identity][0]
                def authorize(req,binding,cap,phase):
                    m=host.authority.material(binding.attempt_id)
                    return (m["execution_id"]==binding.execution_id
                            and req.sha256==binding.request_sha256
                            and host.authority.lease() is not None)
                def terminal(req,binding,cap,event,status):
                    if (status=="completed" and event.get("fixture_model")==req.model
                            and event.get("fixture_account")==req.account):
                        return a.CliTerminalEvidence(binding.execution_id,*req.identity,status,"fixture-terminal")
                    return None
                return ExecutionManager(usage,executor_registry=a.ExecutorRegistry(
                    ProviderRegistry.load(CATALOG),observe=observe,authorize=authorize,
                    cli_terminal_verifier=terminal))

            def authorize_text(self,attempt,m):
                return a.Request(**m["request"]).identity in t.observations

            def reconcile_global(self,host):
                return True  # fixture, no external provider

            def verify_absent(self,*args):
                return False

            def verify_terminal(self,attempt,r,m):
                return (r.get("process_absent") is True
                        and r.get("adapter_evidence",{}).get("terminal_evidence_id")=="fixture-terminal"
                        and r.get("execution_id")==m["execution_id"]
                        and r.get("request_sha256")==attempt.request_sha
                        and all(r.get(k)==m["request"][k] for k in ("provider","account","model")))

            def verify_output(self,attempt,r,result,m):
                return self.verify_terminal(attempt,r,m) and hashlib.sha256(
                    result["output_text"].encode()).hexdigest()==result["output_sha256"]

        def verified_usage(attempt,r,m):
            if not self.usage_available:
                return None
            # Explicit synthetic provider evidence, NOT local elapsed or real telemetry.
            if r.get("adapter_evidence",{}).get("terminal_evidence_id")=="fixture-terminal":
                return {"requests":1,"time_seconds":2,"tokens":3}
            return None

        policy=PolicyService(Executor(),verify_workspace=lambda r:Path(r.workspace).resolve()==self.root,
            qualified_observation=lambda r:self.observations[r.identity],verify_usage=verified_usage,
            task_text=lambda project,task,sha:self.tasks[task] if project=="p" else None)
        self.host=self.bootstrap(self.root,policy=policy,executor=policy.executor,
            human=lambda scope,proof:proof is PROOF,create=create,start_loop=False)
        self.policy=policy
        self.domain=self.Domain(self.host)

    def command(self,provider,model,prompt,workspace,timeout):
        identity=next(i for i in self.identities if i[0]==provider and i[2]==model)
        self.launches.append(identity)
        if model=="fixture-planner":
            text=self.plan
        elif model=="fixture-worker":
            text="fixture deliverable " + str(len(self.launches))
        else:
            data=json.loads(prompt.split("\n",1)[1])
            text=json.dumps(dict(output_sha256=data["output_sha256"],
                passed=self.review_pass,findings=[]))
        terminal=dict(fixture_model=model,fixture_account=identity[1])
        if provider=="codex":
            events=[{"type":"item.completed","item":{"type":"agent_message","text":text}},
                dict(type="turn.completed",usage={"input_tokens":3},**terminal)]
        else:
            events=[dict(event="result",result=dict(status="SUCCESS",response=text,
                usage={"input_tokens":3}),**terminal)]
        f=self.root/"fixture-transport.py"
        f.write_text("import json\nfor event in "+repr(events)+":\n    print(json.dumps(event),flush=True)\n",
                     encoding="utf-8")
        return [str(self.exe),"-B",str(f)],None

    def run_attempt(self):
        from tools.t023_wiring import STEPS
        before=len(self.launches)
        with patch.object(a,"build_command",side_effect=self.command),patch.object(a,"preflight"):
            for i in range(len(STEPS)):
                self.assertTrue(self.host.tick(),f"step {i}")
        self.assertEqual(len(self.launches),before+1)

    def start_planner(self, *, allow_graph=True, mode="limited_subscription_v1", requests=5):
        self.domain.prepare("p","planner-request",description="inventory",plan_config=self.config,
            provider="codex",account="slot-p",model="fixture-planner",workspace=str(self.root),
            timeout=10,token_target=100)
        opts=dict(mode=mode,limits={"requests":requests,"time_seconds":requests*10},
                  expires_at=self.expiry,allow_graph=allow_graph)
        review=self.domain.review("p","planner-request",**opts)
        self.domain.approve_policy("p","planner-request",**opts,review_sha256=review["review_sha256"],
            expected_revision=review["ledger_revision"],policy_request_id="policy",proof=PROOF)
        self.domain.ingest_verified("p","planner-request",observation_request_id="obs",
            expected_revision=self.host.ledger.status()["revision"])
        self.host.set_enabled(True,0)
        self.host.lifecycle("p","start",0)
        self.domain.request("p","planner-request",proof=PROOF,expires_at=self.expiry)
        self.run_attempt()
        self.planner=self.host.journal.planner_for_project("p")[0]
        self.graph_id=self.planner.graph_id

    def graph(self):
        return self.host.workflow.graph(self.graph_id)

    def approve(self):
        g=self.graph()
        with self.host.execution_gate():
            return self.host.approve_plan(g,PROOF,self.expiry,request_id="graph-approve",
                expected_version=g.status()["version"])

    def reconcile_planner(self):
        with self.host.execution_gate():
            owner=self.host.authority.acquire({"route":"runtime-host"},recovery=True)
            self.host._active_owner=owner
            try:
                self.policy.reconcile_verified_usage(self.planner,request_id="reconcile",
                    expected_revision=self.host.ledger.status()["revision"])
            finally:
                self.host._active_owner=None
                self.host.authority.release(owner)

    def ingest_stage(self,task,stage):
        identity=self.identities[1 if stage=="implement" else 2]
        self.refresh(identity)
        with self.host.execution_gate():
            self.policy.ingest_stage_verified("p",self.graph_id,task_id=task,stage=stage,
                request_id="obs-"+task+"-"+stage,expected_revision=self.host.ledger.status()["revision"])

    def test_unknown_settlement_then_distinct_graph_grant_two_roles_dependencies_restart(self):
        self.start_planner()
        self.assertFalse(self.host.tick())  # Planner grant alone never dispatches
        self.assertTrue(self.policy.usage_projection(self.planner)["accounting_unknown"])
        with self.assertRaises((PermissionError,RuntimeError)):
            self.approve()
        self.close()
        self.open(False)
        with self.assertRaises(PermissionError):
            self.reconcile_planner()
        self.usage_available=True
        self.reconcile_planner()
        with self.assertRaises(PermissionError):
            self.reconcile_planner()
        self.assertEqual(self.policy.usage_projection(self.planner)["provider_requests"],1)
        self.assertEqual(self.policy.usage_projection(self.planner)["project_charged"],{"requests":1,"time_seconds":10})
        self.approve()
        self.assertEqual(self.graph().ready(),[("a","implement")])
        self.assertFalse(self.host.tick()) # no fresh ingested stage quota
        with self.assertRaises((PermissionError,RuntimeError)):
            self.ingest_stage("b","implement")
        self.ingest_stage("a","implement")
        self.run_attempt()
        self.assertEqual(self.graph().ready(),[("a","review")])
        self.close()
        self.open(False)
        self.ingest_stage("a","review")
        self.run_attempt()
        self.assertEqual(self.graph().ready(),[("b","implement")])
        self.ingest_stage("b","implement")
        self.run_attempt()
        self.ingest_stage("b","review")
        self.run_attempt()
        self.assertFalse(self.host.tick())
        self.assertEqual(len(self.launches),5)
        self.assertEqual(len(set(self.launches)),3)
        status=self.host.ledger.status()["projects"]["p"]
        self.assertEqual(status["remaining"],{"requests":0,"time_seconds":0})
        self.assertEqual(status["observed"]["requests"],5)
        self.assertFalse(status["accounting_blocked"])
        with self.host.manager.usage.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],5)

    def test_failure_stops_dependents_and_no_automatic_retry(self):
        self.usage_available=True
        self.start_planner()
        self.approve()
        self.ingest_stage("a","implement")
        self.run_attempt()
        self.review_pass=False
        self.ingest_stage("a","review")
        self.run_attempt()
        self.assertEqual(self.graph().status()["rows"]["a"]["review"]["state"],"failed")
        self.assertFalse(self.host.tick())
        self.assertEqual(len(self.launches),3)

    def test_graph_revocation_and_legacy_scope_denial(self):
        self.usage_available=True
        self.start_planner()
        self.approve()
        self.ingest_stage("a","implement")
        with self.host.execution_gate():
            self.host.revoke(self.graph().status()["approved"])
            self.policy.invalidate_evidence()
        # Current TF01 may surface revoked grant as Blocked instead of idle;
        # either outcome must never launch.
        try:
            self.assertFalse(self.host.tick())
        except RuntimeError:
            pass
        self.assertEqual(len(self.launches),1)
        self.close()
        self.open(False)
        self.assertEqual(len(self.launches),1)
        self.assertFalse(self.policy.authorize_plan(self.graph().approval_preview(),
            {"purpose":"planner","project_id":"p","binding":self.graph().approval_preview(),
             "expires_at":self.expiry}))

    def test_insufficient_graph_budget_denied(self):
        self.usage_available=True
        self.start_planner(requests=3)
        dto=self.policy.graph_review("p",self.graph_id,expires_at=self.expiry)
        self.assertFalse(dto["graph_approval_available"])
        self.assertIn("graph_budget_insufficient",dto["reason_codes"])
        with self.assertRaises((PermissionError,RuntimeError)):
            self.approve()
        self.assertFalse(self.host.tick())
        self.assertEqual(len(self.launches),1)

    def test_planner_only_budget_never_expands(self):
        self.usage_available=True
        self.start_planner(allow_graph=False)
        with self.assertRaises((PermissionError,RuntimeError)):
            self.approve()
        self.assertFalse(self.host.tick())
        self.assertEqual(len(self.launches),1)


if __name__=="__main__":
    unittest.main()
