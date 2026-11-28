using System;
using System.Linq;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text.Json;

namespace YongLink;
internal sealed class MobileDevices
{
    internal sealed record Device(string Id,string Name,string Hash,DateTimeOffset Expires,string RefreshHash="",DateTimeOffset AccessExpires=default);
    internal sealed record PairRequest(string invite,string name,string token,string refresh);
    internal sealed record RefreshRequest(string refresh,string token,string nextRefresh);
    readonly object gate=new();
    readonly string path;
    List<Device> devices=new();
    string invite="";DateTimeOffset inviteUntil;
    Device? pending;DateTimeOffset pendingUntil;
    internal MobileDevices(string path){
        this.path=path;
        if(File.Exists(path)){
            if(new FileInfo(path).Length>1024*1024)throw new InvalidDataException("Device store size");
            var raw=ChatGptService.Dpapi(File.ReadAllBytes(path),false);
            try{devices=JsonSerializer.Deserialize<List<Device>>(raw)??throw new InvalidDataException("Device store");}finally{CryptographicOperations.ZeroMemory(raw);}
            if(devices.Count>32)throw new InvalidDataException("Device count");
        }
    }
    static string Random()=>Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
    static bool Valid(string? s)=>s!=null&&s.Length==64&&s.All(Uri.IsHexDigit);
    static string Hash(string s)=>Convert.ToHexString(SHA256.HashData(Convert.FromHexString(s)));
    static bool Equal(string a,string b)=>CryptographicOperations.FixedTimeEquals(Convert.FromHexString(a),Convert.FromHexString(b));
    void Save(List<Device> next){
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var raw=JsonSerializer.SerializeToUtf8Bytes(next);string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try{using(var f=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){f.Write(ChatGptService.Dpapi(raw,true));f.Flush(true);}File.Move(tmp,path,true);devices=next;}
        finally{CryptographicOperations.ZeroMemory(raw);if(File.Exists(tmp))File.Delete(tmp);}
    }
    public string Invite(){lock(gate){pending=null;invite=Random();inviteUntil=DateTimeOffset.UtcNow.AddMinutes(5);return invite;}}
    public bool InviteActive(){lock(gate){return invite!=""&&inviteUntil>DateTimeOffset.UtcNow;}}
    public void ClearInvite(){lock(gate){invite="";pending=null;}}
    public Device? Pending(){lock(gate){if(pendingUntil<=DateTimeOffset.UtcNow)pending=null;return pending;}}
    public Device[] List(){lock(gate){return devices.Where(x=>x.Expires>DateTimeOffset.UtcNow).ToArray();}}
    public bool Register(PairRequest r){
        lock(gate){
            if(!Valid(r.invite)||!Valid(r.token)||!Valid(r.refresh)||Equal(r.token,r.refresh)||Equal(r.invite,r.refresh)||r.name==null||string.IsNullOrWhiteSpace(r.name)||r.name.Length>40||r.name.Any(char.IsControl)||invite==""||inviteUntil<=DateTimeOffset.UtcNow||!Equal(invite,r.invite))return false;
            string hash=Hash(r.token);
            if(devices.Any(x=>x.Hash==hash||x.RefreshHash==hash||x.Hash==Hash(r.refresh)||x.RefreshHash==Hash(r.refresh))||Equal(r.token,r.invite))return false;
            invite="";pending=new(Guid.NewGuid().ToString("N"),r.name.Trim(),hash,DateTimeOffset.UtcNow.AddDays(7),Hash(r.refresh),DateTimeOffset.UtcNow.AddMinutes(15));pendingUntil=DateTimeOffset.UtcNow.AddMinutes(5);return true;
        }
    }
    public bool Approve(string id){lock(gate){
        var d=Pending();if(d==null||d.Id!=id)return false;
        var next=List().ToList();if(next.Count>=32)throw new InvalidOperationException("Device limit");
        next.Add(d with{AccessExpires=DateTimeOffset.UtcNow.AddMinutes(15)});Save(next);pending=null;return true;
    }}
    public void Reject(){lock(gate){pending=null;}}
    public void Revoke(string id){lock(gate){Save(devices.Where(x=>x.Id!=id).ToList());}}
    public string? Authenticate(string value){if(!Valid(value))return null;string hash=Hash(value);lock(gate){return devices.FirstOrDefault(x=>x.Expires>DateTimeOffset.UtcNow&&x.AccessExpires>DateTimeOffset.UtcNow&&Equal(x.Hash,hash))?.Id;}}
    public bool Rotate(RefreshRequest r){
        if(!Valid(r.refresh)||!Valid(r.token)||!Valid(r.nextRefresh)||Equal(r.refresh,r.token)||Equal(r.refresh,r.nextRefresh)||Equal(r.token,r.nextRefresh))return false;
        lock(gate){
            string old=Hash(r.refresh),access=Hash(r.token),next=Hash(r.nextRefresh);
            var d=devices.FirstOrDefault(x=>x.Expires>DateTimeOffset.UtcNow&&x.RefreshHash==old);
            if(d==null||devices.Any(x=>x.Hash==access||x.RefreshHash==access||x.Hash==next||x.RefreshHash==next))return false;
            Save(devices.Select(x=>x.Id==d.Id?x with{Hash=access,RefreshHash=next,AccessExpires=DateTimeOffset.UtcNow.AddMinutes(15)}:x).ToList());return true;
        }
    }
    public static void SelfTest(){
        string dir=Path.Combine(Path.GetTempPath(),"YL-device-"+Guid.NewGuid().ToString("N"));
        try{
            string p=Path.Combine(dir,"devices.dpapi");var d=new MobileDevices(p);string invite=d.Invite(),token=Random(),refresh=Random();
            if(!d.Register(new(invite,"fixture",token,refresh))||d.Register(new(invite,"reuse",Random(),Random()))||d.Authenticate(token)!=null)throw new Exception("pair gate");
            var id=d.Pending()!.Id;if(!d.Approve(id)||d.Authenticate(token)!=id||new MobileDevices(p).Authenticate(token)!=id)throw new Exception("pair persistence");
            if(System.Text.Encoding.UTF8.GetString(File.ReadAllBytes(p)).Contains(token))throw new Exception("raw token");
            string token2=Random(),refresh2=Random();if(!d.Rotate(new(refresh,token2,refresh2))||d.Authenticate(token)!=null||d.Authenticate(token2)!=id||d.Rotate(new(refresh,Random(),Random())))throw new Exception("rotation");
            d.Revoke(id);if(d.Authenticate(token2)!=null||new MobileDevices(p).Authenticate(token2)!=null)throw new Exception("revoke");
        }finally{if(Directory.Exists(dir))Directory.Delete(dir,true);}
    }
}
