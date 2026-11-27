using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Diagnostics;
using System.Windows.Media.Imaging;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace YongLink;
internal sealed partial class MainWindow
{
    // Catalog availability is distinct from user authorization and current health.
    readonly HashSet<string> linked=new(StringComparer.Ordinal);
    readonly StackPanel connectionCards=new(), dashboardServices=new(), usageOverview=new();
    readonly TextBlock dashCount=new(),dashJobs=new(),dashQuota=new(), miniConnection=new(), mainConnection=new();
    readonly Dictionary<string,Button> connectButtons=new();
    readonly Dictionary<string,Button> installButtons=new();
    readonly Dictionary<string,bool> cliInstalled=new();
    readonly Button detectButton=new();
    bool detectingCli;
    static string InstallUrl(string id)=>id switch{
        "codex"=>"https://github.com/openai/codex#installing-and-running-codex-cli",
        "antigravity-cli"=>"https://antigravity.google/docs/getting-started?tab=cli",
        _=>throw new ArgumentException("unsupported provider")};
    void OpenInstallGuide(string id){
        try{
            Process.Start(new ProcessStartInfo(InstallUrl(id)){UseShellExecute=true});
            status.Text="공식 설치 안내를 열었습니다. 설치·로그인 후 다시 확인하세요.";
        }catch(Exception){status.Text="공식 설치 안내를 열 수 없습니다.";}
    }
    void ApplyCliDetection(JsonElement data){
        cliInstalled.Clear();
        foreach(var id in supported){
            var item=Prop(Prop(data,id),"installed");
            if(item.ValueKind==JsonValueKind.True||item.ValueKind==JsonValueKind.False)cliInstalled[id]=item.GetBoolean();
        }
        UpdateConnections();SetBusy(working);
    }
    async Task DetectCli(){
        if(working||refreshing||bridge.Running||detectingCli)return;
        detectingCli=true;SetBusy(false);
        try{
            await bridge.CallAsync(new{version=1,action="detect_cli"},e=>{
                if(Str(e,"type")=="cli_status")ApplyCliDetection(Prop(e,"data"));
            });
            status.Text="CLI 설치 여부 확인 완료 · 로그인은 별도";
        }catch(Exception){cliInstalled.Clear();UpdateConnections();status.Text="CLI 설치 상태 확인 실패";}
        finally{detectingCli=false;SetBusy(false);}
    }
    readonly Dictionary<string,TextBlock> connectionStates=new();
    readonly string[] supported={"codex","antigravity-cli"};
    static string ProviderName(string id)=>id switch{"codex"=>"Codex","antigravity-cli"=>"Antigravity","chatgpt"=>"ChatGPT","gemini-cli"=>"Gemini CLI","claude-code"=>"Claude Code",_=>id};
    bool CanUse(string id)=>linked.Contains(id);
    string[] CliLinkedIds()=>supported.Where(linked.Contains).ToArray();
    string[] LinkedIds()=>supported.Concat(new[]{"chatgpt","gemini-cli"}).Where(linked.Contains).ToArray();
    void UpdateProviderSelection()
    {
        string old=SelectedProvider();modelChanging=true;
        try{provider.ItemsSource=LinkedIds();provider.SelectedItem=linked.Contains(old)?old:null;if(provider.SelectedIndex<0&&linked.Count>0)provider.SelectedIndex=0;previousProvider=SelectedProvider();}
        finally{modelChanging=false;}UpdateModels();
    }
    readonly Dictionary<string,ImageSource> providerLogos=new();
    FrameworkElement ProviderLogo(string id)
    {
        var tile=new Border{Width=44,Height=44,CornerRadius=new CornerRadius(10),Background=B("background"),Margin=new Thickness(0,0,13,0),VerticalAlignment=VerticalAlignment.Center};
        try{
            if(!providerLogos.TryGetValue(id,out var source)){
                var bitmap=new BitmapImage();bitmap.BeginInit();bitmap.CacheOption=BitmapCacheOption.OnLoad;bitmap.DecodePixelWidth=96;
                bitmap.UriSource=new Uri(Path.Combine(AppContext.BaseDirectory,"assets","providers",id+".png"),UriKind.Absolute);
                bitmap.EndInit();bitmap.Freeze();source=bitmap;providerLogos[id]=source;
            }
            tile.Child=new Image{Source=source,Width=30,Height=30,Stretch=Stretch.Uniform};
        }catch(Exception){tile.Child=new TextBlock{Text=ProviderName(id)[..1],Foreground=B("accent"),FontWeight=FontWeights.Bold,FontSize=20,HorizontalAlignment=HorizontalAlignment.Center,VerticalAlignment=VerticalAlignment.Center};}
        DockPanel.SetDock(tile,Dock.Left);return tile;
    }
    FrameworkElement BuildConnectionsNew()
    {
        StyleButton(detectButton,"CLI 설치 여부 다시 확인");detectButton.Click+=async(_,_)=>await DetectCli();
        var panel=Stack(Label("AI 연결",23),Label("설치 여부와 계정 연결은 별도입니다. 공식 CLI 설치 및 로그인 후 연결하세요.",12,"muted"),detectButton,Label("사용 가능한 연동",12,"accent"),connectionCards);
        foreach(var id in supported){
            var name=ProviderName(id);var row=new DockPanel{LastChildFill=true};
            var b=Btn("연결",async()=>await ToggleConnection(id),true);connectButtons[id]=b;var actions=new StackPanel{VerticalAlignment=VerticalAlignment.Center};
            var install=Btn("설치 안내 ↗",()=>OpenInstallGuide(id));installButtons[id]=install;
            actions.Children.Add(b);actions.Children.Add(install);
            DockPanel.SetDock(actions,Dock.Right);row.Children.Add(actions);row.Children.Add(ProviderLogo(id));
            var stateLabel=Label("미연결",11,"muted");connectionStates[id]=stateLabel;
            row.Children.Add(Stack(Label(name,17),Label(id=="codex"?"OpenAI · 공식 Codex CLI":"Google · 공식 Antigravity CLI · 개인 Google AI 계정",11,"muted"),stateLabel));
            connectionCards.Children.Add(ProviderCard(row));
        }
        connectionCards.Children.Add(BuildChatGptConnection());
        panel.Children.Add(Label("호환 연동",12,"muted"));
        panel.Children.Add(BuildGeminiCompatibility());
        panel.Children.Add(Label("추후 지원",12,"muted"));
        foreach(var id in new[]{"claude-code"}){var line=new DockPanel();var tag=Label("준비 중",11,"muted");DockPanel.SetDock(tag,Dock.Right);line.Children.Add(tag);line.Children.Add(ProviderLogo(id));var name=Label(ProviderName(id),15);name.VerticalAlignment=VerticalAlignment.Center;line.Children.Add(name);panel.Children.Add(ProviderCard(line,10));}
        panel.Children.Add(Btn("실행 경로 및 계정 슬롯 설정",()=>Navigate("설정")));
        var outer=Card(Scroll(panel));outer.Background=B("background");return outer;
    }
    async Task ToggleConnection(string id)
    {
        if(working||refreshing||bridge.Running)return;
        if(linked.Contains(id)){
            linked.Remove(id);quotas.Remove(id);catalogs[id]=new(){new("","기본 모델")};modelDrafts.Remove(id);
            ClearReport();UpdateProviderSelection();SaveSettings();quotaDirty=true;RenderQuotas();SetBusy(false);await History();return;
        }
        if(!cliInstalled.TryGetValue(id,out bool installed)||!installed){status.Text="CLI 설치 확인 후 연결하세요.";return;}
        if(MessageBox.Show(this,$"{ProviderName(id)}의 공식 CLI에서 로그인한 계정을 연결합니다.\n인증이 완료되어 있어야 하며 기존 계정의 공식 쿼터를 확인합니다.\n연결하시겠습니까?","AI 서비스 연결",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
        refreshing=true;SetBusy(false);status.Text=ProviderName(id)+" 연결 확인 중…";
        JsonElement result=default;
        try{
            await bridge.CallAsync(new{version=1,action="refresh",accounts,providers=new[]{id},force=true},e=>{
                if(Str(e,"type")=="quotas")result=Prop(Prop(e,"data"),id).Clone();
            });
            if(Str(result,"status")!="fresh"){status.Text="연결 실패 · 공식 CLI 로그인 및 설치 경로 확인";return;}
            linked.Add(id);quotas[id]=result;lastRefreshAttempt=Environment.TickCount64;UpdateProviderSelection();SaveSettings();
            quotaDirty=true;RenderQuotas();status.Text=ProviderName(id)+" 연결 완료";
        }catch(Exception){status.Text="연결 실패 · Python/CLI 설치 및 인증 확인";}
        finally{refreshing=false;SetBusy(false);}
        if(linked.Contains(id)){await LoadModelsFor(id);await History();}
    }
    void ClearReport(){historyList.ItemsSource=null;historyText.Text="저장된 작업 없음";deltaText.Text="";tokenText.Text="";miniTokens.Text="";lastReport="";miniTask.Text="최근 작업 없음";lastTaskSummary="최근 작업 없음";dashJobs.Text="0";}
    void UpdateConnections()
    {
        foreach(var id in supported){
            bool on=linked.Contains(id);
            bool known=cliInstalled.TryGetValue(id,out bool found);
            if(connectButtons.TryGetValue(id,out var b)){b.Content=on?"연결 해제":"연결";b.Background=B(on?"background":"primary");b.Visibility=on||found?Visibility.Visible:Visibility.Collapsed;}
            if(installButtons.TryGetValue(id,out var install))install.Visibility=known&&!found?Visibility.Visible:Visibility.Collapsed;
            if(connectionStates.TryGetValue(id,out var t)){
                string state=Str(quotas.GetValueOrDefault(id),"status");
                t.Text=on?(known&&!found?"● 연결 등록됨 · CLI 미감지":state=="fresh"||state=="cached"?"● 연결됨":"● 연결됨 · 재조회 필요"):known?(found?"CLI 설치 감지 · 미연결":"CLI 미설치 / 미감지"):"CLI 설치 상태 미확인";
                if(known&&!found){t.Foreground=B("warning");continue;}
                t.Foreground=B(on?(state=="fresh"||state=="cached"?"success":"warning"):"muted");
            }
        }
        dashCount.Text=linked.Count.ToString();
        miniConnection.Text=linked.Count==0?"미연결":$"{linked.Count}개 연결";
        miniConnection.Foreground=B(linked.Count==0?"muted":"success");mainConnection.Text=miniConnection.Text;mainConnection.Foreground=miniConnection.Foreground;
    }
    FrameworkElement BuildDashboardNew()
    {
        var stats=new Grid();for(int i=0;i<3;i++)stats.ColumnDefinitions.Add(new ColumnDefinition());
        var s1=Stat("연결된 AI",dashCount,"직접 연결한 서비스");var s2=Stat("최근 작업",dashJobs,"최근 100개 기록");var s3=Stat("사용량 조회",dashQuota,"현재 연결 기준");
        foreach(var (el,i) in new[]{(s1,0),(s2,1),(s3,2)}){el.Margin=new Thickness(0,0,8,10);Put(stats,el,0,i);}
        dashJobs.Text="0";dashQuota.Text="—";
        var top=Stack(Label("대시보드",25),Label("AI 작업과 사용량을 한눈에 확인하세요.",12,"muted"),stats,Label("연결된 AI 서비스",15),dashboardServices,
            Label("구독 및 결제",15),SoftCard(Stack(Label("다음 갱신 · 수동 메모",11,"muted"),subscriptionText,Btn("구독 메모 설정",()=>Navigate("설정")))),Btn("새 작업 시작",()=>Navigate("채팅"),true));
        return Card(Scroll(top));
    }
    FrameworkElement BuildUsageNew()=>Card(Scroll(Stack(Label("사용량",24),Label("직접 연동한 서비스의 공식 잔여량입니다. 초기화 시각은 공급자가 제공할 때만 표시합니다.",12,"muted"),usageOverview,Btn("사용량 새로고침",async()=>await Refresh(true)),Btn("작업별 사용량 이력",()=>Navigate("작업 관리")))));
}
