"""Phase B focused tests; no actual provider, user DB or runtime dispatch."""
import json
import datetime as dt
from dataclasses import asdict
from contextlib import redirect_stdout
from io import StringIO
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from tools.execution_queue import ExecutionQueue
from tools.t017_dispatch import recover, retry
from tools.ai_scheduler import Slot, Work
from tools.t020_scheduler import Ledger, fingerprint
from tools.ui_bridge import handle
from tools.usage_manager import UsageManager
from tools.t022_read import handle_read, history, queue, queue_events


class WiringReadTests(unittest.TestCase):
    def test_missing_db_no_creation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "missing" / "usage.sqlite3"
            events = []
            handle_read({"version": 1, "action": "t022_read", "accounts": {}},
                        lambda kind, **data: events.append((kind, data)), usage_path=p)
            self.assertEqual(events[0][1]["data"], {"history": [], "jobs": []})
            self.assertFalse(p.parent.exists())

    def test_history_scope_limit_and_token_report(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "usage.sqlite3"
            UsageManager(p, collector=lambda *a: self.fail("provider called"))
            with closing(sqlite3.connect(p)) as c, c:
                c.executemany("INSERT INTO tasks(id,provider,account,model,started_at,status,usage,report) VALUES(?,?,?,?,?,?,?,?)",
                              [(str(i), "codex", "slot", "m", f"2026-01-01T00:{i:03d}", "completed",
                                json.dumps({"tokens": {"total": i}}), "{}") for i in range(105)])
                c.execute("INSERT INTO tasks(id,provider,account,started_at,status) VALUES('other','codex','other','z','completed')")
            before = p.read_bytes()
            rows = history(p, {"codex": "slot"})
            self.assertEqual(len(rows), 100)
            self.assertEqual(rows[0]["id"], "104")
            self.assertEqual(rows[0]["usage"]["tokens"]["total"], 104)
            self.assertNotIn("other", [r["id"] for r in rows])
            self.assertEqual(p.read_bytes(), before)

    def test_queue_public_metadata_without_claim_or_link(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "execution-queue.sqlite3"
            q = ExecutionQueue(p)
            ref = "a" * 32
            q.enqueue(ref, "b" * 64, approved=True, job_id=ref)
            before = p.read_bytes()
            row = queue(p)[0]
            self.assertEqual(row["job_id"], ref)
            self.assertEqual(row["state"], "queued")
            self.assertIsNone(row["project_id"])
            self.assertIsNone(row["task_id"])
            self.assertEqual(row["allowed_actions"], [])
            self.assertFalse({"lease", "request_ref", "request_sha256"} & row.keys())
            events = queue_events(p, ref)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["state"], "queued")
            self.assertNotIn("lease", events[0])
            self.assertEqual(p.read_bytes(), before)

    def test_existing_queue_serial_cancel_reconcile_retry_boundary(self):
        # Test-only claim, no provider dispatched. Existing runtime owns these
        # semantics; T022 facade does not yet authorize these mutations.
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "execution-queue.sqlite3"
            usage = Path(d) / "usage.sqlite3"
            q = ExecutionQueue(p)
            sha = "b" * 64
            a, b = "a" * 32, "c" * 32
            q.enqueue(a, sha, approved=True, job_id=a)
            q.enqueue(b, sha, approved=True, job_id=b)
            with self.assertRaises(PermissionError):
                q.claim(a, sha)
            first = q.claim(a, sha, approved=True)
            with self.assertRaises(RuntimeError):
                q.claim(b, sha, approved=True)
            self.assertEqual(q.cancel(a)["state"], "cancel_requested")
            self.assertEqual(queue(p)[0]["state"], "cancel_requested")
            # No dispatch checkpoint or worker existed; recovery must not replay.
            self.assertEqual(recover(q, a, usage)["state"], "interrupted")
            self.assertEqual(retry(q, a, sha, usage)["state"], "queued")
            second = q.claim(a, sha, approved=True)
            self.assertEqual(second["attempt"], 2)
            self.assertNotEqual(first["execution_id"], second["execution_id"])
            self.assertEqual(q.cancel(a)["state"], "cancel_requested")
            self.assertEqual(recover(q, a, usage)["state"], "interrupted")
            self.assertFalse(usage.exists())

    def test_existing_scheduler_status_unknown_stale_and_serial(self):
        # Real temporary ledger, only test observations; no actual provider.
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t020-reservations.sqlite3"
            now = [2000000000]
            ledger = Ledger(path, (Slot("slot","codex","fixture","model","pool","requests"),),
                            {"requests": 4}, ttl=60, create=True, clock=lambda: now[0])
            for job in ("one","two"):
                w = Work(job, 1, "requests", 2, ("slot",), 4)
                spec = {"work":asdict(w),"request_sha256":"b"*64,"not_before":0}
                ledger.submit(w,"b"*64,expected_sha256=fingerprint(spec),approved=True)
            self.assertIsNone(ledger.preview())
            def stamp(n): return dt.datetime.fromtimestamp(n,dt.timezone.utc).isoformat()
            obs = {"status":"fresh","snapshot":{"provider":"codex","account":"fixture",
                "snapshot_id":1,"observed_at":stamp(now[0]),"buckets":[{"pool":"official","window":"primary",
                "window_minutes":5,"remaining":4,"metric":"requests","reset_at":stamp(now[0]+300)}]}}
            self.assertTrue(ledger.ingest("pool",obs))
            preview=ledger.preview()
            self.assertIsNotNone(preview)
            now[0]+=61
            self.assertIsNone(ledger.preview())
            with self.assertRaises(PermissionError):
                ledger.reserve(expected_sha256=fingerprint(preview),approved=True)
            obs["snapshot"]["snapshot_id"]=2
            obs["snapshot"]["observed_at"]=stamp(now[0])
            self.assertTrue(ledger.ingest("pool",obs))
            preview=ledger.preview()
            ledger.reserve(expected_sha256=fingerprint(preview),approved=True)
            self.assertIsNone(ledger.preview())
            before=path.read_bytes()
            stream=StringIO()
            with redirect_stdout(stream):
                handle({"version":1,"action":"t020_status"},scheduler=ledger)
            event=json.loads(stream.getvalue())
            self.assertTrue(event["configured"])
            self.assertEqual(event["data"]["runtime_max_parallel"],1)
            self.assertEqual(path.read_bytes(),before)

    def test_reject_untrusted_envelope_and_scope(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "usage.sqlite3"
            for request in (
                {"version": 1, "action": "t022_read", "accounts": {}, "approved": True},
                {"version": 1, "action": "t022_read", "accounts": {"bad": "slot"}},
                {"version": 2, "action": "t022_read", "accounts": {}},
            ):
                with self.assertRaises(ValueError):
                    handle_read(request, lambda *a, **k: self.fail("success"), usage_path=p)
            self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main()
