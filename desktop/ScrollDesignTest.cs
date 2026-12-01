using System;
using System.Linq;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace YongLink;
internal sealed partial class MainWindow
{
    static IEnumerable<T> VisualDescendants<T>(DependencyObject e) where T:DependencyObject{
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(e);i++){
            var child=VisualTreeHelper.GetChild(e,i);
            if(child is T t)yield return t;
            foreach(var item in VisualDescendants<T>(child))yield return item;
        }
    }
    void ScrollDesignSelfTest(){
        // Fixtures only: force the same three-provider dashboard overflow as the
        // reported screenshot without reading real credentials or contacting providers.
        double oldW=Width,oldH=Height;
        using var sample=JsonDocument.Parse("{\"status\":\"fresh\",\"snapshot\":{\"buckets\":[{\"pool\":\"fixture\",\"label\":\"Fixture usage\",\"remaining\":91,\"reset_at\":\"2099-01-01T00:00:00Z\"},{\"pool\":\"fixture-2\",\"label\":\"Weekly\",\"remaining\":96,\"reset_at\":\"2099-01-01T00:00:00Z\"}]}}");
        try{
            linked.Add("codex");linked.Add("antigravity-cli");linked.Add("chatgpt");
            quotas["codex"]=sample.RootElement.Clone();quotas["antigravity-cli"]=sample.RootElement.Clone();quotaDirty=true;RenderQuotas();UpdateProviderSelection();SetBusy(false);
            Width=1180;Height=590;Navigate("대시보드");UpdateLayout();
            var viewer=VisualDescendants<ScrollViewer>(pages["대시보드"]).First();
            // Same fixture across views: hidden countdowns must not trigger text/layout changes.
            foreach(var item in resetLabels)item.Value.Text="fixture sentinel";
            UpdateCountdowns();
            if(!resetLabels.Any(x=>x.Value.IsVisible)||!resetLabels.Any(x=>!x.Value.IsVisible)
                ||resetLabels.Any(x=>x.Value.IsVisible&&x.Value.Text=="fixture sentinel")
                ||resetLabels.Any(x=>!x.Value.IsVisible&&x.Value.Text!="fixture sentinel"))
                throw new Exception("visible-only countdown update");
            Navigate("사용량");UpdateLayout();UpdateCountdowns();
            if(resetLabels.Any(x=>x.Value.IsVisible&&x.Value.Text=="fixture sentinel"))throw new Exception("countdown navigation restore");
            Navigate("대시보드");UpdateLayout();UpdateCountdowns();

            foreach(string mode in new[]{"dark","light"}){
                ApplyTheme(mode,false);UpdateLayout();
                var bar=(ScrollBar?)viewer.Template.FindName("PART_VerticalScrollBar",viewer);
                if(bar==null||bar.Visibility!=Visibility.Visible||viewer.ScrollableHeight<=0)throw new Exception("scroll fixture overflow");
                var track=(Track?)bar.Template.FindName("PART_Track",bar);
                if(track?.Thumb==null||track.Orientation!=Orientation.Vertical||!track.IsDirectionReversed)throw new Exception("scroll native track");
                var grip=(Border?)track.Thumb.Template.FindName("grip",track.Thumb);
                if(grip==null||grip.ActualWidth<3.5||grip.ActualWidth>6.5||bar.ActualWidth<16||viewer.Content is not Border inset||inset.Padding.Right!=8)throw new Exception("scroll thumb/gutter");
                var frame=(FrameworkElement)Content;
                double gap=grip.TranslatePoint(new Point(0,0),frame).X-((FrameworkElement)inset.Child).TranslatePoint(new Point(((FrameworkElement)inset.Child).ActualWidth,0),frame).X;
                if(gap<12)throw new Exception("scroll content gap "+gap);
                viewer.ScrollToEnd();UpdateLayout();
                if(viewer.VerticalOffset<=0||Math.Abs(viewer.VerticalOffset-viewer.ScrollableHeight)>1)throw new Exception("scroll to end");
                viewer.ScrollToHome();UpdateLayout();
                if(viewer.VerticalOffset>1)throw new Exception("scroll to home");
                status.Text="테스트 화면 · 합성 사용량";
                var bitmap=new RenderTargetBitmap((int)Math.Ceiling(frame.ActualWidth),(int)Math.Ceiling(frame.ActualHeight),96,96,PixelFormats.Pbgra32);
                bitmap.Render(frame);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));
                using var f=File.Create(Path.Combine(AppContext.BaseDirectory,"scroll-"+mode+"-preview.png"));encoder.Save(f);
            }
        }finally{
            linked.Clear();quotas.Clear();UpdateProviderSelection();quotaDirty=true;RenderQuotas();SetBusy(false);
            Width=oldW;Height=oldH;ApplyTheme("dark",false);Navigate("채팅");UpdateLayout();
        }
    }
}
