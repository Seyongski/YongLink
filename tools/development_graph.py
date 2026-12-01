"""T019 bounded development DAG and approval state machine.
No model output is executed; worktree/build/merge effects are separate trusted adapters.
"""
from dataclasses import dataclass
import uuid
from .tool_broker import name, sha
from .execution_queue import digest

KINDS=("implement","repair","review","test","merge")

@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    depends: tuple=()

class DevelopmentGraph:
    def __init__(self,nodes,*,repair_limit=2):
        nodes=tuple(nodes)
        if not 1<=len(nodes)<=32 or type(repair_limit) is not int or not 0<=repair_limit<=3:
            raise ValueError("graph size or repair limit")
        if any(type(n) is not Node or n.kind not in KINDS or type(n.depends) is not tuple for n in nodes):
            raise ValueError("node shape")
        self.nodes={name(n.id):n for n in nodes}
        if len(self.nodes)!=len(nodes):raise ValueError("duplicate node")
        for n in nodes:
            if len(set(n.depends))!=len(n.depends) or any(d not in self.nodes or d==n.id for d in n.depends):
                raise ValueError("dependency")
            if n.kind=="merge" and not {"review","test"}<={self.nodes[d].kind for d in n.depends}:
                raise ValueError("merge requires direct review and test")
            if n.kind in ("review","test","repair") and not n.depends:
                raise ValueError("candidate dependency required")
        todo=set(self.nodes);seen=set()
        while todo:
            batch={i for i in todo if set(self.nodes[i].depends)<=seen}
            if not batch:raise ValueError("cycle")
            todo-=batch;seen|=batch
        if any(self.nodes[d].kind=="merge" for n in nodes for d in n.depends):
            raise ValueError("merge must be terminal")
        self.repair_limit=repair_limit
        self._repair_count=0
        self._records={i:{"state":"pending","candidate":None,"evidence":None,"token":None} for i in self.nodes}
        self.history=[]
    def ready(self):
        return tuple(i for i,n in self.nodes.items() if self._records[i]["state"]=="pending" and all(self._records[d]["state"]=="passed" for d in n.depends))
    def state(self,i):
        return {k:v for k,v in self._records[i].items() if k!="token"}
    def preview(self,i,request_sha256):
        digest(request_sha256)
        if i not in self.ready():raise RuntimeError("node not ready")
        n=self.nodes[i]
        deps=[{"id":d,**self.state(d)} for d in n.depends]
        if n.kind=="merge":
            candidates={x["candidate"] for x in deps}
            if len(candidates)!=1 or None in candidates:raise PermissionError("review/test candidate mismatch")
        return {"id":i,"kind":n.kind,"deps":deps,"request_sha256":request_sha256}
    def begin(self,i,request_sha256,*,expected_sha256,approved=False):
        if approved is not True:raise PermissionError("explicit node approval required")
        preview=self.preview(i,request_sha256)
        if sha(preview)!=expected_sha256:raise PermissionError("node preview changed")
        token=uuid.uuid4().hex
        self._records[i].update(state="running",token=token)
        self.history.append((i,"running",expected_sha256))
        return token
    def finish(self,i,token,*,passed,candidate_sha256,evidence_sha256):
        if type(passed) is not bool:raise ValueError("result state")
        digest(candidate_sha256);digest(evidence_sha256)
        r=self._records[i]
        if r["state"]!="running" or r["token"]!=token:raise PermissionError("stale task receipt")
        n=self.nodes[i]
        if n.kind in ("review","test","merge"):
            candidates={self._records[d]["candidate"] for d in n.depends}
            if candidates!={candidate_sha256}:raise PermissionError("receipt candidate mismatch")
        r.update(state="passed" if passed else "failed",candidate=candidate_sha256,evidence=evidence_sha256,token=None)
        self.history.append((i,r["state"],evidence_sha256))
    def repair_proposal(self,failed_test):
        """Generate a bounded new candidate graph, never execute or merge it."""
        n=self.nodes[failed_test];r=self._records[failed_test]
        if n.kind not in ("review","test") or r["state"]!="failed" or self._repair_count>=self.repair_limit:
            raise RuntimeError("repair not available")
        self._repair_count+=1
        # A new revision starts with a fresh repair task and must be reviewed/tested
        # again. The old graph and receipts remain unchanged.
        p=f"repair{self._repair_count}"
        return {"failed_node":failed_test,"previous_candidate":r["candidate"],"failure_evidence":r["evidence"],
                "nodes":(Node(p,"implement"),Node(p+"-review","review",(p,)),
                         Node(p+"-test","test",(p,)),Node(p+"-merge","merge",(p+"-review",p+"-test"))),
                "remaining_repairs":self.repair_limit-self._repair_count}
