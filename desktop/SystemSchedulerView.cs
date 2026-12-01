using System;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;
internal sealed partial class MainWindow
{
    readonly T020SchedulerView schedulerView=new();
    FrameworkElement BuildT020Scheduler()
    {
        return Scroll(Stack(
            Label("AI 스케줄러 · 상태 조회",22),
            Label("승인된 캠페인과 공식 절대 할당량 확인 전까지 자동 실행 및 유료 전환 차단",12,"muted"),
            Btn("스케줄러 상태 확인",async()=>await T020RefreshStatus()),
            SoftCard(schedulerView)));
    }
    async Task T020RefreshStatus()
    {
        if(testing||working||refreshing||bridge.Running)return;
        SetBusy(true);
        schedulerView.RenderUnavailable();
        try
        {
            await bridge.CallAsync(new{version=1,action="t020_status"},e=>{
                if(Str(e,"type")=="t020_status"&&Prop(e,"configured").ValueKind==JsonValueKind.True)
                    schedulerView.Render(Prop(e,"data"));
            });
        }
        catch(Exception){schedulerView.RenderUnavailable();}
        finally{SetBusy(false);}
    }
    void T020StatusSelfTest()
    {
        if(page!="AI 스케줄러")throw new Exception("scheduler navigation");
        using var fixture=JsonDocument.Parse("{\"runtime_max_parallel\":1,\"budget_remaining\":{\"requests\":3},\"quota\":[{\"pool\":\"fixture\",\"unit\":\"requests\",\"usable\":false}],\"jobs\":[{\"id\":\"fixture\",\"state\":\"reserved\",\"priority\":1,\"cost\":2,\"unit\":\"requests\"}]}");
        schedulerView.Render(fixture.RootElement);
        if(((ListBox)schedulerView.Children[3]).Items.Count!=1||((ListBox)schedulerView.Children[5]).Items.Count!=1)throw new Exception("scheduler status render");
        schedulerView.RenderUnavailable();
        if(((ListBox)schedulerView.Children[3]).Items.Count!=0||((ListBox)schedulerView.Children[5]).Items.Count!=0)throw new Exception("scheduler status reset");
    }
}
