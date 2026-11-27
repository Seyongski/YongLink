import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from tools.usage_manager import UsageManager, now
from tools.ui_bridge import handle

class ChatGptUsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        def no_probe(provider):
            raise AssertionError("ChatGPT must not probe Codex or fake subscription quota")
        self.usage=UsageManager(Path(self.tmp.name)/"usage.sqlite3",collector=no_probe)
        self.slot="siwc-"+"a"*64

    def test_official_response_tokens_only(self):
        row=self.usage.record_chatgpt(self.slot,"model-fixture",now(),"completed",{"input_tokens":3,"output_tokens":2,"total_tokens":5})
        self.assertEqual(row["provider"],"chatgpt")
        self.assertEqual(row["usage"]["source"],"official_siwc_responses")
        self.assertEqual(row["usage"]["tokens"]["total_tokens"],5)
        self.assertIsNone(row["usage"]["tokens"]["thinking_tokens"])
        self.assertEqual(row["report"]["quota_deltas"],[])
        self.assertIsNone(row["before_id"])
        self.assertIsNone(row["after_id"])

    def test_invalid_account_and_bad_status_rejected(self):
        for account,status in [("local-codex","completed"),(self.slot,"running")]:
            with self.assertRaises(ValueError):
                self.usage.record_chatgpt(account,"model-fixture",now(),status,{})

    def test_bridge_history_account_isolated(self):
        for slot in (self.slot,"siwc-"+"b"*64):
            with contextlib.redirect_stdout(io.StringIO()):
                handle({"version":1,"action":"record_chatgpt","account":slot,"model":"fixture","started_at":now(),"status":"cancelled","tokens":{}},usage=self.usage)
        buf=io.StringIO()
        with contextlib.redirect_stdout(buf):
            handle({"version":1,"action":"history","accounts":{"chatgpt":self.slot},"providers":["chatgpt"]},usage=self.usage)
        rows=json.loads(buf.getvalue())["items"]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["account"],self.slot)
        self.assertIsNone(rows[0]["usage"]["tokens"]["input_tokens"])

    def test_chatgpt_quota_refresh_not_supported(self):
        with self.assertRaises(ValueError):
            handle({"version":1,"action":"refresh","providers":["chatgpt"]},usage=self.usage)
