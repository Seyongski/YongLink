"""Registered runtime route remains fail-closed without trusted host."""
import unittest
from unittest.mock import patch
from tools import ui_bridge

class RuntimeRoute(unittest.TestCase):
    def test_unconfigured_route_is_read_only_and_closed(self):
        with patch.object(ui_bridge,"send") as send, patch.object(ui_bridge,"UsageManager",side_effect=AssertionError("unexpected usage initialization")):
            for operation in ("project.list","plan.request","queue.retry","candidate.merge_approve"):
                ui_bridge.handle({"version":1,"action":"t023_runtime","operation":operation,"request":{}})
                kind=send.call_args.args[0]
                data=send.call_args.kwargs["data"]
                self.assertEqual(kind,"t023_runtime")
                self.assertFalse(data["ok"])
                self.assertFalse(any(data["capabilities"].values()))
                self.assertEqual(data["error"]["code"],"unsupported")
    def test_public_adapter_field_rejected(self):
        with self.assertRaises(ValueError):
            ui_bridge.handle({"version":1,"action":"t023_runtime","operation":"plan.request","request":{},"adapter":{}})
