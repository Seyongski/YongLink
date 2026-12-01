"""Additional Phase B cross-process and transactional migration fixtures.
All subprocesses are fixed local Python code; no provider or production DB.
"""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools.execution_queue import ExecutionQueue
from tools.process_guard import worker_lease
import test_t017_queue_ipc as legacy_fixture


class MigrationV3Tests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.path=self.root/"execution-queue.sqlite3"
        self.q=ExecutionQueue(self.path)
    def version(self,path=None):
        with closing(sqlite3.connect(path or self.path)) as c:
            return c.execute("PRAGMA user_version").fetchone()[0]
    def test_v3_backup_failure_rolls_back_and_backup_copy_reopens(self):
        self.q.enqueue("legacy","a"*64,approved=True,job_id="legacy")
        with patch("tools.execution_queue.backup_before_migration",side_effect=OSError("fixture backup failure")):
            with self.assertRaises(OSError):ExecutionQueue(self.path,enable_generation=True)
        self.assertEqual(self.version(),2)
        self.assertEqual(ExecutionQueue(self.path).get("legacy")["state"],"queued")
        migrated=ExecutionQueue(self.path,enable_generation=True)
        self.assertEqual(self.version(),3)
        self.assertEqual(migrated.get("legacy")["state"],"queued")
        copies=list(self.root.glob("execution-queue.sqlite3.a06-v2-*.bak"))
        self.assertEqual(len(copies),1)
        rollback=self.root/"rollback"
        rollback.mkdir()
        target=rollback/"execution-queue.sqlite3"
        target.write_bytes(copies[0].read_bytes())
        self.assertEqual(self.version(target),2)
        self.assertEqual(ExecutionQueue(target).get("legacy")["state"],"queued")
    def test_v3_cross_process_worker_exclusion(self):
        code=("import sys;from tools.execution_queue import ExecutionQueue;"
              "ExecutionQueue(sys.argv[1],enable_generation=True)")
        with worker_lease(self.path):
            blocked=subprocess.run([sys.executable,"-B","-c",code,str(self.path)],capture_output=True,text=True,timeout=15)
            self.assertNotEqual(blocked.returncode,0)
            self.assertIn("execution worker already active",blocked.stderr)
            self.assertEqual(self.version(),2)
        success=subprocess.run([sys.executable,"-B","-c",code,str(self.path)],capture_output=True,text=True,timeout=30)
        self.assertEqual(success.returncode,0,success.stderr)
        self.assertEqual(self.version(),3)
        self.assertTrue(ExecutionQueue(self.path).generation_enabled)
    def test_v3_rejects_unreconciled_claim(self):
        self.q.enqueue("legacy","a"*64,approved=True,job_id="legacy")
        self.q.claim("legacy","a"*64,approved=True)
        with self.assertRaises(RuntimeError):ExecutionQueue(self.path,enable_generation=True)
        self.assertEqual(self.version(),2)


class CrossProcessCancelTests(unittest.TestCase):
    setUp=legacy_fixture.QueueIpcTests.setUp
    resolve=legacy_fixture.QueueIpcTests.resolve
    call=legacy_fixture.QueueIpcTests.call
    def test_separate_process_committed_cancel_observed(self):
        from tools.execution_queue import run_one
        self.call("queue_enqueue")
        ready=threading.Event()
        cancel=threading.Event()
        result=[]
        errors=[]
        def runner(args,stdin,root,timeout,signal,parser,emit):
            ready.set()
            if not signal.wait(15):raise RuntimeError("cross-process cancellation not observed")
            return "cancelled"
        self.manager.runner=runner
        def worker():
            try:result.append(run_one(self.queue,self.job,self.request,self.manager,approved=True,cancel=cancel))
            except BaseException as exc:errors.append(exc)
        t=threading.Thread(target=worker)
        t.start()
        try:
            self.assertTrue(ready.wait(8))
            code=("import sys;from tools.execution_queue import ExecutionQueue;"
                  "r=ExecutionQueue(sys.argv[1]).cancel(sys.argv[2]);"
                  "assert r['state']=='cancel_requested'")
            child=subprocess.run([sys.executable,"-B","-c",code,str(self.queue.path),self.job],
                                 capture_output=True,text=True,timeout=15)
            self.assertEqual(child.returncode,0,child.stderr)
            t.join(15)
            self.assertFalse(t.is_alive())
            self.assertFalse(errors)
            self.assertEqual(result[0]["state"],"cancelled")
            self.assertIsNotNone(result[0]["usage_id"])
            self.assertTrue(cancel.is_set())
        finally:
            cancel.set()
            t.join(15)
            self.assertFalse(t.is_alive())


if __name__=="__main__":unittest.main()
