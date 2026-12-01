"""Phase B only: isolated real stores, no provider inference, no user DB."""
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
import uuid

from tools.execution_manager import ExecutionManager
from tools.execution_queue import request_digest
from tools.t019_development import parse_plan
from tools.t023_wiring import Attempt, Blocked
from tools.tf01_workflow import HostCommands, TextWorkflow, bootstrap


def config():
    return dict(agents={"w": dict(provider="codex", account="a", model="fixture-w"),
                        "v": dict(provider="antigravity-cli", account="b", model="fixture-v")},
                requests={"task": "a"*64}, worker_aliases=["w"],
                validator_aliases=["v"], budget_ref="b"*64)


class PlanShapeTests(unittest.TestCase):
    def test_bounded_text_schema(self):
        c = config()
        prompt = TextWorkflow.planner_prompt("Produce a short inventory description", c)
        self.assertIn("paths must be []", prompt)
        c, agents = TextWorkflow.config({"plan_config": c})
        valid = [{"id": "task", "depends": [], "paths": [], "writer": "w", "reviewer": "v"}]
        self.assertEqual(len(parse_plan(json.dumps(valid), agents=agents, requests=c["requests"],
                                        allowed_paths=[], text_only=True)), 1)
        for changed in (dict(valid[0], paths=["a.py"]), dict(valid[0], reviewer="w"),
                        dict(valid[0], id="other"), dict(valid[0], depends=["task"])):
            with self.assertRaises((ValueError, PermissionError)):
                parse_plan(json.dumps([changed]), agents=agents, requests=c["requests"],
                           allowed_paths=[], text_only=True)


class NoExecution:
    """Fixture explicitly forbids all I/O; this does not qualify live transport."""
    def collector(self, *args):
        raise AssertionError("no quota probe")
    def make_manager(self, usage, host):
        def never(*args, **kwargs):
            raise AssertionError("no dispatch in this test")
        return ExecutionManager(usage, never, never)
    def authorize_text(self, attempt, material):
        return material["request"]["model"] == "fixture-planner"
    def reconcile_global(self, host):
        return True
    def verify_absent(self, *args):
        return False


class Policy:
    def authorize_material(self, attempt, material, grant):
        return grant["purpose"] == "planner"
    def verify_ledger(self, *args):
        return False


@unittest.skipUnless(os.name == "nt", "Windows DPAPI and OS lock")
class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.proof = object()
        self.executor = NoExecution()
        self.policy = Policy()
        self.host = self.open(True)
        self.addCleanup(lambda: self.host.shutdown())
        self.commands = HostCommands(self.host)

    def open(self, create):
        return bootstrap(self.root, policy=self.policy, executor=self.executor,
                         human=lambda scope, proof: proof is self.proof,
                         create=create, start_loop=False)

    def material(self):
        request = dict(provider="codex", account="a", model="fixture-planner",
                       prompt=TextWorkflow.planner_prompt("inventory", config()),
                       workspace=str(self.root), timeout=30)
        a = Attempt("p", "g", "planner", "plan", uuid.uuid4().hex, request_digest(request))
        scope = {k: getattr(a, k) for k in ("project_id", "graph_id", "task_id", "stage", "attempt_id")}
        spec = dict(scope, queue_job_id=uuid.uuid4().hex, request_sha256=a.request_sha,
                    provider=request["provider"], account=request["account"], model=request["model"],
                    subscription_only=True)
        return a, dict(request=request, scope=scope, spec=spec,
                       execution_id=uuid.uuid4().hex, plan_config=config())

    def test_startup_no_dispatch_singleton_and_reopen(self):
        self.assertEqual(self.host.authority.enabled(), (0, 0))
        self.assertEqual(self.commands.planner_status("p")["state"], "not_requested")
        self.assertIsNone(self.host.ledger.recovery_record())
        self.assertFalse(self.host.journal.in_progress())
        with self.assertRaises((OSError, Blocked)):
            self.open(False)
        self.host.shutdown()
        self.host = self.open(False)
        self.assertFalse(self.host.journal.in_progress())
        self.assertIsNone(self.host.workflow.project_graph("p"))

    def test_request_binding_and_dedup_restart_revoke(self):
        self.host.set_enabled(True, 0)
        self.host.lifecycle("p", "start", 0)
        attempt, m = self.material()
        with self.assertRaises(PermissionError):
            self.host.request_planner(attempt, m, True, time.time()+60)
        expires = time.time()+300
        ref = self.host.request_planner(attempt, m, self.proof, expires)
        self.assertEqual(self.host.request_planner(attempt, m, self.proof, expires), ref)
        changed = copy.deepcopy(m)
        changed["plan_config"]["budget_ref"] = "c"*64
        with self.assertRaises(Blocked):
            self.host.request_planner(attempt, changed, self.proof, expires)
        other, other_material = self.material()
        with self.assertRaises(Blocked):
            self.host.request_planner(other, other_material, self.proof, expires)
        self.assertIsNone(self.host.workflow.next_material("p", self.host))
        with self.assertRaises(Blocked):
            self.commands.approve_plan("p", self.proof, expires, request_id="approve", expected_version=0)
        self.host.shutdown()
        self.host = self.open(False)
        self.assertEqual(self.host.journal.planner_for_project("p")[0], attempt)
        self.assertEqual(self.host.request_planner(attempt, m, self.proof, expires), ref)
        self.assertTrue(self.host.authorized(attempt))
        self.host.revoke(ref)
        self.assertFalse(self.host.authorized(attempt))
        self.assertIsNone(self.host.ledger.recovery_record())
        self.assertEqual(self.host.journal.record(attempt.attempt_id)[1], 0)

    def test_stop_before_enqueue_no_synthetic_receipt(self):
        self.host.set_enabled(True, 0)
        self.host.lifecycle("p", "start", 0)
        a, m = self.material()
        ref = self.host.request_planner(a, m, self.proof, time.time()+300)
        self.host.revoke(ref)
        self.host.lifecycle("p", "stop", 1)
        self.assertTrue(self.host.tick())
        row = self.host.journal.record(a.attempt_id)
        self.assertEqual(row[1:3], (6, False))
        self.assertEqual(row[3], {"kind":"never_enqueued","terminal_state":"cancelled",
                                  "no_effect_verified":True})
        self.assertIsNone(self.host.ledger.recovery_record())
        with self.host.manager.usage.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0],0)
        self.assertIsNone(self.host.workflow.project_graph("p"))
        self.assertFalse(self.host.journal.in_progress())
        self.assertFalse(self.host.tick())
        self.assertEqual(self.host.authority.project("p")[0],"finished")


@unittest.skipUnless(os.name == "nt", "Windows DPAPI and OS lock")
class PlannerFlowTests(unittest.TestCase):
    def test_real_stores_synthetic_transport_plan_then_separate_approval(self):
        import datetime as dt
        from unittest.mock import patch
        from tools.usage_manager import now as usage_now
        from tools.t023_wiring import STEPS
        proof = object()
        calls = []
        plan = json.dumps([{"id": "task", "depends": [], "paths": [],
                            "writer": "w", "reviewer": "v"}])

        class Executor(NoExecution):
            def collector(self, provider):
                bucket = {"limitId": "codex",
                          "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 4070000000},
                          "secondary": {"usedPercent": 20, "windowDurationMins": 10080, "resetsAt": 4070000000},
                          "credits": {"hasCredits": False, "unlimited": False, "balance": "0"}}
                return {"status": "ok", "observedAt": usage_now(), "rateLimits": bucket,
                        "rateLimitsByLimitId": {"codex": bucket}}
            def make_manager(self, usage, host):
                def runner(args, stdin, cwd, timeout, cancel, parser, emit):
                    calls.append("synthetic-planner")
                    emit(parser.feed({"type": "item.completed", "item": {"type": "agent_message", "text": plan}}))
                    emit(parser.feed({"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}}))
                    return "completed"
                return ExecutionManager(usage, runner, lambda *args: None)
            def verify_terminal(self, attempt, receipt, material):
                return receipt["request_sha256"] == attempt.request_sha and receipt["process_absent"] is True
            def verify_output(self, attempt, receipt, result, material):
                return result["output_text"] == plan

        class FixturePolicy(Policy):
            # Synthetic evidence only. Real ledger, actual local SQLite and
            # journal exercise; this does not qualify production policy.
            def ledger_evidence(self, *args):
                return proof
            def verify_ledger(self, operation, scope, evidence):
                return evidence is proof
            def verified_observed(self, *args):
                return None
            def verify_settlement(self, attempt, links, actual, material, host):
                return actual["receipt_id"] == links["receipt_id"]
            def authorize_plan(self, payload, grant):
                return payload == grant["binding"]
            def authorize_stage(self, preview, grant):
                return False  # M1 ends before Worker; no second call

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Explicit historical strict/v2 regression: v3 deliberately refuses
            # non-generated writes. Production bootstrap stays generation-only;
            # the actual TF02/TF03 generated path is tested by test_tf01_peer.
            from tools.activation_a01_host import RuntimeHost
            from tools.execution_queue import ExecutionQueue
            from tools.usage_manager import UsageManager
            from tools.t020_scheduler import RuntimeLedger
            from tools.t019_development import RuntimeStore
            (root/"execution-queue").mkdir()
            queue = ExecutionQueue(root/"execution-queue"/"execution-queue.sqlite3")
            executor, policy = Executor(), FixturePolicy()
            usage = UsageManager(root/"usage.sqlite3", collector=executor.collector)
            ledger = RuntimeLedger(root/"t023-runtime-scheduler.sqlite3", policy.verify_ledger, create=True)
            workflow = TextWorkflow(RuntimeStore(root/"runtime-graph.sqlite3"), policy, executor,
                                    lambda scope, p: p is proof)
            host = RuntimeHost(root/"runtime-host", queue, ledger, executor.make_manager(usage,None), workflow)
            workflow.host = host
            host.initialize()
            try:
                def args():
                    return dict(request_id=uuid.uuid4().hex,
                                expected_revision=host.ledger.status()["revision"], evidence=proof)
                host.ledger.campaign("p", {"requests": 10, "tokens": 1000}, "b"*64, **args())
                stamp = lambda off: dt.datetime.fromtimestamp(time.time()+off, dt.timezone.utc).isoformat()
                host.ledger.ingest("codex", "a", {"status": "cached", "snapshot": {
                    "provider": "codex", "account": "a", "snapshot_id": 1, "observed_at": stamp(-1),
                    "buckets": [{"pool": "fixture", "window": "primary", "metric": "requests",
                                 "remaining": 10, "window_minutes": 5, "reset_at": stamp(300)}]}}, **args())
                host.set_enabled(True, 0)
                host.lifecycle("p", "start", 0)
                req = dict(provider="codex", account="a", model="fixture-planner",
                           prompt=TextWorkflow.planner_prompt("inventory", config()),
                           workspace=str(root), timeout=30)
                a = Attempt("p", "g", "planner", "plan", uuid.uuid4().hex, request_digest(req))
                scope = {k: getattr(a, k) for k in ("project_id", "graph_id", "task_id", "stage", "attempt_id")}
                spec = dict(scope, queue_job_id=uuid.uuid4().hex, request_sha256=a.request_sha,
                            campaign_approval_sha256="b"*64, provider="codex", account="a", model="fixture-planner",
                            subscription_only=True, caps={"requests": 1, "tokens": 100},
                            quota_costs={"requests": 1}, priority=0, not_before=0)
                m = dict(request=req, spec=spec, scope=scope, execution_id=uuid.uuid4().hex, plan_config=config())
                grant = host.request_planner(a, m, proof, time.time()+300)
                with patch("tools.execution_manager.resolve_codex", return_value="fixture.exe"):
                    for _ in STEPS:
                        self.assertTrue(host.tick())
                graph = host.workflow.project_graph("p")
                self.assertIsNotNone(graph)
                self.assertEqual(graph.ready(), [])
                self.assertEqual(calls, ["synthetic-planner"])
                self.assertEqual(host.result(a)["output_text"], plan)
                self.assertEqual(HostCommands(host).planner_status("p")["state"], "finished")
                self.assertFalse(host.authorize("plan", graph.approval_preview(), grant))
                self.assertFalse(host.tick())
                self.assertEqual(calls, ["synthetic-planner"])
                HostCommands(host).approve_plan("p", proof, time.time()+300, request_id="approve",
                                                expected_version=graph.status()["version"])
                self.assertEqual(graph.ready(), [("task", "implement")])
                self.assertEqual(calls, ["synthetic-planner"])
            finally:
                host.shutdown()
