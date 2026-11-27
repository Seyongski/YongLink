using System;
using System.Diagnostics;
using System.Collections.Generic;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly TextBlock geminiReadiness=new();
    readonly Button geminiCheck=new(),geminiPlanConnect=new();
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
        return ProviderCard(Stack(head,
            Label("Google AI Free / Pro / Ultra",12),geminiPlanConnect,
            new Border{Height=1,Background=B("border"),Margin=new Thickness(0,8,0,8)},
            Label("Gemini CLI · API 키 / 기업 계정",12),geminiReadiness,geminiCheck,
            Btn("공식 설치 안내 ↗",()=>OpenGeminiUrl("https://geminicli.com/docs/get-started/installation/")),
            Btn("공식 인증 안내 ↗",()=>OpenGeminiUrl("https://geminicli.com/docs/get-started/authentication/")),
            Label("Gemini CLI 등록·실행 통합은 준비 중입니다. API 비용 또는 기업 권한은 각 사용자 계정에 따라 다르며 자동 전환하지 않습니다.",11,"muted")));
    }
    void OpenGeminiUrl(string url){try{Process.Start(new ProcessStartInfo(url){UseShellExecute=true});}catch(Exception){status.Text="공식 안내 열기 실패";}}
    async Task CheckGemini(){
        if(working||refreshing||bridge.Running||detectingCli||checkingGemini)return;
        checkingGemini=true;refreshing=true;SetBusy(false);
        try{await bridge.CallAsync(new{version=1,action="gemini_readiness"},e=>{
            if(Str(e,"type")!="gemini_readiness")return;var d=Prop(e,"data");
            bool Has(string k)=>Prop(d,k).ValueKind==System.Text.Json.JsonValueKind.True;
            geminiReadiness.Text="Node.js: "+(Has("node_installed")?"감지":"미감지")+" · Gemini CLI: "+(Has("cli_installed")?"감지":"미감지")+"\nAPI 키 환경 설정: "+(Has("api_key_configured")?"있음":"없음")+" · 실행 검증 대기";
        });status.Text="Gemini CLI 준비 상태 확인 완료 · 추론 요청 없음";}
        catch(Exception){geminiReadiness.Text="준비 상태 확인 실패";}
        finally{checkingGemini=false;refreshing=false;SetBusy(false);}
    }
    void UpdateGeminiControls(){geminiCheck.IsEnabled=geminiPlanConnect.IsEnabled=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!checkingGemini;}
}
