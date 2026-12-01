using System;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;

// Read-only view of the trusted local scheduler status contract.
// No provider calls, timers, approval grants, or direct database access.
internal sealed class T020SchedulerView : StackPanel
{
    readonly TextBlock summary = new(){TextWrapping=TextWrapping.Wrap};
    readonly ListBox jobs = new(){MaxHeight=340};
    readonly ListBox quota = new(){MaxHeight=180};

    public T020SchedulerView()
    {
        Children.Add(new TextBlock{Text="AI 작업 스케줄러",FontSize=20,FontWeight=FontWeights.SemiBold});
        Children.Add(summary);
        Children.Add(new TextBlock{Text="공식 쿼터 배정 가능 여부",Margin=new Thickness(0,12,0,4)});
        Children.Add(quota);
        Children.Add(new TextBlock{Text="예약 및 작업 상태",Margin=new Thickness(0,12,0,4)});
        Children.Add(jobs);
        Reset();
    }

    public void RenderUnavailable()=>Reset();

    void Reset()
    {
        summary.Text="스케줄러 미연결 · 자동 실행 차단";
        jobs.ItemsSource=null;
        quota.ItemsSource=null;
    }

    static string QuotaTime(JsonElement row,string key)
    {
        if(!row.TryGetProperty(key,out var value)||value.ValueKind==JsonValueKind.Null)
            return "미제공";
        if(value.ValueKind!=JsonValueKind.Number||!value.TryGetDouble(out var seconds)||
           !double.IsFinite(seconds)||seconds<0||seconds>253402300799)
            throw new FormatException("Invalid quota timestamp");
        return DateTimeOffset.FromUnixTimeSeconds((long)seconds).ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss zzz");
    }

    public void Render(JsonElement data)
    {
        Reset();
        try
        {
            if(data.GetProperty("runtime_max_parallel").GetInt32()!=1)
                throw new FormatException("Unsupported runtime capability");
            var budget=data.GetProperty("budget_remaining").EnumerateObject()
                .Select(x=>$"{x.Name}: {x.Value.GetInt64():N0}").ToArray();
            var q=data.GetProperty("quota").EnumerateArray()
                .Select(x=>(x.TryGetProperty("provider",out var provider)?provider.GetString()+" · ":"")+
                    $"{x.GetProperty("pool").GetString()} · {x.GetProperty("unit").GetString()} · "+
                    (x.GetProperty("usable").GetBoolean()?"공식 관측 사용 가능":
                     x.GetProperty("unit").GetString()=="percent"
                        ? (x.TryGetProperty("limited_advisory",out var advisory) && advisory.GetBoolean()
                            ? "백분율 관측 · 엄격 모드 자동 배정 차단 · 제한형 별도 승인 필요"
                            : "백분율 관측 · 자동 배정 차단")
                        : "미확인/만료 · 배정 차단")+
                    (x.TryGetProperty("reason",out var reason)?$" · {reason.GetString()}":"")+
                    (x.TryGetProperty("remaining_percent",out var pct) && pct.ValueKind==JsonValueKind.Number
                        ? $" · 잔여 {pct.GetDouble():0.##}%" : "")+
                    (x.TryGetProperty("remaining",out var remaining) && remaining.ValueKind==JsonValueKind.Number
                        ? $" · 잔여 {remaining.GetInt64():N0}" : "")+
                    (x.TryGetProperty("observed",out _)||x.TryGetProperty("reset",out _)
                        ? $" · 관측 {QuotaTime(x,"observed")} · 초기화 {QuotaTime(x,"reset")}" : "")).ToArray();
            var j=data.GetProperty("jobs").EnumerateArray()
                .Select(x=>$"{x.GetProperty("id").GetString()} · {x.GetProperty("state").GetString()} · 우선순위 {x.GetProperty("priority").GetInt32()} · 예약 상한 {x.GetProperty("cost").GetInt64():N0} {x.GetProperty("unit").GetString()}"+
                    (x.TryGetProperty("policy_mode",out var mode)?$" · 정책 {mode.GetString()}":"")+
                    (x.TryGetProperty("hard_caps",out var hard)? " · 정책 상한(실행기 검증 필요) "+string.Join(" / ",
                        hard.EnumerateObject().Select(v=>$"{v.Name}: {v.Value.GetInt64():N0}")):"")+
                    (x.TryGetProperty("token_target",out var target)&&target.ValueKind==JsonValueKind.Number
                        ?$" · 토큰 목표 {target.GetInt64():N0} (상한 아님)":"")+
                    (x.TryGetProperty("reserved",out var reserved)&&reserved.GetBoolean()?" · 예약 유지":"")+
                    (x.TryGetProperty("reason",out var reason)?$" · {reason.GetString()}":"")).ToArray();
            summary.Text="동시 실행 최대 1개 · 자동 유료 전환 없음\n캠페인 예약 예산 잔여: "+string.Join(" / ",budget)+
                "\n예약 상한은 실제 소비량이 아닙니다.";
            if(data.TryGetProperty("projects",out var projects))
            {
                var lines=projects.EnumerateObject().Select(p=>
                    p.Name+(p.Value.TryGetProperty("policy_mode",out var mode)?$" [{mode.GetString()}]":"")+": "+string.Join(" / ",p.Value.GetProperty("remaining").EnumerateObject()
                        .Select(v=>$"{v.Name}: {v.Value.GetInt64():N0}"))+
                    $" · 사용량 미확인 {p.Value.GetProperty("unknown_attempts").GetInt32()}회"+
                    (p.Value.TryGetProperty("token_unknown_attempts",out var unknown)?
                        $" · 토큰 관측 미제공 {unknown.GetInt32()}회":"")+
                    (p.Value.TryGetProperty("accounting_blocked",out var blocked)&&blocked.GetBoolean()?
                        " · 사용량 불확실 · 실행 차단":"")+
                    (p.Value.TryGetProperty("active_reserved",out var active)?
                        " · 현재 예약 "+string.Join(" / ",active.EnumerateObject().Select(v=>$"{v.Name}: {v.Value.GetInt64():N0}")):"")+
                    (p.Value.TryGetProperty("observed",out var observed)?
                        " · 실측 "+string.Join(" / ",observed.EnumerateObject().Select(v=>$"{v.Name}: {v.Value.GetInt64():N0}")):"")+
                    (p.Value.GetProperty("paused").GetBoolean()?" · 일시 중지":"")+
                    (p.Value.GetProperty("overrun").GetBoolean()?" · 예산 초과, 배정 차단":""));
                summary.Text="동시 실행 최대 1개 · 자동 유료 전환 없음\n"+
                    "프로젝트별 보수적 예약 잔여 (실제 소비량 아님) · eligible은 예산 심사 결과이며 Host 재승인 필요\n"+string.Join("\n",lines);
            }
            quota.ItemsSource=q;
            jobs.ItemsSource=j;
        }
        catch(Exception ex) when(ex is InvalidOperationException or FormatException or OverflowException or ArgumentOutOfRangeException or System.Collections.Generic.KeyNotFoundException)
        {
            Reset();
            summary.Text="상태 데이터 오류 · 배정 상태 미확인";
        }
    }
}
