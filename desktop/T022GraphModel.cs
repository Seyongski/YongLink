using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;

namespace YongLink;

internal static class T022GraphModel
{
    internal static JsonElement Get(JsonElement e,string key) =>
        e.ValueKind==JsonValueKind.Object && e.TryGetProperty(key,out var v)?v:default;
    internal static string S(JsonElement e,string key) =>
        Get(e,key).ValueKind==JsonValueKind.String?Get(e,key).GetString()??"":"";
    internal static string Display(JsonElement e,string key) => S(e,key) is {Length:>0} s?s:"미확인";
    internal static JsonElement[] Rows(JsonElement e,string key) =>
        Get(e,key).ValueKind==JsonValueKind.Array?Get(e,key).EnumerateArray().ToArray():Array.Empty<JsonElement>();
    internal static bool True(JsonElement e,string key)=>Get(e,key).ValueKind==JsonValueKind.True;
    internal static long? Number(JsonElement e,string key) =>
        Get(e,key).ValueKind==JsonValueKind.Number && Get(e,key).TryGetInt64(out var n)?n:null;
    internal static string Num(JsonElement e,string key)=>Number(e,key)?.ToString()??"미확인";
    internal static string[] Strings(JsonElement e,string key)=>Rows(e,key)
        .Where(x=>x.ValueKind==JsonValueKind.String).Select(x=>x.GetString()??"").ToArray();
    internal static JsonElement Request(object value)=>JsonSerializer.SerializeToElement(value);
    internal static bool Ok(JsonElement e)=>True(e,"ok") && Number(e,"revision") is >=0 && Get(e,"data").ValueKind==JsonValueKind.Object;
    internal static string Error(JsonElement e)=>"조회/요청 실패 · "+Display(Get(e,"error"),"code")+" · "+Display(Get(e,"error"),"message");
    internal static string State(string s)=>s switch {
        "draft"=>"초안","blocked_dependency"=>"선행 작업 대기","queued"=>"대기열 등록",
        "blocked_quota"=>"쿼터 대기","blocked_budget"=>"예산 대기","blocked_approval"=>"승인 대기",
        "paused"=>"일시정지","running"=>"실행 중","cancel_requested"=>"취소 요청",
        "completed"=>"완료","failed"=>"실패","cancelled"=>"취소됨","interrupted"=>"중단됨",
        _=>string.IsNullOrEmpty(s)?"미확인":s
    };
    internal static bool PlanReady(JsonElement graph,JsonElement caps)=>
        True(caps,"plan.approve_start")&&Get(graph,"read_only").ValueKind==JsonValueKind.False&&
        S(graph,"graph_id").Length>0&&T022GitPolicy.Hex(S(graph,"plan_sha"),64)&&True(graph,"reviewed")&&
        Strings(graph,"allowed_actions").Contains("plan.approve_start",StringComparer.Ordinal)&&
        !Rows(graph,"tasks").Any(t=>S(t,"state") is "failed" or "cancelled" or "interrupted" or "running" or "cancel_requested" or "unknown" or "");
    internal sealed record Node(string Id, string[] Depends, JsonElement Data);
    internal sealed record Layout(Node[] Nodes, Dictionary<string,int> Levels, string[] Errors);
    internal static Layout Analyze(JsonElement[] rows)
    {
        var nodes=new Dictionary<string,Node>(StringComparer.Ordinal);
        var errors=new List<string>();
        foreach(var r in rows){
            var id=S(r,"id");
            if(string.IsNullOrWhiteSpace(id)||nodes.ContainsKey(id)){errors.Add("누락/중복 작업 ID: "+id);continue;}
            var deps=Strings(r,"depends_on");
            if(Get(r,"depends_on").ValueKind!=JsonValueKind.Array || deps.Length!=Rows(r,"depends_on").Length)
                errors.Add(id+": 의존성 정보 누락/형식 오류");
            if(deps.Distinct(StringComparer.Ordinal).Count()!=deps.Length)errors.Add(id+": 중복 의존성");
            nodes.Add(id,new Node(id,deps.Distinct(StringComparer.Ordinal).ToArray(),r));
        }
        var indegree=nodes.Keys.ToDictionary(x=>x,_=>0,StringComparer.Ordinal);
        var children=nodes.Keys.ToDictionary(x=>x,_=>new List<string>(),StringComparer.Ordinal);
        foreach(var n in nodes.Values)foreach(var d in n.Depends){
            if(!nodes.ContainsKey(d)){errors.Add(n.Id+": 누락 선행 작업 "+d);continue;}
            indegree[n.Id]++;children[d].Add(n.Id);
        }
        var levels=new Dictionary<string,int>(StringComparer.Ordinal);
        var q=new Queue<string>(nodes.Keys.Where(x=>indegree[x]==0));
        foreach(var id in q)levels[id]=0;
        while(q.Count>0){
            var id=q.Dequeue();
            foreach(var child in children[id]){
                levels[child]=Math.Max(levels.GetValueOrDefault(child),levels[id]+1);
                if(--indegree[child]==0)q.Enqueue(child);
            }
        }
        if(indegree.Any(x=>x.Value>0))errors.Add("순환 또는 순환에 연결된 작업: "+string.Join(", ",indegree.Where(x=>x.Value>0).Select(x=>x.Key)));
        return new Layout(nodes.Values.ToArray(),levels,errors.ToArray());
    }
}
