using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace YongLink;
internal sealed partial class MainWindow
{
    private async Task T022ProjectSelfTestAsync(){
        if(!testing)throw new InvalidOperationException("Fixture only");
        T022ProjectPolicy.SelfTest();
        await T022ProjectPage.VerifyAsync(this);
    }
    private sealed partial class T022ProjectPage
    {
        internal static async Task VerifyAsync(MainWindow window){
            int passed=0;
            string? evidence=Environment.GetEnvironmentVariable("T022_U01_EVIDENCE");
            void Log(string s){if(!string.IsNullOrEmpty(evidence))File.AppendAllText(Path.Combine(evidence,"wpf-assertions.txt"),s+Environment.NewLine);}
            void Check(bool b,string label){if(!b){Log("FAIL "+label);throw new InvalidOperationException("U01: "+label);}passed++;Log("PASS "+label);}
            var calls=new List<(string Action,JsonElement Request)>();
            var routes=new List<(string Route,string? Id)>();
            var a=T022ProjectPolicy.Json(new{provider_id="p",account_slot="slot",model_id=(string?)null,label="Fixture A (default)",eligible=true,dispatch_eligible=false});
            var b=T022ProjectPolicy.Json(new{provider_id="chatgpt",account_slot="slot",model_id="gpt-6.1-sol",label="ChatGPT / GPT-6.1-Sol",eligible=true,dispatch_eligible=true});
            var unsupported=T022ProjectPolicy.Json(new{provider_id="r",account_slot="slot",model_id="x",label="Unsupported",eligible=false,dispatch_eligible=false});
            JsonElement[] available=Array.Empty<JsonElement>();
            JsonElement project=default;long rev=0;string quota="unknown";bool planSupport=false,lostSave=false,lostPlan=false,allowConfirm=true;string? lastSaveRequest=null;int writes=0;
            var legacy=T022ProjectPolicy.Json(new{id="legacy:fixture",name="기존 협업",goal="기존 한글 목표",mode="review",state="legacy_read_only",read_only=true,budget=new{attempt_limit=6},roles=new{},graph_id=(string?)null});
            bool includeLegacy=false;
            JsonElement Snapshot(JsonElement payload,string state="draft",string? graphId=null){var map=JsonSerializer.Deserialize<Dictionary<string,JsonElement>>(payload.GetRawText())!;map["id"]=T022ProjectPolicy.Json("fixture-project");map["state"]=T022ProjectPolicy.Json(state);map["graph_id"]=T022ProjectPolicy.Json(graphId);return T022ProjectPolicy.Json(map);}
            Task<JsonElement> Facade(string action,JsonElement req,CancellationToken ct){
                ct.ThrowIfCancellationRequested();calls.Add((action,req.Clone()));
                var caps=new Dictionary<string,bool>{{"project.save_draft",true},{"project.select",true},{"budget.simulate",true},{"plan.request",planSupport},{"plan.get",planSupport},{"graph.get",true},{"candidate.list",false}};
                JsonElement Response(object data)=>T022ProjectPolicy.Json(new{ok=true,revision=rev,data,capabilities=caps});
                JsonElement Error(string code)=>T022ProjectPolicy.Json(new{ok=false,revision=rev,error=new{code},capabilities=caps});
                var p=T022ProjectPolicy.Get(req,"payload");
                switch(action){
                    case "agents.list":return Task.FromResult(Response(new{agents=available,providers=available.Select(x=>(object)new{provider_id=T022ProjectPolicy.Text(x,"provider_id"),account_slot=T022ProjectPolicy.Text(x,"account_slot")}).Concat(available.Length>1?new object[]{new{provider_id="no-model",account_slot="slot"}}:Array.Empty<object>()).ToArray()}));
                    case "project.list":var items=new List<JsonElement>();if(project.ValueKind==JsonValueKind.Object)items.Add(project);if(includeLegacy)items.Add(legacy);return Task.FromResult(Response(new{projects=items}));
                    case "project.get":case "project.select":return Task.FromResult(Response(new{project=T022ProjectPolicy.Text(req,"project_id")=="legacy:fixture"?legacy:project}));
                    case "project.save_draft":
                        var rid=T022ProjectPolicy.Text(req,"request_id");
                        if(rid==lastSaveRequest)return Task.FromResult(Response(new{project,replayed=true}));
                        if(T022ProjectPolicy.Number(req,"expected_revision")!=rev)return Task.FromResult(Error("stale"));
                        project=Snapshot(p);lastSaveRequest=rid;rev++;writes++;
                        if(lostSave){lostSave=false;throw new IOException("synthetic response loss");}
                        return Task.FromResult(Response(new{project}));
                    case "budget.simulate":return Task.FromResult(Response(new{quota_state=quota,eligible=quota=="fresh",workspace_verified=quota=="fresh",mode_supported=quota=="fresh",quota_summary="fixture only"}));
                    case "plan.get":
                        return Task.FromResult(Response(new{project_id="fixture-project",request_id=T022ProjectPolicy.Text(p,"plan_request_id"),state=T022ProjectPolicy.Text(project,"state")=="planned"?"completed":"unknown",graph_id=T022ProjectPolicy.Text(project,"graph_id"),plan_sha=new string('a',64),usage=new{observed_tokens=(long?)null}}));
                    case "plan.request":
                        if(!planSupport)return Task.FromResult(Error("unsupported"));
                        if(lostPlan){lostPlan=false;throw new IOException("synthetic plan response loss");}
                        project=Snapshot(project,"planned","fixture-graph");rev++;return Task.FromResult(Response(new{project}));
                    default:throw new InvalidOperationException("Unexpected action "+action);
                }
            }
            var page=new T022ProjectPage(window,Facade,(r,i)=>routes.Add((r,i)),(_,_)=>allowConfirm);
            var root=page.Root;var savedTheme=window.themeMode;
            Check(calls.Count==0,"construction no IO");
            root.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));
            await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
            Check(calls.Select(c=>c.Action).SequenceEqual(new[]{"agents.list","project.list"}),"read-only entry");
            Check(page.rows.Children.Count==1&&page.agents.Length==0,"empty list/zero models");
            void Capture(string file,int width,int height){
                root.Measure(new Size(width,height));root.Arrange(new Rect(0,0,width,height));root.UpdateLayout();
                Check(!double.IsNaN(root.DesiredSize.Width)&&!double.IsInfinity(root.DesiredSize.Width),"layout "+file);
                if(string.IsNullOrEmpty(evidence))return;
                var bitmap=new RenderTargetBitmap(width,height,96,96,PixelFormats.Pbgra32);bitmap.Render(root);
                var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var stream=File.Create(Path.Combine(evidence,file+".png"));encoder.Save(stream);
            }
            try{
                window.ApplyTheme("dark",false);Capture("projects-empty-dark",600,460);
                await page.NewAsync();Check(!page.save.IsEnabled&&!page.request.IsEnabled,"empty models block mutations");
                available=new[]{a};await page.RefreshAsync();Check(page.rolePickers.Count==3&&page.rolePickers.Values.All(x=>x.Provider.Items.Count==1&&x.Model.Items.Count==0),"one provider per role; models hidden until selection");
                page.name.Text="한글 프로젝트";page.goal.Text="한글 입력 및 초안 유지";page.path.Text=Path.GetTempPath();page.branch.Text="feature/u01";page.sha.Text=new string('a',40);
                void Choose(string role,JsonElement agent){
                    var picker=page.rolePickers[role];
                    picker.Provider.SelectedItem=picker.Provider.Items.Cast<ProviderChoice>().Single(x=>x.Provider==T022ProjectPolicy.Text(agent,"provider_id")&&x.Account==T022ProjectPolicy.Text(agent,"account_slot"));
                    picker.Model.SelectedItem=picker.Model.Items.Cast<ModelChoice>().Single(x=>T022ProjectPolicy.Key(x.Agent)==T022ProjectPolicy.Key(agent));
                    Check(picker.Add.IsEnabled,"selectable "+role);
                    picker.Add.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                }
                foreach(var role in page.rolePickers.Keys)Choose(role,a);
                Check(page.RoleValid()&&page.save.IsEnabled&&!page.request.IsEnabled,"single default model draft allowed not dispatch");
                Check(page.textOnly.IsEnabled&&!page.Cap("plan.get"),"alpha7 text mode selectable with host absent");
                page.textOnly.IsChecked=true;
                Check(page.path.Text==""&&page.branch.Text==""&&page.sha.Text==""&&page.path.IsReadOnly&&page.save.IsEnabled&&!page.request.IsEnabled,"alpha7 text draft no Git required; execution remains blocked");
                var textPayload=T022ProjectPolicy.Json(page.Payload());
                Check(T022ProjectPolicy.Text(textPayload,"profile")=="text"&&T022ProjectPolicy.Get(textPayload,"workspace").ValueKind==JsonValueKind.Null,"alpha7 text payload");
                page.textOnly.IsChecked=false;
                Check(!page.path.IsReadOnly&&page.browseWorkspace.IsEnabled&&!page.save.IsEnabled,"alpha7 code mode requires Git fields");
                page.path.Text=Path.GetTempPath();page.branch.Text="feature/u01";page.sha.Text=new string('a',40);
                var gitFixture=Environment.GetEnvironmentVariable("YONGLINK_ALPHA7_GIT_FIXTURE");
                if(!string.IsNullOrEmpty(gitFixture)){
                    var gitInfo=await T022GitWorkspace.ReadAsync(gitFixture,CancellationToken.None);
                    Check(gitInfo!=null&&gitInfo.Branch=="alpha7-fixture"&&T022ProjectPolicy.ValidSha(gitInfo.Sha),"alpha7 actual read-only Git metadata");
                    page.path.Text=gitFixture;await page.ReadGitAsync();
                    Check(page.branch.Text==gitInfo!.Branch&&page.sha.Text==gitInfo.Sha,"alpha7 Git auto-fill");
                    page.path.Text=Path.GetTempPath();page.branch.Text="feature/u01";page.sha.Text=new string('a',40);
                }
                available=new[]{a,b,unsupported};await page.RefreshAsync();
                Choose("worker",b);
                var sample=page.rolePickers["worker"];
                void VerifyLabel(ComboBox combo,string expected){
                    combo.ApplyTemplate();combo.Measure(new Size(460,40));combo.Arrange(new Rect(0,0,460,40));combo.UpdateLayout();
                    Check(combo.SelectedItem?.ToString()==expected,"safe display fallback "+expected);
                    Check(VisualDescendants<TextBlock>(combo).Any(t=>t.Text==expected),"rendered collapsed label "+expected);
                    Check(!VisualDescendants<TextBlock>(combo).Any(t=>t.Text.Contains("ProviderChoice {")||t.Text.Contains("ModelChoice {")||t.Text.Contains("account_slot")),"no internal fields "+expected);
                }
                VerifyLabel(sample.Provider,"ChatGPT");VerifyLabel(sample.Model,"GPT-6.1-Sol");
                window.ApplyTheme("light",false);
                VerifyLabel(sample.Provider,"ChatGPT");VerifyLabel(sample.Model,"GPT-6.1-Sol");
                window.ApplyTheme("dark",false);

                var workerPicker=page.rolePickers["worker"];
                Check(workerPicker.Model.Items.Count==1&&!workerPicker.Add.IsEnabled,"provider isolation and duplicate disabled");
                workerPicker.Provider.SelectedItem=workerPicker.Provider.Items.Cast<ProviderChoice>().Single(x=>x.Provider=="r");
                workerPicker.Model.SelectedIndex=0;
                Check(page.Selected("worker").Length==2&&!workerPicker.Add.IsEnabled,"multiple workers and unsupported disabled");
                workerPicker.Provider.SelectedItem=workerPicker.Provider.Items.Cast<ProviderChoice>().Single(x=>x.Provider=="no-model");
                Check(workerPicker.Model.Items.Count==0&&!workerPicker.Add.IsEnabled,"connected provider without eligible models");
                Check((string)page.rolePickers["planner"].Add.Content=="Planner 선택"&&(string)page.rolePickers["worker"].Add.Content=="Worker 선택"&&(string)page.rolePickers["validator"].Add.Content=="Validator 선택","alpha7 role labels");
                var plannerChange=page.rolePickers["planner"].Assigned.Children.OfType<Button>().Single();
                Check((string)plannerChange.Content=="선택 변경","alpha7 assigned label");
                plannerChange.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                Check(page.Selected("planner").Length==1&&page.changingRole.ContainsKey("planner"),"alpha7 change retains old selection until replacement");
                Choose("planner",b);Check(page.Selected("planner").Length==1&&T022ProjectPolicy.Key(page.Selected("planner")[0])==T022ProjectPolicy.Key(b),"planner replacement");
                Choose("planner",a);
                for(int i=0;i<3;i++){page.mode.SelectedIndex=i;Check(page.Mode()==new[]{"review","dag","dynamic"}[i],"mode "+i);}
                page.path.Text="relative";Check(!page.save.IsEnabled,"relative path blocked");page.path.Text=Path.GetTempPath();
                page.branch.Text="../main";Check(!page.save.IsEnabled,"invalid branch blocked");page.branch.Text="feature/u01";
                page.sha.Text="abcd";Check(!page.save.IsEnabled,"invalid SHA blocked");page.sha.Text=new string('a',40);
                page.tokens.Text="239999";Check(!page.save.IsEnabled,"insufficient token budget");page.tokens.Text="240000";
                page.attempts.Text="15";Check(!page.save.IsEnabled,"insufficient attempt budget");page.attempts.Text="16";
                page.inputRate.Text="2";page.outputRate.Text="8";Check(page.Estimate() is {Cost:0.96m,PlannedTokens:210000,ReserveTokens:30000},"cost and reserve exact");
                allowConfirm=false;await page.BackAsync();allowConfirm=true;Check(page.goal.Text=="한글 입력 및 초안 유지"&&page.form.Visibility==Visibility.Visible,"discard denied preserves Korean draft");
                lostSave=true;await page.SaveAsync();Check(page.blockedUnknown&&page.save.IsEnabled&&!page.request.IsEnabled&&writes==1,"lost save response frozen");
                await page.SaveAsync();Check(writes==1&&page.id=="fixture-project"&&!page.dirty&&page.goal.Text=="한글 입력 및 초안 유지","same request replay, no duplicate save");
                Check(calls.Where(c=>c.Action=="project.save_draft").Select(c=>c.Request.GetRawText()).Distinct().Count()==1,"exact envelope replay");
                await page.BackAsync();Check(page.rows.Children.Count==1,"saved project list");
                await page.OpenAsync("fixture-project");Check(page.Selected("worker").Length==2&&page.mode.SelectedIndex==2&&page.tokens.Text=="240000"&&page.goal.Text=="한글 입력 및 초안 유지","saved draft restored");
                page.name.Text="stale draft";rev++;await page.RefreshAsync();Check(!page.save.IsEnabled&&page.name.Text=="stale draft","stale dirty draft preserved and blocked");
                await page.BackAsync();await page.OpenAsync("fixture-project");Check(page.name.Text=="한글 프로젝트","explicit reopen resolves stale");
                foreach(var q in new[]{"unknown","stale","percent_only","insufficient"}){quota=q;await page.SimulateAsync();Check(!page.request.IsEnabled,"quota block "+q);}
                quota="fresh";await page.SimulateAsync();Check(!page.request.IsEnabled,"unsupported plan blocked even fresh fixture quota");
                planSupport=true;await page.RefreshAsync();await page.SimulateAsync();Check(!page.request.IsEnabled,"default model not dispatch eligible");
                Choose("planner",b);Choose("validator",b);page.desired["worker"].Remove(T022ProjectPolicy.Key(a));page.desired["validator"].Remove(T022ProjectPolicy.Key(a));page.RenderAssigned("worker");page.RenderAssigned("validator");page.Changed();
                await page.SaveAsync();await page.SimulateAsync();Check(page.request.IsEnabled,"synthetic supported fresh gate");
                allowConfirm=false;await page.RequestAsync();allowConfirm=true;Check(calls.All(c=>c.Action!="plan.request"),"plan confirmation denied");
                Capture("create-dark-compact",600,460);window.ApplyTheme("light",false);Capture("create-light-wide",820,650);
                await page.RequestAsync();Check(routes.LastOrDefault()==("project-graph","fixture-project")&&page.graphId=="fixture-graph"&&calls.Count(c=>c.Action=="plan.request")==1,"persisted plan routes to graph without execution");
                Check(!page.request.IsEnabled&&!page.save.IsEnabled&&page.goal.IsReadOnly,"reviewed graph immutable/no duplicate request");
                includeLegacy=true;await page.BackAsync();Capture("projects-light-wide",820,650);await page.OpenAsync("legacy:fixture");
                Check(page.legacyReadOnly&&page.goal.Text=="기존 한글 목표"&&page.goal.IsReadOnly&&!page.save.IsEnabled&&!page.request.IsEnabled&&page.graph.IsEnabled&&!page.git.IsEnabled,"legacy readonly and graph link");
                await page.GoAsync("project-graph");Check(routes.LastOrDefault()==("project-graph","legacy:fixture"),"legacy graph navigation");
                Check(calls.All(c=>c.Action!="plan.approve_start"&&!c.Action.StartsWith("queue.")),"no execution approval/queue call");
                // Lost plan response must not be retried by refresh or navigation.
                project=Snapshot(project);rev++;await page.BackAsync();await page.OpenAsync("fixture-project");quota="fresh";await page.SimulateAsync();lostPlan=true;await page.RequestAsync();await page.RefreshAsync();Check(page.planUncertain&&!page.request.IsEnabled&&calls.Count(c=>c.Action=="plan.request")==2,"uncertain plan remains blocked after refresh, no replay");
                for(int i=0;i<5;i++){root.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));Check(page.lifetime==null&&!page.request.IsEnabled,"unload cancels "+i);root.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);}
            }finally{window.ApplyTheme(savedTheme,false);root.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));}
            Log("PASS TOTAL "+passed);
        }
    }
}
