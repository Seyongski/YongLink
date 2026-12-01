"""T020 conservative local capacity reservation planner; does not dispatch AI.
Official absolute units only; percent/unknown/estimated capacities are not converted.
"""
from dataclasses import dataclass
import threading
import time
import uuid
from .tool_broker import name,sha

UNITS=("requests","tokens","credits")
@dataclass(frozen=True)
class Slot:
    id:str
    provider:str
    account:str
    model:str
    pool:str
    unit:str
    eligible:bool=True
    subscription_only:bool=True
    parallel_safe:bool=False

@dataclass(frozen=True)
class Quota:
    pool:str
    unit:str
    remaining:int|None
    observed_at:float
    official:bool

@dataclass(frozen=True)
class Work:
    id:str
    priority:int
    unit:str
    cost:int
    allowed_slots:tuple
    budget:int

class Scheduler:
    def __init__(self,slots,*,max_parallel=1,ttl=60,clock=time.time):
        slots=tuple(slots)
        if not 1<=len(slots)<=64 or type(max_parallel) is not int or not 1<=max_parallel<=8 or type(ttl) is not int or not 1<=ttl<=300:
            raise ValueError("scheduler limits")
        for s in slots:
            if type(s) is not Slot or s.unit not in UNITS:raise ValueError("slot")
            for x in (s.id,s.provider,s.account,s.model,s.pool):name(x)
            if any(type(v) is not bool for v in (s.eligible,s.subscription_only,s.parallel_safe)):raise ValueError("slot flags")
        self.slots={s.id:s for s in slots}
        if len(self.slots)!=len(slots):raise ValueError("duplicate slot")
        pools={}
        for s in slots:
            if s.pool in pools and pools[s.pool]!=s.unit:raise ValueError("shared pool unit mismatch")
            pools[s.pool]=s.unit
        self.pools=pools
        self.max_parallel=max_parallel;self.ttl=ttl;self.clock=clock
        self._quota={};self._active={};self._invalid_after={};self._lock=threading.RLock()
    def update(self,q):
        if type(q) is not Quota or self.pools.get(q.pool)!=q.unit or type(q.official) is not bool:
            raise ValueError("quota identity")
        if q.remaining is not None and (type(q.remaining) is not int or q.remaining<0):raise ValueError("remaining")
        if type(q.observed_at) not in (int,float) or not 0<q.observed_at<=self.clock():
            raise ValueError("observation time")
        with self._lock:
            old=self._quota.get(q.pool)
            if (old and q.observed_at<=old.observed_at) or q.observed_at<=self._invalid_after.get(q.pool,0):
                raise ValueError("stale observation")
            self._quota[q.pool]=q
    def _work(self,w):
        if type(w) is not Work or w.unit not in UNITS or type(w.priority) is not int or not -10<=w.priority<=10:
            raise ValueError("work")
        name(w.id)
        if type(w.cost) is not int or type(w.budget) is not int or not 0<w.cost<=w.budget:
            raise ValueError("budget")
        if type(w.allowed_slots) is not tuple or not w.allowed_slots or len(set(w.allowed_slots))!=len(w.allowed_slots) or any(s not in self.slots for s in w.allowed_slots):
            raise ValueError("allowed slots")
    def _options(self,w):
        self._work(w)
        if len(self._active)>=self.max_parallel or any(r["job"]==w.id for r in self._active.values()):
            return []
        out=[]
        for sid in w.allowed_slots:
            s=self.slots[sid];q=self._quota.get(s.pool)
            if not s.eligible or not s.subscription_only or s.unit!=w.unit or not q or not q.official or q.remaining is None:
                continue
            if not 0<=self.clock()-q.observed_at<=self.ttl or q.observed_at<=self._invalid_after.get(s.pool,0):
                continue
            # Keep the current CLI single-active constraint. Parallel-safe flags
            # are supplied only by a trusted runtime capability registry.
            if self._active and (not s.parallel_safe or any(not self.slots[r["slot"]].parallel_safe for r in self._active.values())):
                continue
            if any(r["slot"]==sid or (self.slots[r["slot"]].provider,self.slots[r["slot"]].account)==(s.provider,s.account) for r in self._active.values()):
                continue
            free=q.remaining-sum(r["cost"] for r in self._active.values() if r["pool"]==s.pool)
            if free<w.cost:continue
            out.append((free,sid,q))
        return sorted(out,key=lambda v:(-v[0],v[1]))
    def choose(self,work):
        work=tuple(work)
        for w in work:self._work(w)
        if len({w.id for w in work})!=len(work):raise ValueError("duplicate work")
        with self._lock:
            for w in sorted(work,key=lambda w:-w.priority):
                opts=self._options(w)
                if opts:
                    free,sid,q=opts[0]
                    return {"job":w.id,"slot":sid,"pool":q.pool,"unit":w.unit,"cost":w.cost,"budget":w.budget,
                            "priority":w.priority,"provider":self.slots[sid].provider,"account":self.slots[sid].account,"model":self.slots[sid].model,"observed_at":q.observed_at,"remaining":q.remaining,"available":free}
            return None
    def reserve(self,w,*,expected_sha256,approved=False):
        if approved is not True:raise PermissionError("reservation approval")
        with self._lock:
            plan=self.choose([w])
            if plan is None or sha(plan)!=expected_sha256:raise PermissionError("capacity or approval changed")
            token=uuid.uuid4().hex;self._active[token]=plan
            return token,dict(plan)
    def release(self,token):
        with self._lock:
            r=self._active.pop(token,None)
            if r is None:raise KeyError("unknown reservation")
            # Completion/cancellation can consume unknown capacity. Require
            # fresh official snapshot instead of automatically refunding it.
            self._invalid_after[r["pool"]]=self.clock()
            return dict(r)
