using System;
using System.IO;
using System.Security.Cryptography;
using System.Text.Json;

namespace YongLink;

// Dedicated encrypted graph storage, not the existing collaboration/usage DB.
// Integrator must serialize controller calls and enforce trusted IPC ownership.
internal sealed class T019DevelopmentStore
{
    const int MaxBytes=2*1024*1024;
    const int MaxEncrypted=3*1024*1024;
    readonly string root;
    internal T019DevelopmentStore(string? directory=null)
    {
        root=directory??Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"YongLink","development-graphs");
    }
    string PathOf(string id)
    {
        if(!Guid.TryParseExact(id,"N",out _)||id!=id.ToLowerInvariant())throw new InvalidDataException("Graph identity");
        return Path.Combine(root,id+".dpapi");
    }
    static int Version(JsonElement value,string id)
    {
        if(value.ValueKind!=JsonValueKind.Object||value.GetProperty("id").GetString()!=id||
           value.GetProperty("schema").GetInt32()!=1||
           !value.GetProperty("version").TryGetInt32(out int version)||version<0)
            throw new InvalidDataException("Graph envelope");
        return version;
    }
    JsonElement ReadCore(string id,string path)
    {
        if(new FileInfo(path).Length>MaxEncrypted)throw new InvalidDataException("Graph size");
        var cipher=File.ReadAllBytes(path);
        if(cipher.Length>MaxEncrypted)throw new InvalidDataException("Graph size");
        byte[] plain=ChatGptService.Dpapi(cipher,false,MaxBytes);
        try{
            using var doc=JsonDocument.Parse(plain,new JsonDocumentOptions{MaxDepth=48});
            _=Version(doc.RootElement,id);
            return doc.RootElement.Clone();
        }finally{CryptographicOperations.ZeroMemory(plain);}
    }
    internal JsonElement Load(string id)
    {
        string path=PathOf(id);
        using var gate=new FileStream(path+".lock",FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
        return ReadCore(id,path);
    }
    internal void CompareAndSwap(string id,int? expected,JsonElement next)
    {
        string path=PathOf(id);
        int version=Version(next,id);
        if(expected.HasValue?(expected.Value<0||version!=checked(expected.Value+1)):version!=0)
            throw new InvalidDataException("Graph version");
        Directory.CreateDirectory(root);
        using var gate=new FileStream(path+".lock",FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
        if(expected.HasValue?(!File.Exists(path)||Version(ReadCore(id,path),id)!=expected.Value):File.Exists(path))
            throw new InvalidOperationException("Stale graph state");
        byte[] plain=JsonSerializer.SerializeToUtf8Bytes(next);
        string temp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try{
            if(plain.Length>MaxBytes)throw new InvalidDataException("Graph size");
            var cipher=ChatGptService.Dpapi(plain,true,MaxEncrypted);
            using(var file=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
            {file.Write(cipher);file.Flush(true);}
            File.Move(temp,path,expected.HasValue);
        }finally{
            CryptographicOperations.ZeroMemory(plain);
            if(File.Exists(temp))File.Delete(temp);
        }
    }
    internal static void SelfTest()
    {
        string root=Path.Combine(Path.GetTempPath(),"YongLink-t019-store-"+Guid.NewGuid().ToString("N"));
        try{
            var store=new T019DevelopmentStore(root);
            string id=Guid.NewGuid().ToString("N");
            JsonElement Value(int v)=>JsonSerializer.SerializeToElement(new{id,schema=1,version=v,fixture="T019 fixture private state"});
            store.CompareAndSwap(id,null,Value(0));
            store.CompareAndSwap(id,0,Value(1));
            if(store.Load(id).GetProperty("version").GetInt32()!=1)throw new Exception("T019 graph persistence");
            try{store.CompareAndSwap(id,0,Value(1));throw new Exception("T019 stale CAS accepted");}catch(InvalidOperationException){}
            if(System.Text.Encoding.UTF8.GetString(File.ReadAllBytes(store.PathOf(id))).Contains("T019 fixture private state"))
                throw new Exception("T019 plaintext");
        }finally{if(Directory.Exists(root))Directory.Delete(root,true);}
    }
}
