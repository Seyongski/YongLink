using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Threading;

namespace YongLink;
internal sealed partial class MainWindow
{
    // Synthetic benchmark: no saved accounts, timers, tray, provider requests or user data.
    internal void RunPerformanceProbe(Application app,long entryStamp,string output){
        var process=Process.GetCurrentProcess();
        long ready=Stopwatch.GetTimestamp();
        double entryMs=Stopwatch.GetElapsedTime(entryStamp,ready).TotalMilliseconds;
        double processMs=Math.Max(0,(DateTime.UtcNow-process.StartTime.ToUniversalTime()).TotalMilliseconds);
        process.Refresh();
        long firstWorkingSet=process.WorkingSet64, firstPrivate=process.PrivateMemorySize64;
        var idleStart=Stopwatch.GetTimestamp();var cpuStart=process.TotalProcessorTime;
        var timer=new DispatcherTimer(DispatcherPriority.Background,Dispatcher){Interval=TimeSpan.FromSeconds(3)};
        timer.Tick+=(_,_)=>{
            timer.Stop();
            try{
                process.Refresh();
                double idleMs=Stopwatch.GetElapsedTime(idleStart).TotalMilliseconds;
                double idleCpu=100*(process.TotalProcessorTime-cpuStart).TotalMilliseconds/(idleMs*Environment.ProcessorCount);
                long idleWorkingSet=process.WorkingSet64,idlePrivate=process.PrivateMemorySize64;
                var cycle=new[]{"채팅","AI 연결","AI 모델","AI 협업","사용량","대시보드"};
                // Warm once, then measure identical layout cycles in each run.
                foreach(string name in cycle){Navigate(name);UpdateLayout();}
                var samples=new double[60];int k=0;
                for(int i=0;i<10;i++)foreach(string name in cycle){
                    long t=Stopwatch.GetTimestamp();Navigate(name);UpdateLayout();samples[k++]=Stopwatch.GetElapsedTime(t).TotalMilliseconds;
                }
                process.Refresh();
                Array.Sort(samples);
                var row=new{
                    schema=1,scenario="isolated_fixture",entry_to_first_render_ms=entryMs,process_to_first_render_ms=processMs,
                    first_working_set_bytes=firstWorkingSet,first_private_bytes=firstPrivate,
                    idle_window_ms=idleMs,idle_cpu_percent=idleCpu,idle_working_set_bytes=idleWorkingSet,idle_private_bytes=idlePrivate,
                    navigation_count=samples.Length,navigation_median_ms=(samples[29]+samples[30])/2,navigation_p95_ms=samples[56],
                    after_navigation_working_set_bytes=process.WorkingSet64,after_navigation_private_bytes=process.PrivateMemorySize64,
                    logical_processors=Environment.ProcessorCount,runtime=Environment.Version.ToString()
                };
                using var file=new FileStream(output,FileMode.CreateNew,FileAccess.Write,FileShare.None);
                JsonSerializer.Serialize(file,row,new JsonSerializerOptions{WriteIndented=true});
                Environment.ExitCode=0;
            }catch(Exception){Environment.ExitCode=1;}
            finally{process.Dispose();exiting=true;mini.Close();Close();app.Shutdown();}
        };
        timer.Start();
    }
}
