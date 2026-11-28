using ZXing.Net.Maui.Controls;
namespace YongLink.Mobile;
public sealed class App:Application{
    protected override Window CreateWindow(IActivationState? activationState){
        var page=new MainPage();var window=new Window(page);
        window.Stopped+=(_,_)=>page.Suspend();window.Resumed+=(_,_)=>page.Resume();
        window.Destroying+=(_,_)=>page.Suspend();return window;
    }
}
public static class MauiProgram{
    public static MauiApp CreateMauiApp()=>MauiApp.CreateBuilder().UseMauiApp<App>().UseBarcodeReader().Build();
}
