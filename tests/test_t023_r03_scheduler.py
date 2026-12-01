"""Phase A test source; run only in the assigned Phase B slot."""
import datetime as dt
from pathlib import Path
import tempfile
import threading
import unittest

from tools.t020_scheduler import RuntimeLedger
from tools.usage_manager import UsageManager


class RuntimeSchedulerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"t023-runtime-scheduler.sqlite3"
        self.now = 2000000000
        self.proof = object()
        self.denied = set()
        self.counter = 0
        self.ledger = self.open(create=True)
        self.campaign("p1")

    def verify(self, op, scope, evidence):
        # Isolated test verifier, not a production authorization mechanism.
        return evidence is self.proof and op not in self.denied

    def open(self, create=False):
        return RuntimeLedger(self.path, self.verify, create=create, clock=lambda:self.now)

    def args(self):
        self.counter += 1
        return dict(request_id="cmd-"+str(self.counter),
                    expected_revision=self.ledger.status()["revision"], evidence=self.proof)

    def campaign(self, project, requests=3, tokens=300):
        return self.ledger.campaign(project, {"requests":requests,"tokens":tokens},
                                    "a"*64, **self.args())

    def stamp(self, offset=0):
        return dt.datetime.fromtimestamp(self.now+offset, dt.timezone.utc).isoformat()

    def observation(self, account="acct", sid=1, metric="requests", remaining=5):
        return {"status":"cached","snapshot":{"provider":"codex","account":account,
                "snapshot_id":sid,"observed_at":self.stamp(),"buckets":[
                {"pool":"official","window":"primary","metric":metric,
                 "remaining":remaining,"window_minutes":5,"reset_at":self.stamp(120)},
                {"pool":"official","window":"weekly","metric":metric,
                 "remaining":remaining,"window_minutes":10080,"reset_at":self.stamp(300)}]}}

    def ingest(self, **kwargs):
        obs=self.observation(**kwargs)
        return self.ledger.ingest("codex",obs["snapshot"]["account"],obs,**self.args())

    def spec(self, attempt="a1", project="p1", priority=0, not_before=0, tokens=100):
        return {"project_id":project,"graph_id":"g-"+project,"task_id":"task-"+attempt,
                "stage":"implement","attempt_id":attempt,"queue_job_id":"q-"+attempt,
                "request_sha256":"b"*64,"approval_sha256":"a"*64,
                "campaign_approval_sha256":"a"*64,
                "provider":"codex","account":"acct","model":"model","subscription_only":True,
                "caps":{"requests":1,"tokens":tokens},"quota_costs":{"requests":1},
                "priority":priority,"not_before":not_before}

    def enqueue(self, **kwargs):
        return self.ledger.enqueue(self.spec(**kwargs), **self.args())

    def reserve(self):
        plan=self.ledger.preview()
        self.assertIsNotNone(plan)
        return self.ledger.reserve(plan,**self.args())["result"]

    def start(self, rid, attempt="a1", execution="exec"):
        return self.ledger.start(attempt,rid,execution,"b"*64,**self.args())

    def finish(self, rid, attempt="a1", execution="exec", observed=None):
        return self.ledger.finish(attempt,rid,execution,"completed","receipt-"+attempt,
                                  "usage-"+attempt,observed,**self.args())

    def test_explicit_authorization_replay_and_cas(self):
        spec=self.spec()
        args=self.args()
        first=self.ledger.enqueue(spec,**args)
        again=self.ledger.enqueue(spec,**args)
        self.assertFalse(first["replayed"])
        self.assertTrue(again["replayed"])
        self.assertEqual(first["revision"],again["revision"])
        with self.assertRaises(ValueError):
            self.ledger.enqueue(self.spec(attempt="other"),**args)
        with self.assertRaises(ValueError):
            self.ledger.enqueue(self.spec(attempt="other"),**dict(args,request_id="new"))
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(self.spec(attempt="other"),**dict(self.args(),evidence=True))
        with self.assertRaises(ValueError):
            self.ledger.enqueue(spec,**self.args())

    def test_percent_unknown_and_cache_no_probe(self):
        self.enqueue()
        self.assertEqual(self.ingest(metric="percent",remaining=57)["result"],"percent_only")
        self.assertIsNone(self.ledger.preview())
        q=self.ledger.status()["quota"][0]
        self.assertFalse(q["usable"])
        self.assertEqual(q["remaining_percent"],57)
        usage=UsageManager(self.path.parent/"fixture-usage.sqlite3",
                           collector=lambda _: self.fail("live probe forbidden"))
        result=self.ledger.ingest_usage(usage,"codex","acct",**self.args())
        self.assertNotEqual(result["result"],"absolute")
        self.assertIsNone(self.ledger.preview())

    def test_actual_normalized_cached_percentage(self):
        # Local cache write using a fixture probe, not a provider request.
        data={"status":"ok","observedAt":self.stamp(),
              "rateLimits":{"limitId":"official","primary":{
                  "windowDurationMins":5,"usedPercent":25,
                  "resetsAt":self.stamp(120)}}}
        usage=UsageManager(self.path.parent/"fixture-usage.sqlite3",collector=lambda _:data)
        usage.refresh("codex","acct",force=True)
        result=self.ledger.ingest_usage(usage,"codex","acct",**self.args())
        self.assertEqual(result["result"],"percent_only")
        self.assertEqual(self.ledger.status()["quota"][0]["remaining_percent"],75)

    def test_priority_schedule_pause_and_global_single_active(self):
        self.ingest()
        self.campaign("p2")
        self.enqueue()
        self.enqueue(attempt="a2",project="p2",priority=4)
        self.enqueue(attempt="a3",priority=10,not_before=self.now+10)
        self.assertEqual(self.ledger.preview()["spec"]["attempt_id"],"a2")
        self.ledger.pause("p2",True,**self.args())
        rid=self.reserve()
        self.assertIsNone(self.open().preview())
        self.start(rid)
        self.finish(rid,observed={"requests":1,"tokens":80})
        self.assertEqual(self.ledger.status()["projects"]["p1"]["remaining"]["tokens"],200)
        self.assertEqual(self.ledger.status()["projects"]["p1"]["observed"]["tokens"],80)
        self.assertIsNone(self.open().preview())

    def test_exact_budget_and_uncertain_recovery(self):
        self.campaign("p2",requests=1,tokens=100)
        self.ingest()
        self.enqueue(project="p2")
        self.enqueue(attempt="a2",project="p2")
        rid=self.reserve()
        self.start(rid)
        self.ledger.cancel("a1",**self.args())
        self.ledger.quarantine("a1",rid,**self.args())
        self.assertEqual(self.open().recovery_record()["state"],"quarantined")
        self.assertIsNone(self.open().preview())
        self.denied.add("finish")
        with self.assertRaises(PermissionError):
            self.finish(rid)
        self.denied.clear()
        self.finish(rid)
        self.assertEqual(self.open().status()["projects"]["p2"]["unknown_attempts"],1)
        self.now+=1
        self.ingest(sid=2)
        self.assertIsNone(self.open().preview())

    def test_stale_start_and_no_spawn_release(self):
        self.ingest()
        self.enqueue()
        rid=self.reserve()
        self.now+=61
        with self.assertRaises(PermissionError):
            self.start(rid)
        self.ledger.cancel("a1",**self.args())
        self.ledger.finish("a1",rid,None,"cancelled","no-spawn",None,None,**self.args())
        self.assertIsNone(self.open().recovery_record())
        self.assertEqual(self.open().status()["projects"]["p1"]["remaining"]["requests"],2)

    def test_shared_pool_conflict_and_paid_gate(self):
        self.ingest()
        self.enqueue()
        self.assertEqual(self.ingest(account="alias")["result"],"ambiguous_shared_pool")
        self.assertIsNone(self.ledger.preview())
        self.now+=1
        self.assertNotEqual(self.ingest(sid=2)["result"],"absolute")
        self.denied.add("enqueue")
        with self.assertRaises(PermissionError):
            self.enqueue(attempt="paid")
        self.assertIsNone(self.ledger.preview())

    def test_parallel_reserve_across_projects(self):
        self.ingest()
        self.campaign("p2")
        self.enqueue()
        self.enqueue(attempt="a2",project="p2")
        plan=self.ledger.preview()
        barrier=threading.Barrier(2)
        replies=[]
        def contender(i):
            try:
                ledger=self.open()
                barrier.wait(timeout=5)
                ledger.reserve(plan,request_id="race-"+str(i),
                               expected_revision=plan["revision"],evidence=self.proof)
                replies.append("reserved")
            except (ValueError,PermissionError):
                replies.append("denied")
        threads=[threading.Thread(target=contender,args=(i,)) for i in range(2)]
        for t in threads: t.start()
        for t in threads: t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertCountEqual(replies,["reserved","denied"])

    def test_overrun_globally_blocks(self):
        self.ingest()
        self.enqueue()
        rid=self.reserve()
        self.start(rid)
        self.finish(rid,observed={"requests":1,"tokens":101})
        self.assertTrue(self.open().status()["projects"]["p1"]["overrun"])
        self.now+=1
        self.ingest(sid=2)
        self.enqueue(attempt="a2")
        self.assertIsNone(self.open().preview())

    def test_read_only_status_and_missing_path(self):
        before=self.path.read_bytes()
        self.open().status()
        self.open().preview()
        self.assertEqual(self.path.read_bytes(),before)
        missing=self.path.parent/"missing"
        missing.mkdir()
        with self.assertRaises(Exception):
            RuntimeLedger(missing/self.path.name,self.verify)
        self.assertFalse((missing/self.path.name).exists())

    def test_start_replay_never_new_dispatch(self):
        self.ingest()
        self.enqueue()
        rid=self.reserve()
        args=self.args()
        first=self.ledger.start("a1",rid,"exec","b"*64,**args)
        repeat=self.open().start("a1",rid,"exec","b"*64,**args)
        self.assertFalse(first["replayed"])
        self.assertTrue(repeat["replayed"])
        self.assertEqual(repeat["result"],"exec")
        self.assertIsNone(self.open().preview())

    def test_cost_cap_planner_repair_and_fresh_attempt_approval(self):
        self.ledger.campaign("paid-cap",{"requests":2,"tokens":200,"cost_micros":10},
                             "a"*64,**self.args())
        self.ingest()
        first=self.spec(project="paid-cap")
        first.update(stage="plan",approval_sha256="c"*64,
                     caps={"requests":1,"tokens":100,"cost_micros":6})
        second=self.spec(attempt="a2",project="paid-cap")
        second.update(stage="repair",approval_sha256="d"*64,
                      caps={"requests":1,"tokens":100,"cost_micros":5})
        self.ledger.enqueue(first,**self.args())
        self.ledger.enqueue(second,**self.args())
        rid=self.reserve()
        self.start(rid)
        self.finish(rid,observed={"requests":1,"tokens":80,"cost_micros":3})
        p=self.ledger.status()["projects"]["paid-cap"]
        self.assertEqual(p["remaining"],{"requests":1,"tokens":100,"cost_micros":4})
        self.assertEqual(p["observed"]["cost_micros"],3)
        self.now+=1
        self.ingest(sid=2)
        self.assertIsNone(self.ledger.preview())
        self.assertEqual(self.ledger.status()["jobs"][1]["reason"],"blocked_budget")
        exact=self.spec(attempt="a3",project="paid-cap")
        exact.update(stage="repair",approval_sha256="e"*64,
                     caps={"requests":1,"tokens":100,"cost_micros":4})
        self.ledger.enqueue(exact,**self.args())
        rid=self.reserve()
        self.start(rid,attempt="a3",execution="exec3")
        self.finish(rid,attempt="a3",execution="exec3",observed=None)
        self.assertEqual(self.ledger.status()["projects"]["paid-cap"]["remaining"],
                         {"requests":0,"tokens":0,"cost_micros":0})
        self.assertEqual(self.ledger.status()["projects"]["paid-cap"]["unknown_attempts"],1)

    def test_launch_requires_current_approval_binding_and_quota(self):
        self.ingest()
        self.enqueue()
        rid=self.reserve()
        self.start(rid)
        def check():
            return self.ledger.check_launch("a1",rid,"exec","b"*64,evidence=self.proof)
        before=self.path.read_bytes()
        self.assertTrue(check())
        self.assertEqual(self.path.read_bytes(),before)
        self.denied.add("launch")
        with self.assertRaises(PermissionError): check()
        self.denied.clear()
        with self.assertRaises(PermissionError):
            self.ledger.check_launch("a1",rid,"wrong","b"*64,evidence=self.proof)
        self.ledger.pause("p1",True,**self.args())
        with self.assertRaises(PermissionError): check()
        self.ledger.pause("p1",False,**self.args())
        self.assertTrue(check())
        self.now+=61
        with self.assertRaises(PermissionError): check()
        self.ledger.cancel("a1",**self.args())
        with self.assertRaises(PermissionError): check()

    def test_mixed_units_expiry_insufficiency_and_priority(self):
        obs=self.observation(remaining=1)
        obs["snapshot"]["buckets"].append(
            {"pool":"token-pool","window":"primary","metric":"tokens",
             "remaining":99,"window_minutes":5,"reset_at":self.stamp(3)})
        self.ledger.ingest("codex","acct",obs,**self.args())
        first=self.spec()
        first["quota_costs"]={"requests":1,"tokens":100}
        self.ledger.enqueue(first,**self.args())
        self.assertIsNone(self.ledger.preview())
        second=self.spec(attempt="a2",tokens=99)
        second["quota_costs"]={"requests":1,"tokens":99}
        self.ledger.enqueue(second,**self.args())
        self.ledger.priority("a2",9,**self.args())
        self.assertEqual(self.ledger.preview()["spec"]["attempt_id"],"a2")
        self.now+=3
        self.assertIsNone(self.ledger.preview())
        self.assertTrue(all(not q["usable"] for q in self.ledger.status()["quota"]))
        self.assertTrue(all(q["remaining"] is None for q in self.ledger.status()["quota"]))

    def test_paid_route_campaign_mismatch_and_alias_quarantine_sticky(self):
        bad=self.spec()
        bad["subscription_only"]=False
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(bad,**self.args())
        bad=self.spec()
        bad["campaign_approval_sha256"]="f"*64
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(bad,**self.args())
        self.ingest()
        self.enqueue()
        self.assertEqual(self.ingest(account="alias")["result"],"ambiguous_shared_pool")
        self.now+=1
        self.ingest(metric="percent",sid=2)
        self.now+=1
        self.assertEqual(self.ingest(sid=3)["result"],"ambiguous_shared_pool")
        self.assertIsNone(self.ledger.preview())

    def test_receipt_binding_and_duplicate_usage_no_release(self):
        self.ingest()
        self.enqueue()
        self.enqueue(attempt="a2")
        rid=self.reserve()
        self.start(rid)
        self.finish(rid,observed={"requests":1,"tokens":50})
        self.now+=1
        self.ingest(sid=2)
        rid2=self.reserve()
        self.start(rid2,attempt="a2",execution="exec2")
        for receipt,usage in (("receipt-a1","usage-a2"),("receipt-a2","usage-a1")):
            with self.assertRaises(ValueError):
                self.ledger.finish("a2",rid2,"exec2","completed",receipt,usage,
                                   {"requests":1,"tokens":20},**self.args())
        with self.assertRaises(PermissionError):
            self.ledger.finish("a2",rid2,"wrong","failed","other","usage-a2",
                               None,**self.args())
        self.assertTrue(self.open().status()["active"])
        self.finish(rid2,attempt="a2",execution="exec2")

    def test_percent_missing_reset_advisory_not_dispatchable(self):
        obs=self.observation(metric="percent",remaining=80)
        obs["snapshot"]["buckets"][0]["reset_at"]=None
        self.ledger.ingest("codex","acct",obs,**self.args())
        self.enqueue()
        q=self.ledger.status()["quota"][0]
        self.assertEqual(q["provider"],"codex")
        self.assertEqual(q["remaining_percent"],80)
        self.assertIsNone(q["reset"])
        self.assertFalse(q["usable"])
        self.assertIsNone(self.ledger.preview())
