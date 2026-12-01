using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    // LEAD keeps this instance in the project host (one WPF parent); route can select list/settings.
    private T022ProjectPage? t022ProjectPage;
    private FrameworkElement BuildT022ProjectView(Func<string,JsonElement,CancellationToken,Task<JsonElement>> call,Action<string,string?> navigate)
    {
        t022ProjectPage=new T022ProjectPage(this,call,navigate);
        return t022ProjectPage.Root;
    }
    private Task T022ProjectRouteAsync(string route,string? projectId)=>t022ProjectPage?.RouteAsync(route,projectId)??Task.CompletedTask;
    private sealed partial class T022ProjectPage
    {
        readonly MainWindow w;
        readonly Func<string,JsonElement,CancellationToken,Task<JsonElement>> call;
        readonly Action<string,string?> navigate;
        readonly Func<string,string,bool> confirm;
        readonly StackPanel list=new(),form=new(),rows=new(),rolesPanel=new();
        readonly TextBlock status,estimate,official,step,planState,blockedReason;
        readonly TextBox name,goal,path,branch,sha,attempts,tokens,plannerCount,workerCount,validatorCount,reserve,input,output,inputRate,outputRate;
        readonly ComboBox mode=new();
        readonly CheckBox textOnly=new(){Content="텍스트 전용 (도구·파일 수정 없음)"};
        readonly Button browseWorkspace,readGit;
        readonly Dictionary<string,string> changingRole=new();
        readonly Button save,simulate,request,graph,git,refresh,newProject,back,planQueue,policyReview,policyApprove,policyRevoke,planCancel;
        sealed record ProviderChoice(string Provider,string Account,string Label){public override string ToString()=>Label;}
        sealed record ModelChoice(JsonElement Agent,string Label){public override string ToString()=>Label;}
        sealed record RolePicker(ComboBox Provider,ComboBox Model,Button Add,StackPanel Assigned);
        readonly Dictionary<string,RolePicker> rolePickers=new();
        readonly Dictionary<string,HashSet<string>> desired=new(){["planner"]=new(),["worker"]=new(),["validator"]=new()};
        JsonElement[] agents=Array.Empty<JsonElement>(),connectedProviders=Array.Empty<JsonElement>();
        JsonElement capabilities,simulation;
        string? id,graphId;
        string persistedState="";
        long? revision,projectRevision;
        bool busy,loading,dirty,simCurrent,agentCurrent,projectReady,blockedUnknown;
        bool initialized,legacyReadOnly,planUncertain;
        JsonElement pendingSave,pendingPlan;
        string? planRequestId,storedPlanRequestId,preparedPlanId;
        JsonElement policySnapshot,planSnapshot,pendingControl;
        string? pendingControlAction,backendPendingControlId;
        long? policyRevision;
        bool policyUncertain;
        CancellationTokenSource? lifetime;
        TaskCompletionSource<bool>? idle;
        internal FrameworkElement Root{get;}
        internal T022ProjectPage(MainWindow window,Func<string,JsonElement,CancellationToken,Task<JsonElement>> facade,Action<string,string?> route,Func<string,string,bool>? confirmation=null){
            w=window;call=facade;navigate=route;confirm=confirmation??((message,title)=>MessageBox.Show(message,title,MessageBoxButton.YesNo,MessageBoxImage.Question)==MessageBoxResult.Yes);
            status=w.Label("조회 대기",12,"muted");estimate=w.Label("시뮬레이션을 실행하세요.",13);official=w.Label("공식 사용량: 미확인 · 추정치와 별개",12,"muted");step=w.Label("01 프로젝트 설정 → 02 계획 생성·검토 → 03 그래프에서 실행 승인",12,"muted");planState=w.Label("계획 미요청",12,"muted");blockedReason=w.Label("실행 조건 조회 필요",12,"muted");
            name=Box("프로젝트 이름",120);goal=Box("개발 목표",2500,true);path=Box("작업 경로",1024);branch=Box("기준 브랜치",200);sha=Box("기준 SHA",64);
            attempts=Box("최대 요청 시도",5);tokens=Box("보고 토큰 중단선",18);plannerCount=Box("Planner 예상 시도",5);workerCount=Box("Worker 예상 시도",5);validatorCount=Box("Validator 예상 시도",5);reserve=Box("재시도 예비",5);input=Box("요청당 예상 입력 토큰",9);output=Box("요청당 예상 출력 토큰",9);inputRate=Box("입력 USD/백만 토큰",16);outputRate=Box("출력 USD/백만 토큰",16);
            textOnly.Foreground=w.B("text");textOnly.Checked+=(_,_)=>{if(!loading){path.Clear();branch.Clear();sha.Clear();}Changed();};textOnly.Unchecked+=(_,_)=>Changed();
            browseWorkspace=Button("작업 폴더 선택",BrowseWorkspaceAsync);readGit=Button("현재 Git 기준 불러오기",ReadGitAsync);
            mode.ItemsSource=new[]{"순차 교차 검수","의존성 기반 DAG","동적 재계획"};AutomationProperties.SetName(mode,"협업 방식");mode.SelectionChanged+=(_,_)=>Changed();
            refresh=Button("새로고침 / 재검증",RefreshAsync);newProject=Button("+ 새 프로젝트",NewAsync,true);back=Button("프로젝트 목록",BackAsync);
            save=Button("초안 저장",SaveAsync,true);simulate=Button("로컬 예산 시뮬레이션 / 조건 확인",SimulateAsync);request=Button("계획 생성 요청 (AI 호출)",RequestAsync,true);
            policyReview=Button("실행 정책 검토 (Planner 1회)",ReviewPolicyAsync);
            policyApprove=Button("검토한 실행 정책 승인",ApprovePolicyAsync,true);
            policyRevoke=Button("실행 정책 철회",RevokePolicyAsync);
            planCancel=Button("Planner 작업 취소/중지",CancelPlanAsync);
            planQueue=Button("계획 실행 대기열 / 취소",()=>{if(id!=null)navigate("work-queue",id);return Task.CompletedTask;});
            graph=Button("개발 그래프 / 실행 승인",()=>GoAsync("project-graph"));git=Button("Git 변경 후보",()=>GoAsync("project-git"));
            list.Children.Add(w.Label("협업 프로젝트 목록",18));list.Children.Add(Bar(newProject));list.Children.Add(rows);
            form.Children.Add(Bar(back,save,graph,git));form.Children.Add(step);form.Children.Add(planState);
            var info=Section("프로젝트 정보",Field("프로젝트 이름",name),textOnly,w.Label("텍스트 전용: 폴더와 Git 기준 불필요. 코드 프로젝트: Git 폴더 선택 후 현재 브랜치와 전체 SHA 자동 입력.",11,"muted"),Field("작업 폴더",path),Bar(browseWorkspace,readGit),Field("기준 브랜치",branch),Field("기준 커밋 SHA (전체)",sha),Field("개발 요청 / 목표",goal));
            var assignment=Section("협업 방식 및 역할 분담",mode,w.Label("AI 제공자 → 세부 모델 선택. Worker/Validator는 복수 선택 가능 · 선택 변경 후 새 모델을 선택하면 교체",11,"muted"),rolesPanel);
            var budgetPanel=Section("예산 및 요청 시뮬레이션",Field("최대 요청 시도 (계획 포함)",attempts),Field("보고 토큰 중단선 (실제 과금 상한 아님)",tokens),Pair(Field("Planner",plannerCount),Field("Worker",workerCount)),Pair(Field("Validator",validatorCount),Field("재시도 예비",reserve)),Pair(Field("요청당 예상 입력 토큰",input),Field("요청당 예상 출력 토큰",output)),Pair(Field("선택: 입력 USD/백만",inputRate),Field("선택: 출력 USD/백만",outputRate)),simulate,estimate,official);
            var preflight=Section("실행 전 확인",w.Label("전역 동시 실행 한도: 1 · 자동 유료 전환 없음 · 승인된 범위/격리 검증 필요",12,"muted"),w.Label("계획 생성도 AI 호출입니다. 실행은 그래프 검토 후 별도 승인합니다.",12,"muted"),blockedReason,policyReview,policyApprove,policyRevoke,request,planCancel,planQueue);
            form.Children.Add(ResponsiveSettings(w.Stack(info,assignment),w.Stack(budgetPanel,preflight)));
            Root=w.Card(w.Scroll(w.Stack(w.Label("멀티 AI 협업",23),Bar(refresh),status,list,form)));
            Root.Loaded+=async(_,_)=>{lifetime??=new CancellationTokenSource();if(!initialized)initialized=true;agentCurrent=false;simCurrent=false;Update();await RefreshAsync();};
            Root.IsVisibleChanged+=async(_,_)=>{if(!Root.IsVisible){agentCurrent=false;simCurrent=false;Update();}else if(initialized&&lifetime!=null&&!busy)await RefreshAsync();};
            Root.Unloaded+=(_,_)=>{var old=lifetime;lifetime=null;old?.Cancel();old?.Dispose();agentCurrent=false;simCurrent=false;Update();};
            Reset();Show(false);Update();
        }
        TextBox Box(string label,int max,bool multi=false){var t=new TextBox{MaxLength=max};w.StyleBox(t,multi);t.Padding=new Thickness(8,6,8,6);t.Margin=new Thickness(0,2,0,4);if(multi){t.MinHeight=70;t.MaxHeight=160;}AutomationProperties.SetName(t,label);t.TextChanged+=(_,_)=>Changed();return t;}
        Button Button(string label,Func<Task> act,bool primary=false){var b=new Button();w.StyleButton(b,label,primary);AutomationProperties.SetName(b,label);b.Click+=async(_,_)=>await act();return b;}
        FrameworkElement Field(string caption,FrameworkElement value)=>w.Stack(w.Label(caption,12,"muted"),value);
        FrameworkElement Pair(FrameworkElement a,FrameworkElement b){var g=new Grid();g.ColumnDefinitions.Add(new ColumnDefinition());g.ColumnDefinitions.Add(new ColumnDefinition());a.Margin=new Thickness(0,0,6,0);b.Margin=new Thickness(6,0,0,0);g.Children.Add(a);Grid.SetColumn(b,1);g.Children.Add(b);return g;}
        FrameworkElement ResponsiveSettings(FrameworkElement left,FrameworkElement right){
            var g=new Grid();g.ColumnDefinitions.Add(new ColumnDefinition());g.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(0)});g.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});g.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});g.Children.Add(left);g.Children.Add(right);Grid.SetRow(right,1);
            g.SizeChanged+=(_,e)=>{bool wide=e.NewSize.Width>=720;g.ColumnDefinitions[0].Width=wide?new GridLength(1.1,GridUnitType.Star):new GridLength(1,GridUnitType.Star);g.ColumnDefinitions[1].Width=wide?new GridLength(1,GridUnitType.Star):new GridLength(0);Grid.SetColumn(right,wide?1:0);Grid.SetRow(right,wide?0:1);right.Margin=wide?new Thickness(8,0,0,0):new Thickness(0);};return g;
        }
        FrameworkElement Section(string title,params UIElement[] items){var s=w.Stack(w.Label(title,17));foreach(var x in items)s.Children.Add(x);var c=w.Card(s);c.Margin=new Thickness(0,6,0,8);c.Padding=new Thickness(12);return c;}
        static WrapPanel Bar(params UIElement[] items){var p=new WrapPanel();foreach(var x in items)p.Children.Add(x);return p;}
        void Show(bool detail){list.Visibility=detail?Visibility.Collapsed:Visibility.Visible;form.Visibility=detail?Visibility.Visible:Visibility.Collapsed;Update();}
        void Reset(){loading=true;id=null;graphId=null;legacyReadOnly=false;planUncertain=false;pendingSave=pendingPlan=default;planRequestId=storedPlanRequestId=preparedPlanId=null;policySnapshot=planSnapshot=pendingControl=default;pendingControlAction=backendPendingControlId=null;policyRevision=null;policyUncertain=false;textOnly.IsChecked=false;persistedState="";projectReady=false;blockedUnknown=false;revision=projectRevision=null;name.Text=goal.Text=path.Text=branch.Text=sha.Text="";mode.SelectedIndex=1;attempts.Text="16";tokens.Text="240000";plannerCount.Text="2";workerCount.Text="8";validatorCount.Text="4";reserve.Text="2";input.Text="10000";output.Text="5000";inputRate.Text=outputRate.Text="";changingRole.Clear();foreach(var set in desired.Values)set.Clear();loading=false;dirty=true;simCurrent=false;planState.Text="계획 미요청";RenderRoles();}
        void Changed(){if(loading)return;dirty=true;simCurrent=false;policySnapshot=default;policyRevision=null;official.Text="공식 사용량/조건: 재검증 필요";Update();}
        string Mode()=>mode.SelectedIndex switch{0=>"review",1=>"dag",2=>"dynamic",_=>""};
        JsonElement[] Selected(string role)=>agents.Where(a=>desired[role].Contains(T022ProjectPolicy.Key(a))).ToArray();
        bool RoleValid()=>T022ProjectPolicy.ValidRoles(Selected("planner"),Selected("worker"),Selected("validator"))&&desired.All(x=>Selected(x.Key).Length==x.Value.Count);
        bool WorkspaceValid()=>textOnly.IsChecked==true?string.IsNullOrWhiteSpace(path.Text)&&string.IsNullOrWhiteSpace(branch.Text)&&string.IsNullOrWhiteSpace(sha.Text):T022ProjectPolicy.ValidPath(path.Text)&&T022ProjectPolicy.ValidBranch(branch.Text)&&T022ProjectPolicy.ValidSha(sha.Text);
        bool InputValid()=>!string.IsNullOrWhiteSpace(name.Text)&&!string.IsNullOrWhiteSpace(goal.Text)&&WorkspaceValid()&&Mode()!=""&&RoleValid();
        T022ProjectPolicy.Estimate? Estimate(){if(!T022ProjectPolicy.Int(plannerCount.Text,out var p)||!T022ProjectPolicy.Int(workerCount.Text,out var x)||!T022ProjectPolicy.Int(validatorCount.Text,out var v)||!T022ProjectPolicy.Int(reserve.Text,out var r)||!T022ProjectPolicy.Long(input.Text,out var i)||!T022ProjectPolicy.Long(output.Text,out var o)||!T022ProjectPolicy.Rate(inputRate.Text,out var ir)||!T022ProjectPolicy.Rate(outputRate.Text,out var orate))return null;return T022ProjectPolicy.Simulate(p,x,v,r,i,o,ir,orate);}
        long? Limit(TextBox t)=>T022ProjectPolicy.Long(t.Text,out var n)?n:null;
        bool BudgetValid()=>T022ProjectPolicy.Within(Estimate(),Limit(attempts),Limit(tokens));
        bool PlannerRoleConfig()=>RoleValid()&&Selected("planner").Length==1&&
            !Selected("worker").Select(a=>T022ProjectPolicy.Text(a,"provider_id")).Intersect(Selected("validator").Select(a=>T022ProjectPolicy.Text(a,"provider_id")),StringComparer.Ordinal).Any()&&
            Selected("planner").Concat(Selected("worker")).Concat(Selected("validator")).All(a=>
                T022ProjectPolicy.Text(a,"model_id").Length>0&&T022ProjectPolicy.Text(a,"provider_id") is ("codex" or "antigravity-cli"));
        bool PolicyDomain()=>Cap("policy.review")&&Cap("policy.prepare")&&Cap("policy.approve");
        bool PolicyRoutePresent()=>preparedPlanId!=null||Cap("policy.review")||Cap("policy.prepare")||Cap("policy.approve");
        bool Cap(string action)=>T022ProjectPolicy.True(capabilities,action);
        void Update(){
            var e=Estimate();estimate.Text=e==null?"예상 횟수·토큰·단가 입력을 확인하세요.":$"계획 포함 {e.Attempts:N0}회 · 예상 {e.PlannedTokens:N0} tokens + 예비 {e.ReserveTokens:N0} tokens · 추정 비용 {(e.Cost.HasValue?"USD "+e.Cost.Value.ToString("0.######"):"미확인")} (예비 포함)"+(BudgetValid()?"":" · 예산 초과/잘못된 중단선");
            bool active=!busy&&lifetime!=null;foreach(var t in new[]{name,goal,path,branch,sha,attempts,tokens,plannerCount,workerCount,validatorCount,reserve,input,output,inputRate,outputRate})t.IsReadOnly=!active||graphId!=null||legacyReadOnly||blockedUnknown||preparedPlanId!=null||policyUncertain;mode.IsEnabled=active&&graphId==null&&!legacyReadOnly&&!blockedUnknown&&preparedPlanId==null&&!policyUncertain;refresh.IsEnabled=active;back.IsEnabled=newProject.IsEnabled=active;save.IsEnabled=active&&preparedPlanId==null&&!policyUncertain&&agentCurrent&&!legacyReadOnly&&InputValid()&&BudgetValid()&&revision.HasValue&&(id==null||(projectRevision==revision&&persistedState=="draft"))&&graphId==null&&Cap("project.save_draft")&&(!blockedUnknown);if(active&&pendingSave.ValueKind==JsonValueKind.Object)save.IsEnabled=true;simulate.IsEnabled=active&&!legacyReadOnly&&!blockedUnknown&&agentCurrent&&InputValid()&&BudgetValid()&&Cap("budget.simulate");
            bool policyCurrent=active&&!blockedUnknown&&!policyUncertain&&id!=null&&!dirty&&projectReady&&projectRevision==revision&&persistedState=="draft"&&graphId==null&&PlannerRoleConfig()&&InputValid()&&BudgetValid()&&textOnly.IsChecked==true&&PolicyDomain();
            policyReview.IsEnabled=policyCurrent;
            policyApprove.IsEnabled=policyCurrent&&preparedPlanId!=null&&policyRevision==revision&&T022ProjectPolicy.ReviewReady(policySnapshot);
            policyRevoke.IsEnabled=active&&!legacyReadOnly&&!dirty&&!policyUncertain&&projectReady&&projectRevision==revision&&preparedPlanId!=null&&Cap("policy.revoke")&&
                ((policyRevision==revision&&T022ProjectPolicy.ActionAllowed(policySnapshot,"policy.revoke"))||(simCurrent&&T022ProjectPolicy.ActionAllowed(simulation,"policy.revoke"))||(planRequestId!=null&&T022ProjectPolicy.PlanStatusMatches(planSnapshot,id!,planRequestId)&&T022ProjectPolicy.ActionAllowed(planSnapshot,"policy.revoke")));
            planCancel.IsEnabled=active&&!policyUncertain&&id!=null&&planRequestId!=null&&projectReady&&projectRevision==revision&&Cap("queue.cancel")&&T022ProjectPolicy.ExactCancelReady(planSnapshot,id,planRequestId);
            textOnly.IsEnabled=active&&preparedPlanId==null&&!policyUncertain&&!legacyReadOnly&&!blockedUnknown&&graphId==null&&Cap("project.save_draft");
            bool workspaceEditable=textOnly.IsEnabled&&textOnly.IsChecked!=true;
            path.IsReadOnly=branch.IsReadOnly=sha.IsReadOnly=!workspaceEditable;
            browseWorkspace.IsEnabled=workspaceEditable;readGit.IsEnabled=workspaceEditable&&T022ProjectPolicy.ValidPath(path.Text);
            planQueue.IsEnabled=active&&id!=null&&planRequestId!=null&&Cap("queue.list");
            request.IsEnabled=active&&!blockedUnknown&&id!=null&&graphId==null&&persistedState=="draft"&&!policyUncertain&&T022ProjectPolicy.CanRequest(projectReady&&!dirty&&projectRevision==revision,simCurrent&&agentCurrent,RoleValid()&&(PolicyRoutePresent()?PolicyDomain()&&PlannerRoleConfig()&&preparedPlanId!=null&&T022ProjectPolicy.PlannerOnlyReady(simulation,Selected("planner")):T022ProjectPolicy.DispatchReady(Selected("planner").Concat(Selected("worker")).Concat(Selected("validator")).ToArray())),BudgetValid(),Cap("plan.request")&&Cap("plan.get"),T022ProjectPolicy.QuotaReady(simulation));
            blockedReason.Text=request.IsEnabled?"Planner 요청 가능 · 실제 승인은 Host에서 별도 확인":
                policyUncertain||planUncertain?"요청 결과 미확인 · 정확한 영수증/상태 재조회 필요":
                !Cap("plan.get")&&!Cap("policy.review")?"Runtime Host 미등록 또는 전체 도메인 미연결":
                graphId!=null?"계획 생성 완료 · 별도 개발 실행 승인 필요":
                planRequestId!=null?"이미 등록된 계획 요청 · 중복 요청 금지":
                dirty||!projectReady||projectRevision!=revision?"저장된 프로젝트 revision 확인 필요":
                PolicyRoutePresent()&&textOnly.IsChecked!=true?"현재 실제 협업은 텍스트 전용 · 기존 코드 초안 보존":
                !RoleValid()||PolicyRoutePresent()&&!PlannerRoleConfig()?"역할 모델 구성 미확인 · M1은 정확한 모델 및 서로 다른 Worker/Validator 공급자 필요":
                !T022ProjectPolicy.DispatchReady(Selected("planner"))?"Planner 실제 모델/실행 자격 미확인":
                !simCurrent?"실행 정책 및 공식 사용량 재조회 필요":
                "실행 차단: "+T022ProjectPolicy.Conditions(simulation);
            graph.IsEnabled=active&&!planUncertain&&!dirty&&id!=null&&(graphId!=null||legacyReadOnly)&&Cap("graph.get");git.IsEnabled=active&&!dirty&&id!=null&&graphId!=null&&textOnly.IsChecked!=true&&Cap("candidate.list");
            foreach(var (role,picker) in rolePickers){
                bool editable=RoleEditable();
                picker.Provider.IsEnabled=editable&&picker.Provider.Items.Count>0;
                picker.Model.IsEnabled=editable&&picker.Model.Items.Count>0;
                picker.Add.IsEnabled=editable&&picker.Model.SelectedItem is ModelChoice m&&T022ProjectPolicy.Eligible(m.Agent)&&!desired[role].Contains(T022ProjectPolicy.Key(m.Agent))&&(role=="planner"||desired[role].Count<16||changingRole.ContainsKey(role));
                foreach(var button in picker.Assigned.Children.OfType<Button>())button.IsEnabled=editable;
            }
        }
        async Task BrowseWorkspaceAsync(){
            if(!browseWorkspace.IsEnabled)return;
            var dialog=new Microsoft.Win32.OpenFolderDialog{Title="Git 프로젝트 작업 폴더 선택",Multiselect=false};
            if(T022ProjectPolicy.ValidPath(path.Text))dialog.InitialDirectory=path.Text;
            if(dialog.ShowDialog(w)!=true)return;
            path.Text=dialog.FolderName;branch.Clear();sha.Clear();await ReadGitAsync();
        }
        async Task ReadGitAsync(){
            if(!readGit.IsEnabled)return;
            string selected=path.Text.Trim();
            await Run(async ct=>{
                var result=await T022GitWorkspace.ReadAsync(selected,ct);
                if(result==null){status.Text="Git 작업 폴더 / 현재 브랜치 / 커밋 확인 실패 · Git 저장소와 커밋을 확인하세요. (detached HEAD는 브랜치 선택 필요)";return;}
                path.Text=result.Root;branch.Text=result.Branch;sha.Text=result.Sha;
                status.Text="현재 Git 기준 확인 · 초안 저장 가능 (파일/브랜치 변경 없음)";
            });
        }
        async Task Run(Func<CancellationToken,Task> work){if(busy||lifetime==null)return;busy=true;var completed=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);idle=completed;Update();var ct=lifetime.Token;try{await work(ct);}catch(OperationCanceledException){status.Text="조회 또는 요청 취소 · 결과 미확인 시 재조회하세요.";simCurrent=false;}catch(Exception){status.Text="요청 실패 / 응답 미확인 · 새로고침 후 상태를 확인하세요.";simCurrent=false;agentCurrent=false;}finally{busy=false;Update();completed.TrySetResult(true);}}
        async Task<JsonElement> Read(string action,string? projectId,object? payload,CancellationToken ct,bool mutation=false){
            var response=(await call(action,T022ProjectPolicy.Request(projectId,revision,payload,mutation),ct)).Clone();ct.ThrowIfCancellationRequested();
            var caps=T022ProjectPolicy.Get(response,"capabilities");if(caps.ValueKind==JsonValueKind.Object)capabilities=caps.Clone();
            if(!T022ProjectPolicy.True(response,"ok")){var error=T022ProjectPolicy.Get(response,"error");string code=T022ProjectPolicy.Text(error,"code","unknown");status.Text="요청 불가: "+T022ProjectPolicy.Reason(code);simCurrent=false;if(code=="stale"||code=="stale_revision"){agentCurrent=false;projectReady=false;}return default;}
            var rev=T022ProjectPolicy.Number(response,"revision");if(!rev.HasValue||rev<0){status.Text="응답 revision 미확인";simCurrent=false;return default;}if(revision.HasValue&&revision!=rev){simCurrent=false;planSnapshot=default;policySnapshot=default;policyRevision=null;if(id!=null&&dirty&&projectRevision!=rev)projectReady=false;}revision=rev;return T022ProjectPolicy.Get(response,"data").Clone();
        }
        async Task LoadAgents(CancellationToken ct){agentCurrent=false;var data=await Read("agents.list",id,null,ct);if(data.ValueKind!=JsonValueKind.Object)return;var array=T022ProjectPolicy.Get(data,"agents");if(array.ValueKind!=JsonValueKind.Array)return;agents=T022ProjectPolicy.Items(array).GroupBy(T022ProjectPolicy.Key).Select(g=>g.First()).ToArray();var providers=T022ProjectPolicy.Get(data,"providers");connectedProviders=providers.ValueKind==JsonValueKind.Array?T022ProjectPolicy.Items(providers):agents;agentCurrent=true;RenderRoles();}
        bool RoleEditable()=>!busy&&lifetime!=null&&agentCurrent&&graphId==null&&!legacyReadOnly&&!blockedUnknown&&preparedPlanId==null&&!policyUncertain;
        static string AgentLabel(JsonElement a)=>T022ProjectPolicy.Text(a,"label",T022ProjectPolicy.Text(a,"model_id","기본 모델"));
        static string ModelLabel(JsonElement a){
            string label=AgentLabel(a);int split=label.IndexOf(" / ",StringComparison.Ordinal);
            if(split>=0)label=label[(split+3)..];
            return label+(T022ProjectPolicy.Eligible(a)?"":" · 선택 불가");
        }
        void RenderAssigned(string role){
            var panel=rolePickers[role].Assigned;panel.Children.Clear();
            if(desired[role].Count==0)panel.Children.Add(w.Label("선택된 모델 없음",12,"muted"));
            foreach(var key in desired[role].OrderBy(k=>k,StringComparer.Ordinal)){
                var agent=agents.FirstOrDefault(a=>T022ProjectPolicy.Key(a)==key);
                string title;
                if(agent.ValueKind==JsonValueKind.Object){
                    title=AgentLabel(agent)+(T022ProjectPolicy.Eligible(agent)?
                        (T022ProjectPolicy.True(agent,"dispatch_eligible")?"":" · 실행 조건 미확인"):" · 선택 불가");
                }else{
                    var saved=JsonSerializer.Deserialize<string[]>(key);
                    title=saved!=null&&saved.Length==3?ProviderName(saved[0])+" / "+(saved[2].Length==0?"기본 모델":saved[2])+" · 연결 미확인":"저장된 모델 · 연결 미확인";
                }
                if(agent.ValueKind==JsonValueKind.Object&&!T022ProjectPolicy.True(agent,"dispatch_eligible"))title+=" · "+T022ProjectPolicy.Reason(T022ProjectPolicy.Text(agent,"reason_code","실행 자격 미확인"));
                panel.Children.Add(w.Label(title,12,"muted"));
                var change=Button(changingRole.GetValueOrDefault(role)==key?"변경 취소":"선택 변경",()=>{if(RoleEditable()){
                    if(changingRole.GetValueOrDefault(role)==key)changingRole.Remove(role);
                    else{changingRole[role]=key;var picker=rolePickers[role];picker.Provider.Focus();}
                    RenderAssigned(role);Update();}return Task.CompletedTask;});
                AutomationProperties.SetName(change,role+" 선택 변경 "+title);
                panel.Children.Add(change);
                if(role!="planner"&&desired[role].Count>1){var remove=Button("제거",()=>{if(RoleEditable()){desired[role].Remove(key);changingRole.Remove(role);RenderAssigned(role);Changed();}return Task.CompletedTask;});panel.Children.Add(remove);}
            }
        }
        void PopulateModels(string role){
            var picker=rolePickers[role];
            picker.Model.ItemsSource=picker.Provider.SelectedItem is ProviderChoice p?
                agents.Where(a=>T022ProjectPolicy.Text(a,"provider_id")==p.Provider&&T022ProjectPolicy.Text(a,"account_slot")==p.Account)
                    .Select(a=>new ModelChoice(a,ModelLabel(a))).ToArray():Array.Empty<ModelChoice>();
            picker.Model.SelectedIndex=-1;
            picker.Model.ToolTip=picker.Model.Items.Count==0?"지원 가능한 모델 목록 없음 · AI 연결/AI 모델에서 확인":null;
        }
        void AddRole(string role){
            if(!RoleEditable()||rolePickers[role].Model.SelectedItem is not ModelChoice m||!T022ProjectPolicy.Eligible(m.Agent))return;
            string key=T022ProjectPolicy.Key(m.Agent);
            if(desired[role].Contains(key)||(role!="planner"&&desired[role].Count>=16&&!changingRole.ContainsKey(role)))return;
            if(role=="planner")desired[role].Clear();
            else if(changingRole.TryGetValue(role,out var previous))desired[role].Remove(previous);
            changingRole.Remove(role);
            desired[role].Add(key);RenderAssigned(role);Changed();
        }
        static DataTemplate RoleLabelTemplate(){
            var text=new FrameworkElementFactory(typeof(TextBlock));
            text.SetBinding(TextBlock.TextProperty,new System.Windows.Data.Binding("Label"));
            text.SetValue(TextBlock.TextTrimmingProperty,TextTrimming.CharacterEllipsis);
            return new DataTemplate{VisualTree=text};
        }
        void RenderRoles(){
            loading=true;changingRole.Clear();rolesPanel.Children.Clear();rolePickers.Clear();
            var providers=connectedProviders.GroupBy(a=>(Provider:T022ProjectPolicy.Text(a,"provider_id"),Account:T022ProjectPolicy.Text(a,"account_slot")))
                .Where(g=>g.Key.Provider.Length>0&&g.Key.Account.Length>0)
                .Select(g=>new ProviderChoice(g.Key.Provider,g.Key.Account,ProviderName(g.Key.Provider))).ToArray();
            providers=providers.Select((p,i)=>p with{Label=p.Label+(providers.Count(x=>x.Provider==p.Provider)>1?
                " · 계정 "+(providers.Take(i+1).Count(x=>x.Provider==p.Provider)):"")}).ToArray();
            foreach(var role in new[]{"planner","worker","validator"}){
                rolesPanel.Children.Add(w.Label(role switch{"planner"=>"01 Planner · 작업 분할","worker"=>"02 Worker · 구현 및 수정",_=>"03 Validator · 개별 검수 / 통합 테스트"},14));
                var provider=new ComboBox{ItemsSource=providers,ItemTemplate=RoleLabelTemplate(),Margin=new Thickness(0,2,0,4)};
                var model=new ComboBox{ItemTemplate=RoleLabelTemplate(),Margin=new Thickness(0,2,0,4),ToolTip="먼저 AI 제공자를 선택하세요."};
                TextSearch.SetTextPath(provider,"Label");TextSearch.SetTextPath(model,"Label");
                AutomationProperties.SetName(provider,role+" AI 제공자 선택");AutomationProperties.SetName(model,role+" 세부 모델 선택");
                var add=Button(role switch{"planner"=>"Planner 선택","worker"=>"Worker 선택",_=>"Validator 선택"},()=>{AddRole(role);return Task.CompletedTask;},true);
                var selected=new StackPanel();
                rolePickers[role]=new(provider,model,add,selected);
                provider.SelectionChanged+=(_,_)=>{PopulateModels(role);if(!loading)Update();};
                model.SelectionChanged+=(_,_)=>{if(!loading)Update();};
                if(providers.Length==0)rolesPanel.Children.Add(w.Label("연결된 AI 제공자 없음 / 조회 필요",12,"muted"));
                rolesPanel.Children.Add(Field("1. AI 제공자",provider));
                rolesPanel.Children.Add(Field("2. 세부 모델",model));
                rolesPanel.Children.Add(add);
                rolesPanel.Children.Add(selected);
                RenderAssigned(role);
            }
            loading=false;Update();
        }
        async Task LoadList(CancellationToken ct){var data=await Read("project.list",null,null,ct);rows.Children.Clear();var array=T022ProjectPolicy.Get(data,"projects");if(array.ValueKind!=JsonValueKind.Array){rows.Children.Add(w.Label("프로젝트 조회 미지원 / 실패",12,"muted"));return;}var projects=T022ProjectPolicy.Items(array);if(projects.Length==0)rows.Children.Add(w.Label("저장된 협업 프로젝트가 없습니다. 새 프로젝트를 생성하세요.",13,"muted"));foreach(var p in projects){var pid=T022ProjectPolicy.Text(p,"id");var title=w.Label(T022ProjectPolicy.Text(p,"name","이름 미확인"),16);var summary=w.Label("방식: "+T022ProjectPolicy.Display(p,"mode")+" · 상태: "+T022ProjectPolicy.Display(p,"state")+" · 진행: "+T022ProjectPolicy.Display(p,"completed_tasks")+" / "+T022ProjectPolicy.Display(p,"total_tasks")+" · 최근: "+T022ProjectPolicy.Display(p,"updated_at"),12,"muted");var open=Button("열기 / 재개",()=>OpenAsync(pid));open.IsEnabled=pid.Length>0;rows.Children.Add(Section(title.Text,summary,open));}status.Text="프로젝트 목록 조회 완료";}
        async Task RefreshAsync()=>await Run(async ct=>{simCurrent=false;await LoadAgents(ct);if(form.Visibility==Visibility.Visible){if(id!=null&&!dirty&&pendingSave.ValueKind!=JsonValueKind.Object){await LoadProject(id,ct);await RecoverControl(ct);await ReadPlanStatus(ct);}else if(id==null){var data=await Read("project.list",null,null,ct);projectReady=false;}if(planRequestId!=null||policyUncertain)return;status.Text=id!=null&&dirty&&projectRevision!=revision?"저장본 revision 변경 · 목록에서 다시 열어 검토하세요 (초안 유지)":"연결/조건 재검증 필요 · 시뮬레이션을 다시 실행하세요.";}else await LoadList(ct);});
        bool Discard()=>!dirty||form.Visibility!=Visibility.Visible||confirm("저장되지 않은 초안을 버리시겠습니까?","프로젝트");
        async Task NewAsync(){if(blockedUnknown||policyUncertain){status.Text="미확인 저장/요청 결과를 목록에서 먼저 확인하세요.";return;}if(!Discard())return;await Run(async ct=>{Reset();Show(true);await LoadAgents(ct);await Read("project.list",null,null,ct);status.Text="새 초안 · 실제 실행 없음";});}
        async Task BackAsync(){if(pendingSave.ValueKind==JsonValueKind.Object||planUncertain||policyUncertain){status.Text="미확인 저장은 동일 요청으로 재확인하고, 미확인 계획은 상태 조회/대기열에서 확인하세요.";return;}if(!Discard())return;await Run(async ct=>{Reset();Show(false);await LoadList(ct);});}
        async Task OpenAsync(string pid,bool select=true){if(pid.Length==0||pendingSave.ValueKind==JsonValueKind.Object||planUncertain||policyUncertain||!Discard())return;await Run(async ct=>{await LoadAgents(ct);if(select&&Cap("project.select")&&revision.HasValue){var selected=await Read("project.select",pid,null,ct,true);if(selected.ValueKind!=JsonValueKind.Object)return;}if(await LoadProject(pid,ct)){Show(true);await RecoverControl(ct);await ReadPlanStatus(ct);if(planRequestId!=null||policyUncertain)return;status.Text=legacyReadOnly?"기존 T012 협업 · 읽기 전용 · 실제 실행 미연결":"저장 프로젝트 열기 · 실행되지 않음";}});}
        internal async Task RouteAsync(string route,string? projectId){if(busy&&idle!=null)await idle.Task;if(lifetime==null||!Root.IsVisible)return;if(route=="project-list"){if(form.Visibility==Visibility.Visible)await BackAsync();else await RefreshAsync();}else if(route=="project-settings"&&projectId!=null&&projectId!=id)await OpenAsync(projectId,true);else if(route=="project-settings"){Show(true);if(!dirty&&id!=null)await RefreshAsync();}}
        async Task<bool> LoadProject(string pid,CancellationToken ct){var data=await Read("project.get",pid,null,ct);var p=T022ProjectPolicy.Get(data,"project");if(T022ProjectPolicy.Text(p,"id")!=pid){status.Text="프로젝트 snapshot 미확인";return false;}loading=true;if(id!=pid){planRequestId=storedPlanRequestId=preparedPlanId=null;policySnapshot=planSnapshot=pendingControl=default;pendingControlAction=backendPendingControlId=null;policyRevision=null;policyUncertain=false;pendingPlan=default;planUncertain=false;}id=pid;legacyReadOnly=T022ProjectPolicy.True(p,"read_only");persistedState=T022ProjectPolicy.Text(p,"state");textOnly.IsChecked=T022ProjectPolicy.Text(p,"profile")=="text";var preparedId=T022ProjectPolicy.Text(p,"prepared_plan_request_id");preparedPlanId=preparedId.Length>0?preparedId:null;var storedPlanId=T022ProjectPolicy.Text(p,"plan_request_id");storedPlanRequestId=storedPlanId.Length>0?storedPlanId:null;
            backendPendingControlId=null;var unresolved=T022ProjectPolicy.Get(p,"unresolved_command");
            if(unresolved.ValueKind==JsonValueKind.Object&&T022ProjectPolicy.Text(unresolved,"request_id").Length>0&&T022ProjectPolicy.Text(unresolved,"action").Length>0){
                policyUncertain=true;backendPendingControlId=T022ProjectPolicy.Text(unresolved,"request_id");pendingControlAction=T022ProjectPolicy.Text(unresolved,"action");
                pendingControl=T022ProjectPolicy.Json(new{project_id=pid,request_id=T022ProjectPolicy.Text(unresolved,"request_id")});
            }if(storedPlanRequestId!=null&&planRequestId==null)planRequestId=storedPlanRequestId;graphId=T022ProjectPolicy.Text(p,"graph_id");if(string.IsNullOrEmpty(graphId))graphId=null;name.Text=T022ProjectPolicy.Text(p,"name");goal.Text=T022ProjectPolicy.Text(p,"goal");path.Text=T022ProjectPolicy.Text(p,"workspace");branch.Text=T022ProjectPolicy.Text(p,"base_branch");sha.Text=T022ProjectPolicy.Text(p,"base_sha");mode.SelectedIndex=T022ProjectPolicy.Text(p,"mode") switch{"review"=>0,"dag"=>1,"dynamic"=>2,_=>-1};var b=T022ProjectPolicy.Get(p,"budget");string Num(string k)=>T022ProjectPolicy.Number(b,k)?.ToString()??"";attempts.Text=Num("attempt_limit");tokens.Text=Num("token_target");plannerCount.Text=Num("planner_attempts");workerCount.Text=Num("worker_attempts");validatorCount.Text=Num("validator_attempts");reserve.Text=Num("reserve_attempts");input.Text=Num("estimated_input_per_attempt");output.Text=Num("estimated_output_per_attempt");string RateText(string k){var val=T022ProjectPolicy.Get(b,k);return val.ValueKind==JsonValueKind.Number?val.GetRawText():"";}inputRate.Text=RateText("input_rate_usd");outputRate.Text=RateText("output_rate_usd");foreach(var role in desired.Keys) {desired[role].Clear();foreach(var a in T022ProjectPolicy.Items(T022ProjectPolicy.Get(T022ProjectPolicy.Get(p,"roles"),role)))desired[role].Add(T022ProjectPolicy.Key(a));}loading=false;dirty=false;projectReady=true;projectRevision=revision;if(planRequestId!=null)planUncertain=true;blockedUnknown=planUncertain||(planRequestId!=null&&graphId==null);if(graphId!=null&&planRequestId==null){planUncertain=false;pendingPlan=default;}simCurrent=false;planState.Text=(legacyReadOnly?"기존 T012 조회 전용 · ":"")+"저장 상태: "+T022ProjectPolicy.Display(p,"state")+" · 관측 시도: "+T022ProjectPolicy.Display(b,"observed_attempts")+" · 관측 토큰: "+T022ProjectPolicy.Display(b,"observed_tokens")+" · 미확인 시도: "+T022ProjectPolicy.Display(b,"unknown_attempts");RenderRoles();return true;}
        object Payload(){object[] Role(string r)=>Selected(r).Select(a=>(object)new{provider_id=T022ProjectPolicy.Text(a,"provider_id"),account_slot=T022ProjectPolicy.Text(a,"account_slot"),model_id=T022ProjectPolicy.Text(a,"model_id")}).ToArray();T022ProjectPolicy.Rate(inputRate.Text,out var ir);T022ProjectPolicy.Rate(outputRate.Text,out var orate);var payload=new{name=name.Text.Trim(),goal=goal.Text,workspace=path.Text.Trim(),base_branch=branch.Text,base_sha=sha.Text,mode=Mode(),roles=new{planner=Role("planner"),worker=Role("worker"),validator=Role("validator")},budget=new{attempt_limit=Limit(attempts),token_target=Limit(tokens),planner_attempts=Limit(plannerCount),worker_attempts=Limit(workerCount),validator_attempts=Limit(validatorCount),reserve_attempts=Limit(reserve),estimated_input_per_attempt=Limit(input),estimated_output_per_attempt=Limit(output),input_rate_usd=ir,output_rate_usd=orate,estimated_cost=Estimate()?.Cost}};if(textOnly.IsChecked!=true)return payload;var fields=JsonSerializer.Deserialize<Dictionary<string,JsonElement>>(JsonSerializer.Serialize(payload))!;fields["profile"]=T022ProjectPolicy.Json("text");foreach(var key in new[]{"workspace","base_branch","base_sha"})fields[key]=T022ProjectPolicy.Json<string?>(null);return fields;}
        async Task SaveAsync(){if(!save.IsEnabled)return;await Run(async ct=>{
            if(pendingSave.ValueKind!=JsonValueKind.Object)pendingSave=T022ProjectPolicy.Request(id,revision,Payload(),true);
            blockedUnknown=true;var response=(await call("project.save_draft",pendingSave,ct)).Clone();ct.ThrowIfCancellationRequested();
            if(!T022ProjectPolicy.True(response,"ok")){
                var code=T022ProjectPolicy.Text(T022ProjectPolicy.Get(response,"error"),"code");
                if(code is "stale" or "invalid_request" or "conflict" or "not_found" or "unsupported") {pendingSave=default;blockedUnknown=false;projectReady=false;agentCurrent=false;status.Text="저장 거부: "+code+" · 재검토 필요";}
                else status.Text="저장 결과 미확인 · 동일 요청으로 재확인하세요.";return;
            }
            var pid=T022ProjectPolicy.Text(T022ProjectPolicy.Get(T022ProjectPolicy.Get(response,"data"),"project"),"id");
            if(pid.Length==0){status.Text="저장 결과 미확인 · 동일 요청으로 재확인하세요.";return;}
            if(await LoadProject(pid,ct)){pendingSave=default;status.Text="초안 저장 확인 · 실행되지 않음";}else status.Text="저장 조회 미확인 · 동일 요청으로 재확인하세요.";
        });}
        async Task SimulateAsync(){if(!simulate.IsEnabled)return;await Run(async ct=>{simCurrent=false;await LoadAgents(ct);if(!agentCurrent||!InputValid()||!BudgetValid()||(id!=null&&projectRevision!=revision)){status.Text="연결 또는 revision 변경 · 프로젝트 재검토 필요";return;}var data=await Read("budget.simulate",id,Payload(),ct);if(data.ValueKind!=JsonValueKind.Object)return;simulation=data.Clone();simCurrent=id==null||projectRevision==revision;official.Text="정책: "+T022ProjectPolicy.Display(data,"policy_mode")+" · 공식 사용량: "+T022ProjectPolicy.Display(data,"quota_state")+" · "+T022ProjectPolicy.Display(data,"quota_summary")+" · 조건: "+T022ProjectPolicy.Conditions(data)+" · 관측 요청: "+T022ProjectPolicy.Display(data,"observed_attempts")+" · 관측 토큰: "+T022ProjectPolicy.Display(data,"observed_tokens");status.Text="로컬 추정 / Host 조건 조회 완료 · 실제 AI 호출 없음";});}
        async Task<bool> SubmitControl(string action,object payload,CancellationToken ct){
            if(id==null||policyUncertain)return false;
            pendingControl=action=="queue.cancel"
                ?T022ProjectPolicy.Json(new{project_id=id,job_id=T022ProjectPolicy.Text(planSnapshot,"queue_job_id"),
                    attempt_id=T022ProjectPolicy.Text(planSnapshot,"attempt_id"),task_id=T022ProjectPolicy.Text(planSnapshot,"task_id"),expected_revision=revision,
                    request_id=Guid.NewGuid().ToString("N"),payload=new{plan_request_id=planRequestId}})
                :T022ProjectPolicy.Request(id,revision,payload,true);
            pendingControlAction=action;
            policyUncertain=true;simCurrent=false;policySnapshot=default;policyRevision=null;
            var response=await call(action,pendingControl,ct);ct.ThrowIfCancellationRequested();
            if(!T022ProjectPolicy.True(response,"ok")){
                status.Text="제어 요청: "+T022ProjectPolicy.Reason(T022ProjectPolicy.Text(T022ProjectPolicy.Get(response,"error"),"code","not_ready"));
                // Only an explicitly verified no-effect denial is definitive.
                if(T022ProjectPolicy.DefinitivePlanDenial(response)){pendingControl=default;pendingControlAction=null;policyUncertain=false;}
                return false;
            }
            var submittedId=T022ProjectPolicy.Text(pendingControl,"request_id");
            if(!await LoadProject(id,ct)||backendPendingControlId!=null||T022ProjectPolicy.Text(pendingControl,"request_id")!=submittedId)return false;
            pendingControl=default;pendingControlAction=null;policyUncertain=false;return true;
        }
        async Task RecoverControl(CancellationToken ct){
            if(!policyUncertain||pendingControlAction==null||id==null||!Cap("command.get"))return;
            var rid=T022ProjectPolicy.Text(pendingControl,"request_id");
            var action=pendingControlAction;
            var data=await Read("command.get",id,new{request_id=rid,action},ct);
            if(!T022ProjectPolicy.ControlReceiptMatches(data,id,action,rid))return;
            if(!await LoadProject(id,ct)||backendPendingControlId!=null||T022ProjectPolicy.Text(pendingControl,"request_id")!=rid)return;
            pendingControl=default;pendingControlAction=null;policyUncertain=false;simCurrent=false;
            status.Text="저장된 제어 명령 영수증 확인 · 자동 재실행 없음";
        }
        async Task RevokePolicyAsync(){
            if(!policyRevoke.IsEnabled||preparedPlanId==null)return;
            await Run(async ct=>{
                if(await SubmitControl("policy.revoke",new{plan_request_id=preparedPlanId},ct)){
                    await ReadPlanStatus(ct);
                    status.Text=preparedPlanId==null?"정책 철회 응답 확인 · 실행 조건 재검증 필요":"정책 철회 응답 확인 · 기존 요청 ID 보존, 재사용 금지 · 정산 상태 별도 확인";
                }
            });
        }
        async Task CancelPlanAsync(){
            if(!planCancel.IsEnabled||id==null||planRequestId==null)return;
            await Run(async ct=>{
                // Exact registered Planner journal identity from plan.get, never an
                // allocated ID by itself; backend independently checks scope and CAS.
                if(await SubmitControl("queue.cancel",new{plan_request_id=planRequestId,
                    job_id=T022ProjectPolicy.Text(planSnapshot,"queue_job_id"),
                    attempt_id=T022ProjectPolicy.Text(planSnapshot,"attempt_id")},ct)){
                    await ReadPlanStatus(ct);
                    status.Text="취소 요청 응답 확인 · 실제 종료/정산은 상태에서 확인";
                }
            });
        }
        async Task ReviewPolicyAsync(){
            if(!policyReview.IsEnabled)return;
            await Run(async ct=>{
                policySnapshot=default;policyRevision=null;simCurrent=false;
                var pid=id!;
                if(preparedPlanId==null){
                    // Preparation is an explicit command, never a side effect of simulation.
                    if(!await SubmitControl("policy.prepare",new{mode="manual_step_v1"},ct)||preparedPlanId==null){
                        status.Text="정책 준비 결과 미확인 · 자동 재요청 금지";return;
                    }
                }
                var review=await Read("policy.review",pid,new{plan_request_id=preparedPlanId},ct);
                if(review.ValueKind!=JsonValueKind.Object)return;
                policySnapshot=review.Clone();policyRevision=revision;
                official.Text="정책 검토: "+T022ProjectPolicy.Conditions(review)+" · 요청/시간 한도: "+
                    T022ProjectPolicy.Display(T022ProjectPolicy.Get(review,"limits"),"requests")+"회 / "+
                    T022ProjectPolicy.Display(T022ProjectPolicy.Get(review,"limits"),"time_seconds")+"초";
                status.Text="정책 검토 완료 · AI 실행 없음 · 별도 승인 필요";
            });
        }
        async Task ApprovePolicyAsync(){
            if(!policyApprove.IsEnabled)return;
            await Run(async ct=>{
                // The private Host approval broker owns the actual consent dialog and proof.
                // No approval boolean, proof or grant travels in the UI request.
                var review=policySnapshot;
                var ok=await SubmitControl("policy.approve",new{
                    plan_request_id=preparedPlanId,mode=T022ProjectPolicy.Text(review,"mode"),
                    limits=T022ProjectPolicy.Get(review,"limits"),expires_at=T022ProjectPolicy.Number(review,"expires_at"),
                    review_sha256=T022ProjectPolicy.Text(review,"review_sha256"),
                    ledger_revision=T022ProjectPolicy.Number(review,"ledger_revision")},ct);
                policySnapshot=default;policyRevision=null;
                if(!ok){
                    status.Text="정책 승인 결과 미확인 · 재조회 필요 · 실행 금지";return;
                }
                policyUncertain=false;status.Text="정책 승인 응답 확인 · 공급자 실행 조건을 다시 조회하세요.";
            });
        }
        async Task ReadPlanStatus(CancellationToken ct){
            planSnapshot=default;
            if(id==null||planRequestId==null||!Cap("plan.get"))return;
            var data=await Read("plan.get",id,new{plan_request_id=planRequestId},ct);
            if((storedPlanRequestId!=null&&storedPlanRequestId!=planRequestId)||!T022ProjectPolicy.PlanStatusMatches(data,id,planRequestId)){
                status.Text="계획 상태/요청 ID 미확인 · 중복 실행 금지";return;
            }
            planSnapshot=data.Clone();
            var state=T022ProjectPolicy.Text(data,"state");
            var usage=T022ProjectPolicy.Get(data,"usage");
            planState.Text="계획 요청: "+state+" · 시도: "+T022ProjectPolicy.Display(data,"attempt_id")+
                " · 요청 모델: "+T022ProjectPolicy.Display(data,"requested_model")+" · 실제 모델: "+T022ProjectPolicy.Display(data,"actual_model")+
                " · 관측 토큰: "+T022ProjectPolicy.Display(usage,"observed_tokens")+" · 사용량 ID: "+T022ProjectPolicy.Display(data,"usage_id")+
                " · 공급자 관측 요청: "+T022ProjectPolicy.Display(usage,"observed_requests")+
                " · 공급자 관측 시간(초): "+T022ProjectPolicy.Display(usage,"observed_time_seconds")+
                " · 로컬 레지스트리 호출: "+T022ProjectPolicy.Display(data,"local_registry_invocations")+
                " · 로컬 레지스트리 시간(ns, 공급자 시간 아님): "+T022ProjectPolicy.Display(data,"local_registry_elapsed_ns")+
                " · 계획 SHA: "+T022ProjectPolicy.Display(data,"plan_sha")+
                " · "+T022ProjectPolicy.Conditions(data);
            status.Text=state=="completed"?"계획 완료 상태 조회 · 저장된 그래프 확인 필요":"계획 상태 조회 · 자동 재요청 없음";
            if(storedPlanRequestId==planRequestId&&(state is "queued" or "running" or "cancel_requested" or "failed" or "cancelled"))planUncertain=false;
            if(graphId==null&&persistedState=="draft"&&(state is "failed" or "cancelled")&&
                storedPlanRequestId==null&&preparedPlanId==null&&T022ProjectPolicy.True(data,"no_effect_verified")&&T022ProjectPolicy.True(data,"retry_allowed")){
                planRequestId=storedPlanRequestId=null;pendingPlan=default;planUncertain=false;blockedUnknown=false;simCurrent=false;
                status.Text="실행 효과 없음 확인 · 새 승인 전 조건 재검증 필요";return;
            }
            if(state=="completed"&&graphId!=null&&T022ProjectPolicy.Text(data,"graph_id")==graphId){
                planUncertain=false;blockedUnknown=false;pendingPlan=default;
            }
        }
        async Task RequestAsync(){
            if(!request.IsEnabled||busy)return;
            var prepared=PolicyDomain()
                ?T022ProjectPolicy.Json(new{project_id=id,expected_revision=revision,request_id=preparedPlanId,payload=new{intent="request_plan"}})
                :T022ProjectPolicy.Request(id,revision,new{intent="request_plan"},true);
            var planner=Selected("planner").Single();
            var message="프로젝트: "+name.Text+"\nPlanner: "+AgentLabel(planner)+"\n실제 AI 요청 1회 · 개발 실행은 별도 승인합니다. 계속하시겠습니까?";
            if(!PolicyRoutePresent()&&!confirm(message,"계획 요청"))return;
            if(!request.IsEnabled||busy||T022ProjectPolicy.Text(prepared,"project_id")!=id||
                T022ProjectPolicy.Number(prepared,"expected_revision")!=revision)return;
            await Run(async ct=>{
                // One immutable request; response loss or navigation never resubmits.
                pendingPlan=prepared;
                planRequestId=T022ProjectPolicy.Text(pendingPlan,"request_id");
                blockedUnknown=true;planUncertain=true;simCurrent=false;
                var response=await call("plan.request",pendingPlan,ct);
                ct.ThrowIfCancellationRequested();
                if(!T022ProjectPolicy.True(response,"ok")){
                    var error=T022ProjectPolicy.Get(response,"error");
                    status.Text="계획 요청: "+T022ProjectPolicy.Reason(T022ProjectPolicy.Text(error,"code","unknown"));
                    if(T022ProjectPolicy.DefinitivePlanDenial(response)){
                        pendingPlan=default;planRequestId=storedPlanRequestId=null;planUncertain=false;blockedUnknown=false;projectReady=false;agentCurrent=false;
                    }else status.Text+=" · 결과 미확인, 중복 요청 금지";
                    return;
                }
                var pid=id!;
                if(await LoadProject(pid,ct)){
                    await ReadPlanStatus(ct);
                    if(graphId!=null&&!planUncertain){
                        status.Text="계획 저장 확인 · 그래프에서 검토/실행 승인 필요";
                        if(Root.IsVisible||w.testing)navigate("project-graph",pid);
                    }else{
                        blockedUnknown=true;
                        status.Text="계획 요청 등록 응답 수신 · 진행 상태/대기열에서 확인";
                    }
                }else status.Text="계획 결과 미확인 · 재조회 필요";
            });
        }
        Task GoAsync(string route){if(id!=null&&!dirty&&(route=="project-graph"?graph.IsEnabled:git.IsEnabled))navigate(route,id);return Task.CompletedTask;}
    }
}
