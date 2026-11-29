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
    bool AgentReady(AgentChoice a){
        if(!CanUse(a.Provider)||!accounts.TryGetValue(a.Provider,out var slot)||slot!=a.Account)return false;
        if(a.Provider=="chatgpt"&&(chatProfile==null||ChatGptService.Slot(chatProfile)!=slot||a.Model==null))return false;
        if(a.Provider=="claude-code"&&(!claudeExecutionReady||a.Model==null))return false;
        if(a.Provider=="gemini-cli"&&(!geminiExecutionReady||a.Model==null))return false;
        return catalogs.TryGetValue(a.Provider,out var list)&&list.Any(x=>x.Id==(a.Model??""));
    }
    async Task<AgentResult> ExecuteAgent(AgentChoice a,string input,string folder,Action<string> onText,CancellationToken ct){
        if(!AgentReady(a))return new("failed","",null);
        string output="",outcome="interrupted";string? usageId=null;long? totalTokens=null;
        void Write(string value){output=value.Length>65536?value[^65536..]:value;onText(output);}
        void Report(JsonElement job){outcome=Str(job,"status","failed");usageId=Str(Prop(job,"usage_report"),"id");var t=Prop(Prop(Prop(job,"usage_report"),"usage"),"tokens");var total=Prop(t,"total_tokens");if(total.ValueKind==JsonValueKind.Number&&total.TryGetInt64(out long n)&&n>=0)totalTokens=n;ShowReport(job);}
        if(ct.IsCancellationRequested)return new("cancelled","",null);
        if(a.Provider=="chatgpt"){
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct);timeout.CancelAfter(TimeSpan.FromMinutes(3));
            var started=DateTimeOffset.UtcNow;ChatGptService.Result result=new("failed",new(),null);
            try{result=await chatGpt.Run(chatProfile!,a.Model!,input,x=>Write(output+x),timeout.Token);status.Text=result.Error??"ChatGPT 공식 응답 완료";}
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
                await bridge.CallAsync(new{version=1,action="run",provider=a.Provider,model=a.Model,prompt=input,workspace=folder,accounts=slots,approved=true,timeout=120},e=>{
                    if(Str(e,"type")=="report"){Report(Prop(e,"job"));return;}
                    if(Str(e,"type")!="execution")return;
                    var ev=Prop(e,"event");
                    switch(Str(ev,"type")){
                        case "status":state.Text=Str(ev,"status");UpdateActivity(state.Text switch{"running"=>"실행 중","completed"=>"완료","failed"=>"실패","cancelled"=>"취소됨",_=>"작업 상태 확인"});status.Text=state.Text;break;
                        case "message":Write(Str(ev,"text"));break;
                        case "text_delta":Write(output+Str(ev,"text"));break;
                        case "progress":status.Text="실행 중 · "+Str(ev,"phase");break;
                    }
                },true);
            }catch(Exception){status.Text="실행 연결 실패 · 작업 이력 확인";outcome="interrupted";}
        }
        return new(outcome is "completed" or "failed" or "cancelled"?outcome:"interrupted",output,usageId,totalTokens);
    }
}
