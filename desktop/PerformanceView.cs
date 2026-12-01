using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Threading;

namespace YongLink;
internal sealed partial class MainWindow
{
    const string PerformancePage="성능 모니터링(Beta)";
    readonly TextBlock perfHostCpu=new(),perfRam=new(),perfAppCpu=new(),perfAppRam=new(),perfGpu=new(),perfObserved=new(),perfJobsText=new(),perfBenchmarkText=new();
    readonly StackPanel perfOverview=new(),perfJobs=new(),perfBenchmark=new();
    readonly PerfMonitorLine perfCpuLine=new(){Width=300,Height=100},perfRamLine=new(){Width=300,Height=100};
    readonly Queue<PerformanceMonitor.Sample> perfSamples=new();
    DispatcherTimer? perfTimer;
    PerformanceMonitor? perfSampler;
    CancellationTokenSource? perfCancel;
    CancellationTokenSource? perfActive;
    bool perfResetCpu;
    bool perfGpuRendered;
    DateTimeOffset? perfRenderedGpuAt;
    PerformanceMonitor.Gpu[]? perfRenderedGpu;
    int perfTab;
    readonly ContentControl perfHost=new();
    bool perfBuilt;
    void EnsurePerformancePage(){
        if(perfBuilt)return;
        perfHost.Content=BuildPerformance();perfBuilt=true;
    }
    sealed class JobMeasurement{
        public string Provider="",Model="",State="running";
        public long Started=Stopwatch.GetTimestamp();
        public double? FirstText,Elapsed;
        public long? Tokens;
    }
    readonly List<JobMeasurement> perfJobLog=new();
    FrameworkElement BuildPerformance(){
        foreach(var t in new[]{perfHostCpu,perfRam,perfAppCpu,perfAppRam,perfGpu,perfObserved,perfJobsText,perfBenchmarkText}){
            t.Foreground=B("text");t.TextWrapping=TextWrapping.Wrap;t.FontSize=13;
        }
        FrameworkElement Metric(string name,TextBlock value){
            value.FontSize=20;value.FontWeight=FontWeights.SemiBold;value.Text="미측정";
            return SoftCard(Stack(Label(name,12,"muted"),value),12);
        }
        var metrics=new System.Windows.Controls.Primitives.UniformGrid{Columns=2};
        metrics.Children.Add(Metric("PC CPU",perfHostCpu));metrics.Children.Add(Metric("PC 물리 RAM",perfRam));metrics.Children.Add(Metric("YongLink CPU",perfAppCpu));metrics.Children.Add(Metric("YongLink 메모리",perfAppRam));
        var graph=new Canvas{Height=100,ClipToBounds=true,Background=B("raised")};
        var graphBody=new Viewbox{Stretch=Stretch.Fill,Height=105,Child=graph};graph.Width=300;
        perfCpuLine.LinePen=new Pen(B("accent"),2);perfRamLine.LinePen=new Pen(B("codex"),2);graph.Children.Add(perfCpuLine);graph.Children.Add(perfRamLine);
        perfOverview.Children.Add(metrics);perfOverview.Children.Add(SoftCard(Stack(Label("GPU · VRAM (PC 전체)",15),perfGpu,Label("NVIDIA 장치별 측정 · AI 작업별 GPU는 미측정",11,"muted"))));
        perfOverview.Children.Add(SoftCard(Stack(Label("최근 표본 · CPU / RAM",15),graphBody,Label("바이올렛 CPU · 블루 RAM · 최대 20개 표본 / 5초 간격",11,"muted"))));perfOverview.Children.Add(perfObserved);
        perfJobs.Children.Add(Label("현재 세션의 AI 작업",17));perfJobs.Children.Add(Label("첫 수신 텍스트 / 공통 실행 경로의 전체 시간(사용량 기록 포함). 원격 GPU·공유 앱 자원은 작업별로 분리하지 않습니다.",12,"muted"));perfJobs.Children.Add(perfJobsText);
        perfBenchmark.Children.Add(Label("최적화 전후 비교",17));perfBenchmark.Children.Add(Label("기존 오프라인 벤치마크 비교 JSON을 선택합니다. 측정값은 보고서에 기록된 값이며 실행 중 추론을 시작하지 않습니다.",12,"muted"));perfBenchmark.Children.Add(Btn("비교 보고서 열기",OpenPerformanceReport));perfBenchmark.Children.Add(perfBenchmarkText);
        perfBenchmarkText.Text="보고서 선택 대기";
        var tabs=new StackPanel{Orientation=Orientation.Horizontal};
        string[] names={"시스템 개요","AI 작업","벤치마크"};
        for(int i=0;i<names.Length;i++){int index=i;tabs.Children.Add(Btn(names[i],()=>{perfTab=index;ShowPerformanceTab();}));}
        ShowPerformanceTab();
        return Card(Scroll(Stack(Label(PerformancePage,23),tabs,perfOverview,perfJobs,perfBenchmark)));
    }
    void ShowPerformanceTab(){
        perfOverview.Visibility=perfTab==0?Visibility.Visible:Visibility.Collapsed;
        perfJobs.Visibility=perfTab==1?Visibility.Visible:Visibility.Collapsed;
        perfBenchmark.Visibility=perfTab==2?Visibility.Visible:Visibility.Collapsed;
        SyncPerformance();
    }
    bool PerformanceVisible()=>!testing&&!exiting&&page==PerformancePage&&IsVisible&&WindowState!=WindowState.Minimized&&perfTab==0;
    void SyncPerformance(){
        if(!PerformanceVisible()){
            RenderPerformanceJobs();
            perfTimer?.Stop();var old=perfCancel;perfCancel=null;old?.Cancel();if(old!=perfActive)old?.Dispose();
            return;
        }
        if(perfTimer?.IsEnabled==true)return;
        perfSampler??=new PerformanceMonitor();perfResetCpu=true;perfGpuRendered=false;perfRenderedGpuAt=null;perfRenderedGpu=null;perfSamples.Clear();perfCpuLine.Clear();perfRamLine.Clear();perfCancel=new CancellationTokenSource();
        SetPerfText(perfObserved,"수집 준비 · 5초 간격");SetPerfText(perfHostCpu,"미측정");SetPerfText(perfRam,"미측정");SetPerfText(perfAppCpu,"미측정");SetPerfText(perfAppRam,"미측정");SetPerfText(perfGpu,"미측정");
        if(perfTimer==null){
            perfTimer=new DispatcherTimer(DispatcherPriority.Background,Dispatcher){Interval=TimeSpan.FromSeconds(5)};
            perfTimer.Tick+=PerformanceTick;
        }
        perfTimer.Start();_=CollectPerformance();
    }
    async void PerformanceTick(object? sender,EventArgs e)=>await CollectPerformance();
    async Task CollectPerformance(){
        if(perfActive!=null||!PerformanceVisible()||perfSampler==null||perfCancel==null)return;
        var sampler=perfSampler;var source=perfCancel;var token=source.Token;perfActive=source;
        bool resetCpu=perfResetCpu;perfResetCpu=false;
        try{
            var s=await Task.Run(()=>{if(resetCpu)sampler.ResetCpuBaseline();return sampler.ReadAsync(token);},token);
            if(token.IsCancellationRequested||perfCancel!=source||!PerformanceVisible())return;
            RenderPerformance(s);
        }catch(OperationCanceledException){}catch(Exception){if(PerformanceVisible()&&!token.IsCancellationRequested)SetPerfText(perfObserved,"측정 실패 · 다음 표본에서 다시 확인");}
        finally{
            perfActive=null;
            if(perfCancel!=source){
                source.Dispose();
                // A new visible session may have started while cancellation drained.
                // Its initial request was skipped; collect now rather than wait five seconds.
                if(PerformanceVisible()&&perfCancel!=null)_=CollectPerformance();
            }
        }
    }
    static string PerfPct(double? n)=>n.HasValue?$"{n.Value:0.0}%":"미측정";
    static string PerfMiB(double bytes)=>$"{bytes/1048576:0.0} MiB";
    static void SetPerfText(TextBlock target,string value){if(target.Text!=value)target.Text=value;}
    void RenderPerformance(PerformanceMonitor.Sample s){
        SetPerfText(perfHostCpu,PerfPct(s.HostCpu));
        SetPerfText(perfRam,s.UsedRam.HasValue&&s.TotalRam.HasValue?$"{s.UsedRam.Value/1073741824.0:0.0} / {s.TotalRam.Value/1073741824.0:0.0} GiB":"미측정");
        SetPerfText(perfAppCpu,PerfPct(s.AppCpu));SetPerfText(perfAppRam,PerfMiB(s.WorkingSet)+"\nPrivate "+PerfMiB(s.PrivateBytes));
        if(!perfGpuRendered||!ReferenceEquals(perfRenderedGpu,s.Gpus)||perfRenderedGpuAt!=s.GpuAt){
            perfGpuRendered=true;
            perfRenderedGpu=s.Gpus;perfRenderedGpuAt=s.GpuAt;
            SetPerfText(perfGpu,s.Gpus==null?(s.GpuAt.HasValue?"미측정 · NVIDIA 도구 미지원 또는 조회 실패":"미측정 · GPU 수집 대기"):string.Join("\n",s.Gpus.Select(g=>$"{g.Name} · {PerfPct(g.Busy)}\nVRAM {(g.UsedMiB.HasValue?$"{g.UsedMiB:0}":"미측정")} / {(g.TotalMiB.HasValue?$"{g.TotalMiB:0}":"미측정")} MiB")));
        }
        SetPerfText(perfObserved,"관측 "+s.At.ToLocalTime().ToString("HH:mm:ss")+(s.GpuAt.HasValue?(s.Gpus==null?" · GPU 조회 ":" · GPU 관측 ")+s.GpuAt.Value.ToLocalTime().ToString("HH:mm:ss"):"")+" · 앱 프로세스만 (CLI 제외)");
        perfSamples.Enqueue(s);while(perfSamples.Count>20)perfSamples.Dequeue();
        Span<Point> cpu=stackalloc Point[PerfMonitorLine.Capacity],ram=stackalloc Point[PerfMonitorLine.Capacity];
        int cpuCount=0,ramCount=0,i=0;foreach(var v in perfSamples){
            double x=i++*300.0/19;
            if(v.HostCpu.HasValue)cpu[cpuCount++]=new Point(x,100-Math.Clamp(v.HostCpu.Value,0,100));
            if(v.UsedRam.HasValue&&v.TotalRam>0)ram[ramCount++]=new Point(x,100-Math.Clamp(100.0*v.UsedRam.Value/v.TotalRam.Value,0,100));
        }
        perfCpuLine.SetPoints(cpu[..cpuCount]);perfRamLine.SetPoints(ram[..ramCount]);
    }
    JobMeasurement BeginJobMeasurement(AgentChoice a){
        var j=new JobMeasurement{Provider=a.Provider,Model=a.Model??"기본 모델"};perfJobLog.Add(j);
        while(perfJobLog.Count>50){int i=perfJobLog.FindIndex(x=>x.Elapsed.HasValue);if(i<0)break;perfJobLog.RemoveAt(i);}
        RenderPerformanceJobs();return j;
    }
    void RenderPerformanceJobs(){
        if(exiting||page!=PerformancePage||perfTab!=1||!IsVisible||WindowState==WindowState.Minimized)return;
        string next=perfJobLog.Count==0?"현재 세션에서 측정된 작업 없음":string.Join("\n\n",perfJobLog.AsEnumerable().Reverse().Take(20).Select(j=>$"{j.Provider} · {j.Model} · {j.State}\n첫 응답 {(j.FirstText.HasValue?$"{j.FirstText/1000:0.00}s":"미측정")} / 전체 {(j.Elapsed.HasValue?$"{j.Elapsed/1000:0.00}s":"진행 중")} · 총 토큰 {(j.Tokens?.ToString()??"미제공")}\n작업별 CPU/RAM/GPU: 미측정"));
        if(perfJobsText.Text!=next)perfJobsText.Text=next;
    }
    void OpenPerformanceReport(){
        var dialog=new Microsoft.Win32.OpenFileDialog{Filter="벤치마크 비교 JSON (*.json)|*.json",CheckFileExists=true,Multiselect=false};
        if(dialog.ShowDialog(this)!=true)return;
        try{
            using var f=new FileStream(dialog.FileName,FileMode.Open,FileAccess.Read,FileShare.Read);
            if(f.Length>256*1024)throw new InvalidDataException();
            using var d=JsonDocument.Parse(f,new JsonDocumentOptions{MaxDepth=12});perfBenchmarkText.Text=FormatPerformanceReport(d.RootElement);
        }catch{perfBenchmarkText.Text="지원하지 않는 비교 보고서 또는 읽기 오류";}
    }
    static string FormatPerformanceReport(JsonElement d){
        if(Prop(d,"schema").ValueKind!=JsonValueKind.Number||Prop(d,"schema").GetInt32()!=1)throw new InvalidDataException();
        var metrics=Prop(d,"metrics");var result=new List<string>();
        foreach(var (key,label,div,unit) in new[]{("process_to_first_render_ms","첫 화면",1.0,"ms"),("idle_cpu_percent","유휴 CPU",1.0,"%"),("idle_working_set_bytes","유휴 RAM",1048576.0,"MiB"),("idle_private_bytes","Private Memory",1048576.0,"MiB"),("navigation_p95_ms","화면 전환 P95",1.0,"ms")}){
            var m=Prop(metrics,key);var a=Prop(Prop(m,"before"),"median");var b=Prop(Prop(m,"after"),"median");
            if(a.ValueKind!=JsonValueKind.Number||b.ValueKind!=JsonValueKind.Number||!a.TryGetDouble(out double x)||!b.TryGetDouble(out double y)||!double.IsFinite(x)||!double.IsFinite(y)||x<0||y<0)continue;
            result.Add($"{label}: {x/div:0.###} → {y/div:0.###} {unit}"+(Prop(m,"ranges_overlap").ValueKind==JsonValueKind.True?" · 범위 중첩":""));
        }
        if(result.Count==0)throw new InvalidDataException();
        return "오프라인 비교 보고서 · 가져온 값 / 독립 검증 아님\n"+string.Join("\n",result)+"\n실계정·정상 타이머·장시간 효과와 구분하세요.";
    }
    void PerformanceSelfTest(){
        PerfMonitorFixture.Run();
        var parsed=PerformanceMonitor.ParseGpu("Fixture GPU, 16000, 4000, 25\nOther, N/A, N/A, N/A\nInvalid, 100, 101, 105");
        if(parsed.Length!=3||parsed[0].Busy!=25||parsed[1].Busy!=null||parsed[2].Busy!=null||parsed[2].UsedMiB!=null||PerformanceMonitor.PercentDelta(25,100)!=25||PerformanceMonitor.PercentDelta(200,100)!=null)throw new Exception("performance GPU/CPU parser");
        var sampler=new PerformanceMonitor();var sample=sampler.Read(CancellationToken.None,false);
        if(sample.TotalRam==null||sample.WorkingSet<=0||sample.PrivateBytes<=0||sample.AppCpu!=null)throw new Exception("performance system sample");
        var before=prompt.Text;Navigate(PerformancePage);UpdateLayout();
        for(int i=0;i<25;i++)RenderPerformance(sample with { HostCpu=25,UsedRam=50,TotalRam=100 });
        if(perfSamples.Count!=20||perfCpuLine.Count!=20||perfRamLine.Count!=20||perfCpuLine.PointAt(19).X!=300||perfCpuLine.PointAt(19).Y!=75||perfRamLine.PointAt(19).Y!=50)throw new Exception("W02 graph bounds");
        var line=new PerfMonitorLine();var points=new[]{new Point(0,20),new Point(300,30)};
        if(!line.SetPoints(points)||line.SetPoints(points)||line.Count!=2||line.PointAt(1)!=points[1])throw new Exception("W02 graph no-op/reuse");
        points[1]=new Point(300,40);if(!line.SetPoints(points)||line.PointAt(1)!=points[1])throw new Exception("W02 graph change");
        line.Clear();if(line.Count!=0||line.SetPoints(Array.Empty<Point>()))throw new Exception("W02 graph reset");
        perfSamples.Clear();perfCpuLine.Clear();perfRamLine.Clear();
        RenderPerformance(sample with {Gpus=null,GpuAt=null});if(!perfGpu.Text.Contains("수집 대기"))throw new Exception("W02 GPU pending display");
        RenderPerformance(sample with {Gpus=null,GpuAt=sample.At});if(!perfGpu.Text.Contains("조회 실패")||!perfObserved.Text.Contains("GPU 조회"))throw new Exception("W02 GPU failure display");
        RenderPerformance(sample);perfTab=1;ShowPerformanceTab();
        var j=BeginJobMeasurement(new("codex","fixture","fixture","fixture"));j.FirstText=5;j.Elapsed=10;j.Tokens=12;j.State="completed";RenderPerformanceJobs();
        if(!perfBuilt||!perfJobsText.Text.Contains("12")||!perfJobsText.Text.Contains("미측정"))throw new Exception("performance job fixture");
        perfJobLog.Clear();RenderPerformanceJobs();
        using var doc=JsonDocument.Parse("{\"schema\":1,\"metrics\":{\"process_to_first_render_ms\":{\"before\":{\"median\":500},\"after\":{\"median\":450},\"ranges_overlap\":true}}}");
        if(!FormatPerformanceReport(doc.RootElement).Contains("범위 중첩"))throw new Exception("performance comparison");
        perfTab=0;ShowPerformanceTab();Navigate("채팅");UpdateLayout();
        if(perfTimer?.IsEnabled==true||prompt.Text!=before)throw new Exception("performance hidden policy");
    }
}
