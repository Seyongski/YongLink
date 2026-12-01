"""Phase B fixture only. No provider calls, user DB or user repository."""
import tempfile
import unittest
from pathlib import Path

from tools.t023_wiring import Attempt, Blocked, Journal, STEPS
from tools.t023_wiring_facade import dispatch, work_summary


class FixturePorts:
    def __init__(self):
        self.attempt = Attempt("project", "graph", "task", "plan", "attempt", "a"*64)
        self.calls = []
        self.granted = True
        self.safe = True
        self.fail_phase = None
        self.receipts = {}

    def authorized(self, attempt):
        return self.granted and attempt == self.attempt

    def ready(self):
        return [self.attempt]

    def reconcile_global(self):
        return self.safe

    def recover(self, attempt, phase, links):
        return self.receipts.get(phase)

    def __getattr__(self, phase):
        keys = dict(STEPS)[phase]

        def operation(attempt, links):
            self.calls.append(phase)
            receipt = dict(links, attempt_id=attempt.attempt_id,
                           request_sha=attempt.request_sha, process_absent=True)
            if phase == "execute":
                receipt.update(terminal_state="completed", kind="execution")
            receipt.update({key: "fixture-" + key for key in keys})
            if phase == "execute":
                receipt["execution_id"] = links["prepared_execution_id"]
            self.receipts[phase] = receipt
            if self.fail_phase == phase:
                raise RuntimeError("fixture interruption after side effect")
            return receipt
        return operation


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "journal.db"
        self.ports = FixturePorts()
        self.journal = Journal(self.path, self.ports)
        self.journal.initialize()

    def test_full_flow_and_duplicate_ready(self):
        for _ in STEPS:
            self.assertTrue(self.journal.advance())
        self.assertFalse(self.journal.advance())
        self.assertEqual(self.ports.calls, [step for step, _ in STEPS])

    def test_reopen_reconcile_without_execute_replay(self):
        self.ports.fail_phase = "execute"
        for _ in range(3):
            self.journal.advance()
        with self.assertRaises(RuntimeError):
            self.journal.advance()
        reopened = Journal(self.path, self.ports)
        with self.assertRaises(Blocked):
            reopened.advance()
        reopened.reconcile()
        reopened.advance()
        reopened.advance()
        self.assertFalse(reopened.advance())
        self.assertEqual(self.ports.calls.count("execute"), 1)

    def test_missing_receipt_quarantines(self):
        self.ports.fail_phase = "reserve"
        self.journal.advance()
        with self.assertRaises(RuntimeError):
            self.journal.advance()
        self.ports.receipts.clear()
        with self.assertRaises(Blocked):
            self.journal.reconcile()
        with self.assertRaises(Blocked):
            self.journal.advance()
        self.assertEqual(self.ports.calls, ["enqueue", "reserve"])

    def test_denied_and_global_quarantine(self):
        self.ports.granted = False
        with self.assertRaises(Blocked):
            self.journal.advance()
        self.ports.granted = True
        self.ports.safe = False
        with self.assertRaises(Blocked):
            self.journal.advance()
        self.assertEqual(self.ports.calls, [])

    def test_attempt_identity_conflict(self):
        self.journal.register(self.ports.attempt)
        alternate = Attempt("project", "graph", "other", "plan", "attempt", "b"*64)
        self.ports.attempt = alternate
        with self.assertRaises(Blocked):
            self.journal.register(alternate)

    def test_crash_at_every_transition(self):
        for index, (phase, _) in enumerate(STEPS):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                ports = FixturePorts()
                path = Path(folder) / "test.db"
                journal = Journal(path, ports)
                journal.initialize()
                for _ in range(index):
                    journal.advance()
                ports.fail_phase = phase
                with self.assertRaises(RuntimeError):
                    journal.advance()
                journal = Journal(path, ports)
                with self.assertRaises(Blocked):
                    journal.advance()
                journal.reconcile()
                for _ in range(len(STEPS) - index - 1):
                    journal.advance()
                self.assertFalse(journal.advance())
                self.assertEqual(ports.calls, [name for name, _ in STEPS])

    def test_revoked_grant_blocks_new_execution_but_not_settlement(self):
        for _ in range(3):
            self.journal.advance()
        self.ports.granted = False
        with self.assertRaises(Blocked):
            self.journal.advance()
        self.ports.granted = True
        self.journal.advance()
        self.ports.granted = False
        self.journal.advance()
        self.journal.advance()
        self.assertEqual(self.ports.calls[-2:], ["settle", "apply"])

    def test_no_dispatch_receipt_requires_cancelled_and_no_usage(self):
        for _ in range(3):
            self.journal.advance()
        self.ports.fail_phase = "execute"
        with self.assertRaises(RuntimeError):
            self.journal.advance()
        r = self.ports.receipts["execute"]
        r.update(kind="not_dispatched", usage_id=None, execution_id=None,
                 terminal_state="completed")
        with self.assertRaises(Blocked):
            self.journal.reconcile()
        r["terminal_state"] = "cancelled"
        self.journal.reconcile()
        self.journal.advance()
        self.journal.advance()

    def test_receipt_mismatch(self):
        self.ports.fail_phase = "enqueue"
        with self.assertRaises(RuntimeError):
            self.journal.advance()
        self.ports.receipts["enqueue"]["request_sha"] = "b"*64
        with self.assertRaises(Blocked):
            self.journal.reconcile()


class FixtureFacade:
    def __init__(self):
        self.calls = []
    def revision(self):
        return 1
    def capabilities(self):
        return {"graph.get": True, "plan.request": True}
    def read(self, action, request):
        self.calls.append(("read", action))
        return {"ok": True, "revision": 1, "data": {"tasks": []}}
    def command(self, action, request, digest):
        self.calls.append(("command", action))
        return {"ok": False, "revision": 1, "data": {},
                "error": {"code": "blocked_approval", "message": "fixture", "retryable": False}}


class FacadeTests(unittest.TestCase):
    def test_missing_runtime(self):
        result = dispatch("plan.request", {})
        self.assertFalse(result["ok"])
        self.assertFalse(any(result["capabilities"].values()))

    def test_read_no_command_and_ui_approval_rejected(self):
        facade = FixtureFacade()
        self.assertTrue(dispatch("graph.get", {"project_id": "p"}, facade)["ok"])
        request = {"project_id": "p", "request_id": "r", "expected_revision": 1,
                   "payload": {"approved": True}}
        self.assertFalse(dispatch("plan.request", request, facade)["ok"])
        self.assertEqual(facade.calls, [("read", "graph.get")])
        del request["payload"]
        self.assertFalse(dispatch("plan.request", request, facade)["ok"])
        self.assertEqual(facade.calls[-1], ("command", "plan.request"))

    def test_actual_origin_and_logical_counts(self):
        history = [{"origin": "normal", "usage_id": str(i)} for i in range(9)]
        history.append({"origin": "unknown", "usage_id": "legacy"})
        tasks = [{"project_id": "p", "graph_id": "g", "task_id": "t", "state": "queued"}]
        summary = work_summary(history, tasks, [], counts_complete=True, history_complete=True)
        self.assertEqual(len(summary["recent_normal"]), 7)
        self.assertEqual(summary["unknown_origin_count"], 1)
        self.assertEqual(summary["counts"]["waiting"], 1)
        summary = work_summary(history, tasks*2, [], counts_complete=True, history_complete=True)
        self.assertFalse(summary["counts_complete"])
        self.assertIsNone(summary["counts"]["waiting"])


if __name__ == "__main__":
    unittest.main()
