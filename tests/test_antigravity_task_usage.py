import json
import tempfile
import unittest
from pathlib import Path
from tools.antigravity_task_usage import import_transcript, normalize_headless
from tools.provider_paths import resolve_agy

class TaskUsageTests(unittest.TestCase):
    def test_latest_turn_and_missing(self):
        rows=[{"type":"USER_INPUT"},{"type":"PLANNER_RESPONSE","step_index":1,"input_tokens":500},
              {"type":"USER_INPUT","content":"private"},
              {"type":"PLANNER_RESPONSE","step_index":3,"model":"claude-example","input_tokens":12,"output_tokens":3,"cache_read_tokens":5},
              {"type":"PLANNER_RESPONSE","step_index":4,"model":"claude-example","input_tokens":8,"output_tokens":2,"cache_read_tokens":0}]
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"transcript.jsonl"
            p.write_text("\n".join(map(json.dumps,rows)),encoding="utf-8")
            r=import_transcript(p)
        self.assertEqual(r["provider"],"antigravity-cli")
        self.assertEqual(r["tokens"]["input_tokens"],20)
        self.assertEqual(r["tokens"]["output_tokens"],5)
        self.assertEqual(r["tokens"]["cache_read_tokens"],5)
        self.assertIsNone(r["tokens"]["thinking_tokens"])
        self.assertNotIn("private",json.dumps(r))
    def test_headless_exact(self):
        r=normalize_headless({"status":"SUCCESS","num_turns":1,"usage":{"input_tokens":10,"output_tokens":2,"thinking_tokens":3,"total_tokens":15}},"claude-example")
        self.assertEqual(r["tokens"]["thinking_tokens"],3)
        self.assertEqual(r["provider"],"antigravity-cli")
    def test_no_quota_as_task(self):
        with self.assertRaises(ValueError): normalize_headless({"status":"SUCCESS","command":{"name":"usage"},"usage":{"total_tokens":0}})
    def test_portable_location(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"agy"/"bin"/"agy.exe"
            p.parent.mkdir(parents=True);p.touch()
            self.assertEqual(resolve_agy({"LOCALAPPDATA":d},lambda _:None),str(p))
    def test_missing_location(self):
        self.assertIsNone(resolve_agy({},lambda _:None))
    def test_override_missing_does_not_fallback(self):
        self.assertIsNone(resolve_agy({"YONGLINK_AGY_EXE":"missing-agy.exe"},lambda _:"fake"))
