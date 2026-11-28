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
    sealed record MobileJob(string Id,AgentChoice Agent,string Prompt,string State,string Output="",long? Tokens=null);
    MobileServer? mobileServer;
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
        StyleButton(mobileReject,"요청 거절");mobileReject.Click+=(_,_)=>{if(mobileJob?.State=="pending"&&!mobileApproving){mobileJob=mobileJob with{State="rejected",Prompt=""};UpdateMobileControls();}};
        return Card(Scroll(Stack(Label("모바일 연동",23),Label("기본 비활성 · PC 승인 필수 · 연결 종료 또는 트레이 앱 종료 시 키 폐기",12,"muted"),
            Label("선택: Tailscale Serve HTTPS 주소 (.ts.net)"),mobileOrigin,
            Label("비워두면 PC 로컬 테스트용. 원격 연결은 Tailscale Serve를 직접 설정해야 합니다. Funnel·포트포워딩 사용 금지.",11,"muted"),
            mobileStart,mobileStop,mobileStatus,Label("PC 로컬 주소"),mobileAddress,Btn("PC 브라우저에서 모바일 화면 확인",()=>{if(mobileServer==null){status.Text="먼저 모바일 연결을 시작하세요.";return;}try{System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(mobileServer.Url){UseShellExecute=true});}catch(Exception){status.Text="브라우저 열기 실패";}}),
            Label("모바일 접속 키 (비밀 · 공유 금지)"),mobileKey,
            Label("모바일에서 들어온 요청",17),mobilePreview,mobileApprove,mobileReject,
            Label("모바일 요청은 현재 연결된 모델과 빈 임시 작업 폴더를 사용합니다. 기존 대화/프로젝트 파일·계정정보·쉘·Git 병합을 노출하지 않습니다. CLI의 Plan 정책은 완전한 샌드박스가 아닙니다.",11,"muted"))));
    }
    bool MobileIdle()=>!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy&&!mobileApproving&&!exiting;
    void UpdateMobileControls(){
        if(!pages.ContainsKey("모바일 연동"))return;
        mobileStart.IsEnabled=mobileServer==null&&!mobileChanging&&!exiting;
        mobileStop.IsEnabled=mobileServer!=null&&!mobileChanging&&!mobileApproving&&mobileJob?.State!="running";
        mobileOrigin.IsEnabled=mobileServer==null&&!mobileChanging;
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
            server=new MobileServer((path,req,ct)=>Dispatcher.InvokeAsync(()=>MobileDispatch(server!,path,req,ct),System.Windows.Threading.DispatcherPriority.Normal,ct).Task,mobileOrigin.Text.Trim());
            await server.Start();mobileServer=server;mobileJob=null;
            mobileAddress.Text=server.Url;mobileKey.Text=server.Key;
            status.Text="모바일 로컬 연결 시작 · 외부 프록시는 자동 설정하지 않음";
        }catch(Exception){if(server!=null)await server.DisposeAsync();status.Text="모바일 연결 실패 · HTTPS 주소/실행 환경 확인";}
        finally{mobileChanging=false;UpdateMobileControls();}
    }
    async Task StopMobile(){
        if(mobileChanging)return;
        var server=mobileServer;mobileServer=null;mobileChanging=true;mobileKey.Clear();mobileAddress.Clear();mobileJob=null;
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
    MobileServer.Reply MobileDispatch(MobileServer server,string path,MobileServer.Request? req,CancellationToken ct){
        if(ct.IsCancellationRequested||server!=mobileServer||mobileChanging||exiting)return new(503,new{error="closed"});
        if(path=="/api/status"){
            var models=CollaborationChoices().Where(x=>x.Provider!="gemini-cli").Select(x=>new{provider=x.Provider,model=x.Model??"",label=x.Label}).ToArray();
            var qs=LinkedIds().Select(id=>{
                var q=quotas.GetValueOrDefault(id);
                var st=Str(q,"status","unavailable");var snapshot=Prop(q,"snapshot");
                var rows=Arr(Prop(snapshot,"buckets")).Select(x=>Str(x,"label",Str(x,"pool"))+" "+Number(Prop(x,"remaining"))+(Prop(x,"remaining").ValueKind==System.Text.Json.JsonValueKind.Number?"%":"")).ToArray();
                return new{label=ProviderName(id),summary=rows.Length==0?"공식 잔여량 미제공":st+" · "+string.Join(" / ",rows)+" · 관측 "+Str(snapshot,"observed_at","미확인")};
            }).ToArray();
            var j=mobileJob;
            return new(200,new{busy=!MobileIdle(),models,quotas=qs,job=j==null?null:new{id=j.Id,state=j.State,provider=j.Agent.Provider,output=j.Output,tokens=j.Tokens}});
        }
        if(req==null)return new(400,new{error="invalid"});
        if(path=="/api/cancel"){
            if(!CanCancelMobile(mobileJob?.Id,mobileJob?.State,req.prompt)||mobileApproving&&mobileJob?.State=="pending")return new(409,new{error="not_current_job"});
            if(mobileJob!.State=="pending"){mobileJob=mobileJob with{State="cancelled",Prompt=""};UpdateMobileControls();}
            else mobileCancel?.Cancel();
            return new(200,new{accepted=true});
        }
        if(!CanQueueMobile(MobileIdle(),mobileJob?.State))return new(409,new{error="busy"});
        var a=CollaborationChoices().FirstOrDefault(x=>x.Provider!="gemini-cli"&&x.Provider==req.provider&&(x.Model??"")==req.model);
        if(a==null||!AgentReady(a))return new(400,new{error="model_unavailable"});
        mobileJob=new(Guid.NewGuid().ToString("N"),a,req.prompt,"pending");
        UpdateMobileControls();status.Text="모바일 요청 도착 · PC 승인 대기";
        return new(202,new{id=mobileJob.Id,state="pending"});
    }
    async Task ApproveMobile(){
        if(mobileServer==null||!MobileIdle()||mobileJob is not {State:"pending"} j)return;
        mobileApproving=true;UpdateMobileControls();
        string? folder=null;
        try{
            if(!AgentReady(j.Agent)){mobileJob=j with{State="rejected",Prompt=""};return;}
            if(MessageBox.Show(this,j.Agent.Label+"\n\n"+j.Prompt+"\n\n이 텍스트를 공급자에게 전송합니다. 사용량이 발생할 수 있습니다. 기존 대화는 포함하지 않습니다.","모바일 요청 승인",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
            if(!AgentReady(j.Agent)||mobileServer==null||mobileJob?.Id!=j.Id||working||refreshing||bridge.Running)return;
            folder=Path.Combine(Path.GetTempPath(),"YongLink-mobile-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
            mobileJob=j with{State="running"};using var c=new CancellationTokenSource();mobileCancel=chatCancel=c;
            SetBusy(true);
            var r=await ExecuteAgent(j.Agent,j.Prompt,folder,x=>{if(mobileJob?.Id==j.Id)mobileJob=mobileJob with{Output=x};},c.Token);
            if(mobileJob?.Id==j.Id)mobileJob=mobileJob with{State=r.Status,Output=r.Text,Tokens=r.TotalTokens,Prompt=""};
        }catch(Exception){if(mobileJob?.Id==j.Id)mobileJob=mobileJob with{State="failed",Prompt=""};}
        finally{mobileCancel=chatCancel=null;mobileApproving=false;if(folder!=null)try{Directory.Delete(folder,false);}catch(Exception){}SetBusy(false);UpdateMobileControls();await History();}
    }
}
