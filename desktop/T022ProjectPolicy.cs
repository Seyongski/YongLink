using System;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;

namespace YongLink;

internal static class T022ProjectPolicy
{
    internal static JsonElement Get(JsonElement e,string key)=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(key,out var v)?v:default;
    internal static string Text(JsonElement e,string key,string fallback="")=>Get(e,key).ValueKind==JsonValueKind.String?Get(e,key).GetString()??fallback:fallback;
    internal static long? Number(JsonElement e,string key)=>Get(e,key).ValueKind==JsonValueKind.Number&&Get(e,key).TryGetInt64(out var n)?n:null;
    internal static bool True(JsonElement e,string key)=>Get(e,key).ValueKind==JsonValueKind.True;
    internal static JsonElement[] Items(JsonElement e)=>e.ValueKind==JsonValueKind.Array?e.EnumerateArray().Select(x=>x.Clone()).ToArray():Array.Empty<JsonElement>();
    internal static JsonElement Json<T>(T value)=>JsonSerializer.SerializeToElement(value);
    internal static bool Cap(JsonElement response,string action)=>True(Get(response,"capabilities"),action);
    internal static bool Eligible(JsonElement agent)=>True(agent,"eligible")&&Text(agent,"provider_id").Length>0&&Text(agent,"account_slot").Length>0&&(Get(agent,"model_id").ValueKind is JsonValueKind.String or JsonValueKind.Null);
    internal static string Key(JsonElement a)=>JsonSerializer.Serialize(new[]{Text(a,"provider_id"),Text(a,"account_slot"),Text(a,"model_id")});
    internal static bool ValidRoles(JsonElement[] p,JsonElement[] w,JsonElement[] v)=>p.Length==1&&w.Length is >0 and <=16&&v.Length is >0 and <=16&&p.Concat(w).Concat(v).All(Eligible);
    internal static bool ValidPath(string path){try{return Path.IsPathFullyQualified(path)&&Directory.Exists(path)&&path.IndexOf('\0')<0;}catch{return false;}}
    internal static bool ValidSha(string sha)=>(sha.Length==40||sha.Length==64)&&sha.All(Uri.IsHexDigit);
    internal static bool ValidBranch(string branch)=>!string.IsNullOrWhiteSpace(branch)&&!branch.StartsWith('-')&&!branch.StartsWith('/')&&!branch.EndsWith('/')&&!branch.EndsWith('.')&&!branch.Contains("..")&&!branch.Contains("@{")&&!branch.Contains("//")&&branch!="@"&&branch.Split('/').All(s=>s.Length>0&&!s.StartsWith('.')&&!s.EndsWith(".lock",StringComparison.Ordinal))&&branch.All(c=>!char.IsWhiteSpace(c)&&!char.IsControl(c)&&!"~^:?*[\\".Contains(c));
    internal sealed record Estimate(int Attempts,long PlannedTokens,long ReserveTokens,decimal? Cost);
    internal static Estimate? Simulate(int planner,int worker,int validator,int reserve,long input,long output,decimal? inputRate,decimal? outputRate){
        if(planner<1||worker<1||validator<1||reserve<0||input<0||output<0||input>100000000||output>100000000||input+output==0||inputRate is <0 or >1000000||outputRate is <0 or >1000000)return null;
        long total=(long)planner+worker+validator+reserve;if(total>10000)return null;
        long per=input+output;decimal? cost=inputRate.HasValue&&outputRate.HasValue?(input*inputRate.Value+output*outputRate.Value)*total/1000000m:null;
        return new((int)total,per*(total-reserve),per*reserve,cost);
    }
    internal static bool Within(Estimate? e,long? attempts,long? tokens)=>e!=null&&attempts.HasValue&&tokens.HasValue&&attempts.Value>=e.Attempts&&tokens.Value>=e.PlannedTokens+e.ReserveTokens&&attempts.Value<=10000&&tokens.Value>0&&tokens.Value<=100000000;
    internal static bool CanRequest(bool saved,bool current,bool roles,bool budget,bool capability,bool quota)=>saved&&current&&roles&&budget&&capability&&quota;
    internal static bool QuotaReady(JsonElement simulation){
        if(!True(simulation,"eligible")||!True(simulation,"workspace_verified")||!True(simulation,"mode_supported"))return false;
        var mode=Text(simulation,"policy_mode","strict");
        // Limited/manual mode is a separate host-verified policy. Never infer
        // consent, entitlement or enforceability from a local estimate.
        return mode=="strict"?Text(simulation,"quota_state")=="fresh":
            (mode is "limited" or "manual")&&True(simulation,"policy_verified")&&
            True(simulation,"policy_approval_current")&&True(simulation,"entitlement_verified")&&
            True(simulation,"no_paid_fallback")&&True(simulation,"enforceable_limits_verified");
    }
    internal static string Reason(string code)=>code switch{
        "host_not_registered"=>"Runtime Host 미연결",
        "runtime_cutover_pending"=>"암호화 프로젝트 연결 미확인 · 기존 저장소 쓰기 차단",
        "provider_identity_unverified" or "account_slot_identity_unverified" or "actual_model_terminal_schema_unverified"=>"공급자/실제 모델 확인 실패",
        "quota_evidence_missing"=>"공식 사용량 미확인",
        "policy_approval_required" or "policy_approval_current"=>"실행 정책 미승인",
        "provider_not_qualified" or "provider_route_unqualified" or "route_unavailable"=>"공급자 실행 경로 미검증",
        "identity_verified" or "actual_model_verified"=>"실제 계정/모델 미검증",
        "quota_evidence" or "quota_missing" or "official_quota_missing"=>"공식 사용량 미확인",
        "tool_free_verified"=>"도구 없는 실행 미검증",
        "no_paid_fallback_verified"=>"유료 전환 차단 미검증",
        "provider_deadline_verified" or "no_hidden_retry_verified" or "provider_deadline_unverified" or "no_hidden_retry_unverified"=>"공급자 실행 한도/재시도 미검증",
        "tool_free_unverified" or "tool_free_mode_unverified"=>"도구 없는 실행 경계 미검증",
        "entitlement_unverified" or "subscription_entitlement_unverified"=>"구독 실행 자격 미확인",
        "no_paid_fallback_unverified"=>"유료 전환 차단 미확인",
        "enforceable_limits_unverified"=>"실행 한도 검증 미완료",
        "stale_revision" or "stale"=>"저장 revision 변경",
        "global_accounting_uncertain" or "accounting_blocked"=>"사용량 정산 미완료 · 새 실행 차단",
        "global_active"=>"다른 작업 실행/정산 중",
        "host_policy_facts_missing" or "activation_verifier_unavailable"=>"Host 정책 연결 미완료",
        "fresh_observation_required" or "incomplete_percent_windows" or "complete_percent_windows_required"=>"공식 사용량 최신/전체 구간 확인 필요",
        "policy_or_capability_expired"=>"정책 승인 또는 실행 자격 만료",
        "not_ready"=>"런타임 응답 미확인 · 영수증 재조회 필요",
        "mode_supported"=>"공급자 실행 정책 미지원",
        "workspace_verified"=>"작업 범위 검증 미완료",
        "enforceable_limits_verified"=>"실행 한도 미검증",
        _=>code
    };
    internal static string Conditions(JsonElement simulation){
        var codes=Items(Get(simulation,"reason_codes")).Where(x=>x.ValueKind==JsonValueKind.String)
            .Select(x=>Reason(x.GetString()??"unknown")).Distinct().ToArray();
        if(codes.Length>0)return string.Join(" · ",codes);
        var reason=Text(simulation,"reason_code",Text(simulation,"reason"));
        return reason.Length>0?Reason(reason):QuotaReady(simulation)?"확인됨":"차단 / 미확인";
    }
    internal static bool DispatchReady(JsonElement[] agents)=>agents.Length>0&&agents.All(a=>True(a,"dispatch_eligible")&&Text(a,"model_id").Length>0);
    internal static bool PlannerOnlyReady(JsonElement simulation,JsonElement[] planner)=>
        planner.Length==1&&DispatchReady(planner)&&True(simulation,"m1_ready")&&
        True(simulation,"planner_confirmation_available")&&True(simulation,"policy_approval_current")&&QuotaReady(simulation);
    internal static bool ReviewReady(JsonElement data)=>
        True(data,"policy_review_available")&&Text(data,"review_sha256").Length==64&&Text(data,"review_sha256").All(c=>c is >= '0' and <= '9' or >= 'a' and <= 'f')&&
        Number(data,"ledger_revision") is >=0&&Number(data,"expires_at") is long expires&&expires>DateTimeOffset.UtcNow.ToUnixTimeSeconds()&&
        Number(Get(data,"limits"),"requests")==1&&Number(Get(data,"limits"),"time_seconds") is >0 and <=120&&
        Text(data,"mode") is "manual_step_v1" or "limited_subscription_v1";
    internal static bool PlanStatusMatches(JsonElement data,string project,string requestId)=>
        Text(data,"project_id")==project&&Text(data,"request_id")==requestId&&
        Text(data,"state") is "queued" or "running" or "cancel_requested" or "completed" or "failed" or "cancelled" or "interrupted" or "unknown";
    internal static bool ActionAllowed(JsonElement data,string action)=>
        Items(Get(data,"allowed_actions")).Any(v=>v.ValueKind==JsonValueKind.String&&v.GetString()==action);
    internal static bool ControlReceiptMatches(JsonElement data,string project,string action,string requestId)=>
        Text(data,"project_id")==project&&Text(data,"action")==action&&Text(data,"request_id")==requestId&&
        (Text(data,"state")=="committed"||Text(data,"state")=="no_effect"&&True(data,"no_effect_verified"));
    internal static bool ExactCancelReady(JsonElement data,string project,string requestId)=>
        PlanStatusMatches(data,project,requestId)&&Text(data,"state") is ("queued" or "running")&&
        Text(data,"queue_job_id").Length>0&&Text(data,"attempt_id").Length>0&&Text(data,"task_id").Length>0&&
        ActionAllowed(data,"queue.cancel");
    internal static bool DefinitivePlanDenial(JsonElement response)=>
        True(Get(response,"error"),"no_effect_verified");
    internal static bool Int(string s,out int n)=>int.TryParse(s,NumberStyles.None,CultureInfo.InvariantCulture,out n);
    internal static bool Long(string s,out long n)=>long.TryParse(s,NumberStyles.None,CultureInfo.InvariantCulture,out n);
    internal static bool Rate(string s,out decimal? n){n=null;if(string.IsNullOrWhiteSpace(s))return true;if(!decimal.TryParse(s,NumberStyles.AllowDecimalPoint,CultureInfo.InvariantCulture,out var v)||v<0||v>1000000)return false;n=v;return true;}
    internal static JsonElement Request(string? id,long? revision,object? payload,bool mutation)=>Json(new{project_id=id,expected_revision=revision,request_id=mutation?Guid.NewGuid().ToString("N"):null,payload});
    internal static string Display(JsonElement e,string key)=>Text(e,key,Number(e,key)?.ToString(CultureInfo.InvariantCulture)??"미확인");
    internal static void SelfTest(){
        void Check(bool b,string label){if(!b)throw new InvalidOperationException("U01: "+label);}
        var a=Json(new{provider_id="p",account_slot="slot",model_id="m",eligible=true});var b=Json(new{provider_id="q",account_slot="slot",model_id="m",eligible=true});
        Check(!ValidRoles(Array.Empty<JsonElement>(),new[]{a},new[]{b}),"empty role");Check(ValidRoles(new[]{a},new[]{a},new[]{a}),"one eligible model");Check(ValidRoles(new[]{a},new[]{a,b},new[]{b}),"multiple workers");
        Check(!ValidRoles(new[]{a},new[]{Json(new{eligible=false})},new[]{b}),"unsupported");
        var e=Simulate(2,8,4,2,10000,5000,2,8);Check(e is {Attempts:16,PlannedTokens:210000,ReserveTokens:30000,Cost:0.96m},"estimate with planning/reserve");
        Check(Within(e,16,240000)&&!Within(e,15,240000)&&!Within(e,16,239999),"budget boundary");Check(!ValidBranch("../main")&&!ValidPath("relative")&&!ValidSha("abc"),"git/path");
        Check(!QuotaReady(Json(new{quota_state="unknown",eligible=true}))&&!QuotaReady(Json(new{quota_state="stale",eligible=true,workspace_verified=true,mode_supported=true})),"unknown/stale");
        Check(!QuotaReady(Json(new{policy_mode="limited",eligible=true,workspace_verified=true,mode_supported=true,
            policy_verified=true,policy_approval_current=true,entitlement_verified=true,no_paid_fallback=false,enforceable_limits_verified=true})),"limited paid fallback denied");
        Check(!QuotaReady(Json(new{policy_mode="manual",eligible=true,workspace_verified=true,mode_supported=true,
            policy_verified=true,entitlement_verified=true,no_paid_fallback=true,enforceable_limits_verified=true})),"manual without current approval denied");
        Check(QuotaReady(Json(new{policy_mode="limited",quota_state="unknown",eligible=true,workspace_verified=true,mode_supported=true,
            policy_verified=true,policy_approval_current=true,entitlement_verified=true,no_paid_fallback=true,enforceable_limits_verified=true})),"host verified limited mode");
        Check(!DispatchReady(new[]{a})&&DispatchReady(new[]{Json(new{model_id="m",dispatch_eligible=true})}),"exact model dispatch eligibility");
        Check(!PlanStatusMatches(Json(new{project_id="p",request_id="other",state="running"}),"p","r")&&PlanStatusMatches(Json(new{project_id="p",request_id="r",state="running"}),"p","r"),"plan status identity");
        Check(!DefinitivePlanDenial(Json(new{error=new{code="stale"}}))&&DefinitivePlanDenial(Json(new{error=new{code="stale",no_effect_verified=true}})),"no effect proof");
        Check(!CanRequest(true,false,true,true,true,true)&&!CanRequest(true,true,true,true,false,true),"revision/capability");
        var req=Request("id",7,new{name="한글 초안"},true);Check(Number(req,"expected_revision")==7&&Text(Get(req,"payload"),"name")=="한글 초안"&&Text(req,"request_id").Length==32,"draft/envelope");
    }
}
