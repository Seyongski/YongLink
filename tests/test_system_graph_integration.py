import unittest
from unittest.mock import patch
from tools.system_graph_fixture import preview
from tools.ui_bridge import handle

class SystemGraphIntegration(unittest.TestCase):
    def test_real_controller_plan(self):
        d=preview()
        self.assertEqual(d["ready"],[["prepare","implement"]])
        self.assertFalse(d["execution_enabled"])
        self.assertEqual(d["state"]["attempts"],0)
        self.assertTrue(all(v["state"]=="pending" for row in d["state"]["records"].values() for v in row.values()))
    def test_ipc_is_fixed(self):
        with patch("tools.ui_bridge.send") as send:
            with self.assertRaises(PermissionError):handle({"version":1,"action":"t019_fixture_graph","repo":"C:/private"})
            send.assert_not_called()
            handle({"version":1,"action":"t019_fixture_graph"})
            self.assertEqual(send.call_args.args[0],"t019_fixture_graph")
            self.assertFalse(send.call_args.kwargs["data"]["execution_enabled"])
