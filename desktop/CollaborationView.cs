using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly CollaborationStore collaborationStore=new();
    CollaborationStore.Plan? collaboration;
    readonly ComboBox writerPicker=new(),reviewerPicker=new(),collaborationMode=new();
    readonly TextBox attemptBudget=new(),tokenBudget=new(),writerRates=new(),reviewerRates=new(),estimateBudget=new();
    readonly TextBlock recommendation=new();
    readonly Button recommendAgents=new(),reviewPatch=new(),generatePatch=new(),prepareCandidate=new(),mergeCandidate=new(),repairCandidate=new();
    string candidateRepo="",candidatePath="",candidateBase="",candidateReport="";
    readonly TextBlock patchResult=new();
    readonly TextBox collaborationRequest=new(),collaborationOutput=new();
    readonly TextBlock collaborationState=new();
    readonly Button collaborationNew=new(),collaborationOpen=new(),collaborationNext=new(),collaborationCancel=new();
    bool collaborationActive;
    string collaborationChoicesKey="";
    FrameworkElement BuildCollaboration(){
        collaborationMode.ItemsSource=new[]{"순차 교차 검수","독립 작업 분할 (DAG)","AI 동적 작업 그래프"};collaborationMode.SelectedIndex=0;
        StyleBox(attemptBudget);attemptBudget.Text="6";attemptBudget.MaxLength=2;
        StyleBox(tokenBudget);tokenBudget.Text="0";tokenBudget.MaxLength=7;
        foreach(var box in new[]{writerRates,reviewerRates,estimateBudget}){StyleBox(box);box.MaxLength=32;}
        recommendation.TextWrapping=TextWrapping.Wrap;recommendation.Foreground=B("muted");
        StyleButton(generatePatch,"AI 코드 수정 패치 생성");generatePatch.Click+=async(_,_)=>await GeneratePatch();
        StyleButton(reviewPatch,"Git 수정 후보 검토");reviewPatch.Click+=async(_,_)=>await ReviewPatch();
        StyleButton(prepareCandidate,"격리 빌드·테스트 준비");prepareCandidate.Click+=async(_,_)=>await PrepareCandidate();
        StyleButton(mergeCandidate,"검증 결과·최종 AI 검수·병합");mergeCandidate.Click+=async(_,_)=>await MergeCandidate();
        StyleButton(repairCandidate,"실패 로그 수정 요청 복원");repairCandidate.Click+=(_,_)=>RepairCandidate();
        patchResult.TextWrapping=TextWrapping.Wrap;patchResult.Foreground=B("muted");
        StyleButton(recommendAgents,"연결·쿼터 상태 기준 추천");recommendAgents.Click+=(_,_)=>RecommendCollaboration();
        StyleBox(collaborationRequest,true);collaborationRequest.Height=100;collaborationRequest.MaxLength=2500;
        StyleBox(collaborationOutput,true);collaborationOutput.Height=260;collaborationOutput.IsReadOnly=true;
        StyleButton(collaborationNew,"새 협업 계획",true);collaborationNew.Click+=async(_,_)=>{if(collaborationMode.SelectedIndex==2)await NewDynamicCollaboration();else NewCollaboration();};
        StyleButton(collaborationOpen,"저장 협업 열기");collaborationOpen.Click+=(_,_)=>OpenCollaboration();
        StyleButton(collaborationNext,"다음 단계 확인 및 실행",true);collaborationNext.Click+=async(_,_)=>await NextCollaboration();
        StyleButton(collaborationCancel,"현재 단계 취소");collaborationCancel.Click+=async(_,_)=>await CancelTask();
        writerPicker.SelectionChanged+=(_,_)=>UpdateCollaborationControls();reviewerPicker.SelectionChanged+=(_,_)=>UpdateCollaborationControls();
        return Card(Scroll(Stack(Label("멀티 AI 협업",23),Label("작성 → 독립 교차 검수 → 최종 수정 · 단계별 승인",12,"muted"),
            Label("협업 방식"),collaborationMode,
            Label("작성 및 통합 AI"),writerPicker,Label("검수 / 독립 분석 AI (다른 공급자)"),reviewerPicker,
            recommendAgents,recommendation,Label("최대 요청 시도 횟수 (3~12)"),attemptBudget,
            Label("보고 토큰 기준 중단선 (0 = 미설정, 실제 상한 보장 아님)"),tokenBudget,
            Label("동적 모드의 선택적 비용 시뮬레이션 (USD/백만 토큰, 입력/출력 예: 2/8)",11,"muted"),writerRates,reviewerRates,
            Label("동적 모드 추정 예산 USD (비우면 미설정; 구독 실제 과금과 별개)",11,"muted"),estimateBudget,
            Label("요청 (최대 2,500자)"),collaborationRequest,
            Label("텍스트 중심 · 전송 내용 확인 · 파일 수정/자동 재시도 없음. 병렬 실행은 독립 작업의 ChatGPT + Antigravity 조합 및 토큰 중단선 미설정에 한함.",11,"muted"),
            collaborationNew,collaborationOpen,collaborationState,collaborationNext,collaborationCancel,collaborationOutput,
            Label("Git 변경 후보",16),Label("신뢰하는 깨끗한 Git 저장소에서만 사용. 원본 수정·병합·빌드 없음.",11,"muted"),generatePatch,reviewPatch,prepareCandidate,repairCandidate,mergeCandidate,patchResult,BuildT019DevelopmentInspector())));
    }
    List<AgentChoice> CollaborationChoices(){
        var list=new List<AgentChoice>();
        foreach(var id in LinkedIds()){
            if(!accounts.TryGetValue(id,out var account)||!catalogs.TryGetValue(id,out var items))continue;
            foreach(var item in items){
                var a=new AgentChoice(id,account,item.Id==""?null:item.Id,ProviderName(id)+" / "+item.Name);
                if(AgentReady(a))list.Add(a);
            }
        }
        return list;
    }
    void UpdateCollaborationControls(){
        if(!pages.ContainsKey("AI 협업"))return;
        var choices=CollaborationChoices();
        string key=string.Join("|",choices.Select(x=>x.Provider+"/"+x.Account+"/"+x.Model+"/"+x.Label));
        if(key!=collaborationChoicesKey){
            collaborationChoicesKey=key;var w=writerPicker.SelectedItem as AgentChoice;var r=reviewerPicker.SelectedItem as AgentChoice;
            writerPicker.ItemsSource=choices;reviewerPicker.ItemsSource=choices;
            writerPicker.SelectedItem=choices.FirstOrDefault(x=>x==w)??choices.FirstOrDefault();
            reviewerPicker.SelectedItem=choices.FirstOrDefault(x=>x==r)??choices.FirstOrDefault(x=>x.Provider!=(writerPicker.SelectedItem as AgentChoice)?.Provider);
        }
        bool ready=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy;
        writerPicker.IsEnabled=reviewerPicker.IsEnabled=collaborationRequest.IsEnabled=collaborationMode.IsEnabled=attemptBudget.IsEnabled=tokenBudget.IsEnabled=writerRates.IsEnabled=reviewerRates.IsEnabled=estimateBudget.IsEnabled=recommendAgents.IsEnabled=ready;
        collaborationNew.IsEnabled=ready&&writerPicker.SelectedItem is AgentChoice a&&reviewerPicker.SelectedItem is AgentChoice b&&a.Provider!=b.Provider;
        collaborationOpen.IsEnabled=reviewPatch.IsEnabled=generatePatch.IsEnabled=ready;prepareCandidate.IsEnabled=mergeCandidate.IsEnabled=ready&&candidatePath.Length>0;repairCandidate.IsEnabled=ready;collaborationCancel.IsEnabled=collaborationActive&&working;
        collaborationNext.IsEnabled=ready&&collaboration!=null&&CollaborationStore.Ready(collaboration).Length>0;
        if(collaboration==null)collaborationState.Text="연결된 다른 공급자 두 개를 선택하세요.";
        else collaborationState.Text=string.Join("  |  ",collaboration.Steps.Select(s=>s.Role+" ["+s.Status+"]"))+"\n남은 요청 시도 "+CollaborationStore.RemainingAttempts(collaboration)+"회 · 보고 토큰 "+CollaborationStore.Observed(collaboration)+(CollaborationStore.Unknown(collaboration)>0?" · 미확인 시도 "+CollaborationStore.Unknown(collaboration)+"회":"")+(collaboration.TokenBudget>0?" / 중단선 "+collaboration.TokenBudget:"")+(collaboration.EstimateBudgetUsd.HasValue?" · 추정 $"+CollaborationStore.EstimatedSpent(collaboration).ToString("0.######")+" / $"+collaboration.EstimateBudgetUsd:"")+(CollaborationStore.Next(collaboration)>=0&&!CollaborationStore.BudgetAllows(collaboration)?" · 예산 또는 미확인 사용량으로 중단":"");
    }
    static CollaborationStore.Agent Stored(AgentChoice a)=>new(a.Provider,a.Account,a.Model,a.Label);
    static AgentChoice Choice(CollaborationStore.Agent a)=>new(a.Provider,a.Account,a.Model,a.Label);
    void RenderCollaboration(){
        if(collaboration==null)return;
        collaborationOutput.Text=string.Join("\n\n",collaboration.Steps.Select(s=>s.Role+" · "+s.Agent.Label+" · "+s.Status+" · 시도 "+s.Attempts+"회"+(s.EstimatedUsd.HasValue?" · 요청당 추정 $"+s.EstimatedUsd.Value.ToString("0.######"):"")+(string.IsNullOrEmpty(s.UsageId)?"":" · 사용량 이력 "+s.UsageId)+"\n"+s.Text));
        UpdateCollaborationControls();
    }
    void NewCollaboration(){
        if(working||refreshing||bridge.Running||writerPicker.SelectedItem is not AgentChoice a||reviewerPicker.SelectedItem is not AgentChoice b)return;
        try{
            if(!int.TryParse(attemptBudget.Text,out int cap)||!long.TryParse(tokenBudget.Text,out long budget))throw new InvalidDataException("Budget");
            var next=CollaborationStore.Create(collaborationRequest.Text,Stored(a),Stored(b),collaborationMode.SelectedIndex==1?"split":"review",cap,budget);collaborationStore.Save(next);collaboration=next;RenderCollaboration();status.Text="협업 계획 저장 · AI 요청 없음";
        }catch(Exception){status.Text="서로 다른 공급자와 유효한 요청을 선택하세요.";}
    }
    static decimal ParseAmount(string value)=>decimal.Parse(value,System.Globalization.NumberStyles.AllowDecimalPoint,System.Globalization.CultureInfo.InvariantCulture);
    static CollaborationStore.Rate? ReadRate(string value){
        if(string.IsNullOrWhiteSpace(value))return null;
        var p=value.Split('/');if(p.Length!=2)throw new InvalidDataException("Rate");
        var r=new CollaborationStore.Rate(ParseAmount(p[0].Trim()),ParseAmount(p[1].Trim()));_ = CollaborationStore.Estimate(r,1,1);return r;
    }
    async Task NewDynamicCollaboration(){
        if(working||refreshing||bridge.Running||writerPicker.SelectedItem is not AgentChoice a||reviewerPicker.SelectedItem is not AgentChoice b||a.Provider==b.Provider)return;
        string request=collaborationRequest.Text;
        int cap;long tokenCap;decimal? money;CollaborationStore.Rate? wr,rr;
        string planner="Return only a JSON array (no markdown), 3 to 8 nodes in topological order, each {\"title\":\"short\",\"task\":\"specific instruction\",\"depends\":[zero-based earlier indices],\"role\":\"write|review|join\"}. At least one write, one review directly depending on a write, last node join depending transitively on all nodes. No tools or files. Task: "+System.Text.Json.JsonSerializer.Serialize(request);
        decimal estimate=0;
        try{
            cap=int.Parse(attemptBudget.Text);tokenCap=long.Parse(tokenBudget.Text);wr=ReadRate(writerRates.Text);rr=ReadRate(reviewerRates.Text);
            money=string.IsNullOrWhiteSpace(estimateBudget.Text)?null:ParseAmount(estimateBudget.Text);
            if(string.IsNullOrWhiteSpace(request)||request.Length>2500||cap<4||cap>12||tokenCap<0||tokenCap>1000000||money is <0 or >10000||planner.Length>8000)throw new InvalidDataException("Input");
            if(wr!=null)estimate=CollaborationStore.Estimate(wr,planner.Length,1000);
            if(money.HasValue&&(wr==null||rr==null||estimate+3*Math.Min(CollaborationStore.Estimate(wr,8000,1000),CollaborationStore.Estimate(rr,8000,1000))>money))throw new InvalidDataException("Budget");
        }catch(Exception){status.Text="동적 계획 입력/예산 확인 (최소 4회, 비용 예산 설정 시 두 모델 단가 필요)";return;}
        var preview=new TextBox{Text=planner,IsReadOnly=true,Height=250};StyleBox(preview,true);
        var dialog=new Window{Title="AI 작업 그래프 생성 승인",Owner=this,Width=620,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool approved=false;dialog.Content=Card(Stack(Label(a.Label,18),Label("요청 1회 사용. 단가는 사용자가 입력한 가정이며 실제 구독 과금이 아닙니다.",12,"muted"),preview,Btn("그래프 생성 요청 승인",()=>{approved=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(!approved||!AgentReady(a)||!AgentReady(b))return;
        string? folder=null;
        try{
            folder=Path.Combine(Path.GetTempPath(),"YongLink-plan-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
            SetBusy(true);using var c=new CancellationTokenSource();chatCancel=c;
            var result=await ExecuteAgent(a,planner,folder,x=>collaborationOutput.Text=x,c.Token);
            if(result.Status!="completed"||string.IsNullOrWhiteSpace(result.UsageId))throw new InvalidDataException("Planner failed");
            if(tokenCap>0&&(!result.TotalTokens.HasValue||result.TotalTokens.Value>=tokenCap))throw new InvalidDataException("Planning token budget");
            var next=CollaborationStore.CreateDynamic(request,result.Text,Stored(a),Stored(b),cap,tokenCap,wr,rr,money,estimate,1,result.TotalTokens);
            string graph=string.Join("\n\n",next.Steps.Select((s,i)=>i+" · "+s.Role+" · "+s.Agent.Label+" · 의존 "+string.Join(",",s.Depends!)+"\n"+s.Task));
            var review=new TextBox{Text=graph,IsReadOnly=true,Height=300};StyleBox(review,true);
            var confirm=new Window{Title="생성된 작업 그래프 검토",Owner=this,Width=650,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
            bool keep=false;confirm.Content=Card(Stack(Label("동적 계획 확인",18),Label("계획 생성만 완료. 실제 각 단계 실행은 별도 승인입니다.",12,"muted"),review,Btn("계획 저장",()=>{keep=true;confirm.Close();},true),Btn("취소",()=>confirm.Close())));confirm.ShowDialog();
            if(keep){collaborationStore.Save(next);collaboration=next;RenderCollaboration();status.Text="동적 그래프 저장 완료";}
            else status.Text="계획 저장 취소 · 생성 요청 이력 유지";
        }catch(Exception){status.Text="동적 그래프 생성/검증 실패 · 자동 재요청 없음";}
        finally{chatCancel=null;SetBusy(false);if(folder!=null)try{Directory.Delete(folder,false);}catch(Exception){}await History();}
    }
    void OpenCollaboration(){
        if(working||refreshing||bridge.Running)return;
        var plans=collaborationStore.List();if(plans.Count==0){status.Text="저장 협업 없음";return;}
        var list=new ListBox{ItemsSource=plans.Select(p=>p.Updated.ToLocalTime().ToString("MM-dd HH:mm")+" · "+p.Request[..Math.Min(45,p.Request.Length)]).ToList(),SelectedIndex=0,Height=200};
        var dialog=new Window{Title="저장 협업",Owner=this,Width=480,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        int index=-1;dialog.Content=Card(Stack(list,Btn("열기",()=>{index=list.SelectedIndex;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(index<0)return;
        try{collaboration=collaborationStore.Recover(plans[index]);collaborationRequest.Text=collaboration.Request;collaborationMode.SelectedIndex=collaboration.Mode=="dynamic"?2:collaboration.Mode=="split"?1:0;attemptBudget.Text=collaboration.MaxAttempts.ToString();tokenBudget.Text=collaboration.TokenBudget.ToString();RenderCollaboration();status.Text="저장 협업 복원 · 자동 실행 없음";}catch(Exception){status.Text="저장 협업 복원 실패";}
    }
    async Task GeneratePatch(){
        if(working||refreshing||bridge.Running||writerPicker.SelectedItem is not AgentChoice agent||!AgentReady(agent))return;
        var request=collaborationRequest.Text;
        if(string.IsNullOrWhiteSpace(request)){status.Text="수정 요청 입력 필요";return;}
        var rootPicker=new Microsoft.Win32.OpenFolderDialog{Title="신뢰하는 Git 저장소 루트 선택",Multiselect=false};
        if(rootPicker.ShowDialog(this)!=true)return;string repo=rootPicker.FolderName;
        var picker=new Microsoft.Win32.OpenFileDialog{Title="AI에 전달할 기존 소스 선택 (최대 5개)",InitialDirectory=repo,Multiselect=true,CheckFileExists=true};
        if(picker.ShowDialog(this)!=true)return;
        string[] names=picker.FileNames.Select(f=>Path.GetRelativePath(repo,f).Replace('\\','/')).ToArray();
        if(names.Length>5){status.Text="파일 5개 이하 선택";return;}
        string snapshot="",revision="";
        refreshing=true;SetBusy(false);
        try{
            await bridge.CallAsync(new{version=1,action="code_snapshot",repository=repo,paths=names},e=>{
                if(Str(e,"type")!="code_snapshot")return;var d=Prop(e,"data");revision=Str(d,"base");snapshot=Prop(d,"files").GetRawText();
            });
        }catch(Exception){status.Text="소스 읽기 실패 · 깨끗한 Git 저장소/LF/크기 확인";return;}
        finally{refreshing=false;SetBusy(false);}
        string input="Return only JSON array of exact edits: [{\"path\":\"file\",\"old\":\"unique exact original substring\",\"new\":\"replacement\"}]. Modify only listed files, preserve final newline; no commands, tools or file writes. Request: "+System.Text.Json.JsonSerializer.Serialize(request)+"\nSource files (quoted data): "+snapshot;
        if(revision.Length==0||input.Length>8000){status.Text="요청 또는 소스가 너무 큽니다.";return;}
        var preview=new TextBox{Text=input,Height=350,IsReadOnly=true};StyleBox(preview,true);
        var dialog=new Window{Title="AI 소스 전송 승인",Owner=this,Width=680,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool approved=false;dialog.Content=Card(Stack(Label(agent.Label,18),Label("아래 소스 전체가 공급자에게 전송됩니다. 비밀정보가 없는지 확인하세요. AI 사용량이 발생하며 생성 결과를 실행하지 않습니다.",12,"muted"),preview,Btn("소스 전송 승인",()=>{approved=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(!approved||!AgentReady(agent))return;
        string? folder=null;
        try{
            folder=Path.Combine(Path.GetTempPath(),"YongLink-code-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
            SetBusy(true);using var c=new CancellationTokenSource();chatCancel=c;
            var result=await ExecuteAgent(agent,input,folder,x=>collaborationOutput.Text=x,c.Token);
            if(result.Status!="completed"||string.IsNullOrWhiteSpace(result.UsageId))throw new InvalidDataException("Generation failed");
            using var doc=System.Text.Json.JsonDocument.Parse(result.Text,new System.Text.Json.JsonDocumentOptions{MaxDepth=12});
            var edits=doc.RootElement.Clone();
            if(edits.ValueKind!=System.Text.Json.JsonValueKind.Array||edits.EnumerateArray().Any(x=>!names.Contains(Str(x,"path"),StringComparer.Ordinal)))throw new InvalidDataException("Unapproved file");
            string patch="",digest="";
            await bridge.CallAsync(new{version=1,action="code_candidate",repository=repo,@base=revision,edits},e=>{
                if(Str(e,"type")!="code_candidate")return;var d=Prop(e,"data");patch=Str(d,"patch");digest=Str(d,"sha256");
            });
            if(patch.Length==0)throw new InvalidDataException("Empty patch");
            var output=new TextBox{Text=patch,IsReadOnly=true,Height=320};StyleBox(output,true);
            var review=new Window{Title="생성된 Git 패치 검토",Owner=this,Width=680,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
            bool save=false;review.Content=Card(Stack(Label("원본 미변경 · 실행하지 않음",18),output,Btn("패치 파일 저장",()=>{save=true;review.Close();},true),Btn("취소",()=>review.Close())));review.ShowDialog();
            if(save){
                var savePicker=new Microsoft.Win32.SaveFileDialog{Filter="Git patch (*.patch)|*.patch",FileName="YongLink-candidate.patch",OverwritePrompt=true};
                if(savePicker.ShowDialog(this)==true){File.WriteAllText(savePicker.FileName,patch,new System.Text.UTF8Encoding(false));patchResult.Text="패치 저장 · "+digest+"\nGit 수정 후보 검토로 적용할 수 있습니다.";}
            }
        }catch(Exception){status.Text="AI 수정 후보 검증 실패 · 자동 재실행 없음";}
        finally{chatCancel=null;SetBusy(false);if(folder!=null)try{Directory.Delete(folder,false);}catch(Exception){}await History();}
    }
    async Task ReviewPatch(){
        if(working||refreshing||bridge.Running)return;
        var picker=new Microsoft.Win32.OpenFileDialog{Title="검토할 텍스트 패치 선택",Filter="Git patch (*.patch;*.diff)|*.patch;*.diff",CheckFileExists=true,Multiselect=false};
        if(picker.ShowDialog(this)!=true)return;
        var rootPicker=new Microsoft.Win32.OpenFolderDialog{Title="신뢰하는 Git 저장소 루트 선택",Multiselect=false};
        if(rootPicker.ShowDialog(this)!=true)return;
        string path=picker.FileName,repo=rootPicker.FolderName,digest,content;
        try{
            if(new FileInfo(path).Length>256*1024)throw new InvalidDataException("Patch size");
            byte[] raw=File.ReadAllBytes(path);if(raw.Length>256*1024)throw new InvalidDataException("Patch size");
            digest=Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(raw)).ToLowerInvariant();content=new System.Text.UTF8Encoding(false,true).GetString(raw);
        }catch(Exception){patchResult.Text="패치 읽기 실패 또는 크기 제한";return;}
        var preview=new TextBox{Text=content,IsReadOnly=true,Height=320};StyleBox(preview,true);
        var dialog=new Window{Title="Git 변경 후보 승인",Owner=this,Width=680,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool approved=false;dialog.Content=Card(Stack(Label("별도 Worktree에만 적용",18),Label(repo,11),Label("신뢰하는 저장소인지 확인하세요. 기존 추적 텍스트 파일 수정만 허용합니다. 코드 실행·병합하지 않습니다. Git Worktree는 보안 샌드박스가 아닙니다.",12,"muted"),preview,Btn("이 패치 적용 승인",()=>{approved=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(!approved)return;
        refreshing=true;SetBusy(false);
        try{
            await bridge.CallAsync(new{version=1,action="worktree_review",repository=repo,patch=path,sha256=digest,approved=true},e=>{
                if(Str(e,"type")!="worktree_review")return;var d=Prop(e,"data");
                candidateRepo=repo;candidatePath=Str(d,"candidate");candidateBase=Str(d,"base");candidateReport="";
                patchResult.Text="검토 후보: "+Str(d,"candidate")+"\n기준 커밋: "+Str(d,"base")+"\n파일: "+string.Join(", ",Arr(Prop(d,"files")).Select(x=>x.GetString()))+"\n빌드/테스트 미실행 · 원본 병합 없음";
            });
        }catch(Exception){patchResult.Text="후보 적용 실패 · 저장소 변경/패치 충돌/권한 확인";}
        finally{refreshing=false;SetBusy(false);}
    }
    // Quota signals are advisory, not equivalent units or independent balances.
    static (int Rank,string Reason) QuotaSignal(System.Text.Json.JsonElement q,DateTimeOffset now){
        string st=Str(q,"status");var snap=Prop(q,"snapshot");
        if((st!="fresh"&&st!="cached")||!DateTimeOffset.TryParse(Str(snap,"observed_at"),out var at)||at>now.AddMinutes(1)||now-at>TimeSpan.FromMinutes(5))return (1,"쿼터 미확인/오래됨");
        var buckets=Arr(Prop(snap,"buckets")).ToArray();
        if(buckets.Length==0)return (1,"쿼터 미확인");
        var values=new List<double>();
        foreach(var b in buckets){
            var value=Prop(b,"remaining");
            if(value.ValueKind!=System.Text.Json.JsonValueKind.Number||!value.TryGetDouble(out double v)||!double.IsFinite(v)||v<0||v>100)return (1,"일부 쿼터 미확인");
            if(DateTimeOffset.TryParse(Str(b,"reset_at"),out var reset)&&reset<=now)return (1,"리셋 후 재조회 필요");
            values.Add(v);
        }
        double minimum=values.Min();
        return minimum<=10?(2,"보고 잔여량 낮음 (최저 구간 "+minimum.ToString("0.#")+"%)"):(0,"최근 공식 쿼터 관측값 있음");
    }
    void RecommendCollaboration(){
        if(working||refreshing||bridge.Running)return;
        var choices=CollaborationChoices();var now=DateTimeOffset.UtcNow;
        var distinct=choices.GroupBy(x=>x.Provider).Select(g=>g.First()).Select(a=>(Agent:a,Signal:QuotaSignal(quotas.GetValueOrDefault(a.Provider),now))).OrderBy(x=>x.Signal.Rank).ToArray();
        if(distinct.Length<2){recommendation.Text="실행 가능한 서로 다른 공급자 2개 필요";return;}
        var w=distinct[0];var r=distinct[1];
        writerPicker.SelectedItem=choices.First(x=>x==w.Agent);reviewerPicker.SelectedItem=choices.First(x=>x==r.Agent);
        recommendation.Text=w.Agent.Label+" · "+w.Signal.Reason+" / "+r.Agent.Label+" · "+r.Signal.Reason+"\n추천은 최근 관측/낮은 잔여량 신호만 사용. 구독 간 잔여량·비용 비교 및 공유 한도 합산 없음. 직접 모델을 바꿀 수 있습니다.";
    }
    static bool ParallelAllowed(CollaborationStore.Plan p,int[] ready){
        if(p.Mode is not ("split" or "dynamic")||p.TokenBudget>0||p.EstimateBudgetUsd.HasValue||ready.Length!=2||CollaborationStore.RemainingAttempts(p)<2)return false;
        var providers=ready.Select(i=>p.Steps[i].Agent.Provider).ToHashSet();
        return providers.SetEquals(new[]{"chatgpt","antigravity-cli"});
    }
    static void CollaborationPolicySelfTest(){
        var a=new CollaborationStore.Agent("chatgpt","fixture-a","fixture","A");var b=new CollaborationStore.Agent("antigravity-cli","fixture-b","fixture","B");
        var p=CollaborationStore.Create("fixture",a,b,"split",3);
        if(!ParallelAllowed(p,CollaborationStore.Ready(p)))throw new Exception("parallel pair");
        if(ParallelAllowed(p with{TokenBudget=50},new[]{0,1})||ParallelAllowed(p with{Mode="review"},new[]{0,1}))throw new Exception("parallel restrictions");
        var shared=CollaborationStore.Create("fixture",a,b with{Provider="codex"},"split");
        if(ParallelAllowed(shared,new[]{0,1}))throw new Exception("shared OpenAI quota restriction");
        var now=DateTimeOffset.UtcNow;
        System.Text.Json.JsonElement Make(double remaining,DateTimeOffset observed,DateTimeOffset reset)=>System.Text.Json.JsonSerializer.SerializeToElement(new{status="fresh",snapshot=new{observed_at=observed.ToString("O"),buckets=new[]{new{remaining,reset_at=reset.ToString("O")}}}});
        if(QuotaSignal(Make(5,now,now.AddHours(1)),now).Rank!=2||QuotaSignal(Make(70,now,now.AddHours(1)),now).Rank!=0||QuotaSignal(Make(70,now.AddMinutes(-10),now.AddHours(1)),now).Rank!=1||QuotaSignal(Make(70,now,now.AddSeconds(-1)),now).Rank!=1||QuotaSignal(default,now).Rank!=1)throw new Exception("quota advisory");
    }
    async Task NextCollaboration(string? mobileDigest=null){
        if(working||refreshing||bridge.Running||collaboration==null)return;
        var ready=CollaborationStore.Ready(collaboration);if(ready.Length==0)return;
        int[] indices=ParallelAllowed(collaboration,ready)?ready:new[]{ready[0]};
        var steps=indices.Select(i=>(Index:i,Step:collaboration.Steps[i],Agent:Choice(collaboration.Steps[i].Agent))).ToArray();
        if(steps.Any(s=>!AgentReady(s.Agent))){status.Text="계획에 저장된 동일 공급자·계정·모델 연결 필요";return;}
        string[] payloads;
        try{payloads=indices.Select(i=>CollaborationStore.Prompt(collaboration,i)).ToArray();}catch(Exception){status.Text="전달 문맥 초과 또는 중단 상태 · 계획 확인";return;}
        if(mobileDigest!=null){
            if(!MobileIdle()||CollaborationDigest(collaboration,indices,payloads)!=mobileDigest||steps.Any(s=>!AgentReady(s.Agent)))return;
        }else{
        var preview=new TextBox{Text=string.Join("\n\n==========\n",steps.Select((s,k)=>s.Step.Role+" · "+s.Agent.Label+"\n"+payloads[k])),IsReadOnly=true,Height=300};StyleBox(preview,true);
        var dialog=new Window{Title="협업 전송 승인",Owner=this,Width=620,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("background"),Foreground=B("text"),ShowInTaskbar=false};
        bool approved=false;dialog.Content=Card(Stack(Label(indices.Length==2?"독립 단계 2개 병렬 실행":"협업 단계 실행",18),Label("아래 전체 텍스트가 표시된 공급자에게 전송됩니다. 사용량 발생 가능. 실패 후 재실행은 새 요청입니다. 토큰 중단선은 응답 후 관측 기준이며 절대 상한이 아닙니다.",12,"muted"),preview,Btn("표시된 요청 전송 승인",()=>{approved=true;dialog.Close();},true),Btn("취소",()=>dialog.Close())));dialog.ShowDialog();
        if(!approved||steps.Any(s=>!AgentReady(s.Agent)))return;
        }
        var stream=new Dictionary<int,string>();
        try{
            collaboration=collaborationStore.BeginBatch(collaboration,indices);
            collaborationActive=true;SetBusy(true);RenderCollaboration();
            using var c=new CancellationTokenSource();chatCancel=c;
            async Task RunOne(int k){
                var s=steps[k];string? folder=null;AgentResult result=new("interrupted","",null);
                try{
                    folder=Path.Combine(Path.GetTempPath(),"YongLink-collab-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
                    result=await ExecuteAgent(s.Agent,payloads[k],folder,x=>{
                        stream[s.Index]=x;
                        collaborationOutput.Text=string.Join("\n\n",steps.Select(v=>v.Step.Role+" · "+v.Agent.Label+"\n"+stream.GetValueOrDefault(v.Index,"응답 대기 중")));collaborationOutput.ScrollToEnd();
                    },c.Token);
                }catch(Exception){status.Text="협업 단계 실패 · 자동 재시도 없음";}
                finally{
                    try{if(collaboration!=null&&collaboration.Steps[s.Index].Status=="running")collaboration=collaborationStore.Finish(collaboration,s.Index,result.Status,result.Text,result.UsageId,result.TotalTokens);}catch(Exception){status.Text="협업 결과 저장 실패 · 중단 상태 확인";}
                    if(folder!=null)try{Directory.Delete(folder,false);}catch(IOException){}catch(UnauthorizedAccessException){}
                }
            }
            await Task.WhenAll(Enumerable.Range(0,steps.Length).Select(RunOne));
        }catch(Exception){status.Text="협업 실행 실패 · 저장 계획 확인";}
        finally{chatCancel=null;collaborationActive=false;SetBusy(false);RenderCollaboration();await History();}
    }
}
