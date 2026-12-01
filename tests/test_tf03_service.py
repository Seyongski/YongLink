"""TF03 policy service, isolated SQLite with explicit fixture authority/qualification.
No provider calls. Exact real-peer harness is recorded separately in TF03 evidence.
"""
import copy
import datetime as dt
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest

from tools.activation_a03_executors import Capability, Request
from tools.t020_scheduler import RuntimeLedger
from tools.tf03_service import PolicyService
from tools.activation_a01_host import RuntimeHost
from tools.t023_wiring import Attempt


class FixtureAuthority:
    def __init__(self, clock):
        self.clock=clock
        self.grants={}
        self.revoked=set()
        self.owner=None

    def grant(self, ref, *, current=True):
        g=self.grants[ref]
        if current and (ref in self.revoked or self.clock()>=g["expires_at"]):
            raise PermissionError("expired/revoked fixture grant")
        return copy.deepcopy(g)

    def lease(self):
        return (self.owner,"fixture") if self.owner else None


class FixtureHost:
    planner_binding=staticmethod(RuntimeHost.planner_binding)

    def __init__(self, root, service, clock, proof):
        self.authority=FixtureAuthority(clock)
        self.ledger=RuntimeLedger(root/"t023-runtime-scheduler.sqlite3",service.verify_ledger,
            create=True,activation_verify=service.verify_ledger,clock=clock)
        self.proof=proof
        self._active_owner=None

    def issue_grant(self, scope, proof):
        if proof is not self.proof:
            raise PermissionError("independent fixture human proof required")
        ref=("%064x"%(len(self.authority.grants)+1))
        self.authority.grants[ref]=copy.deepcopy(scope)
        return ref

    def revoke(self, ref):
        self.authority.revoked.add(ref)


def proposal(root):
    r=Request("codex","fixture-slot","fixture-model","fixture planner",str(root),10)
    attempt=Attempt("p","g","planner","plan","attempt",r.sha256)
    base={k:getattr(attempt,k) for k in ("project_id","graph_id","task_id","stage","attempt_id")}
    d=dict(base,queue_job_id="1"*32,request_sha256=r.sha256,provider=r.provider,
        account=r.account,model=r.model,subscription_only=True,caps={"requests":1,"time_seconds":10},
        quota_costs={},priority=0,not_before=0,activation={"stage_generation":0,
            "predecessor_receipt":None,"token_target":100})
    config=dict(agents={"w":{"provider":"codex","account":"fixture-slot","model":"worker"},
                        "v":{"provider":"antigravity-cli","account":"fixture-slot","model":"validator"}},
        requests={"task":"b"*64},worker_aliases=["w"],validator_aliases=["v"],budget_ref="c"*64)
    return attempt,dict(spec=d,request=vars(r),scope=dict(base,stage_generation=0,predecessor_receipt=None),
                       execution_id="2"*32,plan_config=config)


class PolicyServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.now=int(time.time())
        self.proof=object()
        self.ready=False
        self.cap=Capability("codex","fixture-slot","fixture-model","chatgpt_subscription",
            True,True,True,True,"subscription",True,True,True,"fixture-observation",
            self.now+120,binary_sha256="a"*64,quota_unit="percent",
            no_paid_fallback_verified=True,request_limit=1,timeout_limit_seconds=10,
            no_hidden_retry_verified=True,provider_deadline_verified=True,qualification_id="fixture")
        self.executor=SimpleNamespace(readiness=lambda *args:{"eligible":self.ready,
            "reasons":[] if self.ready else ["provider_not_qualified"]})
        self.service=PolicyService(self.executor,verify_workspace=lambda r:r.workspace==str(self.root),
            qualified_observation=lambda r:(self.cap,self.observation()),clock=lambda:self.now)
        self.host=FixtureHost(self.root,self.service,lambda:self.now,self.proof)
        self.service.bind_host(self.host)
        self.attempt,self.m=proposal(self.root)
        self.opts=dict(mode="manual_step_v1",limits={"requests":1,"time_seconds":10},
                       expires_at=self.now+180)

    def observation(self):
        stamp=lambda t:dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()
        return {"status":"cached","snapshot":{"provider":"codex","account":"fixture-slot",
                "snapshot_id":1,"observed_at":stamp(self.now),"buckets":[
                    {"pool":"fixture","window":"primary","metric":"percent","remaining":75,
                     "window_minutes":300,"reset_at":stamp(self.now+600)}]}}

    def approve(self,proof=None):
        d=self.service.review(self.m,**self.opts)
        return self.service.approve_policy(self.m,**self.opts,review_sha256=d["review_sha256"],
            expected_revision=d["ledger_revision"],request_id="policy",proof=self.proof if proof is None else proof)

    def ingest(self):
        self.service.ingest_verified(self.m,request_id="ingest",
            expected_revision=self.host.ledger.status()["revision"])

    def test_review_independent_from_provider_and_dispatch(self):
        before=self.host.ledger.path.read_bytes()
        review=self.service.review(self.m,**self.opts)
        self.assertTrue(review["policy_review_available"])
        self.assertFalse(review["eligible"])
        self.assertTrue(review["policy_approval_required"])
        self.assertEqual(before,self.host.ledger.path.read_bytes())
        with self.assertRaises(PermissionError):self.approve(True)
        self.assertIsNone(self.host.ledger.policy_snapshot("p")["campaign"])
        approved=self.approve()
        self.assertTrue(approved["policy_approval_current"])
        self.assertFalse(self.service.planner_preflight(self.m)["eligible"])
        self.assertFalse(self.host.ledger.status()["active"])
        self.assertFalse(self.service.authorize_plan({},{}))
        self.assertFalse(self.service.authorize_stage({},{}))
        with self.assertRaises(PermissionError):self.approve()

    def test_confirmation_separate_from_policy_and_quota(self):
        self.ready=True
        self.approve()
        self.assertFalse(self.service.planner_preflight(self.m)["eligible"])
        self.ingest()
        d=self.service.planner_preflight(self.m)
        self.assertTrue(d["eligible"],d)
        self.assertTrue(d["planner_confirmation_available"])
        self.assertFalse(d["planner_request_authorized"])
        self.assertFalse(d["m2_ready"])
        self.assertEqual(d["official_quota"]["windows"][0]["remaining_percent"],75)
        bound=self.service.bind_planner(self.m)
        self.assertFalse(self.service.authorize_material(self.attempt,bound,{}))
        ref=self.host.issue_grant(dict(purpose="planner",project_id="p",
              binding=self.host.planner_binding(self.attempt,bound),expires_at=self.now+60),self.proof)
        bound["grant_ref"]=bound["spec"]["approval_sha256"]=bound["scope"]["approval_digest"]=ref
        grant=self.host.authority.grant(ref)
        self.assertTrue(self.service.authorize_material(self.attempt,bound,grant))
        with self.assertRaises(PermissionError):
            self.service.ledger_evidence(self.attempt,"scheduler_enqueue",bound,grant)
        self.host._active_owner=self.host.authority.owner="owner"
        ev=self.service.ledger_evidence(self.attempt,"scheduler_enqueue",bound,grant)
        self.host.ledger.enqueue(bound["spec"],request_id="enqueue",expected_revision=2,evidence=ev)
        plan=self.host.ledger.preview()
        ev=self.service.ledger_evidence(self.attempt,"reserve",bound,grant)
        rid=self.host.ledger.reserve(plan,request_id="reserve",expected_revision=3,evidence=ev)["result"]
        ev=self.service.ledger_evidence(self.attempt,"start",bound,grant)
        self.host.ledger.start(self.attempt.attempt_id,rid,bound["execution_id"],
            self.attempt.request_sha,request_id="start",expected_revision=4,evidence=ev)
        ev=self.service.ledger_evidence(self.attempt,"launch",bound,grant)
        self.assertTrue(self.host.ledger.check_launch(self.attempt.attempt_id,rid,bound["execution_id"],
                                                      self.attempt.request_sha,evidence=ev))
        self.service.invalidate_evidence()
        self.host.revoke(ref)
        with self.assertRaises(PermissionError):
            self.host.ledger.check_launch(self.attempt.attempt_id,rid,bound["execution_id"],
                                         self.attempt.request_sha,evidence=ev)
        self.assertFalse(self.service.authorize_material(self.attempt,bound,grant))
        self.assertEqual(self.host.ledger.recovery_record()["reservation_id"],rid)

    def test_expiry_scope_and_revocation_fail_closed(self):
        self.ready=True
        self.approve()
        self.ingest()
        changed=copy.deepcopy(self.m);changed["plan_config"]["budget_ref"]="d"*64
        self.assertFalse(self.service.planner_preflight(changed)["eligible"])
        ref=self.host.ledger.policy_snapshot("p")["campaign"]["approval_sha256"]
        self.host.revoke(ref)
        self.assertFalse(self.service.planner_preflight(self.m)["eligible"])
        with self.assertRaises(PermissionError):self.service.bind_planner(self.m)

    def test_native_gate_cannot_be_promoted_by_qualification_callback(self):
        self.approve()
        with self.assertRaises(PermissionError):self.ingest()
        self.assertFalse(self.service.planner_preflight(self.m)["m1_ready"])
        self.assertIsNone(self.host.ledger.preview())


if __name__=="__main__":
    unittest.main()
