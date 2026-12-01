import datetime as dt
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tools.usage_manager import UsageManager, UTC, now
from tools.execution_manager import ExecutionManager


def quota(provider):
    assert provider == 'codex'
    return {'status': 'ok', 'observedAt': now(), 'rateLimits': {
        'limitId': 'codex', 'primary': {'usedPercent': 10, 'windowDurationMins': 300}}}


class SQLiteCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'fixture.sqlite3'
        self.calls = 0
        self.fail = False
        def collect(provider):
            self.calls += 1
            if self.fail:
                raise RuntimeError('fixture failure')
            return quota(provider)
        self.m = UsageManager(self.path, collect)

    def test_hit_one_connection_and_no_collector(self):
        fresh = self.m.refresh('codex', 'a')
        original = self.m.db
        opens = []
        @contextmanager
        def counted():
            opens.append(1)
            with original() as c:
                yield c
        with patch.object(self.m, 'db', counted):
            self.assertEqual(self.m.refresh('codex', 'a'), {'status': 'cached', 'snapshot': fresh['snapshot']})
        self.assertEqual(len(opens), 1)
        self.assertEqual(self.calls, 1)
        self.assertIsNone(fresh['snapshot']['buckets'][0]['reset_at'])

    def test_failed_attempt_invalidates_across_connections(self):
        self.m.refresh('codex', 'a')
        self.m.refresh('codex', 'b')
        self.fail = True
        other = UsageManager(self.path, self.m.collector)
        self.assertEqual(other.refresh('codex', 'a', force=True)['status'], 'stale')
        self.assertEqual(self.m.refresh('codex', 'b')['status'], 'cached')
        self.assertEqual(self.m.refresh('codex', 'a')['status'], 'stale')
        self.assertEqual(self.calls, 4)
        self.fail = False
        self.assertEqual(other.refresh('codex', 'a')['status'], 'fresh')
        self.assertEqual(self.m.refresh('codex', 'a')['status'], 'cached')

    def test_force_zero_ttl_and_future_observation(self):
        self.m.refresh('codex', 'a')
        self.assertEqual(self.m.refresh('codex', 'a', force=True)['status'], 'fresh')
        self.assertEqual(self.m.refresh('codex', 'a', max_age=0)['status'], 'fresh')
        payload = self.m.latest('codex', 'a')
        payload['observed_at'] = (dt.datetime.now(UTC) + dt.timedelta(days=1)).isoformat()
        with self.m.db() as c:
            c.execute('UPDATE snapshots SET payload=? WHERE id=?', (json.dumps(payload), payload['snapshot_id']))
        self.assertEqual(self.m.refresh('codex', 'a')['status'], 'fresh')
        self.assertEqual(self.calls, 4)

    def test_keyset_pages_keep_slots_and_order(self):
        for _ in range(4):
            self.m.refresh('codex', 'a', force=True)
            self.m.refresh('codex', 'b', force=True)
        expected = self.m.history('codex', 'a')
        first = self.m.history('codex', 'a', 2)
        self.m.refresh('codex', 'a', force=True)
        second = self.m.history('codex', 'a', 2, before_id=first[-1]['snapshot_id'])
        self.assertEqual(first + second, expected)
        self.assertEqual(self.m.history('codex', 'a', before_id=second[-1]['snapshot_id']), [])
        for bad in (0, -1, True, '1', 2**63):
            with self.assertRaises(ValueError):
                self.m.history('codex', 'a', before_id=bad)

    def test_recent_tasks_one_connection_and_equivalent_to_bridge(self):
        rows = [(str(i), p, a, 'm', f'2026-01-01T00:00:{i:02d}+00:00', 'completed',
                 json.dumps({'tokens': {'total_tokens': None}}), None) for i, (p, a) in enumerate([
                     ('codex', 'a'), ('codex', 'b'), ('chatgpt', 'c'), ('chatgpt', 'd'), ('codex', 'a')])]
        with self.m.db() as c:
            c.executemany('INSERT INTO tasks(id,provider,account,model,started_at,status,usage,report) VALUES(?,?,?,?,?,?,?,?)', rows)
            old_ids = c.execute('SELECT id FROM tasks WHERE (provider=? AND account=?) OR (provider=? AND account=?) ORDER BY started_at DESC LIMIT 100', ('codex','a','chatgpt','c')).fetchall()
        expected = [self.m.get_task(r['id']) for r in old_ids]
        original = self.m.db
        opens = []
        @contextmanager
        def counted():
            opens.append(1)
            with original() as c:
                yield c
        with patch.object(self.m, 'db', counted):
            self.assertEqual(self.m.recent_tasks({'codex':'a','chatgpt':'c'}), expected)
        self.assertEqual(len(opens), 1)
        self.assertEqual(self.m.recent_tasks({'codex':'a','chatgpt':'c'}, 1), expected[:1])
        self.assertEqual(self.m.recent_tasks({}), [])
        for accounts in ({'unknown':'a'}, {'codex':''}, {'codex':None}, ['codex']):
            with self.assertRaises(ValueError):
                self.m.recent_tasks(accounts)

    def test_execution_schema_and_atomic_write_rollback(self):
        ExecutionManager(self.m)
        with self.m.db() as c:
            c.execute("INSERT INTO execution_jobs(id,provider,account,status,created_at,updated_at) VALUES('job','codex','a','running',?,?)", (now(),now()))
            c.execute("CREATE TRIGGER fixture_failure BEFORE INSERT ON refresh_attempts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.m.refresh('codex','a',force=True)
        self.assertIsNone(self.m.latest('codex','a'))
        with self.m.db() as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT status FROM execution_jobs').fetchone()[0], 'running')
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("INSERT INTO execution_jobs(id,provider,account,status,created_at,updated_at) VALUES('job2','codex','a','queued',?,?)", (now(),now()))

class BenchmarkFixtureTests(unittest.TestCase):
    def test_index_candidate_and_rollback_on_fixture(self):
        from tools.sqlite_perf_w05 import INDEXES, base_module, collect, plans, recent, seed
        with tempfile.TemporaryDirectory() as directory:
            base, _ = base_module()
            path = Path(directory) / 'fixture.sqlite3'
            old = base.UsageManager(path, collect)
            seed(old, 40)
            new = UsageManager(path, collect)
            expected = recent(old, 'base')
            self.assertEqual(recent(new, 'after'), expected)
            self.assertTrue(any('SCAN refresh_attempts' in p for p in plans(new)['attempt']))
            with new.db() as c:
                for ddl in INDEXES:
                    c.execute(ddl)
            plan = plans(new)
            self.assertTrue(any('w05_attempt_lookup' in p for p in plan['attempt']))
            self.assertTrue(any('w05_task_lookup' in p for p in plan['tasks']))
            self.assertEqual(recent(new, 'index_candidate'), expected)
            with new.db() as c:
                c.execute('DROP INDEX w05_attempt_lookup')
                c.execute('DROP INDEX w05_task_lookup')
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(recent(base.UsageManager(path, collect), 'base'), expected)

    def test_measurement_lock_fails_closed(self):
        from tools.sqlite_perf_w05 import exclusive
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with exclusive(root):
                with self.assertRaises(FileExistsError):
                    with exclusive(root):
                        self.fail('overlapping lock')
                self.assertTrue((root / 'MEASUREMENT.lock' / 'owner.txt').exists())
            self.assertFalse((root / 'MEASUREMENT.lock').exists())

if __name__ == '__main__':
    unittest.main()
