using System;
using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    const string ChatGptUsageUrl="https://chatgpt.com/settings/usage";
    FrameworkElement OpenAiUsageCard(StackPanel? codexDetails)
    {
        var head=new DockPanel();
        head.Children.Add(ProviderLogo("chatgpt"));
        var heading=Label("공유 구독 사용량",16);heading.FontWeight=FontWeights.SemiBold;
        head.Children.Add(Stack(heading,Label("ChatGPT Work · Codex · 지원 외부 앱",12,"muted")));
        var content=Stack(head,Label("ChatGPT 전체 잔여량·초기화: 공식 조회 API 미확인",11,"muted"));
        if(codexDetails!=null){
            content.Children.Add(Label("Codex 공식 조회값 · 전체 구독 잔여량과 구분",11,"accent"));
            content.Children.Add(codexDetails);
        }else{
            content.Children.Add(Label("Codex 미연결 · 조회된 수치 없음",11,"muted"));
        }
        content.Children.Add(new Border{Height=1,Background=B("border"),Margin=new Thickness(0,8,0,8)});
        void Row(string name,string value,string color){
            var row=new DockPanel{Margin=new Thickness(0,2,0,4)};
            var text=Label(value,12,color);DockPanel.SetDock(text,Dock.Right);row.Children.Add(text);row.Children.Add(Label(name,12));content.Children.Add(row);
        }
        Row("Codex 작업별 토큰",linked.Contains("codex")?"측정 지원":"연결 후 측정",linked.Contains("codex")?"success":"muted");
        Row("ChatGPT 작업별 토큰",linked.Contains("chatgpt")?"응답 제공값 측정":"연결 후 측정",linked.Contains("chatgpt")?"success":"muted");
        content.Children.Add(Btn("ChatGPT 사용량 설정 열기",()=>{
            try{Process.Start(new ProcessStartInfo(ChatGptUsageUrl){UseShellExecute=true});}
            catch(Exception){status.Text="ChatGPT 사용량 설정을 열 수 없습니다.";}
        }));
        return Stack(Label("OpenAI 사용량",17),SoftCard(content,13));
    }
}
