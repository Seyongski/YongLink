"""Phase B only: private binding contract; no provider, storage or IPC launched."""
import unittest
from tools.activation_a05_facade import bind_runtime_ui
from tools.t023_wiring_facade import READ, dispatch


class HostPortFixture:
    """Contract double, not evidence of concrete Host or inference."""
    def __init__(self):
        self.calls = []
        self.rev = 4
        self.plan = dict(project_id="p", request_id="r", state="running",
                         usage={"observed_tokens": None})
        self.incomplete = False

    def ui_revision(self):
        return self.rev

    def ui_capabilities(self):
        return {k: True for k in READ | {"plan.request"}}

    def ui_scope(self):
        return {"accounts": {}, "projects": [], "graphs": [],
                "complete_graph_scope": False}

    def ui_graph(self, project):
        raise AssertionError("unexpected graph query")

    def ui_queue_metadata(self, row):
        raise AssertionError("unexpected queue query")

    def envelope(self, data):
        return {"ok": True, "revision": self.rev, "data": data}

    def ui_domain_reads(self):
        owned = {"queue.list", "queue.get", "queue.log", "work.summary",
                 "history.list", "graph.get"}
        ports = {k: lambda req: self.envelope({}) for k in READ - owned}
        ports["plan.get"] = lambda req: self.envelope(dict(self.plan))
        if self.incomplete:
            del ports["agents.list"]
        return ports

    def ui_select(self, action, request):
        return self.envelope({})

    def ui_command(self, action, request, digest):
        self.calls.append((action, request, digest))
        return self.envelope({"request_id": request["request_id"]})


class TF04BindingTests(unittest.TestCase):
    def setUp(self):
        self.host = HostPortFixture()
        self.adapter = bind_runtime_ui(self.host, queue=None, usage_path=None)
        self.read = {"project_id": "p", "payload": {"plan_request_id": "r"}}

    def test_registration_incomplete_domain_rejected(self):
        self.host.incomplete = True
        with self.assertRaises(ValueError):
            bind_runtime_ui(self.host, queue=None, usage_path=None)

    def test_status_never_dispatches_and_preserves_unknown_usage(self):
        result = dispatch("plan.get", self.read, self.adapter)
        self.assertTrue(result["ok"])
        self.assertIsNone(result["data"]["usage"]["observed_tokens"])
        self.assertEqual(self.host.calls, [])

    def test_wrong_request_and_wrong_graph_rejected(self):
        self.host.plan["request_id"] = "another"
        self.assertFalse(dispatch("plan.get", self.read, self.adapter)["ok"])
        self.host.plan.update(request_id="r", state="completed")
        self.assertFalse(dispatch("plan.get", self.read, self.adapter)["ok"])
        self.host.plan.update(graph_id="g", plan_sha="a" * 64)
        self.assertTrue(dispatch("plan.get", self.read, self.adapter)["ok"])
        self.assertEqual(self.host.calls, [])

    def test_invalid_usage_not_displayed(self):
        self.host.plan["usage"]["observed_tokens"] = -1
        self.assertFalse(dispatch("plan.get", self.read, self.adapter)["ok"])

    def test_command_passes_exact_identity_once_no_implicit_approval(self):
        request = dict(project_id="p", request_id="r", expected_revision=4,
                       payload={"intent": "request_plan"})
        result = dispatch("plan.request", request, self.adapter)
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.host.calls), 1)
        self.assertEqual(self.host.calls[0][:2], ("plan.request", request))
        self.assertEqual(len(self.host.calls[0][2]), 64)
        self.assertEqual(dispatch("plan.request", request, None)["error"]["message"],
                         "host_not_registered")
        self.assertEqual(len(self.host.calls), 1)
