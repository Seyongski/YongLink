"""Offline test source. Execute only in Phase B under assigned measurement locks."""
import datetime as dt
import multiprocessing as mp
import os
from pathlib import Path
import tempfile
import threading
import unittest

from tools.t020_scheduler import RuntimeLedger
from tools.usage_manager import UsageManager


def _reserve_process(path, plan, now, req, barrier, results, crash=False):
    # Independent spawned Windows Python process; no shared in-memory ledger.
    proof = object()
    verify = lambda op, scope, e: e is proof
    ledger = RuntimeLedger(path, verify, activation_verify=verify, clock=lambda: now)
    barrier.wait(timeout=20)
    try:
        reply = ledger.reserve(plan,request_id=req,expected_revision=plan["revision"],evidence=proof)
        if crash:
            os._exit(17)  # committed reserve, no callback/terminal receipt
        results.put(("reserved",reply["result"]))
    except (PermissionError,ValueError) as exc:
        results.put(("denied",str(exc)))


class ActivationSchedulerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "t023-runtime-scheduler.sqlite3"
        self.now = 2000000000
        self.proof = object()
        self.denied = set()
        self.counter = 0
        self.ledger = self.open(create=True)

    def verify(self, op, scope, evidence):
        # Synthetic verifier only. Production must validate capability/grants.
        return evidence is self.proof and op not in self.denied

    def open(self, create=False):
        return RuntimeLedger(self.path, self.verify, create=create, clock=lambda: self.now,
                             activation_verify=self.verify)

    def args(self):
        self.counter += 1
        return dict(request_id="cmd-"+str(self.counter),
                    expected_revision=self.ledger.status()["revision"], evidence=self.proof)

    def campaign(self, mode="limited_subscription_v1", project="p", requests=3, time_seconds=90):
        return self.ledger.campaign(project, {"requests": requests, "time_seconds": time_seconds},
                                    "a"*64, policy={"mode": mode, "scope_sha256": "c"*64,
                                                   "expires_at": self.now+600}, **self.args())

    def stamp(self, delta=0):
        return dt.datetime.fromtimestamp(self.now+delta, dt.timezone.utc).isoformat()

    def quota(self, sid=1, remaining=50, account="acct", provider="codex", reset=120):
        return {"status":"cached", "snapshot":{"provider":provider, "account":account,
                "snapshot_id":sid, "observed_at":self.stamp(), "buckets":[
                {"pool":"official", "window":"primary", "metric":"percent", "remaining":remaining,
                 "reset_at":self.stamp(reset), "window_minutes":5},
                {"pool":"official", "window":"secondary", "metric":"percent", "remaining":remaining,
                 "reset_at":self.stamp(300), "window_minutes":10080}]}}

    def ingest(self, **kwargs):
        q = self.quota(**kwargs)
        return self.ledger.ingest(q["snapshot"]["provider"], q["snapshot"]["account"], q, **self.args())

    def spec(self, attempt="a1", project="p", stage="implement", priority=0, generation=0):
        return {"project_id":project, "graph_id":"g", "task_id":"task-"+attempt,
                "stage":stage, "attempt_id":attempt, "queue_job_id":"q-"+attempt,
                "request_sha256":"b"*64, "approval_sha256":"d"*64,
                "campaign_approval_sha256":"a"*64,
                "provider":"codex", "account":"acct", "model":"model", "subscription_only":True,
                "caps":{"requests":1,"time_seconds":30}, "quota_costs":{},
                "priority":priority, "not_before":0,
                "activation":{"scope_sha256":"c"*64, "capability_sha256":"e"*64,
                              "expires_at":self.now+180, "token_target":1000,
                              "stage_generation":generation}}

    def enqueue(self, **kwargs):
        return self.ledger.enqueue(self.spec(**kwargs), **self.args())

    def reserve(self):
        plan = self.ledger.preview()
        self.assertIsNotNone(plan)
        return self.ledger.reserve(plan, **self.args())["result"]

    def start(self, rid, attempt="a1", execution="e1"):
        return self.ledger.start(attempt, rid, execution, "b"*64, **self.args())

    def finish(self, rid, observed, attempt="a1", execution="e1", status="completed"):
        return self.ledger.finish(attempt,rid,execution,status,"receipt-"+attempt,
                                  "usage-"+attempt,observed,**self.args())

    def test_missing_activation_verifier_fails_closed(self):
        legacy = RuntimeLedger(self.path,self.verify,clock=lambda:self.now)
        with self.assertRaises(PermissionError):
            legacy.campaign("p",{"requests":1,"time_seconds":30},"a"*64,
                            policy={"mode":"limited_subscription_v1","scope_sha256":"c"*64,
                                    "expires_at":self.now+600},**self.args())
        self.campaign()
        self.ingest()
        self.enqueue()
        self.assertIsNone(legacy.preview())
        self.assertEqual(legacy.status()["jobs"][0]["reason"],"activation_verifier_unavailable")

    def test_strict_default_never_uses_percent(self):
        self.ledger.campaign("p", {"requests":2,"tokens":100}, "a"*64, **self.args())
        spec = self.spec()
        del spec["activation"]
        spec["caps"] = {"requests":1,"tokens":50}
        spec["quota_costs"] = {"requests":1}
        self.ledger.enqueue(spec, **self.args())
        self.ingest()
        self.assertIsNone(self.ledger.preview())
        self.assertEqual(self.ledger.status()["projects"]["p"]["policy_mode"], "strict_auto")

    def test_limited_plan_worker_repair_and_fresh_observation(self):
        self.campaign()
        self.ingest()
        self.enqueue(stage="plan")
        self.enqueue(attempt="a2",stage="implement")
        self.enqueue(attempt="a3",stage="repair",generation=1)
        rid = self.reserve()
        self.start(rid)
        self.assertTrue(self.ledger.check_launch("a1",rid,"e1","b"*64,evidence=self.proof))
        self.finish(rid,{"requests":1,"time_seconds":8,"tokens":1500})
        self.assertIsNone(self.ledger.preview())
        self.now += 1
        self.ingest(sid=2)
        self.assertEqual(self.ledger.preview()["spec"]["attempt_id"],"a2")
        p = self.ledger.status()["projects"]["p"]
        self.assertEqual(p["remaining"],{"requests":2,"time_seconds":60})
        self.assertEqual(p["observed"]["tokens"],1500)
        self.assertFalse(p["overrun"])  # target is not a hard cap

    def test_separate_approval_and_revoked_launch(self):
        self.denied.add("activation_v1:campaign")
        with self.assertRaises(PermissionError):
            self.campaign()
        self.denied.clear()
        self.campaign("manual_step_v1")
        spec = self.spec()
        spec["approval_sha256"] = "a"*64
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(spec,**self.args())
        self.enqueue()
        with self.assertRaises(PermissionError):
            self.enqueue(attempt="a2")
        self.ingest()
        rid = self.reserve()
        self.start(rid)
        self.denied.add("activation_v1:launch")
        with self.assertRaises(PermissionError):
            self.ledger.check_launch("a1",rid,"e1","b"*64,evidence=self.proof)

    def test_unknown_paid_and_local_stage_denied(self):
        self.campaign()
        spec = self.spec()
        spec["subscription_only"] = False
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(spec,**self.args())
        self.denied.add("activation_v1:enqueue")
        with self.assertRaises(PermissionError):
            self.enqueue()
        self.denied.clear()
        with self.assertRaises(ValueError):
            self.enqueue(stage="integration_test")
        self.enqueue()
        self.assertIsNone(self.ledger.preview())
        self.ingest(remaining=0)
        self.assertIsNone(self.ledger.preview())

    def test_expired_and_missing_window_and_stale_snapshot(self):
        self.campaign()
        self.enqueue()
        q = self.quota()
        q["snapshot"]["buckets"][0]["reset_at"] = None
        self.ledger.ingest("codex","acct",q,**self.args())
        self.assertIsNone(self.ledger.preview())
        self.now += 1
        self.ingest(sid=2)
        self.assertIsNotNone(self.ledger.preview())
        self.now += 61
        self.assertIsNone(self.ledger.preview())
        self.ingest(sid=1)
        self.assertIsNone(self.ledger.preview())

    def test_concurrent_reserve_restart_and_exact_budget(self):
        self.campaign(requests=1,time_seconds=30)
        self.ingest()
        self.enqueue()
        self.enqueue(attempt="a2",priority=2)
        plan = self.ledger.preview()
        self.assertEqual(plan["spec"]["attempt_id"],"a2")
        args = [self.args(),self.args()]
        barrier = threading.Barrier(2)
        wins, losses = [], []
        def reserve(i):
            ledger = self.open()
            barrier.wait(timeout=5)
            try:
                wins.append(ledger.reserve(plan,**args[i])["result"])
            except (PermissionError,ValueError) as exc:
                losses.append(str(exc))
        workers = [threading.Thread(target=reserve,args=(i,)) for i in range(2)]
        for worker in workers: worker.start()
        for worker in workers: worker.join(timeout=10)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual((len(wins),len(losses)),(1,1))
        self.ledger = self.open()
        self.assertEqual(self.ledger.recovery_record()["reservation_id"],wins[0])
        self.assertIsNone(self.ledger.preview())
        self.start(wins[0],attempt="a2")
        self.finish(wins[0],{"requests":1,"time_seconds":4},attempt="a2")
        self.now += 1
        self.ingest(sid=2)
        self.assertIsNone(self.ledger.preview())
        self.assertEqual(self.ledger.status()["projects"]["p"]["remaining"]["requests"],0)

    def test_unknown_usage_blocks_all_until_verified_reconciliation(self):
        self.campaign()
        self.ingest()
        self.enqueue()
        self.enqueue(attempt="a2")
        rid = self.reserve()
        self.start(rid)
        self.ledger.quarantine("a1",rid,**self.args())
        self.ledger = self.open()
        self.assertEqual(self.ledger.recovery_record()["state"],"quarantined")
        self.finish(rid,None,status="interrupted")
        self.now += 1
        self.ingest(sid=2)
        self.assertIsNone(self.ledger.preview())
        self.assertTrue(self.ledger.status()["projects"]["p"]["accounting_blocked"])
        self.denied.add("activation_v1:reconcile_usage")
        with self.assertRaises(PermissionError):
            self.ledger.reconcile_usage("a1","receipt-a1","usage-a1",
                                        {"requests":1,"time_seconds":6},**self.args())
        self.denied.clear()
        self.ledger.reconcile_usage("a1","receipt-a1","usage-a1",
                                    {"requests":1,"time_seconds":6},**self.args())
        self.assertIsNone(self.ledger.preview())
        self.now += 1
        self.ingest(sid=3)
        self.assertIsNotNone(self.ledger.preview())

    def test_shared_pool_alias_and_duplicate_generation(self):
        self.campaign()
        self.enqueue()
        spec = self.spec(attempt="a2")
        spec["task_id"] = "task-a1"
        with self.assertRaises(ValueError):
            self.ledger.enqueue(spec,**self.args())
        self.ingest()
        self.assertEqual(self.ingest(account="alias")["result"],"ambiguous_shared_pool")
        self.assertIsNone(self.ledger.preview())

    def test_hard_time_overrun_and_token_unknown(self):
        self.campaign()
        self.ingest()
        self.enqueue()
        rid = self.reserve()
        self.start(rid)
        self.finish(rid,{"requests":1,"time_seconds":31})
        p = self.ledger.status()["projects"]["p"]
        self.assertTrue(p["overrun"])
        self.assertEqual(p["charged"]["time_seconds"],31)
        self.assertEqual(p["token_unknown_attempts"],1)

    def test_real_two_process_cas_and_crash_recovery(self):
        self.campaign(requests=2,time_seconds=60)
        self.ingest()
        self.enqueue()
        self.enqueue(attempt="a2")
        plan = self.ledger.preview()
        ctx = mp.get_context("spawn")
        barrier, results = ctx.Barrier(2), ctx.Queue()
        procs = [ctx.Process(target=_reserve_process,
                             args=(str(self.path),plan,self.now,"proc-"+str(i),barrier,results))
                 for i in range(2)]
        try:
            for p in procs: p.start()
            for p in procs: p.join(30)
            self.assertEqual([p.exitcode for p in procs],[0,0])
            outcomes = [results.get(timeout=5) for _ in procs]
            self.assertEqual(sorted(x[0] for x in outcomes),["denied","reserved"])
            rid = next(v for k,v in outcomes if k=="reserved")
            self.ledger = self.open()
            self.assertEqual(self.ledger.recovery_record()["reservation_id"],rid)
            self.assertIsNone(self.ledger.preview())
            self.start(rid)
            self.finish(rid,{"requests":1,"time_seconds":1})
            self.now += 1
            self.ingest(sid=2)
            plan = self.ledger.preview()
            # retain barrier reference for Windows spawn during child unpickling
            crash_barrier = ctx.Barrier(1)
            crash = ctx.Process(target=_reserve_process,
                         args=(str(self.path),plan,self.now,"proc-crash",crash_barrier,results,True))
            procs.append(crash)
            crash.start()
            crash.join(30)
            self.assertEqual(crash.exitcode,17)
            self.ledger = self.open()
            record = self.ledger.recovery_record()
            self.assertEqual(record["spec"]["attempt_id"],"a2")
            self.assertIsNone(self.ledger.preview())
            self.ledger.quarantine("a2",record["reservation_id"],**self.args())
            self.assertEqual(self.open().recovery_record()["state"],"quarantined")
            self.assertEqual(self.ledger.status()["projects"]["p"]["remaining"]["requests"],0)
        finally:
            for p in procs:
                if p.is_alive(): p.terminate()
                if p.pid is not None: p.join(10)
            results.close()
            results.join_thread()

    def test_verified_same_generation_retry_and_repair_chain(self):
        self.campaign(requests=5,time_seconds=150)
        self.ingest()
        first = self.spec()
        first["activation"]["predecessor_receipt"] = None
        self.ledger.enqueue(first,**self.args())
        rid = self.reserve()
        self.start(rid)
        self.ledger.finish("a1",rid,"e1","failed","1"*64,"u1",
                           {"requests":1,"time_seconds":3},**self.args())
        second = self.spec(attempt="a2")
        second["task_id"] = first["task_id"]
        second["activation"]["predecessor_receipt"] = "2"*64
        second["approval_sha256"] = "f"*64
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(second,**self.args())
        second["activation"]["predecessor_receipt"] = "1"*64
        self.ledger.enqueue(second,**self.args())
        duplicate = self.spec(attempt="a3")
        duplicate["task_id"] = first["task_id"]
        duplicate["activation"]["predecessor_receipt"] = "1"*64
        duplicate["approval_sha256"] = "7"*64
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(duplicate,**self.args())
        self.now += 1
        self.ingest(sid=2)
        rid2 = self.reserve()
        self.start(rid2,attempt="a2",execution="e2")
        self.ledger.finish("a2",rid2,"e2","completed","2"*64,"u2",
                           {"requests":1,"time_seconds":3},**self.args())
        duplicate["activation"]["predecessor_receipt"] = "2"*64
        with self.assertRaises(PermissionError):
            self.ledger.enqueue(duplicate,**self.args())
        repair = self.spec(attempt="a3",stage="repair",generation=1)
        repair["task_id"] = first["task_id"]
        repair["approval_sha256"] = "7"*64
        repair["activation"]["predecessor_receipt"] = "2"*64
        self.ledger.enqueue(repair,**self.args())
        self.now += 1
        self.ingest(sid=3)
        rid3 = self.reserve()
        self.start(rid3,attempt="a3",execution="e3")
        self.ledger.finish("a3",rid3,"e3","completed","3"*64,"u3",
                           {"requests":1,"time_seconds":3},**self.args())
        self.assertEqual(self.ledger.status()["projects"]["p"]["remaining"]["requests"],2)

    def test_fixture_official_caches_preserve_percentage_windows(self):
        from tools.antigravity_quota_probe import normalize
        codex = {"status":"ok","observedAt":self.stamp(),
                 "rateLimits":{"limitId":"official","primary":{"usedPercent":25,
                 "windowDurationMins":300,"resetsAt":self.stamp(120)}}}
        agy = normalize({"status":"SUCCESS","num_turns":0,"usage":{"total_tokens":0},
             "command":{"name":"usage","data":{"groups":[{"name":"fixture","buckets":[
             {"id":"agy-pool","window":"5h","remaining_fraction":0.625,"reset_time":self.stamp(120)}]}]}}})
        # Normalize stamps into the controlled fixture clock, no actual probe.
        agy["observed_at"] = self.stamp()
        usage = UsageManager(self.path.parent/"fixture-usage.sqlite3",
            collector=lambda p: codex if p=="codex" else agy)
        for provider in ("codex","antigravity-cli"):
            usage.refresh(provider,"acct",force=True)
            self.ledger.ingest_usage(usage,provider,"acct",**self.args())
        status = self.ledger.status()
        rows = {r["provider"]:r for r in status["quota"]}
        self.assertEqual(rows["codex"]["remaining_percent"],75)
        self.assertEqual(rows["antigravity-cli"]["remaining_percent"],62.5)
        for r in rows.values():
            self.assertEqual(r["unit"],"percent")
            self.assertFalse(r["usable"])
            self.assertNotIn("remaining",r)
            self.assertEqual(r["reset"],self.now+120)
            self.assertEqual(r["window_minutes"],300)

    def test_expired_capability_prevents_start_and_launch(self):
        self.campaign()
        self.ingest()
        self.enqueue()
        rid=self.reserve()
        self.now+=151
        with self.assertRaises(PermissionError):
            self.start(rid)
        self.assertEqual(self.open().recovery_record()["state"],"reserved")

    def test_conflict_advisory_visible_but_never_usable(self):
        self.campaign()
        self.enqueue()
        self.ingest()
        self.ingest(account="alias")
        rows=self.ledger.status()["quota"]
        self.assertTrue(any(r["unit"]=="percent" and r["remaining_percent"]==50 for r in rows))
        self.assertTrue(all(not r["usable"] and not r.get("limited_advisory") for r in rows))
        self.assertIsNone(self.ledger.preview())


if __name__ == "__main__":
    unittest.main()
