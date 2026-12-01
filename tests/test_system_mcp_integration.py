import unittest
from unittest.mock import patch
from tools.ui_bridge import handle
from tools.system_mcp_fixture import verify

class IntegrationMcp(unittest.TestCase):
    def test_actual_fixed_stdio_and_broker(self):
        self.assertEqual(verify(),{"status":"passed","mode":"synthetic_local","external_enabled":False})
    def test_typed_ipc(self):
        with patch("tools.system_mcp_fixture.verify",return_value={"status":"passed"}) as v,patch("tools.ui_bridge.send") as send:
            with self.assertRaises(PermissionError):handle({"version":1,"action":"mcp_fixture_check","server":"other"})
            v.assert_not_called()
            handle({"version":1,"action":"mcp_fixture_check"})
            send.assert_called_once_with("mcp_fixture_check",data={"status":"passed"})
