import unittest
from tools.antigravity_quota_probe import normalize

def fixture(fraction=0.75, reset="2030-01-01T00:00:00Z"):
    return {"status":"SUCCESS","num_turns":0,"usage":{"total_tokens":0},"command":{"name":"usage","data":{"groups":[{"name":"Example","buckets":[{"id":"example-weekly","window":"weekly","remaining_fraction":fraction,"reset_time":reset}]}]}}}

class AntigravityQuotaTests(unittest.TestCase):
    def test_fraction(self):
        self.assertEqual(normalize(fixture())["groups"][0]["buckets"][0]["remaining_percent"],75)
    def test_epoch_sentinel(self):
        self.assertIsNone(normalize(fixture(reset="1970-01-01T00:00:00Z"))["groups"][0]["buckets"][0]["reset_at"])
    def test_valid_reset(self):
        self.assertEqual(normalize(fixture())["groups"][0]["buckets"][0]["reset_at"],"2030-01-01T00:00:00+00:00")
    def test_invalid_fraction(self):
        self.assertIsNone(normalize(fixture(fraction=1.5))["groups"][0]["buckets"][0]["remaining_percent"])
    def test_reject_inference(self):
        value=fixture()
        value["num_turns"]=1
        with self.assertRaises(ValueError): normalize(value)
    def test_reject_tokens(self):
        value=fixture()
        value["usage"]["total_tokens"]=10
        with self.assertRaises(ValueError): normalize(value)
