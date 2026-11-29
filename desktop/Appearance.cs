using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shell;

namespace YongLink;

internal static class AppIdentity
{
    public const string Id="YongLink.Desktop";
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string id);
    public static void Initialize(){if(OperatingSystem.IsWindows())SetCurrentProcessExplicitAppUserModelID(Id);}
    public static string IconPath=>Path.Combine(AppContext.BaseDirectory,"assets","YongLink.ico");
    public static ImageSource Icon()=>BitmapFrame.Create(new Uri(IconPath,UriKind.Absolute));
}

internal sealed partial class MainWindow
{
    void InitAppearance()
    {
        Application.Current.Resources["uiFont"]=UiFont;
        foreach(var color in colors)Application.Current.Resources[color.Key]=color.Value;
        Application.Current.Resources.MergedDictionaries.Add(new ResourceDictionary{Source=new Uri("/YongLink;component/Styles.xaml",UriKind.Relative)});
    }
    void Chrome(Window window,bool compact)
    {
        window.WindowStyle=WindowStyle.None;
        window.Icon=AppIdentity.Icon();
        window.ResizeMode=ResizeMode.CanResize;
        WindowChrome.SetWindowChrome(window,new WindowChrome{CaptionHeight=42,ResizeBorderThickness=new Thickness(5),GlassFrameThickness=new Thickness(0),CornerRadius=new CornerRadius(0),UseAeroCaptionButtons=false});
        // Native maximize/resize behavior is retained. No transparent/layered window or fake input controls.
        window.StateChanged+=(_,_)=>{if(window.Content is FrameworkElement e)e.Margin=window.WindowState==WindowState.Maximized?new Thickness(8):new Thickness(0);};
    }
    Button TitleButton(string text,string tooltip,Action action)
    {
        var b=Btn(text,action);b.ToolTip=tooltip;b.Background=Brushes.Transparent;b.BorderThickness=new Thickness(0);
        b.Padding=new Thickness(10,5,10,5);b.Margin=new Thickness(1);b.MinWidth=32;b.FontSize=14;
        WindowChrome.SetIsHitTestVisibleInChrome(b,true);
        return b;
    }
    FrameworkElement TitleBar(Window window,bool compact)
    {
        var dock=new DockPanel{Height=42,Background=B("sidebar"),LastChildFill=true};
        var right=new StackPanel{Orientation=Orientation.Horizontal,VerticalAlignment=VerticalAlignment.Center,Margin=new Thickness(0,0,4,0)};
        DockPanel.SetDock(right,Dock.Right);
        if(compact){
            var pin=TitleButton("⌖","항상 위 전환",()=>window.Topmost=!window.Topmost);right.Children.Add(pin);
            right.Children.Add(TitleButton("↗","메인 작업공간 열기",ShowMain));
            right.Children.Add(TitleButton("×","트레이에 숨기기",()=>window.Hide()));
        }else{
            themeQuick=TitleButton(themeMode=="dark"?"☀":"☾",themeMode=="dark"?"라이트 모드":"다크 모드",()=>ApplyTheme(themeMode=="dark"?"light":"dark",true));right.Children.Add(themeQuick);
            right.Children.Add(TitleButton("↘","미니 위젯",ShowMini));
            right.Children.Add(TitleButton("⚙","설정",()=>Navigate("설정")));
            right.Children.Add(TitleButton("−","최소화",()=>window.WindowState=WindowState.Minimized));
            right.Children.Add(TitleButton("□","최대화 / 복원",()=>window.WindowState=window.WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized));
            right.Children.Add(TitleButton("×","미니 위젯으로 전환",ShowMini));
        }
        dock.Children.Add(right);
        var brand=new StackPanel{Orientation=Orientation.Horizontal,VerticalAlignment=VerticalAlignment.Center,Margin=new Thickness(12,0,0,0)};
        brand.Children.Add(new Image{Source=AppIdentity.Icon(),Width=23,Height=23,Margin=new Thickness(0,0,7,0)});
        brand.Children.Add(new TextBlock{Text="Yong",FontWeight=FontWeights.SemiBold,FontSize=16,VerticalAlignment=VerticalAlignment.Center,Foreground=B("text")});
        brand.Children.Add(new TextBlock{Text="Link",FontWeight=FontWeights.SemiBold,FontSize=16,VerticalAlignment=VerticalAlignment.Center,Foreground=B("accent")});
        if(!compact)brand.Children.Add(new TextBlock{Text="  /  AI WORKSPACE",FontSize=10,Foreground=B("muted"),VerticalAlignment=VerticalAlignment.Center});
        if(compact){
            WindowChrome.SetIsHitTestVisibleInChrome(brand,true);
            brand.Background=Brushes.Transparent;
            brand.MouseLeftButtonDown+=(_,e)=>{if(e.ClickCount==2){ShowMain();e.Handled=true;}else if(e.ButtonState==System.Windows.Input.MouseButtonState.Pressed)try{window.DragMove();}catch(InvalidOperationException){}};
        }
        dock.Children.Add(brand);return dock;
    }
    FrameworkElement Frame(Window window,UIElement content,bool compact)
    {
        var grid=new Grid{Background=B("background")};
        grid.RowDefinitions.Add(new RowDefinition{Height=new GridLength(42)});
        grid.RowDefinitions.Add(new RowDefinition());
        Put(grid,TitleBar(window,compact),0);Put(grid,content,1);
        return grid;
    }
    Brush ProviderColor(string id,string pool="")
    {
        if(id=="codex")return B("codex");
        if(pool.Contains("claude",StringComparison.OrdinalIgnoreCase)||pool.Contains("3p",StringComparison.OrdinalIgnoreCase))return B("claude");
        return B("google");
    }
    Border SoftCard(UIElement child, double pad=12)=>new(){Background=B("raised"),CornerRadius=new CornerRadius(8),Padding=new Thickness(pad),Margin=new Thickness(0,0,0,9),Child=child};
    FrameworkElement Stat(string title,TextBlock value,string hint)
    {
        value.FontSize=26;value.FontWeight=FontWeights.SemiBold;value.Foreground=B("text");
        return SoftCard(Stack(Label(title,11,"muted"),value,Label(hint,11,"muted")));
    }
}
