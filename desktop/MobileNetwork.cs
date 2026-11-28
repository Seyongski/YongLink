using System;
using System.IO;
using System.Diagnostics;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;

namespace YongLink;
internal sealed partial class MainWindow{
    async Task DiagnoseMobileNetwork(){
        string exe=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"Tailscale","tailscale.exe");
        if(!File.Exists(exe)){networkState.Text="Tailscale CLI 기본 설치 경로에서 미감지";return;}
        try{
            async Task<JsonDocument> Read(params string[] args){
                var info=new ProcessStartInfo(exe){UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true};
                foreach(string arg in args)info.ArgumentList.Add(arg);
                using var p=Process.Start(info)??throw new IOException("CLI start");
                var stdout=p.StandardOutput.ReadToEndAsync();var stderr=p.StandardError.ReadToEndAsync();
                try{await p.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(8));}catch{try{p.Kill(true);}catch{}throw;}
                string raw=await stdout;_ = await stderr;
                if(p.ExitCode!=0||raw.Length>2*1024*1024)throw new IOException("CLI status");
                return JsonDocument.Parse(string.IsNullOrWhiteSpace(raw)?"{}":raw);
            }
            using var state=await Read("status","--json");
            using var serve=await Read("serve","status","--json");
            string backend=Str(state.RootElement,"BackendState"),dns=Str(Prop(state.RootElement,"Self"),"DNSName").TrimEnd('.');
            bool funnel=Prop(serve.RootElement,"AllowFunnel").ValueKind==JsonValueKind.Object&&System.Linq.Enumerable.Any(Prop(serve.RootElement,"AllowFunnel").EnumerateObject(),x=>x.Value.ValueKind==JsonValueKind.True);
            networkState.Text="Tailscale: "+backend+(funnel?" · 공개 Funnel 감지: 사용 중지 필요":" · Funnel 미감지")+(dns.EndsWith(".ts.net",StringComparison.OrdinalIgnoreCase)?" · 사설 DNS 확인":" · 사설 DNS 미확인");
            if(!funnel&&backend=="Running"&&mobileServer==null&&dns.EndsWith(".ts.net",StringComparison.OrdinalIgnoreCase))mobileOrigin.Text="https://"+dns;
            if(mobileServer!=null&&!funnel)networkState.Text+="\n별도 터미널에서 기존 Serve 충돌 확인 후: tailscale serve "+mobileServer.Url;
        }catch(Exception){networkState.Text="Tailscale 상태 조회 실패 · 설치/로그인 확인";}
    }
}
