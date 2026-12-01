"""Fixed DAG planning diagnostic; no execution adapters, accounts or real paths."""
import copy
from .t019_development import Agent, Task, Controller, digest

class _Memory:
    def __init__(self):self.data={}
    def load(self,id):return copy.deepcopy(self.data[id])
    def cas(self,id,expected_version,state):
        old=self.data.get(id)
        if (None if old is None else old["version"])!=expected_version:raise RuntimeError("stale graph")
        self.data[id]=copy.deepcopy(state)

class _NoEffects:
    def __getattr__(self,key):raise PermissionError("fixture has no effect adapters")

def preview():
    writer=Agent("codex","fixture-w","model-w")
    reviewer=Agent("antigravity-cli","fixture-r","model-r")
    tasks=[Task("prepare",(),("src/a.py",),writer,reviewer,digest("fixture prepare")),
           Task("join",("prepare",),("src/b.py",),writer,reviewer,digest("fixture join"))]
    g=Controller.create(_Memory(),_NoEffects(),tasks,repo_ref=digest("fixture repo"),branch="feature/fixture",base="f"*40,profile="python")
    if g.ready()!=(("prepare","implement"),):raise RuntimeError("unexpected dependency state")
    return {"mode":"synthetic_local","state":g.status(),"ready":[list(x) for x in g.ready()],"execution_enabled":False}
