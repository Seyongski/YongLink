"""Offline, synthetic W01 fixtures. Never invokes a provider CLI."""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tools.execution_manager import EventParser, run_process
from tools.process_telemetry import ProcessTelemetry


class FakeJob:
    def accounting_snapshot(self):
        return (123456, 3, 0)

    def peak_commit_bytes(self):
        return 400


class FakeReader:
    def __init__(self):
        self.items = {7: ((7, 100), 10, 20), 8: ((8, 100), 30, 40)}

    def pids(self):
        return set(self.items)

    def read(self, pid):
        return self.items[pid]


class AggregationTests(unittest.TestCase):
    def test_pid_reuse_and_missing_member(self):
        reader = FakeReader()
        t = ProcessTelemetry(FakeJob(), reader)
        t.sample(force=True)
        # Same PID, different creation time, plus a vanished/foreign member.
        reader.items = {7: ((7, 200), 100, 200), 9: None}
        t.sample(force=True)
        t.capture_accounting()
        r = t.report(True)
        self.assertEqual(r["cpu_time_ms"], 12.3456)
        self.assertEqual(r["memory_observed_process_count"], 3)
        self.assertEqual(r["peak_private_bytes"], 100)
        self.assertEqual(r["peak_working_set_bytes"], 200)
        self.assertEqual(r["memory_sample_errors"], 1)
        self.assertEqual(r["peak_job_commit_bytes"], 400)
        self.assertIsNone(r["gpu_vram_bytes"])
        self.assertEqual(r["completeness"], "partial")

    def test_missing_samples_are_not_zero(self):
        reader = FakeReader()
        reader.items = {7: None}
        t = ProcessTelemetry(FakeJob(), reader)
        t.sample(force=True)
        t.capture_accounting()
        r = t.report(False)
        self.assertIsNone(r["peak_private_bytes"])
        self.assertEqual(r["memory_unobserved_process_count"], 3)
        self.assertFalse(r["cpu_final"])

    def test_interval_and_isolation(self):
        reader = FakeReader()
        a = ProcessTelemetry(FakeJob(), reader)
        b = ProcessTelemetry(FakeJob(), FakeReader())
        with patch("tools.process_telemetry.time.monotonic", return_value=10):
            a.sample()
            a.sample()
        self.assertEqual(a.samples, 1)
        self.assertEqual(b.samples, 0)

    def test_duplicate_identity_not_double_counted(self):
        reader = FakeReader()
        reader.items = {7: ((7, 100), 10, 20), 8: ((7, 100), 10, 20)}
        t = ProcessTelemetry(FakeJob(), reader)
        t.sample(force=True)
        r = t.report(False)
        self.assertEqual(r["peak_private_bytes"], 10)
        self.assertEqual(r["memory_sample_errors"], 1)


@unittest.skipUnless(os.name == "nt", "Windows job fixture")
class RealJobTests(unittest.TestCase):
    def run_fixture(self, code, cancel=None):
        with tempfile.TemporaryDirectory() as root:
            parser = EventParser("codex", None)
            state = run_process([sys.executable, "-c", code], None, root, 8,
                                cancel or threading.Event(), parser, lambda _: None, collect_resources=True)
            return state, parser.resource_report

    def test_short_child_cpu_and_parent_exit(self):
        child = "sum(i*i for i in range(300000)); import time; time.sleep(.05)"
        long_child = "import time; x=bytearray(8*1024*1024); time.sleep(6)"
        code = ("import subprocess,sys,time;time.sleep(.4);"
                "subprocess.run([sys.executable,'-c'," + repr(child) + "],check=True);"
                "subprocess.Popen([sys.executable,'-c'," + repr(long_child) +
                "],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);"
                "time.sleep(1.4);print('{\"type\":\"turn.completed\"}',flush=True)")
        status, r = self.run_fixture(code)
        self.assertEqual(status, "completed")
        self.assertTrue(r["cpu_final"])
        self.assertEqual(r["assigned_process_count"], 3)
        self.assertGreater(r["cpu_time_ms"], 0)
        self.assertGreater(r["peak_private_bytes"], 0)
        self.assertGreater(r["peak_working_set_bytes"], 0)
        self.assertGreaterEqual(r["memory_observed_process_count"], 2)
        self.assertTrue(r["cleanup_confirmed"])

    def test_two_jobs_do_not_share_members(self):
        result = {}
        def run(key, code):
            result[key] = self.run_fixture(code)
        one = "import time;time.sleep(1.3);print('{\"type\":\"turn.completed\"}',flush=True)"
        two = ("import subprocess,sys,time;time.sleep(.3);"
               "subprocess.Popen([sys.executable,'-c','import time;time.sleep(5)'],"
               "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);"
               "time.sleep(1.3);print('{\"type\":\"turn.completed\"}',flush=True)")
        a = threading.Thread(target=run, args=("a", one))
        b = threading.Thread(target=run, args=("b", two))
        a.start(); b.start(); a.join(15); b.join(15)
        self.assertEqual(set(result), {"a", "b"})
        self.assertEqual(result["a"][0], "completed")
        self.assertEqual(result["b"][0], "completed")
        self.assertEqual(result["a"][1]["assigned_process_count"], 1)
        self.assertEqual(result["b"][1]["assigned_process_count"], 2)

    def test_default_off_preserves_contract(self):
        with tempfile.TemporaryDirectory() as root:
            parser = EventParser("codex", None)
            state = run_process([sys.executable, "-c",
                "import time;time.sleep(.15);print('{\"type\":\"turn.completed\"}',flush=True)"],
                None, root, 5, threading.Event(), parser, lambda _: None)
            self.assertEqual(state, "completed")
            self.assertFalse(hasattr(parser, "resource_report"))

    def test_cancel_and_error_capture(self):
        cancel = threading.Event()
        timer = threading.Timer(.7, cancel.set)
        timer.start()
        try:
            status, r = self.run_fixture("import time;time.sleep(10)", cancel)
            self.assertEqual(status, "cancelled")
            self.assertTrue(r["cleanup_confirmed"])
            self.assertTrue(r["cpu_final"])
        finally:
            timer.cancel()
        status, r = self.run_fixture("raise SystemExit(2)")
        self.assertEqual(status, "failed")
        self.assertTrue(r["cleanup_confirmed"])
        self.assertTrue(r["cpu_final"])


if __name__ == "__main__":
    unittest.main()
