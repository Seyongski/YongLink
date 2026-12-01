"""W05 isolated 100k phase and index profiling; no production DB access."""
import argparse, contextlib, ctypes, datetime as dt, hashlib, json, math, os, sqlite3, statistics, subprocess, time, types
from pathlib import Path
from . import usage_manager as current
from .sqlite_perf_w05 import BASE, ROOT, BENCH_ROOT, INDEXES, base_module, seed, collect, plans, recent
from .execution_manager import ExecutionManager
from .sqlite_perf_w05_vfs import FixtureVfs
VFS=None
PREVIOUS='39b5ff0eb248f9e1806a2846cd77ed9c72bc33e0'
NAMES=('base','previous','after','attempt','task','both')
DDL={'base':(), 'previous':(), 'after':(), 'attempt':INDEXES[:1], 'task':INDEXES[1:], 'both':INDEXES}

def check(ok):
    if not ok: raise AssertionError('fixture contract failed')
def ms(): return time.perf_counter_ns()/1e6

def load_previous():
    source=subprocess.check_output(['git','show',PREVIOUS+':tools/usage_manager.py'],cwd=ROOT,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE)
    m=types.ModuleType('tools._w05_previous');m.__file__=str(ROOT/'tools/usage_manager.py');m.__package__='tools';exec(compile(source,m.__file__,'exec'),m.__dict__)
    return m,hashlib.sha256(source).hexdigest()

class Io(ctypes.Structure):
    _fields_=[(k,ctypes.c_ulonglong) for k in ('read_ops','write_ops','other_ops','read_bytes','write_bytes','other_bytes')]

def counters():
    if os.name!='nt': return None
    x=Io(); k=ctypes.windll.kernel32; k.GetCurrentProcess.restype=ctypes.c_void_p; k.GetProcessIoCounters.argtypes=[ctypes.c_void_p,ctypes.POINTER(Io)]
    if not k.GetProcessIoCounters(k.GetCurrentProcess(),ctypes.byref(x)): return None
    return {name:getattr(x,name) for name,_ in Io._fields_}

def phase(out,key,fn):
    a=counters(); t=ms(); prior=VFS.phase if VFS else None
    if VFS: VFS.phase=key
    try: return fn()
    finally:
        elapsed=ms()-t
        if VFS: VFS.phase=prior
        b=counters();out[key+'_ms']=out.get(key+'_ms',0)+elapsed
        if a is not None and b is not None:
            for k in ('read_ops','write_ops','read_bytes','write_bytes'):
                f=key+'_'+k;out[f]=out.get(f,0)+b[k]-a[k]

class TracedConnection(sqlite3.Connection):
    def execute(self,sql,parameters=()):
        label=sql.lstrip().split(None,1)[0].upper()
        # Match the original implicit deferred BEGIN, but time it explicitly.
        if label=='INSERT' and not self.in_transaction:
            phase(self.metrics,'begin',lambda:super(TracedConnection,self).execute('BEGIN'))
        key='insert_snapshot' if label=='INSERT' and 'INTO snapshots' in sql else 'insert_attempt' if label=='INSERT' and 'INTO refresh_attempts' in sql else 'insert_task' if label=='INSERT' and 'INTO tasks' in sql else 'select' if label=='SELECT' else 'pragma'
        return phase(self.metrics,key,lambda:super(TracedConnection,self).execute(sql,parameters))

class Profile:
    def __init__(self,manager): self.manager=manager; self.metrics={}
    @contextlib.contextmanager
    def db(self):
        c=phase(self.metrics,'open',lambda:(VFS.connect if VFS else sqlite3.connect)(self.manager.path,timeout=5,factory=TracedConnection));c.metrics=self.metrics;c.row_factory=sqlite3.Row
        try:
            c.execute('PRAGMA foreign_keys=ON')
            try:
                yield c
                if c.in_transaction: phase(self.metrics,'commit',c.commit)
            except BaseException:
                c.rollback();raise
        finally: phase(self.metrics,'close',c.close)
    def run(self,fn):
        old=self.manager.db;self.metrics={};self.manager.db=self.db;t=ms()
        if VFS: VFS.metrics=self.metrics
        try: result=fn(); elapsed=ms()-t
        finally:
            if VFS: VFS.metrics=None
            self.manager.db=old
        for k,v in list(self.metrics.items()):
            if k.startswith('vfs_') and k.endswith('_ms'):
                stem,kind,_=k.rsplit('_',2);agg=stem+'_all_ms';self.metrics[agg]=self.metrics.get(agg,0)+v
        self.metrics['total_ms']=elapsed
        return result,dict(self.metrics)

def backup(src,dst):
    check(not dst.exists());t=ms()
    with contextlib.closing(sqlite3.connect(src)) as a, contextlib.closing(sqlite3.connect(dst)) as b: a.backup(b)
    return ms()-t

def index_names(c): return sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'w05_%'"))
def settings(c): return {k:c.execute('PRAGMA '+k).fetchone()[0] for k in ('journal_mode','synchronous','locking_mode','user_version','page_size','foreign_keys')}
def digest(c):
    h=hashlib.sha256()
    for table in ('snapshots','refresh_attempts','tasks','execution_jobs'):
        for row in c.execute('SELECT * FROM '+table+' ORDER BY id'):
            h.update(json.dumps(tuple(row),ensure_ascii=True,separators=(',',':')).encode());h.update(b'\n')
    return h.hexdigest()
def valid(c):
    check(c.execute('PRAGMA integrity_check').fetchone()[0]=='ok');check(not c.execute('PRAGMA foreign_key_check').fetchall());check(c.execute('PRAGMA user_version').fetchone()[0]==1)

def migration(source,folder,base):
    result={}
    with contextlib.closing(sqlite3.connect(source)) as c: expected=digest(c); original=settings(c);valid(c)
    for name in ('attempt','task','both'):
        path=folder/f'migration-{name}.db'; saved=folder/f'backup-{name}.db'; restored=folder/f'restored-{name}.db'
        clone=backup(source,path); btime=backup(path,saved)
        # Explicit conflicting writer: DDL must fail closed before any schema change.
        with contextlib.closing(sqlite3.connect(path,timeout=.05)) as owner, contextlib.closing(sqlite3.connect(path,timeout=.05)) as contender:
            owner.execute('BEGIN IMMEDIATE'); t=ms()
            try:contender.execute(DDL[name][0])
            except sqlite3.OperationalError as e:check(e.sqlite_errorcode==sqlite3.SQLITE_BUSY)
            else:raise AssertionError('migration should be blocked by writer')
            busy_ms=ms()-t;owner.rollback();check(not index_names(contender));check(digest(contender)==expected)
        with contextlib.closing(sqlite3.connect(path)) as c:
            c.execute('PRAGMA foreign_keys=ON'); original_names=index_names(c); t=ms()
            try:
                c.execute('BEGIN');c.execute(DDL[name][0]);raise RuntimeError('injected failure')
            except RuntimeError: c.rollback()
            fail_ms=ms()-t;check(index_names(c)==original_names and digest(c)==expected);valid(c)
            t=ms();c.execute('BEGIN')
            for ddl in DDL[name]:c.execute(ddl)
            c.commit();migration_ms=ms()-t;check(digest(c)==expected);valid(c);check(len(index_names(c))==len(DDL[name])); size=path.stat().st_size
            check(all(settings(c)[k]==original[k] for k in ('journal_mode','synchronous','locking_mode','user_version','page_size')))
        reopened=base.UsageManager(path,collect);check(len(reopened.history('codex','target'))==100)
        with reopened.db() as c:
            check(digest(c)==expected);t=ms();c.execute('BEGIN')
            for idx in index_names(c):c.execute('DROP INDEX '+idx)
            c.commit();rollback_ms=ms()-t;check(not index_names(c));check(digest(c)==expected);valid(c)
        restore_ms=backup(saved,restored)
        with contextlib.closing(sqlite3.connect(restored)) as c:check(digest(c)==expected and not index_names(c));valid(c)
        result[name]={'clone_ms':clone,'backup_ms':btime,'migration_busy_ms':busy_ms,'injected_rollback_ms':fail_ms,'migration_ms':migration_ms,'drop_rollback_ms':rollback_ms,'restore_ms':restore_ms,'indexed_bytes':size,'backup_bytes':saved.stat().st_size,'restored_bytes':restored.stat().st_size,'digest_match':True,'old_reopen':True,'integrity_foreign_keys':True,'durability_unchanged':True}
    return result

def lock_trial(path):
    out={}
    with contextlib.closing(sqlite3.connect(path,timeout=.05)) as a,contextlib.closing(sqlite3.connect(path,timeout=.05)) as b:
        phase(out,'uncontended_begin_immediate',lambda:a.execute('BEGIN IMMEDIATE'))
        phase(out,'reader_during_reserved',lambda:b.execute('SELECT id FROM snapshots LIMIT 1').fetchone())
        def blocked():
            try:b.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as e:check(e.sqlite_errorcode==sqlite3.SQLITE_BUSY);return
            raise AssertionError('expected SQLITE_BUSY')
        phase(out,'busy_wait',blocked);a.rollback()
    return out

def sync_proxy(path):
    out={}
    with path.open('r+b',buffering=0) as f:
        f.seek(0);phase(out,'file_write_4k',lambda:check(f.write(b'X'*4096)==4096));phase(out,'file_fsync_4k',lambda:os.fsync(f.fileno()))
    return out

def plain(m,fn):
    t=ms();r=fn();return r,ms()-t

def trial(m,name,i,proxy):
    p=Profile(m);out={}
    for kind,fn in [('force',lambda:m.refresh('codex','write',force=True)),('miss',lambda:m.refresh('codex','write',max_age=0)),('task_write',lambda:m.record_chatgpt('siwc-'+'a'*64,'fixture',current.now(),'completed',{'total_tokens':None}))]:
        r,ph=p.run(fn);check(r['status']==('completed' if kind=='task_write' else 'fresh'));out.update({kind+'_'+k:v for k,v in ph.items()})
    r,t=plain(m,lambda:m.refresh('codex','target',max_age=3600));check(r['status']=='cached');out['hit_ms']=t
    r,t=plain(m,lambda:recent(m,'base' if name=='base' else 'after'));check(len(r)==100 and all(x['account']=='target' for x in r));out['recent_ms']=t
    out.update(lock_trial(m.path));out.update(sync_proxy(proxy));return out

def summarize(rows):
    out={}
    for k in sorted(set.union(*(set(r) for r in rows))):
        # Missing VFS operation means zero calls/time, not a discarded sample.
        v=sorted(r.get(k,0) for r in rows);n=len(v);out[k]={'n':n,'p50':statistics.median(v),'p95':v[math.ceil(.95*n)-1],'p99':v[math.ceil(.99*n)-1],'min':v[0],'max':v[-1]}
    return out

def run(dest,rounds):
    global VFS
    check(30<=rounds<=120);check(dest.resolve().is_relative_to((BENCH_ROOT/'W05').resolve()));check(not dest.exists());dest.mkdir(parents=True)
    base,bhash=base_module();prev,phash=load_previous();hashes={'base':bhash,'previous':phash,'after':hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest()}
    report={'rounds':rounds,'hashes':hashes,'started':current.now(),'variants':{},'errors':[],'limitations':'instrumented refresh explicit deferred BEGIN equivalent to implicit; COMMIT includes SQLite journal writes, sync and lock upgrade; non-default fixture VFS times actual native xSync/xRead/xWrite/xLock/xUnlock, not physical device latency; os.fsync 4KiB separate file proxy; process I/O counters not physical disk; p99 nearest rank; no durability changes'}
    try:
        src=dest/'seed.db';m=current.UsageManager(src,collect);seed(m,100000);ExecutionManager(m)
        with m.db() as c:
            c.execute("UPDATE tasks SET before_id=1 WHERE id='0'");c.execute("INSERT INTO execution_jobs(id,provider,account,status,created_at,updated_at,usage_id) VALUES('fixture','codex','target','completed',?,?, '0')",(current.now(),current.now()))
        # Initialize each isolated DB from exactly the same backup.
        managers={};proxies={}
        for name in NAMES:
            path=dest/(name+'.db');backup(src,path);mod=base if name=='base' else prev if name=='previous' else current;m=managers[name]=mod.UsageManager(path,collect)
            with m.db() as c:
                for ddl in DDL[name]:c.execute(ddl)
                dur=settings(c)
            proxies[name]=dest/(name+'.io');proxies[name].write_bytes(b'0'*4096)
            report['variants'][name]={'settings':dur,'plan':plans(m),'initial_bytes':path.stat().st_size,'samples':[]}
        check(all(v['settings']==report['variants']['base']['settings'] for v in report['variants'].values()))
        VFS=FixtureVfs()
        for i in range(rounds):
            order=list(NAMES);offset=i%len(order);order=order[offset:]+order[:offset]
            if (i//len(order))%2:order.reverse()
            for name in order:
                report['variants'][name]['samples'].append(trial(managers[name],name,i,proxies[name]))
            print('round',i+1,'/',rounds,flush=True)
            (dest/'progress.json').write_text(json.dumps({'round':i+1,'rounds':rounds}),encoding='utf-8')
        VFS.close();VFS=None
        for name,m in managers.items():
            v=report['variants'][name];check(all(r.get('force_vfs_commit_sync_all_ms',0)>0 and r.get('miss_vfs_commit_sync_all_ms',0)>0 for r in v['samples']));v['summary']=summarize(v['samples']);v['final_bytes']=m.path.stat().st_size
            with m.db() as c:valid(c);check(settings(c)==v['settings'])
        report['migration']=migration(src,dest,base);check(hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest()==hashes['after'])
    except BaseException as e:report['errors'].append(repr(e));raise
    finally:
        if VFS:
            try:VFS.close()
            except BaseException as e:report['errors'].append(repr(e))
            VFS=None
        report['ended']=current.now();(dest/'raw.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    return report

def main():
    p=argparse.ArgumentParser();p.add_argument('--run-id',required=True);p.add_argument('--rounds',type=int,default=30);p.add_argument('--slot-confirmed',action='store_true');a=p.parse_args()
    check(a.slot_confirmed and a.run_id.isascii() and all(c.isalnum() or c in '-_' for c in a.run_id))
    check(subprocess.check_output(['git','branch','--show-current'],cwd=ROOT,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True).strip()=='t016/w05')
    # Outer orchestrator holds legacy lock for the full test suite; this process owns the other lock.
    check((BENCH_ROOT/'.measurement-lock').is_dir());lock=BENCH_ROOT/'MEASUREMENT.lock';lock.mkdir()
    try:run(BENCH_ROOT/'W05'/a.run_id,a.rounds)
    finally:lock.rmdir()
if __name__=='__main__':main()
