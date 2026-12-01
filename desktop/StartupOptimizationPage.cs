using System;
using System.Runtime.ExceptionServices;
using System.Windows;
using System.Windows.Controls;

namespace YongLink;

// UI-thread-only, stable placeholder. A failed factory may already have
// registered controls in MainWindow; never retry it automatically.
internal sealed class StartupOptimizationPage : ContentControl
{
    private Func<FrameworkElement>? factory;
    private ExceptionDispatchInfo? failure;
    private bool constructing;
    internal bool IsConstructed { get; private set; }

    internal StartupOptimizationPage(Func<FrameworkElement> factory)
    {
        this.factory = factory ?? throw new ArgumentNullException(nameof(factory));
        HorizontalContentAlignment = HorizontalAlignment.Stretch;
        VerticalContentAlignment = VerticalAlignment.Stretch;
    }

    internal void EnsureCreated()
    {
        VerifyAccess();
        if (IsConstructed) return;
        failure?.Throw();
        if (constructing) throw new InvalidOperationException("Recursive page construction");
        constructing = true;
        try
        {
            Content = factory!() ?? throw new InvalidOperationException("Missing page content");
            IsConstructed = true;
        }
        catch (Exception ex)
        {
            failure = ExceptionDispatchInfo.Capture(ex);
            throw;
        }
        finally
        {
            constructing = false;
            factory = null;
        }
    }
}
