using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Threading;
using static YongLink.T022QueueModel;

namespace YongLink;

// Synthetic, read-only fixture; run in STA in Phase B, never from production navigation.
internal static class T022QueueSelfTest
{
    static int checks;
    static void Check(bool ok,string message){if(!ok)throw new InvalidOperationException("T022 U04: "+message);checks++;Console.WriteLine("PASS "+message);}
    static JsonElement J(object value)=>JsonSerializer.SerializeToElement(value);
    static JsonElement Envelope(object data,long revision=5)=>J(new{ok=true,revision,data,capabilities=All.ToDictionary(a=>"queue."+a,a=>true)});
    static JsonElement Failure(string code)=>J(new{ok=false,revision=5,data=new{},error=new{code}});
    static JsonElement Item(string task,string state,string[] actions,int count=1,string? attempt=null,string project="fixture-project",string role="worker")=>J(new{
        project_id=project,project_name="합성 프로젝트",task_id=task,job_id="job-"+task,attempt_id=attempt??"att-"+task,
        title="합성 "+task,role,state,stage="implement",provider_id="fixture-provider",model_id="fixture-model",
        priority=1,attempt_count=count,attempt_limit=3,allowed_actions=actions,candidate_id="candidate-"+task,
        depends_on=new[]{"plan"},observed_tokens=100L,token_target=300L,reason="fixture",usage_id="usage-"+task});
    static readonly string[] All={"pause","resume","stop","cancel","recover","retry","priority"};
    static void Pump(Task t){
        if(!t.IsCompleted){
            var frame=new DispatcherFrame();
            var dispatcher=Dispatcher.CurrentDispatcher;
            _=t.ContinueWith(_=>dispatcher.BeginInvoke(new Action(()=>frame.Continue=false)),TaskScheduler.Default);
            Dispatcher.PushFrame(frame);
        }
        t.GetAwaiter().GetResult();
    }
    internal static void Verify()
    {
        checks=0;
        Check(Thread.CurrentThread.GetApartmentState()==ApartmentState.STA,"STA required");
        // An independent STA console entry must install the WPF dispatcher context;
        // a real Application dispatcher already provides it.
        var previousContext=SynchronizationContext.Current;
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext(Dispatcher.CurrentDispatcher));
        try{VerifyCore();Console.WriteLine("T022 U04 assertions="+checks);}
        finally{SynchronizationContext.SetSynchronizationContext(previousContext);}
    }
    static void VerifyCore()
    {
        foreach(var state in States){
            var r=Parse(Item("A",state,All));
            Check(State(r.Status)==state&&StateLabel(state).Length>0,"state label "+state);
            Check(Allowed(r,"stop")== (state=="running"),"stop guard "+state);
            Check(Allowed(r,"cancel")== (Bucket(state)=="waiting"),"cancel guard "+state);
            Check(Allowed(r,"priority")== (Bucket(state)=="waiting"),"priority guard "+state);
            Check(Allowed(r,"retry")== (state is "failed" or "cancelled" or "interrupted"),"retry guard "+state);
            Check(Allowed(r,"recover")== (state is "running" or "cancel_requested" or "interrupted"),"recover guard "+state);
            Check(Allowed(r,"pause")== (state!="unknown")&&Allowed(r,"resume")== (state!="unknown"),"project control guard "+state);
        }
        Check(!Allowed(Parse(Item("A","running",Array.Empty<string>())),"stop"),"missing allowed action");
        Check(!Allowed(Parse(Item("A","running",All,attempt:"")),"stop"),"missing attempt");
        Check(!Allowed(Parse(Item("A","queued",All,project:"")),"cancel"),"missing project");
        Check(State("unrecognized")=="unknown"&&!Ok(J(new{ok=true,data=new{}})),"unknown envelope/state");
        var blocked=Parse(Item("B","blocked_quota",new[]{"cancel"}));
        Check(!Allowed(blocked,"priority")&&!Allowed(blocked,"retry"),"quota does not imply eligibility");
        var dependency=Parse(Item("B","blocked_dependency",Array.Empty<string>()));
        Check(!Allowed(dependency,"resume")&&!Allowed(dependency,"priority"),"dependency block no implicit dispatch");
        Check(!Allowed(Parse(Item("C","blocked_budget",Array.Empty<string>())),"priority"),"budget blocks unsupported priority");
        var extra=Parse(Item("V","queued",Array.Empty<string>(),project:"other-project",role:"validator"));
        Check(Filter(new[]{dependency,extra},"other-project","validator","",false).Single().Task=="V","project and role filter");
        Check(Filter(new[]{dependency,extra},"fixture-project","validator","",false).Length==0,"combined filter empty");
        var old=Parse(Item("A","failed",All,1,"attempt-old"));
        var current=Parse(Item("A","running",All,2,"attempt-new"));
        var counts=Counts(new[]{old,current,blocked});
        Check(counts["running"]==1&&counts["waiting"]==1&&counts["failed"]==0,"logical counts not attempts");
        Check(Counts(new[]{old,Parse(Item("A","queued",All,1,"attempt-conflict"))})["other"]==1,"conflicting attempts unknown");
        Check(Filter(new[]{old,current,blocked},"fixture-project","worker","running",false).Single().Attempt=="attempt-new","filter");
        var pause=Mutation(current,7,"pause","unique-fixture");
        Check(N(pause,"expected_revision")==7&&S(pause,"request_id")=="unique-fixture"&&S(P(pause,"payload"),"scope")=="project","pause scope");
        var stop=Mutation(current,7,"stop","another-id");
        Check(S(P(stop,"payload"),"scope")=="task"&&S(stop,"attempt_id")=="attempt-new"&&S(P(stop,"payload"),"job_id")=="job-A","stop identity");
        var priority=Mutation(Parse(Item("B","queued",All)),7,"priority","priority-id",3);
        Check(N(P(priority,"payload"),"priority")==3,"priority payload");
        Check(!Same(current,old),"attempt mismatch");
        var longLogs=J(new{redacted=true,entries=Enumerable.Range(0,150).Select(i=>new{at="fixture",message=new string('x',600)}).ToArray()});
        Check(Logs(longLogs).Length<=16000&&Logs(longLogs).Split('\n').Length<=100,"bounded log");
        Check(!Logs(J(new{redacted=false,entries=new[]{new{message="SECRET-FIXTURE"}}})).Contains("SECRET-FIXTURE"),"raw log denied");

        var data=new List<JsonElement>{Item("A","running",new[]{"stop","pause","resume"}),Item("B","blocked_dependency",Array.Empty<string>())};
        var calls=new List<(string action,JsonElement request)>();
        bool approve=true,unavailable=false,stale=false,badDetail=false,redacted=true,reenter=false,delay=false,legacyMode=false;
        string? route=null;
        T022QueuePanel? panel=null;
        TaskCompletionSource<JsonElement>? pending=null;
        Task<JsonElement> Call(string action,JsonElement request,CancellationToken ct){
            calls.Add((action,request.Clone()));
            switch(action){
                case "queue.list":
                    if(delay){pending=new(TaskCreationOptions.RunContinuationsAsynchronously);ct.Register(()=>pending.TrySetCanceled(ct));return pending.Task;}
                    return Task.FromResult(unavailable?Failure("unsupported"):Envelope(new{items=data.ToArray(),correlation_complete=!legacyMode}));
                case "queue.get":
                    return Task.FromResult(Envelope(new{item=data.Single(x=>S(x,"job_id")==S(P(request,"payload"),"job_id")&&S(x,"attempt_id")==S(request,"attempt_id"))},badDetail?4:5));
                case "scheduler.get":return Task.FromResult(Envelope(new{runtime_max_parallel=1,active_count=legacyMode?(int?)null:1,configured=!legacyMode}));
                case "queue.log":
                    if(legacyMode)return Task.FromResult(Envelope(new{job_id="legacy-job",project_id=(string?)null,task_id=(string?)null,attempt_id="legacy-attempt",
                        transcript_available=false,events=new[]{new{job_id="legacy-job",execution_id="legacy-attempt",attempt=1,state="running",stage="dispatching",at="2026-11-30T12:00:00Z",message="SECRET-FIXTURE"},new{job_id="legacy-job",execution_id="old-attempt",attempt=0,state="failed",stage="terminal",at="2026-11-30T11:00:00Z",message="SECRET-FIXTURE"}}}));
                    return Task.FromResult(Envelope(new{project_id=S(request,"project_id"),task_id=S(request,"task_id"),attempt_id=S(request,"attempt_id"),
                    job_id=S(P(request,"payload"),"job_id"),redacted,entries=new[]{new{at="fixture",message="safe fixture event"}},next_cursor="next"}));
                case "task.select":return Task.FromResult(Envelope(new{}));
                case "queue.pause":case "queue.resume":return Task.FromResult(Envelope(new{}));
                case "queue.recover":return Task.FromResult(Envelope(new{}));
                case "queue.cancel":data[1]=Item("B","cancelled",Array.Empty<string>());return Task.FromResult(Envelope(new{}));
                case "queue.priority":return Task.FromResult(Failure("not_ready"));
                case "queue.retry":
                    if(stale)return Task.FromResult(Failure("stale_revision"));
                    data[0]=Item("A","cancelled",Array.Empty<string>());
                    data.Add(Item("A","queued",new[]{"cancel"},2,"att-A-next"));return Task.FromResult(Envelope(new{}));
                case "queue.stop":
                    if(reenter)Pump(panel!.ExecuteAsync("stop")); // busy gate prevents duplicate submission
                    if(stale)return Task.FromResult(Failure("stale_revision"));
                    data[0]=Item("A","cancel_requested",new[]{"recover"});return Task.FromResult(Envelope(new{}));
                default:return Task.FromResult(Failure("unsupported"));
            }
        }
        panel=new T022QueuePanel(Call,(r,p)=>route=r,(_,_)=>approve);
        Check(calls.Count==0&&!panel.CommandEnabled("stop"),"construction passive");
        Pump(panel.RefreshAsync());
        Check(panel.SelectedTask=="A"&&panel.VisibleCount==2&&panel.CommandEnabled("stop")&&!panel.CommandEnabled("cancel"),"selected current snapshot");
        Check(calls.All(x=>x.action is "queue.list" or "queue.get" or "scheduler.get"),"read only refresh");
        Pump(panel.ExecuteAsync("pause"));
        Check(S(P(calls.Last(x=>x.action=="queue.pause").request,"payload"),"scope")=="project"&&panel.DetailText.Contains("실행 중"),"pause not process freeze");
        Pump(panel.ExecuteAsync("resume"));
        Check(S(P(calls.Last(x=>x.action=="queue.resume").request,"payload"),"scope")=="project"&&panel.DetailText.Contains("실행 중"),"resume no dispatch");
        Check(panel.DetailText.Contains("fixture-model")&&panel.DetailText.Contains("usage-A")&&panel.DetailText.Contains("100")&&panel.DetailText.Contains("우선순위: 1"),"detail actual fields");
        Pump(panel.RouteAsync("project-graph"));Check(route=="project-graph","task selection route");
        Pump(panel.ReadLogsAsync(false));Check(panel.LogText.Contains("safe fixture event"),"safe log display");
        Pump(panel.RefreshAsync());Pump(panel.ReadLogsAsync(true));
        Check(S(P(calls.Last(x=>x.action=="queue.log").request,"payload"),"cursor")=="next","log cursor survives same attempt refresh");
        redacted=false;Pump(panel.ReadLogsAsync(false));Check(!panel.LogText.Contains("safe fixture event"),"unredacted log hidden");redacted=true;
        approve=false;Pump(panel.ExecuteAsync("stop"));Check(!calls.Any(x=>x.action=="queue.stop"),"confirmation denied");approve=true;
        stale=true;Pump(panel.ExecuteAsync("stop"));Check(calls.Count(x=>x.action=="queue.stop")==1&&panel.NoticeText.Contains("다시 검토"),"stale no automatic retry");
        stale=false;reenter=true;Pump(panel.ExecuteAsync("stop"));Check(calls.Count(x=>x.action=="queue.stop")==2,"in-flight duplicate denied");
        Check(panel.DetailText.Contains("종료 확인 중")&&!panel.CommandEnabled("stop")&&panel.CommandEnabled("recover"),"ack not terminal");
        var recoveryStart=calls.Count;Pump(panel.ExecuteAsync("recover"));
        Check(calls.Skip(recoveryStart).Select(x=>x.action).SequenceEqual(new[]{"queue.recover","queue.list","queue.get","scheduler.get"})&&panel.DetailText.Contains("종료 확인 중"),"recover only reconcile no replay or fake terminal");
        var ids=calls.Where(x=>x.action=="queue.stop").Select(x=>S(x.request,"request_id")).ToArray();
        Check(ids.All(x=>x.Length>0)&&ids.Distinct().Count()==2,"fresh explicit command request IDs");
        data[0]=Item("A","cancelled",new[]{"retry"});Pump(panel.RefreshAsync());
        Check(panel.DetailText.Contains("취소됨")&&panel.CommandEnabled("retry"),"actual terminal snapshot");
        stale=true;Pump(panel.ExecuteAsync("retry"));
        Check(calls.Count(x=>x.action=="queue.retry")==1&&panel.NoticeText.Contains("다시 검토"),"stale retry never automatically repeated");
        stale=false;Pump(panel.ExecuteAsync("retry"));
        Check(calls.Count(x=>x.action=="queue.retry")==2&&panel.VisibleCount==3&&!panel.CommandEnabled("retry")&&panel.DetailText.Contains("취소됨"),"new attempt retains old selected history");
        data.RemoveAt(2);data[0]=Item("A","cancelled",new[]{"retry"});Pump(panel.RefreshAsync());
        panel.SelectState("blocked_dependency");Check(panel.VisibleCount==1,"state filter");
        panel.SelectTask("B");Check(!panel.CommandEnabled("retry")&&!panel.CommandEnabled("resume"),"blocked filter selection");
        Pump(panel.ExecuteAsync("priority"));Check(!calls.Any(x=>x.action=="queue.priority"),"priority denied by blocked allowed_actions");
        data[1]=Item("B","queued",new[]{"cancel","priority"});panel.SelectState("");Pump(panel.RefreshAsync());panel.SelectTask("B");
        Pump(panel.ExecuteAsync("priority"));Check(calls.Count(x=>x.action=="queue.priority")==1&&panel.NoticeText.Contains("안전 조건"),"backend budget/dependency rejection not bypassed");
        Pump(panel.ExecuteAsync("cancel"));Check(calls.Count(x=>x.action=="queue.cancel")==1&&panel.DetailText.Contains("취소됨"),"waiting cancel distinct from stop");
        data[1]=Item("B","blocked_dependency",Array.Empty<string>());Pump(panel.RefreshAsync());
        panel.SelectTask("A");Check(panel.SelectedTask=="A","selection restoration");
        badDetail=true;Pump(panel.RefreshAsync());Check(!panel.CommandEnabled("retry"),"stale detail disabled");badDetail=false;
        unavailable=true;Pump(panel.RefreshAsync());Check(panel.VisibleCount==0&&!panel.CommandEnabled("retry"),"unsupported fail closed");unavailable=false;
        Pump(panel.RefreshAsync());
        delay=true;var reading=panel.RefreshAsync();Check(pending!=null&&!reading.IsCompleted,"pending read fixture");
        panel.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));Pump(reading);
        Check(!panel.CommandEnabled("retry"),"unload cancels pending refresh");
        delay=false;Pump(panel.RefreshAsync());Check(panel.VisibleCount==2,"reattach refresh");
        panel.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));
        // Exact U05 legacy read-only envelope shape (synthetic data, actual schema).
        legacyMode=true;data.Clear();data.Add(J(new{job_id="legacy-job",project_id=(string?)null,task_id=(string?)null,attempt_id="legacy-attempt",state="running",stage="dispatching",attempt_count=1,attempt_limit=3,priority=0,allowed_actions=Array.Empty<string>(),reason="legacy_queue_unlinked"}));
        Pump(panel.RefreshAsync());
        Check(panel.VisibleCount==1&&panel.Metric("running")=="—"&&!panel.CommandEnabled("stop"),"U05 unlinked replacement leaves no stale command");
        panel.SelectTask("");
        Check(panel.VisibleCount==1&&panel.Metric("running")=="—"&&!panel.CommandEnabled("stop")&&panel.DetailText.Contains("읽기 전용"),"U05 unlinked rows no false zero and no mutation");
        Check(panel.SchedulerText.Contains("자동 실행 차단"),"U05 scheduler configured false");
        Pump(panel.ReadLogsAsync(false));Check(panel.LogText.Contains("실행 전달")&&!panel.LogText.Contains("SECRET-FIXTURE")&&!panel.LogText.Contains("실패"),"U05 structured event exact attempt only");
        var emptyCalls=calls.Count;Pump(panel.ExecuteAsync("recover"));Pump(panel.RouteAsync("project-graph"));
        Check(calls.Count==emptyCalls,"U05 unlinked no recovery or graph route");
        data.Clear();Pump(panel.RefreshAsync());Check(panel.VisibleCount==0&&panel.Metric("running")=="—","U05 incomplete empty not zero");
        legacyMode=false;data.Add(Item("A","running",new[]{"stop","pause"}));data.Add(Item("B","blocked_dependency",Array.Empty<string>()));
        data.Add(Item("V","completed",Array.Empty<string>(),project:"other-project",role:"validator"));
        Pump(panel.RefreshAsync());panel.SelectProject("other-project");panel.SelectRole("validator");
        Check(panel.VisibleCount==1&&panel.SelectedTask=="V","view project and role controls");
        panel.SelectProject("");panel.SelectRole("");panel.SelectTask("A");Pump(panel.RefreshAsync());
        // Mounted WPF test, using actual 8-second timer and offscreen rendering.
        if(!string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("T022_QUEUE_SOURCE"))){
            Check(Application.Current!=null,"mounted application required");Mounted(panel,()=>calls.Count(x=>x.action=="queue.list"));
        }
    }
    static void Mounted(T022QueuePanel panel,Func<int> lists)
    {
        var root=Environment.GetEnvironmentVariable("T022_QUEUE_SOURCE");
        var evidence=Environment.GetEnvironmentVariable("T022_QUEUE_EVIDENCE");
        if(string.IsNullOrWhiteSpace(root))throw new InvalidOperationException("Fixture source root missing");
        var host=new Window{Width=1180,Height=780,WindowStyle=WindowStyle.None,ShowInTaskbar=false,ShowActivated=false,Left=-10000,Top=-10000};
        var grid=new Grid();grid.SetResourceReference(Panel.BackgroundProperty,"background");
        grid.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(192)});
        grid.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(1,GridUnitType.Star)});
        grid.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(180)});
        var left=new Border{Child=new TextBlock{Text="YongLink\n\n작업 관리\nAI 협업",Margin=new Thickness(12)}};
        var right=new Border{Child=new TextBlock{Text="사용량 패널\n(폭 검증용)",Margin=new Thickness(12),TextWrapping=TextWrapping.Wrap}};
        left.SetResourceReference(Border.BackgroundProperty,"sidebar");right.SetResourceReference(Border.BackgroundProperty,"surface");
        grid.Children.Add(left);Grid.SetColumn(panel,1);grid.Children.Add(panel);Grid.SetColumn(right,2);grid.Children.Add(right);
        host.SetResourceReference(Control.BackgroundProperty,"background");host.Content=grid;
        void Palette(string name){
            using var d=JsonDocument.Parse(File.ReadAllText(Path.Combine(root,"ui",name)));
            foreach(var v in d.RootElement.EnumerateObject())if(v.Value.ValueKind==JsonValueKind.String&&v.Value.GetString()!.StartsWith("#"))
                Application.Current.Resources[v.Name]=new SolidColorBrush((Color)ColorConverter.ConvertFromString(v.Value.GetString()!)!);
            Application.Current.Resources["uiFont"]=new FontFamily(new Uri("pack://application:,,,/"),"./assets/fonts/#Pretendard");
        }
        void Capture(string name,int width,int height){
            host.Width=width;host.Height=height;host.UpdateLayout();Pump(Task.Delay(120));host.UpdateLayout();
            Check(panel.ActualWidth>0&&panel.ExtentWidth<=panel.ViewportWidth+2,"no horizontal clipping "+name);
            Check(panel.Background is SolidColorBrush brush&&brush.Color==((SolidColorBrush)Application.Current.Resources["background"]).Color,"theme background "+name);
            Check(panel.LayoutColumns==(panel.ActualWidth>=700?2:1),"responsive columns "+name);
            if(!string.IsNullOrWhiteSpace(evidence)){
                var bmp=new RenderTargetBitmap(width,height,96,96,PixelFormats.Pbgra32);bmp.Render(grid);
                var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bmp));
                using var stream=File.Create(Path.Combine(evidence,name+".png"));encoder.Save(stream);
            }
        }
        Palette("theme.json");
        try{
            host.Show();Pump(Task.Delay(150));
            Check(panel.IsLoaded&&panel.Polling,"loaded polling starts");
            var before=lists();Pump(Task.Delay(8300));Check(lists()==before+1,"actual 8 second poll exactly one");
            panel.SelectTask("A");Pump(panel.ReadLogsAsync(false));
            Capture("queue-dark-1180x780",1180,780);Capture("queue-dark-900x590",900,590);
            Palette("theme-light.json");Capture("queue-light-900x590",900,590);Capture("queue-light-1180x780",1180,780);
            panel.ScrollToEnd();host.UpdateLayout();Capture("queue-light-detail-scroll",1180,780);panel.ScrollToHome();
            Palette("theme.json");panel.ScrollToEnd();host.UpdateLayout();Capture("queue-dark-detail-scroll",900,590);panel.ScrollToHome();
            panel.Visibility=Visibility.Collapsed;Pump(Task.Delay(120));Check(!panel.Polling,"hidden polling stops");
            before=lists();Pump(Task.Delay(8300));Check(lists()==before,"hidden no timer queries");
            for(int i=0;i<5;i++){panel.Visibility=Visibility.Visible;Pump(Task.Delay(30));panel.Visibility=Visibility.Collapsed;Pump(Task.Delay(30));}
            Check(lists()==before+5&&!panel.Polling,"five navigation cycles no duplicate queries");
            panel.Visibility=Visibility.Visible;Pump(Task.Delay(100));Check(panel.Polling,"visible reactivation");
        }finally{host.Close();Pump(Task.Delay(100));}
        Check(!panel.Polling&&!panel.IsLoaded,"host close stops timer and unloads");
    }
}
