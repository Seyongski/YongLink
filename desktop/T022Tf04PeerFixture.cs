using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    // Only an explicitly isolated test app can call this. No production startup hook.
    internal async Task T022Tf04PeerFixtureAsync(string evidence)
    {
        if(!testing||Environment.GetEnvironmentVariable("TF04_PEER_FIXTURE")!="1")
            throw new InvalidOperationException("TF04 fixture only");
        await T022ProjectSelfTestAsync(); // preserve earlier fixture checks
        await T022Tf04CorrectionFixtureAsync(evidence); // additional DPAPI/receipt/control checks
        var python=Environment.GetEnvironmentVariable("YONGLINK_PYTHON_EXE")!;
        var overlay=Environment.GetEnvironmentVariable("TF04_PEER_OVERLAY")!;
        var store=Environment.GetEnvironmentVariable("TF04_PEER_STORE")!;
        var start=new ProcessStartInfo(python){WorkingDirectory=overlay,UseShellExecute=false,
            RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,CreateNoWindow=true};
        start.ArgumentList.Add("-B");start.ArgumentList.Add(Path.Combine(overlay,"tests","test_tf04_peer_server.py"));start.ArgumentList.Add(store);
        start.Environment["PYTHONPATH"]=overlay;
        using var child=Process.Start(start)??throw new InvalidOperationException("fixture child missing");
        var errors=child.StandardError.ReadToEndAsync();
        var calls=0;
        async Task<JsonElement> Client(string action,JsonElement request,CancellationToken ct){
            ct.ThrowIfCancellationRequested();
            if(action=="plan.request")calls++;
            await child.StandardInput.WriteLineAsync(JsonSerializer.Serialize(new{action,request}));
            await child.StandardInput.FlushAsync();
            var line=await child.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(90));
            if(line==null)throw new IOException("fixture server exited");
            using var doc=JsonDocument.Parse(line);return doc.RootElement.Clone();
        }
        try{
            RegisterT023RuntimeFacade(Client);
            await T022ProjectPage.VerifyPeerAsync(this,evidence);
            if(calls!=1)throw new InvalidOperationException("expected exactly one Planner button command");
            File.AppendAllText(evidence,"PASS exactly one Planner IPC command\n");
        }finally{
            child.StandardInput.Close();
            try{await child.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(20));}
            catch(TimeoutException){child.Kill(entireProcessTree:true);await child.WaitForExitAsync();throw;}
            finally{File.WriteAllText(Path.Combine(Path.GetDirectoryName(evidence)!,"peer-server-stderr.log"),await errors);}
        }
        if(child.ExitCode!=0)throw new InvalidOperationException("fixture peer exit "+child.ExitCode);
    }

    private sealed partial class T022ProjectPage
    {
        internal static async Task VerifyPeerAsync(MainWindow window,string evidence)
        {
            void Check(bool condition,string name){
                File.AppendAllText(evidence,(condition?"PASS ":"FAIL ")+name+Environment.NewLine);
                if(!condition)throw new InvalidOperationException(name);
            }
            string? route=null;
            var page=new T022ProjectPage(window,window.T022CallAsync,(r,p)=>route=r,(_,_)=>true);
            var root=page.Root;
            // STA WPF controls, same click handlers as the application.
            root.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));
            async Task Idle(){if(page.idle!=null)await page.idle.Task;}
            async Task Click(Button b){Check(b.IsEnabled,"enabled: "+b.Content);b.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));await Idle();}
            await Idle();
            try{
                await Click(page.newProject);
                page.name.Text="TF04 peer fixture";page.goal.Text="inventory";page.textOnly.IsChecked=true;
                void Choose(string role,string provider){
                    var picker=page.rolePickers[role];
                    picker.Provider.SelectedItem=picker.Provider.Items.Cast<ProviderChoice>().Single(x=>x.Provider==provider);
                    picker.Model.SelectedIndex=0;picker.Add.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                }
                Choose("planner","codex");Choose("worker","codex");Choose("validator","antigravity-cli");
                await Click(page.save);
                Check(!page.request.IsEnabled,"Planner disabled before policy");
                await Click(page.policyReview);
                Check(page.preparedPlanId=="fixture-plan-request"&&!page.request.IsEnabled,"durable prepared ID; no dispatch");
                await Click(page.policyApprove);
                Check(!page.request.IsEnabled,"policy approval is not Planner approval");
                await Click(page.simulate);
                Check(page.request.IsEnabled&&!T022ProjectPolicy.DispatchReady(page.Selected("validator")),"qualified Planner only, future role unqualified");
                await Click(page.request);
                Check(page.planRequestId=="fixture-plan-request"&&page.graphId!=null&&!page.planUncertain,"exact terminal request and graph");
                Check(page.planState.Text.Contains("fixture-model")&&page.planState.Text.Contains("관측 토큰: 미확인"),"actual model and unknown usage rendered");
                Check(!page.request.IsEnabled&&route=="project-graph","graph navigation; duplicate disabled");
                var graph=await window.T022CallAsync("graph.get",T022ProjectPolicy.Request(page.id,page.revision,null,false),CancellationToken.None);
                Check(T022ProjectPolicy.True(graph,"ok")&&T022ProjectPolicy.Text(T022ProjectPolicy.Get(graph,"data"),"graph_id")==page.graphId,"actual graph projection");
                Check(!T022ProjectPolicy.Cap(graph,"plan.approve_start"),"M2 still denied");
                await page.RefreshAsync();
                Check(!page.request.IsEnabled&&page.planRequestId=="fixture-plan-request","refresh does not replay Planner");
                // Reopen page against same persistent process; correlation comes from store.
                await page.BackAsync();await page.OpenAsync("fixture-project");
                Check(page.graphId!=null&&page.planRequestId=="fixture-plan-request"&&!page.request.IsEnabled,"reopen retains Planner ID");
            }finally{root.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));}
        }
    }
}
