using System;
using System.Linq;
using System.Collections.Generic;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Shapes;
using System.Windows.Media;
using System.Windows.Automation;
using static YongLink.T022GraphModel;

namespace YongLink;

internal sealed partial class MainWindow
{
    private FrameworkElement BuildT022GraphView(Func<string,JsonElement,CancellationToken,Task<JsonElement>> call,Action<string,string?> navigate)
    {
        var root=new StackPanel{Background=B("background"),Margin=new Thickness(12)};
        var status=Label("프로젝트 그래프 조회 대기",12,"muted");
        var approvalStatus=Label("계획 실행 승인 · 미확인",12,"muted");
        var summary=Label("",13);
        var metrics=new WrapPanel();
        var metricValues=new List<TextBlock>();
        foreach(var name in new[]{"계획 상태","작업","요청 예산","보고 토큰 목표"}){var v=Label("미확인",18);metricValues.Add(v);var tile=Card(Stack(Label(name,12,"muted"),v));tile.MinWidth=115;tile.Margin=new Thickness(0,0,8,8);metrics.Children.Add(tile);}
        var diagram=new ContentControl();
        var nodeButtons=new Dictionary<string,Button>(StringComparer.Ordinal);
        var detail=new TextBox{IsReadOnly=true,Height=220,IsUndoEnabled=false};
        StyleBox(detail,true); AutomationProperties.SetName(detail,"선택 작업 상세");
        var compact=new CheckBox{Content="간결한 목록 보기",Foreground=B("text"),Margin=new Thickness(0,5,0,5)};
        string? project=null,selected=null;
        Layout? layout=null;
        long revision=-1;
        JsonElement graphData=default,graphCaps=default;
        var uncertainPlans=new HashSet<string>(StringComparer.Ordinal);
        CancellationTokenSource? active=null;
        bool busy=false;
        var toolbar=new WrapPanel();
        var refresh=new Button();var settings=new Button();var git=new Button();var queue=new Button();var start=new Button();
        StyleButton(refresh,"새로고침");StyleButton(settings,"프로젝트 설정");StyleButton(git,"Git 변경 후보");StyleButton(queue,"작업 관리 / 대기열");StyleButton(start,"계획 승인 · 실행",true);
        refresh.Click+=async(_,_)=>await Load();settings.Click+=(_,_)=>navigate("project-settings",project);git.Click+=(_,_)=>navigate("project-git",project);
        queue.Click+=async(_,_)=>{
            if(busy||!CanQueue()||!root.IsLoaded)return;
            var c=active;if(c==null||revision<0)return;var taskId=selected;busy=true;refresh.IsEnabled=false;queue.IsEnabled=false;diagram.IsEnabled=false;start.IsEnabled=false;
            try{
                var r=await call("task.select",Request(new{project_id=project,task_id=taskId,expected_revision=revision,request_id=Guid.NewGuid().ToString("N")}),c.Token);
                if(!c.IsCancellationRequested && ReferenceEquals(c,active)){
                    if(Ok(r))navigate("work-queue",project);else status.Text=Error(r);
                }
            }catch(OperationCanceledException){}catch(Exception){if(!c.IsCancellationRequested)status.Text="작업 선택 실패";}
            finally{if(ReferenceEquals(c,active)){busy=false;refresh.IsEnabled=true;queue.IsEnabled=CanQueue();diagram.IsEnabled=true;UpdateApproval();}}
        };
        start.Click+=async(_,_)=>await StartPlan();
        queue.IsEnabled=false; settings.IsEnabled=false;git.IsEnabled=false;start.IsEnabled=false;
        foreach(var b in new[]{refresh,settings,git,queue,start}){b.Margin=new Thickness(0,0,6,6);toolbar.Children.Add(b);}
        root.Children.Add(Label("개발 그래프",22));root.Children.Add(toolbar);root.Children.Add(status);root.Children.Add(approvalStatus);root.Children.Add(summary);root.Children.Add(metrics);
        root.Children.Add(Label("DAG · 분기는 병렬 실행을 보장하지 않습니다.",12,"muted"));
        root.Children.Add(compact);root.Children.Add(diagram);root.Children.Add(Label("선택 작업 · 의존성 / 시도 / 검증",16));root.Children.Add(detail);
        root.Children.Add(Label("계획 수정은 프로젝트 설정에서 진행합니다. 검토한 계획만 승인하며, 실제 승인 및 등록은 백엔드 권한 검증이 필요합니다.",12,"muted"));
        void Select(Node n){
            selected=n.Id;
            foreach(var item in nodeButtons){var node=layout?.Nodes.FirstOrDefault(x=>x.Id==item.Key);item.Value.BorderBrush=B(item.Key==selected?"accent":S(node?.Data??default,"state") switch {"completed"=>"success","failed"=>"limit","running"=>"accent","blocked_dependency" or "blocked_approval" or "blocked_quota" or "blocked_budget"=>"warning",_=>"border"});}
            queue.IsEnabled=CanQueue()&&!busy;
            var d=n.Data;var agent=Get(d,"agent");
            var attempts=Rows(d,"attempts");
            var blocked=n.Depends.Where(id=>layout?.Nodes.FirstOrDefault(x=>x.Id==id) is not Node dep||S(dep.Data,"state")!="completed").ToArray();
            var history=attempts.Length==0?"상세 시도 이력은 대기열에서 확인":string.Join("\n",attempts.Take(100).Select(a=>Display(a,"attempt_id")+" · "+State(S(a,"state"))+" · "+Display(a,"reason")));
            detail.Text= n.Id+" · "+Display(d,"title")+"\n역할/단계: "+Display(d,"role")+" / "+Display(d,"stage")+
                "\n상태: "+State(S(d,"state"))+" · "+Display(d,"reason")+"\n담당: "+Display(agent,"provider_id")+" / "+Display(agent,"model_id")+
                "\n선행 작업: "+(n.Depends.Length==0?"없음":string.Join(", ",n.Depends))+
                "\n선행 상태: "+string.Join(", ",n.Depends.Select(id=>id+" ["+State(layout?.Nodes.FirstOrDefault(x=>x.Id==id) is Node dep?S(dep.Data,"state"):"")+"]"))+
                "\n미완료 선행 작업 (UI 진단): "+(blocked.Length==0?"없음":string.Join(", ",blocked))+"\n시도: "+Num(d,"attempt_count")+" / "+Num(d,"attempt_limit")+" · usage: "+Display(d,"usage_id")+
                "\n후보: "+Display(d,"candidate_id")+"\n허용 경로: "+string.Join(", ",Strings(d,"allowed_paths"))+"\n완료 기준: "+Display(d,"completion_criteria")+
                "\n수정 세대: "+Num(d,"repair_generation")+"\n단계별 상태: "+(Get(d,"stage_states").ValueKind==JsonValueKind.Object?
                    string.Join(" · ",Get(d,"stage_states").EnumerateObject().Select(v=>v.Name+": "+v.Value.ToString())):"미확인")+
                "\n"+history;
        }
        void Render(){
            nodeButtons.Clear();
            if(layout==null){diagram.Content=null;return;}
            var l=layout;
            string Caption(Node n)=>n.Id+" · "+Display(n.Data,"title")+"\n"+Display(n.Data,"role")+" / "+Display(n.Data,"stage")+" · "+State(S(n.Data,"state"));
            if(compact.IsChecked==true||l.Errors.Length>0||l.Nodes.Length>80){
                var list=new ListBox{Height=300,ItemsSource=l.Nodes.Select(n=>Caption(n)+"\n← "+string.Join(", ",n.Depends)).ToArray(),Background=B("surface"),Foreground=B("text"),BorderBrush=B("border")};
                AutomationProperties.SetName(list,"개발 작업 목록");
                VirtualizingStackPanel.SetIsVirtualizing(list,true);VirtualizingStackPanel.SetVirtualizationMode(list,VirtualizationMode.Recycling);
                list.SelectionChanged+=(_,_)=>{if(list.SelectedIndex>=0)Select(l.Nodes[list.SelectedIndex]);};
                diagram.Content=list;
                list.SelectedIndex=Array.FindIndex(l.Nodes,n=>n.Id==selected);return;
            }
            var positions=new Dictionary<string,Point>(StringComparer.Ordinal);
            int maxRows=l.Nodes.GroupBy(n=>l.Levels[n.Id]).Select(g=>g.Count()).DefaultIfEmpty(1).Max();
            var canvas=new Canvas{Background=B("surface"),ClipToBounds=true};
            const double w=194,h=92,dx=238,dy=112;
            foreach(var group in l.Nodes.GroupBy(n=>l.Levels[n.Id])){
                int row=0;foreach(var n in group)positions[n.Id]=new Point(12+group.Key*dx,12+(maxRows-group.Count())*dy/2+row++*dy);
            }
            canvas.Width=Math.Max(220,positions.Values.Select(p=>p.X+w+12).DefaultIfEmpty(220).Max());
            canvas.Height=Math.Max(120,positions.Values.Select(p=>p.Y+h+12).DefaultIfEmpty(120).Max());
            foreach(var n in l.Nodes)foreach(var d in n.Depends){
                var a=positions[d];var b=positions[n.Id];var x=a.X+w;var y=a.Y+h/2;var end=b.Y+h/2;var mid=(x+b.X)/2;
                var line=new Polyline{Stroke=B("muted"),StrokeThickness=1.4,IsHitTestVisible=false,Points=new PointCollection{new Point(x,y),new Point(mid,y),new Point(mid,end),new Point(b.X,end)}};
                canvas.Children.Add(line);
                canvas.Children.Add(new Polyline{Stroke=B("muted"),StrokeThickness=1.4,IsHitTestVisible=false,Points=new PointCollection{new Point(b.X-7,end-4),new Point(b.X,end),new Point(b.X-7,end+4)}});
            }
            foreach(var n in l.Nodes){
                var b=Btn("",()=>Select(n));b.Width=w;b.Height=h;
                b.BorderBrush=B(n.Id==selected?"accent":S(n.Data,"state") switch {"completed"=>"success","failed"=>"limit","running"=>"accent","blocked_dependency" or "blocked_approval" or "blocked_quota" or "blocked_budget"=>"warning",_=>"border"});
                b.Content=new TextBlock{Text=Caption(n),TextWrapping=TextWrapping.Wrap,TextTrimming=TextTrimming.CharacterEllipsis,Foreground=B("text")};
                b.ToolTip=Caption(n)+"\n← "+string.Join(", ",n.Depends);AutomationProperties.SetName(b,Caption(n));
                nodeButtons[n.Id]=b;Canvas.SetLeft(b,positions[n.Id].X);Canvas.SetTop(b,positions[n.Id].Y);canvas.Children.Add(b);
            }
            diagram.Content=new ScrollViewer{Height=350,HorizontalScrollBarVisibility=ScrollBarVisibility.Auto,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Content=canvas};
        }
        async Task Load(){
            if(busy||!root.IsLoaded||active==null)return;
            var c=active;var priorProject=project;project=null;busy=true;refresh.IsEnabled=false;queue.IsEnabled=false;settings.IsEnabled=false;git.IsEnabled=false;start.IsEnabled=false;graphData=graphCaps=default;
            diagram.Content=null;nodeButtons.Clear();detail.Text="";summary.Text="";foreach(var v in metricValues)v.Text="미확인";layout=null;diagram.IsEnabled=true;revision=-1;status.Text="저장 그래프 조회 중";approvalStatus.Text="계획 실행 승인 · 조회 중";
            try{
                var p=await call("project.get",Request(new{}),c.Token);
                if(c.IsCancellationRequested||!ReferenceEquals(c,active))return;
                if(!Ok(p)){status.Text=Error(p);return;}
                var pd=Get(p,"data");var projectData=Get(pd,"project");if(projectData.ValueKind!=JsonValueKind.Object)projectData=pd;
                var id=S(projectData,"id");if(id.Length==0){status.Text="선택 프로젝트 없음";return;}
                if(priorProject!=id)selected=null;project=id;settings.IsEnabled=git.IsEnabled=true;
                var r=await call("graph.get",Request(new{project_id=id}),c.Token);
                if(c.IsCancellationRequested||!ReferenceEquals(c,active))return;
                if(!Ok(r)){status.Text=Error(r);return;}
                var data=Get(r,"data");
                if(S(data,"project_id")!=id||Get(data,"tasks").ValueKind!=JsonValueKind.Array){status.Text="그래프 프로젝트/작업 계약 미확인";return;}
                var rows=Rows(data,"tasks").Select(x=>x.Clone()).ToArray();
                revision=T022GraphModel.Number(r,"revision")??-1;
                if(rows.Any(t=>S(t,"project_id")!=id)){status.Text="다른 프로젝트 작업 포함 · 표시 차단";return;}
                layout=Analyze(rows);graphData=data.Clone();graphCaps=Get(r,"capabilities").ValueKind==JsonValueKind.Object?Get(r,"capabilities").Clone():default;
                summary.Text=Display(projectData,"name")+" · 그래프 "+Display(data,"graph_id");
                metricValues[0].Text=State(S(projectData,"state"));metricValues[1].Text=rows.Length.ToString();metricValues[2].Text=Num(Get(projectData,"budget"),"attempt_limit");metricValues[3].Text=Num(Get(projectData,"budget"),"token_target");
                status.Text=(True(data,"read_only")?"조회 전용 · "+Display(data,"reason")+" · ":"")+(rows.Length==0?"저장된 작업 없음":layout.Errors.Length==0?"의존성 구조 확인 · 실행 적격성은 별도":"DAG 오류: "+string.Join(" / ",layout.Errors));
                if(layout.Nodes.Length>0)Select(layout.Nodes.FirstOrDefault(n=>n.Id==selected)??layout.Nodes[0]);
                Render();
            }catch(OperationCanceledException){}catch(Exception){if(!c.IsCancellationRequested)status.Text="그래프 조회 실패";}
            finally{if(ReferenceEquals(c,active)){busy=false;refresh.IsEnabled=true;queue.IsEnabled=CanQueue();UpdateApproval();}}
        }
        bool CanQueue()=>project!=null&&selected!=null&&revision>=0&&layout?.Nodes.Any(n=>n.Id==selected)==true&&S(graphData,"source")!="legacy_t012";
        void UpdateApproval(){
            start.IsEnabled=CanStart();start.Opacity=start.IsEnabled?1:0.55;
            approvalStatus.Text=start.IsEnabled?"검토된 계획 · 명시 승인 필요":S(graphData,"source")=="legacy_t012"?"기존 T012 조회 전용 · 실행 승인 및 대기열 연결 미지원": "계획 실행 승인 차단 · 검토된 최신 계획/실행 capability 필요";
        }
        bool CanStart()=>!busy&&active!=null&&project!=null&&revision>=0&&layout is {Errors.Length:0,Nodes.Length:>0}&&
            T022GraphModel.PlanReady(graphData,graphCaps)&&!uncertainPlans.Contains(project+"|"+S(graphData,"graph_id"));
        async Task StartPlan(){
            if(!CanStart()||active==null)return;
            var c=active;var id=project;var graphId=S(graphData,"graph_id");var hash=S(graphData,"plan_sha");var rev=revision;
            var decision=ThemedDialog(this,"검토한 그래프 "+graphId+"\n계획 SHA "+hash+"\n작업 "+layout!.Nodes.Length+"개 · 승인된 범위에 한해 대기열 등록을 요청합니다. 실제 실행 권한/예산은 별도 검증됩니다.","계획 승인 · 실행",MessageBoxButton.YesNo,MessageBoxImage.Question);
            if(decision!=MessageBoxResult.Yes||!CanStart()||!ReferenceEquals(c,active)||revision!=rev||project!=id)return;
            var key=id+"|"+graphId;uncertainPlans.Add(key);busy=true;start.IsEnabled=false;refresh.IsEnabled=false;queue.IsEnabled=false;diagram.IsEnabled=false;
            string result="승인 결과 미확인 · 자동 재시도 없음";
            try{
                var r=await call("plan.approve_start",Request(new{project_id=id,expected_revision=rev,request_id=Guid.NewGuid().ToString("N"),payload=new{graph_id=graphId,plan_sha=hash}}),c.Token);
                if(!c.IsCancellationRequested&&ReferenceEquals(c,active))result=Ok(r)?"승인 요청 응답 확인 · 저장 상태 재조회":Error(r);
            }catch(OperationCanceledException){}catch(Exception){}
            finally{if(ReferenceEquals(c,active)){busy=false;await Load();if(ReferenceEquals(c,active))status.Text=result+" · "+status.Text;}}
        }
        compact.Checked+=(_,_)=>Render();compact.Unchecked+=(_,_)=>Render();
        root.Loaded+=async(_,_)=>{if(active!=null)return;active=new CancellationTokenSource();await Load();};
        root.Unloaded+=(_,_)=>{var c=active;active=null;busy=false;c?.Cancel();c?.Dispose();nodeButtons.Clear();start.IsEnabled=queue.IsEnabled=false;};
        var viewer=Scroll(root);viewer.Background=B("background");return viewer;
    }
}
