import unittest
from tools.ai_scheduler import Scheduler,Slot,Quota,Work
from tools.tool_broker import sha

class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.t=1000
        self.a=Slot("a","codex","one","model","shared","requests",parallel_safe=True)
        self.b=Slot("b","antigravity","two","model","shared","requests",parallel_safe=True)
        self.paid=Slot("paid","api","three","model","paid","requests",subscription_only=False,parallel_safe=True)
        self.s=Scheduler([self.a,self.b,self.paid],max_parallel=2,ttl=60,clock=lambda:self.t)
        self.s.update(Quota("shared","requests",5,999,True))
        self.s.update(Quota("paid","requests",100,999,True))
    def work(self,i="job",priority=0,cost=3,slots=("a","b","paid")):
        return Work(i,priority,"requests",cost,slots,5)
    def reserve(self,w):
        return self.s.reserve(w,expected_sha256=sha(self.s.choose([w])),approved=True)
    def test_priority_and_shared_capacity(self):
        low=self.work("low",0);high=self.work("high",5)
        self.assertEqual(self.s.choose([low,high])["job"],"high")
        token,r=self.reserve(high);self.assertEqual(r["slot"],"a")
        self.assertIsNone(self.s.choose([low])) # only 2 left, no paid fallback
        small=self.work("small",cost=2)
        other,_=self.reserve(small)
        self.assertIsNone(self.s.choose([self.work("third",cost=1)]))
        self.s.release(token);self.s.release(other)
        self.assertIsNone(self.s.choose([low]))
        self.t+=1;self.s.update(Quota("shared","requests",4,self.t,True))
        self.assertIsNotNone(self.s.choose([low]))
    def test_unknown_stale_and_no_approval(self):
        w=self.work();plan=self.s.choose([w])
        with self.assertRaises(PermissionError):self.s.reserve(w,expected_sha256=sha(plan))
        self.t+=61;self.assertIsNone(self.s.choose([w]))
        self.s.update(Quota("shared","requests",None,self.t,True))
        self.assertIsNone(self.s.choose([w]))
        self.t+=1;self.s.update(Quota("shared","requests",5,self.t,False))
        self.assertIsNone(self.s.choose([w]))
    def test_changed_capacity(self):
        w=self.work();plan=self.s.choose([w])
        self.t+=1;self.s.update(Quota("shared","requests",4,self.t,True))
        with self.assertRaises(PermissionError):self.s.reserve(w,expected_sha256=sha(plan),approved=True)
    def test_runtime_single_active_and_unit(self):
        a=Slot("a","codex","one","model","p","tokens")
        b=Slot("b","codex","two","model","p","tokens",parallel_safe=True)
        s=Scheduler([a,b],max_parallel=2,clock=lambda:1000)
        s.update(Quota("p","tokens",100,999,True))
        w=Work("first",0,"tokens",5,("a",),10);s.reserve(w,expected_sha256=sha(s.choose([w])),approved=True)
        self.assertIsNone(s.choose([Work("second",0,"tokens",5,("b",),10)]))
        self.assertIsNone(s.choose([Work("third",0,"requests",1,("b",),2)]))
