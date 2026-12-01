import unittest
from tools.development_graph import Node,DevelopmentGraph
from tools.tool_broker import sha

A="a"*64;B="b"*64;C="c"*64;D="d"*64
def graph():
    return DevelopmentGraph([Node("code","implement"),Node("review","review",("code",)),Node("test","test",("code",)),Node("merge","merge",("review","test"))])
def begin(g,i):
    return g.begin(i,A,expected_sha256=sha(g.preview(i,A)),approved=True)
class GraphTests(unittest.TestCase):
    def test_dependency_and_exact_merge(self):
        g=graph();self.assertEqual(g.ready(),("code",))
        g.finish("code",begin(g,"code"),passed=True,candidate_sha256=B,evidence_sha256=C)
        self.assertEqual(set(g.ready()),{"review","test"})
        for i in ("review","test"):g.finish(i,begin(g,i),passed=True,candidate_sha256=B,evidence_sha256=C)
        self.assertEqual(g.ready(),("merge",))
        with self.assertRaises(PermissionError):g.begin("merge",A,expected_sha256=sha(g.preview("merge",A)))
        t=begin(g,"merge")
        with self.assertRaises(PermissionError):g.finish("merge",t,passed=True,candidate_sha256=D,evidence_sha256=C)
        g.finish("merge",t,passed=True,candidate_sha256=B,evidence_sha256=C)
        self.assertEqual(g.ready(),())
    def test_failure_blocks_and_bounded_repair(self):
        g=graph();g.finish("code",begin(g,"code"),passed=True,candidate_sha256=B,evidence_sha256=C)
        g.finish("test",begin(g,"test"),passed=False,candidate_sha256=B,evidence_sha256=D)
        self.assertNotIn("merge",g.ready())
        p=g.repair_proposal("test");self.assertEqual(p["previous_candidate"],B)
        fresh=DevelopmentGraph(p["nodes"],repair_limit=p["remaining_repairs"])
        self.assertEqual(fresh.ready(),("repair1",))
        g.repair_proposal("test")
        with self.assertRaises(RuntimeError):g.repair_proposal("test")
    def test_invalid_graphs(self):
        for nodes in [[Node("a","implement",("b",)),Node("b","implement",("a",))],
                      [Node("a","implement"),Node("merge","merge",("a",))],
                      [Node("a","test",("missing",))],[Node("a","implement"),Node("a","implement")]]:
            with self.assertRaises(ValueError):DevelopmentGraph(nodes)
    def test_stale_and_changed_approval(self):
        g=graph()
        with self.assertRaises(PermissionError):g.begin("code",A,expected_sha256=B,approved=True)
        t=begin(g,"code")
        with self.assertRaises(PermissionError):g.finish("code","wrong",passed=True,candidate_sha256=B,evidence_sha256=C)
        g.finish("code",t,passed=True,candidate_sha256=B,evidence_sha256=C)
        with self.assertRaises(PermissionError):g.finish("code",t,passed=True,candidate_sha256=B,evidence_sha256=C)
