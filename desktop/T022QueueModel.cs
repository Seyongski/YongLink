using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json;

namespace YongLink;

// UI-only projection. No provider, persistence, scheduler or authorization implementation.
internal static class T022QueueModel
{
    internal static JsonElement P(JsonElement e,string k)=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(k,out var v)?v:default;
    internal static string S(JsonElement e,string k,string fallback="")=>P(e,k).ValueKind==JsonValueKind.String?P(e,k).GetString()!:fallback;
    internal static long? N(JsonElement e,string k)=>P(e,k).ValueKind==JsonValueKind.Number&&P(e,k).TryGetInt64(out var n)?n:null;
    internal static bool True(JsonElement e,string k)=>P(e,k).ValueKind==JsonValueKind.True;
    internal static JsonElement[] A(JsonElement e,string k)=>P(e,k).ValueKind==JsonValueKind.Array?P(e,k).EnumerateArray().ToArray():Array.Empty<JsonElement>();
    internal static string Show(string s)=>string.IsNullOrWhiteSpace(s)?"미확인":s;
    internal static string Show(long? n)=>n?.ToString("N0",CultureInfo.InvariantCulture)??"미확인";
    internal static string Clip(string s,int max)=>s.Length<=max?s:s.Substring(0,max-1)+"…";
    internal static bool Ok(JsonElement e)=>True(e,"ok")&&N(e,"revision") is >=0&&P(e,"data").ValueKind==JsonValueKind.Object;
    internal static string Error(JsonElement e)=>S(P(e,"error"),"code") switch{
        "unsupported"=>"미지원 · 백엔드 연결 필요","not_ready"=>"연결 또는 안전 조건 미충족",
        "stale" or "stale_revision" or "conflict"=>"상태 변경 · 새로고침 후 다시 검토",
        "denied" or "forbidden" or "permission_denied"=>"권한 또는 승인 거부",_=>"요청 결과 미확인"};
    internal static readonly string[] States={"draft","blocked_dependency","queued","blocked_quota","blocked_budget","blocked_approval","paused","running","cancel_requested","completed","failed","cancelled","interrupted","unknown"};
    internal static string State(string s)=>States.Contains(s,StringComparer.Ordinal)?s:"unknown";
    internal static string StateLabel(string s)=>State(s) switch{
        "draft"=>"초안","blocked_dependency"=>"선행 대기","queued"=>"대기","blocked_quota"=>"쿼터 대기","blocked_budget"=>"예산 차단",
        "blocked_approval"=>"승인 대기","paused"=>"일시정지","running"=>"실행 중","cancel_requested"=>"취소 요청 · 종료 확인 중",
        "completed"=>"완료","failed"=>"실패","cancelled"=>"취소됨","interrupted"=>"중단됨",_=>"미확인"};
    internal static string Role(string s)=>s switch{"planner"=>"Planner","worker"=>"Worker","validator"=>"Validator",_=>"미확인"};
    internal static string Bucket(string s)=>State(s) switch{
        "queued" or "blocked_dependency" or "blocked_quota" or "blocked_budget" or "blocked_approval" or "paused"=>"waiting",
        "running" or "cancel_requested"=>"running","completed"=>"completed","failed"=>"failed",_=>"other"};
    internal sealed record Row(string Project,string Task,string Job,string Attempt,string Title,string RoleId,string Status,string Stage,string Provider,string Model,
        long? Priority,long? AttemptCount,long? AttemptLimit,string Usage,string Candidate,string Reason,JsonElement Raw)
    {
        internal bool Identified=>!string.IsNullOrWhiteSpace(Project)&&!string.IsNullOrWhiteSpace(Task)&&!string.IsNullOrWhiteSpace(Job);
        internal bool LegacyReadOnly=>Project==""&&Task==""&&Job!=""&&Reason=="legacy_queue_unlinked";
        internal bool Readable=>Identified||LegacyReadOnly;
        internal (string,string,string,string) Key=>(Project,Task,Job,Attempt);
        public string Text=>(LegacyReadOnly?"기존 독립 작업 (읽기 전용) · "+Job:Show(Title))+"  ·  "+Role(RoleId)+"  ·  "+StateLabel(Status)+"\n"+Show(Task)+" / "+Show(Attempt)+"  |  "+Show(Provider)+" / "+Show(Model)+"  |  우선순위 "+Show(Priority);
        public override string ToString()=>Text;
    }
    internal static Row Parse(JsonElement e)=>new(S(e,"project_id"),S(e,"task_id"),S(e,"job_id"),S(e,"attempt_id"),S(e,"title"),S(e,"role"),
        State(S(e,"state")),S(e,"stage"),S(e,"provider_id"),S(e,"model_id"),N(e,"priority"),N(e,"attempt_count"),N(e,"attempt_limit"),
        S(e,"usage_id"),S(e,"candidate_id"),S(e,"reason"),e.Clone());
    internal static Row[]? Rows(JsonElement data)
    {
        var a=P(data,"items");
        if(a.ValueKind!=JsonValueKind.Array)return null;
        if(a.GetArrayLength()>200||a.EnumerateArray().Any(x=>x.ValueKind!=JsonValueKind.Object))return null;
        return a.EnumerateArray().Select(Parse).ToArray();
    }
    internal static bool Same(Row a,Row b)=>a.Readable&&b.Readable&&a.Key==b.Key&&a.LegacyReadOnly==b.LegacyReadOnly;
    internal static Row[] Filter(IEnumerable<Row> rows,string project,string role,string state,bool priority)=>rows
        .Where(r=>(project==""||r.Project==project)&&(role==""||(role=="unknown"?Role(r.RoleId)=="미확인":r.RoleId==role))&&(state==""||r.Status==state))
        .OrderBy(r=>priority?0:Bucket(r.Status)=="running"?0:Bucket(r.Status)=="waiting"?1:2)
        .ThenByDescending(r=>r.Priority).ThenBy(r=>r.Project,StringComparer.Ordinal).ThenBy(r=>r.Task,StringComparer.Ordinal).ToArray();

    // Count logical tasks, not attempts. A conflicting latest attempt with no reliable
    // ordering is unknown; malformed identities are not counted as real tasks.
    internal static Dictionary<string,int> Counts(IEnumerable<Row> rows)
    {
        var counts=new Dictionary<string,int>{{"waiting",0},{"running",0},{"completed",0},{"failed",0},{"other",0}};
        foreach(var g in rows.Where(r=>r.Project!=""&&r.Task!="").GroupBy(r=>(r.Project,Graph:S(r.Raw,"graph_id"),r.Task))){
            var a=g.ToArray();var latest=a.All(r=>r.AttemptCount.HasValue)?a.Where(r=>r.AttemptCount==a.Max(x=>x.AttemptCount)).ToArray():a;
            var statuses=latest.Select(r=>r.Status).Distinct().ToArray();
            counts[statuses.Length==1?Bucket(statuses[0]):"other"]++;
        }
        return counts;
    }
    internal static bool Allowed(Row row,string action)
    {
        if(!row.Identified||row.Status=="unknown"||!A(row.Raw,"allowed_actions").Any(x=>x.ValueKind==JsonValueKind.String&&
            (x.GetString()==action||x.GetString()=="queue."+action)))return false;
        // Backend is authoritative; these are additional fail-closed UI guards.
        return action switch{
            "pause" or "resume"=>true, // project-scoped, never inferred from individual task state
            "stop"=>row.Status=="running"&&row.Attempt!="",
            "cancel"=>Bucket(row.Status)=="waiting",
            "recover"=>row.Status=="interrupted"||row.Status=="cancel_requested"||row.Status=="running",
            "retry"=>row.Status is "failed" or "cancelled" or "interrupted",
            "priority"=>Bucket(row.Status)=="waiting",
            _=>false};
    }
    internal static JsonElement ReadRequest(Row row)=>JsonSerializer.SerializeToElement(new {project_id=row.Project==""?null:row.Project,task_id=row.Task==""?null:row.Task,attempt_id=row.Attempt==""?null:row.Attempt,payload=new{job_id=row.Job}});
    internal static JsonElement Request(Row row,long revision,string? requestId=null,object? payload=null)
        =>JsonSerializer.SerializeToElement(new {project_id=row.Project==""?null:row.Project,task_id=row.Task==""?null:row.Task,attempt_id=row.Attempt==""?null:row.Attempt,
            expected_revision=revision,request_id=requestId,payload=payload??new {job_id=row.Job}});
    internal static JsonElement Mutation(Row row,long revision,string action,string id,int? priority=null)
    {
        if(revision<0||!Allowed(row,action)||string.IsNullOrWhiteSpace(id))throw new InvalidOperationException("Queue command not allowed");
        if(action=="priority"&&(priority is null or < -10 or >10))throw new InvalidOperationException("Priority range");
        return Request(row,revision,id,new{job_id=row.Job,scope=action is "pause" or "resume"?"project":"task",priority});
    }
    internal static string LegacyEvents(Row row,JsonElement data)
    {
        // U05's actual T017 legacy metadata schema: no free text or provider transcript.
        // Allow only known state/stage and parsed timestamp; filter exact job/attempt.
        if(!row.LegacyReadOnly||P(data,"transcript_available").ValueKind!=JsonValueKind.False||P(data,"events").ValueKind!=JsonValueKind.Array)return "기존 이벤트 미확인";
        var events=P(data,"events").EnumerateArray().Take(100)
            .Where(e=>S(e,"job_id")==row.Job&&S(e,"execution_id")==row.Attempt&&N(e,"attempt")==row.AttemptCount)
            .Select(e=>{
                var at=DateTimeOffset.TryParse(S(e,"at"),CultureInfo.InvariantCulture,DateTimeStyles.None,out var time)?time.ToString("yyyy-MM-dd HH:mm:ss zzz",CultureInfo.InvariantCulture):"시각 미확인";
                var stage=S(e,"stage") switch{
                    "pending"=>"대기","claimed"=>"획득","dispatching"=>"실행 전달","provider_started"=>"공급자 시작","provider_returned"=>"공급자 반환","terminal"=>"종료 기록",
                    "preflight"=>"사전 확인","executing"=>"실행","finalizing"=>"최종 처리",_=>"단계 미확인"};
                return at+"  "+StateLabel(S(e,"state"))+" · "+stage;
            }).ToArray();
        return "기존 T017 상태 이벤트 · 원문 로그 없음"+(events.Length==0?"\n해당 시도 이벤트 없음":"\n"+string.Join("\n",events));
    }
    internal static string Logs(JsonElement data)
    {
        // Never expose raw provider stdout, prompts, credentials, leases or arbitrary JSON.
        // The trusted facade must attest display-safe/redacted text before rendering.
        if(!True(data,"redacted")||P(data,"entries").ValueKind!=JsonValueKind.Array)return "표시용 로그 미연결 또는 비식별 처리 미확인";
        var lines=P(data,"entries").EnumerateArray().Take(100).Select(e=>Clip(S(e,"at").Replace('\r',' ').Replace('\n',' '),48)+"  "+Clip(S(e,"message").Replace('\r',' ').Replace('\n',' '),500));
        return Clip(string.Join("\n",lines),16000);
    }
}
