using System;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Collections.Generic;

namespace YongLink;
internal sealed partial class MainWindow
{
    void CompactMainSelfTest(){
        string[] removed={"/ AI WORKSPACE","AI 작업과 사용량을 한눈에 확인하세요.","직접 연결한 서비스","현재 연결 기준","새 작업 시작","공식 잔여량 · 연결된 서비스","자동 조회: 메인","사용 가능한 연동","공급자별 공식 모델 목록 · 모델을 선택해 채팅에서 사용하세요."};
        string[] retained={"최근 100개 기록","구독 및 결제","독립 작업 · 기존 계정 사용 · 파일 편집 권한 제한","Enter: 줄바꿈 · Alt+Enter / 실행: 바로 전송 · 연결 계정 사용량 차감 가능","SQLite에 기록된 최근 100개 작업 · 항목 선택 시 토큰 상세","직접 연동한 서비스의 공식 잔여량입니다. 초기화 시각은 공급자가 제공할 때만 표시합니다.","자동 사용량 조회 · 메인 화면","자동 사용량 조회 · 미니 위젯"};
        foreach(string mode in new[]{"dark","light"}){
            ApplyTheme(mode,false);
            var labels=new HashSet<string>();
            foreach(string key in pages.Keys){
                Navigate(key);UpdateLayout();
                foreach(var t in VisualDescendants<TextBlock>(this))if(t.IsVisible)labels.Add(t.Text.Trim());
                foreach(var b in VisualDescendants<Button>(this))if(b.IsVisible&&b.Content is string s)labels.Add(s.Trim());
                // T022 preserves the old history controls in an explicit subpage.
                // Test their actual visible state as well as the new default view.
                if(key=="작업 관리"){
                    var savedRoute=t022WorkRoute;
                    t022WorkRoute="work-legacy";Navigate(key);UpdateLayout();
                    foreach(var t in VisualDescendants<TextBlock>(this))if(t.IsVisible)labels.Add(t.Text.Trim());
                    foreach(var b in VisualDescendants<Button>(this))if(b.IsVisible&&b.Content is string legacyText)labels.Add(legacyText.Trim());
                    t022WorkRoute=savedRoute;Navigate(key);UpdateLayout();
                }
            }
            if(removed.Any(x=>labels.Any(t=>t.StartsWith(x,StringComparison.Ordinal))))throw new Exception("removed UI remains");
            if(retained.Any(x=>!labels.Contains(x)))throw new Exception("retained UI missing: "+string.Join(", ",retained.Where(x=>!labels.Contains(x))));
            if(VisualDescendants<Button>(this).Any(b=>b.ToolTip is string tip&&tip=="설정"&&b.Content is string s&&s=="⚙"))throw new Exception("duplicate settings shortcut");
            if(!navButtons.ContainsKey("설정")||sidebarNew==null||!sidebarNew.IsEnabled||mainConnection==null||refresh==null||usageDetail==null||quotaPanel==null)throw new Exception("main controls missing");
        }
        ApplyTheme("dark",false);Navigate("채팅");UpdateLayout();
    }
}
