"""T023 R01 Phase A test source. Isolated local DBs and fixture transport only."""
import sqlite3
from contextlib import closing
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.execution_queue import ExecutionQueue, request_digest, run_one
from tools.execution_manager import ExecutionManager, EventParser, ProcessCleanupUncertain, run_process
from tools.t017_dispatch import enqueue_runtime, dispatch_runtime, recover_runtime, runtime_receipt
from tools.usage_manager import UsageManager
from test_usage_manager import codex


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        queue_root=self.root/'execution-queue';queue_root.mkdir()
        self.q=ExecutionQueue(queue_root/'execution-queue.sqlite3')
        self.usage=UsageManager(self.root/'usage.sqlite3',lambda _:codex())
        self.calls=0
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            self.calls+=1
            emit(parser.feed({'type':'turn.completed','usage':{'input_tokens':3,'output_tokens':2}}))
            return 'completed'
        self.manager=ExecutionManager(self.usage,runner,lambda *a:None)
        self.req=dict(provider='codex',account='fixture',model=None,prompt='private synthetic prompt',workspace=str(self.root),timeout=30)
        self.scope=dict(project_id='p',graph_id='g',task_id='t',stage='planner',attempt_id='a1',approval_digest='a'*64)
        self.job='1'*32
        self.reservation='r1';self.execution='e1'
        # Only a deliberately injected fixture authorization/reference. Production
        # callback must verify persisted grants, reservation, expiry and DPAPI.
        self.allow=lambda operation,evidence:True
        self.reference=lambda *a:None
        self.starts=[]
        def start_reserved(evidence):
            actual=self.q.runtime_get(evidence['queue_job_id'])
            self.assertEqual(actual['queue_stage'],'claimed')
            self.assertEqual(actual['execution_id'],evidence['execution_id'])
            self.assertEqual(actual['reservation_id'],evidence['reservation_id'])
            self.starts.append(evidence['execution_id'])
            return {'result':evidence['execution_id'],'replayed':False,'revision':1}
        self.start_reserved=start_reserved
        mock=patch('tools.execution_manager.resolve_codex',return_value='fixture.exe')
        mock.start();self.addCleanup(mock.stop)

    def register(self,**kw):
        args=dict(request_id='enqueue1',authorize=self.allow,resolve_reference=self.reference)
        args.update(kw)
        return enqueue_runtime(self.q,self.usage.path,self.job,self.req,self.scope,**args)

    def dispatch(self,row,**kw):
        args=dict(request_id='claim1',expected_revision=row['revision'],reservation_id=self.reservation,execution_id=self.execution,authorize=self.allow,start_reserved=self.start_reserved,resolve_reference=self.reference)
        args.update(kw)
        return dispatch_runtime(self.q,self.job,self.req,self.manager,**args)

    def test_exact_registration_replay_restart_and_scope_conflict(self):
        a=self.register();b=self.register()
        self.assertEqual(a,b)
        self.q=ExecutionQueue(self.q.path)
        self.assertEqual(self.q.runtime_get(self.job),a)
        self.assertEqual(len(self.q.runtime_events(self.job)),1)
        self.assertNotIn(b'private synthetic prompt',self.q.path.read_bytes())
        self.assertNotIn('lease',a);self.assertNotIn('request_ref',a)
        self.assertEqual(self.q.list_jobs(legacy_only=True),[])
        with self.assertRaises(PermissionError):self.register(priority=1)
        with self.assertRaises(PermissionError):self.q.claim(self.job,request_digest(self.req),approved=True)
        with self.assertRaises(PermissionError):self.q.cancel(self.job)
        with self.assertRaises(RuntimeError):self.q.runtime_enqueue('2'*32,'2'*32,request_digest(self.req),dict(self.scope,attempt_id='a2'),request_id='duplicate',authorize=self.allow)
        self.assertEqual(self.calls,0)

    def test_dispatch_exact_receipt_and_no_replay(self):
        row=self.register()
        result=self.dispatch(row)
        self.assertEqual(result['state'],'completed')
        self.assertEqual(result['execution_id'],self.execution)
        receipt=runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        self.assertEqual(receipt['attempt_id'],self.scope['attempt_id'])
        self.assertEqual(receipt['usage']['tokens']['input_tokens'],3)
        self.assertEqual(receipt['reservation_id'],self.reservation)
        self.assertEqual(len(receipt['receipt_id']),64)
        self.assertEqual(self.dispatch(row),result)
        with self.assertRaises(PermissionError):self.dispatch(row,execution_id='different')
        self.assertEqual(self.calls,1)
        self.assertEqual(self.starts,[self.execution])
        self.assertTrue(receipt['process_absent'])
        self.assertEqual(self.usage.get_task(result['usage_id'])['origin'],'collaboration')

    def test_deny_and_stale_and_pause(self):
        row=self.register()
        with self.assertRaises(PermissionError):self.dispatch(row,authorize=lambda *a:False)
        self.q.runtime_pause('p',True,request_id='pause',expected_revision=0,authorize=self.allow)
        with self.assertRaises(RuntimeError):self.dispatch(row)
        self.q.runtime_pause('p',False,request_id='resume',expected_revision=1,authorize=self.allow)
        changed=self.q.runtime_change(self.job,'priority',priority=2,request_id='priority',expected_revision=row['revision'],authorize=self.allow)
        self.assertEqual(changed['priority'],2)
        with self.assertRaises(RuntimeError):self.dispatch(row)
        self.assertEqual(self.dispatch(changed)['state'],'completed')
        self.assertEqual(self.calls,1)

    def test_queued_cancel_retry_fresh_attempt(self):
        row=self.register()
        cancelled=self.q.runtime_change(self.job,'cancel',request_id='cancel',expected_revision=row['revision'],authorize=self.allow)
        receipt=runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        self.assertEqual(receipt['kind'],'not_dispatched')
        self.assertIsNone(receipt['usage_id'])
        other='2'*32
        with self.assertRaises(PermissionError):self.q.runtime_enqueue(other,other,request_digest(self.req),dict(self.scope,attempt_id='a2'),request_id='retry',authorize=self.allow,predecessor=self.job,expected_revision=cancelled['revision'])
        retry=self.q.runtime_enqueue(other,other,request_digest(self.req),dict(self.scope,attempt_id='a2',approval_digest='b'*64),request_id='retry',authorize=self.allow,predecessor=self.job,expected_revision=cancelled['revision'])
        self.assertEqual(retry['predecessor'],self.job)
        self.assertEqual(self.q.runtime_get(self.job)['state'],'cancelled')
        self.assertEqual(self.calls,0)

    def test_planner_auth_failure_still_has_scoped_usage(self):
        row=self.register()
        def denied(*a):raise PermissionError('fixture denied')
        self.manager.auth_check=denied
        result=self.dispatch(row)
        self.assertEqual(result['state'],'failed')
        receipt=runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        self.assertEqual(receipt['error'],'PreflightFailure')
        self.assertEqual(receipt['accounting'],'unknown')
        self.assertIsNone(receipt['usage']['tokens']['total_tokens'])
        self.assertEqual(self.calls,0)

    def test_uncertain_cleanup_blocks_new_direct_and_queue_dispatch(self):
        row=self.register()
        def uncertain(*a):raise ProcessCleanupUncertain('fixture cleanup')
        self.manager.runner=uncertain
        result=self.dispatch(row)
        self.assertEqual(result['state'],'interrupted')
        with self.assertRaises(RuntimeError):runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        with self.assertRaises(RuntimeError):recover_runtime(self.q,self.job,self.usage.path,request_id='recover',expected_revision=result['revision'],authorize=self.allow)
        with self.assertRaises(RuntimeError):self.manager.run('codex','fixture',None,'fixture',self.root,approved=True)
        manual=self.q.enqueue('manual',request_digest(self.req),approved=True)
        with self.assertRaises(RuntimeError):run_one(self.q,manual['id'],self.req,self.manager,approved=True)
        self.assertEqual(self.q.get(manual['id'])['state'],'queued')

    def test_claim_restart_no_dispatch_recovers_without_replay(self):
        row=self.register()
        self.q.claim(self.job,request_digest(self.req),approved=True,runtime=(row['revision'],self.reservation,'claim1',self.execution))
        self.q=ExecutionQueue(self.q.path)
        claimed=self.q.runtime_get(self.job)
        recovered=recover_runtime(self.q,self.job,self.usage.path,request_id='recover',expected_revision=claimed['revision'],authorize=self.allow)
        self.assertEqual(recovered['state'],'cancelled')
        self.assertEqual(runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)['kind'],'not_dispatched')
        self.assertEqual(self.calls,0)

    def test_terminal_reconciliation_after_lost_queue_finish(self):
        row=self.register()
        finish=self.q.finish
        def lost(job_id,lease,state,**kw):
            if state=='completed':raise RuntimeError('fixture lost queue write')
            return finish(job_id,lease,state,**kw)
        with patch.object(self.q,'finish',side_effect=lost):result=self.dispatch(row)
        self.assertEqual(result['state'],'interrupted')
        repaired=recover_runtime(self.q,self.job,self.usage.path,request_id='recover',expected_revision=result['revision'],authorize=self.allow)
        self.assertEqual(repaired['state'],'completed')
        self.assertEqual(self.calls,1)
        self.assertEqual(runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)['status'],'completed')

    def test_active_stop_and_finalization_race(self):
        row=self.register();ready=threading.Event();proceed=threading.Event();out=[];errors=[]
        finish=self.usage.finish_task
        def pause_finish(*args,**kw):
            ready.set()
            if not proceed.wait(10):raise RuntimeError('fixture deadline')
            return finish(*args,**kw)
        def worker():
            try:out.append(self.dispatch(row))
            except BaseException as exc:errors.append(exc)
        with patch.object(self.usage,'finish_task',side_effect=pause_finish):
            thread=threading.Thread(target=worker);thread.start()
            try:
                self.assertTrue(ready.wait(8))
                active=self.q.runtime_get(self.job)
                result=self.q.runtime_change(self.job,'stop',request_id='stop',expected_revision=active['revision'],authorize=self.allow)
                self.assertEqual(result['state'],'cancel_requested')
            finally:
                proceed.set();thread.join(15)
            self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(out[0]['state'],'completed')
        self.assertEqual(self.calls,1)

    def test_usage_legacy_migration_and_unknown(self):
        legacy=self.root/'legacy.sqlite3'
        with closing(sqlite3.connect(legacy)) as c, c:
            c.execute('CREATE TABLE tasks(id TEXT PRIMARY KEY,provider TEXT NOT NULL,account TEXT NOT NULL,model TEXT,started_at TEXT NOT NULL,ended_at TEXT,status TEXT NOT NULL,before_id INTEGER,after_id INTEGER,usage TEXT,report TEXT)')
            c.execute("INSERT INTO tasks(id,provider,account,started_at,status) VALUES('old','codex','fixture','x','failed')")
            c.execute('PRAGMA user_version=1')
        migrated=UsageManager(legacy,lambda _:codex())
        self.assertEqual(migrated.get_task('old')['origin'],'unknown')
        self.assertEqual(len(list(self.root.glob('legacy.sqlite3.t023-*.bak'))),1)
        self.assertEqual(UsageManager(legacy,lambda _:codex()).get_task('old')['origin'],'unknown')
        normal=migrated.begin_task('codex','fixture',context={'origin':'normal'})
        self.assertEqual(migrated.get_task(normal)['origin'],'normal')

    def test_actual_local_child_tree_cancel(self):
        # No provider: a local synthetic child holds a file handle and sleeps.
        ready=self.root/'child-ready';held=self.root/'held';cancel=threading.Event()
        child=f"import time,pathlib; f=open({str(held)!r},'w'); pathlib.Path({str(ready)!r}).write_text('ready'); time.sleep(30)"
        parent=f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); time.sleep(30)"
        observed=[]
        def stopper():
            until=time.monotonic()+8
            while time.monotonic()<until and not ready.exists():time.sleep(.025)
            observed.append(ready.exists());cancel.set()
        thread=threading.Thread(target=stopper);thread.start()
        try:
            result=run_process([sys.executable,'-c',parent],None,str(self.root),12,cancel,EventParser('codex',None),lambda _:None)
        finally:
            cancel.set();thread.join(10)
        self.assertEqual(observed,[True]);self.assertEqual(result,'cancelled')
        held.unlink()


if __name__=='__main__':unittest.main()
