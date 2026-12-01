using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Data;

namespace YongLink;

internal sealed partial class MainWindow
{
    // Only the facade supplies data. Never query SQLite, launch a provider or infer a task's
    // association from a provider/model name. A missing association remains unknown.
    private sealed record T022WorkRow(string Key, string Kind, string State, DateTimeOffset? Date, string Caption, JsonElement Report)
    {
        public override string ToString() => Caption;
    }

    private static string T022WorkText(JsonElement x, string key, string fallback = "미제공")
    {
        var s = Str(x, key);
        return string.IsNullOrWhiteSpace(s) ? fallback : s;
    }

    private static long? T022WorkNumber(JsonElement x)
        => x.ValueKind == JsonValueKind.Number && x.TryGetInt64(out long n) && n >= 0 ? n : null;
    private static string T022WorkCount(JsonElement x) => T022WorkNumber(x)?.ToString("N0", CultureInfo.InvariantCulture) ?? "미확인";
    private static string T022WorkState(string s) => s switch
    {
        "legacy_read_only" => "기존 협업 · 조회 전용", "draft" => "초안", "blocked_dependency" => "선행 작업 대기", "queued" => "대기",
        "blocked_quota" => "쿼터 대기", "blocked_budget" => "예산 대기", "blocked_approval" => "승인 대기",
        "paused" => "일시정지", "running" => "실행 중", "cancel_requested" => "취소 요청 중",
        "completed" => "완료", "failed" => "실패", "cancelled" => "취소됨",
        "interrupted" => "중단됨", "unknown" or "" => "미확인", _ => "미확인 (" + s + ")"
    };
    private static string T022WorkKind(JsonElement x, bool recentNormal)
    {
        if (!string.IsNullOrWhiteSpace(Str(x, "project_id")) ||
            Str(x, "kind") == "collaboration" || Str(x, "kind") == "collaborative")
            return "collaboration";
        if (Str(x, "kind") == "normal") return "normal";
        if (recentNormal && string.IsNullOrWhiteSpace(Str(x, "kind"))) return "normal";
        return "unknown";
    }
    private static JsonElement T022WorkReport(JsonElement row)
    {
        var nested = Prop(row, "usage_report");
        return nested.ValueKind == JsonValueKind.Object ? nested : row;
    }
    private static string T022WorkRowKey(JsonElement row)
    {
        var report = T022WorkReport(row);
        var usageId = Str(row, "usage_id", Str(report, "usage_id"));
        if (!string.IsNullOrWhiteSpace(usageId)) return "usage:" + usageId;
        var id = Str(row, "id", Str(report, "id"));
        if (!string.IsNullOrWhiteSpace(id)) return "id:" + id;
        var attempt = Str(row, "attempt_id");
        var project = Str(row, "project_id");
        var task = Str(row, "task_id");
        return attempt.Length > 0 && task.Length > 0 ? "attempt:" + JsonSerializer.Serialize(new[]{project, task, attempt}) : "";
    }

    private static T022WorkRow[] T022WorkRows(JsonElement rows, bool recentNormal)
    {
        var list = new List<T022WorkRow>();
        foreach (var x in Arr(rows))
        {
            if (x.ValueKind != JsonValueKind.Object) continue;
            string kind = T022WorkKind(x, recentNormal);
            if (recentNormal && kind != "normal") continue;
            var report = T022WorkReport(x);
            var rawDate = Str(x, "started_at", Str(report, "started_at", Str(x, "updated_at")));
            DateTimeOffset? date = DateTimeOffset.TryParse(rawDate, CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal, out var d) ? d : null;
            string provider = T022WorkText(x, "provider", T022WorkText(x, "provider_id", T022WorkText(report, "provider")));
            string model = T022WorkText(x, "model", T022WorkText(x, "model_id", T022WorkText(report, "model")));
            string state = Str(x, "status", Str(x, "state", Str(report, "status")));
            // Never add input/output/reasoning to reconstruct total tokens.
            var tokens = Prop(Prop(Prop(report, "usage"), "tokens"), "total_tokens");
            string type = kind == "normal" ? "일반" : kind == "collaboration" ? "협업" : "분류 미확인";
            string caption = (date?.ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture) ?? "시간 미확인")
                + "  ·  " + type + "  ·  " + T022WorkState(state)
                + "\n" + provider + " / " + model
                + "\n" + T022WorkText(x, "title", "요청 제목 미제공") + "  ·  보고 토큰 " + T022WorkCount(tokens);
            // Keep the existing usage report, not the prompt, log, credential or other fields.
            var usage = Prop(report, "usage");
            var tokenObject = Prop(usage, "tokens");
            var safeTokens = new Dictionary<string, long?>();
            foreach (var key in new[]{"input_tokens","output_tokens","thinking_tokens","cache_read_tokens","total_tokens"})
                safeTokens[key] = T022WorkNumber(Prop(tokenObject, key));
            var deltas = Arr(Prop(Prop(report, "report"), "quota_deltas")).Select(delta =>
            {
                var value = Prop(delta, "delta");
                double? observed = value.ValueKind == JsonValueKind.Number && value.TryGetDouble(out double v) && double.IsFinite(v) ? v : null;
                return new { pool = T022WorkText(delta, "pool"), delta = observed };
            }).ToArray();
            var safe = JsonSerializer.SerializeToElement(new {
                provider, model, status = state,
                usage_report = new {
                    usage = new { tokens = safeTokens, cache_creation_input_tokens = T022WorkNumber(Prop(usage, "cache_creation_input_tokens")) },
                    report = new { quota_deltas = deltas }
                }
            });
            list.Add(new(T022WorkRowKey(x), kind, state, date, caption, safe));
        }
        var seen = new HashSet<string>(StringComparer.Ordinal);
        return list.OrderByDescending(x => x.Date.HasValue).ThenByDescending(x => x.Date)
            .Where(x => x.Key.Length == 0 || seen.Add(x.Key)).Take(recentNormal ? 7 : 100).ToArray();
    }

    private static T022WorkRow[] T022WorkFilter(IEnumerable<T022WorkRow> rows, int filter, string? state = null)
        => rows.Where(x => (filter switch { 1 => x.Kind == "normal", 2 => x.Kind == "collaboration",
            3 => x.Kind == "unknown", _ => true }) && (string.IsNullOrEmpty(state) || (state == "unknown" ? T022WorkState(x.State).StartsWith("미확인", StringComparison.Ordinal) : x.State == state))).ToArray();

    private ListBox T022WorkList(string name)
    {
        var list = new ListBox { Background = B("background"), Foreground = B("text"),
            BorderBrush = B("border"), HorizontalContentAlignment = HorizontalAlignment.Stretch,
            MaxHeight = 480, SelectionMode = SelectionMode.Single };
        ScrollViewer.SetHorizontalScrollBarVisibility(list, ScrollBarVisibility.Disabled);
        ScrollViewer.SetVerticalScrollBarVisibility(list, ScrollBarVisibility.Auto);
        ScrollViewer.SetCanContentScroll(list, true);
        VirtualizingPanel.SetIsVirtualizing(list, true);
        VirtualizingPanel.SetVirtualizationMode(list, VirtualizationMode.Recycling);
        var template = new DataTemplate();
        var text = new FrameworkElementFactory(typeof(TextBlock));
        text.SetBinding(TextBlock.TextProperty, new Binding("Caption"));
        text.SetValue(TextBlock.TextWrappingProperty, TextWrapping.Wrap);
        text.SetValue(TextBlock.MarginProperty, new Thickness(5, 4, 5, 4));
        template.VisualTree = text;
        list.ItemTemplate = template;
        AutomationProperties.SetName(list, name);
        return list;
    }

    private void T022WorkDetail(T022WorkRow row)
    {
        // Same token/quota chart path as legacy HistoryItem selection, no additional lookup.
        ShowReport(row.Report);
        usageDetail.IsExpanded = true;
    }

    private Border T022WorkCard(UIElement child) => new()
    {
        Background = B("raised"), BorderBrush = B("border"), BorderThickness = new Thickness(1),
        CornerRadius = new CornerRadius(8), Padding = new Thickness(10), Margin = new Thickness(0, 0, 0, 8), Child = child
    };

    private static string T022WorkError(JsonElement response)
    {
        return Str(Prop(response, "error"), "code") switch
        {
            "unsupported" => "연결되지 않은 기능입니다 (unsupported).",
            "not_ready" => "백엔드가 준비되지 않았습니다 (not_ready).",
            "stale" or "stale_revision" => "스냅샷이 변경되었습니다. 새로고침하세요.",
            _ => "조회에 실패했습니다. 새로고침으로 다시 확인하세요."
        };
    }

    // Only visible pages query once on entry or explicit refresh. Cancel on hide/unload,
    // discard late responses even if the facade ignores cancellation. No timer or global event.
    private void T022WorkBind(FrameworkElement root, Button refresh, TextBlock notice, string action,
        Func<string, JsonElement, CancellationToken, Task<JsonElement>> call, Action<JsonElement> render)
    {
        CancellationTokenSource? active = null;
        bool entered = false;
        long generation = 0;
        long? revision = null;
        void Leave()
        {
            entered = false;
            generation++;
            var pending = active;
            active = null;
            try { pending?.Cancel(); } catch (AggregateException) { /* Cancellation still requested. */ }
            render(default);
            notice.Text = "조회 전 · 데이터 미확인";
            refresh.IsEnabled = true;
        }
        async Task Read()
        {
            if (!root.IsLoaded || !root.IsVisible || active != null) return;
            var source = new CancellationTokenSource();
            active = source;
            var epoch = ++generation;
            refresh.IsEnabled = false;
            notice.Text = "조회 중 · 이전 데이터는 갱신 전 상태입니다.";
            try
            {
                var result = await call(action, JsonSerializer.SerializeToElement(new {}), source.Token);
                if (source.IsCancellationRequested || epoch != generation || !root.IsVisible) return;
                if (Prop(result, "ok").ValueKind != JsonValueKind.True)
                {
                    render(default);
                    notice.Text = T022WorkError(result);
                    return;
                }
                var data = Prop(result, "data");
                if (data.ValueKind != JsonValueKind.Object)
                {
                    render(default);
                    notice.Text = "응답 데이터 미확인";
                    return;
                }
                revision = T022WorkNumber(Prop(result, "revision"));
                render(data);
                notice.Text = revision.HasValue ? $"스냅샷 revision {revision.Value}" : "스냅샷 revision 미확인";
                if (Prop(data, "counts_complete").ValueKind == JsonValueKind.False ||
                    Prop(data, "recent_normal_complete").ValueKind == JsonValueKind.False)
                    notice.Text += " · 일반/협업 출처 및 논리 작업 집계 미연결";
                if (Prop(data, "classification_complete").ValueKind == JsonValueKind.False)
                    notice.Text += " · 일부 작업 출처 미확인";
            }
            catch (OperationCanceledException) when (source.IsCancellationRequested) { }
            catch (Exception)
            {
                if (epoch == generation && !source.IsCancellationRequested)
                {
                    render(default);
                    notice.Text = "조회 실패 · 데이터 미확인";
                }
            }
            finally
            {
                if (ReferenceEquals(active, source))
                {
                    active = null;
                    refresh.IsEnabled = true;
                }
                source.Dispose();
            }
        }
        async Task Enter()
        {
            if (!root.IsLoaded || !root.IsVisible || entered) return;
            entered = true;
            await Read();
        }
        root.Loaded += async (_, _) => await Enter();
        root.IsVisibleChanged += async (_, _) => { if (root.IsVisible) await Enter(); else Leave(); };
        root.Unloaded += (_, _) => Leave();
        refresh.Click += async (_, _) => await Read();
    }

    private FrameworkElement BuildT022WorkOverview(
        Func<string, JsonElement, CancellationToken, Task<JsonElement>> call, Action<string, string?> navigate)
    {
        var notice = Label("조회 전 · 데이터 미확인", 11, "muted");
        var refresh = new Button(); StyleButton(refresh, "새로고침");
        var toolbar = new WrapPanel();
        toolbar.Children.Add(refresh);
        toolbar.Children.Add(Btn("실행 대기열", () => navigate("work-queue", null)));
        toolbar.Children.Add(Btn("전체 이력", () => navigate("work-history", null)));
        var recent = T022WorkList("최근 일반 작업 최대 7개");
        recent.Visibility = Visibility.Collapsed;
        var recentNote = Label("조회 전", 12, "muted");
        var detailNote = Label("항목을 선택하면 우측 토큰 상세가 변경됩니다.", 11, "muted");
        string? recentKey = null;
        bool applyingRecent = false;
        recent.SelectionChanged += (_, _) =>
        {
            if (applyingRecent) return;
            if (recent.SelectedItem is T022WorkRow row)
            {
                recentKey = row.Key;
                T022WorkDetail(row);
                detailNote.Text = "우측 토큰 상세: 선택한 일반 작업";
            }
            else detailNote.Text = "선택 없음 · 우측은 마지막 표시된 작업입니다.";
        };
        var counts = new WrapPanel();
        var countLabels = new Dictionary<string, TextBlock>();
        foreach (var (key, title, color) in new[]{("waiting","대기","warning"),("running","실행","accent"),
            ("completed","완료","success"),("failed","실패","limit"),("other","기타","muted")})
        {
            var number = Label("미확인", 17, color);
            countLabels[key] = number;
            var tile = T022WorkCard(Stack(Label(title, 12), number));
            tile.MinWidth = 76; tile.Margin = new Thickness(0, 0, 6, 6);
            counts.Children.Add(tile);
        }
        var projects = new StackPanel();
        var panel = Stack(Label("작업 개요", 22), Label("운영 / 전체 작업", 11, "muted"), toolbar, notice,
            T022WorkCard(Stack(Label("최근 일반 작업 · 최대 7개", 17), recentNote, recent, detailNote)),
            Label("협업 작업 상태 · 논리 작업 기준", 17), counts,
            Label("기타: 취소됨 / 중단됨 / 미확인 등 · 일반 이력 및 재시도와 별도 집계", 11, "muted"),
            Label("협업 프로젝트", 17), projects);
        var root = Card(Scroll(panel));
        T022WorkBind(root, refresh, notice, "work.summary", call, data =>
        {
            var rows = T022WorkRows(Prop(data, "recent_normal"), true);
            applyingRecent = true;
            try
            {
                recent.ItemsSource = rows;
                recent.Visibility = rows.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
                var match = string.IsNullOrEmpty(recentKey) ? null : rows.FirstOrDefault(x => x.Key == recentKey);
                recent.SelectedItem = match;
                if (match != null) T022WorkDetail(match);
                detailNote.Text = match != null ? "우측 토큰 상세: 선택한 일반 작업" : "선택 없음 · 우측은 마지막 표시된 작업입니다.";
            }
            finally { applyingRecent = false; }
            recentNote.Text = Prop(data, "recent_normal").ValueKind != JsonValueKind.Array ? "일반 작업 이력 미확인"
                : rows.Length == 0 ? "저장된 일반 작업 없음" : $"최근 일반 작업 {rows.Length}개";
            // Counts are authoritative logical-task counts from the facade, never recomputed from attempts.
            foreach (var pair in countLabels) pair.Value.Text = Prop(data, "counts_complete").ValueKind == JsonValueKind.False ? "미확인" : T022WorkCount(Prop(Prop(data, "counts"), pair.Key));
            projects.Children.Clear();
            var rawProjects = Prop(data, "projects");
            var seen = new HashSet<string>(StringComparer.Ordinal);
            foreach (var project in Arr(rawProjects))
            {
                if (project.ValueKind != JsonValueKind.Object) continue;
                string id = Str(project, "id", Str(project, "project_id"));
                if (id.Length > 0 && !seen.Add(id)) continue;
                var budget = Prop(project, "budget");
                var roleNames = new List<string>();
                foreach (var role in new[]{"planner","worker","validator"})
                {
                    var names = Arr(Prop(Prop(project, "roles"), role)).Select(a =>
                        T022WorkText(a, "label", T022WorkText(a, "model_id"))).ToArray();
                    if (names.Length > 0) roleNames.Add(role + ": " + string.Join(", ", names));
                }
                if (roleNames.Count == 0)
                {
                    var names = Arr(Prop(project, "legacy_agents")).Select(a => T022WorkText(a, "label", T022WorkText(a, "model_id"))).ToArray();
                    if (names.Length > 0) roleNames.Add("기존 모델: " + string.Join(", ", names));
                }
                var done = T022WorkNumber(Prop(project, "completed_tasks"));
                var total = T022WorkNumber(Prop(project, "total_tasks"));
                var body = Stack(Label(T022WorkText(project, "name", "프로젝트 이름 미제공"), 16),
                    Label("상태: " + T022WorkState(Str(project, "state")) + "  ·  " + T022WorkText(project, "reason", "사유 미제공"), 12, "muted"),
                    Label(roleNames.Count == 0 ? "모델 배정 미확인" : string.Join(" / ", roleNames), 12),
                    Label("시도 " + T022WorkCount(Prop(budget, "observed_attempts")) + " / " + T022WorkCount(Prop(budget, "attempt_limit"))
                        + "  ·  관측 토큰 " + T022WorkCount(Prop(budget, "observed_tokens"))
                        + "  ·  미확인 시도 " + T022WorkCount(Prop(budget, "unknown_attempts")), 12, "muted"));
                if (done.HasValue && total.HasValue && total.Value > 0 && done.Value <= total.Value)
                {
                    body.Children.Add(Label($"작업 {done.Value:N0} / {total.Value:N0} 완료", 12));
                    body.Children.Add(new ProgressBar { Height = 7, Minimum = 0, Maximum = 1,
                        Value = (double)done.Value / total.Value, Foreground = B("accent"), Background = B("background") });
                }
                else body.Children.Add(Label("진행률 미확인", 12, "muted"));
                var links = new WrapPanel();
                foreach (var (route, title) in new[]{("project-settings","프로젝트 상세"),("project-graph","개발 그래프"),("work-queue","대기열")})
                {
                    var button = Btn(title, () => navigate(route, id)); button.IsEnabled = id.Length > 0;
                    if (route == "work-queue" && (Prop(project, "read_only").ValueKind == JsonValueKind.True ||
                        Prop(data, "counts_complete").ValueKind == JsonValueKind.False))
                    { button.IsEnabled = false; button.ToolTip = "프로젝트와 실행 대기열 연결 미확인"; }
                    links.Children.Add(button);
                }
                body.Children.Add(links);
                projects.Children.Add(T022WorkCard(body));
            }
            if (projects.Children.Count == 0) projects.Children.Add(Label(rawProjects.ValueKind == JsonValueKind.Array
                ? "저장된 협업 프로젝트 없음" : "협업 프로젝트 미확인", 12, "muted"));
        });
        return root;
    }

    private FrameworkElement BuildT022WorkHistory(
        Func<string, JsonElement, CancellationToken, Task<JsonElement>> call, Action<string, string?> navigate)
    {
        var refresh = new Button(); StyleButton(refresh, "이력 새로고침");
        var toolbar = new WrapPanel();
        toolbar.Children.Add(refresh);
        toolbar.Children.Add(Btn("작업 개요", () => navigate("work-overview", null)));
        var notice = Label("조회 전 · 데이터 미확인", 11, "muted");
        var count = Label("이력 미확인", 12, "muted");
        var detailNote = Label("선택 없음 · 우측은 마지막 표시된 작업입니다.", 11, "muted");
        var filter = new ComboBox { ItemsSource = new[]{"전체", "일반", "협업", "분류 미확인"}, SelectedIndex = 0,
            Margin = new Thickness(0, 4, 0, 8) };
        AutomationProperties.SetName(filter, "작업 이력 분류 필터");
        var states = new[]{"", "draft", "blocked_dependency", "queued", "blocked_quota", "blocked_budget",
            "blocked_approval", "paused", "running", "cancel_requested", "completed", "failed", "cancelled", "interrupted", "unknown"};
        var stateFilter = new ComboBox { ItemsSource = states.Select(x => x.Length == 0 ? "모든 상태" : T022WorkState(x)).ToArray(),
            SelectedIndex = 0, Margin = new Thickness(0, 4, 0, 8) };
        AutomationProperties.SetName(stateFilter, "작업 이력 상태 필터");
        var list = T022WorkList("전체 작업 이력 최대 100개");
        // Star-sized list viewport so the item panel can virtualize rather than measuring 100 rows.
        list.MaxHeight = double.PositiveInfinity;
        var grid = new Grid();
        grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        grid.RowDefinitions.Add(new RowDefinition());
        Put(grid, Stack(Label("전체 이력", 22), Label("최근 최대 100개 · 항목 선택 시 우측 토큰 상세", 11, "muted"),
            toolbar, notice, filter, stateFilter, count, detailNote), 0);
        Put(grid, list, 1);
        T022WorkRow[] rows = Array.Empty<T022WorkRow>();
        string? selected = null;
        bool applying = false, known = false;
        void Apply()
        {
            applying = true;
            try
            {
                var filtered = T022WorkFilter(rows, filter.SelectedIndex, stateFilter.SelectedIndex >= 0 ? states[stateFilter.SelectedIndex] : null);
                list.ItemsSource = filtered;
                var match = string.IsNullOrEmpty(selected) ? null : filtered.FirstOrDefault(x => x.Key == selected);
                list.SelectedItem = match;
                if (match != null) T022WorkDetail(match);
                detailNote.Text = match != null ? "우측 토큰 상세: 선택한 이력" : "선택 없음 · 우측은 마지막 표시된 작업입니다.";
                count.Text = !known ? "이력 미확인" : filtered.Length == 0 ? "해당 작업 없음" : $"표시 {filtered.Length} / 최근 {rows.Length}개";
            }
            finally { applying = false; }
        }
        filter.SelectionChanged += (_, _) => Apply();
        stateFilter.SelectionChanged += (_, _) => Apply();
        list.SelectionChanged += (_, _) =>
        {
            if (applying) return;
            if (list.SelectedItem is T022WorkRow row) { selected = row.Key; T022WorkDetail(row); detailNote.Text = "우측 토큰 상세: 선택한 이력"; }
            else detailNote.Text = "선택 없음 · 우측은 마지막 표시된 작업입니다.";
        };
        var root = Card(grid);
        T022WorkBind(root, refresh, notice, "history.list", call, data =>
        {
            var source = Prop(data, "items");
            // Both keys are tolerated until the facade's row-key convention is finalized.
            if (source.ValueKind == JsonValueKind.Undefined) source = Prop(data, "rows");
            known = source.ValueKind == JsonValueKind.Array;
            rows = T022WorkRows(source, false);
            Apply();
        });
        return root;
    }
}
