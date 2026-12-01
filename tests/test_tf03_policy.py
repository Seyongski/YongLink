"""Phase B only. Synthetic capability/authority; real disposable SQLite, no CLI."""
import datetime as dt
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from tools.activation_a03_executors import Capability, ROUTES
from tools.t020_scheduler import RuntimeLedger
from tools.tf03_policy import simulate_host_policy


class TF03PolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "t023-runtime-scheduler.sqlite3"
        self.now = 2000000000
        self.proof = object()
        self.calls = []
        self.denied = set()
        self.counter = 0
        self.ledger = self.open(create=True)

    def verify(self, op, scope, evidence):
        # Fixture only: production independently verifies all bound evidence.
        self.calls.append((op, scope))
        return evidence is self.proof and op not in self.denied

    def open(self, create=False):
        return RuntimeLedger(self.path, self.verify, create=create,
                             activation_verify=self.verify, clock=lambda: self.now)

    def args(self):
        self.counter += 1
        return dict(request_id="cmd-"+str(self.counter),
                    expected_revision=self.ledger.status()["revision"], evidence=self.proof)

    def cap(self, provider="codex"):
        return Capability(provider=provider, account="acct", model="exact-model",
            auth_mode=ROUTES[provider][1], authenticated=True, listed=True, runnable=True,
            verified=True, billing="subscription", entitlement_verified=True,
            identity_verified=True, isolation_verified=True, observation_id="obs",
            expires_at=self.now+180, binary_sha256="1"*64, quota_unit="percent",
            no_paid_fallback_verified=True, request_limit=1, timeout_limit_seconds=60,
            no_hidden_retry_verified=True, provider_deadline_verified=True,
            qualification_id="qualified")

    def campaign(self, mode="limited_subscription_v1"):
        return {"limits":{"requests":2,"time_seconds":60},
                "approval_sha256":"a"*64,
                "policy":{"mode":mode,"scope_sha256":"c"*64,"expires_at":self.now+300}}

    def persist(self, mode="limited_subscription_v1", project="p"):
        p = self.campaign(mode)
        self.ledger.campaign(project,p["limits"],p["approval_sha256"],policy=p["policy"],**self.args())

    def spec(self, c, attempt="attempt", project="p"):
        return {"project_id":project,"graph_id":"graph","task_id":"task-"+attempt,
                "stage":"plan","attempt_id":attempt,"queue_job_id":"q-"+attempt,
                "request_sha256":"b"*64,"approval_sha256":"d"*64,
                "campaign_approval_sha256":"a"*64,"provider":c.provider,
                "account":c.account,"model":c.model,"subscription_only":True,
                "caps":{"requests":1,"time_seconds":30},"quota_costs":{},
                "priority":0,"not_before":0,
                "activation":{"scope_sha256":"c"*64,"capability_sha256":c.sha256,
                    "expires_at":int(c.expires_at),"token_target":1200,
                    "stage_generation":0,"predecessor_receipt":None}}

    def ingest(self, provider="codex", sid=1, percent=62.5, account="acct"):
        stamp = lambda delta: dt.datetime.fromtimestamp(self.now+delta,dt.timezone.utc).isoformat()
        q = {"status":"cached","snapshot":{"provider":provider,"account":account,
             "snapshot_id":sid,"observed_at":stamp(0),"buckets":[
             {"pool":"official","window":"primary","metric":"percent","remaining":percent,
              "reset_at":stamp(300),"window_minutes":5},
             {"pool":"official","window":"secondary","metric":"percent","remaining":75,
              "reset_at":stamp(600),"window_minutes":10080}]}}
        return self.ledger.ingest(provider,account,q,**self.args())

    def simulate(self, c, spec=None, campaign=None, **overrides):
        args = dict(capability=c,route_available=True,workspace_verified=True,
                    policy_verified=True,approval_current=True,evidence=self.proof,campaign=campaign)
        args.update(overrides)
        return simulate_host_policy(self.ledger,self.spec(c) if spec is None else spec,**args)

    def test_prospective_both_providers_native_percent_read_only(self):
        for provider in ("codex","antigravity-cli"):
            with self.subTest(provider=provider):
                c = self.cap(provider)
                self.ingest(provider)
                before = self.path.read_bytes()
                status = self.ledger.status()
                dto = self.simulate(c,campaign=self.campaign())
                self.assertTrue(dto["eligible"])
                self.assertEqual(dto["policy_mode"],"limited")
                self.assertEqual(dto["quota_state"],"fresh")
                self.assertEqual(dto["official_quota"]["windows"][0]["remaining_percent"],62.5)
                self.assertEqual(dto["official_quota"]["windows"][0]["unit"],"percent")
                self.assertNotIn("tokens",dto["hard_caps"])
                self.assertEqual(dto["token_target"],1200)
                self.assertTrue(dto["project_budget"]["prospective"])
                self.assertEqual(before,self.path.read_bytes())
                self.assertEqual(status,self.ledger.status())
                self.assertEqual(self.calls[-1][0],"activation_v1:simulate")
                self.assertEqual(self.calls[-1][1]["data"]["activation"]["capability_sha256"],c.sha256)
                self.assertEqual(self.calls[-1][1]["official_advisory"]["snapshot_id"],1)

    def test_current_manual_approval_and_revocation(self):
        c=self.cap()
        self.persist("manual_step_v1")
        self.ingest()
        self.assertTrue(self.simulate(c)["eligible"])
        self.assertFalse(self.simulate(c,approval_current=False)["eligible"])
        self.assertIn("policy_approval_current",self.simulate(c,approval_current=False)["reason_codes"])
        self.denied.add("activation_v1:simulate")
        denied=self.simulate(c)
        self.assertFalse(denied["eligible"])
        self.assertFalse(denied["policy_approval_current"])
        self.assertIn("host_policy_evidence_unverified",denied["reason_codes"])
        self.assertFalse(self.simulate(c,evidence=True)["eligible"])

    def test_missing_wrong_stale_or_unqualified_capability(self):
        c=self.cap()
        self.persist()
        self.ingest()
        for bad in (replace(c,model="wrong"),replace(c,account="wrong"),
                    replace(c,expires_at=self.now-1),replace(c,qualification_id=None),
                    replace(c,verified=False),replace(c,identity_verified=False)):
            with self.subTest(bad=bad):
                dto=self.simulate(c,capability=bad)
                self.assertFalse(dto["eligible"])
                self.assertFalse(dto["mode_supported"])
        dto=self.simulate(c,capability=replace(c,observation_id="different"))
        self.assertFalse(dto["eligible"])

    def test_no_paid_fallback_and_hard_bounds_not_advisory(self):
        self.persist()
        self.ingest()
        for changed, gate in (({"billing":"metered"},"entitlement_verified"),
                              ({"no_paid_fallback_verified":False},"no_paid_fallback"),
                              ({"request_limit":2},"enforceable_limits_verified"),
                              ({"no_hidden_retry_verified":False},"enforceable_limits_verified"),
                              ({"provider_deadline_verified":False},"enforceable_limits_verified"),
                              ({"isolation_verified":False},"enforceable_limits_verified"),
                              ({"timeout_limit_seconds":20},"enforceable_limits_verified"),
                              ({"hard_token_cap":1200},"enforceable_limits_verified")):
            with self.subTest(changed=changed):
                c=replace(self.cap(),**changed)
                dto=self.simulate(c)
                self.assertFalse(dto["eligible"])
                self.assertFalse(dto[gate])
                self.assertIn(gate,dto["reason_codes"])

    def test_quota_missing_exhausted_stale_and_shared_pool(self):
        c=self.cap()
        self.persist()
        self.assertIn("quota_missing",self.simulate(c)["reason_codes"])
        self.ingest(percent=0)
        self.assertEqual(self.simulate(c)["quota_state"],"exhausted")
        self.now+=1
        self.ingest(sid=2)
        self.assertTrue(self.simulate(c)["eligible"])
        self.now+=61
        self.assertEqual(self.simulate(c)["quota_state"],"stale")
        self.ingest(sid=3,account="alias")
        self.assertIn("ambiguous_shared_pool",self.simulate(c)["reason_codes"])

    def test_strict_percent_not_absolute_and_no_fallback(self):
        c=self.cap()
        self.ledger.campaign("p",{"requests":2,"tokens":2000},"a"*64,**self.args())
        self.ingest()
        d=self.spec(c)
        del d["activation"]
        d["caps"]={"requests":1,"tokens":1000}
        d["quota_costs"]={"requests":1,"tokens":1000}
        dto=self.simulate(c,d)
        self.assertEqual(dto["policy_mode"],"strict")
        self.assertFalse(dto["eligible"])
        self.assertIn("absolute_quota_required",dto["reason_codes"])
        self.assertFalse(dto["mode_supported"])

    def test_reserve_success_unknown_cancel_and_restart_reconcile(self):
        c=self.cap()
        self.persist()
        self.ingest()
        d=self.spec(c)
        self.assertTrue(self.simulate(c,d)["eligible"])
        self.ledger.enqueue(d,**self.args())
        rid=self.ledger.reserve(self.ledger.preview(),**self.args())["result"]
        second=self.spec(c,"second")
        self.assertIn("global_active",self.simulate(c,second)["reason_codes"])
        self.ledger=self.open()
        self.assertEqual(self.ledger.recovery_record()["reservation_id"],rid)
        self.ledger.start(d["attempt_id"],rid,"execution","b"*64,**self.args())
        self.ledger.cancel(d["attempt_id"],**self.args())
        self.ledger.finish(d["attempt_id"],rid,"execution","cancelled","receipt","usage",None,**self.args())
        self.ledger=self.open()
        self.assertIn("global_accounting_uncertain",self.simulate(c,second)["reason_codes"])
        self.ledger.reconcile_usage(d["attempt_id"],"receipt","usage",
                                    {"requests":1,"time_seconds":7},**self.args())
        self.now+=1
        self.ingest(sid=2)
        self.assertTrue(self.simulate(c,second)["eligible"])
        self.assertEqual(self.simulate(c,second)["project_budget"]["remaining"],
                         {"requests":1,"time_seconds":30})

    def test_priority_and_budget_and_duplicate_guard(self):
        c=self.cap()
        self.persist()
        self.ingest()
        high=self.spec(c,"high")
        high["priority"]=10
        self.ledger.enqueue(high,**self.args())
        self.assertIn("higher_priority_attempt",self.simulate(c)["reason_codes"])
        self.assertFalse(self.simulate(c,high)["eligible"])
        bad=self.spec(c)
        bad["caps"]["time_seconds"]=61
        self.assertIn("blocked_budget",self.simulate(c,bad)["reason_codes"])

    def test_manual_scope_and_predecessor_and_policy_mismatch(self):
        c=self.cap()
        self.persist("manual_step_v1")
        self.ingest()
        d=self.spec(c)
        d["approval_sha256"]="a"*64
        self.assertFalse(self.simulate(c,d)["eligible"])
        d=self.spec(c)
        del d["activation"]["predecessor_receipt"]
        self.assertFalse(self.simulate(c,d)["eligible"])
        d=self.spec(c)
        d["activation"]["scope_sha256"]="f"*64
        self.assertFalse(self.simulate(c,d)["eligible"])

    def test_known_success_and_failure_charge_without_token_conversion(self):
        c=self.cap()
        self.persist()
        self.ingest()
        for i,state in enumerate(("completed","failed"),1):
            d=self.spec(c,"attempt-"+str(i))
            self.assertTrue(self.simulate(c,d)["eligible"])
            self.ledger.enqueue(d,**self.args())
            rid=self.ledger.reserve(self.ledger.preview(),**self.args())["result"]
            self.ledger.start(d["attempt_id"],rid,"exec-"+str(i),"b"*64,**self.args())
            self.ledger.finish(d["attempt_id"],rid,"exec-"+str(i),state,
                "receipt-"+str(i),"usage-"+str(i),
                {"requests":1,"time_seconds":6,"tokens":1800},**self.args())
            self.now+=1
            self.ingest(sid=i+1)
        self.ledger=self.open()
        p=self.ledger.status()["projects"]["p"]
        self.assertEqual(p["remaining"],{"requests":0,"time_seconds":0})
        self.assertEqual(p["observed"],{"requests":2,"time_seconds":12,"tokens":3600})
        self.assertFalse(p["overrun"])
        self.assertIn("blocked_budget",self.simulate(c,self.spec(c,"third"))["reason_codes"])

    def test_legacy_strict_verified_absolute_read_port(self):
        c=self.cap()
        self.ledger.campaign("p",{"requests":2,"tokens":2000},"a"*64,**self.args())
        stamp=lambda delta:dt.datetime.fromtimestamp(self.now+delta,dt.timezone.utc).isoformat()
        self.ledger.ingest("codex","acct",{"status":"cached","snapshot":{
            "provider":"codex","account":"acct","snapshot_id":1,"observed_at":stamp(0),
            "buckets":[{"pool":"absolute","window":"requests","metric":"requests",
                "remaining":10,"reset_at":stamp(300),"window_minutes":5},
                {"pool":"absolute","window":"tokens","metric":"tokens",
                "remaining":5000,"reset_at":stamp(300),"window_minutes":5}]}},**self.args())
        d=self.spec(c)
        del d["activation"]
        d["caps"]={"requests":1,"tokens":1000}
        d["quota_costs"]={"requests":1,"tokens":1000}
        # Independently qualified strict fixture, NOT a claim about actual Codex.
        gates=dict.fromkeys(("workspace_verified","mode_supported","policy_verified",
            "policy_approval_current","entitlement_verified","no_paid_fallback",
            "enforceable_limits_verified"),True)
        dto=self.ledger.simulate_policy(d,facts=gates,evidence=self.proof)
        self.assertTrue(dto["eligible"])
        self.assertEqual(dto["quota_state"],"fresh")
        self.assertEqual(dto["policy_mode"],"strict")
        self.assertEqual(self.calls[-1][0],"simulate")
        self.assertFalse(self.simulate(c,d)["eligible"])

    def test_simulation_is_not_execution_permission(self):
        c=self.cap()
        self.persist()
        self.ingest()
        d=self.spec(c)
        self.assertTrue(self.simulate(c,d)["eligible"])
        self.denied.add("activation_v1:enqueue")
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(d,**self.args())
        self.assertIsNone(self.ledger.preview())
        self.assertFalse(self.ledger.status()["active"])


if __name__=="__main__":
    unittest.main()
