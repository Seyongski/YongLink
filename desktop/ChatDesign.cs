using System;
using System.Linq;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Media;
using System.Text.RegularExpressions;

namespace YongLink;
internal sealed partial class MainWindow{
    readonly RichTextBox chatDocument=new(){IsReadOnly=true,IsUndoEnabled=false,BorderThickness=new Thickness(0),VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
    readonly StackPanel tokenChart=new(){Visibility=Visibility.Collapsed};
    readonly TextBlock activityBadge=new();
    readonly Queue<int> visibleChatLengths=new();
    int visibleChatChars;
    readonly System.Windows.Shapes.Ellipse activityDot=new(){Width=8,Height=8,Margin=new Thickness(0,0,8,0),VerticalAlignment=VerticalAlignment.Center};
    FlowDocument ChatFlow()=>new(){FontFamily=UiFont,FontSize=14,Foreground=B("text"),PagePadding=new Thickness(5,12,14,12),ColumnWidth=double.PositiveInfinity};
    FrameworkElement BuildChatDocument(){
        chatDocument.Background=B("surface");chatDocument.Foreground=B("text");chatDocument.CaretBrush=B("accent");chatDocument.SelectionBrush=B("primary");chatDocument.Document=ChatFlow();
        System.Windows.Automation.AutomationProperties.SetName(chatDocument,"대화 내용");
        ResetChat(transcript.Text);return chatDocument;
    }
    void ResetChat(string text){
        transcript.Text=text;chatDocument.Document=ChatFlow();visibleChatLengths.Clear();visibleChatChars=0;
        chatDocument.Document.Blocks.Add(new Paragraph(new Run(text)){Foreground=B("muted"),FontSize=13,Margin=new Thickness(0,0,0,18)});
    }
    void AddChat(string text){
        transcript.AppendText("\n"+text);
        if(transcript.Text.Length>120000)transcript.Text=transcript.Text[^100000..];
        int split=text.IndexOf(" · ",StringComparison.Ordinal);
        string label=split>0&&split<60?text[..split]:"작업 상태";
        string body=split>0&&split<60?text[(split+3)..]:text;
        bool user=label=="나";
        var section=new Section{Margin=new Thickness(user?24:0,0,0,18),Padding=new Thickness(12,10,12,10),Background=B(user?"raised":"surface"),BorderBrush=B("border"),BorderThickness=new Thickness(user?1:0)};
        section.Blocks.Add(new Paragraph(new Run(user?"YOU · 나":label=="작업 상태"?label:ProviderName(label))){FontSize=12,FontWeight=FontWeights.SemiBold,Foreground=B(user?"accent":"muted"),Margin=new Thickness(0,0,0,9)});
        foreach(var block in ChatBlocks(body,!user))section.Blocks.Add(block);
        chatDocument.Document.Blocks.Add(section);
        visibleChatLengths.Enqueue(body.Length);visibleChatChars+=body.Length;
        while(visibleChatLengths.Count>100||visibleChatChars>120000){
            var oldest=chatDocument.Document.Blocks.OfType<Section>().FirstOrDefault();if(oldest==null)break;
            chatDocument.Document.Blocks.Remove(oldest);visibleChatChars-=visibleChatLengths.Dequeue();
        }
        chatDocument.ScrollToEnd();
    }
    static readonly Regex InlineMarkup=new(@"(\*\*[^*\r\n]{1,500}\*\*|`[^`\r\n]{1,500}`)",RegexOptions.Compiled,TimeSpan.FromMilliseconds(100));
    void InlineText(Paragraph p,string text){
        try{
            int pos=0;foreach(Match m in InlineMarkup.Matches(text)){
                if(m.Index>pos)p.Inlines.Add(new Run(text[pos..m.Index]));
                if(m.Value.StartsWith("**"))p.Inlines.Add(new Bold(new Run(m.Value[2..^2])));
                else p.Inlines.Add(new Run(m.Value[1..^1]){FontFamily=new FontFamily("Consolas, Pretendard"),Background=B("raised")});
                pos=m.Index+m.Length;
            }if(pos<text.Length)p.Inlines.Add(new Run(text[pos..]));
        }catch(RegexMatchTimeoutException){p.Inlines.Clear();p.Inlines.Add(new Run(text));}
    }
    IEnumerable<Block> ChatBlocks(string text,bool markdown){
        // Presentation only: no HTML, hyperlink activation, external images or XAML.
        if(!markdown){yield return new Paragraph(new Run(text)){Margin=new Thickness(0),LineHeight=23};yield break;}
        var lines=text.Replace("\r\n","\n").Split('\n');
        if(lines.Length>1500){yield return new Paragraph(new Run(text)){Margin=new Thickness(0),LineHeight=23};yield break;}var code=new List<string>();bool fenced=false;string lang="";
        foreach(string line in lines){
            if(line.StartsWith("```",StringComparison.Ordinal)){
                if(!fenced){fenced=true;lang=line[3..].Trim();if(lang.Length>40)lang="";code.Clear();}
                else{yield return CodeBlock(lang,string.Join("\n",code));fenced=false;code.Clear();}
                continue;
            }
            if(fenced){code.Add(line);continue;}
            if(string.IsNullOrWhiteSpace(line))continue;
            string value=line;var p=new Paragraph{Margin=new Thickness(0,0,0,5),LineHeight=23};
            if(line.StartsWith("### ")||line.StartsWith("## ")||line.StartsWith("# ")){value=line.TrimStart('#').TrimStart();p.FontSize=18;p.FontWeight=FontWeights.SemiBold;p.Margin=new Thickness(0,8,0,5);}
            else if(line.StartsWith("- ")||line.StartsWith("* ")){value="• "+line[2..];p.Margin=new Thickness(12,0,0,4);}
            else if(line.StartsWith("> ")){value=line[2..];p.Foreground=B("muted");p.Margin=new Thickness(12,0,0,5);}
            InlineText(p,value);yield return p;
        }
        if(fenced)yield return CodeBlock(lang,string.Join("\n",code));
    }
    Block CodeBlock(string lang,string text){
        var s=new Section{Background=B("raised"),BorderBrush=B("border"),BorderThickness=new Thickness(1),Padding=new Thickness(12),Margin=new Thickness(0,6,0,10)};
        var label=new Paragraph(new Run(lang.Length==0?"CODE":lang)){FontSize=11,Foreground=B("muted"),Margin=new Thickness(0,0,0,8)};
        s.Blocks.Add(label);
        s.Blocks.Add(new Paragraph(new Run(text)){FontFamily=new FontFamily("Consolas, Malgun Gothic"),FontSize=13,LineHeight=20,Margin=new Thickness(0)});
        return s;
    }
    FrameworkElement ActivityView(){
        var row=new StackPanel{Orientation=Orientation.Horizontal,VerticalAlignment=VerticalAlignment.Center};
        activityBadge.FontSize=12;activityBadge.VerticalAlignment=VerticalAlignment.Center;row.Children.Add(activityDot);row.Children.Add(activityBadge);return row;
    }
    void UpdateActivity(string phase){
        activityBadge.Text=phase;activityBadge.Foreground=B(working?"accent":"muted");activityDot.Fill=B(working?"accent":"muted");
        miniState.Text=phase;
    }
    void RenderTokenChart(System.Text.Json.JsonElement tokens){
        tokenChart.Children.Clear();tokenChart.Visibility=Visibility.Collapsed;
        var items=new[]{("입력","input_tokens"),("출력","output_tokens"),("추론","thinking_tokens"),("캐시 읽기","cache_read_tokens")};
        var values=items.Select(x=>Prop(tokens,x.Item2)).Where(x=>x.ValueKind==System.Text.Json.JsonValueKind.Number&&x.TryGetDouble(out var n)&&double.IsFinite(n)&&n>=0).Select(x=>x.GetDouble()).ToArray();
        if(values.Length==0)return;
        double max=Math.Max(1,values.Max());tokenChart.Visibility=Visibility.Visible;
        tokenChart.Children.Add(Label("최근 선택 작업 · 공식 토큰",15));
        tokenChart.Children.Add(Label("공급자 총합: "+Number(Prop(tokens,"total_tokens")),12,"muted"));
        foreach(var (name,key) in items){
            var v=Prop(tokens,key);var row=new DockPanel();var n=Label(Number(v),12,"muted");DockPanel.SetDock(n,Dock.Right);row.Children.Add(n);row.Children.Add(Label(name,12));tokenChart.Children.Add(row);
            if(v.ValueKind==System.Text.Json.JsonValueKind.Number&&v.TryGetDouble(out double value)&&double.IsFinite(value)&&value>=0)
                tokenChart.Children.Add(new ProgressBar{Height=6,Minimum=0,Maximum=max,Value=value,Foreground=B("accent"),Margin=new Thickness(0,0,0,7)});
        }
        tokenChart.Children.Add(Label("항목별 비교 · 캐시/추론 포함 관계는 공급자마다 다름",11,"muted"));
    }
}
