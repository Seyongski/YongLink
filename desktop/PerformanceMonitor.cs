using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;
internal sealed class PerformanceMonitor
{
    [StructLayout(LayoutKind.Sequential)]
    struct MemoryState{
        public uint Length,Load;
        public ulong Total,Available,PageTotal,PageAvailable,VirtualTotal,VirtualAvailable,Extended;
    }
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool GlobalMemoryStatusEx(ref MemoryState state);
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool GetSystemTimes(out long idle,out long kernel,out long user);
    internal sealed record Gpu(string Name,double? Busy,double? UsedMiB,double? TotalMiB);
    internal sealed record Sample(DateTimeOffset At,double? HostCpu,ulong? UsedRam,ulong? TotalRam,double? AppCpu,long WorkingSet,long PrivateBytes,Gpu[]? Gpus,DateTimeOffset? GpuAt);
    long previousStamp,previousIdle,previousTotal;
    bool previousHostValid;
    TimeSpan previousApp;
    Gpu[]? cachedGpu;
    DateTimeOffset? gpuAt;
    long gpuStamp;
    bool gpuAttempted;
    readonly TimeProvider gpuClock;
    readonly Func<CancellationToken,Task<Gpu[]?>> queryGpu;
    internal PerformanceMonitor():this(TimeProvider.System,ReadGpuAsync){}
    internal PerformanceMonitor(TimeProvider clock,Func<CancellationToken,Task<Gpu[]?>> query){gpuClock=clock;queryGpu=query;}
    // A visibility session starts a fresh CPU interval, but GPU cache survives short tab switches.
    // The single collector calls this only after the previous read has drained.
    internal void ResetCpuBaseline(){previousStamp=0;previousHostValid=false;}

    internal static double? PercentDelta(long used,long total)=>total>0&&used>=0&&used<=total?100.0*used/total:null;
    internal Sample Read(CancellationToken ct,bool gpu=true)=>ReadAsync(ct,gpu).GetAwaiter().GetResult();
    internal async Task<Sample> ReadAsync(CancellationToken ct,bool gpu=true){
        ct.ThrowIfCancellationRequested();
        var stamp=Stopwatch.GetTimestamp();
        bool hostValid=GetSystemTimes(out long idle,out long kernel,out long user);
        long total=kernel+user;
        using var p=Process.GetCurrentProcess();p.Refresh();
        var cpu=p.TotalProcessorTime;
        double? hostCpu=previousHostValid&&hostValid?PercentDelta(total-previousTotal-(idle-previousIdle),total-previousTotal):null;
        double? appCpu=previousStamp==0?null:100*(cpu-previousApp).TotalMilliseconds/(Math.Max(1,Stopwatch.GetElapsedTime(previousStamp,stamp).TotalMilliseconds)*Environment.ProcessorCount);
        if(appCpu is <0 or >100)appCpu=null;
        previousHostValid=hostValid;previousTotal=total;previousIdle=idle;previousStamp=stamp;previousApp=cpu;
        var m=new MemoryState{Length=(uint)Marshal.SizeOf<MemoryState>()};
        bool hasRam=GlobalMemoryStatusEx(ref m)&&m.Available<=m.Total&&m.Total>0;
        // Record CPU/RAM together, before the potentially slow device query.
        long workingSet=p.WorkingSet64,privateBytes=p.PrivateMemorySize64;
        var sampledAt=DateTimeOffset.UtcNow;
        if(gpu&&(!gpuAttempted||gpuClock.GetElapsedTime(gpuStamp)>=TimeSpan.FromSeconds(10))){
            // Invalidate the expired observation before attempting the query. A cancelled
            // attempt is throttled too, but must never publish a fresh-looking old sample.
            gpuAttempted=true;gpuStamp=gpuClock.GetTimestamp();cachedGpu=null;gpuAt=null;
            var rows=await queryGpu(ct).ConfigureAwait(false);
            ct.ThrowIfCancellationRequested();
            cachedGpu=rows;gpuAt=gpuClock.GetUtcNow();gpuStamp=gpuClock.GetTimestamp();
        }
        ct.ThrowIfCancellationRequested();
        return new(sampledAt,hostCpu,hasRam?m.Total-m.Available:null,hasRam?m.Total:null,appCpu,workingSet,privateBytes,gpu?cachedGpu:null,gpu?gpuAt:null);
    }
    internal static Gpu[] ParseGpu(string raw){
        static double? N(string s)=>double.TryParse(s.Trim(),NumberStyles.Float,CultureInfo.InvariantCulture,out double n)&&double.IsFinite(n)&&n>=0?n:null;
        var result=new List<Gpu>();
        foreach(string line in raw.Split('\n',StringSplitOptions.RemoveEmptyEntries).Take(16)){
            var a=line.Split(',');if(a.Length!=4||a[0].Trim().Length is 0 or >150)continue;
            double? total=N(a[1]),used=N(a[2]),busy=N(a[3]);
            if(total<=0)total=null;if(busy>100)busy=null;if(used>total)used=null;
            result.Add(new(a[0].Trim(),busy,used,total));
        }
        return result.ToArray();
    }
    static async Task<Gpu[]?> ReadGpuAsync(CancellationToken ct){
        // Do not execute a PATH-resolved binary from an arbitrary working folder.
        string[] candidates={Path.Combine(Environment.SystemDirectory,"nvidia-smi.exe"),Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"NVIDIA Corporation","NVSMI","nvidia-smi.exe")};
        string? exe=candidates.FirstOrDefault(File.Exists);if(exe==null)return null;
        ct.ThrowIfCancellationRequested();
        try{
            var psi=new ProcessStartInfo(exe){UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true,WorkingDirectory=Environment.SystemDirectory};
            psi.ArgumentList.Add("--query-gpu=name,memory.total,memory.used,utilization.gpu");psi.ArgumentList.Add("--format=csv,noheader,nounits");
            using var p=Process.Start(psi);if(p==null)return null;
            using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct);limit.CancelAfter(TimeSpan.FromSeconds(3));
            // Accessing the redirected readers transfers their lifetime to us. Process.Dispose
            // alone does not close these streams once they have been accessed.
            using var stdout=p.StandardOutput;
            using var stderr=p.StandardError;
            Task<string>? output=null,err=null;
            try{
                // Cancellation immediately after Start must still enter child cleanup.
                ct.ThrowIfCancellationRequested();
                output=stdout.ReadToEndAsync(limit.Token);err=stderr.ReadToEndAsync(limit.Token);
                await p.WaitForExitAsync(limit.Token).ConfigureAwait(false);
                await Task.WhenAll(output,err).ConfigureAwait(false);
                string raw=await output.ConfigureAwait(false);
                if(p.ExitCode!=0||raw.Length>8192)return null;
                var rows=ParseGpu(raw);return rows.Length==0?null:rows;
            }catch{
                limit.Cancel();
                try{if(!p.HasExited){p.Kill(true);using var cleanup=new CancellationTokenSource(TimeSpan.FromSeconds(1));await p.WaitForExitAsync(cleanup.Token).ConfigureAwait(false);}}catch{}
                // A read may have failed synchronously before the other was started.
                if(output!=null)try{await output.ConfigureAwait(false);}catch{}
                if(err!=null)try{await err.ConfigureAwait(false);}catch{}
                ct.ThrowIfCancellationRequested();return null;
            }
        }catch(OperationCanceledException) when(ct.IsCancellationRequested){throw;}catch{return null;}
    }
}
