using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;
internal sealed class Bridge
{
    private Process? current;
    private readonly SemaphoreSlim inputGate=new(1,1);
    public bool Running => current != null;
    public static string BundledPython=>Path.Combine(AppContext.BaseDirectory,"runtime","python","python.exe");
    public static bool IsPackaged=>File.Exists(BundledPython);
    private string devPython=Environment.GetEnvironmentVariable("YONGLINK_PYTHON_EXE") ?? "python.exe";
    public string Python { get=>IsPackaged?BundledPython:devPython; set=>devPython=value; }
    public string Agy { get; set; } = Environment.GetEnvironmentVariable("YONGLINK_AGY_EXE") ?? "";
    public async Task CallAsync(object request, Action<JsonElement> callback, bool execution = false)
    {
        if (current != null) throw new InvalidOperationException("Backend busy");
        var psi = new ProcessStartInfo(Python) {
            WorkingDirectory=AppContext.BaseDirectory, UseShellExecute=false, CreateNoWindow=true,
            RedirectStandardInput=true, RedirectStandardOutput=true, RedirectStandardError=true,
            StandardInputEncoding=new UTF8Encoding(false), StandardOutputEncoding=Encoding.UTF8,
            StandardErrorEncoding=Encoding.UTF8
        };
        if(IsPackaged){psi.ArgumentList.Add("-I");psi.ArgumentList.Add("-B");psi.Environment.Remove("PYTHONHOME");psi.Environment.Remove("PYTHONPATH");}
        psi.ArgumentList.Add("-u"); psi.ArgumentList.Add("-m"); psi.ArgumentList.Add("tools.ui_bridge");
        psi.Environment["PYTHONIOENCODING"]="utf-8";
        if (!string.IsNullOrWhiteSpace(Agy)) psi.Environment["YONGLINK_AGY_EXE"]=Agy;
        using var p = new Process { StartInfo=psi };
        if (!p.Start()) throw new InvalidOperationException("Backend start failed");
        current=p;
        bool done=false;
        using var deadline=new CancellationTokenSource(TimeSpan.FromSeconds(execution?240:90));
        try {
            var stderr=p.StandardError.BaseStream.CopyToAsync(Stream.Null,deadline.Token); // drain without retaining raw credentials/logs
            await inputGate.WaitAsync();
            try {
                await p.StandardInput.WriteLineAsync(JsonSerializer.Serialize(request).AsMemory(),deadline.Token);
                await p.StandardInput.FlushAsync(deadline.Token);
                if (!execution) p.StandardInput.Close();
            } finally { inputGate.Release(); }
            string? line;
            while ((line=await p.StandardOutput.ReadLineAsync(deadline.Token)) != null) {
                if(line.Length>1024*1024)throw new InvalidDataException("Backend event too large");
                if(done)throw new InvalidDataException("Unexpected event after completion");
                using var doc=JsonDocument.Parse(line);
                var e=doc.RootElement;
                if (e.GetProperty("type").GetString()=="done") done=true;
                callback(e);
            }
            await p.WaitForExitAsync(deadline.Token);
            await stderr;
            if (p.ExitCode!=0 || !done) throw new InvalidOperationException("Backend request failed");
        } finally {
            if (!p.HasExited) {
                try { p.StandardInput.Close(); } catch (Exception) {}
                try { await p.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(10)); }
                catch (Exception) { try { p.Kill(true); await p.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(5)); } catch (Exception) {} }
            }
            current=null;
        }
    }
    public async Task CancelAsync()
    {
        var p=current;
        if(p==null || p.HasExited) return;
        await inputGate.WaitAsync();
        try { if(current==p && !p.HasExited){await p.StandardInput.WriteLineAsync("{\"action\":\"cancel\"}"); await p.StandardInput.FlushAsync();} }
        catch (IOException) {} catch (InvalidOperationException) {}
        finally { inputGate.Release(); }
    }
}
