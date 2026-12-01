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
    readonly Dictionary<string,FrameworkElement> t022Views=new();
    readonly Dictionary<string,Button> t022Tabs=new();
    ContentControl? t022WorkHost,t022ProjectHost;
    string t022WorkRoute="work-overview",t022CollabRoute="project-list";
    bool t022Routing;
    Task<JsonElement> T022HostCall(string action,JsonElement request,CancellationToken ct)
    {
        // Existing synchronous navigation self-test must not read a user's workspace.
        // Separate focused fixtures exercise real controller in isolated storage.
        if(testing)return Task.FromResult(T022Error(0,"not_ready","격리 화면 전환 검증"));
        return T022CallAsync(action,request,ct);
    }
    FrameworkElement T022Host(bool work)
    {
        var grid=new Grid();
        grid.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        grid.RowDefinitions.Add(new RowDefinition());
        var tabs=new WrapPanel{Margin=new Thickness(0,0,0,8)};
        var content=new ContentControl{HorizontalContentAlignment=HorizontalAlignment.Stretch,VerticalContentAlignment=VerticalAlignment.Stretch};
        var labels=work?new[]{("work-overview","작업 개요"),("work-queue","실행 대기열"),("work-history","전체 이력"),("work-legacy","기존 이력"),("queue-legacy","기존 수동 실행")}:
            new[]{("project-list","프로젝트"),("project-graph","개발 그래프"),("project-git","Git 변경 후보"),("project-legacy","기존 수동 협업")};
        foreach(var (key,label) in labels){
            var b=Btn(label,()=>T022Route(key,null));b.Margin=new Thickness(0,0,6,4);
            System.Windows.Automation.AutomationProperties.SetName(b,label);
            t022Tabs[key]=b;tabs.Children.Add(b);
        }
        Put(grid,tabs,0);Put(grid,content,1);
        if(work){
            t022WorkHost=content;
            t022Views["work-overview"]=BuildT022WorkOverview(T022HostCall,T022Route);
            t022Views["work-queue"]=BuildT022QueueView(T022HostCall,T022Route);
            t022Views["work-history"]=BuildT022WorkHistory(T022HostCall,T022Route);
            t022Views["work-legacy"]=BuildHistory();
            t022Views["queue-legacy"]=BuildT017Queue();
        }else{
            t022ProjectHost=content;
            t022Views["project-list"]=BuildT022ProjectView(T022HostCall,T022Route);
            t022Views["project-graph"]=BuildT022GraphView(T022HostCall,T022Route);
            t022Views["project-git"]=BuildT022GitView(T022HostCall,T022Route);
            t022Views["project-legacy"]=BuildCollaboration();
        }
        return grid;
    }
    void T022Mount(string target)
    {
        if(t022WorkHost==null||t022ProjectHost==null)return;
        if(target!="작업 관리")t022WorkHost.Content=null;
        if(target!="AI 협업")t022ProjectHost.Content=null;
        var host=target=="작업 관리"?t022WorkHost:target=="AI 협업"?t022ProjectHost:null;
        if(host==null)return;
        var route=target=="작업 관리"?t022WorkRoute:t022CollabRoute;
        if(!ReferenceEquals(host.Content,t022Views[route]))host.Content=t022Views[route];
        foreach(var (key,btn) in t022Tabs){
            btn.Background=B(key==route?"selected":"surface");
            btn.Foreground=B(key==route?"accent":"text");
        }
    }
    async void T022Route(string route,string? projectId)
    {
        if(t022Routing)return;
        t022Routing=true;
        try{
            var key=route=="project-settings"?"project-list":route;
            if(route=="scheduler"){Navigate("AI 스케줄러");return;}
            if(!t022Views.ContainsKey(key))return;
            bool work=key.StartsWith("work-",StringComparison.Ordinal)||key=="queue-legacy";
            // Only an explicit project selection changes controller selection. Do not
            // reset the task selection for a queue route, or query merely by tab entry.
            if(!work&&route!="project-settings"&&projectId!=null&&projectId!=t022ProjectId){
                var selected=await T022HostCall("project.select",T022Json(new{project_id=projectId}),CancellationToken.None);
                if(T022Field(selected,"ok").ValueKind!=JsonValueKind.True){status.Text="프로젝트 선택 실패 · 다시 조회하세요.";return;}
            }
            if(work)t022WorkRoute=key;else t022CollabRoute=key;
            Navigate(work?"작업 관리":"AI 협업");
            if(route=="project-settings"||route=="project-list"){
                // Wait for mounting/Loaded, without blocking the dispatcher.
                await Dispatcher.InvokeAsync(()=>{},System.Windows.Threading.DispatcherPriority.Loaded);
                await T022ProjectRouteAsync(route,projectId);
            }
        }catch(Exception){status.Text="화면 이동 실패 · 프로젝트와 상태를 다시 확인하세요.";}
        finally{t022Routing=false;}
    }
}
