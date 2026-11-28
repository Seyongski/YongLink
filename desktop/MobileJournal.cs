using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Text.Json;
using System.Security.Cryptography;

namespace YongLink;
internal sealed class MobileJournal<T>
{
    readonly string path;readonly Func<T,string> id;
    readonly List<T> rows=new();
    public MobileJournal(string path,Func<T,string> id){
        this.path=path;this.id=id;
        if(File.Exists(path)){
            if(new FileInfo(path).Length>9*1024*1024)throw new InvalidDataException("Journal too large");
            var raw=ChatGptService.Dpapi(File.ReadAllBytes(path),false,8*1024*1024);
            try{rows=JsonSerializer.Deserialize<List<T>>(raw)??throw new InvalidDataException("Journal");}finally{CryptographicOperations.ZeroMemory(raw);}
            if(rows.Count>40)throw new InvalidDataException("Journal count");
        }
    }
    public T[] List()=>rows.ToArray();
    public void Save(T item){
        var next=rows.Where(x=>id(x)!=id(item)).Append(item).TakeLast(40).ToList();
        var raw=JsonSerializer.SerializeToUtf8Bytes(next);string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try{
            if(raw.Length>8*1024*1024)throw new InvalidDataException("Journal size");
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            using(var f=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){f.Write(ChatGptService.Dpapi(raw,true,9*1024*1024));f.Flush(true);}
            File.Move(tmp,path,true);rows.Clear();rows.AddRange(next);
        }finally{CryptographicOperations.ZeroMemory(raw);if(File.Exists(tmp))File.Delete(tmp);}
    }
}
