using System;
using System.Linq;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace YongLink;
internal sealed partial class MainWindow{
    bool sidebarCollapsed;
    ColumnDefinition? sidebarColumn;
    GridSplitter? sidebarSplitter;
    readonly List<FrameworkElement> sidebarHeadings=new();
    Button? sidebarToggle,sidebarNew;
    void ToggleSidebar(bool save=true){
        sidebarCollapsed=!sidebarCollapsed;ApplySidebar();if(save)StoreTheme();
    }
    void ApplySidebar(){
        if(sidebarColumn==null)return;
        sidebarColumn.MinWidth=sidebarCollapsed?64:154;
        sidebarColumn.Width=new GridLength(sidebarCollapsed?64:192);
        if(sidebarSplitter!=null)sidebarSplitter.IsEnabled=!sidebarCollapsed;
        foreach(var heading in sidebarHeadings)heading.Visibility=sidebarCollapsed?Visibility.Collapsed:Visibility.Visible;
        foreach(var b in navButtons.Values){
            if(b.Content is StackPanel row&&row.Children.Count==2){row.Children[1].Visibility=sidebarCollapsed?Visibility.Collapsed:Visibility.Visible;if(row.Children[0] is FrameworkElement icon)icon.Margin=new Thickness(0,0,sidebarCollapsed?0:11,0);}
            b.HorizontalContentAlignment=sidebarCollapsed?HorizontalAlignment.Center:HorizontalAlignment.Left;
            b.Padding=new Thickness(sidebarCollapsed?4:10,9,sidebarCollapsed?4:10,9);
        }
        if(sidebarToggle!=null){sidebarToggle.Content=sidebarCollapsed?"»":"«   사이드바 접기";sidebarToggle.ToolTip=sidebarCollapsed?"사이드바 펼치기":"사이드바 접기";}
        if(sidebarNew!=null)sidebarNew.Content=sidebarCollapsed?"+":"+  새 작업";
    }
    MessageBoxResult ThemedDialog(Window owner,string message,string title,MessageBoxButton buttons,MessageBoxImage icon=MessageBoxImage.None){
        // Preserve explicit approval: close/Escape always declines a Yes/No action.
        if(buttons!=MessageBoxButton.YesNo&&buttons!=MessageBoxButton.OK)return MessageBox.Show(owner,message,title,buttons,icon);
        var result=buttons==MessageBoxButton.YesNo?MessageBoxResult.No:MessageBoxResult.OK;
        var dialog=CreateThemedDialog(owner,message,title,buttons,()=>result=MessageBoxResult.Yes);
        dialog.ShowDialog();return result;
    }
    Window CreateThemedDialog(Window owner,string message,string title,MessageBoxButton buttons,Action confirm){
        var dialog=new Window{Title=title,Owner=owner,Width=520,MaxHeight=Math.Min(700,SystemParameters.WorkArea.Height-40),SizeToContent=SizeToContent.Height,ResizeMode=ResizeMode.NoResize,WindowStartupLocation=WindowStartupLocation.CenterOwner,ShowInTaskbar=false,Background=B("background"),Foreground=B("text"),FontFamily=UiFont};
        var text=new TextBox{Text=message,IsReadOnly=true,TextWrapping=TextWrapping.Wrap,AcceptsReturn=true,MaxHeight=400,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,BorderThickness=new Thickness(0),Background=B("surface"),Foreground=B("text"),Padding=new Thickness(0,5,0,10)};
        var actions=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right};
        if(buttons==MessageBoxButton.YesNo){
            var no=Btn("취소",()=>dialog.Close());no.IsCancel=true;no.IsDefault=true;actions.Children.Add(no);
            actions.Children.Add(Btn("확인 및 승인",()=>{confirm();dialog.Close();},true));
        }else{var ok=Btn("확인",()=>dialog.Close(),true);ok.IsDefault=true;ok.IsCancel=true;actions.Children.Add(ok);}
        dialog.Content=Card(Scroll(Stack(Label(title,22),Label(buttons==MessageBoxButton.YesNo?"내용을 확인한 후 직접 승인하세요.":"작업 안내",12,"muted"),text,actions)));return dialog;
    }
}
