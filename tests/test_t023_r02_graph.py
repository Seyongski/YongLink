"""Phase B only. No provider calls; trusted fixture verifier, actual DPAPI/Git."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import sqlite3
import threading
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

from tools.t019_development import Agent, RuntimeGraph, RuntimeStore, digest, parse_plan
from tools import t019_candidates as candidates
from tools.worktree_review import git


class Trust:
    def authorize(self, action, payload, approval_ref):
        return approval_ref == digest([action, payload]) or (
            action == "dispatch" and approval_ref == self.plan)

    def verify_receipt(self, intent, receipt):
        return receipt.get("evidence") == "e" * 64

    plan = None


@unittest.skipUnless(os.name == "nt", "current-user DPAPI")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "graph.db"
        self.store = RuntimeStore(self.path)
        self.trust = Trust()
        self.seq = 0
        self.plan = [{"id": i, "depends": deps, "paths": [i + ".py"],
                      "writer": "w", "reviewer": "v"}
                     for i, deps in [("a", []), ("b", []), ("c", ["a", "b"])]]

    def create(self, plan=None):
        plan = self.plan if plan is None else plan
        text = json.dumps(plan)
        intent = dict(project_id="p", graph_id="g", task_id="planner", stage="planner",
                      attempt_id="p-attempt", request_digest="d"*64, base_sha="a"*40)
        receipt = dict(intent, passed=True, evidence="e"*64, usage_id="p-usage",
                       queue_job_id="p-job", execution_id="p-exec", reservation_id="p-res",
                       receipt_id="p-receipt", output_sha256=hashlib.sha256(text.encode()).hexdigest())
        return RuntimeGraph.create(self.store, self.trust, project_id="p", graph_id="g",
            planner_text=text, agents={"w": Agent("provider1","slot1","model1"),
                                      "v": Agent("provider2","slot2","model2")},
            requests={i: "d"*64 for i in ("a","b","c")}, allowed_paths=["a.py","b.py","c.py"],
            repo_ref="f"*64, branch="feature/r02", base="a"*40, profile="python",
            budget_ref="b"*64, planner_receipt=receipt, planner_intent=intent,
            worker_aliases=["w"], validator_aliases=["v"], repair_limit=1)

    def op(self, g):
        self.seq += 1
        return dict(request_id="r"+str(self.seq), expected_version=g.status()["version"])

    def approve(self, g):
        self.trust.plan = digest(["plan", g.approval_preview()])
        g.approve(approval_ref=self.trust.plan, **self.op(g))

    def receipt(self, p, passed=True):
        r = {k:p[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","request_digest","base_sha")}
        r.update(passed=passed, evidence="e"*64, receipt_id="receipt-"+p["attempt_id"])
        if p["stage"] in ("implement","review"):
            r.update({k:k+"-"+p["attempt_id"] for k in ("queue_job_id","execution_id","usage_id","reservation_id")})
        if p["stage"] == "implement" and passed:
            r["proposal"] = digest(p["attempt_id"])
        if p["stage"] in ("stage","integrate") and passed:
            r.update(candidate_id=p["attempt_id"], diff_sha=digest(p["attempt_id"]))
            if p["stage"] == "stage":
                r["proposal"] = p["records"]["implement"]["proposal"]
        if p["stage"] in ("review","test","integration_review","integration_test","merge"):
            previous = p["records"]["integrate" if p["task_id"] == "__integration__" else "stage"]
            r.update(candidate_id=previous["candidate_id"], diff_sha=previous["diff_sha"])
        return r

    def run_stage(self, g, task, stage, passed=True):
        p = g.begin(task, stage, **self.op(g))
        g.complete(self.receipt(p, passed), **self.op(g))

    def test_fan_in_restart_repair_merge_denial(self):
        g = self.create()
        self.assertEqual(g.ready(), [])
        self.approve(g)
        self.assertEqual(set(g.ready()), {("a","implement"),("b","implement")})
        op = self.op(g)
        p = g.begin("a","implement", **op)
        self.assertEqual(g.begin("a","implement", **op), p)
        with self.assertRaises(PermissionError):
            g.begin("b","implement", **op)
        g = RuntimeGraph(RuntimeStore(self.path), self.trust, "g")
        self.assertEqual(g.pending_intent(), p)
        g.mark_uncertain(p["attempt_id"], **self.op(g))
        self.assertEqual(g.ready(), [])
        bad = self.receipt(p)
        bad["attempt_id"] = "wrong"
        with self.assertRaises(PermissionError):
            g.complete(bad, **self.op(g))
        g.complete(self.receipt(p), **self.op(g))
        self.run_stage(g,"a","stage")
        self.run_stage(g,"a","review",False)
        self.assertEqual(g.ready(), [("b","implement")])
        s = g.status()
        preview = dict(graph_id="g", task_id="a", version=s["version"], plan_digest=s["plan_digest"],
                       old=s["rows"]["a"], repair=1)
        g.repair("a", approval_ref=digest(["repair",preview]), **self.op(g))
        for task in ("a","b","c"):
            for stage in ("implement","stage","review","test"):
                self.run_stage(g,task,stage)
        for stage in ("integrate","integration_review","integration_test"):
            self.run_stage(g,"__integration__",stage)
        self.assertEqual(g.ready(), [("__integration__","merge")])
        with self.assertRaises(PermissionError):
            g.begin("__integration__","merge", approval_ref="0"*64, **self.op(g))
        self.assertNotIn(b"model1", self.path.read_bytes())

    def test_invalid_plan_and_stale_approval(self):
        self.plan[0]["depends"] = ["c"]
        with self.assertRaises(ValueError):
            self.create()
        self.plan[0]["depends"] = []
        self.plan[0]["writer"] = "v"
        with self.assertRaises((ValueError, PermissionError)):
            self.create()
        self.plan[0]["writer"] = "w"
        g = self.create()
        with self.assertRaises(PermissionError):
            g.approve(approval_ref="0"*64, **self.op(g))
        self.approve(g)
        with self.assertRaises(PermissionError):
            g.begin("a","implement",request_id="stale",expected_version=0)


    def test_concurrent_cas_replay_and_rollback(self):
        g = self.create()
        self.approve(g)
        # Creation replay must preserve already approved state and revision.
        self.assertEqual(self.create().status(), g.status())
        version = g.status()["version"]
        original = self.trust.authorize
        barrier = threading.Barrier(2)
        def synchronized(action, payload, ref):
            if action == "dispatch":
                barrier.wait(timeout=10)
            return original(action, payload, ref)
        self.trust.authorize = synchronized
        def begin(request_id, task):
            return g.begin(task, "implement", request_id=request_id, expected_version=version)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                a = pool.submit(begin, "same", "a")
                b = pool.submit(begin, "same", "a")
                self.assertEqual(a.result(timeout=15), b.result(timeout=15))
        finally:
            self.trust.authorize = original
        self.assertEqual(g.status()["version"], version+1)
        self.assertEqual(g.status()["attempts"], 2)
        p = g.pending_intent()
        old = g.status()
        # SQLite transaction abort must leave exact prior durable graph.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER deny_write BEFORE UPDATE ON runtime_graph_v2 "
                       "BEGIN SELECT RAISE(ABORT,'fixture rollback'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            g.complete(self.receipt(p), **self.op(g))
        self.assertEqual(RuntimeGraph(RuntimeStore(self.path), self.trust, "g").status(), old)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER deny_write")
        g.complete(self.receipt(p), **self.op(g))
        self.assertEqual(g.status()["rows"]["a"]["implement"]["state"], "passed")
        # Distinct concurrent operations with the same revision admit one winner.
        version = g.status()["version"]
        barrier = threading.Barrier(2)
        self.trust.authorize = synchronized
        def compete(task, stage):
            try:
                return g.begin(task, stage, request_id="race-"+task, expected_version=version)
            except PermissionError:
                return None
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                a = pool.submit(compete, "a", "stage")
                b = pool.submit(compete, "b", "implement")
                self.assertEqual(sum(x.result(timeout=15) is not None for x in (a,b)), 1)
        finally:
            self.trust.authorize = original
        self.assertEqual(g.status()["version"], version+1)

    def test_receipt_reuse_no_dispatch_and_repair_cap(self):
        g = self.create()
        self.approve(g)
        p = g.begin("a","implement", **self.op(g))
        bad = self.receipt(p)
        bad["usage_id"] = "p-usage"
        with self.assertRaises(PermissionError):
            g.complete(bad, **self.op(g))
        bad = self.receipt(p)
        bad["evidence"] = "0"*64
        with self.assertRaises(PermissionError):
            g.complete(bad, **self.op(g))
        r = self.receipt(p, False)
        r.update(kind="not_dispatched", usage_id=None, execution_id=None, reservation_id=None)
        with self.assertRaises(PermissionError):
            g.complete(dict(r, passed=True), **self.op(g))
        g.complete(r, **self.op(g))
        self.assertEqual(g.ready(), [("b","implement")])
        ref = digest(["repair",g.repair_preview("a")])
        g.repair("a", approval_ref=ref, **self.op(g))
        p2 = g.begin("a","implement", **self.op(g))
        self.assertNotEqual(p2["attempt_id"], p["attempt_id"])
        self.assertEqual(p2["predecessor"]["attempt_id"],p["attempt_id"])
        self.assertEqual(p2["repair_context"]["approval_ref"],ref)
        g.complete(self.receipt(p2,False), **self.op(g))
        with self.assertRaises(PermissionError):
            g.repair("a",approval_ref=digest(["repair",g.repair_preview("a")]),**self.op(g))
        self.assertEqual(g.ready(), [("b","implement")])

    def test_planner_bounds_and_candidate_evidence(self):
        opts = dict(agents={"w":Agent("provider1","slot1","model1"),
                            "v":Agent("provider2","slot2","model2")},
                    requests={i:"d"*64 for i in ("a","b","c")},
                    allowed_paths=["a.py","b.py","c.py"])
        for raw in ("{", " "*16001, "[]", '[{"id":"a","id":"b"}]', json.dumps(self.plan*3)):
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                parse_plan(raw, **opts)
        self.plan[1]["paths"] = ["a.py"]
        with self.assertRaises(ValueError):
            self.create()
        self.plan[1]["paths"] = ["b.py"]
        self.plan[0]["writer"] = "unknown"
        with self.assertRaises(PermissionError):
            self.create()
        self.plan[0]["writer"] = "w"
        g = self.create()
        self.approve(g)
        self.run_stage(g,"a","implement")
        self.run_stage(g,"a","stage")
        p = g.begin("a","review", **self.op(g))
        bad = self.receipt(p)
        bad["diff_sha"] = "0"*64
        with self.assertRaises(PermissionError):
            g.complete(bad, **self.op(g))
        g.complete(self.receipt(p), **self.op(g))
        self.assertNotIn(("c","implement"),g.ready())
        self.run_stage(g,"a","test",False)
        self.assertEqual(g.ready(), [("b","implement")])


class AggregateGitTests(unittest.TestCase):
    def test_disjoint_candidates_and_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)/"repo"
            repo.mkdir()
            git(repo,"init","-b","feature/r02")
            git(repo,"config","user.name","fixture")
            git(repo,"config","user.email","fixture@example.invalid")
            for path in ("a.py","b.py"):
                (repo/path).write_bytes(b"value = 1\n")
            git(repo,"add","a.py","b.py")
            git(repo,"commit","-m","fixture")
            base = git(repo,"rev-parse","HEAD").decode().strip()
            children, owned = [], []
            try:
                for path in ("a.py","b.py"):
                    prop = candidates.propose(repo,"feature/r02",base,[path],
                        [{"path":path,"old":"value = 1","new":"value = 2"}])
                    staged = candidates.stage(repo,"feature/r02",base,[path],prop["patch"],
                        expected_patch=prop["sha256"],candidate_root=folder)
                    owned.append(staged["candidate"])
                    children.append((staged["candidate"],staged["sha256"],[path]))
                with self.assertRaises(PermissionError):
                    candidates.integrate_candidates(repo,"feature/r02",base,["a.py","b.py"],
                        [children[0],children[0]],candidate_root=folder)
                combined = candidates.integrate_candidates(repo,"feature/r02",base,["a.py","b.py"],
                    children,candidate_root=folder)
                owned.append(combined["candidate"])
                self.assertEqual(set(combined["files"]),{"a.py","b.py"})
                self.assertFalse(git(repo,"status","--porcelain"))
                self.assertEqual(git(repo,"rev-parse","HEAD").decode().strip(),base)
                with self.assertRaises(PermissionError):
                    candidates.merge_approved(repo,"feature/r02",base,["a.py","b.py"],
                        combined["candidate"],combined["sha256"],report="unused",expected_report="a"*64,
                        profile="python",aggregate=True)
                report = Path(folder)/"synthetic-report.json"
                report.write_text(json.dumps(dict(base=base,sha256=combined["sha256"],
                    profile="python",passed=True,steps=[{"index":0,"exit":0},{"index":1,"exit":0}])))
                report_sha = hashlib.sha256(report.read_bytes()).hexdigest()
                # Wrong evidence and changed branch are denied before any merge.
                with self.assertRaises(PermissionError):
                    candidates.merge_approved(repo,"feature/r02",base,["a.py","b.py"],
                        combined["candidate"],combined["sha256"],report=report,expected_report="0"*64,
                        profile="python",aggregate=True,human_reviewed=True,containment_verified=True)
                git(repo,"branch","feature/other")
                git(repo,"checkout","feature/other")
                with self.assertRaises(PermissionError):
                    candidates.merge_approved(repo,"feature/r02",base,["a.py","b.py"],
                        combined["candidate"],combined["sha256"],report=report,expected_report=report_sha,
                        profile="python",aggregate=True,human_reviewed=True,containment_verified=True)
                git(repo,"checkout","feature/r02")
                # Fixture-only approval/report exercise in this disposable repo.
                merged = candidates.merge_approved(repo,"feature/r02",base,["a.py","b.py"],
                    combined["candidate"],combined["sha256"],report=report,expected_report=report_sha,
                    profile="python",aggregate=True,human_reviewed=True,containment_verified=True)
                self.assertEqual(merged["status"],"merged")
                self.assertFalse(merged["pushed"])
                for name in ("a.py","b.py"):
                    self.assertEqual((repo/name).read_text(),"value = 2\n")
            finally:
                for path in reversed(owned):
                    git(repo,"worktree","remove","--force",path)
