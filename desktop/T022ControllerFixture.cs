using System;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace YongLink;
internal sealed partial class MainWindow
{
    // Called by LEAD from the existing self-test entry in Phase B.
    internal static void T022WiringSelfTest()
    {
        string root=Path.Combine(Path.GetTempPath(),"YongLink-t022-"+Guid.NewGuid().ToString("N"));
        try{
            var store=new T022AdapterDraft(root);
            if(store.Read().Version!=0||Directory.Exists(root))throw new Exception("T022 read created storage");
            string id=Guid.NewGuid().ToString("N");
            var project=JsonSerializer.SerializeToElement(new{id,name="T022 fixture private goal"});
            var first=store.Save(0,"request-1","digest-1",id,project);
            if(first.Version!=1||first.Projects.Count!=1)throw new Exception("T022 durable save");
            var restarted=new T022AdapterDraft(root);
            var duplicate=restarted.Save(0,"request-1","digest-1",id,project);
            if(duplicate.Version!=1||duplicate.Projects.Count!=1)throw new Exception("T022 duplicate");
            bool conflict=false;
            try{restarted.Save(1,"request-1","different",id,project);}catch(InvalidOperationException){conflict=true;}
            if(!conflict)throw new Exception("T022 request conflict accepted");
            bool stale=false;
            try{restarted.Save(0,"request-2","digest-2",id,project);}catch(InvalidOperationException){stale=true;}
            if(!stale||restarted.Read().Version!=1)throw new Exception("T022 stale write");
            if(Encoding.UTF8.GetString(File.ReadAllBytes(Path.Combine(root,"catalog.dpapi"))).Contains("T022 fixture private goal"))
                throw new Exception("T022 plaintext");
            var payload=JsonSerializer.SerializeToElement(new{name="Draft",goal="Fixture",workspace="",
                base_branch="",base_sha="",mode="review",roles=new{},budget=new{attempt_limit=6,token_target=100}});
            var draft=T022DraftProject(payload,id,1,JsonSerializer.SerializeToElement(Array.Empty<object>()));
            if(draft.GetProperty("state").GetString()!="draft"||draft.GetProperty("graph_id").ValueKind!=JsonValueKind.Null)
                throw new Exception("T022 draft claims execution");
            var textPayload=JsonSerializer.Deserialize<System.Collections.Generic.Dictionary<string,JsonElement>>(payload.GetRawText())!;
            textPayload["profile"]=JsonSerializer.SerializeToElement("text");
            var textDraft=T022DraftProject(JsonSerializer.SerializeToElement(textPayload),id,2,JsonSerializer.SerializeToElement(Array.Empty<object>()));
            if(textDraft.GetProperty("profile").GetString()!="text"||textDraft.GetProperty("workspace").GetString()!="")
                throw new Exception("alpha7 text profile draft");
            restarted.Save(1,"text-fixture","digest-text",id,textDraft);
            if(new T022AdapterDraft(root).Read().Projects[id].GetProperty("profile").GetString()!="text")
                throw new Exception("alpha7 encrypted text profile reopen");
            textPayload["base_branch"]=JsonSerializer.SerializeToElement("main");
            bool invalidText=false;
            try{T022DraftProject(JsonSerializer.SerializeToElement(textPayload),id,3,JsonSerializer.SerializeToElement(Array.Empty<object>()));}
            catch(InvalidDataException){invalidText=true;}
            if(!invalidText)throw new Exception("alpha7 text draft accepted git fields");
            var caps=T022Capabilities();
            foreach(var action in new[]{"plan.request","plan.approve_start","queue.retry","queue.stop","candidate.merge_approve"})
                if(caps[action])throw new Exception("T022 unsafe capability");
        }finally{if(Directory.Exists(root))Directory.Delete(root,true);}
    }
    // Invoked only by the isolated Phase B runner, with all local storage redirected.
    internal async Task T022WiringFacadeSelfTestAsync(string evidence)
    {
        if(!testing)throw new InvalidOperationException("Fixture only");
        int passed=0;
        void Check(bool v,string name){if(!v)throw new Exception("T022 fixture: "+name);passed++;File.AppendAllText(evidence,"PASS "+name+Environment.NewLine);}
        async Task<JsonElement> Call(string action,object req)=>await T022CallAsync(action,T022Json(req),CancellationToken.None);
        bool Ok(JsonElement r)=>T022Field(r,"ok").ValueKind==JsonValueKind.True;
        JsonElement Data(JsonElement r)=>T022Field(r,"data");
        var empty=await Call("project.list",new{});
        Check(Ok(empty)&&T022Array(Data(empty),"projects").Count()==0,"initial isolated project list");
        var payload=new{name="테스트",goal="T022 fixture private goal",workspace="",base_branch="",base_sha="",mode="dag",
            roles=new{},budget=new{attempt_limit=16,token_target=240000,planner_attempts=2,worker_attempts=8,validator_attempts=4,
            reserve_attempts=2,estimated_input_per_attempt=10000,estimated_output_per_attempt=5000,input_rate_usd=2,output_rate_usd=8}};
        var sim=await Call("budget.simulate",new{payload});
        var estimate=T022Field(Data(sim),"budget");
        Check(Ok(sim)&&T022Number(estimate,"planned_tokens")==210000&&T022Number(estimate,"reserve_tokens")==30000&&
            T022Field(estimate,"estimated_cost").GetDecimal()==0.96m&&T022Field(Data(sim),"eligible").ValueKind==JsonValueKind.False,"local estimate and fail-closed quota");
        var req=new{request_id="facade-1",expected_revision=0,payload};
        var saved=await Call("project.save_draft",req);
        var id=T022Text(T022Field(Data(saved),"project"),"id");
        Check(Ok(saved)&&id!=null&&T022Number(saved,"revision")==1,"facade draft save");
        var replay=await Call("project.save_draft",req);
        Check(Ok(replay)&&T022Number(replay,"revision")==1&&T022Text(T022Field(Data(replay),"project"),"id")==id,"facade replay");
        var stale=await Call("project.save_draft",new{request_id="facade-stale",expected_revision=0,payload});
        Check(!Ok(stale)&&T022Text(T022Field(stale,"error"),"code")=="stale","facade stale rejected");
        var restored=await Call("project.get",new{project_id=id});
        Check(Ok(restored)&&T022Number(T022Field(T022Field(Data(restored),"project"),"budget"),"worker_attempts")==8,"draft budget restore");
        var a=new CollaborationStore.Agent("codex","fixture-a","m","Fixture A");
        var b=new CollaborationStore.Agent("antigravity-cli","fixture-b","m","Fixture B");
        var old=CollaborationStore.Create("fixture legacy",a,b);
        collaborationStore.Save(old);
        var list=await Call("project.list",new{});
        Check(Ok(list)&&T022Array(Data(list),"projects").Count()==2,"legacy and draft coexist");
        string legacy="legacy:"+old.Id;
        var graph=await Call("graph.get",new{project_id=legacy});
        Check(Ok(graph)&&T022Array(Data(graph),"tasks").Count()==3,"actual persisted legacy graph projection");
        var selected=await Call("task.select",new{project_id=legacy,task_id=legacy+":0"});
        Check(Ok(selected),"legacy task selection read-only");
        var summary=await Call("work.summary",new{});
        Check(Ok(summary)&&T022Field(Data(summary),"recent_normal").ValueKind==JsonValueKind.Null,"unknown origin not empty success");
        linked.Add("codex"); // fixture account slot, no connection or provider call.
        var history=await Call("history.list",new{});
        Check(Ok(history)&&T022Array(Data(history),"items").Count()==1,"actual IPC scoped SQLite history");
        var jobs=await Call("queue.list",new{});
        var job=T022Array(Data(jobs),"items").Single();
        Check(Ok(jobs)&&T022Text(job,"job_id")==new string('a',32)&&T022Field(job,"project_id").ValueKind==JsonValueKind.Null,"actual IPC queue metadata, no fabricated link");
        var detail=await Call("queue.get",new{payload=new{job_id=new string('a',32)}});
        Check(Ok(detail)&&T022Text(T022Field(Data(detail),"item"),"job_id")==new string('a',32),"queue detail identity");
        var log=await Call("queue.log",new{payload=new{job_id=new string('a',32)}});
        Check(Ok(log)&&T022Array(Data(log),"events").Count()==1,"actual IPC bounded state events");
        foreach(var action in T022Blocked){
            var rejected=await Call(action,new{expected_revision=1,request_id="fixture",payload=new{approved=true}});
            Check(!Ok(rejected)&&T022Text(T022Field(rejected,"error"),"code")=="unsupported","blocked "+action);
        }
        var scheduler=await Call("scheduler.get",new{});
        Check(Ok(scheduler)&&T022Field(Data(scheduler),"configured").ValueKind==JsonValueKind.False&&
            T022Number(Data(scheduler),"runtime_max_parallel")==1,"scheduler unavailable not simulated");
        using(var c=new CancellationTokenSource()){
            c.Cancel();bool cancelled=false;
            try{await T022CallAsync("project.list",T022Json(new{}),c.Token);}catch(OperationCanceledException){cancelled=true;}
            Check(cancelled,"cancelled request");
        }
        // Real controller call boundary, isolated trusted injection fixture.
        // No fall back to the draft adapter after a failed runtime mutation.
        var draftBefore=t022Draft.Read().Version;
        int runtimeCalls=0;
        try{
            t023RuntimeFacade=(action,input,ct)=>{
                runtimeCalls++;
                return Task.FromException<JsonElement>(new IOException("fixture runtime unavailable"));
            };
            var failed=await Call("project.save_draft",new{request_id="runtime-failure",expected_revision=draftBefore,payload});
            Check(!Ok(failed)&&T022Text(T022Field(failed,"error"),"code")=="not_ready"&&
                T022Field(T022Field(failed,"capabilities"),"project.save_draft").ValueKind==JsonValueKind.False,
                "runtime exception fail closed");
            Check(runtimeCalls==1&&t022Draft.Read().Version==draftBefore,"no legacy fallback after runtime failure");
            t023RuntimeFacade=(action,input,ct)=>Task.FromResult(T022Json(new{ok=true,revision=7,data=new{},capabilities=new{}}));
            var routed=await Call("project.list",new{});
            Check(Ok(routed)&&T022Number(routed,"revision")==7,"injected runtime response routed");
        }finally{t023RuntimeFacade=null;}
        var panel=new StackPanel{Background=Brushes.White,Margin=new Thickness(16)};
        panel.Children.Add(new TextBlock{Text="T022 U05 · isolated WPF fixture",FontSize=24,Foreground=Brushes.Black});
        panel.Children.Add(new TextBlock{Text=$"PASS {passed} assertions · no live AI call\nDPAPI / legacy / SQLite IPC / unsupported gates",FontSize=16,Foreground=Brushes.Black,TextWrapping=TextWrapping.Wrap});
        panel.Measure(new Size(760,180));panel.Arrange(new Rect(0,0,760,180));panel.UpdateLayout();
        var bitmap=new RenderTargetBitmap(760,180,96,96,PixelFormats.Pbgra32);bitmap.Render(panel);
        var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));
        using(var stream=File.Create(Path.Combine(Path.GetDirectoryName(evidence)!,"wpf-fixture.png")))encoder.Save(stream);
        File.AppendAllText(evidence,$"PASS TOTAL {passed}"+Environment.NewLine);
    }
}
