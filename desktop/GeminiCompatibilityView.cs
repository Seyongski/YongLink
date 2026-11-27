using System;
using System.Diagnostics;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly TextBlock geminiReadiness=new();
    readonly Button geminiCheck=new(),geminiPlanConnect=new(),geminiConnect=new();
    bool geminiExecutionReady;
    bool checkingGemini;
    FrameworkElement BuildGeminiCompatibility(){
        var head=new DockPanel();head.Children.Add(ProviderLogo("gemini-cli"));
        head.Children.Add(Stack(Label("Gemini CLI",17),Label("Google · API 키 / 기업 계정 · 개인 구독은 Antigravity",11,"muted")));
        geminiReadiness.Text="설치 및 인증 준비 상태 확인 필요";geminiReadiness.Foreground=B("muted");geminiReadiness.TextWrapping=TextWrapping.Wrap;
        StyleButton(geminiCheck,"설치·인증 상태 확인");geminiCheck.Click+=async(_,_)=>await CheckGemini();
        StyleButton(geminiPlanConnect,"Google 개인 구독 연결 (Antigravity)",true);
        geminiPlanConnect.Click+=async(_,_)=>{
            if(working||refreshing||bridge.Running||detectingCli)return;
            if(linked.Contains("antigravity-cli")){status.Text="Antigravity 연결됨 · 현재 CLI 로그인 계정의 공식 권한을 사용합니다.";return;}
            if(!cliInstalled.ContainsKey("antigravity-cli"))await DetectCli();
            if(cliInstalled.GetValueOrDefault("antigravity-cli"))await ToggleConnection("antigravity-cli");
            else OpenInstallGuide("antigravity-cli");
        };
        StyleButton(geminiConnect,"연결",true);
        geminiConnect.Click+=async(_,_)=>await ToggleGemini();
        return ProviderCard(Stack(head,
            Label("Google AI Free / Pro / Ultra",12),geminiPlanConnect,
            new Border{Height=1,Background=B("border"),Margin=new Thickness(0,8,0,8)},
            Label("Gemini CLI · API 키 / 기업 계정",12),geminiReadiness,geminiConnect,geminiCheck,
            Btn("공식 설치 안내 ↗",()=>OpenGeminiUrl("https://geminicli.com/docs/get-started/installation/")),
            Btn("공식 인증 안내 ↗",()=>OpenGeminiUrl("https://geminicli.com/docs/get-started/authentication/")),
            Label("API 키 모델 조회 지원 · CLI 실행은 격리 검증 후 활성화됩니다. 기업 인증은 별도 공식 경로이며 자동 과금 전환하지 않습니다.",11,"muted")));
    }
    void OpenGeminiUrl(string url){try{Process.Start(new ProcessStartInfo(url){UseShellExecute=true});}catch(Exception){status.Text="공식 안내 열기 실패";}}
    async Task CheckGemini(){
        if(working||refreshing||bridge.Running||detectingCli||checkingGemini)return;
        checkingGemini=true;refreshing=true;SetBusy(false);
        try{await bridge.CallAsync(new{version=1,action="gemini_readiness"},e=>{
            if(Str(e,"type")!="gemini_readiness")return;var d=Prop(e,"data");
            bool Has(string k)=>Prop(d,k).ValueKind==System.Text.Json.JsonValueKind.True;
            geminiReadiness.Text=(linked.Contains("gemini-cli")?"기존 모델 조회 연결 유지 · ":"")+"Node.js: "+(Has("node_installed")?"감지":"미감지")+" · Gemini CLI: "+(Has("cli_installed")?"감지":"미감지")+"\nAPI 키 환경 설정: "+(Has("api_key_configured")?"있음":"없음")+" · 실행 검증 대기";
        });status.Text="Gemini CLI 준비 상태 확인 완료 · 추론 요청 없음";}
        catch(Exception){geminiReadiness.Text="준비 상태 확인 실패";}
        finally{checkingGemini=false;refreshing=false;SetBusy(false);}
    }
    void UpdateGeminiControls(){
        geminiCheck.IsEnabled=geminiPlanConnect.IsEnabled=geminiConnect.IsEnabled=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!checkingGemini;
        geminiConnect.Content=linked.Contains("gemini-cli")?"연결 해제":"연결";
    }
    async Task ToggleGemini(){
        if(working||refreshing||bridge.Running||detectingCli)return;
        if(linked.Contains("gemini-cli")){
            linked.Remove("gemini-cli");accounts.Remove("gemini-cli");catalogs.Remove("gemini-cli");modelDrafts.Remove("gemini-cli");geminiExecutionReady=false;
            ClearReport();UpdateProviderSelection();quotaDirty=true;RenderQuotas();SetBusy(false);
            geminiReadiness.Text="연결 해제 · 외부 API 키 및 공식 CLI 설정은 유지";await History();return;
        }
        var dialog=new Window{Title="Gemini CLI 인증 방식",Owner=this,Width=460,SizeToContent=SizeToContent.Height,WindowStartupLocation=WindowStartupLocation.CenterOwner,ShowInTaskbar=false,Background=B("background"),Foreground=B("text"),FontFamily=FontFamily};
        int route=0;
        var body=Stack(Label("Gemini CLI 연결",20),Label("본인의 공식 인증 방식만 선택하세요.",12,"muted"),
            Btn("Gemini API 키 · 모델 조회",()=>{route=1;dialog.Close();},true),
            Btn("기업 / Vertex AI · 공식 인증 안내",()=>{route=2;dialog.Close();}),
            Btn("개인 Free / Pro / Ultra · Antigravity",()=>{route=3;dialog.Close();}),
            Btn("취소",()=>dialog.Close()));
        dialog.Content=Card(body);dialog.ShowDialog();
        if(route==1)await LoadGeminiModels(true);
        else if(route==2)OpenGeminiUrl("https://geminicli.com/docs/get-started/authentication/");
        else if(route==3){if(linked.Contains("antigravity-cli")){status.Text="Antigravity 연결됨";return;}if(!cliInstalled.ContainsKey("antigravity-cli"))await DetectCli();if(cliInstalled.GetValueOrDefault("antigravity-cli"))await ToggleConnection("antigravity-cli");else OpenInstallGuide("antigravity-cli");}
    }
    async Task LoadGeminiModels(bool connect=false){
        if(working||refreshing||bridge.Running||detectingCli||(!connect&&!linked.Contains("gemini-cli")))return;
        if(MessageBox.Show(this,"현재 환경의 GEMINI_API_KEY로 Google 공식 모델 목록을 조회합니다. AI 추론은 하지 않습니다. 환경 변수 설정 변경 후 앱을 다시 시작하세요. CLI 실행 검증 전에는 실행할 수 없습니다.","Gemini 모델 조회",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        refreshing=true;SetBusy(false);
        try{
            await bridge.CallAsync(new{version=1,action="gemini_models",approved=true},e=>{
                if(Str(e,"type")!="gemini_models")return;var data=Prop(e,"data");
                string slot=Str(data,"account");
                var items=Arr(Prop(data,"models")).Select(x=>new ModelItem(Str(x,"id"),Str(x,"name"))).Where(x=>x.Id.Length>0).ToList();
                if(slot.Length==0||items.Count==0)throw new InvalidOperationException("no models");
                if(accounts.TryGetValue("gemini-cli",out var old)&&old!=slot){ClearReport();modelDrafts.Remove("gemini-cli");}
                accounts["gemini-cli"]=slot;catalogs["gemini-cli"]=items;linked.Add("gemini-cli");
                geminiExecutionReady=Prop(data,"execution_enabled").ValueKind==System.Text.Json.JsonValueKind.True;
                UpdateProviderSelection();quotaDirty=true;RenderQuotas();
                geminiReadiness.Text="공식 API 모델 "+items.Count+"개 조회 · "+(geminiExecutionReady?"실행 가능":"실행 격리 검증 대기");
                status.Text=geminiReadiness.Text;
            });
        }catch(Exception){
            linked.Remove("gemini-cli");accounts.Remove("gemini-cli");catalogs.Remove("gemini-cli");geminiExecutionReady=false;UpdateProviderSelection();quotaDirty=true;RenderQuotas();
            geminiReadiness.Text="설치 또는 API 키 인증·모델 조회 실패";status.Text=geminiReadiness.Text;
        }finally{refreshing=false;SetBusy(false);}
        await History();
    }
}
