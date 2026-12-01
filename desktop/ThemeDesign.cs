using System;
using System.IO;
using System.Collections.Generic;
using System.ComponentModel;
using System.Windows.Data;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace YongLink;
internal sealed partial class MainWindow
{
    sealed class PaletteValue:INotifyPropertyChanged{
        Color value;
        public PaletteValue(Color c)=>value=c;
        public Color Color{get=>value;set{this.value=value;PropertyChanged?.Invoke(this,new PropertyChangedEventArgs(nameof(Color)));}}
        public event PropertyChangedEventHandler? PropertyChanged;
    }
    readonly Dictionary<string,PaletteValue> paletteValues=new();
    string themeMode="dark";
    string ThemeSettingsPath=>Path.Combine(Path.GetDirectoryName(settingsPath)!,"appearance.json");
    void RestoreTheme(){
        if(testing)return;
        try{using var d=JsonDocument.Parse(File.ReadAllText(ThemeSettingsPath));themeMode=Str(d.RootElement,"Theme","dark")=="light"?"light":"dark";sidebarCollapsed=Prop(d.RootElement,"SidebarCollapsed").ValueKind==JsonValueKind.True;}catch(Exception){}
    }
    bool StoreTheme(){
        if(testing)return true;
        try{Directory.CreateDirectory(Path.GetDirectoryName(ThemeSettingsPath)!);string tmp=ThemeSettingsPath+".tmp";File.WriteAllText(tmp,JsonSerializer.Serialize(new{Theme=themeMode,SidebarCollapsed=sidebarCollapsed}));File.Move(tmp,ThemeSettingsPath,true);return true;}
        catch(Exception){return false;}
    }
    readonly FontFamily UiFont=new(new Uri("pack://application:,,,/"),"./assets/fonts/#Pretendard");
    readonly ComboBox themeChoice=new();
    Button? themeQuick;
    bool switchingTheme;
    void LoadPalette(string mode){
        string file=mode=="light"?"theme-light.json":"theme.json";
        using var d=JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory,"ui",file)));
        var next=d.RootElement.EnumerateObject().Where(p=>p.Value.ValueKind==JsonValueKind.String&&p.Value.GetString()!.StartsWith("#")).ToDictionary(p=>p.Name,p=>(Color)ColorConverter.ConvertFromString(p.Value.GetString()!)!);
        if(colors.Count>0&&(colors.Count!=next.Count||colors.Keys.Any(k=>!next.ContainsKey(k))))throw new InvalidDataException("Theme palette keys");
        foreach(var (k,c) in next){
            if(paletteValues.TryGetValue(k,out var existing))existing.Color=c;
            else{
                var value=new PaletteValue(c);var brush=new SolidColorBrush();
                BindingOperations.SetBinding(brush,SolidColorBrush.ColorProperty,new Binding(nameof(PaletteValue.Color)){Source=value,Mode=BindingMode.OneWay});
                paletteValues[k]=value;colors[k]=brush;
            }
        }
        themeMode=mode=="light"?"light":"dark";
    }
    void ApplyTheme(string mode,bool save){
        if(switchingTheme)return;
        switchingTheme=true;
        try{
            LoadPalette(mode);
            if(themeChoice.Items.Count>0)themeChoice.SelectedIndex=themeMode=="light"?1:0;
            if(themeQuick!=null){themeQuick.Content=themeMode=="dark"?"☀":"☾";themeQuick.ToolTip=themeMode=="dark"?"라이트 모드":"다크 모드";}
            if(save){bool saved=StoreTheme();status.Text=(themeMode=="light"?"라이트 모드 적용":"다크 모드 적용")+(saved?"":" · 설정 저장 실패");}
        }finally{switchingTheme=false;}
    }
    FrameworkElement BuildThemeSettings(){
        themeChoice.ItemsSource=new[]{"다크 · Charcoal","라이트 · Porcelain"};
        themeChoice.SelectedIndex=themeMode=="light"?1:0;
        themeChoice.Margin=new Thickness(0,4,0,8);
        System.Windows.Automation.AutomationProperties.SetName(themeChoice,"화면 테마");
        themeChoice.SelectionChanged+=(_,_)=>{if(!switchingTheme&&themeChoice.SelectedIndex>=0)ApplyTheme(themeChoice.SelectedIndex==1?"light":"dark",true);};
        return SoftCard(Stack(Label("화면 및 테마",17),Label("Pretendard · 테마는 즉시 적용되며 설정에 저장됩니다.",12,"muted"),themeChoice),14);
    }
    FrameworkElement NavigationContent(string name){
        string path=name switch{
            "대시보드"=>"M3,3 H10 V10 H3 Z M14,3 H21 V10 H14 Z M3,14 H10 V21 H3 Z M14,14 H21 V21 H14 Z",
            "채팅"=>"M20,16 H9 L4,20 V5 H20 Z",
            "실행 대기열"=>"M4,5 H20 M4,12 H20 M4,19 H20 M2,5 H2 M2,12 H2 M2,19 H2",
            "작업 관리"=>"M8,5 H21 M8,12 H21 M8,19 H21 M3,5 L4,6 L6,3 M3,12 L4,13 L6,10 M3,19 L4,20 L6,17",
            PerformancePage=>"M2,12 H6 L9,5 L14,19 L17,12 H22",
            "사용량"=>"M4,20 V13 M12,20 V4 M20,20 V9 M2,22 H22",
            "AI 연결"=>"M9,15 L15,9 M8,17 L6,19 A4,4 0 0 1 0,13 L5,8 A4,4 0 0 1 11,8 M16,7 L18,5 A4,4 0 0 1 24,11 L19,16 A4,4 0 0 1 13,16",
            "AI 모델"=>"M12,2 L22,7 L12,12 L2,7 Z M2,12 L12,17 L22,12 M2,17 L12,22 L22,17",
            "AI 스케줄러"=>"M3,5 H21 M3,12 H21 M3,19 H21 M7,3 V7 M17,10 V14 M11,17 V21",
            "AI 협업"=>"M3,4 H9 V10 H3 Z M15,14 H21 V20 H15 Z M9,7 H18 V14 M15,17 H6 V10",
            "모바일 연동"=>"M7,2 H17 A2,2 0 0 1 19,4 V20 A2,2 0 0 1 17,22 H7 A2,2 0 0 1 5,20 V4 A2,2 0 0 1 7,2 M10,18 H14",
            _=>"M12,3 V6 M12,18 V21 M3,12 H6 M18,12 H21 M5,5 L7,7 M17,17 L19,19 M5,19 L7,17 M17,7 L19,5 M12,8 A4,4 0 1 1 11.99,8 Z"
        };
        var row=new StackPanel{Orientation=Orientation.Horizontal};
        var icon=new System.Windows.Shapes.Path{Data=Geometry.Parse(path),Width=17,Height=17,Stretch=Stretch.Uniform,StrokeThickness=1.6,StrokeLineJoin=PenLineJoin.Round,StrokeStartLineCap=PenLineCap.Round,StrokeEndLineCap=PenLineCap.Round,Margin=new Thickness(0,0,11,0),VerticalAlignment=VerticalAlignment.Center};
        icon.SetBinding(System.Windows.Shapes.Path.StrokeProperty,new System.Windows.Data.Binding("Foreground"){RelativeSource=new System.Windows.Data.RelativeSource(System.Windows.Data.RelativeSourceMode.FindAncestor,typeof(Button),1)});
        row.Children.Add(icon);row.Children.Add(new TextBlock{Text=name,VerticalAlignment=VerticalAlignment.Center,FontWeight=FontWeights.Medium,FontSize=name==PerformancePage?12:13});return row;
    }
    static double Luminance(Color c){
        double F(byte x){double s=x/255.0;return s<=0.04045?s/12.92:Math.Pow((s+0.055)/1.055,2.4);}
        return .2126*F(c.R)+.7152*F(c.G)+.0722*F(c.B);
    }
    double Contrast(string a,string b){
        double x=Luminance(((SolidColorBrush)B(a)).Color),y=Luminance(((SolidColorBrush)B(b)).Color);
        return (Math.Max(x,y)+.05)/(Math.Min(x,y)+.05);
    }
    void ThemeSelfTest(string draft){
        var font=new Typeface(UiFont,FontStyles.Normal,FontWeights.Normal,FontStretches.Normal);
        if(!font.TryGetGlyphTypeface(out var glyph)||!glyph.FamilyNames.Values.Any(x=>x.Contains("Pretendard",StringComparison.OrdinalIgnoreCase))||!glyph.CharacterToGlyphMap.ContainsKey('한'))throw new Exception("Packaged Pretendard Korean glyph");
        var semi=new Typeface(UiFont,FontStyles.Normal,FontWeights.SemiBold,FontStretches.Normal);
        if(!semi.TryGetGlyphTypeface(out var semiglyph)||semiglyph.Weight.ToOpenTypeWeight()<600)throw new Exception("Pretendard semibold");
        var brush=B("background");int caret=prompt.CaretIndex;
        for(int i=0;i<10;i++){
            ApplyTheme(i%2==0?"light":"dark",false);
            if(!ReferenceEquals(brush,B("background"))||prompt.Text!=draft||prompt.CaretIndex!=caret)throw new Exception("theme draft / identity");
            foreach(var (fg,bg) in new[]{("text","surface"),("muted","surface"),("text","sidebar"),("accent","selected"),("onPrimary","primary"),("warning","surface"),("success","surface"),("limit","surface")})
                if(Contrast(fg,bg)<4.5)throw new Exception("Theme contrast "+themeMode+" "+fg+"/"+bg+" "+Contrast(fg,bg));
            Navigate("대시보드");UpdateLayout();Navigate("채팅");UpdateLayout();
        }
        // Test-only render, no real account data; images are not part of source/releases.
        foreach(string mode in new[]{"dark","light"}){
            ApplyTheme(mode,false);status.Text="준비 · 테스트 화면";Navigate("대시보드");UpdateLayout();
            if(Content is FrameworkElement frame){
                var bitmap=new RenderTargetBitmap((int)Math.Ceiling(frame.ActualWidth),(int)Math.Ceiling(frame.ActualHeight),96,96,PixelFormats.Pbgra32);
                bitmap.Render(frame);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));
                using var f=File.Create(Path.Combine(AppContext.BaseDirectory,"theme-"+mode+"-preview.png"));encoder.Save(f);
                Navigate("채팅");UpdateLayout();
                var chatBitmap=new RenderTargetBitmap((int)Math.Ceiling(frame.ActualWidth),(int)Math.Ceiling(frame.ActualHeight),96,96,PixelFormats.Pbgra32);
                chatBitmap.Render(frame);var chatEncoder=new PngBitmapEncoder();chatEncoder.Frames.Add(BitmapFrame.Create(chatBitmap));
                using var chat=File.Create(Path.Combine(AppContext.BaseDirectory,"theme-"+mode+"-chat.png"));chatEncoder.Save(chat);
            }
        }
        ApplyTheme("dark",false);Navigate("채팅");UpdateLayout();
    }
}
