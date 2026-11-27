using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    internal void OpenChatGptConnection()=>Navigate("AI 연결");
    readonly ChatGptService chatGpt=new();
    ChatGptService.Profile? chatProfile;
    CancellationTokenSource? chatCancel;
    readonly TextBlock chatConnectionStatus=new();
    readonly Button chatToggle=new();
    bool chatAuthBusy;
    string? savedChatSlot;
    sealed record ProfileChoice(ChatGptService.Profile Profile){
        public override string ToString()=>Profile.Label+" · "+ChatGptService.Slot(Profile)[5..13];
    }
    FrameworkElement BuildChatGptConnection(){
        var row=new DockPanel{LastChildFill=true};
        StyleButton(chatToggle,"연결",true);
        chatToggle.Click+=async(_,_)=>await ToggleChatGpt();
        DockPanel.SetDock(chatToggle,Dock.Right);chatToggle.VerticalAlignment=VerticalAlignment.Center;row.Children.Add(chatToggle);
        row.Children.Add(ProviderLogo("chatgpt"));
        chatConnectionStatus.TextWrapping=TextWrapping.Wrap;chatConnectionStatus.FontSize=11;
        row.Children.Add(Stack(Label("ChatGPT",17),Label("OpenAI · 공식 Sign in with ChatGPT · CLI 불필요",11,"muted"),chatConnectionStatus));
        UpdateChatButtons();
        return ProviderCard(row);
    }
    void UpdateChatButtons(){
        bool on=linked.Contains("chatgpt");
        chatToggle.Content=chatAuthBusy?"로그인 취소":on?"연결 해제":"연결";
        chatToggle.Background=B(on||chatAuthBusy?"background":"primary");
        chatToggle.IsEnabled=chatAuthBusy||(!working&&!refreshing&&!bridge.Running&&!detectingCli);
        chatConnectionStatus.Text=chatAuthBusy?"● 인증 진행 중":on?"● 연결됨":"미연결";
        chatConnectionStatus.Foreground=B(chatAuthBusy?"warning":on?"success":"muted");
        chatToggle.ToolTip=on&&chatProfile!=null?chatProfile.Label+" · "+catalogs.GetValueOrDefault("chatgpt",new()).Count+"개 모델":null;
    }
    Window AccountDialog(IReadOnlyList<ChatGptService.Profile> profiles,Action<ChatGptService.Profile?> connect,Action<ChatGptService.Profile> logout){
        var dialog=new Window{Title="ChatGPT 계정 선택",Owner=this,Width=460,SizeToContent=SizeToContent.Height,MaxHeight=SystemParameters.WorkArea.Height-50,ResizeMode=ResizeMode.NoResize,WindowStartupLocation=WindowStartupLocation.CenterOwner,ShowInTaskbar=false,Background=B("background"),Foreground=B("text"),FontFamily=FontFamily,FontSize=13};
        var list=new ComboBox{ItemsSource=profiles.Select(p=>new ProfileChoice(p)).ToList(),SelectedIndex=profiles.Count>0?0:-1,Margin=new Thickness(3,6,3,8)};
        var resume=Btn("선택 계정으로 연결",()=>{if(list.SelectedItem is ProfileChoice item){connect(item.Profile);dialog.Close();}},true);
        var revoke=Btn("선택 계정 로그아웃",()=>{if(list.SelectedItem is ProfileChoice item){logout(item.Profile);dialog.Close();}});
        resume.IsEnabled=revoke.IsEnabled=profiles.Count>0;
        list.SelectionChanged+=(_,_)=>resume.IsEnabled=revoke.IsEnabled=list.SelectedItem!=null;
        var panel=Stack(Label("ChatGPT 연결",21),Label("저장된 계정으로 연결하거나 새 계정으로 로그인하세요.",12,"muted"));
        if(profiles.Count>0){panel.Children.Add(Label("저장된 계정",12));panel.Children.Add(list);panel.Children.Add(resume);panel.Children.Add(revoke);}
        else panel.Children.Add(Label("저장된 계정이 없습니다.",12,"muted"));
        panel.Children.Add(new Border{Height=1,Background=B("border"),Margin=new Thickness(0,8,0,8)});
        panel.Children.Add(Btn("새 ChatGPT 계정 로그인",()=>{connect(null);dialog.Close();},profiles.Count==0));
        panel.Children.Add(Label("공식 브라우저에서 인증 및 동의합니다. API 키 과금으로 전환하지 않습니다.",11,"muted"));
        var close=Btn("취소",()=>dialog.Close());close.IsCancel=true;panel.Children.Add(close);
        dialog.Content=Card(Scroll(panel));return dialog;
    }
    async Task ToggleChatGpt(){
        if(chatAuthBusy){chatCancel?.Cancel();return;}
        if(working||refreshing||bridge.Running||detectingCli)return;
        if(linked.Contains("chatgpt")){
            DisconnectChatGpt();status.Text="ChatGPT 연결 해제 · 저장된 계정은 유지됩니다.";await History();return;
        }
        bool chosen=false;ChatGptService.Profile? selected=null,logout=null;
        var dialog=AccountDialog(chatGpt.Profiles(),p=>{chosen=true;selected=p;},p=>logout=p);
        dialog.ShowDialog();
        if(logout!=null){await LogoutChatGpt(logout);return;}
        if(chosen)await ConnectChatGpt(selected);
    }
    void DisconnectChatGpt(){
        chatProfile=null;savedChatSlot=null;linked.Remove("chatgpt");accounts.Remove("chatgpt");catalogs.Remove("chatgpt");modelDrafts.Remove("chatgpt");
        ClearReport();UpdateProviderSelection();quotaDirty=true;RenderQuotas();SaveSettings();SetBusy(false);
    }
    async Task RestoreChatGpt(bool restoreSingle=false){
        if(testing)return;
        var profiles=chatGpt.Profiles();
        var selected=profiles.FirstOrDefault(p=>ChatGptService.Slot(p)==savedChatSlot&&p.Refresh!="");
        if(selected==null&&restoreSingle&&profiles.Count(p=>p.Refresh!="")==1)selected=profiles.Single(p=>p.Refresh!="");
        if(selected==null)return;
        refreshing=true;SetBusy(false);
        try{using var c=new CancellationTokenSource(TimeSpan.FromSeconds(40));var models=await chatGpt.Models(selected,c.Token);ActivateChatGpt(selected,models);}
        catch(Exception){savedChatSlot=null;SaveSettings();status.Text="ChatGPT 저장 세션 재연결 필요";}
        finally{refreshing=false;SetBusy(false);}
    }
    async Task ConnectChatGpt(ChatGptService.Profile? selected){
        if(working||refreshing||bridge.Running||chatAuthBusy)return;
        if(selected==null||selected.Refresh==""){
            if(MessageBox.Show(this,"OpenAI 공식 브라우저 로그인과 구독 사용 동의를 진행합니다.\n일반 API 과금 전환 없음.","ChatGPT 연결",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        }
        chatAuthBusy=true;refreshing=true;SetBusy(false);
        using var c=new CancellationTokenSource(TimeSpan.FromMinutes(5));chatCancel=c;
        try{
            ChatGptService.Profile? p=null;
            if(selected!=null&&selected.Refresh!=""){
                try{var available=await chatGpt.Models(selected,c.Token);ActivateChatGpt(selected,available);p=selected;}
                catch(ChatGptService.SafeError){status.Text="저장 세션 재인증 필요";}
            }
            if(p==null){status.Text="공식 브라우저에서 로그인 및 동의하세요.";
            p=await chatGpt.SignIn(selected,c.Token);
            status.Text="공식 계정 검증 완료 · 모델 조회 중";
            var models=await chatGpt.Models(p,c.Token);ActivateChatGpt(p,models);}
        }catch(OperationCanceledException){status.Text="로그인 취소 또는 시간 초과";}
        catch(ChatGptService.SafeError e){status.Text=e.Message;}
        catch(Exception){status.Text="공식 로그인 또는 모델 조회 실패";}
        finally{chatCancel=null;chatAuthBusy=false;refreshing=false;SetBusy(false);}
        if(chatProfile!=null)await History();
    }
    void ActivateChatGpt(ChatGptService.Profile p,List<ChatGptService.Choice> models){
        chatProfile=p;accounts["chatgpt"]=ChatGptService.Slot(p);linked.Add("chatgpt");
        catalogs["chatgpt"]=models.Select(m=>new ModelItem(m.Id,m.Name)).ToList();modelDrafts.Remove("chatgpt");ClearReport();UpdateProviderSelection();provider.SelectedItem="chatgpt";
        savedChatSlot=ChatGptService.Slot(p);SaveSettings();
        quotaDirty=true;RenderQuotas();status.Text="ChatGPT 연결 완료 · 공식 모델 "+models.Count+"개";
    }
    async Task LogoutChatGpt(ChatGptService.Profile p){
        if(working||refreshing||bridge.Running||chatAuthBusy)return;
        if(MessageBox.Show(this,"선택한 ChatGPT 계정의 YongLink 세션을 철회하고 저장된 토큰을 제거할까요?","ChatGPT 로그아웃",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        refreshing=true;SetBusy(false);
        try{
            using var c=new CancellationTokenSource(TimeSpan.FromSeconds(40));bool ok=await chatGpt.SignOut(p,c.Token);
            if(chatProfile!=null&&ChatGptService.Slot(chatProfile)==ChatGptService.Slot(p))DisconnectChatGpt();
            status.Text=ok?"로그아웃 완료":"로컬 토큰 삭제 완료 · 원격 철회 미확인 (ChatGPT 설정에서 연결 해제 확인)";
            quotaDirty=true;RenderQuotas();
        }catch(Exception){status.Text="로그아웃 처리 실패";}
        finally{refreshing=false;SetBusy(false);}
        await History();
    }
    async Task LoadChatModels(){
        if(chatProfile==null||working||refreshing||bridge.Running)return;
        refreshing=true;SetBusy(false);
        try{using var c=new CancellationTokenSource(TimeSpan.FromSeconds(40));var list=await chatGpt.Models(chatProfile,c.Token);catalogs["chatgpt"]=list.Select(m=>new ModelItem(m.Id,m.Name)).ToList();UpdateModels();status.Text="ChatGPT 공식 모델 "+list.Count+"개 조회";}
        catch(Exception){status.Text="ChatGPT 모델 조회 실패 · 재인증 확인";}
        finally{refreshing=false;SetBusy(false);}
    }
    async Task RunChatGpt(string input,string? mid){
        if(chatProfile==null||mid==null||!catalogs.GetValueOrDefault("chatgpt",new()).Any(m=>m.Id==mid)){status.Text="ChatGPT 계정 및 모델을 선택하세요.";return;}
        if(!PrepareConversation("chatgpt",input,out var context,out var candidate))return;
        if(MessageBox.Show(this,$"ChatGPT / {mid}\n현재 계정의 구독 사용량이 차감될 수 있습니다.\n{ContextNotice(context)}\n텍스트 요청 1회를 실행할까요? (로컬 파일/도구 전송 없음)","실행 승인",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        if(!StartConversation(candidate,input))return;
        var p=chatProfile;SetBusy(true);answer="";liveAnswer.Text="응답 대기 중…";liveAnswer.Visibility=Visibility.Visible;Append("나 · "+input);prompt.Clear();
        using var c=new CancellationTokenSource(TimeSpan.FromMinutes(3));chatCancel=c;var started=DateTimeOffset.UtcNow;
        ChatGptService.Result result=new("failed",new(),null);
        try{result=await chatGpt.Run(p,mid,context.Prompt,x=>{answer+=x;if(answer.Length>65536)answer=answer[^65536..];liveAnswer.Text=answer.Length>3000?answer[^3000..]:answer;},c.Token);status.Text=result.Error??"ChatGPT 공식 응답 완료";}
        catch(OperationCanceledException){result=new("cancelled",new(),null);status.Text="ChatGPT 요청 중단 · 사용량은 이미 발생했을 수 있음";}
        catch(ChatGptService.SafeError e){status.Text=e.Message;}
        catch(Exception){status.Text="ChatGPT 공식 응답 실패";}
        finally{
            chatCancel=null;FinishConversation(result.Status);if(answer.Length>0)Append("ChatGPT · "+answer);liveAnswer.Text="";liveAnswer.Visibility=Visibility.Collapsed;
            try{
                await bridge.CallAsync(new{version=1,action="record_chatgpt",account=ChatGptService.Slot(p),model=mid,started_at=started.ToString("O"),status=result.Status,tokens=result.Tokens},e=>{
                    if(Str(e,"type")=="report")ShowReport(Prop(e,"job"));
                });
            }catch(Exception){status.Text="ChatGPT 응답 결과의 로컬 사용량 기록 실패";}
            SetBusy(false);await History();
        }
    }
}
