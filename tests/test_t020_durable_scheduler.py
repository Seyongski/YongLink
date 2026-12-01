"""Offline fixtures only. Phase A writes these; Phase B runs them."""
from dataclasses import asdict
import datetime as dt
from pathlib import Path
import tempfile
import threading
import unittest

from tools.ai_scheduler import Slot, Work
from tools.t020_scheduler import Ledger, fingerprint
from tools.usage_manager import UsageManager


class DurableSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"t020-reservations.sqlite3"
        self.now = 2000000000
        self.slots = (
            Slot("a","codex","local-a","model-a","p","requests",parallel_safe=True),
            Slot("b","codex","local-a","model-b","p","requests",parallel_safe=True),
            Slot("c","antigravity-cli","local-b","model-c","q","requests",parallel_safe=True),
            Slot("paid","codex","local-a","paid","p","requests",subscription_only=False),
        )
        self.ledger = self.open(create=True)
        self.request = "a"*64

    def open(self,create=False):
        return Ledger(self.path,self.slots,{"requests":5},create=create,clock=lambda:self.now)

    def stamp(self, offset=0):
        return dt.datetime.fromtimestamp(self.now+offset,dt.timezone.utc).isoformat()

    def observation(self,*,sid=1,remaining=4,metric="requests",account="local-a",status="fresh",provider="codex",reset=120):
        return {"status":status,"snapshot":{"provider":provider,"account":account,
            "snapshot_id":sid,"observed_at":self.stamp(),
            "buckets":[{"pool":"official","window":"primary","window_minutes":5,
                        "remaining":remaining,"metric":metric,"reset_at":self.stamp(reset)},
                       {"pool":"official","window":"weekly","window_minutes":10080,
                        "remaining":6,"metric":metric,"reset_at":self.stamp(300)}]}}

    def submit(self,job,priority=0,cost=2,slots=("a","b","paid"),not_before=0):
        w=Work(job,priority,"requests",cost,slots,5)
        spec={"work":asdict(w),"request_sha256":self.request,"not_before":not_before}
        self.ledger.submit(w,self.request,not_before=not_before,
                           expected_sha256=fingerprint(spec),approved=True)

    def reserve(self):
        p=self.ledger.preview()
        return self.ledger.reserve(expected_sha256=fingerprint(p),approved=True)

    def start(self,token,p,eid="attempt"):
        self.ledger.start(p["job"],token,execution_id=eid,request_sha256=self.request,
                          expected_sha256=fingerprint(p),approved=True)

    def test_priority_schedule_and_serial_runtime(self):
        self.assertTrue(self.ledger.ingest("p",self.observation()))
        self.submit("low",1)
        self.submit("high",5)
        self.submit("future",10,not_before=self.now+30)
        token,p=self.reserve()
        self.assertEqual((p["job"],p["slot"],p["remaining"]),("high","a",4))
        self.assertEqual(p["runtime_max_parallel"],1)
        self.assertIsNone(self.open().preview())
        self.start(token,p)
        self.assertEqual(self.ledger.cancel("high"),"cancel_requested")
        self.assertIsNone(self.open().preview())
        with self.assertRaises(PermissionError):
            self.ledger.recover("high",token,execution_id="attempt")
        self.ledger.recover("high",token,execution_id="attempt",confirmed_no_worker=True)
        self.assertIsNone(self.open().preview())
        self.now+=1
        self.assertTrue(self.ledger.ingest("p",self.observation(sid=2)))
        self.assertEqual(self.open().preview()["job"],"low")

    def test_concurrent_reservation_atomic(self):
        self.ledger.ingest("p",self.observation())
        self.submit("one")
        h=fingerprint(self.ledger.preview())
        barrier=threading.Barrier(2)
        result=[]
        def contender():
            ledger=self.open()
            barrier.wait(timeout=5)
            try:
                ledger.reserve(expected_sha256=h,approved=True)
                result.append("reserved")
            except PermissionError:
                result.append("denied")
        threads=[threading.Thread(target=contender) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertCountEqual(result,["reserved","denied"])

    def test_unknown_percent_and_wrong_identity_invalidate(self):
        self.submit("one")
        self.assertFalse(self.ledger.ingest("p",self.observation(metric="percent")))
        self.assertIsNone(self.ledger.preview())
        self.now+=1
        self.assertTrue(self.ledger.ingest("p",self.observation(sid=2)))
        p=self.ledger.preview()
        self.assertFalse(self.ledger.ingest("p",self.observation(account="wrong")))
        with self.assertRaises(PermissionError):
            self.ledger.reserve(expected_sha256=fingerprint(p),approved=True)

    def test_reset_stale_and_mapping_change(self):
        self.submit("one")
        self.ledger.ingest("p",self.observation(reset=5))
        self.now+=5
        self.assertIsNone(self.ledger.preview())
        self.now+=1
        self.assertTrue(self.ledger.ingest("p",self.observation(sid=2)))
        self.now+=61
        self.assertIsNone(self.ledger.preview())
        bad=self.observation(sid=3)
        bad["snapshot"]["buckets"][0]["pool"]="changed"
        self.assertFalse(self.ledger.ingest("p",bad))

    def test_budget_and_paid_only(self):
        self.ledger.ingest("p",self.observation())
        self.submit("first",cost=4)
        self.submit("second",cost=2)
        self.submit("paid-only",cost=1,slots=("paid",))
        token,p=self.reserve()
        self.assertEqual(p["job"],"first")
        self.ledger.cancel("first")
        self.now+=1
        self.ledger.ingest("p",self.observation(sid=2))
        self.assertIsNone(self.open().preview())
        self.assertEqual(self.ledger.status()["budget_remaining"],{"requests":1})

    def test_changed_snapshot_blocks_start_and_no_replay(self):
        self.ledger.ingest("p",self.observation())
        self.submit("one")
        token,p=self.reserve()
        self.now+=1
        self.ledger.ingest("p",self.observation(sid=2))
        with self.assertRaises(PermissionError):self.start(token,p)
        self.ledger.cancel("one")
        with self.assertRaises(ValueError):self.submit("one")
        with self.assertRaises(PermissionError):self.start(token,p)

    def test_read_only_usage_cache(self):
        def forbidden(_):
            self.fail("collector must never be called")
        usage=UsageManager(Path(self.tmp.name)/"fixture-usage.sqlite3",collector=forbidden)
        self.assertFalse(self.ledger.ingest_usage(usage,"p"))
        self.assertEqual(usage.scheduler_observation("chatgpt","unknown")["status"],"unavailable")
        self.assertFalse(self.ledger.ingest("p",self.observation(status="stale")))

    def test_pool_alias_and_create_only(self):
        with self.assertRaises(FileExistsError):self.open(create=True)
        with self.assertRaises(ValueError):
            Ledger(self.path,(*self.slots,Slot("alias","codex","local-a","other","alias","requests")),
                   {"requests":5},clock=lambda:self.now)

    def test_finish_binds_attempt_and_usage(self):
        self.ledger.ingest("p",self.observation())
        self.submit("one")
        token,p=self.reserve()
        self.start(token,p)
        with self.assertRaises(PermissionError):
            self.ledger.finish("one",token,execution_id="other",status="failed",confirmed_no_worker=True)
        with self.assertRaises(ValueError):
            self.ledger.finish("one",token,execution_id="attempt",status="completed",confirmed_no_worker=True)
        self.assertEqual(self.ledger.finish("one",token,execution_id="attempt",status="completed",
                         confirmed_no_worker=True,usage_id="usage"),"completed")
        self.assertEqual(self.open().status()["jobs"][0]["state"],"completed")

    def test_synthetic_runtime_single_active_across_pools(self):
        self.ledger.ingest("p",self.observation())
        self.ledger.ingest("q",self.observation(provider="antigravity-cli",account="local-b"))
        self.submit("one",5,slots=("a",))
        self.submit("two",1,slots=("c",))
        running=threading.Event()
        release=threading.Event()
        failures=[]
        def worker():
            try:
                ledger=self.open()
                plan=ledger.preview()
                token,p=ledger.reserve(expected_sha256=fingerprint(plan),approved=True)
                ledger.start(p["job"],token,execution_id="fixture-1",request_sha256=self.request,
                             expected_sha256=fingerprint(p),approved=True)
                running.set()
                if not release.wait(5):raise RuntimeError("fixture timeout")
                ledger.finish(p["job"],token,execution_id="fixture-1",status="completed",
                              confirmed_no_worker=True,usage_id="fixture-usage")
            except Exception as exc:
                failures.append(exc)
                running.set()
        t=threading.Thread(target=worker)
        t.start()
        try:
            self.assertTrue(running.wait(5))
            self.assertFalse(failures)
            self.assertIsNone(self.open().preview())
        finally:
            release.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertFalse(failures)
        self.assertEqual(self.open().preview()["job"],"two")
