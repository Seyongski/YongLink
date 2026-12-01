import os, sqlite3, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from tools.usage_manager import UsageManager
from tools.sqlite_perf_w05 import collect
from tools.sqlite_perf_w05_write import Profile, lock_trial, summarize

class WriteTests(unittest.TestCase):
    def test_zero_ttl_no_attempt_lookup_and_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            m=UsageManager(Path(tmp)/'fixture.db',collect)
            m.refresh('codex','a')
            with patch.object(m,'_cached_state',side_effect=AssertionError('unnecessary attempt lookup')):
                self.assertEqual(m.refresh('codex','a',max_age=0)['status'],'fresh')
                latest=m.latest('codex','a');m.collector=lambda _: (_ for _ in ()).throw(RuntimeError('fixture'))
                self.assertEqual(m.refresh('codex','a',max_age=0),{'status':'stale','snapshot':latest})
            self.assertEqual(m.refresh('codex','a')['status'],'stale')
    def test_profile_atomic_commit_and_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            m=UsageManager(Path(tmp)/'fixture.db',collect);p=Profile(m)
            r,metrics=p.run(lambda:m.refresh('codex','a',force=True))
            self.assertEqual(r['status'],'fresh');self.assertEqual(m.latest('codex','a'),r['snapshot'])
            for name in ('begin_ms','insert_snapshot_ms','insert_attempt_ms','commit_ms','total_ms'):self.assertGreaterEqual(metrics[name],0)
            self.assertGreater(lock_trial(m.path)['busy_wait_ms'],0)
    def test_nearest_rank(self):
        r=summarize([{'x':i} for i in range(1,31)])['x'];self.assertEqual((r['p50'],r['p95'],r['p99']),(15.5,29,30))

    @unittest.skipUnless(os.name=='nt','Windows VFS fixture')
    def test_vfs_delegates_sync_and_preserves_defaults(self):
        from tools.sqlite_perf_w05_vfs import FixtureVfs
        from tools.sqlite_perf_w05_write import settings
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'fixture.db';m=UsageManager(path,collect)
            with m.db() as c: before=settings(c)
            v=FixtureVfs();v.metrics={}
            try:
                c=v.connect(path)
                try:
                    c.execute('PRAGMA foreign_keys=ON');self.assertEqual(settings(c),before)
                    c.execute("INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES('codex','a','fixture','ok')");c.commit()
                    self.assertGreater(v.metrics.get('vfs_other_sync_db_calls',0),0)
                    self.assertGreater(v.metrics.get('vfs_other_sync_journal_calls',0),0)
                    self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                finally:c.close()
            finally:v.close()
            with m.db() as c:self.assertEqual(settings(c),before)
