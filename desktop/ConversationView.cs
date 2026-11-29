using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly ConversationStore conversationStore=new();
    ConversationStore.Session? conversation;
    readonly TextBlock conversationStatus=new();
    readonly Button newConversation=new(),openConversation=new(),resumeConversation=new();
    sealed record ConversationChoice(ConversationStore.Session Session){
        public override string ToString()=>Session.Updated.ToLocalTime().ToString("MM-dd HH:mm")+" · "+Session.Title;
    }
    string ConversationWorkspace(string id)=>id is "chatgpt" or "gemini-cli" or "claude-code"?"text-only":Path.GetFullPath(workspace.Text.Trim());
    bool ConversationScope(string id)=>conversation!=null&&accounts.TryGetValue(id,out var account)&&ConversationStore.Matches(conversation,id,account,ConversationWorkspace(id));
    FrameworkElement BuildConversationBar(){
        StyleButton(newConversation,"새 대화");newConversation.Click+=(_,_)=>NewConversation();
        StyleButton(openConversation,"저장 대화");openConversation.Click+=(_,_)=>OpenConversation();
        StyleButton(resumeConversation,"중단 요청 복원");resumeConversation.Click+=(_,_)=>RestoreInterrupted();
        conversationStatus.Foreground=B("muted");conversationStatus.FontSize=11;conversationStatus.TextWrapping=TextWrapping.Wrap;
        var buttons=new WrapPanel();buttons.Children.Add(newConversation);buttons.Children.Add(openConversation);buttons.Children.Add(resumeConversation);
        return Stack(buttons,conversationStatus);
    }
    void UpdateConversationControls(){
        bool ready=!working&&!refreshing&&!bridge.Running&&!chatAuthBusy&&!detectingCli;
        bool valid=CanUse(SelectedProvider());
        newConversation.IsEnabled=ready;openConversation.IsEnabled=ready&&valid;
        bool same=false;try{same=valid&&ConversationScope(SelectedProvider());}catch(Exception){}
        resumeConversation.IsEnabled=ready&&same&&conversation?.Turns.LastOrDefault()?.Status is "pending" or "failed" or "cancelled" or "interrupted";
        conversationStatus.Text=conversation==null?"새 대화 · 전송한 대화는 이 PC에 암호화 저장":same?"저장 대화 · "+conversation.Title+" · 최근 완료 문맥만 전송":"다른 공급자/계정/폴더 · 새 대화에서 전송됩니다.";
    }
    void NewConversation(){
        if(working||refreshing||bridge.Running)return;
        if(!string.IsNullOrWhiteSpace(prompt.Text)&&MessageBox.Show(this,"입력 중인 초안을 지우고 새 대화를 시작할까요? 저장된 대화는 유지됩니다.","새 대화",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
        conversation=null;transcript.Text="새 대화 · 이전 문맥을 전송하지 않습니다.";prompt.Clear();UpdateConversationControls();Navigate("채팅");prompt.Focus();
    }
    void OpenConversation(){
        if(working||refreshing||bridge.Running)return;
        string id=SelectedProvider();if(!CanUse(id)||!accounts.TryGetValue(id,out var account))return;
        try{
            var sessions=conversationStore.List(id,account,ConversationWorkspace(id));
            if(sessions.Count==0){status.Text="현재 공급자·계정·작업 폴더의 저장 대화 없음";return;}
            var dialog=new Window{Title="저장 대화",Owner=this,Width=490,Height=360,WindowStartupLocation=WindowStartupLocation.CenterOwner,ShowInTaskbar=false,Background=B("background"),Foreground=B("text"),FontFamily=FontFamily};
            var list=new ListBox{ItemsSource=sessions.Select(s=>new ConversationChoice(s)).ToList(),SelectedIndex=0,Height=205,Background=B("background"),Foreground=B("text")};
            ConversationStore.Session? chosen=null;var open=Btn("선택 대화 열기",()=>{if(list.SelectedItem is ConversationChoice x){chosen=x.Session;dialog.Close();}},true);
            dialog.Content=Card(Stack(Label("저장 대화",20),Label("현재 공급자 · 계정 · 작업 폴더만 표시",11,"muted"),list,open,Btn("취소",()=>dialog.Close())));
            dialog.ShowDialog();if(chosen==null)return;
            if(!string.IsNullOrWhiteSpace(prompt.Text)&&MessageBox.Show(this,"현재 입력 중인 초안을 지우고 저장 대화를 열까요?","대화 열기",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
            conversation=chosen;prompt.Clear();RenderConversation();UpdateConversationControls();status.Text="저장 대화 열기 완료 · 자동 요청 없음";
        }catch(Exception){status.Text="저장 대화 읽기 실패";}
    }
    void RenderConversation(){
        if(conversation==null)return;
        transcript.Text="저장 대화 · "+conversation.Title;
        foreach(var t in conversation.Turns.TakeLast(100)){
            Append("나 · "+t.Request);
            if(t.Answer.Length>0)Append(ProviderName(conversation.Provider)+" · "+t.Answer);
            if(t.Status!="completed")Append("[작업 상태: "+t.Status+" · 문맥 자동 포함 안 함]");
        }
    }
    void RestoreInterrupted(){
        if(working||refreshing||bridge.Running||conversation==null)return;
        try{if(!ConversationScope(SelectedProvider()))return;}catch(Exception){status.Text="작업 폴더 확인 필요";return;}
        var t=conversation.Turns.LastOrDefault();if(t==null||t.Status=="completed")return;
        if(MessageBox.Show(this,"중단된 요청을 입력창에 복원합니다. 재실행하면 새로운 요청과 사용량이 발생할 수 있습니다. 자동 실행하지 않습니다.","요청 복원",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
        try{
            if(t.Status=="pending")conversation=conversationStore.Finish(conversation,t.Answer,"interrupted");
            prompt.Text=t.Request;prompt.CaretIndex=prompt.Text.Length;RenderConversation();UpdateConversationControls();status.Text="요청 복원 완료 · 직접 실행하세요.";
        }catch(Exception){status.Text="중단 상태 저장 실패";}
    }
    bool PrepareConversation(string id,string input,out ConversationStore.Context context,out ConversationStore.Session candidate){
        context=new(input,0,0);candidate=null!;
        try{
            string account=accounts[id],scope=ConversationWorkspace(id);
            candidate=ConversationScope(id)?conversation!:ConversationStore.Create(id,account,scope);
            if(candidate.Turns.LastOrDefault()?.Status=="pending"){status.Text="중단 요청 복원 후 새 실행을 승인하세요.";return false;}
            context=ConversationStore.Build(candidate,input);return true;
        }catch(Exception){status.Text="대화 범위 또는 저장 상태 확인 실패";return false;}
    }
    bool StartConversation(ConversationStore.Session candidate,string input){
        try{
            bool changed=conversation?.Id!=candidate.Id;conversation=conversationStore.Begin(candidate,input);
            if(changed)transcript.Text="새 대화 · "+ProviderName(candidate.Provider);
            return true;
        }catch(Exception){status.Text="대화 저장 실패 · AI 요청을 보내지 않았습니다.";return false;}
    }
    void FinishConversation(string outcome){
        try{if(conversation!=null)conversation=conversationStore.Finish(conversation,answer,outcome);}
        catch(Exception){status.Text="대화 결과 저장 실패 · 중단 상태를 확인하세요.";}
        UpdateConversationControls();
    }
    static string ContextNotice(ConversationStore.Context c)=>"이 PC에 암호화 저장 · 최근 완료 대화 "+c.Included+"개 전송"+(c.Omitted>0?" (이전 "+c.Omitted+"개 제외)":"");
}
