"""Phase B additional R01 fault/migration/scheduler boundary tests; never real AI."""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from tools.execution_manager import ExecutionManager, ProcessCleanupUncertain, spawn_guarded, preflight
from tools.execution_queue import ExecutionQueue
from tools.t017_dispatch import recover_runtime, runtime_receipt
from tools.usage_manager import UsageManager
from test_usage_manager import codex
import test_t023_r01_execution as runtime_fixture


class SchedulerBoundaryTests(unittest.TestCase):
    # Reuse the isolated fixture setup/helpers, but do not inherit/re-run its 11 test methods.
    setUp=runtime_fixture.RuntimeTests.setUp
    register=runtime_fixture.RuntimeTests.register
    dispatch=runtime_fixture.RuntimeTests.dispatch

    def test_missing_start_gate_denied_before_claim(self):
        row=self.register()
        with self.assertRaises(PermissionError):self.dispatch(row,start_reserved=None)
        self.assertEqual(self.q.runtime_get(self.job)['state'],'queued')
        self.assertEqual(self.calls,0)

    def test_scheduler_replayed_start_is_quarantined_then_no_spawn_recovery(self):
        row=self.register()
        blocked=self.dispatch(row,start_reserved=lambda e:dict(result=e['execution_id'],revision=2,replayed=True))
        self.assertEqual(blocked['state'],'interrupted')
        self.assertEqual(self.calls,0)
        with self.assertRaises(RuntimeError):runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        with self.assertRaises(RuntimeError):self.manager.run('codex','fixture',None,'fixture',self.root,approved=True)
        recovered=recover_runtime(self.q,self.job,self.usage.path,request_id='recover',expected_revision=blocked['revision'],authorize=self.allow)
        self.assertEqual(recovered['state'],'cancelled')
        receipt=runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        self.assertEqual(receipt['kind'],'not_dispatched');self.assertIsNone(receipt['usage_id']);self.assertTrue(receipt['process_absent'])
        self.assertEqual(self.dispatch(row)['state'],'cancelled') # exact replay is inspection, not launch
        self.assertEqual(self.calls,0)

    def test_launch_revocation_after_start_records_failure_without_inference(self):
        row=self.register()
        result=self.dispatch(row,authorize=lambda op,e:op!='launch')
        self.assertEqual(result['state'],'failed');self.assertEqual(self.starts,[self.execution]);self.assertEqual(self.calls,0)
        receipt=runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        self.assertEqual(receipt['error'],'PreflightFailure');self.assertEqual(receipt['accounting'],'unknown');self.assertIsNotNone(receipt['usage_id'])

    def test_cancel_while_scheduler_start_in_progress(self):
        row=self.register()
        def start_then_cancel(e):
            reply=self.start_reserved(e)
            self.q.runtime_change(self.job,'stop',request_id='stop-during-start',expected_revision=e['revision'],authorize=self.allow)
            return reply
        result=self.dispatch(row,start_reserved=start_then_cancel)
        self.assertEqual(result['state'],'cancelled');self.assertEqual(self.calls,0)
        receipt=runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)
        self.assertEqual(receipt['execution_id'],self.execution);self.assertIsNotNone(receipt['usage_id'])

    def test_cancel_observation_failure_preserves_verified_terminal(self):
        row=self.register();ready=threading.Event();fault=threading.Event();events=[];get=self.q.get
        def failing_get(job):
            if threading.current_thread().name=='queue-cancel-watch' and ready.is_set():
                fault.set();raise sqlite3.OperationalError('fixture transient read failure')
            return get(job)
        def runner(args,stdin,root,timeout,cancel,parser,emit):
            self.calls+=1
            emit(parser.feed({'type':'turn.completed','usage':{'input_tokens':3,'output_tokens':2}}))
            ready.set()
            self.assertTrue(fault.wait(3))
            # Synthetic provider completion is already independently observed;
            # cancellation arrived after that terminal event.
            return 'completed'
        self.manager.runner=runner
        with patch.object(self.q,'get',side_effect=failing_get):result=self.dispatch(row,emit=events.append)
        self.assertTrue(fault.is_set());self.assertEqual(result['state'],'completed');self.assertEqual(self.calls,1)
        self.assertTrue(any(e.get('type')=='queue_monitor_warning' for e in events))
        self.assertTrue(runtime_receipt(self.q,self.job,self.usage.path,authorize=self.allow)['process_absent'])

    def test_monitor_stopped_before_accounting_and_late_cancel(self):
        row=self.register();finish=self.usage.finish_task;seen=[]
        def finalizing(*args,**kwargs):
            self.assertFalse(any(t.name=='queue-cancel-watch' and t.is_alive() for t in threading.enumerate()))
            active=self.q.runtime_get(self.job)
            cancelled=self.q.runtime_change(self.job,'stop',request_id='late-stop',expected_revision=active['revision'],authorize=self.allow)
            seen.append(cancelled['state'])
            return finish(*args,**kwargs)
        with patch.object(self.usage,'finish_task',side_effect=finalizing):result=self.dispatch(row)
        self.assertEqual(seen,['cancel_requested']);self.assertEqual(result['state'],'completed');self.assertEqual(self.calls,1)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name).resolve()
    def queue_v1(self):
        p=self.root/'execution-queue.sqlite3'
        with closing(sqlite3.connect(p)) as c,c:
            c.executescript('''CREATE TABLE queue_jobs(id TEXT PRIMARY KEY,request_ref TEXT NOT NULL,request_sha256 TEXT NOT NULL,priority INTEGER NOT NULL,state TEXT NOT NULL,attempt INTEGER NOT NULL,max_attempts INTEGER NOT NULL,lease TEXT,stage TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,execution_id TEXT,usage_id TEXT);
            CREATE TABLE queue_events(seq INTEGER PRIMARY KEY,job_id TEXT NOT NULL REFERENCES queue_jobs(id),attempt INTEGER NOT NULL,state TEXT NOT NULL,stage TEXT NOT NULL,at TEXT NOT NULL,execution_id TEXT,usage_id TEXT);
            CREATE UNIQUE INDEX queue_single_active ON queue_jobs((1)) WHERE state IN ('running','cancel_requested'); PRAGMA user_version=1;''')
            c.execute('INSERT INTO queue_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',('old','old','a'*64,0,'queued',0,3,None,'pending','x','x',None,None))
            c.execute("INSERT INTO queue_events(job_id,attempt,state,stage,at) VALUES('old',0,'queued','pending','x')")
        return p
    def usage_v1(self):
        p=self.root/'usage.sqlite3'
        with closing(sqlite3.connect(p)) as c,c:
            c.executescript('''CREATE TABLE snapshots(id INTEGER PRIMARY KEY,provider TEXT NOT NULL,account TEXT NOT NULL,observed_at TEXT NOT NULL,payload TEXT NOT NULL);
            CREATE INDEX snapshot_lookup ON snapshots(provider,account,id);
            CREATE TABLE refresh_attempts(id INTEGER PRIMARY KEY,provider TEXT NOT NULL,account TEXT NOT NULL,attempted_at TEXT NOT NULL,status TEXT NOT NULL);
            CREATE TABLE tasks(id TEXT PRIMARY KEY,provider TEXT NOT NULL,account TEXT NOT NULL,model TEXT,started_at TEXT NOT NULL,ended_at TEXT,status TEXT NOT NULL,before_id INTEGER REFERENCES snapshots(id),after_id INTEGER REFERENCES snapshots(id),usage TEXT,report TEXT); PRAGMA user_version=1;''')
            c.execute("INSERT INTO tasks(id,provider,account,started_at,status) VALUES('old','codex','fixture','x','failed')")
        return p
    def concurrent(self,f):
        barrier=threading.Barrier(2)
        def work():barrier.wait(5);return f()
        with ThreadPoolExecutor(max_workers=2) as executor:
            fs=[executor.submit(work) for _ in range(2)]
            return [f.result(timeout=20) for f in fs]
    def verify_backup(self,p,glob,table):
        backups=list(self.root.glob(glob));self.assertEqual(len(backups),1)
        restored=self.root/'rollback-copy.sqlite3';shutil.copyfile(backups[0],restored)
        with closing(sqlite3.connect(restored.resolve().as_uri()+'?mode=ro',uri=True)) as c:
            self.assertEqual(c.execute('PRAGMA quick_check').fetchone()[0],'ok')
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT id FROM '+table).fetchone()[0],'old')
            self.assertNotIn('origin',{r[1] for r in c.execute('PRAGMA table_info('+table+')')})
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name IN ('runtime_bindings','usage_context_schema')").fetchone())
    def test_queue_v1_concurrent_backup_and_rollback_copy(self):
        p=self.queue_v1();qs=self.concurrent(lambda:ExecutionQueue(p))
        for q in qs:self.assertEqual(q.get('old')['state'],'queued')
        self.assertEqual(len(qs[0].events('old')),1)
        self.verify_backup(p,'execution-queue.sqlite3.v1-*.bak','queue_jobs')
        with closing(sqlite3.connect(p)) as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM runtime_bindings').fetchone()[0],0)
    def test_usage_v1_concurrent_backup_and_rollback_copy(self):
        p=self.usage_v1();ms=self.concurrent(lambda:UsageManager(p,lambda _:codex()))
        for m in ms:self.assertEqual(m.get_task('old')['origin'],'unknown')
        self.verify_backup(p,'usage.sqlite3.t023-*.bak','tasks')
    def test_failed_backup_rolls_back_schema(self):
        p=self.queue_v1()
        with patch('tools.execution_queue.backup_before_migration',side_effect=OSError('fixture backup failure')):
            with self.assertRaises(OSError):ExecutionQueue(p)
        with closing(sqlite3.connect(p)) as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT id FROM queue_jobs').fetchone()[0],'old')
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='runtime_bindings'").fetchone())
        q=ExecutionQueue(p);self.assertEqual(q.get('old')['state'],'queued')
    def test_reads_under_reserved_writer_lock(self):
        p=self.queue_v1();q=ExecutionQueue(p)
        with closing(sqlite3.connect(p,timeout=1)) as c:
            c.execute('BEGIN IMMEDIATE')
            self.assertEqual(q.get('old')['state'],'queued')
            self.assertEqual(q.pending()[0]['id'],'old')
            self.assertEqual(q.list_jobs()[0]['id'],'old')
            self.assertEqual(len(q.events('old')),1)
            self.assertEqual(ExecutionQueue(p).get('old')['state'],'queued')
            c.rollback()
        # Windows deletion/rename after closing is concrete handle-release evidence.
        moved=self.root/'queue-renamed.sqlite3';p.rename(moved);moved.rename(p)


@unittest.skipUnless(os.name=='nt','Windows suspended process fixture')
class WindowsFaultTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name).resolve()
    def test_assignment_and_resume_fault_do_not_run_suspended_child(self):
        marker=self.root/'ran';code=f"from pathlib import Path;Path({str(marker)!r}).touch()"
        real_popen=subprocess.Popen
        for fault in ('WindowsJob','resume_suspended_process'):
            created=[]
            def capture(*args,**kwargs):
                p=real_popen(*args,**kwargs);created.append(p);return p
            with patch('tools.execution_manager.subprocess.Popen',side_effect=capture),patch('tools.execution_manager.'+fault,side_effect=OSError('fixture guard failure')):
                with self.assertRaises(ProcessCleanupUncertain):spawn_guarded([sys.executable,'-c',code],cwd=str(self.root),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            self.assertEqual(len(created),1);self.assertIsNotNone(created[0].poll())
            self.assertTrue(all(getattr(created[0],k).closed for k in ('stdin','stdout','stderr')))
            self.assertFalse(marker.exists())
    def test_actual_auth_cancel_drains_child(self):
        ready=self.root/'auth-started';survived=self.root/'auth-survived';cancel=threading.Event();created=[]
        code=f"from pathlib import Path;import time;Path({str(ready)!r}).touch();time.sleep(4);Path({str(survived)!r}).touch()"
        def synthetic_spawn(_args,**kwargs):
            p,j=spawn_guarded([sys.executable,'-c',code],**kwargs);created.append(p);return p,j
        observed=[]
        def stopper():
            until=time.monotonic()+8
            while time.monotonic()<until and not ready.exists():time.sleep(.025)
            observed.append(ready.exists());cancel.set()
        t=threading.Thread(target=stopper);t.start()
        try:
            with patch('tools.execution_manager.spawn_guarded',side_effect=synthetic_spawn):preflight('codex',['fixture.exe'],str(self.root),cancel=cancel)
        finally:cancel.set();t.join(10)
        self.assertFalse(t.is_alive());self.assertEqual(observed,[True]);self.assertEqual(len(created),1);self.assertIsNotNone(created[0].poll());self.assertTrue(created[0].stdout.closed)
        time.sleep(4.2);self.assertFalse(survived.exists())

if __name__=='__main__':unittest.main()
