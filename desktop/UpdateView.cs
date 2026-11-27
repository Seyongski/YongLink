using System;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly TextBlock updateStatus=new();
    bool updating;
    FrameworkElement BuildUpdateSettings(){
        updateStatus.Text="현재 버전: "+UpdateService.Current;updateStatus.Foreground=B("muted");updateStatus.TextWrapping=TextWrapping.Wrap;
        return SoftCard(Stack(Label("앱 업데이트",17),Label("GitHub Releases · 안정 버전만 · 설치 전 서명 및 SHA-256 확인",11,"muted"),updateStatus,
            Btn("업데이트 확인",async()=>await CheckUpdate(),true),
            Btn("공식 배포 페이지",()=>Process.Start(new ProcessStartInfo(UpdateService.Repository+"/releases"){UseShellExecute=true}))));
    }
    async Task CheckUpdate(){
        if(updating||working||refreshing||bridge.Running)return;
        updating=true;try{
            updateStatus.Text="안정 버전 확인 중…";using var check=new CancellationTokenSource(TimeSpan.FromSeconds(45));
            var c=await UpdateService.Check(check.Token);
            if(c==null){updateStatus.Text="현재 설치 버전보다 새로운 공개 안정 버전이 없습니다. ("+UpdateService.Current+")";return;}
            updateStatus.Text="새 버전 "+c.Version;
            if(MessageBox.Show(this,"YongLink "+c.Version+" 설치 파일을 다운로드하시겠습니까?\n검증 후 폴더를 열며 자동 설치하지 않습니다.","업데이트",MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes)return;
            using var download=new CancellationTokenSource(TimeSpan.FromMinutes(10));
            var progress=new Progress<string>(s=>updateStatus.Text=s);
            string file=await Task.Run(()=>UpdateService.Download(c,download.Token,progress));
            updateStatus.Text="서명·해시 검증 완료. 트레이에서 YongLink를 종료한 뒤 설치 파일을 실행하세요.";
            MessageBox.Show(this,updateStatus.Text,"업데이트 준비 완료",MessageBoxButton.OK,MessageBoxImage.Information);
            Process.Start(new ProcessStartInfo("explorer.exe"){Arguments="/select,\""+file+"\"",UseShellExecute=true});
        }catch(InvalidOperationException e){updateStatus.Text=e.Message;}
        catch(Exception){updateStatus.Text="업데이트 확인 또는 검증 실패. 자동 설치하지 않았습니다.";}
        finally{updating=false;}
    }
}
