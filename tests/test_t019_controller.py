"""Phase A authored only. All adapters in these tests are synthetic."""
import copy
import json
import unittest

from tools.t019_development import Agent, Task, Controller, Receipt, digest, parse_plan
from tools.t019_candidates import parse_edits

A, B, C, D, E = (x*64 for x in "abcde")
BASE = "f"*40
WR = Agent("codex", "fixture-w", "model-w")
RV = Agent("chatgpt", "fixture-r", "model-r")


class MemoryStore:
    def __init__(self):
        self.data = {}
    def load(self, i):
        return copy.deepcopy(self.data[i])
    def cas(self, i, expected_version, state):
        old = self.data.get(i)
        if (None if old is None else old["version"]) != expected_version:
            raise RuntimeError("CAS conflict")
        self.data[i] = copy.deepcopy(state)


class Fake:
    def __init__(self):
        self.calls = []
        self.contained = True
        self.failed = False
        self.bad = False
        self.break_execute = False
        self.deny_reservation = False
    def reserve(self, p, attempt):
        self.calls.append(("reserve", attempt))
        if self.deny_reservation:
            raise PermissionError("capacity unavailable")
        return A
    def release(self, reservation, attempt):
        self.calls.append(("release", attempt))
    def execute(self, p, attempt, reservation):
        self.calls.append((p["stage"], attempt))
        if self.break_execute:
            raise RuntimeError("unknown completion")
        if p["stage"] == "implement":
            return Receipt(True, C, proposal=B, usage_id="synthetic")
        return Receipt(True, C, candidate=D if self.bad else p["records"]["stage"]["candidate"],
                       worktree_ref=p["records"]["stage"]["worktree_ref"], usage_id="synthetic")
    def stage(self, p, attempt):
        self.calls.append(("stage", attempt))
        return Receipt(True, C, candidate=B, proposal=B, worktree_ref=digest(attempt))
    def test(self, p, attempt):
        self.calls.append(("test", attempt))
        return Receipt(not self.failed, E, candidate=B, worktree_ref=p["records"]["stage"]["worktree_ref"])
    def merge(self, p, attempt):
        self.calls.append(("merge", attempt))
        return Receipt(True, C, candidate=B, worktree_ref=p["records"]["stage"]["worktree_ref"])
    def cancel(self, attempt):
        self.calls.append(("cancel", attempt))
    def sandbox_ready(self, p):
        return self.contained


def task(i="one", deps=(), path="src/a.py"):
    return Task(i, deps, (path,), WR, RV, A)


def create(tasks=None, **kwargs):
    store, fake = MemoryStore(), Fake()
    g = Controller.create(store, fake, tasks or [task()], repo_ref=A,
                          branch="feature/fixture", base=BASE, profile="python", **kwargs)
    return g, store, fake


def run(g, stage, t="one"):
    g.run(t, stage, approved_digest=digest(g.preview(t, stage)))


def through_stage(g, t="one"):
    run(g, "implement", t)
    run(g, "stage", t)


class ControllerTests(unittest.TestCase):
    def test_fanout_fanin_and_exact_gate(self):
        g, _, f = create([task(), task("two", path="src/b.py"),
                          task("join", ("one", "two"), "src/c.py")])
        self.assertEqual(set(g.ready()), {("one", "implement"), ("two", "implement")})
        for t in ("one", "two"):
            through_stage(g, t)
            run(g, "review", t)
            run(g, "test", t)
        self.assertEqual(g.ready(), (("join", "implement"),))
        through_stage(g, "join")
        run(g, "review", "join")
        self.assertNotIn(("one", "merge"), g.ready())
        run(g, "test", "join")
        run(g, "merge")
        self.assertEqual(g.ready(), ())
        self.assertTrue(g.status()["merged"])
        self.assertEqual(sum(x[0] == "merge" for x in f.calls), 1)

    def test_repair_cap_and_old_candidate(self):
        g, _, f = create(repair_limit=1)
        through_stage(g)
        run(g, "review")
        f.failed = True
        run(g, "test")
        self.assertNotIn(("one", "merge"), g.ready())
        p = g.repair_preview("one")
        g.repair("one", approved_digest=digest(p))
        self.assertEqual(g.status()["history"][-1]["old"]["test"]["state"], "failed")
        with self.assertRaises(RuntimeError):
            g.repair("one", approved_digest=digest(p))
        through_stage(g)
        run(g, "review")
        run(g, "test")
        with self.assertRaises(RuntimeError):
            g.repair_preview("one")

    def test_stale_approval_and_cas(self):
        g, store, f = create()
        p = g.preview("one", "implement")
        with self.assertRaises(PermissionError):
            g.run("one", "implement", approved_digest=B)
        self.assertEqual(f.calls, [])
        run(g, "implement")
        with self.assertRaises(RuntimeError):
            g.run("one", "implement", approved_digest=digest(p))
        with self.assertRaises(RuntimeError):
            store.cas(g.id, 0, g.status())

    def test_sandbox_unavailable(self):
        g, _, f = create()
        through_stage(g)
        run(g, "review")
        f.contained = False
        with self.assertRaises(PermissionError):
            run(g, "test")
        self.assertNotIn("test", [x[0] for x in f.calls])
        self.assertNotIn(("one", "merge"), g.ready())

    def test_wrong_candidate_interrupted(self):
        g, _, f = create()
        through_stage(g)
        f.bad = True
        releases = sum(x[0]=="release" for x in f.calls)
        with self.assertRaises(PermissionError):
            run(g, "review")
        self.assertEqual(g.ready(), ())
        self.assertEqual(g.status()["records"]["one"]["review"]["state"], "interrupted")
        self.assertEqual(sum(x[0]=="release" for x in f.calls), releases)
        self.assertEqual(g.status()["records"]["one"]["review"]["reservation"], A)

    def test_missing_usage_receipt_retains_reservation(self):
        g, _, f = create()
        f.execute=lambda *args: Receipt(True,C,proposal=B,usage_id=None)
        with self.assertRaises(ValueError):run(g,"implement")
        self.assertNotIn("release",[x[0] for x in f.calls])
        self.assertEqual(g.status()["records"]["one"]["implement"]["state"],"interrupted")
        self.assertEqual(g.status()["records"]["one"]["implement"]["reservation"],A)

    def test_ambiguous_completion_and_reopen(self):
        g, store, f = create()
        f.break_execute = True
        with self.assertRaises(RuntimeError):
            run(g, "implement")
        reopened = Controller(store, f, g.id)
        reopened.recover()
        self.assertEqual(reopened.ready(), ())
        self.assertEqual(reopened.status()["attempts"], 1)
        self.assertEqual(reopened.status()["records"]["one"]["implement"]["reservation"], A)
        self.assertNotIn("release", [x[0] for x in f.calls])

    def test_restart_running_and_cancel(self):
        g, store, f = create()
        s = g.status()
        s["records"]["one"]["implement"].update(state="running", attempt="old")
        s["version"] += 1
        store.cas(g.id, 0, s)
        g.recover()
        self.assertEqual(g.status()["records"]["one"]["implement"]["state"], "interrupted")
        self.assertEqual(g.ready(), ())
        self.assertEqual(f.calls, [])
        g.cancel(approved_digest=digest(g.status()))
        self.assertTrue(g.status()["closed"])
        self.assertEqual(g.ready(), ())

    def test_reservation_denied_and_cap(self):
        g, _, f = create()
        f.deny_reservation = True
        with self.assertRaises(PermissionError):
            run(g, "implement")
        self.assertEqual([x[0] for x in f.calls], ["reserve"])
        g, _, _ = create(attempt_limit=1)
        run(g, "implement")
        self.assertEqual(g.ready(), ())

    def test_graph_invalid(self):
        for tasks in ([task("one", ("two",)), task("two", ("one",), "b.py")],
                      [task(), task("two", path="SRC/A.PY")],
                      [Task("one", (), ("a.py",), WR, WR, A)],
                      [task("one", path="a/../b.py")]):
            with self.assertRaises(ValueError):
                create(tasks)

    def test_untrusted_plan_and_edits(self):
        plan = [{"id":"one","depends":[],"paths":["a.py"],"writer":"w","reviewer":"r"}]
        params = dict(agents={"w":WR,"r":RV}, requests={"one":A}, allowed_paths=["a.py"])
        self.assertEqual(parse_plan(json.dumps(plan), **params)[0].writer, WR)
        plan[0]["paths"] = ["b.py"]
        with self.assertRaises(PermissionError):
            parse_plan(json.dumps(plan), **params)
        with self.assertRaises(ValueError):
            parse_edits('[{"path":"a.py","old":"x","new":"y","command":"run"}]')
        with self.assertRaises(ValueError):
            parse_edits('[{"path":"a.py","path":"b.py","old":"x","new":"y"}]')
        self.assertEqual(parse_edits('[{"path":"a.py","old":"x","new":"y"}]')[0]["new"], "y")
