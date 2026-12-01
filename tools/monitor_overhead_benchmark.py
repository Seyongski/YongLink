"""W02 isolated Windows WPF monitor A/B. Never runs production account mode.
Instrumented copies only; requires an explicitly approved exclusive slot.
"""
import argparse, hashlib, io, json, math, os, pathlib, statistics, subprocess, sys, time, zipfile
ROOT=pathlib.Path(__file__).resolve().parents[1]
SHARED=pathlib.Path('F:/YongLink-Benchmarks/T016')
BASE='47468ac809b2efa500df93e76d02c01ea5ebe615'
AFTER='111117944d5e2d93e230635583c3f63d59e1792d'
PROBE=r'''
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Threading;
namespace YongLink;
internal sealed class W02GpuTrace : IDisposable {
    internal sealed record Row(double DurationMs,double? CpuMs,long? PeakWs,long? StartPrivate,int? StartHandles,bool Exited,bool Cancelled,bool Success);
    internal static readonly List<Row> Rows=new();
    internal static int Starts,Active,MaxActive;
    internal static bool Enabled;
    readonly Process p;readonly CancellationToken ct;readonly long start;readonly long? priv;readonly int? handles;
    internal bool Success;
    static T? Try<T>(Func<T> f) where T:struct {try{return f();}catch{return null;}}
    internal W02GpuTrace(Process process,CancellationToken token){p=process;ct=token;start=Stopwatch.GetTimestamp();if(!Enabled)return;
        Interlocked.Increment(ref Starts);int n=Interlocked.Increment(ref Active);lock(Rows){MaxActive=Math.Max(MaxActive,n);}
        try{_=p.SafeHandle;}catch{};priv=Try(()=>p.PrivateMemorySize64);handles=Try(()=>p.HandleCount);
    }
    public void Dispose(){if(!Enabled)return;try{
        bool exited=Try(()=>p.HasExited)==true;
        var row=new Row(Stopwatch.GetElapsedTime(start).TotalMilliseconds,Try(()=>p.TotalProcessorTime.TotalMilliseconds),Try(()=>p.PeakWorkingSet64),priv,handles,exited,ct.IsCancellationRequested,Success);
        lock(Rows)Rows.Add(row);
    }finally{Interlocked.Decrement(ref Active);}}
}
internal sealed partial class MainWindow {
    readonly List<PerformanceMonitor.Sample> w02Samples=new();
    bool w02ProbeOn; int w02Published,w02Missing,w02HiddenPublished,w02ReadErrors,w02Cancelled;
    [DllImport("kernel32.dll",EntryPoint="GetSystemTimes")] static extern bool W02System(out long idle,out long kernel,out long user);
    sealed record W02Mem(double At,long Private,long Ws,int Handles,double CpuMs);
    sealed record W02Phase(string Name,double Seconds,int Samples,int GpuStarts,bool TimerStopped,bool Drained,bool HiddenState);
    void W02Observed(PerformanceMonitor.Sample s){w02Samples.Add(s);w02Published++;if(s.Gpus==null)w02Missing++;if(!PerformanceVisible())w02HiddenPublished++;}
    internal async void RunW02Probe(Application app,string output,bool on,string theme){
        using var p=Process.GetCurrentProcess();var rows=new List<W02Mem>();var phases=new List<W02Phase>();var slips=new List<double>();
        var clock=Stopwatch.StartNew();var timer=new DispatcherTimer(DispatcherPriority.Background,Dispatcher){Interval=TimeSpan.FromMilliseconds(100)};
        long last=0; double nextMem=0; bool startHost=false;long idle0=0,k0=0,u0=0;
        W02Mem Mem(){p.Refresh();return new(clock.Elapsed.TotalSeconds,p.PrivateMemorySize64,p.WorkingSet64,p.HandleCount,p.TotalProcessorTime.TotalMilliseconds);}
        async Task Wait(double seconds){await Task.Delay(TimeSpan.FromSeconds(seconds));}
        async Task Hidden(string name,Action hide,Action show){
            hide();double t=clock.Elapsed.TotalSeconds;int samples=w02Published,starts=Volatile.Read(ref W02GpuTrace.Starts);bool stopped=perfTimer?.IsEnabled!=true;
            bool state=name=="minimized"?WindowState==WindowState.Minimized:name=="mini"?!IsVisible&&mini.IsVisible:!IsVisible&&!mini.IsVisible;
            await Wait(6);phases.Add(new(name,clock.Elapsed.TotalSeconds-t,w02Published-samples,Volatile.Read(ref W02GpuTrace.Starts)-starts,stopped&&perfTimer?.IsEnabled!=true,perfActive==null&&W02GpuTrace.Active==0,state));show();
        }
        try{
            // No production startup, tray registration, account restoration or external AI.
            mini.ShowActivated=false;ShowActivated=false;ApplyTheme(theme,false);Navigate(PerformancePage);UpdateLayout();await Wait(2);
            W02GpuTrace.Enabled=true;clock.Restart();var first=Mem();rows.Add(first);startHost=W02System(out idle0,out k0,out u0);
            last=Stopwatch.GetTimestamp();timer.Tick+=(_,_)=>{long now=Stopwatch.GetTimestamp();slips.Add(Math.Max(0,Stopwatch.GetElapsedTime(last,now).TotalMilliseconds-100));last=now;if(clock.Elapsed.TotalSeconds>=nextMem){rows.Add(Mem());nextMem=clock.Elapsed.TotalSeconds+1;}};timer.Start();
            w02ProbeOn=on;SyncPerformance();await Wait(18);
            // Rapid tab re-entry while the real collector can be in flight.
            for(int i=0;i<6;i++){perfTab=1;ShowPerformanceTab();await Wait(0.4);perfTab=0;ShowPerformanceTab();await Wait(1.6);}
            await Hidden("mini",()=>{mini.Show();Hide();},()=>{mini.Hide();Show();});
            await Hidden("minimized",()=>WindowState=WindowState.Minimized,()=>WindowState=WindowState.Normal);
            await Hidden("tray-equivalent",()=>{mini.Hide();Hide();},()=>Show());
            await Wait(12);var beforeDrain=Mem();w02ProbeOn=false;SyncPerformance();Hide();await Wait(5);timer.Stop();var end=Mem();rows.Add(end);
            bool endHost=W02System(out long idle,out long k,out long u);long total=k-k0+u-u0;double? host=startHost&&endHost&&total>0?100.0*(total-(idle-idle0))/total:null;
            W02GpuTrace.Row[] gpu;lock(W02GpuTrace.Rows)gpu=W02GpuTrace.Rows.ToArray();
            var report=new{schema=1,on,theme,elapsed=end.At,logicalProcessors=Environment.ProcessorCount,runtime=Environment.Version.ToString(),first,beforeDrain,end,appCpuMs=end.CpuMs-first.CpuMs,hostCpuPercent=host,memory=rows,dispatcherSlipMs=slips,gpu,starts=W02GpuTrace.Starts,maxActive=W02GpuTrace.MaxActive,activeEnd=W02GpuTrace.Active,published=w02Published,samples=w02Samples,missingGpuSamples=w02Missing,hiddenPublished=w02HiddenPublished,readErrors=w02ReadErrors,cancelledReads=w02Cancelled,phases,drained=perfActive==null&&perfTimer?.IsEnabled!=true&&W02GpuTrace.Active==0,graphCount=perfSamples.Count};
            using var f=new FileStream(output,FileMode.CreateNew,FileAccess.Write,FileShare.None);JsonSerializer.Serialize(f,report);Environment.ExitCode=0;
        }catch(Exception e){File.WriteAllText(output+".error",e.ToString());Environment.ExitCode=1;}
        finally{timer.Stop();w02ProbeOn=false;exiting=true;SyncPerformance();mini.Close();Close();app.Shutdown();}
    }
}
'''
AUDIT_PROBE=r'''
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Diagnostics.Tracing;
using System.Collections.Concurrent;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Threading;
using Microsoft.Win32.SafeHandles;
namespace YongLink;
internal sealed class W02Lifetime : IDisposable {
    internal sealed record Row(bool Exited,bool ProcessClosed,bool? StdoutClosed,bool? StderrClosed,bool? LimitDisposed,bool? CleanupDisposed,bool Cancelled,bool Success);
    internal static readonly List<Row> Rows=new();
    internal static int Starts,Active,MaxActive;
    internal static TaskCompletionSource<bool>? LaunchSignal;
    internal static ManualResetEventSlim? LaunchRelease;
    internal static bool GateReleased;
    Process? process; SafeHandle? ph,stdout,stderr; CancellationTokenSource? limit,cleanup; CancellationToken token;
    internal bool Success;
    static SafeHandle? Handle(Stream s)=>s switch{FileStream f=>f.SafeFileHandle,PipeStream p=>p.SafePipeHandle,_=>null};
    internal void Attach(Process p,CancellationToken ct){process=p;token=ct;ph=p.SafeHandle;stdout=Handle(p.StandardOutput.BaseStream);stderr=Handle(p.StandardError.BaseStream);Interlocked.Increment(ref Starts);int n=Interlocked.Increment(ref Active);lock(Rows){MaxActive=Math.Max(MaxActive,n);}
        var signal=LaunchSignal;var release=LaunchRelease;if(signal!=null&&release!=null){signal.TrySetResult(true);GateReleased=release.Wait(2000);}
    }
    internal void Link(CancellationTokenSource c)=>limit=c;
    internal void Cleanup(CancellationTokenSource c)=>cleanup=c;
    internal bool Exited;
    internal void MarkExit(){try{Exited=process?.HasExited==true;}catch{}}
    internal static bool Disposed(CancellationTokenSource c){try{_=c.Token;return false;}catch(ObjectDisposedException){return true;}}
    public void Dispose(){if(process==null)return;try{lock(Rows)Rows.Add(new(Exited,ph?.IsClosed==true,stdout?.IsClosed,stderr?.IsClosed,limit==null?null:Disposed(limit),cleanup==null?null:Disposed(cleanup),token.IsCancellationRequested,Success));}finally{Interlocked.Decrement(ref Active);}}
}
internal sealed class W02ExitMark:IDisposable {readonly W02Lifetime l;internal W02ExitMark(W02Lifetime x)=>l=x;public void Dispose()=>l.MarkExit();}
// Own-process runtime event counts only; no system-wide trace or payload capture.
internal sealed class W02RuntimeTrace:EventListener {
    static readonly ConcurrentDictionary<string,int> Counts=new();
    protected override void OnEventSourceCreated(EventSource source){if(source.Name=="Microsoft-Windows-DotNETRuntime")EnableEvents(source,EventLevel.Verbose,(EventKeywords)0x10000);}
    protected override void OnEventWritten(EventWrittenEventArgs args){string? n=args.EventName;if(n!=null&&(n.StartsWith("ThreadPool",StringComparison.Ordinal)||n.StartsWith("Thread",StringComparison.Ordinal)))Counts.AddOrUpdate(n,1,(_,v)=>v+1);}
    internal static Dictionary<string,int> Snapshot()=>new(Counts);
}
internal static class W02HandleTypes {
    [DllImport("ntdll.dll")] static extern int NtQueryInformationProcess(IntPtr p,int cls,IntPtr buf,int len,out int ret);
    [DllImport("ntdll.dll")] static extern int NtQueryObject(IntPtr h,int cls,IntPtr buf,int len,out int ret);
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll")] static extern uint GetFileType(IntPtr handle);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeThread(IntPtr handle,out uint code);
    static Dictionary<string,HashSet<long>> previous=new();
    internal sealed record Snapshot(int Count,Dictionary<string,int> Types,int Unknown,int Status,Dictionary<string,int>? Added=null,Dictionary<string,int>? Removed=null,int ThreadAlive=0,int ThreadExited=0,int ThreadUnknown=0);
    internal static Snapshot Read(){
        if(IntPtr.Size!=8)return new(0,new(),0,-2);
        int len=65536;IntPtr buf=IntPtr.Zero,obj=IntPtr.Zero;var types=new Dictionary<string,int>();var names=new Dictionary<int,string>();int unknown=0,threadAlive=0,threadExited=0,threadUnknown=0;var current=new Dictionary<string,HashSet<long>>();
        try{
            int status;for(;;){buf=Marshal.AllocHGlobal(len);status=NtQueryInformationProcess(GetCurrentProcess(),51,buf,len,out int need);if(status>=0)break;Marshal.FreeHGlobal(buf);buf=IntPtr.Zero;if(status!=unchecked((int)0xc0000004)||len>=8388608)return new(0,types,0,status);len=Math.Max(len*2,need);}
            int count=checked((int)Marshal.ReadInt64(buf));if(count<0||16L+40L*count>len)return new(0,types,0,-1);
            obj=Marshal.AllocHGlobal(4096);
            for(int i=0;i<count;i++){
                IntPtr entry=IntPtr.Add(buf,16+40*i),h=Marshal.ReadIntPtr(entry);int index=Marshal.ReadInt32(entry,28);
                if(!names.TryGetValue(index,out string? name)){
                    int st=NtQueryObject(h,2,obj,4096,out _);if(st<0){unknown++;continue;}
                    int bytes=(ushort)Marshal.ReadInt16(obj);IntPtr str=Marshal.ReadIntPtr(obj,8);name=bytes>0&&bytes<=4096&&str!=IntPtr.Zero?Marshal.PtrToStringUni(str,bytes/2):null;
                    if(string.IsNullOrEmpty(name)){unknown++;continue;}names[index]=name;
                }
                if(name=="File"&&GetFileType(h)==3)name="File/Pipe";
                types.TryGetValue(name,out int n);types[name]=n+1;
                if(name is "Event" or "Thread" or "IoCompletion"){
                    if(!current.TryGetValue(name,out var set)){set=new();current[name]=set;}set.Add(h.ToInt64());
                    if(name=="Thread"){if(!GetExitCodeThread(h,out uint code))threadUnknown++;else if(code==259)threadAlive++;else threadExited++;}
                }
            }
            var added=new Dictionary<string,int>();var removed=new Dictionary<string,int>();
            foreach(string kind in new[]{"Event","Thread","IoCompletion"}){
                var prior=previous.TryGetValue(kind,out var a)?a:new HashSet<long>();var now=current.TryGetValue(kind,out var b)?b:new HashSet<long>();
                added[kind]=now.Count(h=>!prior.Contains(h));removed[kind]=prior.Count(h=>!now.Contains(h));
            }
            previous=current;return new(count,types,unknown,0,added,removed,threadAlive,threadExited,threadUnknown);
        }finally{if(buf!=IntPtr.Zero)Marshal.FreeHGlobal(buf);if(obj!=IntPtr.Zero)Marshal.FreeHGlobal(obj);}
    }
}
internal sealed partial class MainWindow {
    bool w02ProbeOn; int w02Published,w02Missing,w02HiddenPublished,w02ReadErrors,w02Cancelled,w02CtsCreated,w02CtsDisposed,w02CtsBad;
    PerformanceMonitor.Sample? w02Last;
    void W02Observed(PerformanceMonitor.Sample s){w02Last=s;w02Published++;if(s.Gpus==null)w02Missing++;if(!PerformanceVisible())w02HiddenPublished++;}
    void W02Disposed(CancellationTokenSource? c){if(c==null)return;w02CtsDisposed++;if(!W02Lifetime.Disposed(c))w02CtsBad++;}
    sealed record Snap(string Stage,int Cycles,double At,int Handles,long Private,long Ws,int Threads,int PoolThreads,long PendingWork,long CompletedWork,long ManagedBytes,int Gen0,int Gen1,int Gen2,int CtsCreated,int CtsDisposed,int CtsBad,bool TimerOn,bool SessionActive,int GpuStarts,int GpuActive,int Published,int Missing,int HiddenPublished,int Cancelled,int ReadErrors,W02HandleTypes.Snapshot HandleTypes,Dictionary<string,int> RuntimeEvents);
    internal async void RunW02Probe(Application app,string output,bool on,string theme){
        using var p=Process.GetCurrentProcess();var clock=Stopwatch.StartNew();var snaps=new List<Snap>();var phases=new List<object>();int goal=int.TryParse(Environment.GetEnvironmentVariable("W02_CYCLES"),out int cc)?cc:120;int soak=int.TryParse(Environment.GetEnvironmentVariable("W02_SOAK"),out int ss)?ss:0;bool fast=goal!=120;int cycles=0;int hiddenFailures=0,hiddenGpuStarts=0,timerChanges=0;object? firstTimer=null;
        async Task Wait(int ms)=>await Task.Delay(ms);
        async Task Drain(){for(int i=0;i<100&&(perfActive!=null||W02Lifetime.Active!=0);i++)await Wait(50);if(perfActive!=null||W02Lifetime.Active!=0)throw new Exception("collector drain timeout");}
        void Snapshot(string stage){p.Refresh();var types=W02HandleTypes.Read();snaps.Add(new(stage,cycles,clock.Elapsed.TotalSeconds,p.HandleCount,p.PrivateMemorySize64,p.WorkingSet64,p.Threads.Count,ThreadPool.ThreadCount,ThreadPool.PendingWorkItemCount,ThreadPool.CompletedWorkItemCount,GC.GetTotalMemory(false),GC.CollectionCount(0),GC.CollectionCount(1),GC.CollectionCount(2),w02CtsCreated,w02CtsDisposed,w02CtsBad,perfTimer?.IsEnabled==true,perfActive!=null,W02Lifetime.Starts,W02Lifetime.Active,w02Published,w02Missing,w02HiddenPublished,w02Cancelled,w02ReadErrors,types,W02RuntimeTrace.Snapshot()));
            // Progress is a checkpoint only; the final JSON is emitted after completed drain.
            if(goal==1000){var temp=output+".progress.tmp";try{File.WriteAllText(temp,JsonSerializer.Serialize(new{on,goal,soak,stage,cycles,seconds=clock.Elapsed.TotalSeconds,last=snaps[^1]}));File.Move(temp,output+".progress.json",true);}catch(IOException){}}
        }
        async Task Cycle(int i){
            int n=w02Published,starts=W02Lifetime.Starts;
            switch(i%4){case 0:perfTab=1;ShowPerformanceTab();break;case 1:mini.Show();Hide();break;case 2:WindowState=WindowState.Minimized;break;default:mini.Hide();Hide();break;}
            await Wait(fast?30:200);await Drain();if(perfTimer?.IsEnabled==true||w02Published!=n||perfCancel!=null)hiddenFailures++;hiddenGpuStarts+=W02Lifetime.Starts-starts;
            switch(i%4){case 0:perfTab=0;ShowPerformanceTab();break;case 1:mini.Hide();Show();break;case 2:WindowState=WindowState.Normal;break;default:Show();break;}
            await Wait(fast?80:800);if(on&&perfTimer!=null){if(firstTimer==null)firstTimer=perfTimer;else if(!ReferenceEquals(firstTimer,perfTimer))timerChanges++;}cycles++;
        }
        async Task Stop(){w02ProbeOn=false;SyncPerformance();await Drain();await Wait(1000);}
        using var runtimeTrace=goal==1000?new W02RuntimeTrace():null;
        try{
            mini.ShowActivated=false;ShowActivated=false;ApplyTheme(theme,false);Navigate(PerformancePage);UpdateLayout();await Wait(2000);Snapshot("cold");
            w02ProbeOn=on;SyncPerformance();if(goal==1000)await Wait(15000);for(int i=0;i<20;i++)await Cycle(i);await Stop();Snapshot("warm-drained");
            // Checkpoints are cumulative within this process after warm-up.
            int[] targets=goal==120?new[]{60,120}:new[]{100,300,1000}.Where(n=>n<=goal).ToArray();
            int round=0;
            foreach(int target in targets){
                round++;double start=clock.Elapsed.TotalSeconds;int first=cycles;w02ProbeOn=on;SyncPerformance();
                while(cycles-20<target){await Cycle(cycles);if((cycles-20)%50==0)Snapshot($"cycle-{cycles-20}");}
                await Stop();await Wait(4000);Snapshot($"r{round}-drained");phases.Add(new{round,seconds=clock.Elapsed.TotalSeconds-start,cycles=cycles-first,target});
            }
            if(soak>0){
                w02ProbeOn=on;SyncPerformance();var until=clock.Elapsed.TotalSeconds+soak;Snapshot("soak-start");
                while(clock.Elapsed.TotalSeconds<until){await Wait(30000);Snapshot("soak-sample");}
                await Stop();await Wait(4000);Snapshot("soak-drained");
            }
            await Wait(5000);Snapshot("final-idle");
            // Identical deterministic rendering microbenchmark, outside the collector timing.
            // Use layout validity as a proxy, not an ETW count of Measure/Arrange/Render.
            var ui=new List<object>();
            if(Environment.GetEnvironmentVariable("W02_UI")=="1"){
                var sample=new PerformanceMonitor.Sample(DateTimeOffset.UnixEpoch,25,50,100,12,100000000,90000000,null,null);
                int layout=0;EventHandler handler=(_,_)=>layout++;perfCpuLine.LayoutUpdated+=handler;
                try{
                    for(int i=0;i<25;i++)RenderPerformance(sample);UpdateLayout();
                    foreach(bool changed in new[]{false,true}){
                        int invalidMeasure=0,invalidArrange=0,layoutStart=layout;long alloc=GC.GetAllocatedBytesForCurrentThread();var sw=Stopwatch.StartNew();
                        for(int i=0;i<300;i++){
                            var next=changed?sample with{HostCpu=i%100,UsedRam=(ulong)(i%100),At=sample.At.AddSeconds(i)}:sample;
                            RenderPerformance(next);
                            if(!perfCpuLine.IsMeasureValid||!perfRamLine.IsMeasureValid)invalidMeasure++;
                            if(!perfCpuLine.IsArrangeValid||!perfRamLine.IsArrangeValid)invalidArrange++;
                            UpdateLayout();
                        }
                        ui.Add(new{changed,count=300,ms=sw.Elapsed.TotalMilliseconds,allocated=GC.GetAllocatedBytesForCurrentThread()-alloc,invalidMeasure,invalidArrange,layoutEvents=layout-layoutStart});
                    }
                }finally{perfCpuLine.LayoutUpdated-=handler;}
            }
            int measuredStarts=W02Lifetime.Starts;int measuredPublished=w02Published,measuredMissing=w02Missing;
            object? cancelProbe=null;
            // Isolated cancellation check AFTER all measurement checkpoints. The test-only
            // launch gate guarantees the real child exists before the visibility cancellation.
            if(on){
                await Wait(10100);int started=W02Lifetime.Starts,issued=w02Published;
                using var release=new ManualResetEventSlim(false);
                var signal=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                W02Lifetime.LaunchSignal=signal;W02Lifetime.LaunchRelease=release;W02Lifetime.GateReleased=false;
                bool launched=false;
                try{
                    w02ProbeOn=true;SyncPerformance();
                    launched=await Task.WhenAny(signal.Task,Task.Delay(3000))==signal.Task;
                    perfTab=1;ShowPerformanceTab();
                }finally{release.Set();W02Lifetime.LaunchSignal=null;W02Lifetime.LaunchRelease=null;}
                await Drain();bool cancelledUnpublished=w02Published==issued;bool gateReleased=W02Lifetime.GateReleased;
                var cancelledRow=W02Lifetime.Rows.LastOrDefault();
                perfTab=0;ShowPerformanceTab();await Wait(500);await Drain();
                bool immediateMissing=w02Published>issued&&w02Last?.Gpus==null&&w02Last?.GpuAt==null;
                bool noEarlyRetry=W02Lifetime.Starts==started+1;
                await Wait(11000);await Drain();
                bool resumedFresh=W02Lifetime.Starts>started+1&&w02Last?.Gpus!=null&&w02Last?.GpuAt!=null;
                await Stop();
                cancelProbe=new{launched,gateReleased,cancelledUnpublished,immediateMissing,noEarlyRetry,resumedFresh,cancelledRow};
            }
            W02Lifetime.Row[] gpu;lock(W02Lifetime.Rows)gpu=W02Lifetime.Rows.ToArray();
            using var f=new FileStream(output,FileMode.CreateNew,FileAccess.Write,FileShare.None);JsonSerializer.Serialize(f,new{schema=1,on,theme,pid=p.Id,cycles,warmup=20,measuredCycles=cycles-20,phases,snaps,gpu,ui,goal,soak,measuredStarts,measuredPublished,measuredMissing,cancelProbe,starts=W02Lifetime.Starts,maxActive=W02Lifetime.MaxActive,activeEnd=W02Lifetime.Active,hiddenFailures,hiddenGpuStarts,timerChanges,published=w02Published,missing=w02Missing,hiddenPublished=w02HiddenPublished,cancelled=w02Cancelled,readErrors=w02ReadErrors,ctsCreated=w02CtsCreated,ctsDisposed=w02CtsDisposed,ctsBad=w02CtsBad,drained=perfActive==null&&perfCancel==null&&perfTimer?.IsEnabled!=true&&W02Lifetime.Active==0});Environment.ExitCode=0;
        }catch(Exception e){File.WriteAllText(output+".error",e.ToString());Environment.ExitCode=1;}
        finally{w02ProbeOn=false;exiting=true;SyncPerformance();mini.Close();Close();app.Shutdown();}
    }
}
'''

def run(cmd, **kw):
    return subprocess.run(cmd,stdin=subprocess.DEVNULL,check=True,**kw)
def change(path, old, new):
    s=path.read_text(encoding='utf-8-sig')
    if s.count(old)!=1: raise RuntimeError(f'anchor count {s.count(old)} {path.name}: {old[:80]}')
    path.write_text(s.replace(old,new),encoding='utf-8')
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def prepare(out, rev, label, audit=False, working=False, no_gc_regression=False):
    src=out/label/'src';src.mkdir(parents=True)
    raw=subprocess.check_output(['git','archive','--format=zip',rev,'desktop','tools','ui','providers','mobile'],cwd=ROOT,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:z.extractall(src)
    d=src/'desktop'
    if working:
        for name in ('PerformanceMonitor.cs','PerformanceView.cs','PerfMonitorFixture.cs','PerfMonitorLine.cs'):
            if not (ROOT/'desktop'/name).is_file():continue
            (d/name).write_bytes((ROOT/'desktop'/name).read_bytes())
    original={n:sha(d/n) for n in ['Program.cs','PerformanceMonitor.cs','PerformanceView.cs']}
    if no_gc_regression:
        # The shared self-test calls forced GC. Only the disposable copied Program.cs
        # is adjusted; no production or worktree shared file is modified.
        path=d/'Program.cs';source=path.read_text(encoding='utf-8-sig')
        if source.count('GC.GetTotalMemory(true)')!=2 or source.count('GC.Collect();GC.WaitForPendingFinalizers();GC.Collect();')!=1:raise RuntimeError('shared GC self-test anchors changed')
        path.write_text(source.replace('GC.GetTotalMemory(true)','GC.GetTotalMemory(false)').replace('GC.Collect();GC.WaitForPendingFinalizers();GC.Collect();',''),encoding='utf-8')
    else:
        (d/'PerfMonitorW02IsolatedProbe.cs').write_text(AUDIT_PROBE if audit else PROBE,encoding='utf-8')
        change(d/'Program.cs','        if(args.Length==2&&args[0]=="--perf-sample"){','''        if(args.Length==4&&args[0]=="--w02-isolated-probe"){
                var probe=new MainWindow(true);app.MainWindow=probe;probe.ShowActivated=false;probe.ShowInTaskbar=false;
                bool started=false;probe.ContentRendered+=(_,_)=>{if(started)return;started=true;probe.RunW02Probe(app,args[1],args[2]=="on",args[3]);};
                probe.Show();app.Run();return;
            }
            if(args.Length==2&&args[0]=="--perf-sample"){''')
        change(d/'PerformanceView.cs','=>!testing&&!exiting&&page==PerformancePage','=>testing&&w02ProbeOn&&!exiting&&page==PerformancePage')
        change(d/'PerformanceView.cs','            RenderPerformance(s);','            W02Observed(s);RenderPerformance(s);')
        change(d/'PerformanceView.cs','}catch(OperationCanceledException){}catch(Exception){','}catch(OperationCanceledException){w02Cancelled++;}catch(Exception){w02ReadErrors++;')
        if audit:
            change(d/'PerformanceMonitor.cs','using var p=Process.Start(psi);if(p==null)return null;', 'using var lifetime=new W02Lifetime();using var p=Process.Start(psi);if(p==null)return null;lifetime.Attach(p,ct);using var exitMark=new W02ExitMark(lifetime);')
            change(d/'PerformanceMonitor.cs','limit.CancelAfter(TimeSpan.FromSeconds(3));','limit.CancelAfter(TimeSpan.FromSeconds(3));lifetime.Link(limit);')
            change(d/'PerformanceMonitor.cs','await p.WaitForExitAsync(cleanup.Token)','lifetime.Cleanup(cleanup);await p.WaitForExitAsync(cleanup.Token)')
            change(d/'PerformanceMonitor.cs','var rows=ParseGpu(raw);return rows.Length==0?null:rows;','var rows=ParseGpu(raw);lifetime.Success=rows.Length!=0;return rows.Length==0?null:rows;')
            change(d/'PerformanceView.cs','perfCancel=new CancellationTokenSource();','perfCancel=new CancellationTokenSource();w02CtsCreated++;')
            change(d/'PerformanceView.cs','if(old!=perfActive)old?.Dispose();','if(old!=perfActive){old?.Dispose();W02Disposed(old);}')
            change(d/'PerformanceView.cs','source.Dispose();','source.Dispose();W02Disposed(source);')
        else:
            change(d/'PerformanceMonitor.cs','using var p=Process.Start(psi);if(p==null)return null;','using var p=Process.Start(psi);if(p==null)return null;using var trace=new W02GpuTrace(p,ct);')
            change(d/'PerformanceMonitor.cs','var rows=ParseGpu(raw);return rows.Length==0?null:rows;','var rows=ParseGpu(raw);trace.Success=rows.Length!=0;return rows.Length==0?null:rows;')
    target=out/label/'bin'; env=os.environ.copy(); local=out/label/'local';local.mkdir();
    for key,dir in [('TEMP','temp'),('TMP','temp'),('DOTNET_CLI_HOME','cli'),('NUGET_HTTP_CACHE_PATH','http')]:
        p=local/dir;p.mkdir(exist_ok=True);env[key]=str(p)
    env.update(DOTNET_ROOT='F:/YongLink-Mobile-Tools/dotnet',NUGET_PACKAGES='F:/YongLink-Mobile-Tools/nuget',DOTNET_CLI_TELEMETRY_OPTOUT='1',DOTNET_NOLOGO='1',DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1',DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE='true')
    with (out/label/'build.log').open('wb') as log:
        run(['F:/YongLink-Mobile-Tools/dotnet/dotnet.exe','publish',str(d/'YongLink.Desktop.csproj'),'-c','Release','-r','win-x64','--self-contained','true','-p:RuntimeFrameworkVersion=10.0.15','-p:NuGetAudit=false','-p:RestoreSources=F:/YongLink-Mobile-Tools/nuget','-o',str(target)],cwd=src,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=120)
    return target/'YongLink.exe',env,{'revision':rev,'working_overlay':working,'fixture':sha(d/'PerfMonitorFixture.cs') if (d/'PerfMonitorFixture.cs').is_file() else None,'line':sha(d/'PerfMonitorLine.cs') if (d/'PerfMonitorLine.cs').is_file() else None,'original':original,'instrumented':{n:sha(d/n) for n in original},'probe':sha(d/'PerfMonitorW02IsolatedProbe.cs') if (d/'PerfMonitorW02IsolatedProbe.cs').is_file() else None,'no_gc_regression':no_gc_regression,'exe':sha(target/'YongLink.exe'),'dll':sha(target/'YongLink.dll')}
def describe(values):
    v=sorted(x for x in values if x is not None);return dict(n=len(v),min=v[0],median=statistics.median(v),p95=v[math.ceil(.95*len(v))-1],max=v[-1]) if v else None
def stability_metrics(row):
    """Summarize completed own-process checkpoints; slopes are descriptive, not proof of no leaks."""
    snaps=row['snaps']
    warm=next(x for x in snaps if x['Stage']=='warm-drained')
    final=next(x for x in reversed(snaps) if x['Stage']=='final-idle')
    steady=[x for x in snaps if x['Stage'] in ('soak-start','soak-sample')]
    def trend(rows, key, scale=1):
        if not rows:return None
        times=[(x['At']-rows[0]['At'])/60 for x in rows];values=[key(x)/scale for x in rows]
        xbar=statistics.mean(times);ybar=statistics.mean(values);den=sum((x-xbar)**2 for x in times)
        return {'samples':len(rows),'seconds':times[-1]*60,'first':values[0],'last':values[-1],'min':min(values),'max':max(values),'net':values[-1]-values[0],
                'slope_per_min':sum((x-xbar)*(y-ybar) for x,y in zip(times,values))/den if den>0 else None}
    def series(rows):
        return {'handles':trend(rows,lambda x:x['Handles']),'private_mib':trend(rows,lambda x:x['Private'],1048576),
                **{kind:trend(rows,lambda x,k=kind:x['HandleTypes']['Types'].get(k,0)) for kind in ('Event','Thread','IoCompletion','File/Pipe')}}
    tail=[x for x in steady if x['At']>=steady[-1]['At']-300] if steady else []
    gpu=row['gpu'];checks={key:sum(g.get(key) is True for g in gpu) for key in ('Exited','ProcessClosed','StdoutClosed','StderrClosed','LimitDisposed','CleanupDisposed','Success','Cancelled')}
    after_warm=[x for x in snaps if x['At']>warm['At']]
    changes={kind:{field:sum((x['HandleTypes'].get(field) or {}).get(kind,0) for x in after_warm) for field in ('Added','Removed')} for kind in ('Event','Thread','IoCompletion')}
    return {'on':row['on'],'measured_cycles':row['measuredCycles'],'phases':row['phases'],'warm':warm,'final':final,'steady':series(steady),'tail_5min':series(tail),'warm_to_idle':series([warm,final]),'handle_changes_after_warm':changes,'gpu_starts':row['starts'],'gpu_rows':len(gpu),'gpu_checks':checks,'gpu_not_applicable':not row['on'],'cts':[row['ctsCreated'],row['ctsDisposed'],row['ctsBad']],'drained':row['drained'],'hidden_failures':row['hiddenFailures'],'hidden_starts':row['hiddenGpuStarts'],'hidden_published':row['hiddenPublished'],'timer_changes':row['timerChanges'],'cancel_probe':row.get('cancelProbe'),'ui':row.get('ui')}

def metrics(row):
    gpu=row['gpu']; times=[g['CpuMs'] for g in gpu]; all_cpu=len(times)==row['starts'] and all(t is not None for t in times)
    child=sum(times) if all_cpu else None;elapsed=row['elapsed'];n=row['logicalProcessors']; app=row['appCpuMs']
    return {'app_cpu_percent':app/(elapsed*n*10),'gpu_cpu_ms':child,'combined_cpu_percent':(app+child)/(elapsed*n*10) if child is not None else None,'host_cpu_percent':row['hostCpuPercent'],'private_peak_mib':max(m['Private'] for m in row['memory'])/1048576,'ws_peak_mib':max(m['Ws'] for m in row['memory'])/1048576,'private_end_mib':row['end']['Private']/1048576,'handle_start':row['first']['Handles'],'handle_end':row['end']['Handles'],'handle_delta':row['end']['Handles']-row['first']['Handles'],'handles_peak':max(m['Handles'] for m in row['memory']),'dispatcher_p95_ms':describe(row['dispatcherSlipMs'])['p95'],'gpu_starts':row['starts'],'gpu_duration_ms':describe([g['DurationMs'] for g in gpu]),'gpu_peak_ws_mib':describe([g['PeakWs']/1048576 if g['PeakWs'] is not None else None for g in gpu]),'gpu_start_private_mib':describe([g['StartPrivate']/1048576 if g['StartPrivate'] is not None else None for g in gpu]),'gpu_success':sum(g['Success'] for g in gpu),'gpu_cancelled':sum(g['Cancelled'] for g in gpu),'gpu_unexited':sum(not g['Exited'] for g in gpu),'published':row['published'],'missing_gpu_samples':row['missingGpuSamples'],'read_errors':row['readErrors'],'cancelled_reads':row['cancelledReads'],'hidden_published':row['hiddenPublished'],'max_active':row['maxActive'],'drained':row['drained'],'hidden_pass':all(p['Samples']==0 and p['GpuStarts']==0 and p['TimerStopped'] and p['Drained'] and p['HiddenState'] for p in row['phases'])}
def main():
    a=argparse.ArgumentParser();a.add_argument('--handle-audit',action='store_true');a.add_argument('--audit-revision',default='5873b378cc75326fadbda24ff89e4cda94ffee3c');a.add_argument('--audit-working-tree',action='store_true');a.add_argument('--audit-regression',action='store_true');a.add_argument('--stability-cycles',type=int,choices=[100,120,300,1000],default=120);a.add_argument('--soak-seconds',type=int,default=0);a.add_argument('--ui-probe',action='store_true');a.add_argument('--stability-compare',action='store_true');a.add_argument('--audit-modes',choices=['on','off','both'],default='both');a.add_argument('--run-id',required=True);a.add_argument('--slot-approved',action='store_true');a.add_argument('--rounds',type=int,default=2);args=a.parse_args()
    if not args.slot_approved or not 1<=args.rounds<=5 or os.name!='nt' or not args.run_id.replace('-','').isalnum():a.error('Windows, exclusive slot, safe run ID, 1–5 rounds required')
    if args.soak_seconds and not 600<=args.soak_seconds<=1800:a.error('soak must be 600–1800 seconds')
    out=SHARED/'W02'/args.run_id;out.mkdir(parents=True,exist_ok=False)
    locks=[SHARED/'.measurement-lock',SHARED/'MEASUREMENT.lock'];held=[]
    try:
        locks[0].mkdir();held.append(locks[0]);(locks[0]/'owner.txt').write_text('W02\n',encoding='utf-8')
        with locks[1].open('x',encoding='utf-8') as f:f.write('W02\n')
        held.append(locks[1]); print('LOCK acquired',flush=True)
        if args.handle_audit:
            variants=[('before',False),('after',True)] if args.stability_compare else [('audit',args.audit_working_tree)]
            builds={label:prepare(out,args.audit_revision,label,audit=True,working=working) for label,working in variants}
            print('AUDIT BUILDS ready',flush=True);records=[]
            for label,working in variants:
                exe,env,fp=builds[label]
                env.update(W02_CYCLES=str(args.stability_cycles),W02_SOAK=str(args.soak_seconds),W02_UI='1' if args.ui_probe else '0')
                modes=['off','on'] if args.audit_modes=='both' else [args.audit_modes]
                if label=='after':modes=list(reversed(modes))
                for mode in modes:
                    path=out/((label+'-' if args.stability_compare else '')+mode+'.json');print('START audit',label,mode,flush=True)
                    try:
                        run([str(exe),'--w02-isolated-probe',str(path),mode,'dark'],cwd=exe.parent,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=max(300,args.stability_cycles+args.soak_seconds+120))
                        row=json.loads(path.read_text(encoding='utf-8'));record={'variant':label,'mode':mode,'status':'ok','cycles':row['cycles'],'starts':row['starts'],'measuredStarts':row.get('measuredStarts'),'cancelProbe':row.get('cancelProbe'),'ui':row.get('ui'),'drained':row['drained'],'hiddenFailures':row['hiddenFailures'],'cts':[row['ctsCreated'],row['ctsDisposed'],row['ctsBad']],'checkpoints':[{'stage':v['Stage'],'handles':v['Handles'],'privateMiB':v['Private']/1048576,'types':v['HandleTypes']} for v in row['snaps'] if 'drained' in v['Stage'] or v['Stage'] in ['cold','final-idle']]}
                    except Exception as e:record={'variant':label,'mode':mode,'status':'error','error':type(e).__name__}
                    records.append(record);print(json.dumps(record),flush=True)
                    (out/'summary.partial.json').write_text(json.dumps({'fingerprints':{k:v[2] for k,v in builds.items()},'records':records},indent=2),encoding='utf-8')
                assert sha(exe)==fp['exe'] and sha(exe.with_suffix('.dll'))==fp['dll']
            regression={}
            if args.audit_regression:
                print('START WPF functional regression (no forced GC)',flush=True)
                try:
                    prod,regenv,regfp=prepare(out,args.audit_revision,'no-gc-regression',working=True,no_gc_regression=True)
                    run([str(prod),'--self-test'],cwd=prod.parent,env=regenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
                    regression['wpf']={'status':'ok','fingerprint':regfp,'result':(prod.parent/'self-test-result.txt').read_text(encoding='utf-8'),'note':'All functional assertions unchanged; forced GC removed only from disposable Program.cs copy.'}
                except Exception as e:regression['wpf']={'status':'error','error':type(e).__name__}
                print('WPF regression',json.dumps(regression['wpf']),flush=True)
                print('START Python regression',flush=True)
                start=time.monotonic()
                try:
                    with (out/'python-regression.log').open('wb') as log:
                        run([sys.executable,'-m','unittest','discover','-s','tests','-q'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=300)
                    regression['python']={'status':'ok','seconds':time.monotonic()-start}
                except Exception as e:regression['python']={'status':'error','error':type(e).__name__,'seconds':time.monotonic()-start}
                print('Python regression',json.dumps(regression['python']),flush=True)
            with (out/'summary.json').open('x',encoding='utf-8') as f:json.dump({'fingerprints':{k:v[2] for k,v in builds.items()},'records':records,'regression':regression},f,indent=2)
            print('AUDIT DONE',flush=True);return
        builds={k:prepare(out,r,k) for k,r in [('base',BASE),('after',AFTER)]};print('BUILDS ready',flush=True)
        records=[];fingerprints={k:v[2] for k,v in builds.items()}
        for i in range(args.rounds):
            order=[('base','off'),('after','on'),('after','off'),('base','on')];order=order if i%2==0 else list(reversed(order));theme='dark' if i%2==0 else 'light'
            for label,mode in order:
                stem=f'{i+1}-{label}-{mode}';path=out/(stem+'.json');exe,env,_=builds[label];print('START',stem,theme,flush=True)
                try:
                    run([str(exe),'--w02-isolated-probe',str(path),mode,theme],cwd=exe.parent,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=100)
                    row=json.loads(path.read_text(encoding='utf-8'));record={'trial':stem,'theme':theme,'build':label,'mode':mode,'metrics':metrics(row),'status':'ok'}
                except Exception as e:record={'trial':stem,'status':'error','error':type(e).__name__}
                records.append(record);print(json.dumps(record),flush=True)
                (out/'summary.partial.json').write_text(json.dumps({'fingerprints':fingerprints,'records':records},indent=2),encoding='utf-8')
        assert all(sha(v[0])==v[2]['exe'] and sha(v[0].with_suffix('.dll'))==v[2]['dll'] for v in builds.values())
        with (out/'summary.json').open('x',encoding='utf-8') as f:json.dump({'fingerprints':fingerprints,'records':records},f,indent=2)
        print('DONE',flush=True)
    finally:
        for lock in reversed(held):
            if lock.is_dir():(lock/'owner.txt').unlink();lock.rmdir()
            else:lock.unlink()
if __name__=='__main__':main()
