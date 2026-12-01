using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;
using System.Threading.Tasks;

namespace YongLink;

// A separate DPAPI draft catalog; no implicit migration of T012/T019 or usage DB.
// Lock only on explicit write, atomic replacement, durable idempotency receipt.
internal sealed class T022AdapterDraft
{
    internal sealed record Receipt(string Digest, string ProjectId);
    internal sealed record State(long Version, Dictionary<string,JsonElement> Projects,
        Dictionary<string,Receipt> Receipts);
    readonly string path;
    const int PlainLimit=2*1024*1024, CipherLimit=3*1024*1024;
    internal T022AdapterDraft(string? root=null)
    {
        path=Path.Combine(root??Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "YongLink","t022-drafts"),"catalog.dpapi");
    }
    internal State Read()
    {
        if(!File.Exists(path))return new(0,new(),new());
        if(new FileInfo(path).Length>CipherLimit)throw new InvalidDataException("Draft catalog size");
        var cipher=File.ReadAllBytes(path);
        if(cipher.Length>CipherLimit)throw new InvalidDataException("Draft catalog size");
        var raw=ChatGptService.Dpapi(cipher,false,PlainLimit);
        try{
            var state=JsonSerializer.Deserialize<State>(raw)??throw new InvalidDataException("Draft catalog");
            if(state.Version<0||state.Projects==null||state.Receipts==null)throw new InvalidDataException("Draft catalog");
            return state;
        }finally{CryptographicOperations.ZeroMemory(raw);}
    }
    // Explicit private cutover only. The original ciphertext is never replaced.
    // A durable marker fences legacy writes even if the app or import crashes.
    // Older versions must be retired by the LEAD before this operation.
    internal bool RuntimeCutoverPending
    {
        get{
            try{File.GetAttributes(path+".runtime-cutover");return true;}
            catch(FileNotFoundException){return false;}
            catch(DirectoryNotFoundException){return false;}
        }
    }
    internal sealed record MigrationCopy(string OriginalPath,string Path,string Sha256,long Version,string[] ProjectIds,string[] ReceiptIds);
    internal async Task<T> WithMigrationCopyAsync<T>(string backupDirectory,Func<MigrationCopy,Task<T>> importAndVerify)
    {
        ArgumentNullException.ThrowIfNull(importAndVerify);
        if(!Directory.Exists(backupDirectory)||(File.GetAttributes(backupDirectory)&FileAttributes.ReparsePoint)!=0)
            throw new InvalidDataException("Dedicated private backup directory required");
        Directory.CreateDirectory(System.IO.Path.GetDirectoryName(path)!);
        using var gate=new FileStream(path+".lock",FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
        var state=Read();
        var cipher=File.Exists(path)?File.ReadAllBytes(path):Array.Empty<byte>();
        if(cipher.Length>CipherLimit||(File.Exists(path)&&cipher.Length==0))throw new InvalidDataException("Draft catalog size");
        var sha=Convert.ToHexString(SHA256.HashData(cipher)).ToLowerInvariant();
        var backup=System.IO.Path.Combine(backupDirectory,"catalog.dpapi");
        string marker=path+".runtime-cutover";
        if(RuntimeCutoverPending){
            // Restart must use the retained verified copy. Do not silently
            // re-import a different source or automatically roll back a cutover.
            if(new FileInfo(marker).Length!=64||File.ReadAllText(marker)!=sha)
                throw new InvalidDataException("Legacy cutover source changed");
            if(cipher.Length>0&&(!File.Exists(backup)||new FileInfo(backup).Length!=cipher.Length||
                Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(backup))).ToLowerInvariant()!=sha))
                throw new InvalidDataException("Retained encrypted backup missing or changed");
            if(cipher.Length==0&&File.Exists(backup))throw new InvalidDataException("Unexpected backup");
        }else{
            if(Directory.EnumerateFileSystemEntries(backupDirectory).Any())
                throw new InvalidDataException("Empty dedicated backup directory required");
            if(cipher.Length>0){
                using(var f=new FileStream(backup,FileMode.CreateNew,FileAccess.Write,FileShare.None)){f.Write(cipher);f.Flush(true);}
                if(Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(backup))).ToLowerInvariant()!=sha)
                    throw new IOException("Backup verification failed");
            }
            // The marker is set before any possible canonical mutation.
            // A partial marker fails closed; never erase it on error/timeout.
            using(var f=new FileStream(marker,FileMode.CreateNew,FileAccess.Write,FileShare.None)){
                f.Write(System.Text.Encoding.ASCII.GetBytes(sha));f.Flush(true);
            }
        }
        return await importAndVerify(new(path,backup,sha,state.Version,state.Projects.Keys.OrderBy(x=>x,StringComparer.Ordinal).ToArray(),
            state.Receipts.Keys.OrderBy(x=>x,StringComparer.Ordinal).ToArray()));
    }
    internal State Save(long expected,string requestId,string digest,string id,JsonElement project)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        using var gate=new FileStream(path+".lock",FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
        if(RuntimeCutoverPending)throw new InvalidOperationException("Runtime cutover: legacy writes retired");
        var state=Read();
        if(state.Receipts.TryGetValue(requestId,out var receipt)){
            if(receipt.Digest!=digest)throw new InvalidOperationException("Request identity conflict");
            return state;
        }
        if(state.Version!=expected)throw new InvalidOperationException("Stale draft catalog");
        // Do not evict idempotency receipts or silently overwrite existing data.
        if(state.Receipts.Count>=4096||(!state.Projects.ContainsKey(id)&&state.Projects.Count>=100))
            throw new InvalidDataException("Draft catalog capacity");
        state.Projects[id]=project.Clone();
        state.Receipts.Add(requestId,new(digest,id));
        state=state with{Version=checked(state.Version+1)};
        var raw=JsonSerializer.SerializeToUtf8Bytes(state);
        string temp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try{
            if(raw.Length>PlainLimit)throw new InvalidDataException("Draft catalog size");
            var cipher=ChatGptService.Dpapi(raw,true,CipherLimit);
            using(var f=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){f.Write(cipher);f.Flush(true);}
            File.Move(temp,path,true);
            return state;
        }finally{CryptographicOperations.ZeroMemory(raw);if(File.Exists(temp))File.Delete(temp);}
    }
}
