import unittest
from tools.startup_perf_benchmark import METRICS, order, summarize, validate


class StartupBenchmarkTests(unittest.TestCase):
    def test_alternating_pairs(self):
        sequence = order(11)
        self.assertEqual(sequence[:4], ["before", "after", "after", "before"])
        self.assertEqual(sequence.count("before"), 11)
        self.assertEqual(sequence.count("after"), 11)
        with self.assertRaises(ValueError):
            order(9)

    def test_statistics(self):
        self.assertEqual(summarize(range(1, 21)),
                         {"min": 1, "median": 10.5, "p95": 19, "max": 20})

    def test_validation(self):
        sample = dict.fromkeys(METRICS, 1)
        sample["mode"] = "before"
        validate(sample, "before")
        for bad in (None, True, -1, float("nan"), float("inf")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(dict(sample, first_render_ms=bad), "before")
        with self.assertRaises(ValueError):
            validate(dict(sample, ready_ms=0), "before")
        with self.assertRaises(ValueError):
            validate(sample, "after")
