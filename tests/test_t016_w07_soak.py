import json
import os
import tempfile
import unittest
from pathlib import Path

from tools.soak_benchmark import Fixture, Journal, main, run
from tools.soak_journal import inspect
from tools.soak_metrics import METRICS, ProcessSampler, Trend, _windows_api


class FakeClock:
    def __init__(self):
        self.t = 0.0
    def now(self):
        return self.t
    def sleep(self, seconds):
        if seconds <= 0:
            raise AssertionError("nonpositive sleep")
        self.t += seconds


class SoakTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"samples.jsonl"
        self.clock = FakeClock()

    def execute(self, **changes):
        options = dict(duration=10, interval=1, warmup=2, timeout=11,
                       cap=65536, sampler=lambda: {"private_bytes": 100+self.clock.t},
                       clock=self.clock.now, sleep=self.clock.sleep)
        options.update(changes)
        code = run(self.path, **options)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual(inspect(self.path)["exit_code"], code)
        return code, rows

    def test_completed_slope_missing_and_recovery(self):
        code, rows = self.execute()
        self.assertEqual(code, 0)
        end = rows[-1]
        self.assertEqual(end["samples"], 10)
        self.assertEqual(end["trends"]["private_bytes"]["count"], 8)
        self.assertAlmostEqual(end["trends"]["private_bytes"]["slope_per_hour"], 3600)
        self.assertEqual(end["missing"]["gpu_percent"], 10)
        self.assertIsNone(end["trends"]["gpu_percent"]["slope_per_hour"])
        self.assertEqual(end["fixture_counts"]["recover"], 1)

    def test_cancel_before_sample(self):
        code, rows = self.execute(cancel=lambda: True)
        self.assertEqual((code, rows[-1]["samples"]), (2, 0))

    def test_cancel_during_wait(self):
        code, rows = self.execute(cancel=lambda: self.clock.t >= 2.25)
        self.assertEqual((code, rows[-1]["samples"]), (2, 3))

    def test_timeout(self):
        code, rows = self.execute(timeout=3)
        self.assertEqual((code, rows[-1]["samples"]), (3, 3))

    def test_error_redacted(self):
        def fail():
            raise RuntimeError("secret")
        code, rows = self.execute(sampler=fail)
        self.assertEqual(code, 4)
        self.assertEqual(rows[-1]["error"], "RuntimeError")
        self.assertNotIn("secret", self.path.read_text())

    def test_keyboard_interrupt(self):
        def interrupt():
            raise KeyboardInterrupt()
        self.assertEqual(self.execute(sampler=interrupt)[0], 2)

    def test_cap_and_terminal_reservation(self):
        code, rows = self.execute(duration=200, timeout=201, cap=16384)
        self.assertEqual(code, 5)
        self.assertLessEqual(self.path.stat().st_size, 16384)
        self.assertEqual(rows[-1]["status"], "log_limit")

    def test_create_only(self):
        self.path.write_text("preserve")
        with self.assertRaises(FileExistsError):
            self.execute()
        self.assertEqual(self.path.read_text(), "preserve")

    def test_abrupt_end_and_torn_line(self):
        journal = Journal(self.path, 65536)
        journal.write(dict(type="header", schema=1))
        journal.write(dict(type="sample", seq=0, elapsed_s=0))
        journal.close()
        self.assertEqual(inspect(self.path)["status"], "incomplete")
        with self.path.open("ab") as f:
            f.write(b'{"type":')
        self.assertEqual(inspect(self.path)["status"], "incomplete")

    def test_invalid_sequence(self):
        self.path.write_text('{"type":"header","schema":1}\n{"type":"sample","seq":2,"elapsed_s":0}\n')
        self.assertEqual(inspect(self.path)["status"], "invalid")

    def test_skipped_schedule_no_catchup(self):
        def slow():
            self.clock.t += 2.5
            return {}
        code, rows = self.execute(sampler=slow)
        self.assertEqual(code, 0)
        self.assertGreater(rows[-1]["skipped"], 0)
        self.assertLess(rows[-1]["samples"], 10)

    def test_invalid_metric_null(self):
        code, rows = self.execute(sampler=lambda: {"cpu_percent": float("nan"), "handles": -1, "threads": True})
        self.assertEqual(code, 0)
        self.assertTrue(all(v is None for v in rows[1]["metrics"].values()))

    def test_recovery_from_peak(self):
        trend = Trend()
        for t, v in enumerate((10, 30, 15)):
            trend.add(t, v)
        self.assertEqual(trend.report()["recovery_from_peak"], 15)

    def test_fixture_bounded_and_cancelled(self):
        fixture = Fixture()
        for _ in range(900):
            fixture.tick()
        self.assertEqual(fixture.pending, 0)
        self.assertTrue(fixture.connected)
        self.assertEqual(len(fixture.counts), 9)
        self.assertEqual(fixture.counts["cancel"], 100)
        self.assertEqual((fixture.completed, fixture.cancelled, fixture.recovered), (100,100,100))
        self.assertEqual(fixture.chunks, [])

    def test_timeout_after_slow_sample(self):
        def slow():
            self.clock.t += 15
            return {}
        code, rows = self.execute(sampler=slow)
        self.assertEqual((code,rows[-1]["samples"]), (3,0))

    def test_nonfinite_journal_invalid(self):
        self.path.write_text('{"type":"header","schema":1}\n{"type":"sample","seq":0,"elapsed_s":NaN}\n')
        self.assertEqual(inspect(self.path)["status"], "invalid")

    @unittest.skipUnless(os.name == "nt", "Windows counters")
    def test_windows_sampler_functional(self):
        sample = ProcessSampler()()
        self.assertEqual(set(sample), set(METRICS))
        self.assertIsNone(sample["cpu_percent"])
        for key in ("working_set_bytes", "private_bytes", "handles", "threads"):
            self.assertGreater(sample[key],0)
        self.assertIsNone(sample["gpu_percent"])
        self.assertIsNone(sample["dispatcher_delay_ms"])

    @unittest.skipUnless(os.name == "nt", "Windows counters")
    def test_cached_abi_fresh_counters(self):
        sampler = ProcessSampler()
        first = sampler()
        api = _windows_api()
        with open(self.path, "wb") as handle:
            second = sampler()
            self.assertGreaterEqual(second["handles"], first["handles"]+1)
        third = sampler()
        self.assertIs(api, _windows_api())
        self.assertLess(third["handles"], second["handles"])
        self.assertGreater(third["threads"], 0)

    def test_cli_requires_slot_and_refuses_existing_lock(self):
        lock = self.path.with_name("slot.lock")
        lock.write_text("other worker")
        args = ["--output",str(self.path),"--cancel-file",str(self.path.with_name("cancel")),
                "--slot-lock",str(lock)]
        with self.assertRaises(SystemExit):
            main(args)
        with self.assertRaises(SystemExit):
            main(args+["--slot-approved"])
        self.assertEqual(lock.read_text(), "other worker")
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
