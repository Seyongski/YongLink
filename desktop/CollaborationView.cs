using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly CollaborationStore collaborationStore=new();
    CollaborationStore.Plan? collaboration;
    readonly ComboBox writerPicker=new(),reviewerPicker=new();
    readonly TextBox collaborationRequest=new(),collaborationOutput=new();
    readonly TextBlock collaborationState=new();
    readonly Button collaborationNew=new(),collaborationOpen=new(),collaborationNext=new(),collaborationCancel=new();
    bool collaborationActive;
    string collaborationChoicesKey="";
    FrameworkElement BuildCollaboration(){
        StyleBox(collaborationRequest,true);collaborationRequest.Height=100;collaborationRequest.MaxLength=2500;
        StyleBox(collaborationOutput,true);collaborationOutput.Height=260;collaborationOutput.IsReadOnly=true;
        StyleButton(collaborationNew,"새 협업 계획",true);collaborationNew.Click+=(_,_)=>NewCollaboration();
        StyleButton(collaborationOpen,"저장 협업 열기");collaborationOpen.Click+=(_,_)=>OpenCollaboration();
        StyleButton(collaborationNext,"다음 단계 확인 및 실행",true);collaborationNext.Click+=async(_,_)=>await NextCollaboration();
        StyleButton(collaborationCancel,"현재 단계 취소");collaborationCancel.Click+=async(_,_)=>await CancelTask();
        writerPicker.SelectionChanged+=(_,_)=>UpdateCollaborationControls();reviewerPicker.SelectionChanged+=(_,_)=>UpdateCollaborationControls();
        return Card(Scroll(Stack(Label("멀티 AI 협업",23),Label("작성 → 독립 교차 검수 → 최종 수정 · 단계별 승인",12,"muted"),
            Label("작성 및 최종 수정 AI"),writerPicker,Label("교차 검수 AI (다른 공급자)"),reviewerPicker,
            Label("요청 (최대 2,500자)"),collaborationRequest,
            Label("텍스트 중심 검수 · 각 단계의 전송 내용 확인 · 파일 수정/자동 재시도 없음",11,"muted"),
            collaborationNew,collaborationOpen,collaborationState,collaborationNext,collaborationCancel,collaborationOutput)));
    }
    List<AgentChoice> CollaborationChoices(){
        var list=new List<AgentChoice>();
        foreach(var id in LinkedIds()){
            if(!accounts.TryGetValue(id,out var account)||!catalogs.TryGetValue(id,out var items))continue;
            foreach(var item in items){
                var a=new AgentChoice(id,account,item.Id==""?null:item.Id,ProviderName(id)+" / "+item.Name);
                if(AgentReady(a))list.Add(a);
            }
        }
        return list;
    }
    void UpdateCollaborationControls(){
        if(!pages.ContainsKey("AI 협업"))return;
        var choices=CollaborationChoices();
        string key=string.Join("|",choices.Select(x=>x.Provider+"/"+x.Account+"/"+x.Model+"/"+x.Label));
        if(key!=collaborationChoicesKey){
            collaborationChoicesKey=key;var w=writerPicker.SelectedItem as AgentChoice;var r=reviewerPicker.SelectedItem as AgentChoice;
            writerPicker.ItemsSource=choices;reviewerPicker.ItemsSource=choices;
            writerPicker.SelectedItem=choices.FirstOrDefault(x=>x==w)??choices.FirstOrDefault();
            reviewerPicker.SelectedItem=choices.FirstOrDefault(x=>x==r)??choices.FirstOrDefault(x=>x.Provider!=(writerPicker.SelectedItem as AgentChoice)?.Provider);
        }
        bool ready=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy;
        writerPicker.IsEnabled=reviewerPicker.IsEnabled=collaborationRequest.IsEnabled=ready;
        collaborationNew.IsEnabled=ready&&writerPicker.SelectedItem is AgentChoice a&&reviewerPicker.SelectedItem is AgentChoice b&&a.Provider!=b.Provider;
        collaborationOpen.IsEnabled=ready;collaborationCancel.IsEnabled=collaborationActive&&working;
        collaborationNext.IsEnabled=ready&&collaboration!=null&&CollaborationStore.Next(collaboration)>=0;
        if(collaboration==null)collaborationState.Text="연결된 다른 공급자 두 개를 선택하세요.";
        else collaborationState.Text=string.Join("  →  ",collaboration.Steps.Select(s=>s.Role+" ["+s.Status+"]"));
    }
    static CollaborationStore.Agent Stored(AgentChoice a)=>new(a.Provider,a.Account,a.Model,a.Label);
    static AgentChoice Choice(CollaborationStore.Agent a)=>new(a.Provider,a.Account,a.Model,a.Label);
    void RenderCollaboration(){
        if(collaboration==null)return;
        collaborationOutput.Text=string.Join("\n\n",collaboration.Steps.Select(s=>s.Role+" · "+s.Agent.Label+" · "+s.Status+" · 시도 "+s.Attempts+"회"+(string.IsNullOrEmpty(s.UsageId)?"":" · 사용량 이력 "+s.UsageId)+"\n"+s.Text));
        UpdateCollaborationControls();
    }
    void NewCollaboration(){
        if(working||refreshing||bridge.Running||writerPicker.SelectedItem is not AgentChoice a||reviewerPicker.SelectedItem is not AgentChoice b)return;
        try{
            var next=CollaborationStore.Create(collaborationRequest.Text,Stored(a),Stored(b));collaborationStore.Save(next);collaboration=next;RenderCollaboration();status.Text="협업 계획 저장 · AI 요청 없음";
        }catch(Exception){status.Text="서로 다른 공급자와 유효한 요청을 선택하세요.";}
    }
    void OpenCollaboration(){
        if(working||refreshing||bridge.Running)return;
        var plans=collaborationStore.List();if(plans.Count==0){status.Text="저장 협업 없음";return;}
        var list=new ListBox{ItemsSource=plans.Select(p=>p.Updated.ToLocalTime().ToString("MM-dd HH:mm")+" · "+p.Request[..Math.Min(45,p.Request.Length)]).ToList(),SelectedIndex=0,Height=200};
        var dialog=new Window{Title="저장 협업",Owner=this,Width=480,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        int index=-1;dialog.Content=Card(Stack(list,Btn("열기",()=>{index=list.SelectedIndex;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(index<0)return;
        try{collaboration=collaborationStore.Recover(plans[index]);collaborationRequest.Text=collaboration.Request;RenderCollaboration();status.Text="저장 협업 복원 · 자동 실행 없음";}catch(Exception){status.Text="저장 협업 복원 실패";}
    }
    async Task NextCollaboration(){
        if(working||refreshing||bridge.Running||collaboration==null)return;
        int i=CollaborationStore.Next(collaboration);if(i<0)return;
        var step=collaboration.Steps[i];var a=Choice(step.Agent);
        if(!AgentReady(a)){status.Text="계획에 저장된 동일 공급자·계정·모델 연결 필요";return;}
        string payload;
        try{payload=CollaborationStore.Prompt(collaboration);}catch(Exception){status.Text="전달 문맥이 너무 길거나 중단 상태입니다. 저장 협업을 다시 열거나 짧은 계획을 만드세요.";return;}
        var preview=new TextBox{Text=payload,IsReadOnly=true,Height=300};StyleBox(preview,true);
        var dialog=new Window{Title="협업 전송 승인",Owner=this,Width=620,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool approved=false;dialog.Content=Card(Stack(Label(step.Role+" · "+a.Label,18),Label("아래 전체 텍스트가 선택 공급자에게 전송됩니다. 이전 AI 응답이 포함될 수 있으며 사용량이 발생합니다. 실패 후 재실행은 새 요청입니다.",12,"muted"),preview,Btn("이 단계 전송 승인",()=>{approved=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(!approved||!AgentReady(a))return;
        string? folder=null;string outcome="interrupted",text="";string? usageId=null;
        try{
            collaboration=collaborationStore.Begin(collaboration);
            folder=Path.Combine(Path.GetTempPath(),"YongLink-collab-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
            collaborationActive=true;SetBusy(true);RenderCollaboration();
            using var c=new CancellationTokenSource();chatCancel=c;
            var result=await ExecuteAgent(a,payload,folder,x=>{text=x;collaborationOutput.Text=step.Role+" · "+a.Label+"\n"+x;collaborationOutput.ScrollToEnd();},c.Token);
            outcome=result.Status;text=result.Text;usageId=result.UsageId;
        }catch(Exception){status.Text="협업 단계 실패 · 자동 재시도 없음";}
        finally{
            chatCancel=null;
            try{if(collaboration!=null&&CollaborationStore.Next(collaboration)>=0&&collaboration.Steps[CollaborationStore.Next(collaboration)].Status=="running")collaboration=collaborationStore.Finish(collaboration,outcome,text,usageId);}catch(Exception){status.Text="협업 결과 저장 실패 · 중단 상태 확인";}
            // Only remove our own empty temporary directory; never delete arbitrary generated files.
            if(folder!=null)try{Directory.Delete(folder,false);}catch(IOException){}catch(UnauthorizedAccessException){}
            collaborationActive=false;SetBusy(false);RenderCollaboration();await History();
        }
    }
}
