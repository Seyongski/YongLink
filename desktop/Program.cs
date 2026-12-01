using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using Forms=System.Windows.Forms;

namespace YongLink;
internal static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        long entryStamp=Stopwatch.GetTimestamp();
        AppIdentity.Initialize();
        Shortcut.ApplyArgs(args);
        if(args.Contains("--signing-status")){File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"signing-status.txt"),UpdateService.SigningStatus());return;}
        if(args.Length==2&&args[0]=="--signature-probe"){File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"signature-probe-result.txt"),UpdateService.TrustedSigner(args[1])==null?"not trusted":"trusted");return;}
        if(args.Contains("--update-check-test")){try{using var c=new System.Threading.CancellationTokenSource(TimeSpan.FromSeconds(45));var candidate=UpdateService.Check(c.Token).GetAwaiter().GetResult();File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"update-check-result.txt"),candidate==null?"PASS: no newer published stable release":"PASS: eligible release metadata");}catch(Exception e){File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"update-check-result.txt"),e.GetType().Name);Environment.ExitCode=1;}return;}
        if(args.Contains("--create-shortcut")){try{Shortcut.Create();}catch(Exception e){File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"shortcut-result.txt"),e.ToString());Environment.ExitCode=1;}return;}
        var app=new Application { ShutdownMode=ShutdownMode.OnExplicitShutdown };
        if(args.Length==2&&args[0]=="--perf-sample"){
            try{
                var meter=new PerformanceMonitor();var initial=meter.Read(System.Threading.CancellationToken.None);
                System.Threading.Thread.Sleep(1000);
                var second=meter.Read(System.Threading.CancellationToken.None);
                using var f=new FileStream(args[1],FileMode.CreateNew,FileAccess.Write,FileShare.None);
                JsonSerializer.Serialize(f,new{first=initial,second},new JsonSerializerOptions{WriteIndented=true});
            }catch(Exception){Environment.ExitCode=1;}
            app.Shutdown();return;
        }
        if(args.Length==2&&args[0]=="--perf-probe"){
            try{
                var probe=new MainWindow(true);app.MainWindow=probe;
                bool started=false;
                probe.ContentRendered+=(_,_)=>{if(started)return;started=true;probe.RunPerformanceProbe(app,entryStamp,args[1]);};
                probe.Show();app.Run();
            }catch(Exception){Environment.ExitCode=1;app.Shutdown();}
            return;
        }
        if(args.Contains("--self-test")) {
            try { var w=new MainWindow(true); w.SelfTest(args.Contains("--self-test-heap-gc")); Environment.ExitCode=0; }
            catch(Exception e) { File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"self-test-result.txt"),e.ToString()); Environment.ExitCode=1; }
            app.Shutdown(); return;
        }
        using var mutex=new System.Threading.Mutex(true,"Local\\YongLink.Desktop.v1",out bool first);
        if(!first) { MessageBox.Show("YongLink가 이미 실행 중입니다. 시스템 트레이를 확인하세요."); return; }
        var window=new MainWindow(false,args.Contains("--restore-chatgpt"));
        app.MainWindow=window; window.Show(); if(args.Contains("--chatgpt-connect"))window.OpenChatGptConnection(); app.Run();
    }
}

internal sealed partial class MainWindow : Window
{
    private readonly Bridge bridge=new();
    private readonly Dictionary<string,string> accounts=new() {["codex"]="local-codex",["antigravity-cli"]="local-google"};
    private readonly Dictionary<string,JsonElement> quotas=new();
    private readonly Dictionary<string,TextBlock> resetLabels=new();
    private readonly Dictionary<string,DateTimeOffset?> resetTimes=new();
    private readonly Dictionary<string,List<ModelItem>> catalogs=new();
    private readonly Dictionary<string,string> modelDrafts=new();
    private readonly Dictionary<string,Brush> colors=new();
    private readonly Dictionary<string,FrameworkElement> pages=new();
    private readonly Dictionary<string,Button> navButtons=new();
    private readonly ListBox historyList=new();
    private readonly TextBox prompt=new(), transcript=new(), workspace=new(), python=new(), agy=new(), codexSlot=new(), googleSlot=new(), subscription=new();
    private readonly ComboBox provider=new(), model=new(), mainRefreshChoice=new(), miniRefreshChoice=new();
    private int mainRefreshSeconds=60,miniRefreshSeconds=180;
    private long lastRefreshAttempt=Environment.TickCount64-600000;
    private readonly TextBlock state=new(), miniState=new(), status=new(), tokenText=new(), miniTokens=new(), miniTask=new(), deltaText=new(), historyText=new(), connectionText=new(), subscriptionText=new(), liveAnswer=new();
    private readonly StackPanel quotaPanel=new(), miniQuota=new();
    private readonly Button run=new(), cancel=new(), refresh=new(), loadModels=new(), detail=new(), miniDetail=new();
    private readonly Expander usageDetail=new(), miniUsageDetail=new();
    private readonly Window mini;
    private readonly Forms.NotifyIcon? tray;
    private readonly DispatcherTimer clock, poll;
    private bool working, refreshing, exiting, modelChanging, quotaDirty;
    private string page="채팅", answer="", lastReport="", lastTaskSummary="최근 작업 없음", previousProvider="codex";
    private readonly bool testing;
    private readonly string settingsPath=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"YongLink","desktop-settings.json");
    private sealed record ModelItem(string Id,string Name) { public override string ToString()=>Name; }
    private sealed record HistoryItem(string Caption,JsonElement Report) { public override string ToString()=>Caption; }
    private sealed record Settings(string Python,string Agy,string Workspace,string CodexSlot,string GoogleSlot,string Subscription,bool Topmost,string[]? LinkedProviders=null,int MainRefreshSeconds=60,int MiniRefreshSeconds=180,string? ChatGptSlot=null,string Theme="dark");

    public MainWindow(bool test,bool restoreSingleChatGpt=false)
    {
        testing=test;
        if(!test)try{using var pref=JsonDocument.Parse(File.ReadAllText(settingsPath));themeMode=Str(pref.RootElement,"Theme","dark")=="light"?"light":"dark";}catch(Exception){}
        RestoreTheme();LoadPalette(themeMode);
        InitAppearance();
        Title="YongLink"; Width=1180; Height=780; MinWidth=850; MinHeight=570;
        Background=B("background"); Foreground=B("text"); FontFamily=UiFont; FontSize=14; UseLayoutRounding=true; SnapsToDevicePixels=true;
        WindowStartupLocation=WindowStartupLocation.CenterScreen;
        TextOptions.SetTextFormattingMode(this,TextFormattingMode.Display);
        workspace.Text=Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        if(!Directory.Exists(workspace.Text)) workspace.Text=Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        if(!Directory.Exists(workspace.Text)) workspace.Text=Environment.GetEnvironmentVariable("USERPROFILE")??AppContext.BaseDirectory;
        python.Text=bridge.Python; agy.Text=bridge.Agy; codexSlot.Text=accounts["codex"]; googleSlot.Text=accounts["antigravity-cli"];
        bool top=true;
        if(!test) try {
            var s=JsonSerializer.Deserialize<Settings>(File.ReadAllText(settingsPath));
            if(s!=null) { python.Text=Environment.GetEnvironmentVariable("YONGLINK_PYTHON_EXE")??s.Python; agy.Text=Environment.GetEnvironmentVariable("YONGLINK_AGY_EXE")??s.Agy; workspace.Text=s.Workspace; codexSlot.Text=s.CodexSlot; googleSlot.Text=s.GoogleSlot; subscription.Text=s.Subscription; top=s.Topmost;mainRefreshSeconds=RefreshPolicy.Validated(s.MainRefreshSeconds,60);miniRefreshSeconds=RefreshPolicy.Validated(s.MiniRefreshSeconds,180); savedChatSlot=s.ChatGptSlot;if(s.LinkedProviders!=null)foreach(var id in s.LinkedProviders)if(supported.Contains(id))linked.Add(id); }
        } catch(Exception) {}
        if(Bridge.IsPackaged){python.Text=bridge.Python;python.IsReadOnly=true;}
        ApplySettings(false);
        Chrome(this,false);Content=Frame(this,BuildMain(),false);
        mini=new Window { Title="YongLink · Mini",Width=365,Height=460,MinWidth=310,MinHeight=220,ResizeMode=ResizeMode.CanResizeWithGrip,
            Background=B("background"),Foreground=B("text"),FontFamily=FontFamily,FontSize=13,UseLayoutRounding=true,SnapsToDevicePixels=true,Topmost=top,ShowInTaskbar=false,
            WindowStartupLocation=WindowStartupLocation.Manual };
        mini.Left=SystemParameters.WorkArea.Right-mini.Width-14; mini.Top=SystemParameters.WorkArea.Bottom-mini.Height-14;
        Chrome(mini,true);mini.Content=Frame(mini,BuildMini(),true);miniTask.Text="최근 작업 없음";
        IsVisibleChanged+=(_,_)=>{UpdateCountdowns();SyncPerformance();};mini.IsVisibleChanged+=(_,_)=>UpdateCountdowns();
        StateChanged+=(_,_)=>{UpdateCountdowns();SyncPerformance();};mini.StateChanged+=(_,_)=>UpdateCountdowns();
        mini.Closing+=(s,e)=> {if(!exiting){e.Cancel=true;mini.Hide();}};
        Closing+=OnClosing;
        if(!test) {
            tray=new Forms.NotifyIcon { Icon=new System.Drawing.Icon(AppIdentity.IconPath),Text="YongLink",Visible=true };
            var menu=new Forms.ContextMenuStrip();
            menu.Items.Add("메인 화면",null,(_,_)=>Dispatcher.Invoke(ShowMain));
            menu.Items.Add("미니 위젯",null,(_,_)=>Dispatcher.Invoke(ShowMini));
            menu.Items.Add("종료",null,(_,_)=>Dispatcher.Invoke(Exit));
            tray.ContextMenuStrip=menu;tray.DoubleClick+=(_,_)=>Dispatcher.Invoke(ShowMain);
        }
        clock=new DispatcherTimer {Interval=TimeSpan.FromSeconds(1)};
        clock.Tick+=(_,_)=>{UpdateCountdowns();RefreshPairing();};
        poll=new DispatcherTimer {Interval=TimeSpan.FromSeconds(5)};
        poll.Tick+=async(_,_)=>{if(RefreshPolicy.Due(IsVisible&&WindowState!=WindowState.Minimized,mini.IsVisible&&mini.WindowState!=WindowState.Minimized,working||refreshing||bridge.Running||mobileApproving||mobileChanging,linked.Count>0,Environment.TickCount64-lastRefreshAttempt,mainRefreshSeconds,miniRefreshSeconds))await Refresh(false);};
        if(!test) {
            Loaded+=async(_,_)=>{clock.Start();poll.Start();await DetectCli();await Refresh(false);foreach(var id in LinkedIds())await LoadModelsFor(id);await RestoreChatGpt(restoreSingleChatGpt);await History();};
        }
        quotaDirty=true;RenderQuotas();SetBusy(false);
    }
    Brush B(string name)=>colors[name];
    TextBlock Label(string text,double size=13,string color="text")=>new(){Text=text,FontSize=size,Foreground=B(color),TextWrapping=TextWrapping.Wrap,FontWeight=size>=17?FontWeights.SemiBold:FontWeights.Normal,Margin=new Thickness(0,3,0,6)};
    Button Btn(string text,Action action,bool primary=false) {var b=new Button();StyleButton(b,text,primary);b.Click+=(_,_)=>action();return b;}
    void StyleButton(Button b,string text,bool primary=false) {
        b.Content=text;b.Background=B(primary?"primary":"surface");b.Foreground=B(primary?"onPrimary":"text");b.BorderBrush=primary?Brushes.Transparent:B("border");b.BorderThickness=new Thickness(1);b.Padding=new Thickness(12,8,12,8);b.Margin=new Thickness(2);b.FontWeight=FontWeights.Medium;b.MinHeight=32;b.Cursor=Cursors.Hand;
    }
    void StyleBox(TextBox t,bool multi=false) {
        t.Background=B("raised");t.Foreground=B("text");t.CaretBrush=B("accent");t.BorderBrush=B("border");t.Padding=new Thickness(12,10,12,10);
        t.Margin=new Thickness(0,4,0,8);t.AcceptsReturn=multi;t.TextWrapping=multi?TextWrapping.Wrap:TextWrapping.NoWrap;
        t.VerticalScrollBarVisibility=multi?ScrollBarVisibility.Auto:ScrollBarVisibility.Disabled;
        InputMethod.SetIsInputMethodEnabled(t,true);
    }
    Border Card(UIElement child)=>new(){Background=B("surface"),BorderBrush=B("border"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(8),Padding=new Thickness(20),Margin=new Thickness(0),Child=child};
    StackPanel Stack(params UIElement[] children){var s=new StackPanel();foreach(var c in children)s.Children.Add(c);return s;}
    ScrollViewer Scroll(UIElement child){
        var inset=new Border{Child=child};
        var viewer=new ScrollViewer{Content=inset,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled};
        // Reserve a little breathing space only while the native scrollbar is visible.
        var style=new Style(typeof(Border));
        style.Setters.Add(new Setter(Border.PaddingProperty,new Thickness(0)));
        var visible=new DataTrigger{Binding=new System.Windows.Data.Binding("ComputedVerticalScrollBarVisibility"){Source=viewer},Value=Visibility.Visible};
        visible.Setters.Add(new Setter(Border.PaddingProperty,new Thickness(0,0,8,0)));style.Triggers.Add(visible);inset.Style=style;
        return viewer;
    }
    static void Put(Grid grid,UIElement e,int row,int col=0){Grid.SetRow(e,row);Grid.SetColumn(e,col);grid.Children.Add(e);}
    static string Str(JsonElement e,string key,string fallback="")=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(key,out var v)&&v.ValueKind==JsonValueKind.String?v.GetString()!:fallback;
    static JsonElement Prop(JsonElement e,string key)=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(key,out var v)?v:default;
    static string Number(JsonElement v)=>v.ValueKind==JsonValueKind.Number?v.GetDouble().ToString("#,0.##",CultureInfo.InvariantCulture):"미제공";
    static IEnumerable<JsonElement> Arr(JsonElement v)=>v.ValueKind==JsonValueKind.Array?v.EnumerateArray().ToArray():Array.Empty<JsonElement>();

    UIElement BuildMain()
    {
        var root=new Grid {Margin=new Thickness(0)};
        root.RowDefinitions.Add(new RowDefinition());root.RowDefinitions.Add(new RowDefinition {Height=GridLength.Auto});
        var body=new Grid();
        body.ColumnDefinitions.Add(new ColumnDefinition {Width=new GridLength(192),MinWidth=154});
        body.ColumnDefinitions.Add(new ColumnDefinition {Width=new GridLength(4)});
        body.ColumnDefinitions.Add(new ColumnDefinition {MinWidth=290});
        body.ColumnDefinitions.Add(new ColumnDefinition {Width=new GridLength(4)});
        body.ColumnDefinitions.Add(new ColumnDefinition {Width=new GridLength(290),MinWidth=220});
        sidebarColumn=body.ColumnDefinitions[0];
        sidebarToggle=Btn("«   사이드바 접기",()=>ToggleSidebar());sidebarToggle.ToolTip="사이드바 접기";
        sidebarNew=Btn("+  새 작업",NewConversation,true);sidebarNew.ToolTip="새 작업";System.Windows.Automation.AutomationProperties.SetName(sidebarNew,"새 작업");
        var navHead=Label("워크스페이스",11,"muted");sidebarHeadings.Add(navHead);
        var nav=Stack(sidebarToggle,navHead,sidebarNew);
        foreach(var n in new[]{"대시보드","채팅","작업 관리","사용량",PerformancePage,"AI 연결","AI 모델","AI 협업","AI 스케줄러","모바일 연동","설정"}){
            if(n=="AI 연결"||n=="설정"){nav.Children.Add(new Border{Height=1,Background=B("border"),Margin=new Thickness(8,14,8,10)});var heading=Label(n=="설정"?"환경":"에이전트",11,"muted");sidebarHeadings.Add(heading);nav.Children.Add(heading);}
            string key=n;var b=Btn(key,()=>Navigate(key));b.Content=NavigationContent(key);b.HorizontalContentAlignment=HorizontalAlignment.Left;b.Padding=new Thickness(10,9,10,9);b.BorderThickness=new Thickness(0);b.Background=B("sidebar");System.Windows.Automation.AutomationProperties.SetName(b,key);b.ToolTip=key;navButtons[key]=b;nav.Children.Add(b);
        }
        Put(body,new Border{Background=B("sidebar"),Padding=new Thickness(12,20,12,12),Child=Scroll(nav)},0,0);
        var center=new Grid();
        foreach(var (name,element) in new (string,FrameworkElement)[]{("채팅",BuildChat()),("대시보드",BuildDashboard()),("작업 관리",T022Host(true)),("사용량",BuildUsage()),(PerformancePage,perfHost),("AI 연결",BuildConnections()),("AI 모델",BuildModelCatalog()),("AI 협업",T022Host(false)),("AI 스케줄러",BuildT020Scheduler()),("모바일 연동",BuildMobile()),("설정",BuildSettings())})
        {pages[name]=element;center.Children.Add(element);}
        center.Margin=new Thickness(16,16,16,12);Put(body,center,0,2);
        foreach(int col in new[]{1,3}){var splitter=new GridSplitter{Width=5,HorizontalAlignment=HorizontalAlignment.Stretch,VerticalAlignment=VerticalAlignment.Stretch,Background=B("background"),ResizeDirection=GridResizeDirection.Columns,ResizeBehavior=GridResizeBehavior.PreviousAndNext,ShowsPreview=true};if(col==1)sidebarSplitter=splitter;Put(body,splitter,0,col);}
        ApplySidebar();
        StyleButton(refresh,"사용량 새로고침");refresh.Click+=async(_,_)=>await Refresh(true);
        mainConnection.FontSize=12;mainConnection.Foreground=B("muted");
        var right=Stack(Label("사용량 모니터",18),mainConnection,refresh,quotaPanel,Label("최근 작업",16),deltaText);
        usageDetail.Header="토큰 사용량 상세";usageDetail.Foreground=B("accent");usageDetail.Content=tokenText;usageDetail.IsExpanded=false;tokenText.Foreground=B("text");miniTokens.Foreground=B("text");right.Children.Add(usageDetail);
        Put(body,new Border{Background=B("sidebar"),Padding=new Thickness(16,20,14,12),Child=Scroll(right)},0,4);
        Put(root,body,0);
        status.Foreground=B("muted");status.Text="준비 중";status.TextWrapping=TextWrapping.Wrap;status.Margin=new Thickness(0);System.Windows.Automation.AutomationProperties.SetName(status,"작업 알림");Put(root,new Border{Background=B("sidebar"),BorderBrush=B("border"),BorderThickness=new Thickness(0,1,0,0),Padding=new Thickness(14,8,14,8),Child=status},1);
        Navigate("대시보드");return root;
    }
    FrameworkElement BuildChat()
    {
        var g=new Grid();g.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});g.RowDefinitions.Add(new RowDefinition());g.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        var controls=Stack(Label("AI 채팅",22),Label("독립 작업 · 기존 계정 사용 · 파일 편집 권한 제한",11,"muted"));
        var selector=new Grid();selector.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(145)});selector.ColumnDefinitions.Add(new ColumnDefinition());selector.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
        System.Windows.Automation.AutomationProperties.SetName(provider,"AI 공급자");System.Windows.Automation.AutomationProperties.SetName(model,"AI 모델");
        provider.ItemsSource=LinkedIds();provider.SelectedIndex=linked.Count>0?0:-1;provider.Margin=new Thickness(3);provider.Padding=new Thickness(5);
        model.IsEditable=false;model.IsTextSearchEnabled=false;model.Margin=new Thickness(3);model.Padding=new Thickness(5);
        catalogs["codex"]=new(){new("","기본 모델")};catalogs["antigravity-cli"]=new(){new("","기본 모델")};
        provider.SelectionChanged+=(_,_)=>{if(!modelChanging){if(!string.IsNullOrEmpty(previousProvider))modelDrafts[previousProvider]=SelectedModel()??"";previousProvider=SelectedProvider();UpdateModels();SetBusy(working);}};
        StyleButton(loadModels,"모델 조회");loadModels.Click+=async(_,_)=>await LoadModels();
        Put(selector,provider,0,0);Put(selector,model,0,1);Put(selector,loadModels,0,2);controls.Children.Add(selector);controls.Children.Add(BuildConversationBar());UpdateModels();
        Put(g,controls,0);
        StyleBox(transcript,true);transcript.Background=B("surface");transcript.BorderThickness=new Thickness(0);transcript.FontSize=15;transcript.Padding=new Thickness(4,14,4,14);transcript.IsReadOnly=true;transcript.IsUndoEnabled=false;transcript.Text="YongLink에 오신 것을 환영합니다.\nAI 연결에서 서비스를 추가한 뒤 작업을 시작하세요. 완료된 대화 문맥은 같은 공급자·계정·작업 폴더에서만 사용합니다.";
        Put(g,BuildChatDocument(),1);
        StyleBox(prompt,true);prompt.FontSize=15;prompt.BorderThickness=new Thickness(0);prompt.Background=B("raised");System.Windows.Automation.AutomationProperties.SetName(prompt,"AI 요청 입력");System.Windows.Automation.AutomationProperties.SetName(transcript,"대화 내용");prompt.MinHeight=90;prompt.MaxHeight=180;prompt.MaxLength=8000;
        // Native TextBox owns the IME composition. No watermark overlay, no TextChanged rewriting,
        // Plain Enter stays a newline; only explicit Alt+Enter sends, never an IME-processed key.
        prompt.PreviewKeyDown+=async(_,e)=>{
            if(!IsChatSendShortcut(e.Key,e.SystemKey,Keyboard.Modifiers,e.IsRepeat))return;
            e.Handled=true;if(run.IsEnabled)await RunTask();
        };
        liveAnswer.Foreground=B("accent");liveAnswer.TextWrapping=TextWrapping.Wrap;liveAnswer.MaxHeight=100;liveAnswer.Visibility=Visibility.Collapsed;
        var bottom=Stack(liveAnswer,Label("Enter: 줄바꿈 · Alt+Enter / 실행: 바로 전송 · 연결 계정 사용량 차감 가능",11,"muted"),prompt);
        var bar=new DockPanel();var rb=new StackPanel{Orientation=Orientation.Horizontal};
        StyleButton(run,"↑  실행",true);run.Click+=async(_,_)=>await RunTask();StyleButton(cancel,"취소");cancel.Click+=async(_,_)=>await CancelTask();
        rb.Children.Add(run);rb.Children.Add(cancel);DockPanel.SetDock(rb,Dock.Right);bar.Children.Add(rb);
        state.Foreground=B("muted");state.VerticalAlignment=VerticalAlignment.Center;bar.Children.Add(ActivityView());bottom.Children.Add(bar);
        Put(g,new Border{Background=B("raised"),BorderBrush=B("border"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(10),Padding=new Thickness(12),Child=bottom},2);return Card(g);
    }
    FrameworkElement BuildDashboard()=>BuildDashboardNew();
    FrameworkElement BuildHistory(){
        historyList.Background=B("background");historyList.Foreground=B("text");historyList.BorderBrush=B("border");historyList.MaxHeight=460;
        historyList.SelectionChanged+=(_,_)=>{if(historyList.SelectedItem is HistoryItem h){var x=h.Report;using var d=JsonDocument.Parse(JsonSerializer.Serialize(new{provider=Str(x,"provider"),model=Str(x,"model"),status=Str(x,"status"),usage_report=x}));ShowReport(d.RootElement);usageDetail.IsExpanded=true;}};
        return Card(Scroll(Stack(Label("작업 관리",22),Label("SQLite에 기록된 최근 100개 작업 · 항목 선택 시 토큰 상세",11,"muted"),Btn("이력 새로고침",async()=>await History()),historyText,historyList)));
    }
    FrameworkElement BuildUsage()=>BuildUsageNew();
    FrameworkElement BuildConnections()=>BuildConnectionsNew();
    FrameworkElement BuildSettings()
    {
        foreach(var t in new[]{workspace,python,agy,codexSlot,googleSlot,subscription})StyleBox(t);
        foreach(var c in new[]{mainRefreshChoice,miniRefreshChoice}){c.ItemsSource=RefreshPolicy.Choices.Select(x=>new ModelItem(x.ToString(),$"{x/60}분")).ToArray();c.Margin=new Thickness(0,3,0,8);c.SelectedIndex=0;}
        mainRefreshChoice.SelectedIndex=Array.IndexOf(RefreshPolicy.Choices,mainRefreshSeconds);miniRefreshChoice.SelectedIndex=Array.IndexOf(RefreshPolicy.Choices,miniRefreshSeconds);
        return Card(Scroll(Stack(Label("설정",24),BuildThemeSettings(),Label("작업 폴더"),workspace,Btn("폴더 찾아보기",()=>{using var f=new Forms.FolderBrowserDialog();if(f.ShowDialog()==Forms.DialogResult.OK)workspace.Text=f.SelectedPath;}),
            Label("Python 실행 파일 (PATH 또는 직접 경로)"),python,Label("Antigravity CLI 경로 (비우면 자동 탐색)"),agy,
            Label("Codex 로컬 계정 슬롯"),codexSlot,Label("Antigravity 로컬 계정 슬롯"),googleSlot,Label("계정 변경 시 새 슬롯을 지정하세요. 실제 계정 ID 자동 검증은 아직 지원하지 않습니다.",11,"warning"),
            Label("자동 사용량 조회 · 메인 화면"),mainRefreshChoice,Label("자동 사용량 조회 · 미니 위젯"),miniRefreshChoice,Label("숨김·최소화 시 자동 조회 중지 / 작업 전후 즉시 조회",11,"muted"),Label("구독 / 다음 결제일 (수동 메모)"),subscription,Btn("설정 저장",()=>{if(working||refreshing||bridge.Running){status.Text="작업 종료 후 저장하세요.";return;}ApplySettings(true);}),Label("계정 정보·API 키는 이곳에 입력하지 마세요.",11,"muted"),BuildT018McpSettings(),BuildUpdateSettings())));
    }
    UIElement BuildMini()
    {
        var g=new Grid{Margin=new Thickness(9)};g.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});g.RowDefinitions.Add(new RowDefinition());g.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        var head=new DockPanel{Margin=new Thickness(3,3,3,9)};DockPanel.SetDock(miniConnection,Dock.Right);head.Children.Add(miniConnection);head.Children.Add(Label("사용량 모니터",18));Put(g,head,0);
        miniState.FontWeight=FontWeights.SemiBold;miniState.Foreground=B("accent");miniTask.TextWrapping=TextWrapping.Wrap;var recent=Stack(Label("최근 AI 작업",12,"muted"),miniState,miniTask);
        miniUsageDetail.Header="토큰 사용량 상세";miniUsageDetail.Foreground=B("accent");miniUsageDetail.Content=miniTokens;recent.Children.Add(miniUsageDetail);
        Put(g,Scroll(Stack(miniQuota,SoftCard(recent,9))),1);
        var row=new DockPanel{Margin=new Thickness(0,8,0,0)};var r=Btn("⟳",async()=>await Refresh(true));r.ToolTip="사용량 새로고침";System.Windows.Automation.AutomationProperties.SetName(r,"사용량 새로고침");DockPanel.SetDock(r,Dock.Right);row.Children.Add(r);row.Children.Add(Btn("메인 작업공간 열기  ↗",ShowMain,true));Put(g,row,2);return g;
    }
    void Navigate(string target){
        if(target=="실행 대기열"){t022WorkRoute="work-queue";target="작업 관리";}
        if(!pages.ContainsKey(target))throw new ArgumentException("Unknown page",nameof(target));
        if(target==PerformancePage)EnsurePerformancePage();
        page=target;
        foreach(var p in pages){
            var visible=p.Key==target?Visibility.Visible:Visibility.Collapsed;
            if(p.Value.Visibility!=visible)p.Value.Visibility=visible;
        }
        foreach(var b in navButtons){
            var background=B(b.Key==target?"selected":"sidebar");var foreground=B(b.Key==target?"accent":"text");
            if(!ReferenceEquals(b.Value.Background,background))b.Value.Background=background;
            if(!ReferenceEquals(b.Value.Foreground,foreground))b.Value.Foreground=foreground;
        }
        T022Mount(target);
        if(target=="AI 모델")UpdateModelCards();
        if(target=="채팅")UpdateConversationControls();
        if(target=="AI 연결"&&!testing)_=DetectCli();
        if(mini!=null){UpdateCountdowns();SyncPerformance();}
    }
    void ShowMini(){mini.Show();Hide();mini.Activate();}
    void ShowMain(){mini.Hide();Show();WindowState=WindowState.Normal;Activate();}
    void OnClosing(object? sender,CancelEventArgs e){if(exiting)return;e.Cancel=true;ShowMini();}
    async void Exit(){
        if(exiting)return;
        if(mobileChanging||mobileApproving||working||refreshing||bridge.Running||updating){status.Text="작업 종료 후 다시 종료하세요.";ShowMain();return;}
        exiting=true;SyncPerformance();clock.Stop();poll.Stop();await StopMobile();if(tray!=null){tray.Visible=false;tray.Dispose();}mini.Close();Close();Application.Current.Shutdown();
    }
    void ApplySettings(bool save)
    {
        if(string.IsNullOrWhiteSpace(codexSlot.Text)||string.IsNullOrWhiteSpace(googleSlot.Text)||!Directory.Exists(workspace.Text)||string.IsNullOrWhiteSpace(python.Text)){
            status.Text="설정 오류: 실행 경로, 작업 폴더, 계정 슬롯을 확인하세요.";return;
        }
        bool changed=accounts["codex"]!=codexSlot.Text.Trim()||accounts["antigravity-cli"]!=googleSlot.Text.Trim();
        bridge.Python=python.Text.Trim();bridge.Agy=agy.Text.Trim();accounts["codex"]=codexSlot.Text.Trim();accounts["antigravity-cli"]=googleSlot.Text.Trim();
        subscriptionText.Text=string.IsNullOrWhiteSpace(subscription.Text)?"미등록":subscription.Text;
        if(changed&&save){linked.Remove("codex");linked.Remove("antigravity-cli");quotas.Clear();modelDrafts.Clear();foreach(var id in supported)catalogs[id]=new(){new("","기본 모델")};quotaDirty=true;historyText.Text="계정 슬롯 변경됨 · 다시 조회";historyList.ItemsSource=null;deltaText.Text="";tokenText.Text="";miniTokens.Text="";lastReport="";miniTask.Text="";lastTaskSummary="최근 작업 없음";tokenChart.Children.Clear();tokenChart.Visibility=Visibility.Collapsed;}
        if(save){if(mainRefreshChoice.SelectedItem is ModelItem m&&int.TryParse(m.Id,out int ms))mainRefreshSeconds=RefreshPolicy.Validated(ms,60);if(miniRefreshChoice.SelectedItem is ModelItem n&&int.TryParse(n.Id,out int ns))miniRefreshSeconds=RefreshPolicy.Validated(ns,180);UpdateProviderSelection();SaveSettings();quotaDirty=true;RenderQuotas();SetBusy(false);status.Text="설정 저장 완료";}
    }
    void SaveSettings(){
        if(testing)return;
        try{Directory.CreateDirectory(Path.GetDirectoryName(settingsPath)!);var temp=settingsPath+".tmp";File.WriteAllText(temp,JsonSerializer.Serialize(new Settings(bridge.Python,bridge.Agy,workspace.Text,accounts["codex"],accounts["antigravity-cli"],subscription.Text,mini.Topmost,CliLinkedIds(),mainRefreshSeconds,miniRefreshSeconds,savedChatSlot,themeMode)));File.Move(temp,settingsPath,true);}
        catch(Exception){status.Text="설정 저장 실패";}
    }
    string SelectedProvider()=>provider.SelectedItem as string??"";
    void UpdateModels(){
        if(modelChanging)return;modelChanging=true;
        try{var id=SelectedProvider();if(!catalogs.TryGetValue(id,out var list)){model.ItemsSource=null;return;}model.ItemsSource=list;model.SelectedIndex=0;if(modelDrafts.TryGetValue(id,out var val)&&val.Length>0){var match=list.FirstOrDefault(x=>x.Id==val);if(match!=null)model.SelectedItem=match;}}finally{modelChanging=false;}
    }
    string? SelectedModel()=>model.SelectedItem is ModelItem item&&!string.IsNullOrEmpty(item.Id)?item.Id:null;
    async Task LoadModels()=>await LoadModelsFor(SelectedProvider());
    async Task LoadModelsFor(string id){
        if(id=="chatgpt"){await LoadChatModels();return;}
        if(id=="gemini-cli"){await LoadGeminiModels();return;}
        if(id=="claude-code"){await LoadClaudeModels();return;}
        if(bridge.Running||working||refreshing||!CanUse(id))return;refreshing=true;SetBusy(false);
        try{await bridge.CallAsync(new{version=1,action="models",provider=id},e=>{
            if(Str(e,"type")!="models")return;var items=new List<ModelItem>{new("","기본 모델")};
            foreach(var x in Arr(Prop(e,"items")))if(Str(x,"id") is string mid && mid.Length>0&&!items.Any(m=>m.Id==mid))items.Add(new(mid,Str(x,"name",mid)));
            catalogs[id]=items;if(SelectedProvider()==id){modelDrafts[id]=SelectedModel()??"";UpdateModels();}status.Text="모델 목록 "+(items.Count-1)+"개 조회";
        });}catch(Exception){status.Text="모델 조회 실패 · 공식 CLI 설치/인증 확인";}finally{refreshing=false;SetBusy(false);}
    }
    async Task Refresh(bool force){
        if(working||refreshing||bridge.Running)return;if(linked.Count==0){status.Text="AI 연결에서 서비스를 추가하세요.";return;}if(CliLinkedIds().Length==0){status.Text="연결된 공급자의 공식 잔여량 조회 API 미제공";lastRefreshAttempt=Environment.TickCount64;return;}refreshing=true;lastRefreshAttempt=Environment.TickCount64;SetBusy(false);status.Text="공식 사용량 조회 중";
        try{await bridge.CallAsync(new{version=1,action="refresh",accounts,providers=CliLinkedIds(),force},e=>{
            if(Str(e,"type")!="quotas")return;foreach(var x in Prop(e,"data").EnumerateObject())quotas[x.Name]=x.Value.Clone();quotaDirty=true;RenderQuotas();status.Text=quotas.Values.All(x=>Str(x,"status")=="fresh")?"사용량 조회 완료 · "+DateTime.Now.ToString("HH:mm:ss"):quotas.Values.All(x=>Str(x,"status")=="fresh"||Str(x,"status")=="cached")?"사용량 표시 갱신 · 캐시 포함":"일부 사용량 조회 실패 · 기존 데이터 확인";
        });}catch(Exception){status.Text="사용량 조회 실패 · Python/CLI/인증 확인";}finally{lastRefreshAttempt=Environment.TickCount64;refreshing=false;SetBusy(false);}
    }
    void RenderQuotas(){
        if(!quotaDirty)return;quotaDirty=false;UpdateModelCards();
        var views=new[]{(quotaPanel,"main"),(miniQuota,"mini"),(dashboardServices,"dash"),(usageOverview,"usage")};
        foreach(var (panel,_) in views)panel.Children.Clear();resetLabels.Clear();resetTimes.Clear();
        if(linked.Count==0){
            foreach(var (panel,kind) in views){
                var empty=Stack(Label("연결된 AI가 없습니다",kind=="mini"?13:16),Label("AI 연결에서 원하는 서비스만 추가하세요.",11,"muted"),Btn("+ AI 연결",()=>{ShowMain();Navigate("AI 연결");},true));
                panel.Children.Add(SoftCard(empty,10));
            }
        }
        // The full usage page shows the OpenAI plan card even before linking;
        // the compact monitor still shows only connected providers.
        if(!linked.Contains("codex"))usageOverview.Children.Add(OpenAiUsageCard(null));
        foreach(var id in LinkedIds()){
            if(id=="claude-code"){
                foreach(var (panel,kind) in views)panel.Children.Add(SoftCard(Stack(Label("Claude Code · Console 모델 조회됨",14,"muted"),Label("CLI 실행 검증 대기 · 구독 잔여량 미제공",11,"muted")),kind=="mini"?8:11));
                continue;
            }
            if(id=="gemini-cli"){
                foreach(var (panel,kind) in views)panel.Children.Add(SoftCard(Stack(Label("Gemini CLI · 모델 조회됨",14,"muted"),Label(geminiExecutionReady?"공식 구독 잔여량 미제공":"실행 격리 검증 대기 · 잔여량 미제공",11,"muted")),kind=="mini"?8:11));
                continue;
            }
            if(id=="chatgpt"){
                foreach(var (panel,kind) in views)if(kind!="usage")panel.Children.Add(SoftCard(Stack(Label("ChatGPT · 연결됨",14,"success"),Label("구독 잔여량·리셋 공식 API 미확인",11,"muted")),kind=="mini"?8:11));
                continue;
            }
            var q=quotas.GetValueOrDefault(id);string st=Str(q,"status","unavailable");var snap=Prop(q,"snapshot");
            foreach(var (panel,kind) in views){
                var block=new StackPanel();var title=new DockPanel();var tag=Label(st=="fresh"||st=="cached"?"● 연결됨":"● 재조회 필요",10,st=="fresh"||st=="cached"?"success":"warning");DockPanel.SetDock(tag,Dock.Right);title.Children.Add(tag);title.Children.Add(ProviderLogo(id,26));var name=Label(ProviderName(id),14);name.FontWeight=FontWeights.SemiBold;title.Children.Add(name);block.Children.Add(title);
                foreach(var bucket in Arr(Prop(snap,"buckets"))){
                    string pool=Str(bucket,"label",Str(bucket,"pool"));var value=Prop(bucket,"remaining");var reset=Str(bucket,"reset_at");
                    DateTimeOffset? time=DateTimeOffset.TryParse(reset,out var v)?v:null;
                    string window=Prop(bucket,"window_minutes").ValueKind==JsonValueKind.Number&&Prop(bucket,"window_minutes").GetInt32()==300?"5시간":Prop(bucket,"window_minutes").ValueKind==JsonValueKind.Number&&Prop(bucket,"window_minutes").GetInt32()==10080?"주간":Str(bucket,"window");
                    // Unstarted shared groups without a provider reset time stay out of compact monitor.
                    // Full usage page retains reported quota, explicitly without a reset timestamp.
                    if(time==null&&kind!="usage"&&value.ValueKind==JsonValueKind.Number&&value.GetDouble()==100)continue;
                    string group=id=="codex"?window:pool.Contains("Claude",StringComparison.OrdinalIgnoreCase)?"Claude / GPT 공유 · "+window:pool.Contains("Gemini",StringComparison.OrdinalIgnoreCase)?"Gemini · "+window:pool+" · "+window;
                    var line=new DockPanel{Margin=new Thickness(0,5,0,0)};var percent=Label(Number(value)+(value.ValueKind==JsonValueKind.Number?"%":""),12);percent.Foreground=ProviderColor(id,pool);DockPanel.SetDock(percent,Dock.Right);line.Children.Add(percent);line.Children.Add(Label(group,11));block.Children.Add(line);
                    if(value.ValueKind==JsonValueKind.Number)block.Children.Add(new ProgressBar{Height=5,Minimum=0,Maximum=100,Value=Math.Clamp(value.GetDouble(),0,100),Foreground=ProviderColor(id,pool),Margin=new Thickness(0,1,0,2)});
                    if(time!=null){var t=Label("",10,"muted");block.Children.Add(t);string key=id+"/"+Str(bucket,"pool")+"/"+Str(bucket,"window")+"/"+kind;resetLabels[key]=t;resetTimes[key]=time;}
                    else if(kind=="usage")block.Children.Add(Label("공급자가 초기화 시각을 제공하지 않음",10,"muted"));
                }
                if(!Arr(Prop(snap,"buckets")).Any())block.Children.Add(Label("공식 조회 데이터 없음",11,"muted"));
                panel.Children.Add(id=="codex"&&kind=="usage"?OpenAiUsageCard(block):SoftCard(block,kind=="mini"?8:11));
            }
        }
        dashQuota.Text=linked.Count==0?"—":quotas.Values.Count(x=>Str(x,"status")=="fresh"||Str(x,"status")=="cached")+"/"+linked.Count;
        UpdateConnections();UpdateCountdowns();
    }
    void UpdateCountdowns(){
        if((!IsVisible||WindowState==WindowState.Minimized)&&(!mini.IsVisible||mini.WindowState==WindowState.Minimized))return;
        var now=DateTimeOffset.UtcNow;
        foreach(var p in resetLabels){
            // Only the currently visible view needs a layout/text update.
            if(!p.Value.IsVisible)continue;
            var window=Window.GetWindow(p.Value);
            if(window==null||window.WindowState==WindowState.Minimized)continue;
            var t=resetTimes[p.Key];
            string value;
            if(t==null)value="초기화 미확인";
            else{
                var delta=t.Value-now;
                value=delta.TotalSeconds<=0?"초기화 시각 도달 · 다시 조회":$"리셋 {Math.Floor(delta.TotalDays)}일 {delta.Hours:00}:{delta.Minutes:00}:{delta.Seconds:00}";
            }
            if(p.Value.Text!=value)p.Value.Text=value;
        }
    }
    void SetBusy(bool running){working=running;run.IsEnabled=!working&&!refreshing&&CanUse(SelectedProvider())&&(SelectedProvider()!="gemini-cli"||geminiExecutionReady)&&(SelectedProvider()!="claude-code"||claudeExecutionReady);cancel.IsEnabled=working;provider.IsEnabled=!working&&!refreshing&&linked.Count>0;model.IsEnabled=provider.IsEnabled;loadModels.IsEnabled=provider.IsEnabled;refresh.IsEnabled=!working&&!refreshing&&linked.Count>0;foreach(var b in connectButtons.Values)b.IsEnabled=!working&&!refreshing&&!detectingCli;foreach(var b in installButtons.Values)b.IsEnabled=!working&&!refreshing&&!detectingCli;detectButton.IsEnabled=!working&&!refreshing&&!detectingCli;state.Text=working?"실행 중":refreshing?"조회 중":"준비";UpdateActivity(state.Text);UpdateChatButtons();UpdateModelCards();UpdateConversationControls();UpdateGeminiControls();UpdateClaudeControls();UpdateCollaborationControls();UpdateMobileControls();}
    void Append(string text)=>AddChat(text);
    internal static bool IsChatSendShortcut(Key key,Key systemKey,ModifierKeys modifiers,bool repeat)=>
        !repeat&&modifiers==ModifierKeys.Alt&&(key==Key.Enter||key==Key.System&&systemKey==Key.Enter);
    async Task RunTask(){
        if(working||refreshing||bridge.Running)return;string input=prompt.Text;
        if(string.IsNullOrWhiteSpace(input)){status.Text="요청을 입력하세요.";return;}
        string id=SelectedProvider();if(!CanUse(id)){Navigate("AI 연결");return;}string? mid=SelectedModel();
        if(id=="chatgpt"){await RunChatGpt(input,mid);return;}
        if(id=="claude-code"&&(!claudeExecutionReady||mid==null)){status.Text="Claude Code 실행 격리 검증 또는 모델 선택 필요";return;}
        if(id=="gemini-cli"&&(!geminiExecutionReady||mid==null)){status.Text="Gemini CLI 실행 격리 검증 또는 모델 선택 필요";return;}
        if(id is not ("gemini-cli" or "claude-code")&&!Directory.Exists(workspace.Text)){status.Text="작업 폴더 확인 필요";return;}
        if(!PrepareConversation(id,input,out var context,out var candidate))return;
        // The explicit send action authorizes this ordinary chat request. API billing still requires explicit confirmation.
        if((id is "gemini-cli" or "claude-code")&&ThemedDialog(this,$"{id} / {mid??"기본 모델"}\n현재 인증 계정의 사용량이 차감될 수 있습니다.\n{ContextNotice(context)}\n{(id is "gemini-cli" or "claude-code"?"API 사용 비용이 발생할 수 있습니다. 텍스트 요청을 승인하시겠습니까?":"읽기 전용/Plan 작업을 승인하시겠습니까?")}","실행 승인",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        if(!StartConversation(candidate,input))return;
        SetBusy(true);answer="";UpdateActivity("응답 대기 중");liveAnswer.Text="응답 대기 중…";liveAnswer.Visibility=Visibility.Visible;Append("나 · "+input);prompt.Clear();status.Text="작업 시작";
        string outcome="interrupted";
        using var c=new System.Threading.CancellationTokenSource();chatCancel=c;
        try{
            var result=await ExecuteAgent(new(id,accounts[id],mid,id),context.Prompt,workspace.Text,x=>{answer=x;UpdateActivity("응답 생성 중");liveAnswer.Text=x.Length>3000?x[^3000..]:x;},c.Token);
            outcome=result.Status;answer=result.Text;
        }catch(Exception){status.Text="실행 실패 · 저장된 요청 확인";}
        finally{chatCancel=null;FinishConversation(outcome);if(answer.Length>0)Append(id+" · "+answer);liveAnswer.Text="";liveAnswer.Visibility=Visibility.Collapsed;SetBusy(false);await Refresh(false);await History();}
    }
    async Task CancelTask(){if(!working)return;cancel.IsEnabled=false;UpdateActivity("취소 요청 중");status.Text="취소 요청 중 · 최종화 대기";if(chatCancel!=null){chatCancel.Cancel();return;}await bridge.CancelAsync();}
    void ShowReport(JsonElement job){
        string id=Str(job,"provider");var report=Prop(job,"usage_report");var u=Prop(report,"usage");var tokens=Prop(u,"tokens");
        lastTaskSummary=id+" / "+Str(job,"model","기본 모델")+" · "+Str(job,"status");miniTask.Text=lastTaskSummary;
        var rows=Arr(Prop(Prop(report,"report"),"quota_deltas")).Select(x=>Str(x,"pool")+": "+(Prop(x,"delta").ValueKind==JsonValueKind.Number?Number(Prop(x,"delta"))+"%p":"비교 불가")).ToArray();
        deltaText.Text=lastTaskSummary+"\n"+string.Join("\n",rows)+(id is "chatgpt" or "gemini-cli" or "claude-code"?"\n공식 구독 잔여량 비교 미제공":"\n계정 관측 변화량 (작업 단독 귀속 아님)");
        tokenText.Text=string.Join("\n",new[]{("입력","input_tokens"),("출력","output_tokens"),("추론","thinking_tokens"),("캐시 읽기","cache_read_tokens"),("공급자 총합","total_tokens")}.Select(x=>x.Item1+": "+Number(Prop(tokens,x.Item2))));
        if(id=="claude-code")tokenText.Text+="\n캐시 생성 입력: "+Number(Prop(u,"cache_creation_input_tokens"))+"\n입력: 캐시 제외 공식 값";
        RenderTokenChart(tokens);lastReport=tokenText.Text;miniTokens.Text=lastReport;miniTask.Text=lastTaskSummary+"\n"+string.Join(" / ",rows);
    }
    async Task History(){
        if(working||refreshing||bridge.Running)return;if(linked.Count==0){ClearReport();return;}refreshing=true;SetBusy(false);
        try{await bridge.CallAsync(new{version=1,action="history",accounts,providers=LinkedIds()},e=>{
            if(Str(e,"type")!="history")return;var items=Arr(Prop(e,"items")).ToArray();dashJobs.Text=items.Length.ToString();historyText.Text=items.Length==0?"저장된 작업 없음":$"최근 작업 {items.Length}개";
            historyList.ItemsSource=items.Select(x=>new HistoryItem(Str(x,"started_at")+"  |  "+Str(x,"provider")+"  ·  "+Str(x,"model","기본 모델")+"  ·  "+Str(x,"status"),x.Clone())).ToList();
            if(items.Length>0 && string.IsNullOrEmpty(lastReport)){var x=items[0];using var d=JsonDocument.Parse(JsonSerializer.Serialize(new{provider=Str(x,"provider"),model=Str(x,"model"),status=Str(x,"status"),usage_report=x}));ShowReport(d.RootElement);}
        });}catch(Exception){historyText.Text="작업 이력 조회 실패";}finally{refreshing=false;SetBusy(false);}
    }
    public void SelfTest(bool heapGc=false){
        MobileServer.SelfTest();
        MobileDevices.SelfTest();
        MobileServer.DeviceHttpSelfTest();
        MobilePolicySelfTest();
        MobileViewSelfTest();
        MobileJournalSelfTest();
        UpdateService.SelfTest();
        ChatGptService.SelfTest();
        ConversationStore.SelfTest();
        CollaborationStore.SelfTest();
        CollaborationPolicySelfTest();
        if(!IsChatSendShortcut(Key.System,Key.Enter,ModifierKeys.Alt,false)||
           !IsChatSendShortcut(Key.Enter,Key.None,ModifierKeys.Alt,false)||
           IsChatSendShortcut(Key.Enter,Key.None,ModifierKeys.None,false)||
           IsChatSendShortcut(Key.Enter,Key.None,ModifierKeys.Alt,true)||
           IsChatSendShortcut(Key.ImeProcessed,Key.Enter,ModifierKeys.Alt,false)||
           IsChatSendShortcut(Key.Enter,Key.None,ModifierKeys.Control|ModifierKeys.Alt,false))
            throw new Exception("alpha7 chat shortcut contract");
        T022WiringSelfTest();
        T022GraphGitPolicySelfTest();
        T022GraphGitConstructionSelfTest();
        if((string?)chatToggle.Content!="연결")throw new Exception("ChatGPT disconnected card");
        var fake=new ChatGptService.Profile("oaiapp_fixture","synthetic","Fixture","","","","",DateTimeOffset.MinValue);
        Show();UpdateLayout();
        var accountDialog=AccountDialog(new[]{fake},_=>{},_=>{});
        if(accountDialog.Owner!=this||accountDialog.Title!="ChatGPT 계정 선택")throw new Exception("ChatGPT account dialog");
        accountDialog.Close();
        var emptyDialog=AccountDialog(Array.Empty<ChatGptService.Profile>(),_=>{},_=>{});
        emptyDialog.Close();
        linked.Add("chatgpt");UpdateChatButtons();
        if((string?)chatToggle.Content!="연결 해제")throw new Exception("ChatGPT connected card");
        linked.Remove("chatgpt");UpdateChatButtons();
        if((string?)chatToggle.Content!="연결")throw new Exception("ChatGPT disconnected card");
        if(Bridge.IsPackaged){
            if(!string.Equals(bridge.Python,Bridge.BundledPython,StringComparison.OrdinalIgnoreCase))throw new Exception("bundled runtime not selected");
            bool empty=false;
            Task.Run(async()=>await bridge.CallAsync(new{version=1,action="refresh",providers=Array.Empty<string>(),force=true},e=>{
                if(Str(e,"type")=="quotas")empty=!Prop(e,"data").EnumerateObject().Any();
            })).GetAwaiter().GetResult();
            if(!empty)throw new Exception("packaged WPF IPC regression");
        }

        Show();UpdateLayout();
        if(perfBuilt||perfHost.Content!=null)throw new Exception("performance page eager creation");
        if(providerLogos.Count!=5||providerLogos.Values.Any(x=>x.Width<=0||x.Height<=0))throw new Exception("provider artwork missing");
        if(!RefreshPolicy.Due(true,false,false,true,60000,60,180)||RefreshPolicy.Due(true,false,false,true,59999,60,180)||RefreshPolicy.Due(false,true,false,true,179999,60,180)||!RefreshPolicy.Due(false,true,false,true,180000,60,180)||RefreshPolicy.Due(false,false,false,true,999999,60,180)||RefreshPolicy.Due(true,false,true,true,999999,60,180)||RefreshPolicy.Due(true,false,false,false,999999,60,180)||RefreshPolicy.Validated(0,180)!=180)throw new Exception("refresh policy regression");
        if(linked.Count!=0||provider.Items.Count!=0||run.IsEnabled||resetLabels.Count!=0)throw new Exception("first run must be empty");if(modelCards.Count!=5||modelCards.Values.Any(x=>x.Use.IsEnabled||x.Picker.Visibility!=Visibility.Collapsed))throw new Exception("model catalog first-run state");
        linked.Add("codex");linked.Add("chatgpt");catalogs["codex"]=new(){new("","기본 모델"),new("fixture-codex","Codex fixture")};catalogs["chatgpt"]=new(){new("fixture-chat","Chat fixture")};
        UpdateProviderSelection();SetBusy(false);Navigate("AI 모델");
        if(modelCards["codex"].Picker.Items.Count!=2||modelCards["chatgpt"].Picker.Items.Count!=1||modelCards["antigravity-cli"].Picker.Items.Count!=0)throw new Exception("provider model isolation");
        modelCards["chatgpt"].Picker.SelectedIndex=0;UseCatalogModel("chatgpt");
        if(page!="채팅"||SelectedProvider()!="chatgpt"||SelectedModel()!="fixture-chat")throw new Exception("model card to chat selection");
        SetBusy(true);if(modelCards["chatgpt"].Use.IsEnabled||modelCards["chatgpt"].Refresh.IsEnabled)throw new Exception("busy model catalog");
        linked.Add("gemini-cli");catalogs["gemini-cli"]=new(){new("gemini-fixture","Gemini fixture")};
        accounts["gemini-cli"]="fixture";UpdateProviderSelection();SetBusy(false);
        modelCards["gemini-cli"].Picker.SelectedIndex=0;UseCatalogModel("gemini-cli");
        if(SelectedProvider()!="gemini-cli"||SelectedModel()!="gemini-fixture"||run.IsEnabled)throw new Exception("Gemini model selection / live gate");
        linked.Add("claude-code");catalogs["claude-code"]=new(){new("claude-fixture","Claude fixture")};accounts["claude-code"]="fixture";UpdateProviderSelection();SetBusy(false);
        modelCards["claude-code"].Picker.SelectedIndex=0;UseCatalogModel("claude-code");
        if(SelectedProvider()!="claude-code"||SelectedModel()!="claude-fixture"||run.IsEnabled||CollaborationChoices().Any(a=>a.Provider=="claude-code"))throw new Exception("Claude model selection / live gate");
        accounts.Remove("claude-code");catalogs.Remove("claude-code");
        linked.Clear();accounts.Remove("gemini-cli");catalogs.Remove("gemini-cli");catalogs.Remove("chatgpt");catalogs["codex"]=new(){new("","기본 모델")};modelDrafts.Clear();UpdateProviderSelection();SetBusy(false);
        if(modelCards.Values.Any(x=>x.Use.IsEnabled||x.Picker.Items.Count!=0))throw new Exception("model catalog disconnect");
        Navigate("채팅");prompt.Text="안녕하세요 한글 조합 테스트\n다음 줄";prompt.CaretIndex=4;string draft=prompt.Text;
        for(int i=0;i<3;i++){foreach(var key in pages.Keys){Navigate(key);UpdateLayout();}Navigate("채팅");ShowMini();ShowMain();UpdateLayout();}
        if(navButtons.ContainsKey("실행 대기열")||pages.ContainsKey("실행 대기열")||!navButtons.ContainsKey("작업 관리")||!navButtons.ContainsKey("AI 협업"))throw new Exception("T022 sidebar navigation regression");
        Navigate("실행 대기열");UpdateLayout();if(page!="작업 관리"||t022WorkRoute!="work-queue"||!ReferenceEquals(t022WorkHost?.Content,t022Views["work-queue"])||t017Rows.ItemsSource!=null||t017Active!=null)throw new Exception("queue passive navigation");
        Navigate("AI 스케줄러");UpdateLayout();T020StatusSelfTest();
        Navigate("채팅");
        ThemeSelfTest(draft);
        ScrollDesignSelfTest();
        CompactMainSelfTest();
        PolishSelfTest(draft);
        PerformanceSelfTest();
        StreamDisplayCoalescer.SelfTest();
        AgentBoundedAppendSelfTest();
        // WPF lazily materializes controls when the first narrow layout is measured.
        // Warm the exact navigation/resize sequence before checking accumulation.
        int stabilized=-1;
        for(int pass=0;pass<3;pass++){
            Navigate("설정");Navigate("작업 관리");Navigate("실행 대기열");Navigate("AI 모델");Navigate("AI 협업");Navigate("AI 스케줄러");Navigate("모바일 연동");Navigate("채팅");ShowMini();ShowMain();
            Width=900;Height=590;UpdateLayout();Width=1180;Height=780;UpdateLayout();
            int current=VisualCount(this);
            if(pass==2&&stabilized!=current)throw new Exception("visual warm-up did not stabilize");
            stabilized=current;
        }
        prompt.CaretIndex=4;int controls=VisualCount(this);long before=GC.GetTotalMemory(heapGc);
        for(int i=0;i<100;i++){Navigate("설정");Navigate("작업 관리");Navigate("실행 대기열");Navigate("AI 모델");Navigate("AI 협업");Navigate("AI 스케줄러");Navigate("모바일 연동");Navigate("채팅");ShowMini();ShowMain();}
        Width=900;Height=590;UpdateLayout();Width=1180;Height=780;UpdateLayout();if(heapGc){GC.Collect();GC.WaitForPendingFinalizers();GC.Collect();}
        if(prompt.Text!=draft||prompt.CaretIndex!=4||VisualCount(this)!=controls||!InputMethod.GetIsInputMethodEnabled(prompt))throw new Exception($"draft/control count regression: draft={prompt.Text==draft}, caret={prompt.CaretIndex}, visual={controls}/{VisualCount(this)}, ime={InputMethod.GetIsInputMethodEnabled(prompt)}");
        using var sample=JsonDocument.Parse("{\"status\":\"fresh\",\"snapshot\":{\"buckets\":[{\"pool\":\"test\",\"window\":\"weekly\",\"remaining\":97.92,\"reset_at\":null}]}}");
        linked.Add("codex");UpdateProviderSelection();quotas["codex"]=sample.RootElement.Clone();quotaDirty=true;RenderQuotas();int count=quotaPanel.Children.Count;
        for(int i=0;i<100;i++){quotaDirty=true;RenderQuotas();}
        if(quotaPanel.Children.Count!=count||resetLabels.Count!=0||prompt.Text!=draft)throw new Exception("quota control accumulation");
        if(usageOverview.Children.Count!=1||usageOverview.Children[0] is not StackPanel)throw new Exception("OpenAI usage card regression");
        using var report=JsonDocument.Parse("{\"provider\":\"antigravity-cli\",\"status\":\"completed\",\"usage_report\":{\"usage\":{\"tokens\":{\"input_tokens\":10,\"thinking_tokens\":null}},\"report\":{\"quota_deltas\":[]}}}");
        ShowReport(report.RootElement);if(!tokenText.Text.Contains("입력: 10")||!tokenText.Text.Contains("추론: 미제공"))throw new Exception("token report");
        // A connected Antigravity account may report unused Claude/GPT shared buckets.
        // They are not separate connections and are visible only in the full usage view.
        linked.Clear();linked.Add("antigravity-cli");quotas.Clear();
        using var shared=JsonDocument.Parse("{\"status\":\"fresh\",\"snapshot\":{\"buckets\":[{\"pool\":\"gemini-weekly\",\"label\":\"Gemini Models\",\"window\":\"weekly\",\"remaining\":98,\"reset_at\":\"2099-01-01T00:00:00Z\"},{\"pool\":\"3p-weekly\",\"label\":\"Claude and GPT models\",\"window\":\"weekly\",\"remaining\":100,\"reset_at\":null}]}}");
        quotas["antigravity-cli"]=shared.RootElement.Clone();UpdateProviderSelection();quotaDirty=true;RenderQuotas();SetBusy(false);
        if(provider.Items.Count!=1||SelectedProvider()!="antigravity-cli"||resetLabels.Count!=4||!run.IsEnabled||usageOverview.Children.Count!=2)throw new Exception("connected-only shared quota regression");
        linked.Clear();quotas.Clear();UpdateProviderSelection();quotaDirty=true;RenderQuotas();SetBusy(false);if(provider.Items.Count!=0||run.IsEnabled||resetLabels.Count!=0)throw new Exception("disconnect regression");
        using(var detection=JsonDocument.Parse("{\"codex\":{\"installed\":true},\"antigravity-cli\":{\"installed\":false}}")){
            ApplyCliDetection(detection.RootElement);
            if(connectButtons["codex"].Visibility!=Visibility.Visible||installButtons["codex"].Visibility!=Visibility.Collapsed||installButtons["antigravity-cli"].Visibility!=Visibility.Visible||connectButtons["antigravity-cli"].Visibility!=Visibility.Collapsed||linked.Count!=0)throw new Exception("CLI install state regression");
        }
        File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"self-test-result.txt"),$"PASS: performance monitor parser/UI/comparison and bounded stream display, selected 10 redundant main UI elements removed, retained controls and labels, sidebar layout/draft, safe Markdown/code, official token graph, activity states, dialog default denial, keyboard focus traversal, slim native scrollbars, content gutter, both themes and scrolling, Pretendard Korean glyph/semibold, 10 live theme switches and palette contrast, mobile device pairing/rotation/revoke, SignalR stream and revocation, journal/idempotency/owner/context/remote grant, mobile loopback/auth/schema/origin, mobile request policy, DAG dependency/budget/parallel policy and quota advisory, collaboration encrypted plan/step gating/recovery/handoff, encrypted conversation storage/context/reopen/isolation, provider model catalog isolation/selection/disconnect, five provider artwork identities, adaptive refresh policy, empty first run, connected-only display, disconnect, native WPF TextBox, Korean draft/caret, 100 view transitions, {controls} visuals stable, 100 quota renders, unknown tokens, managed heap (forced GC={heapGc}) before={before} after={GC.GetTotalMemory(heapGc)}. Resize 900x590/1180x780; physical IME and cross-monitor DPI not verified.");
        exiting=true;mini.Close();Close();
    }
    static int VisualCount(DependencyObject root){int n=1;for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++)n+=VisualCount(VisualTreeHelper.GetChild(root,i));return n;}
}
