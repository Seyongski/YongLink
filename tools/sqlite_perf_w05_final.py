"""W05 final offline fixture: repeatable writes, Windows PDH and bounded queue.
No production DB or durability changes. Run with approved exclusive slot only.
"""
import argparse, contextlib, ctypes as C, hashlib, json, math, multiprocessing as mp, os, queue, sqlite3, statistics, subprocess, threading, time
from concurrent.futures import Future
from pathlib import Path
from . import sqlite_perf_w05_write as w
from .sqlite_perf_w05 import ROOT, BENCH_ROOT, INDEXES, collect, seed, plans
from . import usage_manager as current
from .execution_manager import ExecutionManager
NAMES=('after','attempt','task','both')
DDL={'after':(), 'attempt':INDEXES[:1], 'task':INDEXES[1:], 'both':INDEXES}

def check(ok):
    if not ok: raise AssertionError('fixture contract')
def now(): return time.perf_counter_ns()/1e6

def volume():
    k=C.WinDLL('kernel32',use_last_error=True); fs=C.create_unicode_buffer(64); flags=C.c_ulong(); serial=C.c_ulong(); maxlen=C.c_ulong()
    k.GetVolumeInformationW.argtypes=[C.c_wchar_p,C.c_wchar_p,C.c_ulong,C.POINTER(C.c_ulong),C.POINTER(C.c_ulong),C.POINTER(C.c_ulong),C.c_wchar_p,C.c_ulong]
    ok=k.GetVolumeInformationW('F:\\',None,0,C.byref(serial),C.byref(maxlen),C.byref(flags),fs,len(fs))
    return {'filesystem':fs.value if ok else None,'drive_type':k.GetDriveTypeW('F:\\'),'volume_query_error':None if ok else C.get_last_error()}

class Val(C.Structure):
    _fields_=[('status',C.c_uint32),('value',C.c_double)]
class DiskSampler:
    # PDH English counter API works on localized Windows. Read-only, no ETW/admin.
    PATHS={'f_write_bps':r'\LogicalDisk(F:)\Disk Write Bytes/sec','f_read_bps':r'\LogicalDisk(F:)\Disk Read Bytes/sec','f_write_s':r'\LogicalDisk(F:)\Avg. Disk sec/Write','f_read_s':r'\LogicalDisk(F:)\Avg. Disk sec/Read','f_queue':r'\LogicalDisk(F:)\Current Disk Queue Length','f_writes_s':r'\LogicalDisk(F:)\Disk Writes/sec','all_write_bps':r'\PhysicalDisk(_Total)\Disk Write Bytes/sec','all_write_s':r'\PhysicalDisk(_Total)\Avg. Disk sec/Write','all_queue':r'\PhysicalDisk(_Total)\Current Disk Queue Length'}
    def __init__(self):
        self.p=C.WinDLL('pdh');self.h=C.c_void_p();self.counters={};self.errors={};self.rows=[];self.stop=threading.Event();self.thread=None
        for n,args in [('PdhOpenQueryW',[C.c_wchar_p,C.c_size_t,C.POINTER(C.c_void_p)]),('PdhAddEnglishCounterW',[C.c_void_p,C.c_wchar_p,C.c_size_t,C.POINTER(C.c_void_p)]),('PdhCollectQueryData',[C.c_void_p]),('PdhGetFormattedCounterValue',[C.c_void_p,C.c_uint32,C.POINTER(C.c_uint32),C.POINTER(Val)]),('PdhCloseQuery',[C.c_void_p])]:
            getattr(self.p,n).argtypes=args;getattr(self.p,n).restype=C.c_long
        check(self.p.PdhOpenQueryW(None,0,C.byref(self.h))==0)
        for name,path in self.PATHS.items():
            h=C.c_void_p();rc=self.p.PdhAddEnglishCounterW(self.h,path,0,C.byref(h))
            if rc:self.errors[name]=hex(rc&0xffffffff)
            else:self.counters[name]=h
    def start(self):
        self.thread=threading.Thread(target=self.sample,name='fixture-PDH');self.thread.start()
    def sample(self):
        while not self.stop.is_set():
            t=now();rc=self.p.PdhCollectQueryData(self.h);row={'t_ms':t,'collect_status':rc&0xffffffff}
            if not rc:
                for n,h in self.counters.items():
                    v=Val();r=self.p.PdhGetFormattedCounterValue(h,0x200,None,C.byref(v))
                    row[n]=v.value if not r and v.status in (0,1) and math.isfinite(v.value) else None
            self.rows.append(row);self.stop.wait(.25)
    def close(self):
        self.stop.set()
        if self.thread:self.thread.join()
        self.p.PdhCloseQuery(self.h)

def profile(m,kind):
    fn={'force':lambda:m.refresh('codex','write',force=True),'miss':lambda:m.refresh('codex','write',max_age=0),'task_write':lambda:m.record_chatgpt('siwc-'+'a'*64,'fixture',current.now(),'completed',{'total_tokens':None})}[kind]
    t=now();cpu=time.thread_time_ns();r,p=w.Profile(m).run(fn);p['start_ms']=t;p['end_ms']=now();p['thread_cpu_ms']=(time.thread_time_ns()-cpu)/1e6
    check(r['status']==('completed' if kind=='task_write' else 'fresh'));check(p.get('vfs_commit_sync_all_ms',0)>0)
    p['non_sync_wall_ms']=max(0,p['total_ms']-sum(v for k,v in p.items() if k.startswith('vfs_') and k.endswith('_sync_all_ms')))
    return p

def make_db(src,dest,name):
    w.backup(src,dest);m=current.UsageManager(dest,collect)
    with m.db() as c:
        for ddl in DDL[name]:c.execute(ddl)
    return m

def trial(m,proxy):
    out={}
    for kind in ('force','miss','task_write'):
        out.update({kind+'_'+k:v for k,v in profile(m,kind).items()})
    t=now();r=m.refresh('codex','target',max_age=3600);out['hit_ms']=now()-t;check(r['status']=='cached')
    t=now();r=m.recent_tasks({'codex':'target'});out['recent_ms']=now()-t;check(len(r)==100 and all(x['account']=='target' for x in r))
    out.update(w.sync_proxy(proxy));return out

def worker(path,active,idle,ready,stop,result):
    # Separate process, a single 1 MiB fixture file, rate-limited 64 KiB writes.
    rows=[];error=None
    try:
        with open(path,'x+b',buffering=0) as f:
            f.write(b'0'*1048576);os.fsync(f.fileno());ready.set();pos=0
            while not stop.is_set():
                if not active.wait(.05):idle.set();continue
                idle.clear();t=now();f.seek(pos);f.write(b'X'*65536);os.fsync(f.fileno());rows.append({'start_ms':t,'end_ms':now(),'bytes':65536});pos=(pos+65536)%1048576
                stop.wait(.25)
    except BaseException as e:error=repr(e);ready.set()
    finally:Path(result).write_text(json.dumps({'pid':os.getpid(),'writes':rows,'error':error}),encoding='utf-8');idle.set()

def load_pairs(src,dest,n=20):
    # Dedicated independent DBs, balanced alternating order; no other worker activity.
    models={k:make_db(src,dest/('load-'+k+'.db'),'both') for k in ('control','loaded')};ctx=mp.get_context('spawn');active,idle,ready,stop=[ctx.Event() for _ in range(4)];idle.set()
    p=ctx.Process(target=worker,args=(dest/'external-fixture.bin',active,idle,ready,stop,dest/'external-writes.json'));p.start();rows={k:[] for k in models}
    try:
        check(ready.wait(30) and p.is_alive());check(idle.wait(10))
        for i in range(n):
            for k in (('control','loaded') if i%2==0 else ('loaded','control')):
                if k=='loaded':
                    active.set();check(p.is_alive());deadline=time.monotonic()+15
                    while idle.is_set() and time.monotonic()<deadline:time.sleep(.005)
                    check(not idle.is_set())
                else:active.clear();check(idle.wait(30))
                rows[k].append(profile(models[k],'force'))
                if k=='loaded':active.clear();check(idle.wait(30))
            print('load pair',i+1,'/',n,flush=True)
    finally:
        active.clear();stop.set();p.join(45)
        if p.is_alive():raise RuntimeError('fixture writer failed to stop cooperatively')
    external=json.loads((dest/'external-writes.json').read_text());check(p.exitcode==0 and external['error'] is None and len(external['writes'])>0)
    return {'samples':rows,'summary':{k:w.summarize(v) for k,v in rows.items()},'external':external}

class FixtureQueue:
    """Nonblocking admission; bounded pending queue; durable completion only."""
    def __init__(self,capacity=4):
        self.q=queue.Queue(capacity);self.closed=False;self.thread=threading.Thread(target=self.run);self.thread.start()
    def submit(self,fn):
        if self.closed:raise RuntimeError('closed')
        future=Future();self.q.put_nowait((future,fn));return future
    def run(self):
        while True:
            item=self.q.get()
            try:
                if item is None:return
                future,fn=item
                if future.set_running_or_notify_cancel():
                    try:future.set_result(fn())
                    except BaseException as e:future.set_exception(e)
            finally:self.q.task_done()
    def close(self):
        self.closed=True;self.q.put(None);self.thread.join()

def queue_trial(m,asynchronous,count=20):
    # Synthetic 60Hz caller loop (not WPF). Same accepted writes, no fake ACK.
    period=1000/60;start=now();due=start;last=start;gaps=[];late=[];service=[];e2e=[];admit=[];futures=[];accepted=0;rejected=0;max_pending=0;fixture=FixtureQueue(4) if asynchronous else None
    def job(t):
        a=now();r=m.refresh('codex','queue',force=True);b=now();check(r['status']=='fresh');return {'service_ms':b-a,'e2e_ms':b-t,'sid':r['snapshot']['snapshot_id']}
    try:
        while accepted<count or futures:
            t=now();gaps.append(t-last);late.append(max(0,t-due));last=t
            if accepted<count:
                a=now()
                if fixture:
                    try:futures.append(fixture.submit(lambda t=a:job(t)));accepted+=1;admit.append(now()-a);max_pending=max(max_pending,fixture.q.qsize())
                    except queue.Full:rejected+=1 # explicit backpressure; next tick offers same not-yet-accepted fixture job
                else:
                    r=job(a);accepted+=1;service.append(r['service_ms']);e2e.append(r['e2e_ms']);admit.append(now()-a)
            for f in futures[:]:
                if f.done():r=f.result();service.append(r['service_ms']);e2e.append(r['e2e_ms']);futures.remove(f)
            due=max(due+period,t+period);time.sleep(max(0,(due-now())/1000))
        check(len(service)==count)
    finally:
        if fixture:fixture.close()
    return {'gaps_ms':gaps[1:],'late_ms':late,'service_ms':service,'e2e_ms':e2e,'admission_ms':admit,'accepted':accepted,'backpressure_events':rejected,'max_pending':max_pending,'wall_ms':now()-start}

def stats(values):return w.summarize([{'x':v} for v in values])['x'] if values else None

def queue_experiment(src,dest):
    result={k:[] for k in ('sync','queue')}
    for i in range(2):
        for k in (('sync','queue') if i==0 else ('queue','sync')):
            m=make_db(src,dest/f'queue-{k}-{i}.db','both');r=queue_trial(m,k=='queue');result[k].append(r)
            with m.db() as c:w.valid(c);check(c.execute("SELECT count(*) FROM snapshots WHERE account='queue'").fetchone()[0]==20)
    return {'samples':result,'summary':{k:{x:stats([y for r in rs for y in r[x]]) for x in ('gaps_ms','late_ms','service_ms','e2e_ms','admission_ms')} for k,rs in result.items()}}

def correlate(rows,samples):
    # Time-weighted approximation: sample at end of ~250ms interval, include overlapping intervals.
    from bisect import bisect_left,bisect_right
    ts=[r['t_ms'] for r in samples];pairs={k:[] for k in DiskSampler.PATHS};overlaps=0
    for r in rows:
        a,b=r['start_ms'],r['end_ms'];idx0=bisect_left(ts,a);idx1=min(len(ts),bisect_right(ts,b)+1);window=samples[max(0,idx0):idx1]
        if window:overlaps+=1
        for k in pairs:
            v=[s[k] for s in window if s.get(k) is not None]
            if v:pairs[k].append((r['vfs_commit_sync_all_ms'],statistics.mean(v)))
    result={}
    for k,v in pairs.items():
        try:corr=statistics.correlation([x[0] for x in v],[x[1] for x in v]) if len(v)>=3 else None
        except statistics.StatisticsError:corr=None
        result[k]={'n':len(v),'pearson':corr,'mean':statistics.mean([x[1] for x in v]) if v else None}
    return {'overlap':overlaps,'metrics':result,'caveat':'PDH aggregate interval, includes SQLite own IO, short writes share windows; correlation not causal or per-process attribution'}

def run(dest,rounds):
    check(rounds>=100 and rounds<=120);check(dest.resolve().is_relative_to((BENCH_ROOT/'W05').resolve()) and not dest.exists());dest.mkdir(parents=True)
    report={'rounds':rounds,'started':current.now(),'source_sha256':hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest(),'volume':volume(),'variants':{},'errors':[],'limitations':'PDH volume and all-disk aggregate, no ETW attribution; separate bounded synthetic external writer; native VFS timings; synthetic caller loop not WPF; no production DB or durability modifications'}
    sampler=None
    try:
        src=dest/'seed.db';m=current.UsageManager(src,collect);seed(m,100000);ExecutionManager(m)
        models={};proxies={}
        for n in NAMES:
            m=models[n]=make_db(src,dest/(n+'.db'),n);proxies[n]=dest/(n+'.io');proxies[n].write_bytes(b'0'*4096)
            with m.db() as c:settings=w.settings(c)
            report['variants'][n]={'settings':settings,'initial_bytes':m.path.stat().st_size,'plan':plans(m),'samples':[]}
        check(all(v['settings']==report['variants']['after']['settings'] for v in report['variants'].values()))
        sampler=DiskSampler();sampler.start();time.sleep(.6);w.VFS=w.FixtureVfs()
        for i in range(rounds):
            order=list(NAMES);offset=i%len(order);order=order[offset:]+order[:offset]
            if (i//len(order))%2:order.reverse()
            for n in order:report['variants'][n]['samples'].append(trial(models[n],proxies[n]))
            if (i+1)%5==0:print('repeat',i+1,'/',rounds,flush=True)
            if (i+1)%10==0:
                (dest/'progress.json').write_text(json.dumps({'round':i+1,'rounds':rounds}),encoding='utf-8')
        for n,m in models.items():
            v=report['variants'][n];v['summary']=w.summarize(v['samples']);v['final_bytes']=m.path.stat().st_size
            with m.db() as c:w.valid(c);check(w.settings(c)==v['settings'])
        report['load_pairs']=load_pairs(src,dest)
        w.VFS.close();w.VFS=None;sampler.close();report['pdh']={'rows':sampler.rows,'errors':sampler.errors,'paths':sampler.PATHS};sampler=None
        for n,v in report['variants'].items():
            v['correlation']={k:correlate([{x[len(k)+1:]:y for x,y in r.items() if x.startswith(k+'_')} for r in v['samples']],report['pdh']['rows']) for k in ('force','miss','task_write')}
        report['load_pairs']['correlation']={k:correlate(v,report['pdh']['rows']) for k,v in report['load_pairs']['samples'].items()}
        report['queue']=queue_experiment(src,dest);check(hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest()==report['source_sha256'])
    except BaseException as e:report['errors'].append(repr(e));raise
    finally:
        if w.VFS:
            try:w.VFS.close()
            except Exception as e:report['errors'].append(repr(e))
            w.VFS=None
        if sampler:sampler.close();report['pdh']={'rows':sampler.rows,'errors':sampler.errors,'paths':sampler.PATHS}
        report['ended']=current.now();(dest/'raw.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    return report

def main():
    p=argparse.ArgumentParser();p.add_argument('--run-id',required=True);p.add_argument('--rounds',type=int,default=100);p.add_argument('--slot-confirmed',action='store_true');a=p.parse_args();check(a.slot_confirmed and a.run_id.isascii() and all(c.isalnum() or c in '-_' for c in a.run_id));check(subprocess.check_output(['git','branch','--show-current'],cwd=ROOT,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True).strip()=='t016/w05');check((BENCH_ROOT/'.measurement-lock').is_dir());lock=BENCH_ROOT/'MEASUREMENT.lock';lock.mkdir()
    try:run(BENCH_ROOT/'W05'/a.run_id,a.rounds)
    finally:lock.rmdir()
if __name__=='__main__':main()
