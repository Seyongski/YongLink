using System;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly TextBlock claudeReadiness=new();
    readonly Button claudeConnect=new(),claudeCheck=new();
    bool claudeExecutionReady;
    FrameworkElement BuildClaudeConnection(){
        var head=new DockPanel();
        head.Children.Add(ProviderLogo("claude-code"));head.Children.Add(Label("Claude Code",17));
        claudeReadiness.Text="설치 및 Console API 인증 확인 필요";claudeReadiness.Foreground=B("muted");claudeReadiness.TextWrapping=TextWrapping.Wrap;
        StyleButton(claudeConnect,"연결",true);claudeConnect.Click+=async(_,_)=>await ToggleClaude();
        StyleButton(claudeCheck,"설치·인증 준비 확인");claudeCheck.Click+=async(_,_)=>await CheckClaude();
        return ProviderCard(Stack(head,Label("Anthropic · 공식 CLI / Console API 키",12,"muted"),claudeReadiness,claudeConnect,claudeCheck,
            Btn("공식 CLI 설치 안내 ↗",()=>OpenGeminiUrl("https://code.claude.com/docs/en/setup")),
            Btn("공식 CLI 인증 안내 ↗",()=>OpenGeminiUrl("https://code.claude.com/docs/en/authentication")),
            Btn("Console API 키 관리 ↗",()=>OpenGeminiUrl("https://platform.claude.com/settings/keys")),
            Label("구독 로그인은 수정하지 않은 공식 Claude Code에서 직접 진행하세요. YongLink는 구독 OAuth 토큰을 취급하지 않습니다. Console API 사용은 별도 비용이 발생할 수 있으며 실행은 안전성 검증 후 활성화합니다.",11,"muted")));
    }
    void UpdateClaudeControls(){
        claudeCheck.IsEnabled=claudeConnect.IsEnabled=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy;
        claudeConnect.Content=linked.Contains("claude-code")?"연결 해제":"연결";
    }
    async Task CheckClaude(){
        if(working||refreshing||bridge.Running||detectingCli)return;
        refreshing=true;SetBusy(false);
        try{await bridge.CallAsync(new{version=1,action="claude_readiness"},e=>{
            if(Str(e,"type")!="claude_readiness")return;
            var d=Prop(e,"data");bool Has(string k)=>Prop(d,k).ValueKind==System.Text.Json.JsonValueKind.True;
            claudeReadiness.Text="공식 native CLI: "+(Has("cli_installed")?"경로 감지":"미감지")+" · Console API 키: "+(Has("api_key_configured")?"환경 설정 있음":"환경 설정 없음")+" · 실행 격리 검증 대기";
        });status.Text="Claude Code 준비 상태 확인 · 추론 없음";}
        catch(Exception){claudeReadiness.Text="준비 상태 확인 실패";}
        finally{refreshing=false;SetBusy(false);}
    }
    async Task ToggleClaude(){
        if(working||refreshing||bridge.Running||detectingCli)return;
        if(linked.Contains("claude-code")){
            linked.Remove("claude-code");accounts.Remove("claude-code");catalogs.Remove("claude-code");modelDrafts.Remove("claude-code");claudeExecutionReady=false;
            ClearReport();UpdateProviderSelection();quotaDirty=true;RenderQuotas();SetBusy(false);
            claudeReadiness.Text="연결 해제 · 외부 API 키와 공식 CLI 로그인 설정 유지";await History();return;
        }
        await LoadClaudeModels(true);
    }
    async Task LoadClaudeModels(bool connect=false){
        if(working||refreshing||bridge.Running||detectingCli||(!connect&&!linked.Contains("claude-code")))return;
        if(ThemedDialog(this,"현재 환경의 ANTHROPIC_API_KEY로 Anthropic Console 공식 모델 목록을 조회합니다. AI 추론은 하지 않습니다. 환경 변수 설정 변경 후 앱을 다시 시작하세요. CLI 실행 검증 전에는 실행할 수 없습니다.","Claude 모델 조회",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        refreshing=true;SetBusy(false);
        try{
            await bridge.CallAsync(new{version=1,action="claude_models",approved=true},e=>{
                if(Str(e,"type")!="claude_models")return;var data=Prop(e,"data");
                string slot=Str(data,"account");
                var items=Arr(Prop(data,"models")).Select(x=>new ModelItem(Str(x,"id"),Str(x,"name"))).Where(x=>x.Id.Length>0).ToList();
                if(slot.Length==0||items.Count==0)throw new InvalidOperationException("no models");
                if(accounts.TryGetValue("claude-code",out var old)&&old!=slot){ClearReport();modelDrafts.Remove("claude-code");}
                accounts["claude-code"]=slot;catalogs["claude-code"]=items;linked.Add("claude-code");
                claudeExecutionReady=false;
                UpdateProviderSelection();quotaDirty=true;RenderQuotas();
                claudeReadiness.Text="공식 Console API 모델 "+items.Count+"개 조회 · "+(claudeExecutionReady?"실행 가능":"실행 격리 검증 대기");
                status.Text=claudeReadiness.Text;
            });
        }catch(Exception){
            linked.Remove("claude-code");accounts.Remove("claude-code");catalogs.Remove("claude-code");claudeExecutionReady=false;UpdateProviderSelection();quotaDirty=true;RenderQuotas();
            claudeReadiness.Text="설치 또는 API 키 인증·모델 조회 실패";status.Text=claudeReadiness.Text;
        }finally{refreshing=false;SetBusy(false);}
        await History();
    }
}
