using System;
using System.Diagnostics;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly TextBlock geminiReadiness=new();
    readonly Button geminiCheck=new();
    bool checkingGemini;
    FrameworkElement BuildGeminiCompatibility(){
        var head=new DockPanel();head.Children.Add(ProviderLogo("gemini-cli"));
        head.Children.Add(Stack(Label("Gemini CLI",17),Label("Google · API 키 / Enterprise 호환 · 개인 구독 종료",11,"muted")));
        geminiReadiness.Text="설치 및 인증 준비 상태 확인 필요";geminiReadiness.Foreground=B("muted");geminiReadiness.TextWrapping=TextWrapping.Wrap;
        StyleButton(geminiCheck,"설치·인증 상태 확인");geminiCheck.Click+=async(_,_)=>await CheckGemini();
        return ProviderCard(Stack(head,geminiReadiness,geminiCheck,
            Btn("공식 설치 안내 ↗",()=>OpenGeminiUrl("https://geminicli.com/docs/get-started/installation/")),
            Btn("공식 인증 안내 ↗",()=>OpenGeminiUrl("https://geminicli.com/docs/get-started/authentication/")),
            Label("개인 Google 계정은 Antigravity를 사용하세요. Gemini API는 비용이 발생할 수 있으며 실제 안전 검증 전 실행하지 않습니다.",11,"muted")));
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
    void UpdateGeminiControls(){geminiCheck.IsEnabled=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!checkingGemini;}
}
