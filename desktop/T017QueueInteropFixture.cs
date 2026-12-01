using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;

// Explicit offline self-test opt-in; no provider execution action is permitted.
internal static class T017QueueInteropFixture
{
    internal static void Verify(string python,string root){
        if(!Path.IsPathFullyQualified(python)||!File.Exists(python))throw new InvalidDataException("Fixture Python path");
        string local=Path.Combine(root,"local");
        Directory.CreateDirectory(local);
        var store=new T017ReferenceStore(Path.Combine(local,"YongLink","conversations","t017-queue"));
        var q=new T017Request("codex","fixture",null,"synthetic interop 한글 😀",root,120);
        JsonElement Call(string action,object request,bool success=true){
            if(action is not ("queue_preview" or "queue_enqueue" or "queue_list" or "queue_cancel" or "queue_retry"))
                throw new InvalidOperationException("Fixture action not allowed");
            var psi=new ProcessStartInfo(python){
                WorkingDirectory=AppContext.BaseDirectory,UseShellExecute=false,CreateNoWindow=true,
                RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
                StandardInputEncoding=new UTF8Encoding(false),StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8};
            foreach(string arg in new[]{"-B","-u","-m","tools.ui_bridge"})psi.ArgumentList.Add(arg);
            psi.Environment["LOCALAPPDATA"]=local;
            psi.Environment["PYTHONIOENCODING"]="utf-8";
            psi.Environment.Remove("PYTHONPATH");psi.Environment.Remove("PYTHONHOME");
            using var p=Process.Start(psi)??throw new InvalidOperationException("Fixture bridge start");
            using var ct=new CancellationTokenSource(TimeSpan.FromSeconds(25));
            try{
                var stdout=p.StandardOutput.ReadToEndAsync(ct.Token);
                var stderr=p.StandardError.BaseStream.CopyToAsync(Stream.Null,ct.Token);
                p.StandardInput.WriteLine(JsonSerializer.Serialize(request));p.StandardInput.Close();
                p.WaitForExitAsync(ct.Token).GetAwaiter().GetResult();
                stderr.GetAwaiter().GetResult();
                var raw=stdout.GetAwaiter().GetResult();
                if(raw.Length>1024*1024)throw new InvalidDataException("Fixture IPC too large");
                var events=raw.Split('\n',StringSplitOptions.RemoveEmptyEntries).Select(line=>{
                    using var doc=JsonDocument.Parse(line);return doc.RootElement.Clone();
                }).ToArray();
                string Kind(JsonElement e)=>e.GetProperty("type").GetString()??"";
                if(!success){
                    if(p.ExitCode!=2||events.Length!=1||Kind(events[0])!="error")
                        throw new Exception("Expected fixture denial");
                    return events[0];
                }
                if(p.ExitCode!=0||events.Length!=2||Kind(events[1])!="done")throw new Exception("Fixture IPC completion "+action);
                return events[0];
            }finally{
                if(!p.HasExited){p.Kill(true);if(!p.WaitForExit(5000))throw new Exception("Fixture IPC cleanup");}
            }
        }
        var sha=Call("queue_preview",new{version=1,action="queue_preview",request=q}).GetProperty("sha256").GetString()!;
        var r=store.Save(q,sha);
        object Enqueue(string action)=>new{version=1,action,job_id=r.Id,request_ref=r.Id,request_sha256=sha,approved=true,request=q};
        var first=Call("queue_enqueue",Enqueue("queue_enqueue")).GetProperty("job");
        var replay=Call("queue_enqueue",Enqueue("queue_enqueue")).GetProperty("job");
        if(first.GetRawText()!=replay.GetRawText()||first.GetProperty("id").GetString()!=r.Id||
           first.GetProperty("state").GetString()!="queued"||first.TryGetProperty("lease",out _))throw new Exception("Fixture queue identity");
        var listed=Call("queue_list",new{version=1,action="queue_list"}).GetProperty("items");
        if(listed.GetArrayLength()!=1||listed[0].GetProperty("id").GetString()!=r.Id)throw new Exception("Fixture queue list");
        var cancelled=Call("queue_cancel",new{version=1,action="queue_cancel",job_id=r.Id}).GetProperty("job");
        if(cancelled.GetProperty("state").GetString()!="cancelled")throw new Exception("Fixture queue cancellation");
        File.Delete(Path.Combine(local,"YongLink","conversations","t017-queue",r.Id+".dpapi"));
        Call("queue_retry",Enqueue("queue_retry"),false);
        if(File.Exists(Path.Combine(local,"YongLink","usage.sqlite3")))throw new Exception("Metadata actions touched usage DB");
        File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"t017-interop-result.txt"),"PASS: C# DPAPI -> Python NDJSON; preview, enqueue, replay, list, cancel, deleted-reference denial; no provider or usage DB.");
    }
}
