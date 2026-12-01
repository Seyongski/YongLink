"""TF-C02 regression: temporary local files/processes, no provider calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import datetime as dt
import errno
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from tools import tf02_executors as tf
from tools import process_guard as pg
from tools.provider_paths import profile_diagnostics
from tools.provider_registry import ProviderRegistry
from tools.usage_manager import UsageManager
from tools.execution_queue import ExecutionQueue
import test_t023_r01_faults as migration_fixture


class FirstUseLocks(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.db=self.root/"worker.sqlite3"
        self.lock=Path(str(self.db)+".worker.lock")

    @unittest.skipUnless(os.name=="nt","Windows byte lock")
    def test_old_sentinel_flush_race_and_legacy_range_compatibility(self):
        import msvcrt
        # Deterministically recreate the OLD write-before-lock interleaving.
        # Contender observes empty file while holder owns first byte beyond EOF.
        with pg.worker_lease(self.db):
            self.assertEqual(self.lock.stat().st_size,0)
            with self.assertRaises(PermissionError):
                with self.lock.open("a+b") as old:
                    self.assertEqual(old.seek(0,os.SEEK_END),0)
                    old.write(b"0");old.flush()
            with self.lock.open("a+b",buffering=0) as legacy:
                legacy.seek(0)
                with self.assertRaises(OSError):
                    msvcrt.locking(legacy.fileno(),msvcrt.LK_NBLCK,1)
            with self.assertRaisesRegex(RuntimeError,"execution worker already active"):
                with pg.worker_lease(self.db):self.fail("simultaneous owner")
        with self.lock.open("a+b",buffering=0) as legacy:
            legacy.seek(0);msvcrt.locking(legacy.fileno(),msvcrt.LK_NBLCK,1)
            try:
                with self.assertRaisesRegex(RuntimeError,"execution worker already active"):
                    with pg.worker_lease(self.db):self.fail("legacy owner bypassed")
            finally:
                legacy.seek(0);msvcrt.locking(legacy.fileno(),msvcrt.LK_UNLCK,1)
        with pg.worker_lease(self.db):pass
        self.assertEqual(self.lock.stat().st_size,0)

    def test_simultaneous_thread_first_use_exclusive(self):
        self.assertFalse(self.lock.exists())
        barrier=threading.Barrier(8)
        attempted=threading.Barrier(8)
        def worker():
            barrier.wait(5)
            try:
                with pg.worker_lease(self.db):
                    attempted.wait(5)
                    return "owner"
            except RuntimeError as e:
                if str(e)!="execution worker already active":raise
                attempted.wait(5)
                return "busy"
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures=[pool.submit(worker) for _ in range(8)]
            values=[f.result(timeout=10) for f in futures]
        self.assertEqual(values.count("owner"),1)
        self.assertEqual(values.count("busy"),7)
        self.assertEqual(self.lock.stat().st_size,0)
        with pg.worker_lease(self.db):pass

    def test_non_contention_permission_failure_visible(self):
        # Opening a lock path denied by filesystem/ACL is not contention.
        self.lock.mkdir()
        with self.assertRaises(OSError):
            with pg.worker_lease(self.db):self.fail("directory accepted")
        self.assertTrue(self.lock.is_dir())

    def test_separate_process_simultaneous_first_use(self):
        code=r"""
from pathlib import Path
import sys,time
from tools.process_guard import worker_lease
db,ready,go,result,release=map(Path,sys.argv[1:])
ready.touch()
end=time.monotonic()+12
while not go.exists():
    if time.monotonic()>end: raise TimeoutError()
    time.sleep(.01)
try:
    with worker_lease(db):
        result.write_text('owner')
        while not release.exists():
            if time.monotonic()>end: raise TimeoutError()
            time.sleep(.01)
except RuntimeError as e:
    if str(e)!='execution worker already active':raise
    result.write_text('busy')
"""
        go=self.root/"go";release=self.root/"release"
        procs=[];ready=[];results=[]
        def wait_paths(paths,timeout=10):
            end=time.monotonic()+timeout
            while not all(p.exists() for p in paths):
                if time.monotonic()>end: self.fail("child fixture deadline")
                time.sleep(.02)
        try:
            for i in range(3):
                r=self.root/f"ready-{i}";o=self.root/f"result-{i}"
                ready.append(r);results.append(o)
                procs.append(subprocess.Popen([sys.executable,"-B","-c",code,
                    str(self.db),str(r),str(go),str(o),str(release)],stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE))
            wait_paths(ready)
            self.assertFalse(self.lock.exists())
            go.touch();wait_paths(results)
            values=[p.read_text() for p in results]
            self.assertEqual(values.count("owner"),1)
            self.assertEqual(values.count("busy"),2)
            with self.assertRaisesRegex(RuntimeError,"execution worker already active"):
                with pg.worker_lease(self.db):self.fail("separate process owner bypassed")
        finally:
            release.touch()
            for p in procs:
                try:
                    out,err=p.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    p.kill();p.communicate();raise
                self.assertEqual(p.returncode,0,err)
        with pg.worker_lease(self.db):pass

    def test_cross_process_migration_one_backup_and_rollback(self):
        fixture=migration_fixture.MigrationTests()
        fixture.root=self.root
        p=fixture.queue_v1()
        code=r"""
from pathlib import Path
import sys,time
from tools.execution_queue import ExecutionQueue
path,ready,go=map(Path,sys.argv[1:])
ready.touch()
end=time.monotonic()+10
while not go.exists():
    if time.monotonic()>end:raise TimeoutError()
    time.sleep(.01)
q=ExecutionQueue(path)
assert q.get('old')['state']=='queued'
assert len(q.events('old'))==1
"""
        go=self.root/"migration-go"; procs=[]; ready=[]
        try:
            for i in range(2):
                marker=self.root/f"migration-ready-{i}";ready.append(marker)
                procs.append(subprocess.Popen([sys.executable,"-B","-c",code,str(p),str(marker),str(go)],
                    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE))
            until=time.monotonic()+10
            while not all(x.exists() for x in ready):
                if time.monotonic()>until:self.fail("migration startup deadline")
                time.sleep(.02)
            go.touch()
            for child in procs:
                out,err=child.communicate(timeout=20)
                self.assertEqual(child.returncode,0,err)
            fixture.verify_backup(p,'execution-queue.sqlite3.v1-*.bak','queue_jobs')
            with closing(sqlite3.connect(p)) as c:
                self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0],2)
                self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0],"ok")
        finally:
            for child in procs:
                if child.poll() is None:child.kill()
                child.communicate()


class AccountBoundTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()

    def test_profile_diagnostics_does_not_select_other_environment(self):
        local=self.root/"OSLocal"; exe=local/"Programs/OpenAI/Codex/bin/codex.exe"
        exe.parent.mkdir(parents=True);exe.write_bytes(b"fixture")
        env={"USERPROFILE":str(self.root/"managed"),"LOCALAPPDATA":str(self.root/"managed-local")}
        info=profile_diagnostics("codex",environ=env,known={"LOCALAPPDATA":str(local)},which=lambda _:None)
        self.assertIsNone(info["resolved"])
        self.assertEqual(info["os_profile_candidates"],(str(exe),))
        self.assertFalse(info["known_folder_matches"]["LOCALAPPDATA"])
        env["YONGLINK_CODEX_EXE"]=str(exe)
        self.assertEqual(profile_diagnostics("codex",environ=env,known={},which=lambda _:None)["resolved"],str(exe))

    def test_top_level_quota_and_conflict(self):
        w={"usedPercent":20,"windowDurationMins":300,"resetsAt":10000}
        self.assertEqual(tf._quota_windows({"rateLimits":{"limitId":"codex","primary":w}}),
                         (("codex","primary",20,300,10000),))
        with self.assertRaises(ValueError):
            tf._quota_windows({"rateLimits":{"limitId":"codex","primary":w},
                "rateLimitsByLimitId":{"codex":{"primary":dict(w,usedPercent=40)}}})

    def test_scoped_collector_persists_once_and_no_cross_slot_or_fallback(self):
        observed=dt.datetime.now(dt.timezone.utc).isoformat()
        raw={"status":"ok","provider":"codex","account":"slot-a","identity_verified":True,
             "profile_id":"a"*64,"observation_id":"obs","quota_source":"official_codex_account_rate_limits_read",
             "observedAt":observed,"rateLimitsByLimitId":{"codex":{"primary":{"usedPercent":20,
             "windowDurationMins":300,"resetsAt":time.time()+3600}}}}
        legacy=Mock(side_effect=AssertionError("no fallback"))
        port=Mock(return_value=raw)
        usage=UsageManager(self.root/"usage.sqlite3",legacy,account_collector=port)
        first=usage.refresh("codex","slot-a",force=True)
        self.assertEqual(first["status"],"fresh")
        self.assertEqual(first["snapshot"]["observation_id"],"obs")
        self.assertEqual(first["snapshot"]["observed_at"],observed)
        self.assertEqual(usage.refresh("codex","slot-a",force=True)["status"],"stale")
        self.assertEqual(usage.refresh("codex","slot-b",force=True)["status"],"unavailable")
        self.assertEqual(len(usage.history("codex","slot-a")),1)
        reopened=UsageManager(self.root/"usage.sqlite3",legacy,account_collector=port)
        self.assertEqual(reopened.refresh("codex","slot-a",force=True)["status"],"stale")
        legacy.assert_not_called()
        port.assert_any_call("codex","slot-b")

    def test_native_collector_exact_lease_and_revocation_no_inference(self):
        catalog=ProviderRegistry.load(Path(__file__).resolve().parents[1]/"providers/catalog.json")
        proof=Mock(return_value=True) # explicit synthetic independent evidence only
        executor=tf.NativeExecutor(catalog,verify_route_coverage=lambda _:True,
                                   verify_account_observation=proof)
        auth=Mock()
        binding={"route":"provider-metadata","provider":"codex","account":"slot-a",
                 "profile_id":"a"*64,"binary_sha256":"b"*64,"workspace":str(self.root)}
        auth.grant.return_value={"purpose":"manual","binding":binding}
        auth.lease.return_value=("owner","binding")
        auth.enabled.return_value=(1,0)
        host=SimpleNamespace(authority=auth,manager=None)
        usage=UsageManager(self.root/"usage.sqlite3",collector=executor.collector)
        host.manager=executor.make_manager(usage,host)
        m=tf.Metadata("codex","slot-a","a"*64,"b"*64,"observation",time.time(),
                      (("model","Model"),),"chatgpt_subscription","plus",
                      "official_codex_account_rate_limits_read",(("codex","primary",20,300,int(time.time()+3600)),))
        # Test-only injected metadata and proof, not positive native capability.
        executor._account_grants["codex","slot-a"]=(m.observation_id,"grant",binding)
        with patch.object(executor.observations,"current",side_effect=lambda p,a:m if (p,a)==("codex","slot-a") else None):
            self.assertEqual(usage.refresh("codex","slot-a",force=True)["status"],"fresh")
            self.assertEqual(usage.refresh("codex","slot-b",force=True)["status"],"unavailable")
            self.assertFalse(executor.readiness("codex","slot-a","model")["eligible"])
            auth.lease.return_value=None
            self.assertEqual(usage.refresh("codex","slot-a",force=True)["status"],"stale")
            auth.lease.return_value=("owner","binding")
            auth.grant.side_effect=PermissionError("revoked")
            self.assertEqual(usage.refresh("codex","slot-a",force=True)["status"],"stale")
            self.assertIsNone(executor.verified_observed(None,{},{}))
        self.assertEqual(len(usage.history("codex","slot-a")),1)

if __name__=="__main__":unittest.main()
