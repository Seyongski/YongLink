"""Offline W05 A/B harness. Run only in an Integrator-approved exclusive slot."""
import argparse
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import platform
import sqlite3
import statistics
import subprocess
import sys
import time
import types

from . import usage_manager as current

BASE = '47468ac809b2efa500df93e76d02c01ea5ebe615'
ROOT = Path(__file__).resolve().parents[1]
BENCH_ROOT = Path('F:/YongLink-Benchmarks/T016')
# Fixture only. Never apply these to the default/production database here.
INDEXES = (
    'CREATE INDEX IF NOT EXISTS w05_attempt_lookup ON refresh_attempts(provider,account,id)',
    'CREATE INDEX IF NOT EXISTS w05_task_lookup ON tasks(provider,account,started_at DESC)',
)


def base_module():
    source = subprocess.check_output(['git', 'show', BASE + ':tools/usage_manager.py'], cwd=ROOT, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
    mod = types.ModuleType('tools._sqlite_perf_w05_base')
    mod.__file__ = str(ROOT / 'tools/usage_manager.py')
    mod.__package__ = 'tools'
    exec(compile(source, mod.__file__, 'exec'), mod.__dict__)
    return mod, hashlib.sha256(source).hexdigest()


def collect(provider):
    if provider != 'codex':
        raise AssertionError('unexpected provider')
    return {'status': 'ok', 'observedAt': current.now(), 'rateLimits': {
        'limitId': 'codex', 'primary': {'usedPercent': 13, 'windowDurationMins': 300}}}


def seed(manager, count):
    stamp = current.now()
    payload = json.dumps(current.normalize('codex', collect('codex')))
    def slot(i):
        return 'target' if i < count // 2 and i % 2 == 0 else 'other-' + str(i % 8)
    with manager.db() as c:
        c.executemany('INSERT INTO snapshots(provider,account,observed_at,payload) VALUES(?,?,?,?)',
                      (('codex', slot(i), stamp, payload) for i in range(count)))
        c.executemany('INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES(?,?,?,?)',
                      (('codex', slot(i), stamp, 'ok') for i in range(count)))
        c.executemany('INSERT INTO tasks(id,provider,account,started_at,status,usage) VALUES(?,?,?,?,?,?)',
                      ((str(i), 'codex', slot(i), (dt.datetime(2020,1,1,tzinfo=dt.timezone.utc) + dt.timedelta(seconds=i)).isoformat(), 'completed', '{"tokens":{"total_tokens":null}}') for i in range(count)))


def recent(manager, variant):
    if variant != 'base':
        return manager.recent_tasks({'codex':'target'})
    with manager.db() as c:
        ids = c.execute('SELECT id FROM tasks WHERE provider=? AND account=? ORDER BY started_at DESC LIMIT 100', ('codex','target')).fetchall()
    return [manager.get_task(r['id']) for r in ids]


def plans(manager):
    queries = {
        'snapshot': 'SELECT id,payload FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT 100',
        'attempt': 'SELECT status FROM refresh_attempts WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1',
        'tasks': 'SELECT * FROM tasks WHERE provider=? AND account=? ORDER BY started_at DESC LIMIT 100',
    }
    with manager.db() as c:
        return {k: [r['detail'] for r in c.execute('EXPLAIN QUERY PLAN ' + q, ('codex','target'))] for k,q in queries.items()}


def contention(path):
    # Hold a RESERVED writer lock; reader must remain readable, second writer
    # must report SQLITE_BUSY within its configured 50ms timeout (not production timeout).
    a = sqlite3.connect(path, timeout=0.05)
    b = sqlite3.connect(path, timeout=0.05)
    try:
        a.execute('BEGIN IMMEDIATE')
        b.execute('SELECT id FROM snapshots LIMIT 1').fetchone()
        try:
            b.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as exc:
            if getattr(exc, 'sqlite_errorcode', None) != sqlite3.SQLITE_BUSY:
                raise
        else:
            raise AssertionError('expected SQLITE_BUSY')
    finally:
        b.close()
        a.rollback()
        a.close()


def timed(fn, verify):
    start = time.perf_counter_ns()
    result = fn()
    elapsed = (time.perf_counter_ns() - start) / 1e6
    verify(result)
    return elapsed


def require(value):
    if not value:
        raise AssertionError('fixture output mismatch')


def trial(m, variant):
    # Separate key for writes keeps the rare target attempt lookup comparable.
    first = m.history('codex','target')
    cursor = first[-1]['snapshot_id']
    def page2():
        if variant != 'base':
            return m.history('codex','target',before_id=cursor)
        with m.db() as c:
            rows = c.execute('SELECT id,payload FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT 100 OFFSET 100', ('codex','target')).fetchall()
        return [dict(json.loads(r['payload']),snapshot_id=r['id'],account='target') for r in rows]
    return {
        'cache_hit_ms': timed(lambda: m.refresh('codex','target',max_age=3600), lambda r: require(r['status']=='cached' and r['snapshot']['account']=='target')),
        'account_history_ms': timed(lambda: m.history('codex','target'), lambda r: require(len(r)==100 and all(x['account']=='target' for x in r))),
        'second_page_ms': timed(page2, lambda r: require(len(r)==100 and all(x['account']=='target' and x['snapshot_id']<cursor for x in r))),
        'recent_tasks_ms': timed(lambda: recent(m,variant), lambda r: require(len(r)==100 and all(x['account']=='target' for x in r))),
        'forced_insert_ms': timed(lambda: m.refresh('codex','write',force=True), lambda r: require(r['status']=='fresh')),
        'cache_miss_ms': timed(lambda: m.refresh('codex','write',max_age=0), lambda r: require(r['status']=='fresh')),
        'contention_ms': timed(lambda: contention(m.path), lambda _: None),
    }


def summarize(samples):
    out = {}
    for key in samples[0]:
        values = sorted(s[key] for s in samples)
        out[key] = {'p50': statistics.median(values), 'p95': values[math.ceil(0.95*len(values))-1],
                    'min': values[0], 'max': values[-1]}
    return out


@contextmanager
def exclusive(root):
    lock = root / 'MEASUREMENT.lock'
    lock.mkdir()  # atomic; fail closed, never delete someone else's lock
    try:
        (lock / 'owner.txt').write_text('W05\n' + current.now(), encoding='utf-8')
        yield
    finally:
        (lock / 'owner.txt').unlink(missing_ok=True)
        lock.rmdir()


def run(run_id, rounds):
    if not run_id or not all(c.isascii() and (c.isalnum() or c in '-_') for c in run_id):
        raise ValueError('invalid run id')
    if not 10 <= rounds <= 30:
        raise ValueError('rounds must be 10..30')
    base, base_hash = base_module()
    branch = subprocess.check_output(['git','branch','--show-current'],cwd=ROOT,text=True,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE).strip()
    if branch != 't016/w05':
        raise ValueError('wrong worktree branch')
    report = {'base_sha': BASE, 'source_sha256': {'base':base_hash,'after':hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest()},
              'python':sys.version, 'sqlite':sqlite3.sqlite_version, 'os':platform.platform(), 'started_utc':current.now(),
              'rounds':rounds, 'units':'milliseconds / bytes', 'cache':'warm filesystem; synthetic cache max_age=3600 only for stable hit, production unchanged',
              'limits':'OS cache, thermal/power, unrelated load not controlled; contention timeout fixture 50ms; index variant not production', 'datasets':{}, 'errors':[]}
    BENCH_ROOT.mkdir(parents=True,exist_ok=True)
    with exclusive(BENCH_ROOT):
        dest = BENCH_ROOT / 'W05' / run_id
        dest.mkdir(parents=True,exist_ok=False)
        try:
            for size in (1000,10000,100000):
                data = report['datasets'][str(size)] = {}
                managers = {}
                for variant, module in (('base',base),('after',current),('index_candidate',current)):
                    m = managers[variant] = module.UsageManager(dest / f'{size}-{variant}.sqlite3', collect)
                    seed(m,size)
                    if variant == 'index_candidate':
                        with m.db() as c:
                            for ddl in INDEXES:
                                c.execute(ddl)
                    data[variant] = {'plan':plans(m),'initial_bytes':m.path.stat().st_size,'samples':[]}
                require(recent(managers['base'],'base') == recent(managers['after'],'after') == recent(managers['index_candidate'],'index_candidate'))
                for i in range(rounds):
                    order = list(managers)
                    if i % 2:
                        order.reverse()
                    for variant in order:
                        data[variant]['samples'].append(trial(managers[variant], variant))
                for variant,m in managers.items():
                    data[variant]['final_bytes'] = m.path.stat().st_size
                    data[variant]['summary'] = summarize(data[variant]['samples'])
                    with m.db() as c:
                        require(c.execute('PRAGMA integrity_check').fetchone()[0]=='ok')
            require(hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest() == report['source_sha256']['after'])
        except Exception as exc:
            report['errors'].append(type(exc).__name__ + ': ' + str(exc))
            raise
        finally:
            report['ended_utc'] = current.now()
            with (dest / 'raw.json').open('x',encoding='utf-8') as f:
                json.dump(report,f,indent=2,allow_nan=False)
    return dest / 'raw.json'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--rounds',type=int,default=10)
    parser.add_argument('--slot-confirmed',action='store_true',help='Integrator has granted exclusive measurement slot and other workers are not measuring')
    args = parser.parse_args()
    if not args.slot_confirmed:
        parser.error('exclusive Integrator slot must be confirmed first')
    print(run(args.run_id,args.rounds))

if __name__=='__main__':
    main()
