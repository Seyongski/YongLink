using System;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;

namespace YongLink;

// Property names are the exact version-1 Python request keys.
internal sealed record T017Request(string provider,string account,string? model,string prompt,string workspace,int timeout);
internal sealed record T017Dispatch(string Id,string Sha);
internal sealed record T017QueueReference(string Id,string Sha,ConversationStore.Session Conversation,string TurnId,T017Request Request);

internal sealed partial class T017ReferenceStore
{
    readonly string root;
    internal T017ReferenceStore(string root){this.root=root;}
    static bool IdValid(string id)=>Guid.TryParseExact(id,"N",out _);
    string PathOf(string id)=>IdValid(id)?Path.Combine(root,id+".dpapi"):throw new InvalidDataException("Queue reference id");
    internal T017QueueReference Save(T017Request request,string sha)=>SaveForAttempt(Guid.NewGuid().ToString("N"),request,sha);
    // Orchestrator allocates a stable job id before durable registration. On a lost
    // acknowledgement, return only the exact immutable reference; never replace it.
    internal T017QueueReference SaveForAttempt(string id,T017Request request,string sha){
        if(!Guid.TryParseExact(id,"N",out var guid)||guid.ToString("N")!=id)throw new InvalidDataException("Queue reference id");
        string path=PathOf(id);
        T017QueueReference Existing(){
            var existing=Read(id,sha);
            if(existing.Request!=request)throw new InvalidDataException("Queue reference conflict");
            return existing;
        }
        if(File.Exists(path))return Existing();
        var s=ConversationStore.Create(request.provider,request.account,request.workspace) with{Id=id};
        var turn=new ConversationStore.Turn(Guid.NewGuid().ToString("N"),request.prompt,"","queued",DateTimeOffset.UtcNow);
        s=s with{Turns=new(){turn}};
        var reference=new T017QueueReference(s.Id,sha,s,turn.Id,request);
        Validate(reference,s.Id,sha);
        byte[] raw=JsonSerializer.SerializeToUtf8Bytes(reference);
        Directory.CreateDirectory(root);
        string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try{
            var encrypted=ChatGptService.Dpapi(raw,true);
            using(var f=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){f.Write(encrypted);f.Flush(true);}
            try{File.Move(tmp,path,false);}catch(IOException) when(File.Exists(path)){return Existing();} // immutable, never replace an approved reference
        }finally{CryptographicOperations.ZeroMemory(raw);if(File.Exists(tmp))File.Delete(tmp);}
        return reference;
    }
    internal T017QueueReference Read(string id,string sha){
        string path=PathOf(id);
        if(new FileInfo(path).Length>1024*1024)throw new InvalidDataException("Queue reference size");
        var raw=ChatGptService.Dpapi(File.ReadAllBytes(path),false);
        try{
            var reference=JsonSerializer.Deserialize<T017QueueReference>(raw)??throw new InvalidDataException("Queue reference missing");
            Validate(reference,id,sha);return reference;
        }finally{CryptographicOperations.ZeroMemory(raw);}
    }
    static void Validate(T017QueueReference r,string id,string sha){
        var s=r.Conversation;var q=r.Request;
        if(!IdValid(id)||r.Id!=id||s.Id!=id||r.Sha!=sha||sha.Length!=64||sha.Any(c=>!Uri.IsHexDigit(c))||
           s.Turns.Count!=1||s.Turns[0].Id!=r.TurnId||s.Turns[0].Status!="queued"||s.Turns[0].Request!=q.prompt||
           s.Provider!=q.provider||s.Account!=q.account||s.Workspace!=q.workspace||
           q.provider is not ("codex" or "antigravity-cli")||q.timeout!=120||
           string.IsNullOrWhiteSpace(q.prompt)||q.prompt.Length>8000||q.prompt.Contains('\0')||
           !Path.IsPathFullyQualified(q.workspace))
            throw new InvalidDataException("Queue reference scope mismatch");
    }
    internal static void SelfTest(){
        string path=Path.Combine(Path.GetTempPath(),"YongLink-t017-"+Guid.NewGuid().ToString("N"));
        try{
            var store=new T017ReferenceStore(path);
            var q=new T017Request("codex","fixture",null,"synthetic queue prompt",path,120);
            var sha=new string('a',64);
            var r=store.Save(q,sha);
            if(store.Read(r.Id,sha).Request!=q)throw new Exception("Queue reference round trip");
            if(store.SaveForAttempt(r.Id,q,sha).TurnId!=r.TurnId)throw new Exception("Queue reference replay changed");
            try{store.SaveForAttempt(r.Id,q with{prompt="different"},sha);throw new Exception("Conflicting queue reference accepted");}catch(InvalidDataException){}
            if(System.Text.Encoding.UTF8.GetString(File.ReadAllBytes(store.PathOf(r.Id))).Contains(q.prompt))throw new Exception("Queue plaintext");
            try{store.Read(r.Id,new string('b',64));throw new Exception("Stale queue reference accepted");}catch(InvalidDataException){}
            File.Delete(store.PathOf(r.Id));
            try{store.Read(r.Id,sha);throw new Exception("Deleted queue reference accepted");}catch(FileNotFoundException){}
            string? fixturePython=Environment.GetEnvironmentVariable("YONGLINK_T017_FIXTURE_PYTHON");
            if(!string.IsNullOrWhiteSpace(fixturePython))T017QueueInteropFixture.Verify(fixturePython,path);
        }finally{if(Directory.Exists(path))Directory.Delete(path,true);}
    }
}
