using System;
using System.Diagnostics;

namespace YongLink;

// Monotonic process-entry-relative timestamps, never wall-clock differences.
// Discovery completion is not synonymous with successful authentication.
internal sealed class StartupProbeTiming
{
    private readonly long entry;
    private readonly Func<long> timestamp;
    private long last;
    internal double? SettingsMs { get; private set; }
    internal double? UiConstructedMs { get; private set; }
    internal double? FirstRenderMs { get; private set; }
    internal double? DiscoveryCompletedMs { get; private set; }
    internal double? ReadyAfterDiscoveryMs =>
        FirstRenderMs is double render && DiscoveryCompletedMs is double discovery
            ? Math.Max(render, discovery) : null;

    internal StartupProbeTiming(long entry) : this(entry, Stopwatch.GetTimestamp) { }
    internal StartupProbeTiming(long entry, Func<long> timestamp)
    {
        this.entry = last = entry;
        this.timestamp = timestamp ?? throw new ArgumentNullException(nameof(timestamp));
    }

    private double Now()
    {
        long current = timestamp();
        if (current < last) throw new InvalidOperationException("Non-monotonic startup clock");
        last = current;
        return (current - entry) * 1000.0 / Stopwatch.Frequency;
    }

    internal void MarkSettings() { if (SettingsMs is null) SettingsMs = Now(); }
    internal void MarkUiConstructed() { if (UiConstructedMs is null) UiConstructedMs = Now(); }
    internal void MarkFirstRender() { if (FirstRenderMs is null) FirstRenderMs = Now(); }
    internal void MarkDiscoveryCompleted() { if (DiscoveryCompletedMs is null) DiscoveryCompletedMs = Now(); }
}
