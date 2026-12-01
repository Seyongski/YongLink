"""Test the proposed common-file patch in memory; never edit ui_bridge.py."""
import contextlib, difflib, io, json, queue, sqlite3, tempfile, threading, types, unittest
from pathlib import Path
from unittest.mock import patch
from tools import ui_bridge
from tools.usage_manager import UsageManager
from tools.sqlite_perf_w05 import collect
from tools.sqlite_perf_w05_final import FixtureQueue, correlate

OLD='''    elif action=="history":
        with usage.db() as c:
            where=" OR ".join("(provider=? AND account=?)" for _ in providers)
            args=[v for provider in providers for v in (provider,slots[provider])]
            rows=c.execute("SELECT id FROM tasks WHERE "+where+" ORDER BY started_at DESC LIMIT 100",args).fetchall() if providers else []
        send("history",items=[usage.get_task(r["id"]) for r in rows])
'''
NEW='''    elif action=="history":
        selected={provider:slots[provider] for provider in providers}
        if all(isinstance(account,str) and account.strip() for account in selected.values()):
            send("history",items=usage.recent_tasks(selected))
        else:
            # Preserve legacy handling of unsupported slot values until separately approved.
            with usage.db() as c:
                where=" OR ".join("(provider=? AND account=?)" for _ in providers)
                args=[v for provider,account in selected.items() for v in (provider,account)]
                rows=c.execute("SELECT id FROM tasks WHERE "+where+" ORDER BY started_at DESC LIMIT 100",args).fetchall()
            send("history",items=[usage.get_task(r["id"]) for r in rows])
'''
def patched_source(source=None):
    source=Path(ui_bridge.__file__).read_text(encoding='utf-8') if source is None else source
    if source.count(OLD)==1 and source.count(NEW)==0:return source,source.replace(OLD,NEW)
    if source.count(NEW)==1 and source.count(OLD)==0:return source.replace(NEW,OLD),source
    raise AssertionError('history context changed; integrator must rebase patch')
def patch_text():
    a,b=patched_source()
    return ''.join(difflib.unified_diff(a.splitlines(keepends=True),b.splitlines(keepends=True),fromfile='a/tools/ui_bridge.py',tofile='b/tools/ui_bridge.py',n=3))
def module_from(source):
    m=types.ModuleType('tools._w05_integrator_fixture');m.__file__=ui_bridge.__file__;m.__package__='tools';exec(compile(source,m.__file__,'exec'),m.__dict__);return m
def bridge_pair():
    source=Path(ui_bridge.__file__).read_text(encoding='utf-8');a,b=patched_source(source)
    # After integration, test the actual imported candidate and reconstructed legacy.
    return (ui_bridge,module_from(b)) if source==a else (module_from(a),ui_bridge)

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.m=UsageManager(Path(t.name)/'fixture.db',collect);self.legacy,self.candidate=bridge_pair()
        self.providers=['codex','antigravity-cli','chatgpt','gemini-cli','claude-code'];self.slots={p:'slot-'+p for p in self.providers}
        with self.m.db() as c:
            for i in range(140):
                p=self.providers[i%5];a=self.slots[p] if i%7 else 'foreign-slot';u=json.dumps({'tokens':{'total_tokens':None if i%3 else i}}) if i%2 else None
                c.execute('INSERT INTO tasks(id,provider,account,model,started_at,status,usage,report) VALUES(?,?,?,?,?,?,?,?)',(str(i),p,a,None,f'2026-01-01T00:{i//60:02d}:{i%60:02d}+00:00','completed',u,json.dumps({'quota_deltas':[]}) if i%2 else None))
        self.m.collector=lambda p:self.fail('history must not collect')
    def call(self,module,providers,slots):
        with contextlib.redirect_stdout(io.StringIO()) as out:module.handle({'version':1,'action':'history','providers':providers,'accounts':slots},usage=self.m)
        return [json.loads(x) for x in out.getvalue().splitlines()]
    def test_mixed_provider_exact_and_single_connection(self):
        before=self.call(self.legacy,self.providers,self.slots);self.assertEqual(len(before[0]['items']),100)
        with patch.object(self.m,'db',wraps=self.m.db) as db,patch.object(self.m,'get_task',side_effect=AssertionError('N+1')):
            after=self.call(self.candidate,self.providers,self.slots);self.assertEqual(db.call_count,1)
        self.assertEqual(before,after);self.assertTrue(all(x['account']==self.slots[x['provider']] for x in after[0]['items']))
        self.assertEqual(self.call(self.legacy,['chatgpt'],self.slots),self.call(self.candidate,['chatgpt'],self.slots))
    def test_empty_and_bad_inputs(self):
        with patch.object(self.m,'db',side_effect=AssertionError('empty history opens DB')):self.assertEqual(self.call(self.candidate,[],{}),[{'type':'history','items':[]}])
        for mod in (self.legacy,self.candidate):
            with self.assertRaises(KeyError):self.call(mod,['codex'],{})
            for invalid in (['unknown'],['codex','codex'],'codex'):
                with self.assertRaises(ValueError):self.call(mod,invalid,self.slots)
        # Existing unsupported inputs retain legacy SQL binding / errors, without
        # weakening recent_tasks' strict account API or changing supported paths.
        with self.m.db() as c:
            for slot in ('','42'):
                c.execute("INSERT INTO tasks(id,provider,account,started_at,status) VALUES(?,?,?,?,?)",('legacy-'+slot,'codex',slot,'2026-01-02T00:00:00+00:00','completed'))
        for invalid in ('',None,42,'   '):
            self.assertEqual(self.call(self.legacy,['codex'],{'codex':invalid}),self.call(self.candidate,['codex'],{'codex':invalid}))
        for mod in (self.legacy,self.candidate):
            with self.assertRaises(sqlite3.ProgrammingError):self.call(mod,['codex'],{'codex':[]})
    def test_patch_only_history(self):
        a,b=patched_source();self.assertEqual(a.replace(OLD,NEW),b);self.assertEqual(patched_source(a),(a,b));self.assertEqual(patched_source(b),(a,b));self.assertIn('+++ b/tools/ui_bridge.py',patch_text())
    def test_queue_bound_cancel_failure_and_commit_ack(self):
        q=FixtureQueue(1);started=threading.Event();release=threading.Event();ran=[]
        def blocked():started.set();release.wait(5);ran.append('committed');return 'commit-result'
        try:
            f=q.submit(blocked);self.assertTrue(started.wait(3));self.assertFalse(f.done());self.assertFalse(f.cancel())
            g=q.submit(lambda:ran.append('cancelled-wrote'));self.assertTrue(g.cancel())
            with self.assertRaises(queue.Full):q.submit(lambda:None)
            release.set();self.assertEqual(f.result(5),'commit-result');q.q.join();self.assertEqual(ran,['committed']);self.assertTrue(g.cancelled())
            def fail():raise OSError('fixture write failed')
            h=q.submit(fail)
            with self.assertRaises(OSError):h.result(5)
        finally:release.set();q.close()
        with self.assertRaises(RuntimeError):q.submit(lambda:None)
    def test_pdh_correlation_missing_is_not_zero(self):
        rows=[{'start_ms':i*100,'end_ms':i*100+40,'vfs_commit_sync_all_ms':float(i+1)} for i in range(3)]
        samples=[{'t_ms':i*100+50,'f_queue':float(i+1)} for i in range(3)]
        r=correlate(rows,samples);self.assertEqual(r['metrics']['f_queue']['n'],3);self.assertAlmostEqual(r['metrics']['f_queue']['pearson'],1);self.assertEqual(r['metrics']['f_write_s']['n'],0);self.assertIsNone(r['metrics']['f_write_s']['pearson'])
