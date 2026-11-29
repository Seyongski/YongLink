using System;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Input;
using System.IO;
using System.Windows.Media;
using System.Windows.Media.Imaging;
namespace YongLink;
internal sealed partial class MainWindow{
    void PolishSelfTest(string draft){
        Navigate("채팅");UpdateLayout();
        int caret=prompt.CaretIndex;
        for(int i=0;i<6;i++){ToggleSidebar(false);UpdateLayout();if(prompt.Text!=draft||prompt.CaretIndex!=caret||sidebarColumn!.Width.Value!=(sidebarCollapsed?64:192))throw new Exception("sidebar state");}
        ResetChat("fixture");Append("나 · **raw user**");Append("ChatGPT · # 제목\n**강조**\n- 목록\n```cpp\nint main() {}\n```\n<script>literal</script>");
        string content=new TextRange(chatDocument.Document.ContentStart,chatDocument.Document.ContentEnd).Text;
        if(!content.Contains("int main() {}")||!content.Contains("**raw user**")||!content.Contains("<script>literal</script>")||content.Contains("```"))throw new Exception("safe chat render");
        if(!chatDocument.Document.Blocks.OfType<Section>().Last().Blocks.OfType<Section>().Any())throw new Exception("code block structure");
        using var d=JsonDocument.Parse("{\"input_tokens\":10,\"output_tokens\":2,\"thinking_tokens\":null}");
        RenderTokenChart(d.RootElement);
        if(tokenChart.Children.OfType<ProgressBar>().Count()!=2)throw new Exception("official token graph");
        foreach(string mode in new[]{"light","dark"}){
            ApplyTheme(mode,false);UpdateLayout();if(prompt.Text!=draft||!InputMethod.GetIsInputMethodEnabled(prompt))throw new Exception("polish theme/IME");
            var frame=(FrameworkElement)Content;
            var bitmap=new RenderTargetBitmap((int)Math.Ceiling(frame.ActualWidth),(int)Math.Ceiling(frame.ActualHeight),96,96,PixelFormats.Pbgra32);
            bitmap.Render(frame);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));
            using var f=File.Create(Path.Combine(AppContext.BaseDirectory,"polish-"+mode+"-chat.png"));encoder.Save(f);
            ShowMini();mini.UpdateLayout();
            if(mini.Content is FrameworkElement miniFrame){
                var miniBitmap=new RenderTargetBitmap((int)Math.Ceiling(miniFrame.ActualWidth),(int)Math.Ceiling(miniFrame.ActualHeight),96,96,PixelFormats.Pbgra32);miniBitmap.Render(miniFrame);
                var miniEncoder=new PngBitmapEncoder();miniEncoder.Frames.Add(BitmapFrame.Create(miniBitmap));using var mf=File.Create(Path.Combine(AppContext.BaseDirectory,"polish-"+mode+"-mini.png"));miniEncoder.Save(mf);
            }
            ShowMain();UpdateLayout();
            bool approved=false;var dialog=CreateThemedDialog(this,"합성 확인 내용", "실행 승인",MessageBoxButton.YesNo,()=>approved=true);
            // Layout and dismiss only; never click an approval in a real dialog.
            dialog.Show();dialog.UpdateLayout();
            var buttons=VisualDescendants<Button>(dialog).ToArray();
            if(buttons.Count(b=>b.IsDefault)!=1||!buttons.Any(b=>b.IsDefault&&b.IsCancel&&(string?)b.Content=="취소")||approved)throw new Exception("dialog default denial");
            dialog.Close();if(approved)throw new Exception("dialog close approved");
        }
        SetBusy(true);UpdateActivity("응답 생성 중");if(activityBadge.Text!="응답 생성 중"||!cancel.IsEnabled)throw new Exception("running state");SetBusy(false);
        ResetChat("새 대화");tokenChart.Children.Clear();tokenChart.Visibility=Visibility.Collapsed;
        if(sidebarCollapsed)ToggleSidebar(false);
        if(navButtons.Values.Any(b=>string.IsNullOrWhiteSpace(System.Windows.Automation.AutomationProperties.GetName(b))))throw new Exception("nav accessibility");
        Navigate("채팅");UpdateLayout();
        prompt.Focus();if(!prompt.MoveFocus(new TraversalRequest(FocusNavigationDirection.Next)))throw new Exception("keyboard focus traversal");
        prompt.Focus();prompt.CaretIndex=caret;
    }
}
