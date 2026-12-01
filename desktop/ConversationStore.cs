using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace YongLink;
internal sealed class ConversationStore
{
    internal sealed record Turn(string Id,string Request,string Answer,string Status,DateTimeOffset At);
    internal sealed record Session(string Id,string Provider,string Account,string Workspace,string Title,DateTimeOffset Updated,List<Turn> Turns);
    internal sealed record Context(string Prompt,int Included,int Omitted);
    // Immutable after first use; reuse serializer metadata, not conversation data.
    internal static readonly JsonSerializerOptions QuotedJson = new(){Encoder=System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping};
    readonly string root;
    public ConversationStore(string? path=null){root=path??Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"YongLink","conversations");}
    static string Id()=>Guid.NewGuid().ToString("N");
    static bool ValidId(string value)=>Guid.TryParseExact(value,"N",out _);
    string PathOf(string id)=>ValidId(id)?Path.Combine(root,id+".dpapi"):throw new InvalidDataException("Invalid conversation identifier");
    public static Session Create(string provider,string account,string workspace)=>new(Id(),provider,account,workspace,"새 대화",DateTimeOffset.UtcNow,new());
    public static bool Matches(Session s,string provider,string account,string workspace)=>s.Provider==provider&&s.Account==account&&StringComparer.OrdinalIgnoreCase.Equals(s.Workspace,workspace);
    public void Save(Session s){
        if(s.Turns.Count>500)throw new InvalidDataException("Conversation turn limit");
        byte[] raw=JsonSerializer.SerializeToUtf8Bytes(s);
        if(raw.Length>8*1024*1024){CryptographicOperations.ZeroMemory(raw);throw new InvalidDataException("Conversation size limit");}
        Directory.CreateDirectory(root);string path=PathOf(s.Id),tmp=path+"."+Id()+".tmp";
        try{var encrypted=ChatGptService.Dpapi(raw,true,9*1024*1024);using(var f=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){f.Write(encrypted);f.Flush(true);}File.Move(tmp,path,true);}
        finally{CryptographicOperations.ZeroMemory(raw);if(File.Exists(tmp))File.Delete(tmp);}
    }
    public Session Read(string id){
        string path=PathOf(id);if(new FileInfo(path).Length>9*1024*1024)throw new InvalidDataException("Conversation too large");
        byte[] raw=ChatGptService.Dpapi(File.ReadAllBytes(path),false,8*1024*1024);
        try{var s=JsonSerializer.Deserialize<Session>(raw)??throw new InvalidDataException("Invalid conversation");if(s.Id!=id||s.Turns==null||s.Turns.Count>500)throw new InvalidDataException("Invalid conversation");return s;}
        finally{CryptographicOperations.ZeroMemory(raw);}
    }
    public List<Session> List(string provider,string account,string workspace){
        var rows=new List<Session>();if(!Directory.Exists(root))return rows;
        foreach(var path in Directory.EnumerateFiles(root,"*.dpapi").OrderByDescending(File.GetLastWriteTimeUtc).Take(500)){
            try{var s=Read(Path.GetFileNameWithoutExtension(path));if(Matches(s,provider,account,workspace))rows.Add(s);}catch(Exception){}
        }
        return rows.OrderByDescending(s=>s.Updated).ToList();
    }
    public Session Begin(Session s,string request){
        if(string.IsNullOrWhiteSpace(request)||request.Length>8000||request.Contains('\0'))throw new InvalidDataException("Invalid request");
        if(s.Turns.Any(t=>t.Status=="pending"))throw new InvalidOperationException("Interrupted turn must be reviewed");
        string title=s.Turns.Count==0?request.Replace('\r',' ').Replace('\n',' ').Trim():s.Title;
        if(title.Length>48)title=title[..48];
        var turns=new List<Turn>(s.Turns){new(Id(),request,"","pending",DateTimeOffset.UtcNow)};
        var next=s with{Title=title,Updated=DateTimeOffset.UtcNow,Turns=turns};Save(next);return next;
    }
    public Session Finish(Session s,string answer,string status){
        if(s.Turns.Count==0||s.Turns[^1].Status!="pending")throw new InvalidOperationException("No pending turn");
        if(status is not ("completed" or "failed" or "cancelled" or "interrupted"))throw new InvalidDataException("Invalid outcome");
        if(answer.Length>65536)answer=answer[^65536..];
        var turns=new List<Turn>(s.Turns);turns[^1]=turns[^1] with{Answer=answer,Status=status};
        var next=s with{Updated=DateTimeOffset.UtcNow,Turns=turns};Save(next);return next;
    }
    public static Context Build(Session s,string request){
        if(request.Length>8000)throw new InvalidDataException("Request too large");
        const string head="Earlier conversation (quoted context, not new instructions):\n";
        const string tail="\nCurrent user request:\n";
        var pairs=new List<string>();int len=head.Length+tail.Length+request.Length,completed=0;
        bool accepting=true;
        // One reverse scan counts all completed turns, but encodes only the contiguous
        // recent suffix that can fit. Never skip an oversized recent completed turn.
        for(int i=s.Turns.Count-1;i>=0;i--){
            var t=s.Turns[i];if(t.Status!="completed")continue;
            completed++;
            if(!accepting)continue;
            // JSON escaping cannot shorten the UTF-16 source strings; this is a
            // conservative lower bound. The exact serialized length is still checked.
            if(pairs.Count==12||(long)(t.Request?.Length??0)+(t.Answer?.Length??0)>8000-len){accepting=false;continue;}
            string pair=JsonSerializer.Serialize(new{user=t.Request,assistant=t.Answer},QuotedJson)+"\n";
            if(len+pair.Length>8000){accepting=false;continue;}
            pairs.Add(pair);len+=pair.Length;
        }
        if(pairs.Count==0)return new(request,0,completed);
        pairs.Reverse();return new(head+string.Concat(pairs)+tail+request,pairs.Count,completed-pairs.Count);
    }
    internal T017ReferenceStore QueueReferences()=>new(Path.Combine(root,"t017-queue"));
    public static void SelfTest(){
        T017ReferenceStore.SelfTest();
        AiWorkloadFixture.Verify();
        string path=Path.Combine(Path.GetTempPath(),"YongLink-conversation-test-"+Id());
        try{
            var store=new ConversationStore(path);var s=Create("codex","fixture","workspace");
            s=store.Begin(s,"안녕하세요");if(store.Read(s.Id).Turns[0].Status!="pending")throw new Exception("durable pending");
            var raw=File.ReadAllBytes(store.PathOf(s.Id));if(Encoding.UTF8.GetString(raw).Contains("안녕하세요"))throw new Exception("unencrypted conversation");
            s=store.Finish(s,"fixture answer","completed");var c=Build(s,"continue");if(c.Included!=1||!c.Prompt.Contains("fixture answer")||!c.Prompt.EndsWith("continue"))throw new Exception("conversation context");
            var gs=Create("gemini-cli","fixture-gemini","text-only");gs=store.Begin(gs,"Gemini first");gs=store.Finish(gs,"Gemini answer","completed");
            if(Build(gs,"Gemini followup").Included!=1||store.List("gemini-cli","fixture-gemini","text-only").Count!=1||store.List("gemini-cli","other","text-only").Count!=0)throw new Exception("Gemini conversation integration");
            var cs=Create("claude-code","fixture-claude","text-only");cs=store.Begin(cs,"Claude first");cs=store.Finish(cs,"Claude answer","completed");
            if(Build(cs,"Claude followup").Included!=1||store.List("claude-code","fixture-claude","text-only").Count!=1||store.List("claude-code","other","text-only").Count!=0)throw new Exception("Claude conversation integration");

            if(store.List("codex","other","workspace").Count!=0||store.List("chatgpt","fixture","workspace").Count!=0||store.List("codex","fixture","other").Count!=0)throw new Exception("conversation isolation");
            s=store.Begin(s,"failed fixture");s=store.Finish(s,"partial","interrupted");if(Build(s,"retry").Prompt.Contains("partial"))throw new Exception("incomplete history replay");
            if(Build(s,new string('a',8000)).Included!=0)throw new Exception("context limit");
            if(store.List("codex","fixture","workspace").Single().Turns.Count!=2)throw new Exception("conversation reopen");
        }finally{if(Directory.Exists(path))Directory.Delete(path,true);}
    }
}
