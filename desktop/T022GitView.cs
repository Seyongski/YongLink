using System;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;
using static YongLink.T022GraphModel;
using static YongLink.T022GitPolicy;

namespace YongLink;

internal sealed partial class MainWindow
{
    private FrameworkElement BuildT022GitView(Func<string,JsonElement,CancellationToken,Task<JsonElement>> call,Action<string,string?> navigate)
    {
        var root=new StackPanel{Background=B("background"),Margin=new Thickness(12)};
        var info=Label("프로젝트 변경 후보 조회 대기",12,"muted");
        var summary=Label("",13);
        var metrics=new WrapPanel();var metricValues=new System.Collections.Generic.List<TextBlock>();
        foreach(var name in new[]{"변경 후보","개별 검증","통합 후보"}){var v=Label("미확인",18);metricValues.Add(v);var tile=Card(Stack(Label(name,12,"muted"),v));tile.MinWidth=115;tile.Margin=new Thickness(0,0,8,8);metrics.Children.Add(tile);}
        var list=new ListBox{Height=155,Background=B("surface"),Foreground=B("text"),BorderBrush=B("border")};
        VirtualizingStackPanel.SetIsVirtualizing(list,true);VirtualizingStackPanel.SetVirtualizationMode(list,VirtualizationMode.Recycling);
        AutomationProperties.SetName(list,"Git 변경 후보 목록");
        var details=new TextBox{IsReadOnly=true,Height=175,IsUndoEnabled=false};
        var diff=new TextBox{IsReadOnly=true,Height=235,IsUndoEnabled=false,TextWrapping=TextWrapping.NoWrap};
        StyleBox(details,true);StyleBox(diff,true);diff.TextWrapping=TextWrapping.NoWrap;diff.HorizontalScrollBarVisibility=ScrollBarVisibility.Auto;
        AutomationProperties.SetName(details,"후보 SHA 및 검증 증거");AutomationProperties.SetName(diff,"선택 가능한 변경 Diff");
        string? project=null,selected=null;
        string baseBranch="",projectBase="";
        JsonElement[] candidates=Array.Empty<JsonElement>();
        JsonElement current=default,caps=default;
        long revision=-1;
        CancellationTokenSource? active=null;
        bool busy=false,resetting=false;
        var toolbar=new WrapPanel();
        var refresh=new Button();var graph=new Button();var settings=new Button();
        var approve=new Button();var reject=new Button();var test=new Button();var repair=new Button();var merge=new Button();var task=new Button();
        var actions=new WrapPanel();
        StyleButton(refresh,"새로고침");StyleButton(graph,"개발 그래프");StyleButton(settings,"프로젝트 설정");
        StyleButton(approve,"검수 승인 요청");StyleButton(reject,"검수 거절");StyleButton(test,"격리 테스트 요청");StyleButton(repair,"수정 요청");StyleButton(merge,"최종 병합 미리보기 / 승인",true);StyleButton(task,"작업 상세");
        refresh.Click+=async(_,_)=>await Load();graph.Click+=(_,_)=>navigate("project-graph",project);settings.Click+=(_,_)=>navigate("project-settings",project);
        approve.Click+=async(_,_)=>await Command("candidate.review","approve");
        reject.Click+=async(_,_)=>await Command("candidate.review","reject");
        test.Click+=async(_,_)=>await Command("candidate.test","test");
        repair.Click+=async(_,_)=>await Command("candidate.repair","repair");
        merge.Click+=async(_,_)=>await Merge();task.Click+=async(_,_)=>await GoTask();
        foreach(var b in new[]{refresh,graph,settings,task}){b.Margin=new Thickness(0,0,6,6);toolbar.Children.Add(b);}
        foreach(var b in new[]{approve,reject,test,repair,merge}){b.Margin=new Thickness(0,0,6,6);actions.Children.Add(b);}
        root.Children.Add(Label("Git 변경 후보",22));root.Children.Add(toolbar);root.Children.Add(info);root.Children.Add(summary);root.Children.Add(metrics);
        root.Children.Add(Label("작업별 후보 · 리뷰 / 테스트",16));root.Children.Add(list);
        root.Children.Add(Label("선택 후보 · 변경 파일 / 기준 SHA / 증거",16));root.Children.Add(details);root.Children.Add(actions);
        root.Children.Add(Label("Diff 미리보기 (최대 32,768자)",16));root.Children.Add(diff);
        root.Children.Add(Label("Worktree는 보안 샌드박스가 아닙니다. 실제 격리, 개별 및 통합 검증, 최신 기준/증거와 사용자 최종 승인이 필요합니다. 자동 병합 / Push 없음.",12,"muted"));
        void Buttons(){
            var ready=!busy&&root.IsLoaded&&active!=null&&Identity(current)&&revision>=0;
            refresh.IsEnabled=!busy;list.IsEnabled=!busy;
            graph.IsEnabled=settings.IsEnabled=!busy&&project!=null;
            task.IsEnabled=ready;
            approve.IsEnabled=reject.IsEnabled=ready&&Allowed(current,caps,"candidate.review")&&CompleteDiff(current);
            test.IsEnabled=ready&&TestReady(current,caps)&&CompleteDiff(current);
            repair.IsEnabled=ready&&Allowed(current,caps,"candidate.repair");
            merge.IsEnabled=ready&&PreviewReady(current,caps)&&Allowed(current,caps,"candidate.merge_approve")&&SafeBranch(baseBranch)&&S(current,"base_sha")==projectBase;
            foreach(var button in new[]{approve,reject,test,repair,merge,task})button.Opacity=button.IsEnabled?1:0.55;
        }
        void Clear(){current=default;caps=default;revision=-1;details.Text="";diff.Text="";Buttons();}
        void Show(){
            var c=current;
            var failure=Display(c,"failure_summary");if(failure.Length>4096)failure=failure.Substring(0,4096)+" [부분 표시]";
            details.Text="후보: "+Display(c,"candidate_id")+" · 작업: "+Display(c,"task_id")+"\nBase: "+Display(c,"base_sha")+"\nDiff SHA256: "+Display(c,"diff_sha")+
                "\n경로: "+Display(c,"workspace")+"\n변경 파일: "+string.Join(", ",Strings(c,"files"))+
                "\n리뷰: "+Display(c,"review_state")+" · 테스트: "+Display(c,"test_state")+
                "\nReceipt: "+Display(c,"receipt_id")+" · 격리 환경: "+Display(c,"validation_environment")+
                "\n통합 검증: "+(True(c,"integration_verified")?"확인됨":"미확인/미통과")+" · 최신 증거: "+(Evidence(c)?"확인됨":"미확인/불일치")+
                "\n상태: "+Display(c,"state")+" · "+Display(c,"reason")+"\n실패 요약: "+failure;
            diff.Text=DiffText(c);
            info.Text="후보 조회 완료 · "+(PreviewReady(c,caps)&&SafeBranch(baseBranch)&&S(c,"base_sha")==projectBase?"병합 미리보기 검토 가능":"병합 차단: 격리 / 통합 검증 / 최신 증거 / 전체 diff / 권한 확인 필요");
        }
        bool Alive(CancellationTokenSource c)=>ReferenceEquals(active,c)&&!c.IsCancellationRequested;
        async Task Load(){
            if(busy||active==null||!root.IsLoaded)return;
            var c=active;var priorProject=project;busy=true;project=null;baseBranch=projectBase="";Clear();summary.Text="";foreach(var v in metricValues)v.Text="미확인";resetting=true;list.ItemsSource=null;resetting=false;
            try{
                var p=await call("project.get",Request(new{}),c.Token);
                if(!Alive(c))return;if(!Ok(p)){info.Text=Error(p);return;}
                var pd=Get(p,"data");var pr=Get(pd,"project");if(pr.ValueKind!=JsonValueKind.Object)pr=pd;
                var id=S(pr,"id");if(id.Length==0){project=null;info.Text="선택 프로젝트 없음";return;}
                if(priorProject!=id)selected=null;project=id;baseBranch=S(pr,"base_branch");projectBase=S(pr,"base_sha");
                var r=await call("candidate.list",Request(new{project_id=id}),c.Token);
                if(!Alive(c))return;if(!Ok(r)){info.Text=Error(r);return;}
                var data=Get(r,"data");
                if(S(data,"project_id")!=id||Get(data,"candidates").ValueKind!=JsonValueKind.Array){info.Text="후보 목록 계약 미확인";return;}
                candidates=Rows(data,"candidates").Select(x=>x.Clone()).ToArray();
                if(candidates.Any(x=>!Identity(x))||candidates.Select(x=>S(x,"candidate_id")).Distinct(StringComparer.Ordinal).Count()!=candidates.Length){info.Text="후보 identity 누락/중복 · 표시 차단";return;}
                summary.Text=Display(pr,"name")+" · 저장 상태";metricValues[0].Text=candidates.Length.ToString();metricValues[1].Text=candidates.Count(x=>S(x,"review_state")=="passed"&&S(x,"test_state")=="passed")+" / "+candidates.Length;metricValues[2].Text=Display(data,"integration_state");
                resetting=true;
                list.ItemsSource=candidates.Select(x=>Display(x,"task_id")+" · "+Display(x,"candidate_id")+" · "+Rows(x,"files").Length+" 파일 · "+Display(x,"review_state")+" / "+Display(x,"test_state")).ToArray();
                int index=Array.FindIndex(candidates,x=>S(x,"candidate_id")==selected);
                list.SelectedIndex=index>=0?index:(candidates.Length>0?0:-1);resetting=false;
                if(list.SelectedIndex>=0)await Fetch(c,candidates[list.SelectedIndex]);else info.Text="저장된 후보 없음";
            }catch(OperationCanceledException){}catch(Exception){if(Alive(c))info.Text="후보 목록 조회 실패";}
            finally{if(Alive(c)){resetting=false;busy=false;Buttons();}}
        }
        async Task Fetch(CancellationTokenSource c,JsonElement row){
            selected=S(row,"candidate_id");Clear();
            var r=await call("candidate.get",Request(new{project_id=project,candidate_id=selected,task_id=S(row,"task_id")}),c.Token);
            if(!Alive(c))return;if(!Ok(r)){info.Text=Error(r);return;}
            var d=Get(r,"data");
            if(S(d,"project_id")!=project||!Same(row,d)){info.Text="후보 변경 또는 identity 불일치 · 새로고침 필요";return;}
            current=d.Clone();caps=Get(r,"capabilities").ValueKind==JsonValueKind.Object?Get(r,"capabilities").Clone():default;revision=T022GraphModel.Number(r,"revision")??-1;Show();
        }
        list.SelectionChanged+=async(_,_)=>{
            if(resetting||busy||active==null)return;
            if(list.SelectedIndex<0){selected=null;Clear();return;}
            var c=active;busy=true;Buttons();
            try{await Fetch(c,candidates[list.SelectedIndex]);}
            catch(OperationCanceledException){}catch(Exception){if(Alive(c))info.Text="후보 상세 조회 실패";}
            finally{if(Alive(c)){busy=false;Buttons();}}
        };
        object IdentityPayload(JsonElement c,string decision)=>new{decision,base_sha=S(c,"base_sha"),diff_sha=S(c,"diff_sha"),receipt_id=S(c,"receipt_id")};
        bool Confirm(string title,string message,string caption){
            var w=new Window{Title=title,Owner=this,Width=610,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,ShowInTaskbar=false,Background=B("background"),Foreground=B("text")};
            var panel=new StackPanel();
            panel.Children.Add(Label(message,13));
            if(title=="최종 로컬 병합 승인"){var exact=new TextBox{Text=DiffText(current),Height=190,IsReadOnly=true};StyleBox(exact,true);panel.Children.Add(exact);}
            var check=new CheckBox{Content="대상과 변경 내용, 요청 효과를 확인했습니다.",Foreground=B("text"),Margin=new Thickness(0,8,0,8)};
            bool accepted=false;var yes=Btn(caption,()=>{accepted=true;w.Close();},true);yes.IsEnabled=false;yes.IsDefault=false;
            var no=Btn("취소",()=>w.Close());no.IsCancel=true;
            check.Checked+=(_,_)=>yes.IsEnabled=true;check.Unchecked+=(_,_)=>yes.IsEnabled=false;
            panel.Children.Add(check);panel.Children.Add(yes);panel.Children.Add(no);w.Content=Card(panel);w.ShowDialog();return accepted;
        }
        string Describe(JsonElement c)=>"후보 "+S(c,"candidate_id")+"\nBase "+S(c,"base_sha")+"\nDiff "+S(c,"diff_sha")+"\nReceipt "+Display(c,"receipt_id");
        async Task Command(string action,string decision){
            if(busy||active==null||!Allowed(current,caps,action)||revision<0)return;
            if(action=="candidate.test"&&(!TestReady(current,caps)||!CompleteDiff(current)))return;
            if(action=="candidate.review"&&!CompleteDiff(current))return;
            var c=active;var snapshot=current;var rev=revision;
            if(!Confirm("변경 후보 요청",Describe(snapshot)+"\n요청: "+action+" / "+decision+"\n실제 실행은 백엔드 권한 및 예산 확인이 필요합니다.","요청 승인"))return;
            if(!Alive(c)||busy||rev!=revision||!Same(snapshot,current))return;
            busy=true;Buttons();
            string resultMessage="요청 결과 미확인";
            try{
                var r=await call(action,Request(new{project_id=project,task_id=S(snapshot,"task_id"),candidate_id=S(snapshot,"candidate_id"),expected_revision=rev,request_id=Guid.NewGuid().ToString("N"),payload=IdentityPayload(snapshot,decision)}),c.Token);
                if(Alive(c))resultMessage=Ok(r)?"요청 응답 확인 · 새 저장 상태 조회":Error(r);
            }catch(OperationCanceledException){}catch(Exception){resultMessage="요청 실패/결과 미확인 · 자동 재시도 없음";}
            finally{if(Alive(c)){busy=false;Clear();}}
            if(Alive(c)){await Load();if(Alive(c))info.Text=resultMessage+" · "+info.Text;}
        }
        async Task Merge(){
            if(busy||active==null||revision<0||!PreviewReady(current,caps)||!Allowed(current,caps,"candidate.merge_approve")||!SafeBranch(baseBranch)||S(current,"base_sha")!=projectBase)return;
            var c=active;var snapshot=current;var rev=revision;busy=true;Buttons();
            string resultMessage="병합 미승인 / 결과 미확인";
            try{
                var r=await call("candidate.merge_preview",Request(new{project_id=project,task_id=S(snapshot,"task_id"),candidate_id=S(snapshot,"candidate_id"),expected_revision=rev,payload=IdentityPayload(snapshot,"preview")}),c.Token);
                if(!Alive(c))return;
                var preview=Get(r,"data");
                if(!Ok(r)||T022GraphModel.Number(r,"revision")!=rev||S(preview,"project_id")!=project||!MergeReady(snapshot,preview,caps,rev)){resultMessage="병합 미리보기 불일치/검증 미완료 · 차단";return;}
                if(!SafeBranch(S(preview,"target_branch"))||S(preview,"target_branch")!=baseBranch){resultMessage="보호/미확인 브랜치 · 차단";return;}
                if(!Confirm("최종 로컬 병합 승인",Describe(preview)+"\n통합 검증 및 현재 증거 확인. 표시된 전체 Diff와 대상 브랜치를 직접 검토하십시오. Push하지 않습니다.\n대상 브랜치: "+Display(preview,"target_branch"),"최종 병합 요청"))return;
                if(!Alive(c)||rev!=revision||!Same(snapshot,current))return;
                var branch=S(preview,"target_branch");
                if(!SafeBranch(branch)||branch!=baseBranch){resultMessage="보호/미확인 브랜치 · 차단";return;}
                var m=await call("candidate.merge_approve",Request(new{project_id=project,task_id=S(snapshot,"task_id"),candidate_id=S(snapshot,"candidate_id"),expected_revision=rev,request_id=Guid.NewGuid().ToString("N"),payload=new{base_sha=S(snapshot,"base_sha"),diff_sha=S(snapshot,"diff_sha"),receipt_id=S(snapshot,"receipt_id"),preview_sha=S(preview,"preview_sha"),target_branch=branch}}),c.Token);
                if(Alive(c))resultMessage=Ok(m)?"병합 요청 응답 확인 · 실제 상태 재조회 필요":Error(m);
            }catch(OperationCanceledException){}catch(Exception){resultMessage="병합 결과 미확인 · 자동 재시도 없음";}
            finally{if(Alive(c)){busy=false;Clear();await Load();if(Alive(c))info.Text=resultMessage+" · "+info.Text;}}
        }
        async Task GoTask(){
            if(busy||active==null||!Identity(current))return;
            var c=active;busy=true;Buttons();
            try{var r=await call("task.select",Request(new{project_id=project,task_id=S(current,"task_id"),expected_revision=revision,request_id=Guid.NewGuid().ToString("N")}),c.Token);
                if(Alive(c)){if(Ok(r))navigate("work-queue",project);else info.Text=Error(r);}}
            catch(OperationCanceledException){}catch(Exception){if(Alive(c))info.Text="작업 선택 실패";}
            finally{if(Alive(c)){busy=false;Buttons();}}
        }
        root.Loaded+=async(_,_)=>{if(active!=null)return;active=new CancellationTokenSource();await Load();};
        root.Unloaded+=(_,_)=>{var c=active;active=null;busy=false;c?.Cancel();c?.Dispose();Clear();};
        Buttons();var viewer=Scroll(root);viewer.Background=B("background");return viewer;
    }
}
