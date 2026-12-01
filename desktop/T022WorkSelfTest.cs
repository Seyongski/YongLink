using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Threading;

namespace YongLink;

internal sealed partial class MainWindow
{
    // LEAD: invoke only from the existing --self-test path (MainWindow(true)).
    // All responses here are in-memory fixtures. No DB, provider, real project or command.
    private void T022WorkSelfTest()
    {
        if (!testing) throw new InvalidOperationException("T022 work fixture requires test mode");
        var evidence = Environment.GetEnvironmentVariable("T022_U03_EVIDENCE");
        int checks = 0;
        void Check(bool ok, string message)
        {
            if (!string.IsNullOrEmpty(evidence)) File.AppendAllText(Path.Combine(evidence,"assertions.txt"),(ok ? "PASS " : "FAIL ")+message+Environment.NewLine);
            checks++;
            if (!ok) throw new InvalidOperationException("T022 U03: " + message);
        }
        static JsonElement Row(int i, string kind = "normal", string state = "completed") => JsonSerializer.SerializeToElement(new {
            id = "fixture-" + i, kind, title = "fixture", provider = "codex", model = "fixture-model",
            started_at = DateTimeOffset.UnixEpoch.AddMinutes(i).ToString("O"), status = state,
            usage = new { tokens = new { input_tokens = 11, output_tokens = 2, total_tokens = 13 } },
            report = new { quota_deltas = Array.Empty<object>() }
        });
        foreach (int n in new[]{0, 1, 7, 8, 100, 101})
        {
            var input = JsonSerializer.SerializeToElement(Enumerable.Range(0, n).Select(i => Row(i)).ToArray());
            var preview = T022WorkRows(input, true);
            var historyRows = T022WorkRows(input, false);
            Check(preview.Length == Math.Min(n, 7) && historyRows.Length == Math.Min(n, 100), "bounded rows " + n);
            if (n > 0) Check(preview[0].Key == "id:fixture-" + (n-1), "latest first");
        }
        var mixed = JsonSerializer.SerializeToElement(new[]{Row(0), Row(1,"collaboration","failed"), Row(2,"unknown"),
            Row(1,"collaboration","failed"), Row(3,"collaboration")});
        var all = T022WorkRows(mixed, false);
        Check(all.Length == 4 && T022WorkFilter(all, 1).Length == 1 && T022WorkFilter(all, 2).Length == 2 &&
            T022WorkFilter(all, 3).Length == 1, "filter, unknown, stable usage dedup");
        // recent_normal is explicitly classified by the adapter; contradictory collaboration rows excluded.
        Check(T022WorkRows(mixed, true).Length == 1, "normal preview excludes explicit collaboration and unknown");
        var retries = JsonSerializer.SerializeToElement(new[]{
            new { id="r1", usage_id="u1", task_id="same", project_id="p", attempt_id="a1", kind="collaboration" },
            new { id="r2", usage_id="u2", task_id="same", project_id="p", attempt_id="a2", kind="collaboration" },
            new { id="duplicate-row", usage_id="u2", task_id="same", project_id="p", attempt_id="a2", kind="collaboration" }
        });
        Check(T022WorkRows(retries, false).Length == 2, "distinct retries preserved and duplicate usage removed");
        Check(T022WorkCount(default) == "미확인" && T022WorkCount(JsonSerializer.SerializeToElement(0)) == "0",
            "unknown distinct from zero");
        Check(T022WorkState("cancel_requested") != T022WorkState("cancelled") &&
            T022WorkState("interrupted") != T022WorkState("failed"), "terminal state distinctions");
        using (var d = JsonDocument.Parse("""[{"id":"z","started_at":"bad","project_id":"p","usage":{"tokens":{"input_tokens":15}}}]"""))
        {
            var row = T022WorkRows(d.RootElement, false).Single();
            Check(row.Date == null && row.Kind == "collaboration" && row.Caption.Contains("보고 토큰 미확인"),
                "bad date, project correlation, no token reconstruction");
        }

        int summaries = 0, histories = 0;
        bool unavailable = false, delayNext = false;
        CancellationToken delayedToken = default;
        TaskCompletionSource<JsonElement>? delayed = null;
        var routeLog = new List<(string,string?)>();
        var fixture = JsonSerializer.SerializeToElement(new {
            ok = true, revision = 1,
            data = new {
                recent_normal = Enumerable.Range(0,8).Select(i => Row(i)).ToArray(),
                counts = new { waiting = 3, running = 1, completed = 4, failed = 1, other = 2 },
                projects = new[]{new { id = "p", name = "fixture-project", state = "running", completed_tasks = 4, total_tasks = 9 }}
            }
        });
        Task<JsonElement> Call(string action, JsonElement request, CancellationToken ct)
        {
            Check(!ct.IsCancellationRequested && request.ValueKind == JsonValueKind.Object, "read envelope");
            if (action == "work.summary") { summaries++; return Task.FromResult(fixture); }
            Check(action == "history.list", "no mutation/provider call");
            histories++;
            if (delayNext) { delayNext = false; delayedToken = ct; delayed = new(TaskCreationOptions.RunContinuationsAsynchronously); return delayed.Task; }
            return Task.FromResult(unavailable ? JsonSerializer.SerializeToElement(new {
                ok = false, error = new { code = "unsupported" }
            }) : JsonSerializer.SerializeToElement(new { ok = true, revision = histories, data = new { items = mixed } }));
        }
        static IEnumerable<DependencyObject> Nodes(DependencyObject root)
        {
            yield return root;
            foreach (var child in LogicalTreeHelper.GetChildren(root).OfType<DependencyObject>())
                foreach (var node in Nodes(child)) yield return node;
        }
        static void Drain() => Dispatcher.CurrentDispatcher.Invoke(DispatcherPriority.ApplicationIdle, new Action(() => {}));
        void Capture(FrameworkElement root, string name)
        {
            if (string.IsNullOrEmpty(evidence)) return;
            root.UpdateLayout();
            var bitmap = new RenderTargetBitmap((int)Math.Ceiling(root.ActualWidth),(int)Math.Ceiling(root.ActualHeight),96,96,PixelFormats.Pbgra32);
            bitmap.Render(root); var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
            using var file = File.Create(Path.Combine(evidence,name+".png")); encoder.Save(file);
        }
        static void Click(FrameworkElement root, string name)
        {
            var button = Nodes(root).OfType<Button>().Single(x => (string?)x.Content == name);
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Drain();
        }

        var savedMode = themeMode;
        var overview = BuildT022WorkOverview(Call, (r,p) => routeLog.Add((r,p)));
        var history = BuildT022WorkHistory(Call, (r,p) => routeLog.Add((r,p)));
        Check(summaries == 0 && histories == 0, "factory does not query before visible");
        var host = new Window { Content = overview, Width = 520, Height = 590, ShowInTaskbar = false,
            FontFamily = UiFont, Background = B("background"), Foreground = B("text") };
        try
        {
            host.Show(); Drain();
            var list = Nodes(overview).OfType<ListBox>().Single();
            Check(summaries == 1 && list.Items.Count == 7, "overview enter once");
            foreach (var (title, number) in new[]{("대기","3"),("실행","1"),("완료","4"),("실패","1"),("기타","2")})
            {
                var label = Nodes(overview).OfType<TextBlock>().Single(x => x.Text == title);
                var card = (StackPanel)label.Parent;
                Check(card.Children.OfType<TextBlock>().Last().Text == number, "authoritative logical count " + title);
            }
            Capture(overview,"overview-dark-compact");
            Click(overview, "프로젝트 상세");
            Check(routeLog.Last() == ("project-settings","p"), "project route");
            Click(overview, "대기열");
            Check(routeLog.Last() == ("work-queue","p"), "project queue route");
            Click(overview, "개발 그래프");
            Check(routeLog.Last() == ("project-graph", "p") && summaries == 1, "route project ID without read");
            host.Content = history; Drain();
            var hl = Nodes(history).OfType<ListBox>().Single();
            var filter = Nodes(history).OfType<ComboBox>().Single(x => AutomationProperties.GetName(x) == "작업 이력 분류 필터");
            var statusFilter = Nodes(history).OfType<ComboBox>().Single(x => AutomationProperties.GetName(x) == "작업 이력 상태 필터");
            Check(histories == 1 && hl.Items.Count == 4, "history enter once");
            hl.SelectedItem = hl.Items.Cast<T022WorkRow>().Single(x => x.Key == "id:fixture-0");
            Check(usageDetail.IsExpanded && tokenText.Text.Contains("공급자 총합: 13"), "existing token panel");
            filter.SelectedIndex = 2;
            Check(hl.Items.Count == 2 && hl.SelectedItem == null && histories == 1, "local filter, no call");
            filter.SelectedIndex = 0;
            Check((hl.SelectedItem as T022WorkRow)?.Key == "id:fixture-0", "selection restored across filter");
            statusFilter.SelectedIndex = statusFilter.Items.IndexOf("실패");
            Check(hl.Items.Count == 1 && ((T022WorkRow)hl.Items[0]).State == "failed" && histories == 1, "status filter local");
            statusFilter.SelectedIndex = 0;
            Check(hl.Items.Count == 4 && (hl.SelectedItem as T022WorkRow)?.Key == "id:fixture-0", "status filter selection restore");
            Click(history, "이력 새로고침");
            Check(histories == 2 && (hl.SelectedItem as T022WorkRow)?.Key == "id:fixture-0", "selection restored across refresh");
            foreach (string mode in new[]{"light","dark"})
            {
                ApplyTheme(mode,false); host.Width = 350; host.UpdateLayout(); Drain();
                Capture(history,"history-"+mode+"-compact");
                Check(hl.ActualWidth > 0 && hl.ActualHeight > 0 && ReferenceEquals(hl.Foreground,B("text")),
                    "compact layout and live palette " + mode);
            }
            unavailable = true; Click(history,"이력 새로고침");
            Check(hl.Items.Count == 0 && Nodes(history).OfType<TextBlock>().Any(t => t.Text.Contains("unsupported")),
                "unsupported clears stale rows");
            unavailable = false; delayNext = true;
            Click(history,"이력 새로고침");
            Check(delayed != null && !delayedToken.IsCancellationRequested, "delayed call pending");
            host.Content = overview; Drain();
            Check(summaries == 2 && delayedToken.IsCancellationRequested, "re-entry refresh once and hidden read cancelled");
            host.Content = history; Drain();
            Check(hl.Items.Count == 4 && histories == 5, "re-enter while old call pending");
            delayed!.SetResult(JsonSerializer.SerializeToElement(new { ok = true, revision = 99, data = new { items = Array.Empty<object>() } }));
            // Pump queued continuation on the STA without sleeping or relying on provider.
            var until = DateTime.UtcNow.AddMilliseconds(250);
            while (DateTime.UtcNow < until) { Drain(); Thread.Sleep(5); }
            Check(hl.Items.Count == 4, "late response cannot overwrite current history");
            if (!string.IsNullOrEmpty(evidence)) File.AppendAllText(Path.Combine(evidence,"assertions.txt"),"PASS TOTAL "+checks+Environment.NewLine);
        }
        finally { host.Close(); ApplyTheme(savedMode,false); ClearReport(); }
    }
}
