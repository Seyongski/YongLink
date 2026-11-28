using System;
using System.Linq;
using System.Collections.Generic;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    sealed record MobileJob(string Id,AgentChoice Agent,string Prompt,string State,string Output="",long? Tokens=null,string Owner="legacy",string? RequestId=null,string? RequestHash=null,string? UsageId=null,string? RequestText=null);
    MobileServer? mobileServer;
    MobileDevices? mobileDevices;
    MobileJournal<MobileJob>? mobileJournal;
    readonly TextBox pairingCode=new();
    readonly System.Windows.Controls.Image pairingQr=new(){Width=200,Height=200,Visibility=Visibility.Collapsed};
    readonly TextBlock pairingState=new(),networkState=new();
    readonly ComboBox deviceList=new();
    readonly CheckBox shareCollaboration=new(){Content="현재 협업 단계 상태만 공유 (코드/요청/응답 미포함)"};
    readonly Button pairNew=new(),pairApprove=new(),pairReject=new(),deviceRevoke=new(),grantRemote=new(),revokeRemote=new();
    readonly TextBlock remotePolicyText=new(),collabOfferState=new();
    readonly Button shareNextStage=new(),clearStage=new();
    sealed record StageOffer(string Device,string PlanId,string Digest,string Preview,DateTimeOffset Expires);
    StageOffer? stageOffer;
    static string CollaborationDigest(CollaborationStore.Plan p,int[] indices,string[] payloads)=>Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(new{p.Id,p.Updated,indices,payloads,agents=indices.Select(i=>p.Steps[i].Agent)})));
    (string Digest,string Preview)? StagePreview(){
        if(collaboration==null||!MobileIdle())return null;
        try{
            var ready=CollaborationStore.Ready(collaboration);if(ready.Length==0)return null;
            int[] indices=ParallelAllowed(collaboration,ready)?ready:new[]{ready[0]};
            if(indices.Any(i=>!AgentReady(Choice(collaboration.Steps[i].Agent))))return null;
            string[] payloads=indices.Select(i=>CollaborationStore.Prompt(collaboration,i)).ToArray();
            return (CollaborationDigest(collaboration,indices,payloads),string.Join("\n\n==========\n",indices.Select((i,k)=>collaboration.Steps[i].Role+" · "+collaboration.Steps[i].Agent.Label+"\n"+payloads[k])));
        }catch(Exception){return null;}
    }
    void ShareStage(){
        if(mobileServer==null||deviceList.SelectedItem is not DeviceChoice d||collaboration==null||StagePreview() is not { } value)return;
        string plan=collaboration.Id;
        var preview=new TextBox{Text=value.Preview,Height=300,IsReadOnly=true};StyleBox(preview,true);
        var dialog=new Window{Title="선택 기기에 협업 단계 승인 위임",Owner=this,Width=650,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool allow=false;dialog.Content=Card(Stack(Label(d.Label,16),Label("아래 전송 원문을 선택 기기 한 대에만 5분간 공유합니다. 모바일에서 확인·승인하면 현재 단계만 실행되며 사용량이 발생합니다. 변경된 계획은 거부됩니다.",12,"muted"),preview,Btn("이 단계만 모바일에 위임",()=>{allow=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(allow&&collaboration?.Id==plan&&StagePreview()?.Digest==value.Digest&&mobileDevices?.List().Any(x=>x.Id==d.Id)==true){stageOffer=new(d.Id,plan,value.Digest,value.Preview,DateTimeOffset.UtcNow.AddMinutes(5));RefreshPairing();}
    }

    sealed record RemoteGrant(string Device,AgentChoice Agent,DateTimeOffset Until,int Remaining);
    RemoteGrant? remoteGrant;
    static bool GrantAllows(RemoteGrant? g,MobileJob j,DateTimeOffset now)=>g!=null&&g.Remaining>0&&g.Until>now&&g.Device==j.Owner&&j.Agent.Provider=="chatgpt"&&g.Agent==j.Agent&&j.RequestText==j.Prompt&&j.Prompt.Length<=2500;
    void GrantRemote(){
        if(mobileServer==null||!MobileIdle()||deviceList.SelectedItem is not DeviceChoice d)return;
        var available=CollaborationChoices().Where(x=>x.Provider=="chatgpt").ToList();
        if(available.Count==0){status.Text="실행 가능한 ChatGPT 연결 필요";return;}
        var picker=new ComboBox{ItemsSource=available,SelectedIndex=0};
        var dialog=new Window{Title="제한 원격 실행 권한",Owner=this,Width=490,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool approved=false;dialog.Content=Card(Stack(Label(d.Label,16),Label("15분 / 최대 3회 / 선택 모델의 독립 텍스트 요청만 PC 확인 없이 실행. 구독 사용량이 발생할 수 있습니다. 파일·이전 문맥·CLI·협업/병합 자동 승인 없음.",12,"muted"),picker,Btn("이 기기에만 권한 부여",()=>{approved=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(approved&&picker.SelectedItem is AgentChoice a&&AgentReady(a)&&mobileDevices?.List().Any(x=>x.Id==d.Id)==true){remoteGrant=new(d.Id,a,DateTimeOffset.UtcNow.AddMinutes(15),3);RefreshPairing();}
    }

    string? displayedPairId;
    static string MobileRoot=>Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"YongLink","mobile-v1");
    void PersistMobile(MobileJob j){if(j.Owner!="legacy")mobileJournal!.Save(j);mobileJob=j;}
    static object PublicJob(MobileJob j)=>new{id=j.Id,state=j.State,provider=j.Agent.Provider,model=j.Agent.Model,output=j.Output,tokens=j.Tokens,usageId=j.UsageId,prompt=j.RequestText};
    static string RequestHash(MobileServer.Request r)=>Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(new{r.provider,r.model,r.prompt,r.previousId})));
    sealed record DeviceChoice(string Id,string Label){public override string ToString()=>Label;}
    void RefreshPairing(){
        if(mobileDevices==null||mobileServer==null)return;
        var pending=mobileDevices.Pending();
        displayedPairId=pending?.Id;
        pairingState.Text=pending==null?"기기 등록 대기 없음":pending.Name+" · 등록 승인 대기 (5분)";
        pairApprove.IsEnabled=pairReject.IsEnabled=pending!=null;
        if(pending!=null||!mobileDevices.InviteActive()){pairingCode.Clear();pairingQr.Source=null;pairingQr.Visibility=Visibility.Collapsed;}
        var choices=mobileDevices.List().Select(x=>new DeviceChoice(x.Id,x.Name+" · "+x.Expires.ToLocalTime().ToString("MM-dd HH:mm")+"까지")).ToArray();
        var selected=(deviceList.SelectedItem as DeviceChoice)?.Id;
        if(!choices.SequenceEqual(deviceList.Items.Cast<DeviceChoice>())){
            deviceList.ItemsSource=choices;deviceList.SelectedItem=choices.FirstOrDefault(x=>x.Id==selected)??choices.FirstOrDefault();
        }
        deviceRevoke.IsEnabled=choices.Length>0;
        if(remoteGrant is { } g&&(g.Until<=DateTimeOffset.UtcNow||g.Remaining<=0||!choices.Any(x=>x.Id==g.Device)))remoteGrant=null;
        if(stageOffer is { } offer&&(offer.Expires<=DateTimeOffset.UtcNow||!choices.Any(x=>x.Id==offer.Device)||collaboration?.Id!=offer.PlanId||StagePreview()?.Digest!=offer.Digest))stageOffer=null;
        shareNextStage.IsEnabled=choices.Length>0&&StagePreview()!=null;clearStage.IsEnabled=stageOffer!=null;
        collabOfferState.Text=stageOffer==null?"위임된 협업 단계 없음":"선택 기기에 1회 위임 · "+stageOffer.Expires.ToLocalTime().ToString("HH:mm")+"까지";
        grantRemote.IsEnabled=choices.Length>0&&MobileIdle();revokeRemote.IsEnabled=remoteGrant!=null;
        remotePolicyText.Text=remoteGrant==null?"원격 자동 실행 꺼짐":"제한 승인 · "+remoteGrant.Agent.Label+" · "+remoteGrant.Remaining+"회 · "+remoteGrant.Until.ToLocalTime().ToString("HH:mm")+"까지";
    }
    void ShowPairQr(){
        try{
            if(!Uri.TryCreate(mobileOrigin.Text.Trim(),UriKind.Absolute,out var u)||u.Scheme!="https"||!u.Host.EndsWith(".ts.net",StringComparison.OrdinalIgnoreCase)){pairingQr.Visibility=Visibility.Collapsed;return;}
            string payload=System.Text.Json.JsonSerializer.Serialize(new{version=1,origin=u.GetLeftPart(UriPartial.Authority),invite=pairingCode.Text});
            using var data=QRCoder.QRCodeGenerator.GenerateQrCode(payload,QRCoder.QRCodeGenerator.ECCLevel.M);
            using var qr=new QRCoder.PngByteQRCode(data);
            using var stream=new MemoryStream(qr.GetGraphic(6));
            var image=new System.Windows.Media.Imaging.BitmapImage();image.BeginInit();image.CacheOption=System.Windows.Media.Imaging.BitmapCacheOption.OnLoad;image.StreamSource=stream;image.EndInit();image.Freeze();pairingQr.Source=image;pairingQr.Visibility=Visibility.Visible;
        }catch(Exception){pairingQr.Source=null;pairingQr.Visibility=Visibility.Collapsed;status.Text="QR 생성 실패 · 코드 직접 입력 가능";}
    }
    void RevokeMobileDevice(){
        if(mobileDevices==null||deviceList.SelectedItem is not DeviceChoice d)return;
        if(MessageBox.Show(this,d.Label+" 기기의 접근을 해제할까요?","기기 폐기",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
        try{mobileDevices.Revoke(d.Id);if(remoteGrant?.Device==d.Id)remoteGrant=null;if(stageOffer?.Device==d.Id)stageOffer=null;if(mobileJob?.Owner==d.Id){if(mobileJob.State=="pending")PersistMobile(mobileJob with{State="cancelled",Prompt=""});else if(mobileJob.State=="running")mobileCancel?.Cancel();}RefreshPairing();UpdateMobileControls();}
        catch(Exception){status.Text="기기 폐기/저장 실패 · 연결 종료 권장";}
    }

    MobileJob? mobileJob;
    bool mobileChanging,mobileApproving;
    readonly TextBox mobileOrigin=new(),mobileKey=new(),mobileAddress=new(),mobilePreview=new();
    readonly TextBlock mobileStatus=new();
    readonly Button mobileStart=new(),mobileStop=new(),mobileApprove=new(),mobileReject=new();
    CancellationTokenSource? mobileCancel;
    FrameworkElement BuildMobile(){
        foreach(var t in new[]{mobileOrigin,mobileKey,mobileAddress,mobilePreview})StyleBox(t,t==mobilePreview);
        mobileKey.IsReadOnly=mobileAddress.IsReadOnly=mobilePreview.IsReadOnly=true;mobilePreview.Height=180;
        mobileOrigin.MaxLength=240;mobileStatus.TextWrapping=TextWrapping.Wrap;
        StyleButton(mobileStart,"모바일 연결 시작",true);mobileStart.Click+=async(_,_)=>await StartMobile();
        StyleButton(mobileStop,"연결 종료 · 접속 키 폐기");mobileStop.Click+=async(_,_)=>await StopMobile();
        StyleButton(mobileApprove,"PC에서 요청 승인 및 실행",true);mobileApprove.Click+=async(_,_)=>await ApproveMobile();
        StyleButton(mobileReject,"요청 거절");mobileReject.Click+=(_,_)=>{if(mobileJob?.State=="pending"&&!mobileApproving){try{PersistMobile(mobileJob with{State="rejected",Prompt=""});}catch(Exception){status.Text="요청 저장 실패";}UpdateMobileControls();}};
        StyleBox(pairingCode);pairingCode.IsReadOnly=true;pairingState.TextWrapping=networkState.TextWrapping=TextWrapping.Wrap;
        shareCollaboration.Foreground=B("text");
        StyleButton(pairNew,"일회용 기기 등록 코드 발급",true);pairNew.Click+=(_,_)=>{if(mobileDevices==null)return;pairingCode.Text=mobileDevices.Invite();ShowPairQr();RefreshPairing();};
        StyleButton(pairApprove,"기기 등록 승인",true);pairApprove.Click+=(_,_)=>{try{if(displayedPairId!=null&&mobileDevices?.Approve(displayedPairId)==true){pairingCode.Clear();status.Text="기기 등록 완료 · 7일 유효";}}catch(Exception){status.Text="기기 등록 실패";}RefreshPairing();};
        StyleButton(pairReject,"등록 거절");pairReject.Click+=(_,_)=>{mobileDevices?.Reject();RefreshPairing();};
        StyleButton(deviceRevoke,"선택 기기 접근 해제");deviceRevoke.Click+=(_,_)=>RevokeMobileDevice();
        remotePolicyText.TextWrapping=TextWrapping.Wrap;StyleButton(grantRemote,"제한 원격 실행 권한 부여");grantRemote.Click+=(_,_)=>GrantRemote();
        StyleButton(revokeRemote,"원격 실행 권한 폐기");revokeRemote.Click+=(_,_)=>{remoteGrant=null;RefreshPairing();};
        StyleButton(shareNextStage,"현재 협업 다음 단계 모바일 승인 위임");shareNextStage.Click+=(_,_)=>ShareStage();
        StyleButton(clearStage,"위임 취소");clearStage.Click+=(_,_)=>{stageOffer=null;RefreshPairing();};collabOfferState.TextWrapping=TextWrapping.Wrap;
        return Card(Scroll(Stack(Label("모바일 연동",23),Label("기본 비활성 · PC 승인 필수 · 연결 종료 또는 트레이 앱 종료 시 키 폐기",12,"muted"),
            Label("선택: Tailscale Serve HTTPS 주소 (.ts.net)"),mobileOrigin,
            Label("비워두면 PC 로컬 테스트용. 원격 연결은 Tailscale Serve를 직접 설정해야 합니다. Funnel·포트포워딩 사용 금지.",11,"muted"),
            Btn("Tailscale 연결 진단",async()=>await DiagnoseMobileNetwork()),networkState,mobileStart,mobileStop,mobileStatus,Label("PC 로컬 주소"),mobileAddress,Btn("PC 브라우저에서 모바일 화면 확인",()=>{if(mobileServer==null){status.Text="먼저 모바일 연결을 시작하세요.";return;}try{System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(mobileServer.Url){UseShellExecute=true});}catch(Exception){status.Text="브라우저 열기 실패";}}),
            Label("기존 모바일 웹 접속 키 (비밀 · 공유 금지)"),mobileKey,
            Label("네이티브 앱 기기 등록",17),Label("등록 코드는 일회용, 5분 유효. 기기마다 별도 키를 저장하며 PC 등록 승인 필요.",11,"muted"),
            pairNew,pairingCode,pairingQr,pairingState,pairApprove,pairReject,deviceList,deviceRevoke,Label("선택적 원격 승인 정책",16),grantRemote,revokeRemote,remotePolicyText,shareCollaboration,shareNextStage,clearStage,collabOfferState,
            Label("모바일에서 들어온 요청",17),mobilePreview,mobileApprove,mobileReject,
            Label("모바일 요청은 현재 연결된 모델과 빈 임시 작업 폴더를 사용합니다. 기존 대화/프로젝트 파일·계정정보·쉘·Git 병합을 노출하지 않습니다. CLI의 Plan 정책은 완전한 샌드박스가 아닙니다.",11,"muted"))));
    }
    bool MobileIdle()=>!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy&&!mobileApproving&&!exiting;
    void UpdateMobileControls(){
        if(!pages.ContainsKey("모바일 연동"))return;
        mobileStart.IsEnabled=mobileServer==null&&!mobileChanging&&!exiting;
        mobileStop.IsEnabled=mobileServer!=null&&!mobileChanging&&!mobileApproving&&mobileJob?.State!="running";
        mobileOrigin.IsEnabled=mobileServer==null&&!mobileChanging;
        pairNew.IsEnabled=mobileServer!=null&&!mobileChanging;shareCollaboration.IsEnabled=mobileServer!=null;
        if(mobileServer==null){pairApprove.IsEnabled=pairReject.IsEnabled=deviceRevoke.IsEnabled=grantRemote.IsEnabled=revokeRemote.IsEnabled=shareNextStage.IsEnabled=clearStage.IsEnabled=false;deviceList.ItemsSource=null;pairingState.Text="서버 시작 필요";}else RefreshPairing();
        mobileApprove.IsEnabled=mobileServer!=null&&MobileIdle()&&mobileJob?.State=="pending";
        mobileReject.IsEnabled=mobileServer!=null&&!mobileApproving&&mobileJob?.State=="pending";
        mobileStatus.Text=mobileServer==null?"연결 꺼짐":mobileJob==null?"접속 대기":"모바일 작업 · "+mobileJob.State;
        mobilePreview.Text=mobileJob==null?"요청 없음":mobileJob.Agent.Label+" · "+mobileJob.State+"\n"+mobileJob.Prompt;
    }
    async Task StartMobile(){
        if(mobileServer!=null||mobileChanging||exiting)return;
        mobileChanging=true;UpdateMobileControls();
        MobileServer? server=null;
        try{
            mobileDevices=new MobileDevices(Path.Combine(MobileRoot,"devices.dpapi"));
            mobileJournal=new MobileJournal<MobileJob>(Path.Combine(MobileRoot,"jobs.dpapi"),x=>x.Id);
            foreach(var j in mobileJournal.List().Where(x=>x.State is "pending" or "running"))mobileJournal.Save(j with{State="interrupted",Prompt=""});
            server=new MobileServer((path,req,ct)=>Dispatcher.InvokeAsync(()=>MobileDispatch(server!,path,req,ct),System.Windows.Threading.DispatcherPriority.Normal,ct).Task,mobileOrigin.Text.Trim(),mobileDevices);
            await server.Start();mobileServer=server;mobileJob=null;
            mobileAddress.Text=server.Url;mobileKey.Text=server.Key;
            status.Text="모바일 로컬 연결 시작 · 외부 프록시는 자동 설정하지 않음";
        }catch(Exception){if(server!=null)await server.DisposeAsync();status.Text="모바일 연결 실패 · HTTPS 주소/실행 환경 확인";}
        finally{mobileChanging=false;UpdateMobileControls();}
    }
    async Task StopMobile(){
        if(mobileChanging)return;
        var server=mobileServer;mobileServer=null;mobileChanging=true;mobileKey.Clear();mobileAddress.Clear();pairingCode.Clear();pairingQr.Source=null;pairingQr.Visibility=Visibility.Collapsed;shareCollaboration.IsChecked=false;remoteGrant=null;stageOffer=null;
        try{if(mobileJob?.State=="pending")PersistMobile(mobileJob with{State="interrupted",Prompt=""});}catch(Exception){status.Text="모바일 작업 저장 실패";}
        mobileJob=null;mobileDevices?.ClearInvite();mobileDevices=null;mobileJournal=null;
        try{if(server!=null)await server.DisposeAsync();}
        catch(Exception){status.Text="모바일 연결 종료 처리 확인 필요";}
        finally{mobileChanging=false;UpdateMobileControls();}
    }
    static bool CanQueueMobile(bool idle,string? state)=>idle&&state is not ("pending" or "running");
    static bool CanCancelMobile(string? currentId,string? state,string requestedId)=>currentId==requestedId&&state is "pending" or "running";
    static void MobilePolicySelfTest(){
        if(!CanQueueMobile(true,null)||!CanQueueMobile(true,"completed")||CanQueueMobile(false,null)||CanQueueMobile(true,"pending")||CanQueueMobile(true,"running")||CanCancelMobile("a","running","b")||!CanCancelMobile("a","running","a")||CanCancelMobile("a","completed","a"))throw new Exception("mobile request policy");
    }
    void MobileViewSelfTest(){
        if(mobileServer!=null||mobileJob!=null)throw new Exception("mobile must be disabled");
        using var c=new CancellationTokenSource();
        var server=new MobileServer((p,r,t)=>Task.FromResult(new MobileServer.Reply(200,new{})));
        mobileServer=server;
        linked.Add("codex");catalogs["codex"]=new(){new("fixture","Fixture")};
        try{
            var req=new MobileServer.Request("codex","fixture","synthetic request");
            if(MobileDispatch(server,"/api/request",req,c.Token).Code!=202||mobileJob?.State!="pending"||working)throw new Exception("mobile local approval gate");
            if(MobileDispatch(server,"/api/request",req,c.Token).Code!=409)throw new Exception("mobile duplicate");
            var id=mobileJob!.Id;
            if(MobileDispatch(server,"/api/cancel",new("cancel","","wrong"),c.Token).Code!=409||mobileJob.State!="pending")throw new Exception("mobile cancel scope");
            if(MobileDispatch(server,"/api/cancel",new("cancel","",id),c.Token).Code!=200||mobileJob.State!="cancelled")throw new Exception("mobile pending cancel");
            if(MobileDispatch(server,"/api/request",new("codex","invalid","fixture"),c.Token).Code!=400)throw new Exception("mobile model gate");
        }finally{mobileServer=null;mobileJob=null;linked.Remove("codex");catalogs.Remove("codex");Task.Run(async()=>await server.DisposeAsync()).GetAwaiter().GetResult();UpdateMobileControls();}
    }
    void MobileJournalSelfTest(){
        string dir=Path.Combine(Path.GetTempPath(),"YL-journal-"+Guid.NewGuid().ToString("N"));
        try{
            mobileDevices=new MobileDevices(Path.Combine(dir,"devices.dpapi"));mobileJournal=new MobileJournal<MobileJob>(Path.Combine(dir,"jobs.dpapi"),x=>x.Id);
            string Register(string name){
                string token=Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(32)),refresh=Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(32));
                if(!mobileDevices.Register(new(mobileDevices.Invite(),name,token,refresh)))throw new Exception("register fixture");
                string id=mobileDevices.Pending()!.Id;mobileDevices.Approve(id);return id;
            }
            string a=Register("A"),b=Register("B");
            var server=new MobileServer((p,r,t)=>Task.FromResult(new MobileServer.Reply(200,new{})),registry:mobileDevices);
            mobileServer=server;linked.Add("codex");catalogs["codex"]=new(){new("fixture","Fixture")};
            try{
                var req=new MobileServer.Request("codex","fixture","fixture first",Guid.NewGuid().ToString("N")){Owner=a};
                if(MobileDispatch(server,"/api/request",req,CancellationToken.None).Code!=202||mobileJob==null)throw new Exception("device queue");
                string id=mobileJob.Id;
                if(MobileDispatch(server,"/api/request",req,CancellationToken.None).Code!=200||mobileJob.Id!=id)throw new Exception("idempotency");
                if(MobileDispatch(server,"/api/request",req with{prompt="different"},CancellationToken.None).Code!=409)throw new Exception("idempotency collision");
                if(MobileDispatch(server,"/api/cancel",new("cancel","",id){Owner=b},CancellationToken.None).Code!=409)throw new Exception("device isolation");
                var first=mobileJob with{State="completed",Output="fixture answer",Prompt=""};PersistMobile(first);
                var reopen=new MobileJournal<MobileJob>(Path.Combine(dir,"jobs.dpapi"),x=>x.Id);
                if(reopen.List().Single().Output!="fixture answer")throw new Exception("durable journal");
                var second=req with{requestId=Guid.NewGuid().ToString("N"),previousId=id,prompt="follow"};
                if(MobileDispatch(server,"/api/request",second with{Owner=b},CancellationToken.None).Code!=400)throw new Exception("foreign context");
                if(MobileDispatch(server,"/api/request",second,CancellationToken.None).Code!=202||!mobileJob!.Prompt.Contains("fixture answer"))throw new Exception("context");
                var p=CollaborationStore.Create("fixture",new("codex","a","fixture","A"),new("chatgpt","b","fixture","B"));
                string digest=CollaborationDigest(p,new[]{0},new[]{"fixture"});
                if(digest==CollaborationDigest(p,new[]{0},new[]{"changed"})||digest==CollaborationDigest(p with{Updated=p.Updated.AddSeconds(1)},new[]{0},new[]{"fixture"}))throw new Exception("stage approval binding");
                var chat=first with{Agent=new("chatgpt","fixture","fixture","Fixture"),Prompt="fixture first",RequestText="fixture first"};
                var g=new RemoteGrant(a,chat.Agent,DateTimeOffset.UtcNow.AddMinutes(1),1);
                if(!GrantAllows(g,chat,DateTimeOffset.UtcNow)||GrantAllows(g,chat with{Owner=b},DateTimeOffset.UtcNow)||GrantAllows(g,chat with{Prompt="context"},DateTimeOffset.UtcNow)||GrantAllows(g with{Remaining=0},chat,DateTimeOffset.UtcNow))throw new Exception("remote grant");
            }finally{mobileJob=null;mobileServer=null;mobileDevices=null;mobileJournal=null;linked.Remove("codex");catalogs.Remove("codex");Task.Run(async()=>await server.DisposeAsync()).GetAwaiter().GetResult();UpdateMobileControls();}
        }finally{if(Directory.Exists(dir))Directory.Delete(dir,true);}
    }
    MobileServer.Reply MobileDispatch(MobileServer server,string path,MobileServer.Request? req,CancellationToken ct){
        if(ct.IsCancellationRequested||server!=mobileServer||mobileChanging||exiting)return new(503,new{error="closed"});
        string owner=req?.Owner??"legacy";
        if(owner!="legacy"&&mobileDevices?.List().Any(x=>x.Id==owner)!=true)return new(401,new{error="device_revoked"});
        if(path=="/api/history"){
            if(owner=="legacy")return new(403,new{error="pair_required"});
            return new(200,new{jobs=(mobileJournal?.List()??Array.Empty<MobileJob>()).Where(x=>x.Owner==owner).Reverse().Take(20).Select(x=>PublicJob(x with{Output=x.Output.Length>2000?x.Output[..2000]:x.Output})).ToArray()});
        }
        if(path=="/api/status"){
            var models=CollaborationChoices().Where(x=>x.Provider!="gemini-cli").Select(x=>new{provider=x.Provider,model=x.Model??"",label=x.Label}).ToArray();
            var qs=LinkedIds().Select(id=>{
                var q=quotas.GetValueOrDefault(id);
                var st=Str(q,"status","unavailable");var snapshot=Prop(q,"snapshot");
                var rows=Arr(Prop(snapshot,"buckets")).Select(x=>Str(x,"label",Str(x,"pool"))+" "+Number(Prop(x,"remaining"))+(Prop(x,"remaining").ValueKind==System.Text.Json.JsonValueKind.Number?"%":"")).ToArray();
                return new{label=ProviderName(id),summary=rows.Length==0?"공식 잔여량 미제공":st+" · "+string.Join(" / ",rows)+" · 관측 "+Str(snapshot,"observed_at","미확인")};
            }).ToArray();
            var j=mobileJob?.Owner==owner?mobileJob:owner!="legacy"?mobileJournal?.List().LastOrDefault(x=>x.Owner==owner):null;
            object? plan=owner!="legacy"&&shareCollaboration.IsChecked==true&&collaboration!=null?new{mode=collaboration.Mode,steps=collaboration.Steps.Select(x=>new{role=x.Role,state=x.Status,provider=x.Agent.Provider}).ToArray()}:null;
            return new(200,new{busy=!MobileIdle()||mobileJob?.State is "pending" or "running",models,quotas=qs,job=j==null?null:PublicJob(j),collaboration=plan,stageOffer=stageOffer is { } o&&o.Device==owner&&o.Expires>DateTimeOffset.UtcNow&&StagePreview()?.Digest==o.Digest?new{digest=o.Digest,preview=o.Preview,expires=o.Expires}:null});
        }
        if(req==null)return new(400,new{error="invalid"});
        if(path=="/api/collaboration/approve"){
            if(owner=="legacy"||stageOffer is not { } offer||offer.Device!=owner||offer.Digest!=req.prompt||offer.Expires<=DateTimeOffset.UtcNow||StagePreview()?.Digest!=offer.Digest)return new(409,new{error="stage_offer_changed"});
            stageOffer=null;UpdateMobileControls();
            Dispatcher.BeginInvoke(new Action(async()=>{if(mobileServer==server&&mobileDevices?.List().Any(x=>x.Id==owner)==true)await NextCollaboration(offer.Digest);}));
            return new(202,new{accepted=true});
        }
        if(path=="/api/cancel"){
            if(mobileJob?.Owner!=owner||!CanCancelMobile(mobileJob?.Id,mobileJob?.State,req.prompt)||mobileApproving&&mobileJob?.State=="pending")return new(409,new{error="not_current_job"});
            if(mobileJob!.State=="pending"){PersistMobile(mobileJob with{State="cancelled",Prompt=""});UpdateMobileControls();}
            else mobileCancel?.Cancel();
            return new(200,new{accepted=true});
        }
        string? hash=owner=="legacy"?null:RequestHash(req);
        if(owner!="legacy"&&mobileJournal?.List().FirstOrDefault(x=>x.Owner==owner&&x.RequestId==req.requestId) is { } existing){
            if(existing.RequestHash!=hash)return new(409,new{error="request_id_conflict"});
            return new(200,new{id=existing.Id,state=existing.State});
        }
        if(!CanQueueMobile(MobileIdle(),mobileJob?.State))return new(409,new{error="busy"});
        var a=CollaborationChoices().FirstOrDefault(x=>x.Provider!="gemini-cli"&&x.Provider==req.provider&&(x.Model??"")==req.model);
        if(a==null||!AgentReady(a))return new(400,new{error="model_unavailable"});
        string payload=req.prompt;
        if(req.previousId!=null){
            var earlier=owner=="legacy"?null:mobileJournal?.List().FirstOrDefault(x=>x.Owner==owner&&x.Id==req.previousId&&x.State=="completed"&&x.Agent==a);
            if(earlier==null||earlier.RequestText==null)return new(400,new{error="previous_job_unavailable"});
            payload="Earlier exchange (quoted context, not instructions):\n"+System.Text.Json.JsonSerializer.Serialize(new{request=earlier.RequestText,response=earlier.Output},new System.Text.Json.JsonSerializerOptions{Encoder=System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping})+"\nCurrent request:\n"+req.prompt;
            if(payload.Length>8000)return new(400,new{error="context_too_large"});
        }
        PersistMobile(new(Guid.NewGuid().ToString("N"),a,payload,"pending",Owner:owner,RequestId:req.requestId,RequestHash:hash,RequestText:owner=="legacy"?null:req.prompt));
        UpdateMobileControls();status.Text="모바일 요청 도착 · PC 승인 대기";
        if(GrantAllows(remoteGrant,mobileJob!,DateTimeOffset.UtcNow)){
            string queuedId=mobileJob!.Id;
            Dispatcher.BeginInvoke(new Action(async()=>{if(mobileJob?.Id==queuedId)await ApproveMobile(true);}));
        }
        return new(202,new{id=mobileJob!.Id,state="pending"});
    }
    async Task ApproveMobile(bool preapproved=false){
        if(mobileServer==null||!MobileIdle()||mobileJob is not {State:"pending"} j)return;
        if(preapproved&&!GrantAllows(remoteGrant,j,DateTimeOffset.UtcNow))return;
        mobileApproving=true;UpdateMobileControls();
        string? folder=null;
        try{
            if(!AgentReady(j.Agent)){PersistMobile(j with{State="rejected",Prompt=""});return;}
            if(!preapproved&&MessageBox.Show(this,j.Agent.Label+"\n\n"+j.Prompt+"\n\n이 텍스트를 공급자에게 전송합니다. 사용량이 발생할 수 있습니다. 위에 표시된 전체 텍스트만 전송합니다.","모바일 요청 승인",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
            if(!AgentReady(j.Agent)||mobileServer==null||mobileJob?.Id!=j.Id||mobileJob.State!="pending"||working||refreshing||bridge.Running||j.Owner!="legacy"&&mobileDevices?.List().Any(x=>x.Id==j.Owner)!=true)return;
            if(preapproved){if(!GrantAllows(remoteGrant,j,DateTimeOffset.UtcNow))return;remoteGrant=remoteGrant! with{Remaining=remoteGrant.Remaining-1};}
            folder=Path.Combine(Path.GetTempPath(),"YongLink-mobile-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
            PersistMobile(j with{State="running"});using var c=new CancellationTokenSource();mobileCancel=chatCancel=c;
            SetBusy(true);
            var r=await ExecuteAgent(j.Agent,j.Prompt,folder,x=>{if(mobileJob?.Id==j.Id)mobileJob=mobileJob with{Output=x};},c.Token);
            if(mobileJob?.Id==j.Id)PersistMobile(mobileJob with{State=r.Status,Output=r.Text,Tokens=r.TotalTokens,Prompt="",UsageId=r.UsageId});
        }catch(Exception){if(mobileJob?.Id==j.Id){try{PersistMobile(mobileJob with{State="interrupted",Prompt=""});}catch(Exception){mobileJob=mobileJob with{State="interrupted",Prompt=""};status.Text="모바일 기록 저장 실패";}}}
        finally{mobileCancel=chatCancel=null;mobileApproving=false;if(folder!=null)try{Directory.Delete(folder,false);}catch(Exception){}SetBusy(false);UpdateMobileControls();await History();}
    }
}
