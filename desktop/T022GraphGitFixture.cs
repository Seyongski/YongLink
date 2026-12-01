using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using static YongLink.T022GraphModel;

namespace YongLink;
internal sealed partial class MainWindow
{
    internal async Task T022GraphGitMountedSelfTestAsync()
    {
        if(!testing)throw new InvalidOperationException("fixture only");
        var evidence=Environment.GetEnvironmentVariable("T022_U02_EVIDENCE")??throw new InvalidOperationException("fixture path missing");
        var log=Path.Combine(evidence,"mounted-assertions.txt");
        int passed=0;
        void Check(bool ok,string name){File.AppendAllText(log,(ok?"PASS ":"FAIL ")+name+Environment.NewLine);if(!ok)throw new InvalidOperationException(name);passed++;}
        var calls=new List<(string Action,JsonElement Request)>();
        string? route=null,routeId=null;
        bool large=false,cycle=false,empty=false,unsupported=false,stale=false,failed=false,unsafeBranch=false,wrongBranch=false,delay=false;
        bool planAllowed=false,planSent=false;
        int cancelled=0;
        var caps=new Dictionary<string,bool>{{"candidate.review",true},{"candidate.test",true},{"candidate.repair",true},{"candidate.merge_preview",true},{"candidate.merge_approve",true},{"sandbox_verified",true}};
        object TaskRow(string id,string role,string stage,string state,params string[] deps)=>new{id,project_id="p",title="작업 "+id,role,stage,state,depends_on=deps,reason=state=="failed"?"fixture 실패":"fixture",attempt_count=1,attempt_limit=2,agent=new{provider_id="fixture",model_id="model"},attempts=new[]{new{attempt_id="a",state,reason="fixture"}},allowed_paths=new[]{"src/a.cs"},completion_criteria="회귀 통과"};
        object[] Tasks()=>empty?Array.Empty<object>():large?Enumerable.Range(0,1000).Select(i=>i==0?TaskRow("n0","planner","plan","completed"):TaskRow("n"+i,"worker","implement","draft","n"+(i-1))).ToArray():cycle?new[]{TaskRow("a","worker","implement","draft","b"),TaskRow("b","worker","implement","draft","a")}:new[]{TaskRow("P","planner","plan","completed"),TaskRow("W1","worker","implement","failed","P"),TaskRow("W2","worker","implement","draft","P"),TaskRow("V1","validator","review","blocked_dependency","W1"),TaskRow("V2","validator","unit_test","blocked_dependency","W2"),TaskRow("I","validator","integrate","blocked_dependency","V1","V2"),TaskRow("T","validator","integration_test","blocked_dependency","I"),TaskRow("M","validator","merge_review","blocked_approval","T")};
        JsonObject Candidate(string id)=>new(){["project_id"]="p",["candidate_id"]=id,["task_id"]=id=="c1"?"W1":"W2",["base_sha"]=new string('a',40),["diff_sha"]=new string('b',64),["receipt_id"]="r"+id,["review_state"]="passed",["test_state"]=failed?"failed":"passed",["validation_environment"]="sandbox fixture",["integration_verified"]=!failed,["base_current"]=true,["evidence_current"]=!failed,["workspace"]="fixture/worktree",["files"]=new JsonArray("src/a.cs"),["diff"]="- old\n+ new",["diff_truncated"]=false,["state"]="fixture",["failure_summary"]=failed?"실패 fixture":"없음",["allowed_actions"]=new JsonArray("candidate.review","candidate.test","candidate.repair","candidate.merge_preview","candidate.merge_approve")};
        JsonElement Response(object data,object? capability=null)=>Request(new{ok=true,revision=7,data,capabilities=capability??new object()});
        JsonElement ErrorResponse()=>Request(new{ok=false,revision=7,data=new{},error=new{code="unsupported",message="fixture 미연결",retryable=false}});
        async Task<JsonElement> Facade(string action,JsonElement req,CancellationToken ct){
            calls.Add((action,req.Clone()));
            if(delay&&action=="project.get"){try{await Task.Delay(500,ct);}catch(OperationCanceledException){cancelled++;throw;}}
            if(unsupported&&action.StartsWith("candidate."))return ErrorResponse();
            if(action=="project.get")return Response(new{project=new{id="p",name="U02 한글 검증 fixture",state="draft",base_branch="feature/fixture",base_sha=new string('a',40),budget=new{attempt_limit=16,token_target=240000}}});
            if(action=="graph.get"){
                var rows=Tasks();
                // Plan-ready scenario has no failed node; keep normal fixture for dependency failures.
                if(planAllowed)rows=new[]{TaskRow("P","planner","plan","completed"),TaskRow("W","worker","implement","draft","P")};
                return Response(new{project_id="p",graph_id="g",tasks=rows,read_only=!planAllowed,reviewed=planAllowed,plan_sha=new string('d',64),allowed_actions=planAllowed?new[]{"plan.approve_start"}:Array.Empty<string>()},new Dictionary<string,bool>{{"plan.approve_start",planAllowed}});
            }
            if(action=="candidate.list")return Response(new{project_id="p",candidates=empty?Array.Empty<JsonObject>():new[]{Candidate("c1"),Candidate("c2")},integration_state=failed?"대기":"fixture 검증"});
            if(action=="candidate.get"){var c=Candidate(S(req,"candidate_id"));if(stale)c["receipt_id"]="stale";return Response(c,caps);}
            if(action=="candidate.merge_preview"){var c=Candidate(S(req,"candidate_id"));c["expected_revision"]=7;c["preview_sha"]=new string('c',64);c["target_branch"]=unsafeBranch?"refs/heads/main":wrongBranch?"feature/other":"feature/fixture";return Response(c,caps);}
            if(action=="plan.approve_start"){planSent=true;return Response(new{});}
            if(action=="candidate.repair"){failed=false;return Response(new{});}
            if(action is "task.select" or "candidate.review" or "candidate.test" or "candidate.merge_approve")return Response(new{});
            return ErrorResponse();
        }
        void Route(string r,string? id){route=r;routeId=id;}
        static IEnumerable<T> Walk<T>(DependencyObject root) where T:DependencyObject{
            if(root is T t)yield return t;
            for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++)foreach(var child in Walk<T>(VisualTreeHelper.GetChild(root,i)))yield return child;
        }
        Button ButtonNamed(string name)=>Walk<Button>((DependencyObject)Content).First(x=>Equals(x.Content,name));
        TextBox TextNamed(string name)=>Walk<TextBox>((DependencyObject)Content).First(x=>AutomationProperties.GetName(x)==name);
        bool Has(string text)=>Walk<TextBlock>((DependencyObject)Content).Any(x=>x.Text.Contains(text,StringComparison.Ordinal));
        async Task Idle(){await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);UpdateLayout();}
        void Click(Button b){Check(b.IsEnabled,"enabled "+b.Content);b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));}
        async Task Mount(FrameworkElement view){Content=view;await Idle();}
        void Capture(string name){
            UpdateLayout();var root=(FrameworkElement)Content;int w=(int)root.ActualWidth,h=(int)root.ActualHeight;
            if(w<1||h<1)throw new InvalidOperationException("no rendered content");
            var bmp=new RenderTargetBitmap(w,h,96,96,PixelFormats.Pbgra32);bmp.Render(root);var enc=new PngBitmapEncoder();enc.Frames.Add(BitmapFrame.Create(bmp));using var f=File.Create(Path.Combine(evidence,name+".png"));enc.Save(f);
        }
        void Dialog(bool accept,bool checkBox){
            // Dispatcher callback runs inside the actual modal dialog's nested pump.
            Dispatcher.BeginInvoke(DispatcherPriority.ApplicationIdle,new Action(()=>{
                var w=OwnedWindows.Cast<Window>().LastOrDefault(x=>x.IsVisible);
                if(w==null)throw new InvalidOperationException("modal missing");
                var buttons=Walk<Button>(w).ToArray();var no=buttons.First(x=>Equals(x.Content,"취소"));
                if(checkBox){var yes=buttons.First(x=>!Equals(x.Content,"취소"));Check(!yes.IsEnabled&&!yes.IsDefault,"approval default denied");if(accept){Walk<CheckBox>(w).First().IsChecked=true;Check(yes.IsEnabled,"explicit checkbox enables");yes.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));return;}}
                else if(accept){buttons.First(x=>Equals(x.Content,"확인 및 승인")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));return;}
                no.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            }));
        }
        Width=900;Height=590;ApplyTheme("dark",false);Show();
        await Mount(BuildT022GraphView(Facade,Route));
        Check(calls.Select(x=>x.Action).SequenceEqual(new[]{"project.get","graph.get"}),"graph mount read only");
        Check(Walk<Canvas>((DependencyObject)Content).Any(),"DAG canvas mounted");
        Check(!ButtonNamed("계획 승인 · 실행").IsEnabled,"legacy unsupported plan disabled");
        var v=Walk<Button>((DependencyObject)Content).First(x=>AutomationProperties.GetName(x).StartsWith("V1 ·",StringComparison.Ordinal));
        Click(v);Check(TextNamed("선택 작업 상세").Text.Contains("W1 [실패]"),"failed dependency detail");
        var sc=Walk<ScrollViewer>((DependencyObject)Content).First(x=>x.ScrollableWidth>0);sc.ScrollToRightEnd();await Idle();Check(sc.HorizontalOffset>0,"graph horizontal scroll");sc.ScrollToLeftEnd();await Idle();
        Capture("graph-dark-900x590");Width=1180;Height=780;ApplyTheme("light",false);await Idle();Capture("graph-light-1180x780");
        Click(ButtonNamed("작업 관리 / 대기열"));await Idle();Check(route=="work-queue"&&routeId=="p"&&S(calls.Last().Request,"task_id")=="V1","selected task route");
        Click(ButtonNamed("새로고침"));await Idle();Check(TextNamed("선택 작업 상세").Text.StartsWith("V1"),"refresh selection restored");
        large=true;Click(ButtonNamed("새로고침"));await Idle();var big=Walk<ListBox>((DependencyObject)Content).First();Check(big.Items.Count==1000&&VirtualizingStackPanel.GetIsVirtualizing(big),"1000 nodes fallback");
        big.SelectedIndex=999;big.ScrollIntoView(big.SelectedItem);await Idle();Check(TextNamed("선택 작업 상세").Text.StartsWith("n999"),"large graph selection and scroll");Capture("graph-large-list");
        large=false;cycle=true;Click(ButtonNamed("새로고침"));await Idle();Check(Has("DAG 오류")&&!ButtonNamed("계획 승인 · 실행").IsEnabled,"cycle shown");
        cycle=false;empty=true;Click(ButtonNamed("새로고침"));await Idle();Check(Has("저장된 작업 없음")&&!ButtonNamed("작업 관리 / 대기열").IsEnabled,"empty graph");
        empty=false;planAllowed=true;Click(ButtonNamed("새로고침"));await Idle();Check(ButtonNamed("계획 승인 · 실행").IsEnabled,"reviewed plan approval enabled");
        Dialog(false,false);Click(ButtonNamed("계획 승인 · 실행"));await Idle();Check(!planSent,"plan default cancel");
        Dialog(true,false);Click(ButtonNamed("계획 승인 · 실행"));await Idle();Check(planSent&&calls.Count(x=>x.Action=="plan.approve_start")==1&&!ButtonNamed("계획 승인 · 실행").IsEnabled,"explicit approval exactly once");
        var approval=calls.Last(x=>x.Action=="plan.approve_start").Request;Check(S(Get(approval,"payload"),"graph_id")=="g"&&S(approval,"request_id").Length>0&&T022GraphModel.Number(approval,"expected_revision")==7,"plan approval envelope");
        planAllowed=false;calls.Clear();Width=900;Height=590;ApplyTheme("dark",false);
        await Mount(BuildT022GitView(Facade,Route));
        Check(calls.Select(x=>x.Action).SequenceEqual(new[]{"project.get","candidate.list","candidate.get"}),"git mount read only");
        Check(TextNamed("후보 SHA 및 검증 증거").Text.Contains("src/a.cs")&&TextNamed("선택 가능한 변경 Diff").Text.Contains("+ new"),"SHA files receipt diff");
        Check(TextNamed("선택 가능한 변경 Diff").IsReadOnly,"selectable read-only diff");Capture("git-dark-900x590");
        ((ScrollViewer)Content).ScrollToBottom();await Idle();Capture("git-dark-detail-900x590");((ScrollViewer)Content).ScrollToTop();await Idle();
        Width=1180;Height=780;ApplyTheme("light",false);await Idle();Capture("git-light-1180x780");((ScrollViewer)Content).ScrollToBottom();await Idle();Capture("git-light-detail-1180x780");((ScrollViewer)Content).ScrollToTop();await Idle();
        var list=Walk<ListBox>((DependencyObject)Content).First();list.SelectedIndex=1;await Idle();Check(TextNamed("후보 SHA 및 검증 증거").Text.Contains("후보: c2"),"candidate selection");
        Click(ButtonNamed("새로고침"));await Idle();Check(list.SelectedIndex==1,"candidate restore");
        stale=true;Click(ButtonNamed("새로고침"));await Idle();Check(Has("identity 불일치")&&!ButtonNamed("최종 병합 미리보기 / 승인").IsEnabled,"stale detail blocked");
        stale=false;failed=true;Click(ButtonNamed("새로고침"));await Idle();Check(!ButtonNamed("최종 병합 미리보기 / 승인").IsEnabled&&ButtonNamed("수정 요청").IsEnabled,"failed repair enabled merge blocked");
        Dialog(false,true);Click(ButtonNamed("수정 요청"));await Idle();Check(!calls.Any(x=>x.Action=="candidate.repair"),"repair cancelled");
        Dialog(true,true);Click(ButtonNamed("수정 요청"));await Idle();Check(calls.Count(x=>x.Action=="candidate.repair")==1&&ButtonNamed("최종 병합 미리보기 / 승인").IsEnabled,"repair fixture refreshed");
        Dialog(false,true);Click(ButtonNamed("검수 승인 요청"));await Idle();Check(!calls.Any(x=>x.Action=="candidate.review"),"review cancel");
        Dialog(true,true);Click(ButtonNamed("검수 거절"));await Idle();Check(S(Get(calls.Last(x=>x.Action=="candidate.review").Request,"payload"),"decision")=="reject","review reject envelope");
        Dialog(true,true);Click(ButtonNamed("검수 승인 요청"));await Idle();Check(S(Get(calls.Last(x=>x.Action=="candidate.review").Request,"payload"),"decision")=="approve","review approve envelope");
        Dialog(true,true);Click(ButtonNamed("격리 테스트 요청"));await Idle();Check(calls.Count(x=>x.Action=="candidate.test")==1,"isolated test request fixture");
        unsafeBranch=true;Click(ButtonNamed("최종 병합 미리보기 / 승인"));await Idle();Check(!calls.Any(x=>x.Action=="candidate.merge_approve")&&Has("보호/미확인"),"protected branch no modal or merge");
        unsafeBranch=false;wrongBranch=true;Click(ButtonNamed("최종 병합 미리보기 / 승인"));await Idle();Check(!calls.Any(x=>x.Action=="candidate.merge_approve")&&Has("보호/미확인"),"wrong target branch blocked");wrongBranch=false;Dialog(false,true);Click(ButtonNamed("최종 병합 미리보기 / 승인"));await Idle();Check(!calls.Any(x=>x.Action=="candidate.merge_approve"),"merge cancel no write");
        Dialog(true,true);Click(ButtonNamed("최종 병합 미리보기 / 승인"));await Idle();Check(calls.Count(x=>x.Action=="candidate.merge_approve")==1,"merge explicit fixture request only");
        var req=calls.Last(x=>x.Action=="candidate.merge_approve").Request;Check(S(Get(req,"payload"),"preview_sha").Length==64&&S(Get(req,"payload"),"receipt_id")=="rc2"&&T022GraphModel.Number(req,"expected_revision")==7,"merge bound receipt revision");
        unsupported=true;Click(ButtonNamed("새로고침"));await Idle();Check(Has("unsupported")&&!ButtonNamed("검수 승인 요청").IsEnabled,"unsupported candidate read fails closed");
        unsupported=false;empty=true;Click(ButtonNamed("새로고침"));await Idle();Check(Has("저장된 후보 없음"),"empty candidates");
        empty=false;delay=true;await Mount(BuildT022GraphView(Facade,Route));Content=new TextBlock{Text="unloaded"};await Idle();await Task.Delay(30);Check(cancelled==1,"unload cancels in-flight read");
        delay=false;for(int i=0;i<5;i++){await Mount(BuildT022GraphView(Facade,Route));Content=new TextBlock();await Idle();}
        Check(calls.Count(x=>x.Action=="plan.approve_start")==0,"repeated read-only navigation no plan approval");
        File.AppendAllText(log,"PASS TOTAL "+passed+Environment.NewLine);
        Content=new TextBlock();Hide();
    }
}
