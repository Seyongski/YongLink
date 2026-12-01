using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    sealed record T017Row(string Id,string Sha,string State,string Stage,string Attempt,string Usage){
        public override string ToString()=>State+" · "+Stage+" · "+Attempt+"회 · "+Id+(string.IsNullOrEmpty(Usage)?"":" · usage "+Usage);
    }
    readonly ListBox t017Rows=new(){MinHeight=120,MaxHeight=300};
    readonly TextBox t017Draft=new(){AcceptsReturn=true,TextWrapping=TextWrapping.Wrap,MinHeight=100,MaxLength=8000,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
    readonly TextBox t017Output=new(){IsReadOnly=true,TextWrapping=TextWrapping.Wrap,MinHeight=100,MaxHeight=300,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
    readonly TextBlock t017Notice=new(){TextWrapping=TextWrapping.Wrap};
    string? t017Active;
    bool t017Busy;
    T017QueueReference? t017PendingRegistration;
    FrameworkElement BuildT017Queue(){
        return Card(Scroll(Stack(Label("실행 대기열",22),
            Label("채팅에서 선택한 Codex / Antigravity 계정·모델 및 설정의 작업 폴더 사용. 독립 요청만 저장하며 자동 실행하지 않습니다.",12,"muted"),
            t017Draft,Btn("현재 선택으로 대기열 등록",async()=>await T017Action("queue_enqueue"),true),
            Btn("대기열 새로고침",async()=>await T017Action("queue_list")),t017Rows,
            Btn("선택 요청 확인 및 실행",async()=>await T017Action("queue_dispatch"),true),
            Btn("선택 작업 취소",async()=>await T017Cancel()),
            Btn("중단 작업 상태 복구",async()=>await T017Action("queue_recover")),
            Btn("선택 작업 다시 대기",async()=>await T017Action("queue_retry")),
            t017Notice,t017Output)));
    }
    bool T017Ready()=>!t017Busy&&!working&&!refreshing&&!bridge.Running&&!mobileApproving&&!mobileChanging&&!chatAuthBusy&&!detectingCli;
    static T017Row T017Parse(JsonElement row)=>new(Str(row,"id"),Str(row,"request_sha256"),Str(row,"state"),Str(row,"stage"),
        Prop(row,"attempt").ToString(),Str(row,"usage_id"));
    async Task T017List(){
        string? selected=(t017Rows.SelectedItem as T017Row)?.Id;
        await bridge.CallAsync(new{version=1,action="queue_list"},e=>{
            if(Str(e,"type")!="queue_list")return;
            var rows=Prop(e,"items").EnumerateArray().Select(T017Parse).ToList();
            t017Rows.ItemsSource=rows;t017Rows.SelectedItem=rows.FirstOrDefault(r=>r.Id==selected);
        });
    }
    async Task<string> T017Preview(T017Request q){
        string sha="";
        await bridge.CallAsync(new{version=1,action="queue_preview",request=q},e=>{if(Str(e,"type")=="queue_preview")sha=Str(e,"sha256");});
        if(sha.Length!=64||sha.Any(c=>!Uri.IsHexDigit(c)))throw new InvalidDataException("Queue digest missing");
        return sha;
    }
    bool T017Approve(T017Request q,string title,string note){
        // Exact immutable payload in a read-only scrollable preview; closing is denial.
        var dialog=new Window{Title=title,Owner=this,Width=620,Height=540,WindowStartupLocation=WindowStartupLocation.CenterOwner,
            ShowInTaskbar=false,Background=B("background"),Foreground=B("text"),FontFamily=FontFamily};
        bool accepted=false;
        var preview=new TextBox{IsReadOnly=true,TextWrapping=TextWrapping.Wrap,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Height=300,
            Text=$"공급자: {q.provider}\n계정 슬롯: {q.account}\n모델: {q.model??"기본 모델"}\n폴더: {q.workspace}\n제한: {q.timeout}초\n\n{q.prompt}"};
        var approve=Btn("명시 승인",()=>{accepted=true;dialog.Close();},true);
        var deny=Btn("취소",()=>dialog.Close());deny.IsCancel=true;
        dialog.Content=Card(Stack(Label(title,20),Label(note,12,"muted"),preview,approve,deny));
        dialog.ShowDialog();return accepted;
    }
    bool T017Scope(T017Request q)=>AgentReady(new(q.provider,q.account,q.model,q.provider))&&Directory.Exists(q.workspace)&&
        StringComparer.OrdinalIgnoreCase.Equals(Path.GetFullPath(q.workspace),Path.GetFullPath(workspace.Text.Trim()));
    async Task T017Action(string action){
        if(!T017Ready()){t017Notice.Text="다른 작업이 종료된 뒤 실행하세요.";return;}
        t017Busy=true;SetBusy(true);
        try{
            if(action=="queue_list"){await T017List();t017Notice.Text="대기열 조회 완료";return;}
            var selected=t017Rows.SelectedItem as T017Row;
            var store=conversationStore.QueueReferences();
            if(action=="queue_enqueue"){
                string providerId=SelectedProvider();
                if(providerId is not ("codex" or "antigravity-cli")||!accounts.TryGetValue(providerId,out var account))
                    throw new InvalidOperationException("Queue provider");
                var q=new T017Request(providerId,account,SelectedModel(),t017Draft.Text,Path.GetFullPath(workspace.Text.Trim()),120);
                if(!T017Scope(q))throw new InvalidOperationException("Queue scope");
                string sha=await T017Preview(q);
                if(!T017Approve(q,"대기열 등록 승인","이 PC에 암호화 저장합니다. 지금 공급자에 전송하지 않습니다.")||!T017Scope(q))return;
                // Keep the same reference after uncertain acknowledgement; never
                // silently generate a second job for an identical approved request.
                var reference=t017PendingRegistration;
                if(reference==null||reference.Sha!=sha||reference.Request!=q)
                    reference=store.Save(q,sha);
                t017PendingRegistration=reference;
                await bridge.CallAsync(new{version=1,action,job_id=reference.Id,request_ref=reference.Id,request_sha256=sha,approved=true,request=q},_=>{});
                t017PendingRegistration=null;t017Draft.Clear();t017Notice.Text="등록 완료 · 실행은 별도 승인";
            }else{
                if(selected==null){t017Notice.Text="작업을 선택하세요.";return;}
                if(action=="queue_recover"){
                    if(ThemedDialog(this,"중단된 실행 상태를 확인합니다. 실제 종료 및 사용량이 확인되는 경우만 정리하며 자동 재실행하지 않습니다.","복구 승인",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
                    await bridge.CallAsync(new{version=1,action,job_id=selected.Id,approved=true},_=>{});
                    t017Notice.Text="복구 상태 확인 완료 · 자동 실행 없음";
                }else{
                    if(action=="queue_dispatch"&&selected.State!="queued"){t017Notice.Text="대기 상태만 실행할 수 있습니다.";return;}
                    if(action=="queue_retry"&&selected.State is not ("failed" or "cancelled" or "interrupted")){t017Notice.Text="재대기할 수 없는 상태입니다.";return;}
                    var q=store.Read(selected.Id,selected.Sha).Request;
                    if(!T017Scope(q)||await T017Preview(q)!=selected.Sha)throw new InvalidDataException("Stale approval");
                    if(!T017Approve(q,action=="queue_retry"?"재대기 승인":"실행 승인","현재 공식 CLI 인증 계정의 사용량이 차감될 수 있습니다. 읽기 전용/Plan 범위. 재실행은 중복 사용량이 발생할 수 있습니다."))return;
                    // Re-read encrypted reference after dialog, and check current account/model/workspace again.
                    if(store.Read(selected.Id,selected.Sha).Request!=q||!T017Scope(q))throw new InvalidDataException("Request changed");
                    if(action=="queue_retry"){
                        await bridge.CallAsync(new{version=1,action,job_id=selected.Id,request_ref=selected.Id,request_sha256=selected.Sha,approved=true,request=q},_=>{});
                        t017Notice.Text="재대기 완료 · 새 실행 승인 필요";
                    }else{
                        t017Output.Clear();t017Active=selected.Id;
                        using var c=new CancellationTokenSource();chatCancel=c;
                        try{
                            var result=await ExecuteAgent(new(q.provider,q.account,q.model,q.provider),q.prompt,q.workspace,
                                x=>t017Output.Text=x,c.Token,new T017Dispatch(selected.Id,selected.Sha));
                            t017Notice.Text="실행 결과: "+result.Status+" · 대기열 상태 확인";
                        }finally{chatCancel=null;t017Active=null;}
                    }
                }
            }
            await T017List();
        }catch(Exception){t017Notice.Text="요청 또는 복구 차단 · 암호화 참조/계정/폴더/실행 기록을 확인하세요. 자동 재실행 없음";}
        finally{t017Busy=false;SetBusy(false);}
    }
    async Task T017Cancel(){
        if(t017Active!=null){
            string id=t017Active;chatCancel?.Cancel();
            // Separate short-lived control bridge; durable cancel survives quiet streams.
            try{
                var control=new Bridge{Python=bridge.Python,Agy=bridge.Agy};
                await control.CallAsync(new{version=1,action="queue_cancel",job_id=id},_=>{});
                t017Notice.Text="취소 요청 기록 · 최종화 대기";
            }catch(Exception){t017Notice.Text="취소 신호 전송 · 대기열 기록 확인 필요";}
            return;
        }
        if(!T017Ready()||t017Rows.SelectedItem is not T017Row row)return;
        t017Busy=true;SetBusy(true);
        try{
            await bridge.CallAsync(new{version=1,action="queue_cancel",job_id=row.Id},_=>{});
            await T017List();t017Notice.Text="취소 상태 확인";
        }catch(Exception){t017Notice.Text="취소 기록 확인 필요";}
        finally{t017Busy=false;SetBusy(false);}
    }
}
