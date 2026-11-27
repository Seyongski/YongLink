import unittest
from tools.usage_delta import quota_delta
BASE = dict(provider="codex", account="local", pool="codex", window_minutes=300, reset_at=123456, metric="percent", used=18)
class QuotaDeltaTests(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(quota_delta(BASE,dict(BASE,used=22))["delta"],4)
        self.assertFalse(quota_delta(BASE,dict(BASE,used=22))["exact_task_attribution"])
    def test_reset(self):
        self.assertEqual(quota_delta(BASE,dict(BASE,reset_at=999999,used=1))["status"],"incomparable")
    def test_pool(self):
        self.assertEqual(quota_delta(BASE,dict(BASE,pool="other"))["status"],"incomparable")
    def test_unknown(self):
        self.assertEqual(quota_delta(BASE,dict(BASE,used=None))["status"],"unknown")
    def test_rounded_zero(self):
        self.assertEqual(quota_delta(BASE,BASE)["delta"],0)
        self.assertFalse(quota_delta(BASE,BASE)["exact_task_attribution"])
    def test_decrease(self):
        self.assertEqual(quota_delta(BASE,dict(BASE,used=17))["status"],"incomparable")
    def test_invalid(self):
        self.assertEqual(quota_delta(BASE,dict(BASE,used=101))["status"],"unknown")
