using System;
using System.Windows;
using System.Windows.Controls;
using System.Threading.Tasks;

namespace YongLink;

internal sealed partial class MainWindow
{
    // No transport, persistent settings or approval token is exposed by this
    // view until the integrator provides a trusted long-lived session owner.
    readonly TextBlock t018Diagnostic=new(){Text="로컬 테스트 미실행 · 외부 연결 차단",TextWrapping=TextWrapping.Wrap};
    async Task T018CheckFixture()
    {
        if(testing||working||refreshing||bridge.Running)return;
        if(ThemedDialog(this,"고정된 합성 MCP 서버만 연결·호출·종료합니다. 실제 외부 서버, 계정, 프로젝트 파일은 사용하지 않습니다.","MCP 로컬 진단",MessageBoxButton.YesNo)!=MessageBoxResult.Yes)return;
        SetBusy(true);
        try{
            bool seen=false;
            await bridge.CallAsync(new{version=1,action="mcp_fixture_check"},e=>{
                if(Str(e,"type")!="mcp_fixture_check")return;
                var d=Prop(e,"data");seen=Str(d,"status")=="passed";
            });
            t018Diagnostic.Text=seen?"합성 MCP 연결/권한/종료 확인 · 외부 연결 차단":"진단 결과 미확인";
        }catch(Exception){t018Diagnostic.Text="합성 MCP 진단 실패 · 외부 연결 차단";}
        finally{SetBusy(false);}
    }
    FrameworkElement BuildT018McpSettings()
    {
        return SoftCard(Stack(
            Label("MCP 및 외부 도구",17),
            Label("개발 준비 단계 · 외부 서버 연결 차단",12,"muted"),
            Label("서버 연결: 검증 전 사용 불가",11,"muted"),
            Label("파일 읽기: 승인된 테스트 fixture만 허용",11,"muted"),
            Label("파일 쓰기: OS 격리 검증 필요",11,"muted"),
            Label("터미널: 고정 명령 프로필 및 OS 격리 필요",11,"muted"),
            Label("네트워크: 별도 대상·권한 및 OS 격리 필요",11,"muted"),
            Label("도구 결과는 신뢰되지 않는 데이터입니다. 자동 설치 및 인증정보 전송은 허용하지 않습니다.",11,"muted"),
            Btn("합성 MCP 연결 진단",async()=>await T018CheckFixture()),t018Diagnostic));
    }

    // Call only from a trusted local user action. The backend must independently
    // recompute the preview digest and resolve the exact job/workspace.
    bool ConfirmT018ReadPreview(string job, string server, string generation,
        string tool, string workspace, string path, string argumentsJson, string digest)
    {
        if (digest.Length != 64 || argumentsJson.Length > 16384 ||
            job.Length > 96 || server.Length > 96 || tool.Length > 96 ||
            generation.Length > 96 || workspace.Length > 4096 || path.Length > 4096)
            return false;
        foreach (char c in digest)
            if (!Uri.IsHexDigit(c)) return false;
        return ThemedDialog(this,
            "일회성 파일 읽기 승인\n작업: " + job + "\n서버: " + server +
            "\n연결 세대: " + generation + "\n도구: " + tool +
            "\n작업 폴더: " + workspace + "\n파일: " + path +
            "\n인자: " + argumentsJson + "\nSHA-256: " + digest +
            "\n승인은 120초 동안 한 번만 사용할 수 있습니다.",
            "MCP 권한 확인", MessageBoxButton.YesNo, MessageBoxImage.Warning)
            == MessageBoxResult.Yes;
    }
}
