using System;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using static YongLink.T022GraphModel;
using static YongLink.T022GitPolicy;

namespace YongLink;

internal sealed partial class MainWindow
{
    // LEAD: invoke from the existing STA WPF self-test entry, not production.
    internal static void T022GraphGitPolicySelfTest()
    {
        void Check(bool ok,string name){var evidence=Environment.GetEnvironmentVariable("T022_U02_EVIDENCE");if(evidence!=null)System.IO.File.AppendAllText(System.IO.Path.Combine(evidence,"policy-assertions.txt"),(ok?"PASS ":"FAIL ")+name+Environment.NewLine);if(!ok)throw new InvalidOperationException("T022 U02: "+name);}
        object N(string id,params string[] deps)=>new{id,depends_on=deps};
        var rows=Rows(Request(new{tasks=new[]{N("P"),N("W1","P"),N("W2","P"),N("V1","W1"),N("V2","W2"),N("I","V1","V2"),N("T","I"),N("M","T")}}),"tasks");
        var graph=Analyze(rows);
        Check(graph.Errors.Length==0&&graph.Levels["P"]==0&&graph.Levels["W1"]==graph.Levels["W2"]&&graph.Levels["M"]==5,"fanout/fanin");
        Check(Analyze(Rows(Request(new{tasks=new[]{N("a","b"),N("b","a")}}),"tasks")).Errors.Length>0,"cycle");
        Check(Analyze(Rows(Request(new{tasks=new[]{N("a","missing")}}),"tasks")).Errors.Length>0,"missing dependency");
        Check(Analyze(Rows(Request(new{tasks=new[]{N("a"),N("a")}}),"tasks")).Errors.Length>0,"duplicate node");
        Check(Analyze(Rows(Request(new{tasks=new[]{N("a"),N("b","a","a")}}),"tasks")).Errors.Length>0,"duplicate edge");
        var big=Analyze(Rows(Request(new{tasks=Enumerable.Range(0,1000).Select(i=>i==0?N("0"):N(i.ToString(),(i-1).ToString())).ToArray()}),"tasks"));
        Check(big.Errors.Length==0&&big.Levels["999"]==999,"large DAG nonrecursive");
        var candidate=new JsonObject{
            ["candidate_id"]="c",["task_id"]="w",["base_sha"]=new string('a',40),["diff_sha"]=new string('b',64),
            ["receipt_id"]="receipt",["validation_environment"]="verified fixture",
            ["review_state"]="passed",["test_state"]="passed",["base_current"]=true,["evidence_current"]=true,
            ["integration_verified"]=true,["diff"]="+ change",["diff_truncated"]=false,
            ["allowed_actions"]=new JsonArray("candidate.review","candidate.test","candidate.repair","candidate.merge_preview","candidate.merge_approve")
        };
        var caps=Request(new System.Collections.Generic.Dictionary<string,bool>{
            ["candidate.review"]=true,["candidate.test"]=true,["candidate.repair"]=true,["candidate.merge_preview"]=true,["candidate.merge_approve"]=true,["sandbox_verified"]=true});
        var c=Request(candidate);
        var preview=(JsonObject)candidate.DeepClone();preview["expected_revision"]=7;preview["preview_sha"]=new string('c',64);
        Check(MergeReady(c,Request(preview),caps,7),"exact match");
        Check(!MergeReady(c,Request(preview),caps,8),"stale revision");
        foreach(var key in new[]{"candidate_id","base_sha","diff_sha","receipt_id"}){
            var changed=(JsonObject)preview.DeepClone();changed[key]="changed";
            Check(!MergeReady(c,Request(changed),caps,7),"stale "+key);
        }
        Check(!PreviewReady(c,Request(new{}))&&!TestReady(c,Request(new{})),"unknown sandbox/capability");
        candidate["test_state"]="failed";Check(!PreviewReady(Request(candidate),caps)&&Allowed(Request(candidate),caps,"candidate.repair"),"failed / repair");
        candidate["test_state"]="passed";candidate["evidence_current"]=false;Check(!PreviewReady(Request(candidate),caps),"repair invalidates evidence");
        candidate["evidence_current"]=true;candidate["diff"]=new string('x',DiffLimit+1);
        Check(!CompleteDiff(Request(candidate))&&DiffText(Request(candidate)).Length<DiffLimit+100,"bounded diff");
        candidate["diff"]="+ change";candidate["diff_truncated"]=true;Check(!PreviewReady(Request(candidate),caps),"truncated");
        Check(!Ok(Request(new{ok=true,data=new{}})),"missing revision");
        Check(Num(Request(new{}),"attempt_count")=="미확인","missing count not zero");
        foreach(var branch in new[]{"main","MASTER","HEAD","refs/heads/main","-x","a..b","a b","origin:main",""})Check(!SafeBranch(branch),"protected/invalid "+branch);
        Check(SafeBranch("feature/fixture"),"nonprotected branch");
        var plan=Request(new{graph_id="g",plan_sha=new string('a',64),reviewed=true,read_only=false,allowed_actions=new[]{"plan.approve_start"},tasks=new[]{new{state="draft"}}});
        var planCaps=Request(new System.Collections.Generic.Dictionary<string,bool>{{"plan.approve_start",true}});
        Check(PlanReady(plan,planCaps),"reviewed plan capability");
        Check(!PlanReady(plan,Request(new{})),"unsupported plan");
        Check(!PlanReady(Request(new{graph_id="g",plan_sha=new string('a',64),reviewed=true,read_only=true,allowed_actions=new[]{"plan.approve_start"}}),planCaps),"legacy plan read only");
    }
    // Factory construction must be side-effect-free. LEAD can mount these views
    // with a read-only fixture for Loaded/Unloaded/refresh and narrow/theme smoke.
    internal void T022GraphGitConstructionSelfTest()
    {
        int calls=0;
        System.Threading.Tasks.Task<System.Text.Json.JsonElement> Read(string a,System.Text.Json.JsonElement r,System.Threading.CancellationToken ct){calls++;throw new InvalidOperationException("unexpected construction call");}
        var graph=BuildT022GraphView(Read,(_,_)=>throw new InvalidOperationException("unexpected route"));
        var git=BuildT022GitView(Read,(_,_)=>throw new InvalidOperationException("unexpected route"));
        if(calls!=0||graph is not FrameworkElement||git is not FrameworkElement)throw new InvalidOperationException("U02 construction side effect");
    }
}
