using System;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;

// Read-only metadata discovery: no shell, checkout, fetch, config or repository mutation.
internal static class T022GitWorkspace
{
    internal sealed record Info(string Root,string Branch,string Sha);
    internal static async Task<Info?> ReadAsync(string folder,CancellationToken ct)
    {
        if(!T022ProjectPolicy.ValidPath(folder))return null;
        try{
            var root=await Query(folder,ct,"rev-parse","--show-toplevel");
            if(root==null||!T022ProjectPolicy.ValidPath(root))return null;
            var branch=await Query(root,ct,"symbolic-ref","--quiet","--short","HEAD");
            var sha=await Query(root,ct,"rev-parse","--verify","HEAD");
            // Recheck branch, in case it changed during the read.
            var check=await Query(root,ct,"symbolic-ref","--quiet","--short","HEAD");
            var checkSha=await Query(root,ct,"rev-parse","--verify","HEAD");
            return branch!=null&&sha!=null&&branch==check&&sha==checkSha&&T022ProjectPolicy.ValidBranch(branch)&&T022ProjectPolicy.ValidSha(sha)?new(Path.GetFullPath(root),branch,sha):null;
        }catch(OperationCanceledException)when(ct.IsCancellationRequested){throw;}
        catch(Exception){return null;}
    }
    static string? ResolveGit(){
        // Prefer the installed Git for Windows. Do not search the selected repo for executables.
        foreach(var folder in new[]{Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86)}){
            if(string.IsNullOrEmpty(folder))continue;
            var exe=Path.Combine(folder,"Git","cmd","git.exe");if(File.Exists(exe))return exe;
        }
        foreach(var raw in (Environment.GetEnvironmentVariable("PATH")??"").Split(Path.PathSeparator)){
            var folder=raw.Trim().Trim('"');
            if(!Path.IsPathFullyQualified(folder))continue;
            var exe=Path.Combine(folder,"git.exe");if(File.Exists(exe))return exe;
        }
        return null;
    }
    static async Task<string?> Query(string directory,CancellationToken ct,params string[] args)
    {
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(5));
        var git=ResolveGit();if(git==null)return null;
        var psi=new ProcessStartInfo(git){WorkingDirectory=directory,UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true};
        psi.Environment["GIT_OPTIONAL_LOCKS"]="0";
        psi.Environment["GIT_TERMINAL_PROMPT"]="0";
        // Ignore inherited repository overrides; inspect only the selected folder.
        foreach(var k in new[]{"GIT_DIR","GIT_WORK_TREE","GIT_COMMON_DIR","GIT_INDEX_FILE","GIT_NAMESPACE"})psi.Environment.Remove(k);
        foreach(var arg in args)psi.ArgumentList.Add(arg);
        using var p=Process.Start(psi);if(p==null)return null;
        try{
            var stdout=p.StandardOutput.ReadToEndAsync(timeout.Token);
            var stderr=p.StandardError.ReadToEndAsync(timeout.Token);
            await p.WaitForExitAsync(timeout.Token);
            var result=(await stdout).Trim();await stderr;
            return p.ExitCode==0&&result.Length is >0 and <=4096&&!result.Contains('\n')&&!result.Contains('\r')?result:null;
        }finally{if(!p.HasExited){try{p.Kill(true);}catch(InvalidOperationException){}await p.WaitForExitAsync(CancellationToken.None);}}
    }
}
