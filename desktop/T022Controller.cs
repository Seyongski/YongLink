using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly SemaphoreSlim t022Gate=new(1,1);
    readonly T022AdapterDraft t022Draft=new();
    string? t022ProjectId,t022TaskId;

    Task<JsonElement> T022CallAsync(string action,JsonElement request,CancellationToken ct)
    {
        // Clone before asynchronous dispatch; views may dispose their document.
        var input=request.ValueKind==JsonValueKind.Undefined?JsonSerializer.SerializeToElement(new{}):request.Clone();
        return Dispatcher.CheckAccess()?T022CoreAsync(action,input,ct):
            Dispatcher.InvokeAsync(()=>T022CoreAsync(action,input,ct)).Task.Unwrap();
    }

    static JsonElement T022Field(JsonElement x,string k)=>x.ValueKind==JsonValueKind.Object&&x.TryGetProperty(k,out var v)?v:default;
    static string? T022Text(JsonElement x,string k)=>T022Field(x,k).ValueKind==JsonValueKind.String?T022Field(x,k).GetString():null;
    static long? T022Number(JsonElement x,string k)
    {
        var v=T022Field(x,k);
        return v.ValueKind==JsonValueKind.Number&&v.TryGetInt64(out var n)?n:null;
    }
    static JsonElement T022Json(object? value)=>JsonSerializer.SerializeToElement(value);
    static string T022Digest(JsonElement value)=>Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value.GetRawText())));
    static bool T022Guid(string id)=>Guid.TryParseExact(id,"N",out _)&&id==id.ToLowerInvariant();
    static IEnumerable<JsonElement> T022Array(JsonElement x,string k)
    {
        var a=T022Field(x,k);return a.ValueKind==JsonValueKind.Array?a.EnumerateArray().ToArray():Array.Empty<JsonElement>();
    }
    static readonly string[] T022Supported={"project.list","project.get","project.save_draft","project.select","task.select",
        "agents.list","budget.simulate","graph.get","history.list","work.summary","queue.list","queue.get","queue.log","scheduler.get"};
    static readonly string[] T022Blocked={"command.get","policy.review","policy.prepare","policy.approve","policy.revoke","plan.request","plan.get","plan.approve_start","candidate.list","candidate.get",
        "candidate.review","candidate.test","candidate.repair","candidate.merge_preview","candidate.merge_approve",
        "queue.pause","queue.resume","queue.stop","queue.cancel","queue.recover","queue.retry","queue.priority"};
    static Dictionary<string,bool> T022Capabilities()=>T022Supported.Concat(T022Blocked).Distinct()
        .ToDictionary(x=>x,x=>T022Supported.Contains(x));
    static JsonElement T022Response(long rev,object data)=>T022Json(new{ok=true,revision=rev,data,capabilities=T022Capabilities()});
    static JsonElement T022Error(long rev,string code,string message,bool retryable=false)=>
        T022Json(new{ok=false,revision=rev,data=new{},error=new{code,message,retryable},capabilities=T022Capabilities()});

    static JsonElement T022Legacy(CollaborationStore.Plan p)
    {
        // T012 plans remain readable and untouched; they are not T019 executable graphs.
        var agents=p.Steps.Select(s=>s.Agent).Distinct().Select(a=>new{provider_id=a.Provider,
            account_slot=a.Account,model_id=a.Model,label=a.Label,eligible=false,reason="기존 T012 계획 · 실행 경계 미연결"}).ToArray();
        return T022Json(new{id="legacy:"+p.Id,name="기존 협업 "+p.Id[..8],goal=p.Request,
            workspace=(string?)null,base_branch=(string?)null,base_sha=(string?)null,
            mode=p.Mode=="split"?"dag":p.Mode,roles=new{planner=Array.Empty<object>(),worker=Array.Empty<object>(),validator=Array.Empty<object>()},
            legacy_agents=agents,budget=new{attempt_limit=p.MaxAttempts,token_target=p.TokenBudget==0?(long?)null:p.TokenBudget,
            estimated_cost=p.EstimateBudgetUsd,observed_tokens=CollaborationStore.Unknown(p)==0?(long?)CollaborationStore.Observed(p):null,
            observed_attempts=p.PlanningAttempts+p.Steps.Sum(s=>s.Attempts),unknown_attempts=CollaborationStore.Unknown(p)},
            graph_id=(string?)null,state="legacy_read_only",revision=(long?)null,updated_at=p.Updated,read_only=true});
    }
    static object[] T022LegacyTasks(CollaborationStore.Plan p)
    {
        string Id(int i)=>"legacy:"+p.Id+":"+i;
        return p.Steps.Select((s,i)=>{
            var depends=s.Depends??(p.Mode=="split"?(i==2?new[]{0,1}:Array.Empty<int>()):
                i==0?Array.Empty<int>():new[]{i-1});
            // Dynamic titles are free-form and do not encode trusted role identities.
            string? role=p.Mode=="dynamic"?null:i==1?"validator":"worker";
            string? stage=p.Mode=="dynamic"?null:i==1?"review":i==2?"integrate":"implement";
            return (object)new{id=Id(i),project_id="legacy:"+p.Id,title=s.Role,role,stage,
                depends_on=depends.Select(Id).ToArray(),agent=new{provider_id=s.Agent.Provider,
                account_slot=s.Agent.Account,model_id=s.Agent.Model,label=s.Agent.Label,eligible=false},
                state=s.Status=="ready"?"draft":s.Status is "completed" or "failed" or "cancelled" or "running" or "interrupted"?s.Status:"unknown",
                stored_state=s.Status,reason="T012 조회 전용",attempt_count=s.Attempts,
                attempt_limit=(int?)null,usage_id=s.UsageId,updated_at=p.Updated};
        }).ToArray();
    }
    static long? T022OptionalNumber(JsonElement budget,string key,long max)
    {
        var v=T022Field(budget,key);
        if(v.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null)return null;
        var n=T022Number(budget,key);
        if(n is null||n<0||n>max)throw new InvalidDataException("Budget number");
        return n;
    }
    static decimal? T022Rate(JsonElement budget,string key)
    {
        var v=T022Field(budget,key);
        if(v.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null)return null;
        if(v.ValueKind!=JsonValueKind.Number||!v.TryGetDecimal(out var n)||n<0||n>1000000)
            throw new InvalidDataException("Budget rate");
        return n;
    }
    static JsonElement T022Budget(JsonElement budget)
    {
        var cap=T022OptionalNumber(budget,"attempt_limit",10000);
        var tokens=T022OptionalNumber(budget,"token_target",100000000);
        if(cap is null or <1)throw new InvalidDataException("Attempt limit");
        var planner=T022OptionalNumber(budget,"planner_attempts",10000);
        var worker=T022OptionalNumber(budget,"worker_attempts",10000);
        var validator=T022OptionalNumber(budget,"validator_attempts",10000);
        var reserve=T022OptionalNumber(budget,"reserve_attempts",10000);
        var input=T022OptionalNumber(budget,"estimated_input_per_attempt",100000000);
        var output=T022OptionalNumber(budget,"estimated_output_per_attempt",100000000);
        var ir=T022Rate(budget,"input_rate_usd");var orate=T022Rate(budget,"output_rate_usd");
        long? total=null,planned=null,reserved=null;decimal? cost=null;
        if(planner>0&&worker>0&&validator>0&&reserve.HasValue&&input.HasValue&&output.HasValue&&input+output>0){
            total=planner+worker+validator+reserve;
            if(total>10000)throw new InvalidDataException("Total attempt limit");
            planned=(input+output)*(total-reserve);reserved=(input+output)*reserve;
            if(ir.HasValue&&orate.HasValue)cost=(input*ir+output*orate)*total/1000000m;
        }
        return T022Json(new{attempt_limit=cap,token_target=tokens,planner_attempts=planner,worker_attempts=worker,
            validator_attempts=validator,reserve_attempts=reserve,estimated_input_per_attempt=input,
            estimated_output_per_attempt=output,input_rate_usd=ir,output_rate_usd=orate,estimated_cost=cost,
            estimated_attempts=total,planned_tokens=planned,reserve_tokens=reserved,
            within_target=total.HasValue&&planned.HasValue&&reserved.HasValue&&tokens.HasValue&&total<=cap&&planned+reserved<=tokens,
            observed_tokens=(long?)null,observed_attempts=0,unknown_attempts=0});
    }
    static string? T022Model(JsonElement a)=>string.IsNullOrEmpty(T022Text(a,"model_id"))?null:T022Text(a,"model_id");
    internal static JsonElement T022DraftProject(JsonElement payload,string id,long rev,JsonElement catalog)
    {
        // Explicit allowlist; never persist arbitrary envelope fields or raw credentials.
        string Required(string k,int max)
        {
            var s=T022Text(payload,k)?.Trim();
            if(string.IsNullOrWhiteSpace(s)||s.Length>max||s.Contains('\0'))throw new InvalidDataException("Draft field");
            return s;
        }
        string Optional(string k,int max)
        {
            var s=T022Text(payload,k)?.Trim()??"";
            if(s.Length>max||s.Contains('\0'))throw new InvalidDataException("Draft field");
            return s;
        }
        var name=Required("name",160);var goal=Required("goal",8000);
        var workspace=Optional("workspace",1024);var branch=Optional("base_branch",200);var sha=Optional("base_sha",64);
        var profile=T022Text(payload,"profile")??"code";
        if(profile is not ("text" or "code" or "python" or "dotnet"))throw new InvalidDataException("Draft profile");
        if(profile=="text"&&(workspace.Length>0||branch.Length>0||sha.Length>0))throw new InvalidDataException("Text draft workspace");
        if(workspace.Length>0&&!Path.IsPathFullyQualified(workspace))throw new InvalidDataException("Workspace");
        if(sha.Length>0&&((sha.Length!=40&&sha.Length!=64)||sha.Any(c=>!Uri.IsHexDigit(c))))throw new InvalidDataException("Base SHA");
        var mode=Required("mode",20);
        if(mode is not ("review" or "dag" or "dynamic"))throw new InvalidDataException("Mode");
        var budget=T022Budget(T022Field(payload,"budget"));
        var roles=T022Field(payload,"roles");
        var assigned=new Dictionary<string,JsonElement[]>();
        var available=catalog.ValueKind==JsonValueKind.Array?catalog.EnumerateArray().ToArray():Array.Empty<JsonElement>();
        foreach(var role in new[]{"planner","worker","validator"}){
            var items=T022Array(roles,role).ToArray();
            if(items.Length>16)throw new InvalidDataException("Role count");
            var list=new List<JsonElement>();
            foreach(var a in items){
                var p=T022Text(a,"provider_id");var slot=T022Text(a,"account_slot");var model=T022Model(a);
                var matches=available.Where(b=>T022Text(b,"provider_id")==p&&T022Text(b,"account_slot")==slot&&T022Model(b)==model).ToArray();
                if(matches.Length!=1||list.Any(b=>T022Text(b,"provider_id")==p&&T022Text(b,"account_slot")==slot&&T022Model(b)==model))
                    throw new InvalidDataException("Agent not in local catalog");
                list.Add(matches[0].Clone());
            }
            assigned.Add(role,list.ToArray());
        }
        return T022Json(new{id,name,goal,profile,workspace,base_branch=branch,base_sha=sha,mode,roles=assigned,
            budget,
            graph_id=(string?)null,state="draft",revision=rev,updated_at=DateTimeOffset.UtcNow});
    }
    async Task<JsonElement> T022CoreAsync(string action,JsonElement request,CancellationToken ct)
    {
        await t022Gate.WaitAsync(ct);
        long rev=0;
        try{
            ct.ThrowIfCancellationRequested();
            // LEAD injects the complete trusted facade only after registry verification.
            // Never fall back to legacy on a runtime command error/uncertain result.
            if(t023RuntimeFacade!=null)
            {
                if(request.ValueKind!=JsonValueKind.Object)return T022Error(rev,"invalid_request","요청 형식 오류");
                // Graph/Git views request the selected project without an ID.
                // Resolve only read scope, never fill missing mutation identity.
                if(action=="project.get"&&T022Text(request,"project_id")==null&&t022ProjectId!=null)
                {
                    var fields=request.EnumerateObject().ToDictionary(x=>x.Name,x=>x.Value.Clone());
                    fields["project_id"]=T022Json(t022ProjectId);
                    request=T022Json(fields);
                }
                JsonElement routed;
                try
                {
                    routed=await t023RuntimeFacade(action,request,ct);
                    if(routed.ValueKind!=JsonValueKind.Object ||
                       T022Field(routed,"ok").ValueKind is not (JsonValueKind.True or JsonValueKind.False) ||
                       T022Number(routed,"revision") is not >=0 ||
                       T022Field(routed,"data").ValueKind!=JsonValueKind.Object ||
                       T022Field(routed,"capabilities").ValueKind!=JsonValueKind.Object)
                        throw new InvalidOperationException("Invalid runtime envelope");
                }
                catch(OperationCanceledException){throw;}
                catch(Exception)
                {
                    return T022Json(new{ok=false,revision=0,data=new{},
                        error=new{code="not_ready",message="런타임 응답 미확인 · 재조회 필요",retryable=true},
                        capabilities=T022Capabilities().ToDictionary(x=>x.Key,x=>false)});
                }
                if(T022Field(routed,"ok").ValueKind==JsonValueKind.True)
                {
                    var data=T022Field(routed,"data");
                    if(action=="project.select"){t022ProjectId=T022Text(request,"project_id");t022TaskId=null;}
                    if(action=="project.save_draft"){t022ProjectId=T022Text(T022Field(data,"project"),"id");t022TaskId=null;}
                    if(action=="task.select"){t022ProjectId=T022Text(data,"project_id")??t022ProjectId;t022TaskId=T022Text(data,"task_id");}
                }
                return routed;
            }
            if(t023RegistrationPending||t022Draft.RuntimeCutoverPending)
                return T022Json(new{ok=false,revision=0,data=new{},error=new{code="runtime_cutover_pending",
                    message="암호화 프로젝트 연결 결과 미확인 · 기존 저장소 쓰기 차단",retryable=true},
                    capabilities=T022Capabilities().ToDictionary(x=>x.Key,x=>false)});
            if(request.ValueKind!=JsonValueKind.Object)return T022Error(rev,"invalid_request","요청 형식 오류");
            var state=await Task.Run(t022Draft.Read,ct);rev=state.Version;
            ct.ThrowIfCancellationRequested();
            var projectId=T022Text(request,"project_id")??t022ProjectId;
            var payload=T022Field(request,"payload");
            if(payload.ValueKind!=JsonValueKind.Object)payload=T022Json(new{});
            if(T022Blocked.Contains(action))
                return T022Error(rev,"unsupported","host_not_registered · 실제 Runtime Host 연결 미검증 · 실행 차단");
            switch(action){
                case "agents.list":return T022Response(rev,new{agents=T022AgentCatalog(),providers=LinkedIds().Where(x=>accounts.ContainsKey(x)).Select(x=>new{provider_id=x,account_slot=accounts[x]}).ToArray()});
                case "budget.simulate":{
                    var budget=T022Field(payload,"budget");
                    if(budget.ValueKind!=JsonValueKind.Object)budget=payload;
                    var estimate=T022Budget(budget);
                    return T022Response(rev,new{budget=estimate,quota_state="unknown",quota_summary="공식 관측 미확인",
                        official_quota=(object?)null,eligible=false,workspace_verified=false,mode_supported=false,
                        reason="로컬 추정만 · 공급자 호출 없음",reason_codes=new[]{"host_not_registered"}});
                }
                case "project.save_draft":{
                    var rid=T022Text(request,"request_id");
                    if(string.IsNullOrWhiteSpace(rid)||rid.Length>128||rid.Any(char.IsControl))
                        return T022Error(rev,"invalid_request","고유 request_id 필요");
                    // A retry uses the same exact payload/project id. No second write.
                    string digest=T022Digest(T022Json(new{project_id=T022Text(request,"project_id"),payload}));
                    if(state.Receipts.TryGetValue(rid,out var previous)){
                        if(previous.Digest!=digest)return T022Error(rev,"conflict","request_id 재사용 충돌");
                        return T022Response(rev,new{project=state.Projects[previous.ProjectId],replayed=true});
                    }
                    if(T022Number(request,"expected_revision")!=rev)return T022Error(rev,"stale","새로고침 후 다시 검토하세요.",true);
                    projectId=T022Text(request,"project_id");
                    if(projectId!=null&&!state.Projects.ContainsKey(projectId))return T022Error(rev,"not_found","편집 대상 없음");
                    if(string.IsNullOrWhiteSpace(projectId))projectId=Guid.NewGuid().ToString("N");
                    if(!T022Guid(projectId))return T022Error(rev,"unsupported","기존 계획은 읽기 전용입니다.");
                    var project=T022DraftProject(payload,projectId,checked(rev+1),T022AgentCatalog());
                    ct.ThrowIfCancellationRequested();
                    state=await Task.Run(()=>t022Draft.Save(rev,rid,digest,projectId,project),CancellationToken.None);
                    rev=state.Version;
                    var saved=state.Receipts[rid].ProjectId;t022ProjectId=saved;t022TaskId=null;
                    return T022Response(rev,new{project=state.Projects[saved]});
                }
                case "scheduler.get":{
                    var status=await T022SchedulerBackendAsync();ct.ThrowIfCancellationRequested();
                    if(T022Field(status,"configured").ValueKind==JsonValueKind.False)
                        return T022Response(rev,new{configured=false,runtime_max_parallel=1,eligible=false,
                            quota=(object?)null,reservations=(object?)null,reason="T020 운영 스케줄러 미주입 · 자동 실행 차단"});
                    var data=T022Field(status,"data");
                    if(T022Number(data,"runtime_max_parallel")!=1)
                        return T022Error(rev,"not_ready","스케줄러 동시 실행 계약 미확인");
                    return T022Response(rev,new{configured=true,runtime_max_parallel=1,eligible=false,
                        quota=T022Field(data,"quota").ValueKind==JsonValueKind.Array?T022Field(data,"quota"):(JsonElement?)null,
                        jobs=T022Field(data,"jobs").ValueKind==JsonValueKind.Array?T022Field(data,"jobs"):(JsonElement?)null,
                        budget_remaining=T022Field(data,"budget_remaining").ValueKind==JsonValueKind.Object?T022Field(data,"budget_remaining"):(JsonElement?)null,
                        reservations=(object?)null,reason="T020 상태 조회 전용 · 프로젝트/예약/실행 연결 미검증"});
                }
            }
            if(action is "project.list" or "project.get" or "project.select" or "work.summary" or "graph.get" || (action=="task.select"&&T022Text(request,"project_id")?.StartsWith("legacy:",StringComparison.Ordinal)==true)){
                var legacy=await Task.Run(()=>collaborationStore.List(),ct);
                var projects=state.Projects.Values.Concat(legacy.Select(T022Legacy))
                    .OrderByDescending(p=>T022Text(p,"updated_at"),StringComparer.Ordinal).ToArray();
                ct.ThrowIfCancellationRequested();
                if(action=="project.list")return T022Response(rev,new{projects,selected_project_id=t022ProjectId});
                if(action=="work.summary"){
                    // No durable origin tag for old history, especially planner attempts.
                    // Do not call unclassified history 'normal' or count it as graph tasks.
                    return T022Response(rev,new{recent_normal=(object?)null,projects,
                        counts=new{waiting=(int?)null,running=(int?)null,completed=(int?)null,failed=(int?)null,other=(int?)null},
                        counts_complete=false,recent_normal_complete=false,
                        reason="기존 이력의 일반/협업 출처와 운영 graph/queue 연결 미확인"});
                }
                var found=projects.FirstOrDefault(p=>T022Text(p,"id")==projectId);
                if(found.ValueKind==JsonValueKind.Undefined)return T022Error(rev,"not_found","프로젝트 없음");
                if(action=="task.select"){
                    var plan=legacy.FirstOrDefault(p=>"legacy:"+p.Id==projectId);
                    var taskId=T022Text(request,"task_id");
                    if(plan==null||taskId==null||!T022LegacyTasks(plan).Select(T022Json).Any(t=>T022Text(t,"id")==taskId))
                        return T022Error(rev,"not_found","기존 협업 작업 없음");
                    t022ProjectId=projectId;t022TaskId=taskId;
                    return T022Response(rev,new{project_id=projectId,task_id=taskId,read_only=true});
                }
                if(action=="graph.get"){
                    var plan=legacy.FirstOrDefault(p=>"legacy:"+p.Id==projectId);
                    if(plan==null)return T022Error(rev,"not_ready","저장된 실행 그래프 없음");
                    return T022Response(rev,new{graph_id=(string?)null,project_id=projectId,source="legacy_t012",read_only=true,
                        tasks=T022LegacyTasks(plan),reason="T012 단계 조회 전용 · T019 개발 그래프와 다름"});
                }
                if(action=="project.select"){t022ProjectId=projectId;t022TaskId=null;}
                return T022Response(rev,new{project=found});
            }
            if(action is "history.list" or "queue.list" or "queue.get" or "queue.log" or "task.select"){
                var logId=action=="queue.log"?T022Text(payload,"job_id")??T022Text(request,"job_id")??T022Text(request,"task_id")??t022TaskId:null;
                if(action=="queue.log"&&string.IsNullOrWhiteSpace(logId))return T022Error(rev,"invalid_request","작업 ID 필요");
                var backend=await T022ReadBackendAsync(logId);ct.ThrowIfCancellationRequested();
                if(action=="history.list"){
                    var legacy=await Task.Run(()=>collaborationStore.List(),ct);
                    var known=legacy.SelectMany(p=>p.Steps).Select(s=>s.UsageId)
                        .Where(x=>!string.IsNullOrWhiteSpace(x)).ToHashSet(StringComparer.Ordinal);
                    var items=T022Array(backend,"history").Select(h=>{
                        var row=h.EnumerateObject().ToDictionary(x=>x.Name,x=>x.Value.Clone());
                        row["kind"]=T022Json(known.Contains(T022Text(h,"id"))?"collaboration":"unknown");
                        row["usage_id"]=T022Json(T022Text(h,"id"));
                        return row;
                    }).ToArray();
                    return T022Response(rev,new{items,classification_complete=false});
                }
                var jobs=T022Array(backend,"jobs").ToArray();
                if(action=="queue.list"){
                    // Unlinked T017 jobs cannot be assigned to a selected project.
                    var filter=T022Text(request,"project_id");
                    var items=filter==null?jobs:jobs.Where(j=>T022Text(j,"project_id")==filter).ToArray();
                    return T022Response(rev,new{items,jobs=items,correlation_complete=false});
                }
                var jobId=T022Text(payload,"job_id")??T022Text(request,"job_id")??T022Text(request,"task_id")??t022TaskId;
                var job=jobs.FirstOrDefault(j=>T022Text(j,"job_id")==jobId);
                if(job.ValueKind==JsonValueKind.Undefined)return T022Error(rev,"not_found","대기열 작업 없음");
                if(T022Text(request,"project_id")!=null)return T022Error(rev,"not_ready","프로젝트와 작업 연결 미확인");
                var requestedAttempt=T022Text(request,"attempt_id");
                if(requestedAttempt!=null&&requestedAttempt!=T022Text(job,"attempt_id"))
                    return T022Error(rev,"stale","실행 시도 불일치",true);
                if(action=="queue.log"){
                    var events=T022Array(backend,"events").Where(e=>T022Text(e,"job_id")==jobId).ToArray();
                    return T022Response(rev,new{job_id=jobId,project_id=(string?)null,task_id=(string?)null,
                        attempt_id=T022Text(job,"attempt_id"),events,transcript_available=false,
                        reason="T017 실제 상태 이벤트 · 공급자 원문 로그 미저장"});
                }
                if(action=="task.select")t022TaskId=jobId;
                return T022Response(rev,new{item=job,job});
            }
            return T022Error(rev,"unsupported","지원되지 않는 action");
        }catch(OperationCanceledException){throw;}
        catch(InvalidOperationException){return T022Error(rev,"not_ready","저장 상태 충돌 또는 백엔드 미연결 · 새로고침 필요",true);}
        catch(Exception ex) when(ex is IOException or JsonException or CryptographicException or UnauthorizedAccessException or ArgumentException or OverflowException || ex is InvalidDataException){
            return T022Error(rev,"invalid_or_unavailable","데이터 검증/저장/조회 실패 · 원본 보존",true);
        }finally{t022Gate.Release();}
    }
}
