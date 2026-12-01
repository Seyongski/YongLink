using System;
using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;

namespace YongLink;

// Standalone WPF fixture only. No provider, DPAPI, actual settings or timers.
internal static class StartupProbeFixture
{
    private sealed record Settings(string Theme, int RefreshSeconds);
    private const string Fixture = "{\"Theme\":\"light\",\"RefreshSeconds\":60}";
    private static void Check(bool condition, string label)
    {
        if (!condition) throw new InvalidOperationException(label);
    }

    internal static void SelfTest()
    {
        int reads = 0;
        var snapshot = new StartupOptimizationSettings<Settings>(() => { reads++; return Fixture; });
        Check(reads == 1 && snapshot.Theme == "light" && snapshot.Deserialize()?.RefreshSeconds == 60, "settings");
        Check(snapshot.Deserialize()?.Theme == "light" && reads == 1, "single read");
        var wrong = new StartupOptimizationSettings<Settings>(() => "{\"Theme\":\"light\",\"RefreshSeconds\":false}");
        Check(wrong.Theme == "light" && wrong.Deserialize() is null, "independent fallbacks");
        var invalid = new StartupOptimizationSettings<Settings>(() => "{");
        Check(invalid.Theme == "dark" && invalid.Deserialize() is null, "invalid json");
        var missing = new StartupOptimizationSettings<Settings>(() => throw new IOException());
        Check(missing.Theme == "dark" && missing.Deserialize() is null, "missing file");
        var nonObject = new StartupOptimizationSettings<Settings>(() => "null");
        Check(nonObject.Theme == "dark" && nonObject.Deserialize() is null, "null");

        int builds = 0;
        var textbox = new TextBox { Text = "한글 초안" };
        var page = new StartupOptimizationPage(() => { builds++; return textbox; });
        Check(!page.IsConstructed && page.Content is null && builds == 0, "lazy");
        page.EnsureCreated(); textbox.CaretIndex = 2;
        for (int i = 0; i < 100; i++) page.EnsureCreated();
        Check(page.IsConstructed && ReferenceEquals(page.Content, textbox) &&
              builds == 1 && textbox.CaretIndex == 2 && textbox.Text == "한글 초안", "identity and draft");
        int failures = 0;
        var failed = new StartupOptimizationPage(() => { failures++; throw new IOException(); });
        for (int i = 0; i < 2; i++)
        {
            try { failed.EnsureCreated(); throw new InvalidOperationException("expected failure"); }
            catch (IOException) { }
        }
        Check(failures == 1 && !failed.IsConstructed, "failure not retried");

        long now = 100;
        var timing = new StartupProbeTiming(now, () => now);
        now += Stopwatch.Frequency; timing.MarkSettings();
        now += Stopwatch.Frequency; timing.MarkUiConstructed();
        now += Stopwatch.Frequency; timing.MarkDiscoveryCompleted();
        Check(timing.ReadyAfterDiscoveryMs is null, "not rendered");
        now += Stopwatch.Frequency; timing.MarkFirstRender();
        now += Stopwatch.Frequency; timing.MarkFirstRender();
        Check(timing.FirstRenderMs == 4000 && timing.ReadyAfterDiscoveryMs == 4000, "monotonic one shot");
        var other = new StartupProbeTiming(now, () => now);
        other.MarkFirstRender(); now += Stopwatch.Frequency; other.MarkDiscoveryCompleted();
        Check(other.ReadyAfterDiscoveryMs == 1000, "discovery later");
    }

    private static FrameworkElement BuildCards()
    {
        var cards = new StackPanel();
        for (int i = 0; i < 5; i++)
        {
            var row = new StackPanel();
            row.Children.Add(new TextBlock { Text = "Fixture provider " + i });
            row.Children.Add(new ComboBox { ItemsSource = new[] { "Fixture model A", "Fixture model B" } });
            row.Children.Add(new Button { Content = "모델 조회" });
            row.Children.Add(new Button { Content = "채팅에서 사용" });
            cards.Children.Add(new Border { Child = row });
        }
        return cards;
    }

    internal static void Run(string mode, string settings, string output, long entry)
    {
        bool lazy = mode == "after";
        if (!lazy && mode != "before") throw new ArgumentException("mode");
        var timing = new StartupProbeTiming(entry);
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        Settings? state;
        string theme;
        if (lazy)
        {
            var snapshot = new StartupOptimizationSettings<Settings>(settings);
            theme = snapshot.Theme; state = snapshot.Deserialize();
        }
        else
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(settings));
            theme = doc.RootElement.GetProperty("Theme").GetString() == "light" ? "light" : "dark";
            state = JsonSerializer.Deserialize<Settings>(File.ReadAllText(settings));
        }
        Check(theme == "light" && state?.RefreshSeconds == 60, "fixture settings");
        timing.MarkSettings();
        int builds = 0;
        FrameworkElement Factory() { builds++; return BuildCards(); }
        var page = new StartupOptimizationPage(Factory) { Visibility = Visibility.Collapsed };
        if (!lazy) page.EnsureCreated();
        var root = new Grid();
        root.Children.Add(new TextBlock { Text = "YongLink startup fixture" });
        root.Children.Add(page);
        var window = new Window { Width = 1180, Height = 780, ShowInTaskbar = false, Content = root };
        timing.MarkUiConstructed();
        bool rendered = false;
        window.ContentRendered += (_, _) =>
        {
            if (rendered) return;
            rendered = true;
            try
            {
                timing.MarkFirstRender();
                using var process = Process.GetCurrentProcess();
                process.Refresh();
                long ws = process.WorkingSet64, priv = process.PrivateMemorySize64;
                Check(builds == (lazy ? 0 : 1), "first render factory count");
                // Simulated discovery callback; never a claim of live readiness.
                window.Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(() =>
                {
                    try
                    {
                        timing.MarkDiscoveryCompleted();
                        long start = Stopwatch.GetTimestamp();
                        page.EnsureCreated(); page.Visibility = Visibility.Visible; window.UpdateLayout();
                        double firstVisitMs = Stopwatch.GetElapsedTime(start).TotalMilliseconds;
                        Check(builds == 1, "first visit");
                        using var stream = new FileStream(output, FileMode.CreateNew, FileAccess.Write);
                        JsonSerializer.Serialize(stream, new {
                            mode, settings_ms = timing.SettingsMs, ui_constructed_ms = timing.UiConstructedMs,
                            first_render_ms = timing.FirstRenderMs, discovery_completed_ms = timing.DiscoveryCompletedMs,
                            ready_ms = timing.ReadyAfterDiscoveryMs, first_visit_ms = firstVisitMs,
                            working_set_bytes = ws, private_bytes = priv
                        });
                        app.Shutdown(0);
                    }
                    catch (Exception) { app.Shutdown(1); }
                }));
            }
            catch (Exception) { app.Shutdown(1); }
        };
        window.Show(); Environment.ExitCode = app.Run();
    }
}
