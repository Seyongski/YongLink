import tempfile
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from tools.execution_queue import ExecutionQueue, request_digest, run_one
from tools.process_guard import worker_lease

class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"execution-queue.sqlite3"
        self.q=ExecutionQueue(self.path)
        self.req=dict(provider="codex",account="fixture",model=None,prompt="private fixture text",
                      workspace=self.tmp.name,timeout=30)
        self.sha=request_digest(self.req)
    def enqueue(self,**kw):
        return self.q.enqueue("fixture-ref",self.sha,approved=True,**kw)
    def test_metadata_and_reopen(self):
        r=self.enqueue(priority=3)
        self.assertEqual(ExecutionQueue(self.path).pending()[0]["id"],r["id"])
        self.assertNotIn(b"private fixture text",self.path.read_bytes())
        self.assertEqual(len(self.q.events(r["id"])),1)
    def test_approval_and_digest(self):
        with self.assertRaises(PermissionError):self.q.enqueue("ref",self.sha)
        j=self.enqueue()["id"]
        with self.assertRaises(PermissionError):self.q.claim(j,self.sha)
        with self.assertRaises(PermissionError):self.q.claim(j,"a"*64,approved=True)
        self.assertEqual(self.q.get(j)["state"],"queued")
    def test_single_active_and_lease(self):
        a,b=self.enqueue()["id"],self.enqueue()["id"]
        r=self.q.claim(a,self.sha,approved=True)
        with self.assertRaises(RuntimeError):self.q.claim(b,self.sha,approved=True)
        with self.assertRaises(PermissionError):self.q.finish(a,"wrong","failed")
        with self.assertRaises(RuntimeError):self.q.finish(a,r["lease"],"completed",usage_id="usage")
        self.q.checkpoint(a,r["lease"],"dispatching")
        self.q.checkpoint(a,r["lease"],"provider_returned")
        self.assertEqual(self.q.finish(a,r["lease"],"completed",usage_id="usage")["state"],"completed")
        self.assertEqual(self.q.claim(b,self.sha,approved=True)["attempt"],1)
    def test_concurrent_claim(self):
        j=self.enqueue()["id"];out=[];gate=threading.Barrier(2)
        def attempt():
            gate.wait()
            try:out.append(self.q.claim(j,self.sha,approved=True)["state"])
            except RuntimeError:out.append("rejected")
        threads=[threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(10);self.assertFalse(t.is_alive())
        self.assertCountEqual(out,["running","rejected"])
    def test_recovery_and_retry(self):
        j=self.enqueue(max_attempts=2)["id"];r=self.q.claim(j,self.sha,approved=True)
        with self.assertRaises(PermissionError):self.q.recover(j,r["lease"])
        with worker_lease(self.path):
            with self.assertRaises(RuntimeError):self.q.recover(j,r["lease"],confirmed_no_worker=True)
        self.assertEqual(self.q.recover(j,r["lease"],confirmed_no_worker=True)["state"],"interrupted")
        with self.assertRaises(PermissionError):self.q.retry(j,self.sha)
        self.q.retry(j,self.sha,approved=True,confirmed_no_worker=True)
        n=self.q.claim(j,self.sha,approved=True)
        self.assertNotEqual(n["execution_id"],r["execution_id"])
        with self.assertRaises(PermissionError):self.q.finish(j,r["lease"],"failed")
        self.q.finish(j,n["lease"],"failed")
        with self.assertRaises(RuntimeError):self.q.retry(j,self.sha,approved=True,confirmed_no_worker=True)
    def test_real_manager_with_fake_transport(self):
        from tools.execution_manager import ExecutionManager
        from tools.usage_manager import UsageManager
        from test_usage_manager import codex
        usage=UsageManager(Path(self.tmp.name)/"usage.sqlite3",lambda _:codex())
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            emit(parser.feed({"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":4}}))
            return "completed"
        manager=ExecutionManager(usage,runner,lambda *a:None)
        job=self.enqueue()["id"]
        with patch("tools.execution_manager.resolve_codex",return_value="fixture.exe"):
            r=run_one(self.q,job,self.req,manager,approved=True)
        self.assertEqual(r["state"],"completed")
        self.assertEqual(manager.get(r["execution_id"])["usage_id"],r["usage_id"])
        self.assertEqual(self.q.events(job)[-1]["execution_id"],r["execution_id"])
    def test_queued_cancel_and_priority(self):
        a=self.enqueue(priority=0)["id"];b=self.enqueue(priority=9)["id"]
        self.assertEqual([x["id"] for x in self.q.pending()],[b,a])
        self.assertEqual(self.q.cancel(b)["state"],"cancelled")
        self.assertEqual([x["id"] for x in self.q.pending()],[a])
    def test_run_one_success_and_ambiguous(self):
        j=self.enqueue()["id"]
        class Manager:
            def run(self,*a,**kw):return {"id":kw["job_id"],"status":"completed","usage_id":"fixture-usage"}
        r=run_one(self.q,j,self.req,Manager(),approved=True)
        self.assertEqual(r["state"],"completed")
        self.assertEqual(r["usage_id"],"fixture-usage")
        self.assertEqual([e["stage"] for e in self.q.events(j)],["pending","claimed","dispatching","provider_returned","terminal"])
        k=self.enqueue()["id"]
        class Bad:
            def run(self,*a,**kw):raise RuntimeError("simulated crash")
        self.assertEqual(run_one(self.q,k,self.req,Bad(),approved=True)["state"],"interrupted")
        self.assertEqual(self.q.pending(),[])
    def test_cancel_before_dispatch_and_during_event(self):
        j=self.enqueue()["id"];event=threading.Event();event.set()
        class Never:
            def run(self,*a,**kw):raise AssertionError("must not run")
        self.assertEqual(run_one(self.q,j,self.req,Never(),approved=True,cancel=event)["state"],"cancelled")
        k=self.enqueue()["id"];q=self.q
        class Cancel:
            def run(self,*a,**kw):
                q.cancel(k)
                assert kw["cancel"].wait(2)
                return {"id":kw["job_id"],"status":"cancelled","usage_id":None}
        self.assertEqual(run_one(self.q,k,self.req,Cancel(),approved=True)["state"],"cancelled")
    def test_local_cancel_signal_after_commit_and_attempt_cleanup(self):
        j=self.enqueue()["id"]
        row=self.q.claim(j,self.sha,approved=True)
        event=threading.Event()
        unrelated=threading.Event()
        with self.q.local_cancel_signal(j,row["execution_id"],event):
            with self.q.local_cancel_signal(j,"other-execution",unrelated):
                self.assertFalse(event.is_set())
                self.q.cancel(j)
                self.assertTrue(event.is_set())
                self.assertFalse(unrelated.is_set())
                self.assertEqual(self.q.get(j)["state"],"cancel_requested")
        self.assertEqual(self.q._local_cancel,{})
        self.q.finish(j,row["lease"],"cancelled")
if __name__=="__main__":unittest.main()
