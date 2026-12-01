using System;
using System.Diagnostics;
using System.Windows.Threading;

namespace YongLink;
// Coalesce only the presentation snapshots. The execution adapter keeps every
// event and its final text, usage, cancellation and completion semantics.
internal sealed class StreamDisplayCoalescer:IDisposable{
    readonly Action<string> show;
    readonly DispatcherTimer timer;
    readonly Func<long> now;
    string? pending,lastShown;
    long last;
    bool shown,disposed;
    internal StreamDisplayCoalescer(Action<string> show,Func<long>? clock=null){
        this.show=show;now=clock??Stopwatch.GetTimestamp;
        timer=new DispatcherTimer(DispatcherPriority.Background){Interval=TimeSpan.FromMilliseconds(80)};
        timer.Tick+=(_,_)=>Flush();
    }
    internal void Push(string value){
        if(disposed)return;
        if(string.Equals(value,pending,StringComparison.Ordinal))return;
        // A newer snapshot may return to the already displayed text.
        if(shown&&string.Equals(value,lastShown,StringComparison.Ordinal)){
            pending=null;timer.Stop();return;
        }
        pending=value;
        if(!shown||Stopwatch.GetElapsedTime(last,now()).TotalMilliseconds>=80)Flush();
        else if(!timer.IsEnabled)timer.Start();
    }
    internal void Flush(){
        timer.Stop();
        if(pending==null)return;
        string value=pending;pending=null;last=now();shown=true;lastShown=value;show(value);
    }
    public void Dispose(){timer.Stop();pending=null;lastShown=null;disposed=true;}
    internal static void SelfTest(){
        long time=0;int calls=0;string last="";
        using var coalescer=new StreamDisplayCoalescer(x=>{calls++;last=x;},()=>time);
        coalescer.Push("first");
        for(int i=0;i<1000;i++)coalescer.Push("fixture-"+i);
        if(calls!=1||last!="first")throw new Exception("stream coalescing");
        coalescer.Flush();
        if(calls!=2||last!="fixture-999")throw new Exception("stream final snapshot");
        time+=Stopwatch.Frequency;
        coalescer.Push("after gap");
        if(calls!=3||last!="after gap")throw new Exception("stream after gap");
        for(int i=0;i<1000;i++)coalescer.Push("after gap");
        coalescer.Flush();if(calls!=3)throw new Exception("duplicate stream snapshot");
        coalescer.Push("temporary");coalescer.Push("after gap");coalescer.Flush();
        if(calls!=3||last!="after gap")throw new Exception("stream latest snapshot reversion");
        coalescer.Push("final");coalescer.Flush();if(calls!=4||last!="final")throw new Exception("stream final after duplicates");
    }
}
