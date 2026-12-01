using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Threading;
using static YongLink.T022QueueModel;

namespace YongLink;

internal sealed partial class MainWindow
{
    private FrameworkElement BuildT022QueueView(Func<string,JsonElement,CancellationToken,Task<JsonElement>> call,Action<string,string?> navigate)
        =>new T022QueuePanel(call,navigate,(title,message)=>ThemedDialog(this,message,title,MessageBoxButton.YesNo)==MessageBoxResult.Yes);
}

internal sealed class T022QueuePanel : ScrollViewer
{
    readonly Func<string,JsonElement,CancellationToken,Task<JsonElement>> call;
    readonly Action<string,string?> navigate;
    readonly Func<string,string,bool> confirm;
    readonly StackPanel body=new(){Margin=new Thickness(4)};
    readonly TextBlock notice=Text("대기열 상태 미확인",12,"muted"), detail=Text("작업을 선택하세요."), scheduler=Text("스케줄러 미확인 · 전역 동시 실행 상한 1");
    readonly TextBlock other=Text("논리 작업 집계 미확인",12,"muted");
    readonly Dictionary<string,TextBlock> metrics=new();
    readonly Dictionary<string,Button> commands=new();
    readonly ListBox list=new(){Height=260,MinWidth=0};
    readonly ComboBox projects=new(){MinWidth=118},roles=new(){MinWidth=110},states=new(){MinWidth=130},sort=new(){MinWidth=115},priority=new(){MinWidth=76};
    readonly TextBox logs=new(){IsReadOnly=true,TextWrapping=TextWrapping.Wrap,AcceptsReturn=true,Height=146,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
    readonly Button refresh,graph,git,log,nextLog;
    readonly DispatcherTimer timer;
    readonly Grid panels=new();
    readonly Border listCard,detailCard,logsCard,schedulerCard;
    Row[] rows=Array.Empty<Row>();
    Row? selectedDetail;
    long revision=-1,listRevision=-1;
    (string,string,string,string)? logKey;
    string? cursor;
    bool busy,rebuilding,refreshOnActivation;
    CancellationTokenSource? operation;
    string? pendingNotice;
    internal T022QueuePanel(Func<string,JsonElement,CancellationToken,Task<JsonElement>> call,Action<string,string?> navigate,Func<string,string,bool> confirm)
    {
        this.call=call;this.navigate=navigate;this.confirm=confirm;
        SetResourceReference(Control.BackgroundProperty,"background");
        Content=body;VerticalScrollBarVisibility=ScrollBarVisibility.Auto;HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled;
        AutomationProperties.SetName(this,"협업 실행 대기열");
        body.Children.Add(Text("작업 관리 / 협업 실행 제어",12,"muted"));
        body.Children.Add(Text("실행 대기열",23));
        refresh=MakeButton("대기열 새로고침",async()=>await RefreshAsync());
        graph=MakeButton("개발 그래프",async()=>await RouteAsync("project-graph"));
        git=MakeButton("Git 변경 후보",async()=>await RouteAsync("project-git"));
        body.Children.Add(Wrap(refresh,graph,git,MakeButton("AI 스케줄러",()=>navigate("scheduler",null))));
        body.Children.Add(notice);
        var cards=new WrapPanel();
        foreach(var (key,title) in new[]{("waiting","대기"),("running","실행"),("completed","완료"),("failed","실패")}){
            var value=Text("—",24);metrics.Add(key,value);
            var card=Card(Stack(Text(title,13,"muted"),value));card.MinWidth=102;cards.Children.Add(card);
        }
        body.Children.Add(cards);body.Children.Add(other);
        Setup(projects,"프로젝트");Setup(roles,"역할");Setup(states,"상태");Setup(sort,"정렬");Setup(priority,"새 우선순위");
        SetChoices(projects,new[]{new Choice("","전체 프로젝트")},"");
        SetChoices(roles,new[]{new Choice("","전체 역할"),new Choice("planner","Planner"),new Choice("worker","Worker"),new Choice("validator","Validator"),new Choice("unknown","미확인")},"");
        SetChoices(states,new[]{new Choice("","전체 상태")}.Concat(States.Select(s=>new Choice(s,StateLabel(s)))),"");
        SetChoices(sort,new[]{new Choice("active","실행 우선"),new Choice("priority","우선순위")},"active");
        priority.ItemsSource=Enumerable.Range(-10,21).ToArray();priority.SelectedItem=0;
        body.Children.Add(Wrap(projects,states,roles,sort));
        foreach(var combo in new[]{projects,states,roles,sort})combo.SelectionChanged+=async(_,_)=>{if(!rebuilding&&!busy){ApplyFilters();if(combo==projects)await RefreshAsync();else await ReadSelectionAsync();}};
        list.SetResourceReference(Control.BackgroundProperty,"raised");list.SetResourceReference(Control.ForegroundProperty,"text");
        list.SetResourceReference(Control.BorderBrushProperty,"border");
        AutomationProperties.SetName(list,"작업 및 실행 시도 목록");
        VirtualizingPanel.SetIsVirtualizing(list,true);VirtualizingPanel.SetVirtualizationMode(list,VirtualizationMode.Recycling);
        ScrollViewer.SetCanContentScroll(list,true);ScrollViewer.SetHorizontalScrollBarVisibility(list,ScrollBarVisibility.Disabled);
        var template=new DataTemplate();var text=new FrameworkElementFactory(typeof(TextBlock));
        text.SetBinding(TextBlock.TextProperty,new Binding("Text"));text.SetValue(TextBlock.TextWrappingProperty,TextWrapping.Wrap);
        text.SetValue(FrameworkElement.MarginProperty,new Thickness(3,4,3,4));template.VisualTree=text;list.ItemTemplate=template;
        list.SelectionChanged+=async(_,_)=>{if(!rebuilding&&!busy)await ReadSelectionAsync();};
        listCard=Card(Stack(Text("작업 목록 · 논리 작업 / 시도",16),list,Text("협업 작업 및 연결 미확인 기존 작업(읽기 전용) · 직접 등록/실행 없음",12,"muted")));
        var actions=new WrapPanel();
        foreach(var (action,label) in new[]{("pause","프로젝트 일시정지"),("resume","프로젝트 재개"),("stop","중단 요청"),("cancel","대기 작업 취소"),("recover","상태 복구"),("retry","새 시도 요청"),("priority","우선순위 변경")}){
            var key=action;var b=MakeButton(label,async()=>await ExecuteAsync(key));commands.Add(action,b);actions.Children.Add(b);
        }
        detailCard=Card(Stack(Text("선택 작업",16),detail,actions,Wrap(Text("우선순위",12,"muted"),priority),
            Text("일시정지는 신규 배정만 보류합니다. 중단/취소는 종료 확인 전 완료가 아닙니다. 복구는 재실행하지 않습니다.",12,"muted")));
        log=MakeButton("표시용 로그 / 이벤트 조회",async()=>await ReadLogsAsync(false));
        nextLog=MakeButton("다음 로그",async()=>await ReadLogsAsync(true));
        AutomationProperties.SetName(logs,"비식별 실행 이벤트");logs.Text="작업 선택 후 조회";
        logsCard=Card(Stack(Text("실행 이벤트",16),Wrap(log,nextLog),logs));
        schedulerCard=Card(Stack(Text("스케줄러 상태",16),scheduler,Text("공식 쿼터 및 관측 예산만 표시 · 미확인 상태는 배정 불가",12,"muted")));
        body.Children.Add(panels);
        foreach(var c in new[]{listCard,detailCard,logsCard,schedulerCard})panels.Children.Add(c);
        LayoutPanels(false);SizeChanged+=(_,_)=>LayoutPanels(ActualWidth>=700);
        timer=new DispatcherTimer(DispatcherPriority.Background){Interval=TimeSpan.FromSeconds(8)};
        timer.Tick+=async(_,_)=>{if(IsLoaded&&IsVisible&&!busy)await RefreshAsync();};
        Loaded+=async(_,_)=>await ActivateAsync();
        Unloaded+=(_,_)=>Deactivate();
        IsVisibleChanged+=async(_,_)=>{if(!IsVisible)Deactivate();else await ActivateAsync();};
        UpdateButtons();
    }
    static TextBlock Text(string value,int size=13,string color="text"){
        var t=new TextBlock{Text=value,FontSize=size,TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,2,0,5),FontWeight=size>=16?FontWeights.SemiBold:FontWeights.Normal};
        t.SetResourceReference(TextBlock.ForegroundProperty,color);return t;
    }
    static Border Card(UIElement child){
        var b=new Border{Child=child,Padding=new Thickness(12),Margin=new Thickness(3),CornerRadius=new CornerRadius(8),BorderThickness=new Thickness(1)};
        b.SetResourceReference(Border.BackgroundProperty,"surface");b.SetResourceReference(Border.BorderBrushProperty,"border");return b;
    }
    static StackPanel Stack(params UIElement[] children){var s=new StackPanel();foreach(var c in children)s.Children.Add(c);return s;}
    static WrapPanel Wrap(params UIElement[] children){var w=new WrapPanel();foreach(var c in children)w.Children.Add(c);return w;}
    static Button MakeButton(string title,Action action){
        var b=new Button{Content=title,Margin=new Thickness(2),Padding=new Thickness(8,6,8,6),MinHeight=32};
        b.SetResourceReference(Control.BorderBrushProperty,"border");b.BorderThickness=new Thickness(1);b.Click+=(_,_)=>action();return b;
    }
    sealed record Choice(string Id,string Caption){public override string ToString()=>Caption;}
    static string ChoiceId(ComboBox c)=>(c.SelectedItem as Choice)?.Id??"";
    static void Setup(ComboBox c,string name){AutomationProperties.SetName(c,name);c.Margin=new Thickness(3);}
    static void SetChoices(ComboBox c,IEnumerable<Choice> choices,string selected){
        var a=choices.ToArray();if(c.ItemsSource is Choice[] previous&&previous.SequenceEqual(a))return;
        c.ItemsSource=a;c.SelectedItem=a.FirstOrDefault(x=>x.Id==selected)??a.FirstOrDefault();
    }
    void LayoutPanels(bool wide){
        if(panels.ColumnDefinitions.Count==(wide?2:1))return;
        panels.ColumnDefinitions.Clear();panels.RowDefinitions.Clear();
        panels.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(wide?1.5:1,GridUnitType.Star)});
        if(wide)panels.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(1,GridUnitType.Star)});
        for(int i=0;i<(wide?2:4);i++)panels.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        int n=0;foreach(var p in new[]{listCard,detailCard,logsCard,schedulerCard}){Grid.SetRow(p,wide?n/2:n);Grid.SetColumn(p,wide?n%2:0);n++;}
    }
    async Task ActivateAsync(){if(!IsLoaded||!IsVisible||timer.IsEnabled)return;timer.Start();if(busy){refreshOnActivation=true;return;}await RefreshAsync();}
    void Deactivate(){timer.Stop();refreshOnActivation=false;operation?.Cancel();InvalidateDetail();ClearLogs();detail.Text="비활성 화면 · 상세 재조회 필요";}
    void ClearLogs(){cursor=null;logKey=null;logs.Text="표시용 로그를 조회하세요.";}
    void InvalidateDetail(){selectedDetail=null;revision=-1;UpdateButtons();}
    void UpdateButtons(){
        refresh.IsEnabled=!busy;list.IsEnabled=!busy;
        foreach(var c in new[]{projects,roles,states,sort,priority})c.IsEnabled=!busy;
        var ready=!busy&&selectedDetail!=null&&revision>=0;
        foreach(var kv in commands)kv.Value.IsEnabled=ready&&Allowed(selectedDetail!,kv.Key);
        graph.IsEnabled=ready&&selectedDetail!.Identified;git.IsEnabled=ready&&selectedDetail!.Identified&&selectedDetail.Candidate!="";
        log.IsEnabled=ready;nextLog.IsEnabled=ready&&cursor!=null;
    }
    async Task RunAsync(Func<CancellationToken,Task> action){
        if(busy)return;busy=true;using var c=new CancellationTokenSource();operation=c;UpdateButtons();
        try{await action(c.Token);}
        catch(OperationCanceledException){pendingNotice=null;InvalidateDetail();ClearLogs();notice.Text="요청 종료 · 결과 미확인, 새로고침 필요";}
        catch(Exception){pendingNotice=null;InvalidateDetail();ClearLogs();notice.Text="상태 조회 또는 명령 결과 미확인 · 새로고침 필요";}
        finally{operation=null;busy=false;UpdateButtons();if(refreshOnActivation){refreshOnActivation=false;if(IsLoaded&&IsVisible)await RefreshAsync();}}
    }
    internal Task RefreshAsync()=>RunAsync(RefreshCoreAsync);
    async Task RefreshCoreAsync(CancellationToken ct){
        InvalidateDetail();
        var result=await call("queue.list",JsonSerializer.SerializeToElement(new{payload=new{limit=200}}),ct);
        ct.ThrowIfCancellationRequested();
        var loaded=Ok(result)?Rows(P(result,"data")):null;
        if(loaded==null){
            rows=Array.Empty<Row>();listRevision=-1;ClearLogs();ApplyFilters();foreach(var m in metrics.Values)m.Text="—";
            other.Text="논리 작업 집계 미확인";detail.Text="대기열 미연결 또는 데이터 오류";logs.Text="로그 미확인";scheduler.Text="스케줄러 미확인 · 전역 동시 실행 상한 1";
            notice.Text=pendingNotice??Error(result);pendingNotice=null;return;
        }
        listRevision=N(result,"revision")!.Value;rows=loaded;rebuilding=true;
        try{
            var previous=ChoiceId(projects);
            SetChoices(projects,new[]{new Choice("","전체 프로젝트")}.Concat(rows.Where(r=>r.Project!="").GroupBy(r=>r.Project).OrderBy(g=>g.Key)
                .Select(g=>new Choice(g.Key,Clip(S(g.First().Raw,"project_name",g.Key),60)))),previous);
        }finally{rebuilding=false;}
        ApplyFilters();
        var counts=Counts(rows);
        var incomplete=P(P(result,"data"),"correlation_complete").ValueKind==JsonValueKind.False||rows.Any(r=>!r.Identified);
        foreach(var m in metrics)m.Value.Text=incomplete?"—":Show(counts[m.Key]);
        other.Text=incomplete?"협업 논리 작업 집계 미확인 · 연결된 작업 "+counts.Values.Sum()+"개 / 미연결 행 "+rows.Count(r=>!r.Identified)+"건 (조회 최대 200)":
            "조회된 목록 기준 · 전체 프로젝트 논리 작업 "+counts.Values.Sum()+"개 / 기타 "+counts["other"]+"개 · 시도 "+rows.Length+"건 (최대 200)";
        notice.Text=pendingNotice??(incomplete?"프로젝트/작업 연결 미확인 · 기존 행 읽기 전용":rows.Length==0?"등록된 협업 실행 작업 없음":"최신 조회 상태 · 전역 동시 실행 상한 1");pendingNotice=null;
        await SelectionCoreAsync(ct,false);
        try{
            var s=await call("scheduler.get",JsonSerializer.SerializeToElement(new{project_id=ChoiceId(projects)==""?null:ChoiceId(projects)}),ct);
            ct.ThrowIfCancellationRequested();var d=P(s,"data");
            scheduler.Text=Ok(s)&&N(d,"runtime_max_parallel")==1&&True(d,"configured")?
                "동시 실행: "+Show(N(d,"active_count"))+" / 1\n프로젝트 요청 관측: "+Show(N(d,"observed_attempts"))+" / "+Show(N(d,"attempt_limit"))+
                "\n보고 토큰: "+Show(N(d,"observed_tokens"))+" / 목표 "+Show(N(d,"token_target"))+"\n다음 작업: "+Show(S(d,"next_task_id"))+
                "\n정책: "+Show(S(d,"policy_mode"))+
                "\n강제 토큰 상한: "+(True(d,"hard_token_cap_enforced")?Show(N(d,"hard_token_cap")):"미확인 / 강제 상한 아님")+
                "\n원장 토큰 예산: "+Show(N(d,"ledger_token_limit"))+" · 예약 시도 상한: "+Show(N(d,"ledger_attempt_token_cap"))+
                "\n사용량 미확인 시도: "+Show(N(d,"unknown_attempts"))+" · 토큰 미확인: "+Show(N(d,"token_unknown_attempts"))+
                "\n예약: "+Show(N(d,"reservation_count"))+"\n배정 사유: "+Show(S(d,"reason")):"스케줄러 미연결 / 상태 미확인 · 전역 동시 실행 상한 1 · 자동 실행 차단";
        }catch(OperationCanceledException){throw;}catch(Exception){scheduler.Text="스케줄러 조회 실패 · 상태 미확인";}
    }
    void ApplyFilters(){
        var old=(list.SelectedItem as Row)?.Key;
        var visible=Filter(rows,ChoiceId(projects),ChoiceId(roles),ChoiceId(states),ChoiceId(sort)=="priority");
        rebuilding=true;
        try{
            // Keep scroll position on equivalent polling snapshots; replace only changed rows.
            var existing=(list.ItemsSource as Row[])??Array.Empty<Row>();
            if(!existing.Select(r=>(r.Key,r.Text)).SequenceEqual(visible.Select(r=>(r.Key,r.Text))))
                list.ItemsSource=visible;
            var shown=(list.ItemsSource as Row[])??visible;
            list.SelectedItem=shown.FirstOrDefault(r=>old.HasValue&&r.Key==old.Value)??(old.HasValue?null:shown.FirstOrDefault());
        }finally{rebuilding=false;}
    }
    internal Task ReadSelectionAsync()=>RunAsync(ct=>SelectionCoreAsync(ct,true));
    async Task SelectionCoreAsync(CancellationToken ct,bool resetLog){
        InvalidateDetail();
        if(resetLog)ClearLogs();
        var row=list.SelectedItem is Row shown?rows.FirstOrDefault(r=>r.Key==shown.Key):null;
        if(row==null||!row.Readable){ClearLogs();detail.Text="작업 선택 또는 프로젝트/작업/Job ID 미확인";logs.Text="로그 미확인";return;}
        if(logKey!=row.Key)ClearLogs();
        detail.Text=Describe(row)+"\n상세 확인 중 · 제어 비활성";
        var e=await call("queue.get",ReadRequest(row),ct);ct.ThrowIfCancellationRequested();
        var d=P(e,"data");var item=P(d,"item");if(item.ValueKind!=JsonValueKind.Object)item=d;
        var r=Parse(item);
        if(!Ok(e)||N(e,"revision")<listRevision||!Same(row,r)||rows.Count(x=>x.Key==row.Key)!=1){ClearLogs();detail.Text=Describe(row)+"\n상세 미연결 또는 ID/시도 변경 · 새로고침 필요";logs.Text="로그 미확인";return;}
        var raw=r.Raw.EnumerateObject().ToDictionary(x=>x.Name,x=>x.Value.Clone());
        raw["allowed_actions"]=JsonSerializer.SerializeToElement(A(r.Raw,"allowed_actions")
            .Where(a=>a.ValueKind==JsonValueKind.String&&True(P(e,"capabilities"),
                a.GetString()!.StartsWith("queue.",StringComparison.Ordinal)?a.GetString()!:"queue."+a.GetString()))
            .ToArray());
        selectedDetail=Parse(JsonSerializer.SerializeToElement(raw));revision=N(e,"revision")!.Value;detail.Text=Describe(r)+(r.LegacyReadOnly?"\n기존 독립 요청 · 협업 연결 미확인 · 읽기 전용":"");

    }
    static string Describe(Row r){
        var d=r.Raw;
        var deps=A(d,"depends_on").Where(x=>x.ValueKind==JsonValueKind.String).Select(x=>x.GetString());
        var progress=N(d,"progress");var elapsed=N(d,"elapsed_seconds");
        return "작업: "+Show(r.Title)+"\n프로젝트: "+Show(r.Project)+"\nTask / Job: "+Show(r.Task)+" / "+Show(r.Job)+
            "\n상태: "+StateLabel(r.Status)+"\n단계: "+Show(r.Stage)+"\n담당: "+Role(r.RoleId)+" · "+Show(r.Provider)+" / "+Show(r.Model)+
            "\n세대: "+Show(N(d,"stage_generation"))+"\n시도 ID: "+Show(r.Attempt)+"\n시도: "+Show(r.AttemptCount)+" / "+Show(r.AttemptLimit)+"\n우선순위: "+Show(r.Priority)+
            "\n대기/상태 사유: "+Show(r.Reason)+"\n선행 작업: "+(P(d,"depends_on").ValueKind==JsonValueKind.Array?(A(d,"depends_on").Length==0?"없음":string.Join(", ",deps)):"미확인")+
            "\n사용량 ID: "+Show(r.Usage)+"\n보고 토큰: "+Show(N(d,"observed_tokens"))+" · 예상 목표: "+Show(N(d,"token_target"))+
            "\n시작: "+Show(S(d,"started_at"))+"\n종료: "+Show(S(d,"finished_at"))+"\n경과(초): "+Show(elapsed)+
            "\n진행률: "+(progress is >=0 and <=100?progress+"% (보고값)":"미확인 · 단계만 표시")+"\n후보 ID: "+Show(r.Candidate);
    }
    internal Task ExecuteAsync(string action)=>RunAsync(async ct=>{
        var r=selectedDetail;var rev=revision;
        if(r==null||rev<0||!Allowed(r,action))return;
        int? p=action=="priority"&&priority.SelectedItem is int n?n:null;
        string explanation=action switch{
            "pause"=>"이 프로젝트의 신규 배정만 보류합니다. 실행 중 프로세스를 동결하지 않습니다.",
            "resume"=>"이 프로젝트의 배정 보류 해제를 요청합니다. 실제 배정은 조건 및 권한 검증 후 결정됩니다.",
            "stop"=>"실행 중 시도에 중단을 요청합니다. 실제 종료 확인 전 완료로 표시하지 않습니다.",
            "cancel"=>"대기 작업 취소를 요청합니다.","recover"=>"종료/사용량/lease 증거에 따른 상태 확인만 요청합니다. 자동 재실행하지 않습니다.",
            "retry"=>"이전 기록을 보존하고 새 시도를 요청합니다. 새 예산 및 실제 승인 검증이 필요합니다.",
            _=>"우선순위 "+p+" 변경을 요청합니다. 의존성/예산/권한을 우회하지 않습니다."};
        if(!confirm("실행 대기열 제어 확인",explanation+"\n프로젝트: "+r.Project+"\nTask: "+r.Task+"\nJob: "+r.Job+"\n시도: "+Show(r.Attempt)))return;
        ct.ThrowIfCancellationRequested();
        var request=Mutation(r,rev,action,Guid.NewGuid().ToString("N"),p);
        InvalidateDetail();notice.Text="명령 전달 중 · 상태 확정 전";detail.Text=Describe(r)+"\n명령 처리 중 · 결과 확인 필요";
        var result=await call("queue."+action,request,ct);ct.ThrowIfCancellationRequested();
        pendingNotice=Ok(result)?"명령 응답 수신 · 실제 상태 재조회 (종료/성공 확정 아님)":Error(result);
        await RefreshCoreAsync(ct); // Never automatically resubmit, including stale/timeout.
    });
    internal Task ReadLogsAsync(bool next)=>RunAsync(async ct=>{
        var r=selectedDetail;var rev=revision;if(r==null||rev<0||(next&&cursor==null))return;
        var e=await call("queue.log",Request(r,rev,payload:new{job_id=r.Job,cursor=next?cursor:null,limit=100,max_chars=16000}),ct);
        ct.ThrowIfCancellationRequested();var d=P(e,"data");
        if(!Ok(e)||S(d,"job_id")!=r.Job||S(d,"project_id")!=r.Project||S(d,"task_id")!=r.Task||S(d,"attempt_id")!=r.Attempt){
            ClearLogs();logs.Text="로그 미연결 또는 실행 시도 불일치";return;}
        logs.Text=r.LegacyReadOnly?LegacyEvents(r,d):Logs(d);logKey=r.Key;cursor=!r.LegacyReadOnly&&True(d,"redacted")&&P(d,"entries").ValueKind==JsonValueKind.Array?S(d,"next_cursor"):null;if(string.IsNullOrEmpty(cursor))cursor=null;
    });
    internal bool Polling=>timer.IsEnabled;
    internal int LayoutColumns=>panels.ColumnDefinitions.Count;
    internal string Metric(string key)=>metrics[key].Text;
    internal string SchedulerText=>scheduler.Text;
    internal void SelectProject(string id)=>projects.SelectedItem=projects.Items.Cast<Choice>().FirstOrDefault(c=>c.Id==id);
    internal void SelectRole(string id)=>roles.SelectedItem=roles.Items.Cast<Choice>().FirstOrDefault(c=>c.Id==id);
    internal bool CommandEnabled(string action)=>commands[action].IsEnabled;
    internal string DetailText=>detail.Text;
    internal string NoticeText=>notice.Text;
    internal string LogText=>logs.Text;
    internal int VisibleCount=>list.Items.Count;
    internal string? SelectedTask=>(list.SelectedItem as Row)?.Task;
    internal void SelectTask(string task)=>list.SelectedItem=list.Items.Cast<Row>().FirstOrDefault(r=>r.Task==task);
    internal void SelectState(string state)=>states.SelectedItem=states.Items.Cast<Choice>().FirstOrDefault(c=>c.Id==state);
    internal Task RouteAsync(string route)=>RunAsync(async ct=>{
        var r=selectedDetail;if(r==null||!r.Identified||revision<0||(route=="project-git"&&r.Candidate==""))return;
        var e=await call("task.select",Request(r,revision,Guid.NewGuid().ToString("N")),ct);ct.ThrowIfCancellationRequested();
        if(Ok(e))navigate(route,r.Project);else notice.Text=Error(e);
    });
}
