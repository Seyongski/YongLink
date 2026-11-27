import datetime as dt
import tempfile
import unittest
from pathlib import Path
from tools.usage_manager import UsageManager, normalize, compare, seconds_to_reset, now

RESET="2099-12-04T14:35:16Z"

def agy(remaining=95, reset=RESET):
    return {"status":"ok","observed_at":now(),"groups":[
        {"name":"Gemini Models","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_percent":remaining,"reset_at":reset}]},
        {"name":"Claude/GPT","buckets":[{"id":"3p-5h","window":"5h","remaining_percent":100,"reset_at":None}]}]}

def codex():
    bucket={"limitId":"codex","primary":{"usedPercent":10,"windowDurationMins":300,"resetsAt":4070000000},"secondary":{"usedPercent":20,"windowDurationMins":10080,"resetsAt":4070000000},"credits":{"hasCredits":False,"unlimited":False,"balance":"0"}}
    return {"status":"ok","observedAt":now(),"rateLimits":bucket,"rateLimitsByLimitId":{"codex":bucket}}

class UsageManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"usage.sqlite3"
        self.calls=0
        self.remaining=95
        self.failure=False
        def collector(provider):
            self.calls+=1
            if self.failure: raise RuntimeError("network")
            return codex() if provider=="codex" else agy(self.remaining)
        self.collector=collector
        self.m=UsageManager(self.path,collector)
    def test_codex_dedup(self):
        r=normalize("codex",codex())
        self.assertEqual(len(r["buckets"]),2)
        self.assertEqual(r["buckets"][0]["remaining"],90)
        self.assertEqual(r["credits"]["codex"]["balance"],"0")
    def test_ants_shared_groups(self):
        r=normalize("antigravity-cli",agy())
        self.assertEqual(len(r["buckets"]),2)
        self.assertIsNone(r["buckets"][1]["reset_at"])
    def test_unknown_percent(self):
        self.assertIsNone(normalize("antigravity-cli",agy(101))["buckets"][0]["used"])
    def test_cache(self):
        self.m.refresh("codex","a")
        self.assertEqual(self.m.refresh("codex","a")["status"],"cached")
        self.assertEqual(self.calls,1)
    def test_stale(self):
        old=self.m.refresh("codex","a")["snapshot"]
        self.failure=True
        r=self.m.refresh("codex","a",force=True)
        self.assertEqual(r["status"],"stale")
        self.assertEqual(r["snapshot"],old)
        self.assertEqual(self.m.refresh("codex","a")["status"],"stale")
    def test_no_initial_data(self):
        self.failure=True
        self.assertEqual(self.m.refresh("codex","a"),{"status":"unavailable","snapshot":None})
    def test_persistence_and_account_isolation(self):
        self.m.refresh("codex","a")
        self.m.refresh("antigravity-cli","b")
        m=UsageManager(self.path,self.collector)
        self.assertEqual(len(m.history("codex","a")),1)
        self.assertEqual(m.history("codex","b"),[])
        self.assertEqual(len(m.history("antigravity-cli","b")),1)
    def test_task_report(self):
        t=self.m.begin_task("antigravity-cli","a","claude-sonnet")
        self.remaining=92.5
        r=self.m.finish_task(t,{"provider":"antigravity-cli","model_id":"claude-sonnet","source":"official_headless_json","tokens":{"input_tokens":12,"output_tokens":5,"thinking_tokens":3,"cache_read_tokens":0,"total_tokens":20},"private":"do not save"})
        self.assertEqual(r["status"],"completed")
        self.assertEqual(r["usage"]["tokens"]["thinking_tokens"],3)
        self.assertNotIn("private",r["usage"])
        self.assertEqual(r["report"]["quota_deltas"][1]["delta"],2.5)
        self.assertFalse(r["report"]["quota_deltas"][1]["exact_task_attribution"])
        self.assertEqual(r["provider"],"antigravity-cli")
    def test_failed_before_not_reused(self):
        self.m.refresh("codex","a")
        self.failure=True
        t=self.m.begin_task("codex","a")
        self.failure=False
        r=self.m.finish_task(t)
        self.assertIsNone(r["before_id"])
        self.assertEqual(r["report"]["quota_deltas"],[])
    def test_failed_after(self):
        t=self.m.begin_task("codex","a")
        self.failure=True
        r=self.m.finish_task(t,status="cancelled")
        self.assertIsNone(r["after_id"])
        self.assertEqual(r["status"],"cancelled")
    def test_task_transition(self):
        t=self.m.begin_task("codex","a")
        with self.assertRaises(ValueError): self.m.finish_task(t,{"provider":"antigravity-cli"})
        self.m.finish_task(t)
        with self.assertRaises(ValueError): self.m.finish_task(t)
    def test_reset_change(self):
        a=normalize("antigravity-cli",agy())
        b=normalize("antigravity-cli",agy(90,"2099-12-05T00:00:00Z"))
        self.assertIsNone(compare(a,b,"a")[1]["delta"])
    def test_countdown(self):
        at=dt.datetime(2099,12,4,14,35,0,tzinfo=dt.timezone.utc)
        self.assertEqual(seconds_to_reset(RESET,at),16)
        self.assertIsNone(seconds_to_reset("1970-01-01T00:00:00Z",at))
    def test_invalid_schema_version(self):
        with self.m.db() as c: c.execute("PRAGMA user_version=2")
        with self.assertRaises(ValueError): UsageManager(self.path)
    def test_missing_token_not_zero(self):
        t=self.m.begin_task("codex","a")
        r=self.m.finish_task(t)
        self.assertIsNone(r["usage"]["tokens"]["input_tokens"])
