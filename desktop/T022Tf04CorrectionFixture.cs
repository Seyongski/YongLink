using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    internal async Task T022Tf04CorrectionFixtureAsync(string evidence)
    {
        if(!testing||Environment.GetEnvironmentVariable("TF04_PEER_FIXTURE")!="1")
            throw new InvalidOperationException("isolated TF04 correction fixture only");
        string log=Path.Combine(Path.GetDirectoryName(evidence)!,"correction-wpf-assertions.txt");
        void Check(bool condition,string label){
            File.AppendAllText(log,(condition?"PASS ":"FAIL ")+label+Environment.NewLine);
            if(!condition)throw new InvalidOperationException(label);
        }
        string root=Path.Combine(Path.GetDirectoryName(evidence)!,"tf04-draft-compat-"+Guid.NewGuid().ToString("N"));
        string original=Path.Combine(root,"old"),backup=Path.Combine(root,"backup");
        Directory.CreateDirectory(original);Directory.CreateDirectory(backup);
        var draft=new T022AdapterDraft(original);
        string a=new string('1',32),b=new string('2',32);
        JsonElement Project(string id,string name,string goal,long rev)=>T022Json(new{id,name,goal,state="draft",revision=rev,graph_id=(string?)null});
        var p1=Project(a,"기존 프로젝트 A","한글 목표",1);
        var p2=Project(b,"기존 프로젝트 B","두 번째 목표",2);
        draft.Save(0,"legacy-receipt-a",new string('A',64),a,p1);
        draft.Save(1,"legacy-receipt-b",new string('B',64),b,p2);
        string path=Path.Combine(original,"catalog.dpapi");
        var before=File.ReadAllBytes(path);
        var sha=Convert.ToHexString(SHA256.HashData(before)).ToLowerInvariant();
        // Exercise actual production backup/fence and receipt validator on real C# DPAPI.
        var first=await draft.WithMigrationCopyAsync(backup,async copy=>{
            Check(copy.Version==2&&copy.ProjectIds.SequenceEqual(new[]{a,b})&&copy.ReceiptIds.Length==2,"actual legacy IDs/revision/receipts");
            Check(copy.Sha256==sha&&File.ReadAllBytes(copy.Path).SequenceEqual(before),"encrypted backup exact bytes");
            var overlay=Environment.GetEnvironmentVariable("TF04_PEER_OVERLAY")!;
            var start=new ProcessStartInfo(Environment.GetEnvironmentVariable("YONGLINK_PYTHON_EXE")!){
                WorkingDirectory=overlay,UseShellExecute=false,RedirectStandardOutput=true,RedirectStandardError=true,CreateNoWindow=true};
            start.ArgumentList.Add("-B");start.ArgumentList.Add(Path.Combine(overlay,"tests","test_tf04_correction.py"));
            start.ArgumentList.Add("--verify-csharp-copy");start.ArgumentList.Add(copy.Path);start.ArgumentList.Add(copy.Sha256);
            start.Environment["PYTHONPATH"]=overlay;
            using var child=Process.Start(start)??throw new IOException("DPAPI verifier child");
            var stdout=child.StandardOutput.ReadToEndAsync();var stderr=child.StandardError.ReadToEndAsync();
            try{await child.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(30));}
            catch(TimeoutException){child.Kill(entireProcessTree:true);await child.WaitForExitAsync();throw;}
            File.AppendAllText(log,await stdout+await stderr);
            Check(child.ExitCode==0,"Python reads actual C# encrypted catalog");
            var receipt=T022Json(new{protocol=1,revision=3,source_sha256=copy.Sha256,source_revision=copy.Version,
                catalog_committed=true,project_ids=copy.ProjectIds,receipt_ids=copy.ReceiptIds,read_actions=T023RequiredReads});
            ValidateT023Registration(receipt,copy);
            Check(true,"private registration manifest exact IDs and full read ports (contract fixture)");
            bool denied=false;
            try{ValidateT023Registration(T022Json(new{protocol=1,revision=3,source_sha256=copy.Sha256,source_revision=copy.Version,
                catalog_committed=true,project_ids=new[]{a},receipt_ids=copy.ReceiptIds,read_actions=T023RequiredReads}),copy);}
            catch(InvalidOperationException){denied=true;}
            Check(denied,"partial migration manifest rejected");
            return copy;
        });
        bool saveDenied=false;
        try{draft.Save(2,"new-after-cutover",new string('C',64),a,p1);}
        catch(InvalidOperationException){saveDenied=true;}
        Check(saveDenied&&draft.RuntimeCutoverPending&&File.ReadAllBytes(path).SequenceEqual(before),"retired legacy writer fenced");
        var reopened=new T022AdapterDraft(original);
        var again=await reopened.WithMigrationCopyAsync(backup,copy=>Task.FromResult(copy));
        Check(again.Sha256==first.Sha256&&again.ProjectIds.SequenceEqual(first.ProjectIds)&&reopened.Read().Version==2,"restart exact retained backup and IDs");
        bool failed=false;
        try{await reopened.WithMigrationCopyAsync<bool>(backup,_=>Task.FromException<bool>(new IOException("synthetic lost registration response")));}
        catch(IOException){failed=true;}
        Check(failed&&reopened.RuntimeCutoverPending&&File.ReadAllBytes(path).SequenceEqual(before),"failed handshake preserves source and write fence");
        await T022ProjectPage.VerifyCorrectionControlsAsync(this,log);
    }

    // Separate opt-in on the LEAD's corrected integrated source. Unlike the
    // previous 18 checks this uses the actual canonical TF01 RuntimeDomain.
    internal async Task T022Tf04CanonicalFixtureAsync(string evidence)
    {
        if(!testing||Environment.GetEnvironmentVariable("TF04_PEER_FIXTURE")!="1"||
            Environment.GetEnvironmentVariable("TF04_CANONICAL_FIXTURE")!="1")
            throw new InvalidOperationException("isolated canonical fixture only");
        var local=Environment.GetEnvironmentVariable("T022_FIXTURE_LOCALAPPDATA")!;
        if(!local.Contains("tf04-canonical",StringComparison.OrdinalIgnoreCase)||t022Draft.Read().Version!=0)
            throw new InvalidOperationException("fresh canonical fixture profile required");
        var root=Path.Combine(Path.GetDirectoryName(evidence)!,"tf04-canonical-store");
        var backup=Path.Combine(local,"retained-backup");
        Directory.CreateDirectory(root);Directory.CreateDirectory(backup);
        string a=new string('1',32),b=new string('2',32);
        var codex=T022Json(new{provider_id="codex",account_slot="fixture-slot",model_id="fixture-model",label="Codex / fixture-model",eligible=true});
        var validator=T022Json(new{provider_id="antigravity-cli",account_slot="fixture-slot",model_id="validator",label="Antigravity / validator",eligible=true});
        JsonElement Draft(string id,string title,long rev)=>T022Json(new{id,name=title,goal="기존 한글 작업",state="draft",revision=rev,graph_id=(string?)null,
            profile="text",mode="dag",workspace="",base_branch="",base_sha="",roles=new{planner=new[]{codex},worker=new[]{codex},validator=new[]{validator}},
            budget=new{attempt_limit=16,token_target=240000,planner_attempts=2,worker_attempts=8,validator_attempts=4,reserve_attempts=2,estimated_input_per_attempt=10000,estimated_output_per_attempt=5000}});
        t022Draft.Save(0,"legacy-receipt-a",new string('A',64),a,Draft(a,"기존 프로젝트 A",1));
        t022Draft.Save(1,"legacy-receipt-b",new string('B',64),b,Draft(b,"기존 프로젝트 B",2));
        int approvals=0,requests=0,cancels=0;
        bool lose=true;
        string mode="create";
        async Task<T023RuntimeSession> Connect(T022AdapterDraft.MigrationCopy source,CancellationToken ct)
        {
            var overlay=Environment.GetEnvironmentVariable("TF04_PEER_OVERLAY")!;
            var start=new ProcessStartInfo(Environment.GetEnvironmentVariable("YONGLINK_PYTHON_EXE")!){WorkingDirectory=overlay,
                UseShellExecute=false,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,CreateNoWindow=true};
            foreach(var arg in new[]{"-B",Path.Combine(overlay,"tests","test_tf04_peer_server.py"),root,"--canonical",source.OriginalPath,source.Path,source.Sha256,mode})
                start.ArgumentList.Add(arg);
            start.Environment["PYTHONPATH"]=overlay;
            var child=Process.Start(start)??throw new IOException("canonical fixture service");
            var errors=child.StandardError.ReadToEndAsync();
            async Task Close(CancellationToken token)
            {
                try{
                    child.StandardInput.Close();
                    try{await child.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(30),token);}
                    catch{if(!child.HasExited)child.Kill(entireProcessTree:true);await child.WaitForExitAsync();throw;}
                    if(child.ExitCode!=0)throw new IOException("canonical fixture service exit "+child.ExitCode);
                }finally{File.AppendAllText(evidence,await errors);child.Dispose();}
            }
            try{
                var line=await child.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(90),ct);
                using var manifest=JsonDocument.Parse(line??throw new IOException("canonical manifest unavailable"));
                async Task<JsonElement> Call(string action,JsonElement request,CancellationToken token)
                {
                    token.ThrowIfCancellationRequested();
                    if(action=="policy.approve")approvals++;
                    if(action=="plan.request")requests++;
                    if(action=="queue.cancel")cancels++;
                    await child.StandardInput.WriteLineAsync(JsonSerializer.Serialize(new{action,request}));
                    await child.StandardInput.FlushAsync();
                    var reply=await child.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(90),token);
                    using var response=JsonDocument.Parse(reply??throw new IOException("canonical response unavailable"));
                    var value=response.RootElement.Clone();
                    if(lose&&action=="policy.approve"&&T022ProjectPolicy.True(value,"ok")){lose=false;throw new IOException("fixture committed response loss");}
                    return value;
                }
                return new(Call,manifest.RootElement.GetProperty("registration").Clone(),Close);
            }catch{await Close(CancellationToken.None);throw;}
        }
        await RegisterT023RuntimeFacadeAsync(backup,Connect,CancellationToken.None);
        try{await T022ProjectPage.VerifyCanonicalControlsAsync(this,evidence,a,b,false);}
        finally{await CloseT023RuntimeFacadeAsync(CancellationToken.None);}
        mode="reopen";
        await RegisterT023RuntimeFacadeAsync(backup,Connect,CancellationToken.None);
        try{await T022ProjectPage.VerifyCanonicalControlsAsync(this,evidence,a,b,true);}
        finally{await CloseT023RuntimeFacadeAsync(CancellationToken.None);}
        if(approvals!=2||requests!=1||cancels!=1)throw new InvalidOperationException("unexpected duplicate canonical command");
        File.AppendAllText(evidence,"PASS canonical exact command counts and persistent restart"+Environment.NewLine);
    }

    private sealed partial class T022ProjectPage
    {
        internal static async Task VerifyCanonicalControlsAsync(MainWindow w,string log,string a,string b,bool restarted)
        {
            void Check(bool value,string label){
                File.AppendAllText(log,(value?"PASS ":"FAIL ")+label+Environment.NewLine);
                if(!value)throw new InvalidOperationException(label);
            }
            var page=new T022ProjectPage(w,w.T022CallAsync,(_,_)=>{},(_,_)=>throw new InvalidOperationException("generic consent must not be invoked"));
            page.Root.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));
            if(page.idle!=null)await page.idle.Task;
            try{
                await page.OpenAsync(a);
                Check(page.id==a&&page.name.Text=="기존 프로젝트 A"&&page.goal.Text=="기존 한글 작업","canonical encrypted first project restored");
                if(!restarted){
                    Check(page.policyReview.IsEnabled&&!page.request.IsEnabled,"actual canonical policy review reachable");
                    await page.ReviewPolicyAsync();
                    Check(page.policyApprove.IsEnabled,"actual canonical policy approval available");
                    await page.ApprovePolicyAsync();
                    Check(page.policyUncertain&&!page.request.IsEnabled,"actual committed response loss freezes UI");
                    await page.RefreshAsync();
                    Check(!page.policyUncertain,"actual canonical receipt read recovers without replay");
                    await page.SimulateAsync();
                    Check(page.policyRevoke.IsEnabled,"actual grant permits policy revoke");
                    await page.RevokePolicyAsync();
                    Check(!page.policyUncertain&&!page.request.IsEnabled,"actual policy revoked, no dispatch");
                }else{
                    await page.SimulateAsync();
                    Check(!page.request.IsEnabled&&!page.policyRevoke.IsEnabled,"restarted revoked policy not reactivated");
                }
                await page.OpenAsync(b);
                Check(page.id==b&&page.name.Text=="기존 프로젝트 B","canonical second project restored");
                if(!restarted){
                    await page.ReviewPolicyAsync();
                    Check(page.policyApprove.IsEnabled,"actual canonical second policy approval available");
                    await page.ApprovePolicyAsync();await page.SimulateAsync();
                    Check(page.request.IsEnabled,"actual synthetic-qualified Planner eligible");
                    await page.RequestAsync();
                    Check(page.planRequestId!=null&&page.planCancel.IsEnabled&&!page.request.IsEnabled,"actual registered Planner cancellable before enqueue");
                    await page.CancelPlanAsync();
                    Check(!page.planCancel.IsEnabled&&!page.request.IsEnabled&&page.planState.Text.Contains("cancelled"),"actual terminal cancelled receipt, no retry");
                }else Check(page.planState.Text.Contains("cancelled")&&!page.request.IsEnabled,"cancelled Planner restored after actual service restart");
            }finally{page.Root.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));}
        }

        internal static async Task VerifyCorrectionControlsAsync(MainWindow window,string log)
        {
            // Explicit presentation/DTO fixture, separate from actual peer Host test.
            void Check(bool condition,string label){
                File.AppendAllText(log,(condition?"PASS ":"FAIL ")+label+Environment.NewLine);
                if(!condition)throw new InvalidOperationException(label);
            }
            long rev=1;
            bool approved=false,revoked=false,lost=true,cancelled=false,pendingRestart=false;
            string? receiptId=null;int approvals=0,revokes=0,cancels=0,receiptReads=0;
            var codex=T022ProjectPolicy.Json(new{provider_id="codex",account_slot="slot",model_id="exact",label="Codex / exact",eligible=true,dispatch_eligible=false,reason_code="provider_not_qualified"});
            var agy=T022ProjectPolicy.Json(new{provider_id="antigravity-cli",account_slot="slot",model_id="validator",label="Antigravity / validator",eligible=true,dispatch_eligible=false});
            var roles=new{planner=new[]{codex},worker=new[]{codex},validator=new[]{agy}};
            var budget=new{attempt_limit=16,token_target=240000,planner_attempts=2,worker_attempts=8,validator_attempts=4,reserve_attempts=2,estimated_input_per_attempt=10000,estimated_output_per_attempt=5000};
            var caps=new[]{"project.list","project.get","project.select","agents.list","project.save_draft","budget.simulate","policy.prepare","policy.review","policy.approve","policy.revoke","command.get","plan.request","plan.get","queue.cancel","queue.list","graph.get"}.ToDictionary(k=>k,_=>true);
            JsonElement Project(string pid)=>T022ProjectPolicy.Json(new{id=pid,name=pid,goal="기존 한글 목표",profile="text",mode="dag",workspace="",base_branch="",base_sha="",roles,budget,
                state=pid=="policy-project"?"draft":cancelled?"cancelled":"queued",graph_id=(string?)null,prepared_plan_request_id=pid=="policy-project"?"prepared-policy":"plan-cancel",
                plan_request_id=pid=="policy-project"?null:"plan-cancel",
                unresolved_command=pid=="policy-project"&&pendingRestart?new{request_id=receiptId,action="policy.approve"}:null});
            JsonElement Response(object data)=>T022ProjectPolicy.Json(new{ok=true,revision=rev,data,capabilities=caps});
            Task<JsonElement> Facade(string action,JsonElement req,CancellationToken ct)
            {
                ct.ThrowIfCancellationRequested();var pid=T022ProjectPolicy.Text(req,"project_id");
                var payload=T022ProjectPolicy.Get(req,"payload");
                switch(action){
                    case "agents.list":return Task.FromResult(Response(new{agents=new[]{codex,agy},providers=new[]{codex,agy}}));
                    case "project.list":return Task.FromResult(Response(new{projects=new[]{Project("policy-project"),Project("cancel-project")}}));
                    case "project.select":case "project.get":return Task.FromResult(Response(new{project=Project(pid)}));
                    case "policy.review":return Task.FromResult(Response(new{policy_review_available=true,review_sha256=new string('a',64),ledger_revision=1,mode="manual_step_v1",
                        limits=new{requests=1,time_seconds=10},expires_at=DateTimeOffset.UtcNow.ToUnixTimeSeconds()+300,reason_codes=new[]{"provider_not_qualified"}}));
                    case "policy.approve":
                        approvals++;receiptId=T022ProjectPolicy.Text(req,"request_id");approved=true;rev++;
                        if(lost){lost=false;throw new IOException("synthetic committed response loss");}
                        return Task.FromResult(Response(new{project=Project(pid)}));
                    case "command.get":
                        receiptReads++;
                        Check(pid=="policy-project"&&T022ProjectPolicy.Text(payload,"request_id")==receiptId&&T022ProjectPolicy.Text(payload,"action")=="policy.approve","exact receipt read, no mutation");
                        return Task.FromResult(Response(new{project_id=pid,request_id=receiptId,action="policy.approve",state=pendingRestart?"pending":"committed"}));
                    case "budget.simulate":return Task.FromResult(Response(new{eligible=false,quota_state="unknown",reason_codes=new[]{"global_accounting_uncertain","provider_not_qualified"},
                        allowed_actions=approved&&!revoked?new[]{"policy.revoke"}:Array.Empty<string>()}));
                    case "policy.revoke":
                        Check(T022ProjectPolicy.Text(payload,"plan_request_id")=="prepared-policy","exact policy revoke identity");
                        revokes++;revoked=true;rev++;
                        return Task.FromResult(Response(new{project=Project(pid)}));
                    case "plan.get":return Task.FromResult(Response(new{project_id=pid,request_id="plan-cancel",state=cancelled?"cancelled":"queued",
                        attempt_id="attempt-cancel",queue_job_id="job-cancel",task_id="planner",requested_model="exact",actual_model=(string?)null,
                        usage=new{observed_tokens=(long?)null},retry_allowed=false,allowed_actions=cancelled?Array.Empty<string>():new[]{"queue.cancel"}}));
                    case "queue.cancel":
                        Check(pid=="cancel-project"&&T022ProjectPolicy.Text(req,"job_id")=="job-cancel"&&T022ProjectPolicy.Text(req,"attempt_id")=="attempt-cancel"&&T022ProjectPolicy.Text(req,"task_id")=="planner"&&T022ProjectPolicy.Text(payload,"plan_request_id")=="plan-cancel","exact queue cancel identity");
                        cancels++;cancelled=true;rev++;
                        return Task.FromResult(Response(new{project=Project(pid)}));
                    default:throw new InvalidOperationException(action);
                }
            }
            T022ProjectPage Page()=>new(window,Facade,(_,_)=>{},(_,_)=>true);
            async Task Load(T022ProjectPage page,string pid){page.Root.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));if(page.idle!=null)await page.idle.Task;await page.OpenAsync(pid);}
            void Unload(T022ProjectPage page)=>page.Root.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));
            var view=Page();
            await Load(view,"policy-project");
            try{
                Check(view.policyReview.IsEnabled&&!view.request.IsEnabled,"policy review reachable before provider qualification");
                await view.ReviewPolicyAsync();
                Check(view.policyApprove.IsEnabled&&!view.request.IsEnabled,"separate policy approval ready");
                await view.ApprovePolicyAsync();
                Check(view.policyUncertain&&!view.request.IsEnabled&&approvals==1,"lost approval response freezes mutation");
                await view.RefreshAsync();
                Check(!view.policyUncertain&&receiptReads==1&&approvals==1,"committed receipt restores without approval replay");
                await view.SimulateAsync();
                Check(view.policyRevoke.IsEnabled&&!view.request.IsEnabled&&view.official.Text.Contains("정산 미완료"),"actual reason DTO and revoke reachable");
                await view.RevokePolicyAsync();
                Check(revokes==1&&!view.request.IsEnabled&&view.preparedPlanId=="prepared-policy","revoke retains immutable prepared ID, no retry");
            }finally{Unload(view);}
            var cancel=Page();
            await Load(cancel,"cancel-project");
            try{
                Check(cancel.planCancel.IsEnabled&&!cancel.request.IsEnabled,"persisted queued request permits exact cancel");
                await cancel.CancelPlanAsync();
                Check(cancels==1&&!cancel.planCancel.IsEnabled&&!cancel.request.IsEnabled,"cancel result does not enable duplicate/retry");
                await cancel.RefreshAsync();
                Check(cancels==1&&cancel.planState.Text.Contains("cancelled"),"cancel refresh does not replay");
            }finally{Unload(cancel);}
            pendingRestart=true;rev++;
            var restarted=Page();
            await Load(restarted,"policy-project");
            try{
                Check(restarted.policyUncertain&&!restarted.policyApprove.IsEnabled&&!restarted.request.IsEnabled,"restart pending command freezes mutation");
                pendingRestart=false;rev++;
                await restarted.RefreshAsync();
                Check(!restarted.policyUncertain&&approvals==1,"restart exact committed receipt recovers without replay");
            }finally{Unload(restarted);}
        }
    }
}
