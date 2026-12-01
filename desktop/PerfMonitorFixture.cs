using System;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;

// Deterministic cache and cancellation checks; no GPU executable or real AI is launched.
internal static class PerfMonitorFixture
{
    sealed class Clock : TimeProvider
    {
        long ticks;
        public override long TimestampFrequency => TimeSpan.TicksPerSecond;
        public override long GetTimestamp() => ticks;
        public override DateTimeOffset GetUtcNow() => DateTimeOffset.UnixEpoch.AddTicks(ticks);
        public void Advance(int seconds) => ticks += TimeSpan.FromSeconds(seconds).Ticks;
    }
    static void Check(bool ok,string label){if(!ok)throw new Exception("W02 monitor fixture: "+label);}
    internal static void Run(){
        var clock=new Clock();int calls=0;
        var gpu=new[]{new PerformanceMonitor.Gpu("Fixture",25,4000,16000)};
        var sampler=new PerformanceMonitor(clock,_=>{calls++;return Task.FromResult<PerformanceMonitor.Gpu[]?>(gpu);});
        var first=sampler.Read(CancellationToken.None);
        Check(calls==1&&first.Gpus==gpu&&first.GpuAt==clock.GetUtcNow(),"first GPU observation");
        for(int i=0;i<20;i++){
            sampler.ResetCpuBaseline();var sample=sampler.Read(CancellationToken.None);
            Check(sample.AppCpu==null&&sample.HostCpu==null&&sample.Gpus==gpu&&sample.GpuAt==first.GpuAt,"session reset/cache");
        }
        Check(calls==1,"20 rapid reentries share GPU query");
        clock.Advance(9);sampler.Read(CancellationToken.None);Check(calls==1,"9 second cache");
        var off=sampler.Read(CancellationToken.None,false);Check(off.Gpus==null&&off.GpuAt==null&&calls==1,"GPU disabled");
        clock.Advance(1);var refreshed=sampler.Read(CancellationToken.None);Check(calls==2&&refreshed.GpuAt!=first.GpuAt,"10 second refresh");
        using var cancel=new CancellationTokenSource();int attempts=0;
        var cancelling=new PerformanceMonitor(clock,ct=>{attempts++;if(attempts==1){cancel.Cancel();ct.ThrowIfCancellationRequested();}return Task.FromResult<PerformanceMonitor.Gpu[]?>(null);});
        try{cancelling.Read(cancel.Token);throw new Exception("W02 cancellation published a sample");}catch(OperationCanceledException){}
        var retry=cancelling.Read(CancellationToken.None);Check(attempts==1&&retry.Gpus==null&&retry.GpuAt==null,"cancelled query not published or repeated");
        clock.Advance(10);retry=cancelling.Read(CancellationToken.None);Check(attempts==2&&retry.Gpus==null&&retry.GpuAt.HasValue,"retry after cache window");
        cancelling.Read(CancellationToken.None);Check(attempts==2,"failure throttled");

        // Pre-cancelled request must not consume the query window. An in-flight
        // cancellation must not resurrect an expired observation or publish its result.
        var clock2=new Clock();int requests=0;
        var pending=new TaskCompletionSource<PerformanceMonitor.Gpu[]?>(TaskCreationOptions.RunContinuationsAsynchronously);
        var asyncSampler=new PerformanceMonitor(clock2,ct=>{
            requests++;
            return requests==2?pending.Task.WaitAsync(ct):Task.FromResult<PerformanceMonitor.Gpu[]?>(gpu);
        });
        using(var preCancelled=new CancellationTokenSource()){
            preCancelled.Cancel();
            try{asyncSampler.Read(preCancelled.Token);throw new Exception("W02 precancel published");}catch(OperationCanceledException){}
            Check(requests==0,"pre-cancel does not launch or throttle");
        }
        var old=asyncSampler.Read(CancellationToken.None);clock2.Advance(9);
        asyncSampler.ResetCpuBaseline();var resumed=asyncSampler.Read(CancellationToken.None);
        Check(requests==1&&resumed.GpuAt==old.GpuAt&&ReferenceEquals(resumed.Gpus,old.Gpus),"visible reentry preserves valid observation timestamp");
        clock2.Advance(1);
        using(var during=new CancellationTokenSource()){
            var read=asyncSampler.ReadAsync(during.Token);Check(requests==2&&!read.IsCompleted,"in-flight GPU request");
            during.Cancel();
            try{read.GetAwaiter().GetResult();throw new Exception("W02 late cancelled publication");}catch(OperationCanceledException){}
            pending.TrySetResult(gpu);
        }
        asyncSampler.ResetCpuBaseline();var missing=asyncSampler.Read(CancellationToken.None);
        Check(requests==2&&missing.Gpus==null&&missing.GpuAt==null&&missing.AppCpu==null&&missing.HostCpu==null,"cancelled expired observation cannot reappear on resume");
        clock2.Advance(9);Check(asyncSampler.Read(CancellationToken.None).Gpus==null&&requests==2,"cancel retry throttled until ten seconds");
        clock2.Advance(1);var fresh=asyncSampler.Read(CancellationToken.None);
        Check(requests==3&&fresh.Gpus==gpu&&fresh.GpuAt==clock2.GetUtcNow()&&fresh.GpuAt!=old.GpuAt,"fresh observation on retry");

    }
}
