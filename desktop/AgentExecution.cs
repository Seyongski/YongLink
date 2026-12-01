using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Text.Json;

namespace YongLink;
internal sealed partial class MainWindow
{
    sealed record AgentChoice(string Provider,string Account,string? Model,string Label){public override string ToString()=>Label;}
    sealed record AgentResult(string Status,string Text,string? UsageId,long? TotalTokens=null);
    // LEAD installs one Host dispatcher before enabling Activation.
    // It owns the complete execution + durable settlement, not just a UI gate.
    // Legacy preview behavior is retained until explicitly configured.
    Func<ActivationA03DirectRequest,Action<string>,CancellationToken,Task<ActivationA03DirectResult>>? activationA03Host;
    bool activationA03Configured;
    internal void ConfigureActivationA03Host(Func<ActivationA03DirectRequest,Action<string>,CancellationToken,Task<ActivationA03DirectResult>>? host){
        if(activationA03Configured)throw new InvalidOperationException("Activation Host already configured");
        activationA03Configured=true;activationA03Host=host;
    }
    bool AgentReady(AgentChoice a){
        if(!CanUse(a.Provider)||!accounts.TryGetValue(a.Provider,out var slot)||slot!=a.Account)return false;
        if(a.Provider=="chatgpt"&&(chatProfile==null||ChatGptService.Slot(chatProfile)!=slot||a.Model==null))return false;
        if(a.Provider=="claude-code"&&(!claudeExecutionReady||a.Model==null))return false;
        if(a.Provider=="gemini-cli"&&(!geminiExecutionReady||a.Model==null))return false;
        return catalogs.TryGetValue(a.Provider,out var list)&&list.Any(x=>x.Id==(a.Model??""));
    }
    async Task<AgentResult> ExecuteAgent(AgentChoice a,string input,string folder,Action<string> onText,CancellationToken ct,T017Dispatch? queued=null){
        if(!AgentReady(a)|| (queued!=null&&!activationA03Configured&&a.Provider is not ("codex" or "antigravity-cli")))return new("failed","",null);
        var measurement=BeginJobMeasurement(a);
        AgentResult? result=null;
        var stream=new StreamDisplayCoalescer(onText);
        try{
            result=await ExecuteAgentCore(a,input,folder,value=>{
                if(measurement.FirstText==null&&!string.IsNullOrWhiteSpace(value)){
                    measurement.FirstText=System.Diagnostics.Stopwatch.GetElapsedTime(measurement.Started).TotalMilliseconds;RenderPerformanceJobs();
                }
                stream.Push(value);
            },ct,queued);
            return result;
        }finally{
            try{stream.Flush();}finally{stream.Dispose();}
            measurement.Elapsed=System.Diagnostics.Stopwatch.GetElapsedTime(measurement.Started).TotalMilliseconds;
            measurement.State=result?.Status??"interrupted";measurement.Tokens=result?.TotalTokens;RenderPerformanceJobs();
        }
    }
    static string AppendAgentBounded(string current,string delta){
        if(delta.Length>=65536)return delta.Length==65536?delta:delta[^65536..];
        int keep=Math.Min(current.Length,65536-delta.Length);
        if(keep==0)return delta;
        if(delta.Length==0)return keep==current.Length?current:current[^keep..];
        return string.Create(keep+delta.Length,(current,delta,keep),static (dest,s)=>{
            s.current.AsSpan(s.current.Length-s.keep,s.keep).CopyTo(dest);
            s.delta.AsSpan().CopyTo(dest[s.keep..]);
        });
    }
    static void AgentBoundedAppendSelfTest(){
        string a="",b="";
        var random=new Random(104);
        foreach(int n in new[]{0,1,65535,65536,65537,3,4096,100000,0,12}){
            var delta=new string((char)0xD55C,n);a+=delta;if(a.Length>65536)a=a[^65536..];b=AppendAgentBounded(b,delta);
            if(a!=b)throw new Exception("bounded append edge");
        }
        for(int i=0;i<300;i++){
            string delta=i%5==0?"\U0001F600\uD55C":new string((char)random.Next(0xD7FF,0xE002),random.Next(1,3000));
            if(i%37==0){a=b=delta;continue;}
            a+=delta;if(a.Length>65536)a=a[^65536..];b=AppendAgentBounded(b,delta);
            if(a!=b)throw new Exception("bounded append UTF16 suffix");
        }
    }
    async Task<AgentResult> ExecuteAgentCore(AgentChoice a,string input,string folder,Action<string> onText,CancellationToken ct,T017Dispatch? queued=null){
        if(!AgentReady(a)|| (queued!=null&&!activationA03Configured&&a.Provider is not ("codex" or "antigravity-cli")))return new("failed","",null);
        string output="",outcome="interrupted";string? usageId=null;long? totalTokens=null;
        void Write(string value){output=value.Length>65536?value[^65536..]:value;onText(output);}
        void Report(JsonElement job){outcome=Str(job,"status","failed");usageId=Str(Prop(job,"usage_report"),"id");var t=Prop(Prop(Prop(job,"usage_report"),"usage"),"tokens");var total=Prop(t,"total_tokens");if(total.ValueKind==JsonValueKind.Number&&total.TryGetInt64(out long n)&&n>=0)totalTokens=n;ShowReport(job);}
        if(ct.IsCancellationRequested)return new("cancelled","",null);
        if(activationA03Configured){
            // No fallback to legacy provider or alternate billing on Host failure.
            if(activationA03Host==null||a.Model==null){
                status.Text="중앙 실행 시스템 또는 정확한 모델 확인 필요";
                return new("failed","",null);
            }
            try{
                var request=new ActivationA03DirectRequest(a.Provider,a.Account,a.Model,input,folder,queued==null&&a.Provider=="chatgpt"?180:120,queued?.Id,queued?.Sha);
                if(queued!=null&&queued.Sha!=request.MaterialSha256())return new("failed","",null);
                var receipt=await activationA03Host(request,Write,ct);
                if(!request.Matches(receipt))
                    return new("interrupted",output,null);
                return new(receipt.Settled?receipt.Status:"interrupted",output,receipt.UsageId,receipt.TotalTokens);
            }catch(Exception){
                status.Text="중앙 실행 결과 미확인 · 작업 이력 확인";
                return new("interrupted",output,null);
            }
        }
        if(a.Provider=="chatgpt"){
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct);timeout.CancelAfter(TimeSpan.FromMinutes(3));
            var started=DateTimeOffset.UtcNow;ChatGptService.Result result=new("failed",new(),null);
            try{result=await chatGpt.Run(chatProfile!,a.Model!,input,x=>Write(AppendAgentBounded(output,x)),timeout.Token);status.Text=result.Error??"ChatGPT 공식 응답 완료";}
            catch(OperationCanceledException){result=new(ct.IsCancellationRequested?"cancelled":"failed",new(),null);status.Text="ChatGPT 중단 또는 시간 초과";}
            catch(Exception){status.Text="ChatGPT 공식 응답 실패";}
            try{
                var accounting=new Bridge{Python=bridge.Python,Agy=bridge.Agy};
                await accounting.CallAsync(new{version=1,action="record_chatgpt",account=a.Account,model=a.Model,started_at=started.ToString("O"),status=result.Status,tokens=result.Tokens},e=>{if(Str(e,"type")=="report")Report(Prop(e,"job"));});
            }catch(Exception){status.Text="공식 응답의 사용량 기록 실패";return new("interrupted",output,null);}
            if(outcome!=result.Status)return new("interrupted",output,usageId,totalTokens);
        }else{
            try{
                var slots=new Dictionary<string,string>{{a.Provider,a.Account}};
                // Only the chosen account slot crosses the bridge. Cancel is
                // forwarded on the UI dispatcher; pending requests are never replayed.
                using var registration=ct.Register(()=>Dispatcher.BeginInvoke(new Action(async()=>{if(chatCancel?.Token==ct&&bridge.Running)await bridge.CancelAsync();})));
                object request=queued==null
                    ? new{version=1,action="run",provider=a.Provider,model=a.Model,prompt=input,workspace=folder,accounts=slots,approved=true,timeout=120}
                    : new{version=1,action="queue_dispatch",job_id=queued.Id,request_ref=queued.Id,request_sha256=queued.Sha,approved=true,request=new T017Request(a.Provider,a.Account,a.Model,input,folder,120)};
                bool queueTerminal=false;
                if(ct.IsCancellationRequested)return new("cancelled","",null);
                await bridge.CallAsync(request,e=>{
                    if(Str(e,"type")=="queue_job"){
                        var row=Prop(e,"job");
                        if(queued==null||Str(row,"id")!=queued.Id||Str(row,"request_sha256")!=queued.Sha)throw new InvalidDataException("Queue report mismatch");
                        outcome=Str(row,"state");usageId=Str(row,"usage_id");queueTerminal=true;return;
                    }
                    if(Str(e,"type")=="report"){Report(Prop(e,"job"));return;}
                    if(Str(e,"type")!="execution")return;
                    var ev=Prop(e,"event");
                    switch(Str(ev,"type")){
                        case "status":state.Text=Str(ev,"status");UpdateActivity(state.Text switch{"running"=>"실행 중","completed"=>"완료","failed"=>"실패","cancelled"=>"취소됨",_=>"작업 상태 확인"});status.Text=state.Text;break;
                        case "message":Write(Str(ev,"text"));break;
                        case "text_delta":Write(AppendAgentBounded(output,Str(ev,"text")));break;
                        case "progress":status.Text="실행 중 · "+Str(ev,"phase");break;
                    }
                },true);
                if(queued!=null&&!queueTerminal)outcome="interrupted";
            }catch(Exception){status.Text="실행 연결 실패 · 작업 이력 확인";outcome="interrupted";}
        }
        return new(outcome is "completed" or "failed" or "cancelled"?outcome:"interrupted",output,usageId,totalTokens);
    }
}
