import unittest
from unittest.mock import patch
from tools.ui_bridge import handle

class SchedulerStatusIntegration(unittest.TestCase):
    def test_unconfigured_does_not_open_usage_database(self):
        with patch("tools.ui_bridge.UsageManager") as usage, patch("tools.ui_bridge.send") as send:
            handle({"version":1,"action":"t020_status"})
            send.assert_called_once_with("t020_status",configured=False)
            usage.assert_not_called()

    def test_host_owned_status_only(self):
        class HostLedger:
            def status(self):
                return {"runtime_max_parallel":1,"budget_remaining":{"requests":3},"quota":[],"jobs":[]}
        with patch("tools.ui_bridge.send") as send:
            handle({"version":1,"action":"t020_status"},scheduler=HostLedger())
            send.assert_called_once_with("t020_status",configured=True,data=HostLedger().status())

    def test_json_configuration_rejected(self):
        with patch("tools.ui_bridge.send") as send:
            with self.assertRaises(PermissionError):
                handle({"version":1,"action":"t020_status","path":"C:/private"})
            send.assert_not_called()
