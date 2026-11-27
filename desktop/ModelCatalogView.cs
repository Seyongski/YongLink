using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    sealed record ModelCardControls(ComboBox Picker,TextBlock State,TextBlock Count,Button Refresh,Button Use,Button Connect);
    readonly Dictionary<string,ModelCardControls> modelCards=new();
    readonly Dictionary<string,List<ModelItem>?> shownModelLists=new();
    Border ProviderCard(UIElement child,double pad=12){
        var card=SoftCard(child,pad);
        card.BorderBrush=B("border");card.BorderThickness=new Thickness(1);
        return card;
    }
    FrameworkElement BuildModelCatalog(){
        var content=Stack(Label("AI 모델",23),Label("공급자별 공식 모델 목록 · 모델을 선택해 채팅에서 사용하세요.",12,"muted"));
        foreach(var id in supported.Concat(new[]{"chatgpt","gemini-cli"})){
            string key=id;
            var heading=new DockPanel();
            var stateLabel=Label("미연결",11,"muted");DockPanel.SetDock(stateLabel,Dock.Right);heading.Children.Add(stateLabel);
            heading.Children.Add(ProviderLogo(key));heading.Children.Add(Stack(Label(ProviderName(key),17),Label(key=="chatgpt"?"OpenAI · 공식 OAuth":key=="codex"?"OpenAI · 공식 CLI":"Google · 공식 CLI",11,"muted")));
            var count=Label("연결 후 모델 조회",11,"muted");
            var picker=new ComboBox{Margin=new Thickness(0,4,0,6),IsTextSearchEnabled=true,IsEditable=false};
            System.Windows.Automation.AutomationProperties.SetName(picker,ProviderName(key)+" 모델 선택");
            var refreshButton=Btn("모델 조회",async()=>await LoadModelsFor(key));
            var use=Btn("채팅에서 사용",()=>UseCatalogModel(key),true);
            var connect=Btn("AI 연결",()=>Navigate("AI 연결"));
            var actions=new WrapPanel();actions.Children.Add(refreshButton);actions.Children.Add(use);actions.Children.Add(connect);
            modelCards.Add(key,new(picker,stateLabel,count,refreshButton,use,connect));
            picker.SelectionChanged+=(_,_)=>UpdateModelCardButtons(key);
            content.Children.Add(ProviderCard(Stack(heading,count,picker,actions)));
        }
        content.Children.Add(Label("추후 지원",12,"muted"));
        foreach(var id in new[]{"claude-code"}){
            var row=new DockPanel();var tag=Label(id=="gemini-cli"?"호환 검증 대기":"준비 중",11,"muted");DockPanel.SetDock(tag,Dock.Right);row.Children.Add(tag);row.Children.Add(ProviderLogo(id));row.Children.Add(Label(ProviderName(id),15));
            content.Children.Add(ProviderCard(row,10));
        }
        var outer=Card(Scroll(content));outer.Background=B("background");UpdateModelCards();return outer;
    }
    void UpdateModelCards(){
        foreach(var (id,c) in modelCards){
            bool connected=linked.Contains(id);
            List<ModelItem>? items=connected?catalogs.GetValueOrDefault(id):null;
            if(!shownModelLists.TryGetValue(id,out var old)||!ReferenceEquals(old,items)){
                string? selected=(c.Picker.SelectedItem as ModelItem)?.Id;
                if(id==SelectedProvider())selected=SelectedModel()??selected;
                else if(modelDrafts.TryGetValue(id,out var draft))selected=draft;
                shownModelLists[id]=items;c.Picker.ItemsSource=items;
                c.Picker.SelectedItem=items?.FirstOrDefault(x=>x.Id==selected);
                if(c.Picker.SelectedIndex<0&&items?.Count>0)c.Picker.SelectedIndex=0;
            }
            int count=items?.Count(x=>x.Id.Length>0)??0;
            c.State.Text=connected?(id=="gemini-cli"&&!geminiExecutionReady?"모델 조회됨 · 실행 대기":"● 연결됨"):"미연결";c.State.Foreground=B(connected?"success":"muted");
            c.Count.Text=!connected?"연결 후 모델 조회":count>0?$"공식 조회 모델 {count}개"+(id=="gemini-cli"&&!geminiExecutionReady?" · CLI 호환 미검증":""): "모델 목록을 조회하세요.";
            c.Connect.Visibility=connected?Visibility.Collapsed:Visibility.Visible;
            c.Picker.Visibility=connected?Visibility.Visible:Visibility.Collapsed;
            UpdateModelCardButtons(id);
        }
    }
    void UpdateModelCardButtons(string id){
        if(!modelCards.TryGetValue(id,out var c))return;
        bool connected=linked.Contains(id),ready=!working&&!refreshing&&!bridge.Running&&!detectingCli&&!chatAuthBusy;
        c.Picker.IsEnabled=connected&&ready;
        c.Refresh.IsEnabled=connected&&ready;
        c.Use.IsEnabled=connected&&ready&&c.Picker.SelectedItem is ModelItem;
        c.Connect.IsEnabled=ready;
    }
    void UseCatalogModel(string id){
        if(working||refreshing||bridge.Running||detectingCli||chatAuthBusy||!CanUse(id)||!modelCards.TryGetValue(id,out var card)||card.Picker.SelectedItem is not ModelItem item)return;
        if(!catalogs.TryGetValue(id,out var list)||!list.Any(x=>x.Id==item.Id))return;
        provider.SelectedItem=id;modelDrafts[id]=item.Id;UpdateModels();
        Navigate("채팅");prompt.Focus();
    }
}
