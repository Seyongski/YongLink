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
    readonly ComboBox chatProfiles=new();
    readonly TextBlock chatConnectionStatus=new();
    readonly Button chatSignIn=new(),chatResume=new(),chatSignOut=new(),chatCancelLogin=new();
    readonly Dictionary<string,ChatGptService.Profile> profileChoices=new();
    bool chatAuthBusy;
    sealed record ProfileChoice(string Slot,string Name){public override string ToString()=>Name;}
    FrameworkElement BuildChatGptConnection(){
        var head=new DockPanel();head.Children.Add(ProviderLogo("chatgpt"));
        head.Children.Add(Stack(Label("ChatGPT",17),Label("OpenAI · 공식 Sign in with ChatGPT · CLI 불필요",11,"muted")));
        chatConnectionStatus.Text="미연결 · 구독 사용 동의 필요";chatConnectionStatus.Foreground=B("muted");chatConnectionStatus.TextWrapping=TextWrapping.Wrap;
        StyleButton(chatSignIn,"새 ChatGPT 계정 로그인",true);chatSignIn.Click+=async(_,_)=>await ConnectChatGpt(true);
        StyleButton(chatResume,"선택 계정 연결 / 재인증");chatResume.Click+=async(_,_)=>await ConnectChatGpt(false);
        StyleButton(chatSignOut,"선택 계정 로그아웃");chatSignOut.Click+=async(_,_)=>await LogoutChatGpt();
        StyleButton(chatCancelLogin,"로그인 취소");chatCancelLogin.Click+=(_,_)=>chatCancel?.Cancel();chatCancelLogin.Visibility=Visibility.Collapsed;
        chatProfiles.SelectionChanged+=(_,_)=>UpdateChatButtons();
        if(!testing)LoadChatProfiles();
        return SoftCard(Stack(head,Label("브라우저에서 직접 인증 및 동의합니다. 일반 API 키로 전환하지 않습니다.",11,"muted"),chatProfiles,chatConnectionStatus,chatSignIn,chatResume,chatSignOut,chatCancelLogin));
    }
    void LoadChatProfiles(){
        var selected=(chatProfiles.SelectedItem as ProfileChoice)?.Slot;profileChoices.Clear();
        foreach(var p in chatGpt.Profiles())profileChoices[ChatGptService.Slot(p)]=p;
        var items=profileChoices.Select(x=>new ProfileChoice(x.Key,x.Value.Label+" · "+x.Key[5..13])).ToList();
        chatProfiles.ItemsSource=items;chatProfiles.SelectedItem=items.FirstOrDefault(x=>x.Slot==(chatProfile!=null?ChatGptService.Slot(chatProfile):selected))??items.FirstOrDefault();
        UpdateChatButtons();
    }
    void UpdateChatButtons(){
        bool ready=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy;
        chatSignIn.IsEnabled=ready;chatResume.IsEnabled=ready&&chatProfiles.SelectedItem!=null;chatSignOut.IsEnabled=ready&&chatProfiles.SelectedItem!=null;
        chatProfiles.IsEnabled=ready;chatCancelLogin.Visibility=chatAuthBusy?Visibility.Visible:Visibility.Collapsed;
    }
    ChatGptService.Profile? Picked()=>chatProfiles.SelectedItem is ProfileChoice item?profileChoices.GetValueOrDefault(item.Slot):null;
    async Task ConnectChatGpt(bool newAccount){
        if(working||refreshing||bridge.Running||chatAuthBusy)return;
        var selected=newAccount?null:Picked();if(!newAccount&&selected==null)return;
        if(MessageBox.Show(this,"OpenAI 공식 브라우저 로그인과 구독 사용 동의를 진행합니다.\n계정 모델 목록 조회 후 연결합니다. 일반 API 과금 전환 없음.","ChatGPT 연결",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        chatAuthBusy=true;refreshing=true;SetBusy(false);
        using var c=new CancellationTokenSource(TimeSpan.FromMinutes(5));chatCancel=c;
        try{
            ChatGptService.Profile? p=null;
            if(selected!=null&&selected.Refresh!=""){
                try{var available=await chatGpt.Models(selected,c.Token);ActivateChatGpt(selected,available);p=selected;}
                catch(ChatGptService.SafeError){chatConnectionStatus.Text="저장 세션 재인증 필요";}
            }
            if(p==null){chatConnectionStatus.Text="공식 브라우저에서 로그인 및 동의하세요.";
            p=await chatGpt.SignIn(selected,c.Token);
            chatConnectionStatus.Text="공식 계정 검증 완료 · 모델 조회 중";
            var models=await chatGpt.Models(p,c.Token);ActivateChatGpt(p,models);}
        }catch(OperationCanceledException){chatConnectionStatus.Text="로그인 취소 또는 시간 초과";}
        catch(ChatGptService.SafeError e){chatConnectionStatus.Text=e.Message;}
        catch(Exception){chatConnectionStatus.Text="공식 로그인 또는 모델 조회 실패";}
        finally{chatCancel=null;chatAuthBusy=false;refreshing=false;LoadChatProfiles();SetBusy(false);}
        if(chatProfile!=null)await History();
    }
    void ActivateChatGpt(ChatGptService.Profile p,List<ChatGptService.Choice> models){
        chatProfile=p;accounts["chatgpt"]=ChatGptService.Slot(p);linked.Add("chatgpt");
        catalogs["chatgpt"]=models.Select(m=>new ModelItem(m.Id,m.Name)).ToList();modelDrafts.Remove("chatgpt");ClearReport();UpdateProviderSelection();provider.SelectedItem="chatgpt";
        chatConnectionStatus.Text="● 공식 연결됨 · "+p.Label+" · 모델 "+models.Count+"개";chatConnectionStatus.Foreground=B("success");
        quotaDirty=true;RenderQuotas();status.Text="ChatGPT 연결 완료 · 실제 응답 검증은 별도";
    }
    async Task LogoutChatGpt(){
        if(working||refreshing||bridge.Running||chatAuthBusy)return;var p=Picked();if(p==null)return;
        if(MessageBox.Show(this,"선택한 ChatGPT 계정의 YongLink 세션을 철회하고 저장된 토큰을 제거할까요?","ChatGPT 로그아웃",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        refreshing=true;SetBusy(false);
        try{
            using var c=new CancellationTokenSource(TimeSpan.FromSeconds(40));bool ok=await chatGpt.SignOut(p,c.Token);
            if(chatProfile!=null&&ChatGptService.Slot(chatProfile)==ChatGptService.Slot(p)){chatProfile=null;linked.Remove("chatgpt");accounts.Remove("chatgpt");catalogs.Remove("chatgpt");modelDrafts.Remove("chatgpt");ClearReport();UpdateProviderSelection();}
            chatConnectionStatus.Text=ok?"로그아웃 완료":"로컬 토큰 삭제 완료 · 원격 철회 미확인 (ChatGPT 설정에서 연결 해제 확인)";
            chatConnectionStatus.Foreground=B("muted");quotaDirty=true;RenderQuotas();
        }catch(Exception){chatConnectionStatus.Text="로그아웃 처리 실패";}
        finally{refreshing=false;LoadChatProfiles();SetBusy(false);}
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
        if(MessageBox.Show(this,$"ChatGPT / {mid}\n현재 계정의 구독 사용량이 차감될 수 있습니다.\n텍스트 요청 1회를 실행할까요? (로컬 파일/도구 전송 없음)","실행 승인",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        var p=chatProfile;SetBusy(true);answer="";liveAnswer.Text="응답 대기 중…";liveAnswer.Visibility=Visibility.Visible;Append("나 · "+input);prompt.Clear();
        using var c=new CancellationTokenSource(TimeSpan.FromMinutes(3));chatCancel=c;var started=DateTimeOffset.UtcNow;
        ChatGptService.Result result=new("failed",new(),null);
        try{result=await chatGpt.Run(p,mid,input,x=>{answer+=x;if(answer.Length>65536)answer=answer[^65536..];liveAnswer.Text=answer.Length>3000?answer[^3000..]:answer;},c.Token);status.Text=result.Error??"ChatGPT 공식 응답 완료";}
        catch(OperationCanceledException){result=new("cancelled",new(),null);status.Text="ChatGPT 요청 중단 · 사용량은 이미 발생했을 수 있음";}
        catch(ChatGptService.SafeError e){status.Text=e.Message;}
        catch(Exception){status.Text="ChatGPT 공식 응답 실패";}
        finally{
            chatCancel=null;if(answer.Length>0)Append("ChatGPT · "+answer);liveAnswer.Text="";liveAnswer.Visibility=Visibility.Collapsed;
            try{
                await bridge.CallAsync(new{version=1,action="record_chatgpt",account=ChatGptService.Slot(p),model=mid,started_at=started.ToString("O"),status=result.Status,tokens=result.Tokens},e=>{
                    if(Str(e,"type")=="report")ShowReport(Prop(e,"job"));
                });
            }catch(Exception){status.Text="ChatGPT 응답 결과의 로컬 사용량 기록 실패";}
            SetBusy(false);await History();
        }
    }
}
