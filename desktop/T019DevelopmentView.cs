using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;

internal sealed partial class MainWindow
{
    // Inspect-only until the integrator wires a trusted controller and all
    // runtime/approval adapters. Never turn an imported JSON flag into approval.
    FrameworkElement BuildT019DevelopmentInspector()
    {
        var graphId=new TextBox{MaxLength=32};
        StyleBox(graphId);
        var output=new TextBox{IsReadOnly=true,Height=240};
        StyleBox(output,true);
        var store=new T019DevelopmentStore();
        var load=Btn("저장된 개발 그래프 상태 확인",()=>{
            try{
                var state=store.Load(graphId.Text.Trim());
                output.Text=FormatT019Graph(state);
            }catch(Exception){
                output.Text="그래프를 읽을 수 없습니다. ID, 암호화 저장 상태 또는 동시 작업 여부를 확인하세요.";
            }
        });
        var diagnostic=Btn("합성 DAG 준비 상태 진단",async()=>{
            if(testing||working||refreshing||bridge.Running)return;
            SetBusy(true);
            try{
                await bridge.CallAsync(new{version=1,action="t019_fixture_graph"},e=>{
                    if(Str(e,"type")!="t019_fixture_graph")return;
                    var data=Prop(e,"data");
                    if(Str(data,"mode")!="synthetic_local")throw new InvalidDataException("Fixture identity");
                    output.Text="합성 그래프 · 실제 실행 없음\n"+FormatT019Graph(Prop(data,"state"));
                });
            }catch(Exception){output.Text="합성 그래프 진단 실패 · 실제 실행 차단";}
            finally{SetBusy(false);}
        });
        return Stack(Label("멀티 AI 개발 그래프 (T019)",16),
            Label("독립 구현 → 후보 승인 → 교차 검수 / 격리 테스트 → 사람 병합 승인. 현재 상태 조회 전용 · 실행/취소/복구 연결은 통합 검증 이후 활성화.",11,"muted"),
            Label("그래프 ID"),graphId,load,diagnostic,output);
    }
    internal static string FormatT019Graph(JsonElement state)
    {
        var records=state.GetProperty("records");
        var tasks=state.GetProperty("tasks");
        var rows=records.EnumerateObject().Select(task=>{
            var dependencies=tasks.GetProperty(task.Name).GetProperty("depends").EnumerateArray().Select(d=>d.GetString());
            var stages=task.Value.EnumerateObject().Select(s=>s.Name+" ["+s.Value.GetProperty("state").GetString()+"]");
            return task.Name+" · 의존: "+string.Join(", ",dependencies)+"\n"+string.Join(" | ",stages);
        });
        return "버전 "+state.GetProperty("version").GetInt32()+" · 시도 "+state.GetProperty("attempts").GetInt32()+"/"+state.GetProperty("attempt_limit").GetInt32()+"\n"+
            (state.GetProperty("closed").GetBoolean()?"취소/종료 · 자동 재실행 없음\n":"")+
            (state.GetProperty("merged").GetBoolean()?"병합 완료 · 나머지 후보는 새 기준선 승인 필요\n":"")+
            string.Join("\n\n",rows);
    }
}
