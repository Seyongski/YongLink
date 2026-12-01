import json
import os
import sys
import time
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools.execution_manager import ExecutionManager
from tools.execution_queue import ExecutionQueue, request_digest
from tools.process_guard import worker_lease
from tools.t017_dispatch import handle_queue
from tools.t017_reference import read_reference
from tools.ui_bridge import handle
from tools.usage_manager import UsageManager
from test_usage_manager import codex


class QueueIpcTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.queue = ExecutionQueue(self.root/"execution-queue.sqlite3")
        self.usage = UsageManager(self.root/"usage.sqlite3",lambda _:codex())
        self.request = dict(provider="codex",account="fixture",model=None,
                            prompt="private queue fixture 한글",workspace=str(self.root),timeout=120)
        self.sha = request_digest(self.request)
        self.job = "a"*32
        self.events = []
        self.calls = 0
        self.available = True
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            self.calls += 1
            emit(parser.feed({"type":"turn.completed","usage":{"input_tokens":3,"output_tokens":2}}))
            return "completed"
        self.manager = ExecutionManager(self.usage,runner,lambda *a:None)
        p = patch("tools.execution_manager.resolve_codex",return_value="fixture.exe")
        p.start();self.addCleanup(p.stop)

    def resolve(self,root,ref,sha,request):
        if not self.available or (ref,sha,request)!=(self.job,self.sha,self.request):
            raise PermissionError("reference unavailable")

    def call(self,action,**overrides):
        req=dict(version=1,action=action,job_id=self.job,request_ref=self.job,
                 request_sha256=self.sha,request=self.request,approved=True)
        req.update(overrides)
        self.events.clear()
        handle_queue(req,lambda kind,**kw:self.events.append(dict(type=kind,**kw)),
                     usage=self.usage,manager=self.manager,queue=self.queue,resolve_reference=self.resolve)
        return self.events[-1]

    def test_preview_digest_and_bridge_route(self):
        with patch("tools.ui_bridge.send") as send:
            handle(dict(version=1,action="queue_preview",request=self.request),execution_queue=self.queue)
            send.assert_called_once_with("queue_preview",sha256=self.sha)

    def test_enqueue_ack_replay_and_metadata(self):
        a=self.call("queue_enqueue")["job"]
        b=self.call("queue_enqueue")["job"]
        self.assertEqual(a,b)
        self.assertNotIn("lease",a)
        self.assertNotIn(self.request["prompt"],json.dumps(self.call("queue_list"),ensure_ascii=False))
        self.assertEqual(len(self.queue.events(self.job)),1)
        self.assertEqual(self.calls,0)

    def test_approval_stale_deleted_reference(self):
        with self.assertRaises(PermissionError):self.call("queue_enqueue",approved=False)
        self.call("queue_enqueue")
        with self.assertRaises(PermissionError):self.call("queue_dispatch",request=dict(self.request,prompt="changed"))
        self.available=False
        with self.assertRaises(PermissionError):self.call("queue_dispatch")
        self.assertEqual(self.queue.get(self.job)["state"],"queued")
        self.assertEqual(self.calls,0)

    def test_dispatch_usage_and_duplicate(self):
        self.call("queue_enqueue")
        row=self.call("queue_dispatch")["job"]
        self.assertEqual(row["state"],"completed")
        self.assertEqual(row["usage_id"],self.manager.get(row["execution_id"])["usage_id"])
        self.assertEqual(self.calls,1)
        self.assertTrue(any(e["type"]=="report" for e in self.events))
        with self.assertRaises(RuntimeError):self.call("queue_dispatch")
        self.assertEqual(self.calls,1)

    def test_cancel_before_dispatch(self):
        self.call("queue_enqueue")
        self.assertEqual(self.call("queue_cancel")["job"]["state"],"cancelled")
        with self.assertRaises(RuntimeError):self.call("queue_dispatch")
        self.assertEqual(self.calls,0)
        self.assertEqual(self.call("queue_retry")["job"]["state"],"queued")

    def test_recovery_claim_only_and_foreign_worker(self):
        self.call("queue_enqueue")
        self.queue.claim(self.job,self.sha,approved=True)
        with worker_lease(self.queue.path):
            with self.assertRaises(RuntimeError):self.call("queue_recover")
        self.assertEqual(self.call("queue_recover")["job"]["state"],"interrupted")
        self.assertEqual(self.call("queue_retry")["job"]["state"],"queued")
        self.assertEqual(self.calls,0)

    def test_ambiguous_dispatch_blocks_recovery_and_replay(self):
        self.call("queue_enqueue")
        claim=self.queue.claim(self.job,self.sha,approved=True)
        self.queue.checkpoint(self.job,claim["lease"],"dispatching")
        with self.assertRaises(RuntimeError):self.call("queue_recover")
        self.queue.finish(self.job,claim["lease"],"interrupted")
        with self.assertRaises(RuntimeError):self.call("queue_retry")
        self.assertEqual(self.calls,0)

    def test_reconcile_completed_without_replay(self):
        self.call("queue_enqueue")
        claim=self.queue.claim(self.job,self.sha,approved=True)
        self.queue.checkpoint(self.job,claim["lease"],"dispatching")
        result=self.manager.run(self.request["provider"],self.request["account"],None,
                                self.request["prompt"],self.root,approved=True,job_id=claim["execution_id"])
        self.queue.finish(self.job,claim["lease"],"interrupted")
        with self.assertRaisesRegex(RuntimeError,"already completed"):
            self.call("queue_retry")
        self.assertEqual(self.calls,1)
        row=self.call("queue_recover")["job"]
        self.assertEqual(row["state"],"completed")
        self.assertEqual(row["usage_id"],result["usage_id"])
        self.assertEqual(self.calls,1)

    def test_cancel_during_auth_skips_usage_and_spawn(self):
        self.call("queue_enqueue")
        cancel=threading.Event()
        self.manager.auth_check=lambda *args:cancel.set()
        req=dict(version=1,action="queue_dispatch",job_id=self.job,request_ref=self.job,
                 request_sha256=self.sha,request=self.request,approved=True)
        handle_queue(req,lambda kind,**kw:self.events.append(dict(type=kind,**kw)),
                     usage=self.usage,manager=self.manager,queue=self.queue,cancel=cancel,resolve_reference=self.resolve)
        row=self.queue.get(self.job)
        self.assertEqual(row["state"],"cancelled")
        self.assertIsNone(row["usage_id"])
        self.assertEqual(self.calls,0)

    def test_unresolved_previous_attempt_blocks_other_queued_dispatch(self):
        self.call("queue_enqueue")
        claim=self.queue.claim(self.job,self.sha,approved=True)
        self.queue.checkpoint(self.job,claim["lease"],"dispatching")
        self.queue.finish(self.job,claim["lease"],"interrupted")
        self.job="b"*32
        self.call("queue_enqueue")
        with self.assertRaises(RuntimeError):self.call("queue_dispatch")
        self.assertEqual(self.queue.get(self.job)["state"],"queued")
        self.assertEqual(self.calls,0)

    def test_accounting_finalization_uncertain_is_not_completed(self):
        self.call("queue_enqueue")
        with patch.object(self.usage,"finish_task",side_effect=OSError("fixture failure")):
            row=self.call("queue_dispatch")["job"]
        self.assertEqual(row["state"],"interrupted")
        self.assertIsNotNone(row["usage_id"])
        self.assertEqual(self.calls,1)
        with self.assertRaises(RuntimeError):self.call("queue_retry")

    def test_cancel_requeued_attempt_can_retry_without_replay(self):
        self.call("queue_enqueue")
        self.manager.runner=lambda *args:"failed"
        failed=self.call("queue_dispatch")["job"]
        self.assertEqual(failed["state"],"failed")
        self.call("queue_retry")
        self.call("queue_cancel")
        row=self.call("queue_retry")["job"]
        self.assertEqual(row["state"],"queued")
        self.assertEqual(row["attempt"],1)
        self.assertIsNone(row["execution_id"])

    @unittest.skipUnless(os.name=="nt","Windows Job Object fixture")
    def test_durable_cancel_silent_process_tree(self):
        from tools.execution_manager import run_process
        self.call("queue_enqueue")
        child="import time;from pathlib import Path;Path('child-started').touch();time.sleep(4);Path('child-survived').touch()"
        parent="import time,subprocess,sys;time.sleep(.4);subprocess.Popen([sys.executable,'-c',"+repr(child)+"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(12)"
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            return run_process([sys.executable,"-c",parent],None,root,timeout,cancel,parser,emit)
        self.manager.runner=runner
        cancel=threading.Event()
        result=[]
        errors=[]
        req=dict(version=1,action="queue_dispatch",job_id=self.job,request_ref=self.job,
                 request_sha256=self.sha,request=self.request,approved=True)
        def worker():
            try:
                handle_queue(req,lambda kind,**kw:result.append(dict(type=kind,**kw)),
                             usage=self.usage,manager=self.manager,queue=self.queue,cancel=cancel,resolve_reference=self.resolve)
            except Exception as exc:errors.append(exc)
        t=threading.Thread(target=worker)
        t.start()
        try:
            end=time.monotonic()+8
            while not (self.root/"child-started").exists() and time.monotonic()<end:
                time.sleep(.05)
            self.assertTrue((self.root/"child-started").exists())
            self.assertEqual(self.call("queue_cancel")["job"]["state"],"cancel_requested")
            t.join(12)
            self.assertFalse(t.is_alive())
            self.assertFalse(errors)
            self.assertEqual(result[-1]["job"]["state"],"cancelled")
            self.assertIsNotNone(result[-1]["job"]["usage_id"])
            time.sleep(4.2)
            self.assertFalse((self.root/"child-survived").exists())
        finally:
            cancel.set()
            t.join(15)

    def test_cancel_during_finalization_preserves_completed_result(self):
        self.call("queue_enqueue")
        ready=threading.Event()
        proceed=threading.Event()
        result=[]
        errors=[]
        finish=self.usage.finish_task
        def paused_finish(*args,**kwargs):
            ready.set()
            if not proceed.wait(10):raise RuntimeError("fixture deadline")
            return finish(*args,**kwargs)
        req=dict(version=1,action="queue_dispatch",job_id=self.job,request_ref=self.job,
                 request_sha256=self.sha,request=self.request,approved=True)
        def worker():
            try:
                handle_queue(req,lambda kind,**kw:result.append(dict(type=kind,**kw)),
                             usage=self.usage,manager=self.manager,queue=self.queue,resolve_reference=self.resolve)
            except Exception as exc:errors.append(exc)
        with patch.object(self.usage,"finish_task",side_effect=paused_finish):
            t=threading.Thread(target=worker)
            t.start()
            try:
                self.assertTrue(ready.wait(8))
                self.assertEqual(self.call("queue_cancel")["job"]["state"],"cancel_requested")
            finally:
                proceed.set()
                t.join(15)
            self.assertFalse(t.is_alive())
        self.assertFalse(errors)
        self.assertEqual(result[-1]["job"]["state"],"completed")
        self.assertEqual(self.calls,1)

    def test_reference_shape_and_deleted(self):
        # A synthetic decrypt adapter; actual DPAPI requires the WPF fixture.
        record={"Id":self.job,"Sha":self.sha,"Request":self.request,"TurnId":"turn",
                "Conversation":{"Id":self.job,"Provider":"codex","Account":"fixture",
                    "Workspace":str(self.root),"Turns":[{"Id":"turn","Status":"queued","Request":self.request["prompt"]}]}}
        path=self.root/(self.job+".dpapi")
        path.write_bytes(b"synthetic ciphertext")
        decrypt=lambda _:bytearray(json.dumps(record).encode("utf-8"))
        read_reference(self.root,self.job,self.sha,self.request,decrypt=decrypt)
        record["Conversation"]["Turns"][0]["Request"]="tampered"
        with self.assertRaises(PermissionError):read_reference(self.root,self.job,self.sha,self.request,decrypt=decrypt)
        path.unlink()
        with self.assertRaises(FileNotFoundError):read_reference(self.root,self.job,self.sha,self.request,decrypt=decrypt)

if __name__=="__main__":
    unittest.main()
