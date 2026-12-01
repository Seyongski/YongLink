using System;
using System.IO;
using System.Text.Json;

namespace YongLink;

// One consistent file snapshot; retain independent legacy-theme and typed
// deserialization fallbacks. Appearance.json still takes precedence.
internal sealed class StartupOptimizationSettings<T> where T : class
{
    private readonly string? json;
    internal string Theme { get; } = "dark";
    internal StartupOptimizationSettings(string path)
        : this(() => File.ReadAllText(path)) { }

    // Injectable only for deterministic offline fixtures.
    internal StartupOptimizationSettings(Func<string> read)
    {
        ArgumentNullException.ThrowIfNull(read);
        try
        {
            json = read();
            using var document = JsonDocument.Parse(json);
            if (document.RootElement.ValueKind == JsonValueKind.Object &&
                document.RootElement.TryGetProperty("Theme", out var theme) &&
                theme.ValueKind == JsonValueKind.String && theme.GetString() == "light")
                Theme = "light";
        }
        catch (Exception) { /* same fallback as current startup */ }
    }

    internal T? Deserialize()
    {
        if (json is null) return null;
        try { return JsonSerializer.Deserialize<T>(json); }
        catch (Exception) { return null; }
    }
}
