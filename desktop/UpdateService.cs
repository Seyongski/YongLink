using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;
internal static class UpdateService
{
    public const string Repository="https://github.com/Seyongski/YongLink";
    const string Api="https://api.github.com/repos/Seyongski/YongLink/releases/latest";
    const long MaxInstaller=512L*1024*1024;
    static readonly HttpClient Client=new(new HttpClientHandler{AllowAutoRedirect=false,UseCookies=false}){Timeout=TimeSpan.FromSeconds(30)};
    static UpdateService(){Client.DefaultRequestHeaders.UserAgent.ParseAdd("YongLink-Updater/1.0");}
    internal sealed record Candidate(string Version,Uri Installer,string Hash,long Bytes);
    public static string Current=> (Assembly.GetExecutingAssembly().GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion??"0.0.0").Split('+')[0];
    static readonly Regex Semver=new(@"^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-(alpha|beta|rc)\.(0|[1-9][0-9]{0,5}))?$",RegexOptions.CultureInvariant);
    static (Version Core,int Rank,int Seq) ParseVersion(string s){
        var m=Semver.Match(s);if(!m.Success)throw new InvalidDataException("Unsupported version");
        return (new Version(int.Parse(m.Groups[1].Value),int.Parse(m.Groups[2].Value),int.Parse(m.Groups[3].Value)),m.Groups[4].Value switch{"alpha"=>0,"beta"=>1,"rc"=>2,_=>3},m.Groups[5].Success?int.Parse(m.Groups[5].Value):0);
    }
    internal static bool NewerStable(string current,string next){
        var a=ParseVersion(current);var b=ParseVersion(next);
        if(b.Rank!=3)return false;int c=b.Core.CompareTo(a.Core);return c>0||(c==0&&a.Rank<3);
    }
    static string S(JsonElement x,string key)=>x.GetProperty(key).GetString()??throw new InvalidDataException("Missing value");
    static Uri Asset(string version,string suffix)=>new(Repository+"/releases/download/v"+version+"/YongLink-"+version+"-win-x64-"+suffix);
    static JsonElement AssetEntry(JsonElement release,Uri expected){
        var entries=release.GetProperty("assets").EnumerateArray().Where(x=>S(x,"name")==Path.GetFileName(expected.AbsolutePath)).ToArray();
        if(entries.Length!=1||S(entries[0],"browser_download_url")!=expected.AbsoluteUri||S(entries[0],"state")!="uploaded")throw new InvalidDataException("Unexpected release asset");
        return entries[0];
    }
    static bool Allowed(Uri uri)=>uri.Scheme=="https"&&uri.IsDefaultPort&&string.IsNullOrEmpty(uri.UserInfo)&&(
        uri.Host=="api.github.com"||uri.Host=="github.com"||uri.Host=="release-assets.githubusercontent.com"||uri.Host=="objects.githubusercontent.com");
    static async Task<HttpResponseMessage> Request(Uri uri,CancellationToken ct,bool notFound=false){
        for(int i=0;i<6;i++){
            if(!Allowed(uri))throw new InvalidDataException("Untrusted download host");
            using var req=new HttpRequestMessage(HttpMethod.Get,uri);
            var response=await Client.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
            if((int)response.StatusCode is 301 or 302 or 303 or 307 or 308){
                var next=response.Headers.Location;response.Dispose();if(next==null)throw new InvalidDataException("Invalid redirect");
                uri=next.IsAbsoluteUri?next:new Uri(uri,next);continue;
            }
            if(notFound&&response.StatusCode==HttpStatusCode.NotFound)return response;
            if(!response.IsSuccessStatusCode){response.Dispose();throw new HttpRequestException("Release request failed");}
            return response;
        }
        throw new InvalidDataException("Too many redirects");
    }
    static async Task<byte[]> Small(HttpResponseMessage response,CancellationToken ct){
        using var src=await response.Content.ReadAsStreamAsync(ct);using var dst=new MemoryStream();var b=new byte[8192];
        int n;while((n=await src.ReadAsync(b.AsMemory(),ct))>0){if(dst.Length+n>1024*1024)throw new InvalidDataException("Metadata too large");dst.Write(b,0,n);}return dst.ToArray();
    }
    static readonly string[] Gates={"backend_regression","package_smoke","clean_windows_install_reinstall_uninstall","provider_live_auth","security_review","redistribution_review","defender_scan","signatures_verified"};
    internal static Candidate ValidateManifest(JsonElement release,JsonElement manifest,string current){
        if(release.GetProperty("draft").GetBoolean()||release.GetProperty("prerelease").GetBoolean())throw new InvalidDataException("Not stable");
        string tag=S(release,"tag_name");if(!tag.StartsWith("v",StringComparison.Ordinal))throw new InvalidDataException("Bad tag");
        string v=tag[1..];if(!NewerStable(current,v)||S(manifest,"version")!=v||S(manifest,"channel")!="stable"||!manifest.GetProperty("public_ready").GetBoolean())throw new InvalidDataException("Release not eligible");
        if(!Regex.IsMatch(S(manifest,"source_commit"),"^[0-9a-f]{40}$")||Gates.Any(g=>!manifest.GetProperty("gates").GetProperty(g).GetBoolean()))throw new InvalidDataException("Incomplete QA");
        Uri uri=Asset(v,"setup.exe");var asset=AssetEntry(release,uri);
        var rows=manifest.GetProperty("artifacts").EnumerateArray().Where(x=>S(x,"name")==Path.GetFileName(uri.AbsolutePath)).ToArray();
        if(rows.Length!=1)throw new InvalidDataException("Installer metadata missing");
        string hash=S(rows[0],"sha256");long bytes=rows[0].GetProperty("bytes").GetInt64();
        if(!Regex.IsMatch(hash,"^[0-9a-f]{64}$")||bytes<=0||bytes>MaxInstaller||asset.GetProperty("size").GetInt64()!=bytes)throw new InvalidDataException("Invalid installer metadata");
        if(asset.TryGetProperty("digest",out var digest)&&digest.ValueKind==JsonValueKind.String&&digest.GetString()!="sha256:"+hash)throw new InvalidDataException("GitHub digest mismatch");
        return new Candidate(v,uri,hash,bytes);
    }
    public static async Task<Candidate?> Check(CancellationToken ct){
        using var response=await Request(new Uri(Api),ct,true);if(response.StatusCode==HttpStatusCode.NotFound)return null;
        using var release=JsonDocument.Parse(await Small(response,ct));var r=release.RootElement;
        if(r.GetProperty("draft").GetBoolean()||r.GetProperty("prerelease").GetBoolean())return null;
        string tag=S(r,"tag_name");if(!tag.StartsWith("v",StringComparison.Ordinal)||!NewerStable(Current,tag[1..]))return null;
        var uri=Asset(tag[1..],"release-manifest.json");AssetEntry(r,uri);
        using var mf=await Request(uri,ct);using var manifest=JsonDocument.Parse(await Small(mf,ct));
        return ValidateManifest(r,manifest.RootElement,Current);
    }

    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
    struct TrustFile { public uint Size; [MarshalAs(UnmanagedType.LPWStr)]public string Path;public IntPtr File,Subject; }
    [StructLayout(LayoutKind.Sequential)]
    struct TrustData { public uint Size;public IntPtr Policy,Client;public uint Ui,Revocation,Choice;public IntPtr File;public uint StateAction;public IntPtr State,Url;public uint Flags,Context;public IntPtr SignatureSettings; }
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern int WinVerifyTrust(IntPtr hwnd,ref Guid action,ref TrustData data);
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern IntPtr WTHelperProvDataFromStateData(IntPtr state);
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern IntPtr WTHelperGetProvSignerFromChain(IntPtr data,uint index,[MarshalAs(UnmanagedType.Bool)]bool counter,uint counterIndex);
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern IntPtr WTHelperGetProvCertFromChain(IntPtr signer,uint index);
    [StructLayout(LayoutKind.Sequential)]
    struct ProviderCertHead { public uint Size;public IntPtr Certificate; }
    internal static string? TrustedSigner(string file){
        var info=new TrustFile{Size=(uint)Marshal.SizeOf<TrustFile>(),Path=file};
        IntPtr ptr=Marshal.AllocHGlobal(Marshal.SizeOf<TrustFile>());Marshal.StructureToPtr(info,ptr,false);
        var action=new Guid("00AAC56B-CD44-11d0-8CC2-00C04FC295EE");
        var data=new TrustData{Size=(uint)Marshal.SizeOf<TrustData>(),Ui=2,Revocation=1,Choice=1,File=ptr,StateAction=1,Flags=0x80};
        try{
            if(WinVerifyTrust(new IntPtr(-1),ref action,ref data)!=0)return null;
            IntPtr provider=WTHelperProvDataFromStateData(data.State);if(provider==IntPtr.Zero)return null;
            IntPtr signer=WTHelperGetProvSignerFromChain(provider,0,false,0);if(signer==IntPtr.Zero)return null;
            IntPtr cert=WTHelperGetProvCertFromChain(signer,0);if(cert==IntPtr.Zero)return null;
            IntPtr context=Marshal.PtrToStructure<ProviderCertHead>(cert).Certificate;if(context==IntPtr.Zero)return null;
            #pragma warning disable SYSLIB0057
            using var certificate=new X509Certificate2(context);
            #pragma warning restore SYSLIB0057
            return Convert.ToHexString(SHA256.HashData(certificate.RawData));
        }catch(CryptographicException){return null;}
        finally{data.StateAction=2;WinVerifyTrust(new IntPtr(-1),ref action,ref data);Marshal.DestroyStructure<TrustFile>(ptr);Marshal.FreeHGlobal(ptr);}
    }
    public static async Task<string> Download(Candidate c,CancellationToken ct,IProgress<string>? progress=null){
        if(!NewerStable(Current,c.Version)||c.Installer!=Asset(c.Version,"setup.exe"))throw new InvalidDataException("Invalid update target");
        // Trust anchor is the existing signed installed app, never a certificate supplied by GitHub.
        string anchor=TrustedSigner(Environment.ProcessPath!)??throw new InvalidOperationException("현재 앱이 신뢰된 코드 서명으로 서명되지 않았습니다. 자동 다운로드가 차단되었습니다.");
        string root=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"YongLink","updates",Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);string file=Path.Combine(root,Path.GetFileName(c.Installer.AbsolutePath)),part=file+".partial";
        try{
            using var response=await Request(c.Installer,ct);
            if(response.Content.Headers.ContentLength is long length&&length!=c.Bytes)throw new InvalidDataException("Download length mismatch");
            using var hash=IncrementalHash.CreateHash(HashAlgorithmName.SHA256);long total=0;
            using(var src=await response.Content.ReadAsStreamAsync(ct))
            using(var dst=new FileStream(part,FileMode.CreateNew,FileAccess.Write,FileShare.None,65536,true)){
                byte[] buffer=new byte[65536];int n;int last=-1;
                while((n=await src.ReadAsync(buffer.AsMemory(),ct))>0){total+=n;if(total>c.Bytes||total>MaxInstaller)throw new InvalidDataException("Oversized installer");hash.AppendData(buffer,0,n);await dst.WriteAsync(buffer.AsMemory(0,n),ct);int pct=(int)(100*total/c.Bytes);if(pct/5!=last){last=pct/5;progress?.Report("다운로드 "+pct+"%");}}
            }
            if(total!=c.Bytes||!Convert.ToHexString(hash.GetHashAndReset()).Equals(c.Hash,StringComparison.OrdinalIgnoreCase))throw new InvalidDataException("SHA-256 mismatch");
            if(!string.Equals(TrustedSigner(part),anchor,StringComparison.Ordinal))throw new InvalidDataException("Publisher signature mismatch");
            if(FileVersionInfo.GetVersionInfo(part).ProductVersion!=c.Version)throw new InvalidDataException("Signed installer version mismatch");
            File.Move(part,file);return file;
        }catch{try{if(File.Exists(part))File.Delete(part);if(Directory.Exists(root)&&!Directory.EnumerateFileSystemEntries(root).Any())Directory.Delete(root);}catch(IOException){}throw;}
    }

    public static string SigningStatus(){
        int eligible=0,withKey=0,trusted=0;
        foreach(var loc in new[]{StoreLocation.CurrentUser,StoreLocation.LocalMachine}){
            try{using var store=new X509Store(StoreName.My,loc);store.Open(OpenFlags.ReadOnly|OpenFlags.OpenExistingOnly);
                foreach(var c in store.Certificates){using(c){
                    if(!c.Extensions.OfType<X509EnhancedKeyUsageExtension>().Any(e=>e.EnhancedKeyUsages.Cast<Oid>().Any(o=>o.Value=="1.3.6.1.5.5.7.3.3")))continue;
                    eligible++;if(!c.HasPrivateKey||DateTime.Now<c.NotBefore||DateTime.Now>c.NotAfter)continue;withKey++;
                    using var chain=new X509Chain();chain.ChainPolicy.ApplicationPolicy.Add(new Oid("1.3.6.1.5.5.7.3.3"));chain.ChainPolicy.RevocationMode=X509RevocationMode.Online;
                    if(chain.Build(c))trusted++;
                }}
            }catch(CryptographicException){}
        }
        return $"Code-signing EKU certificates={eligible}; current valid with private key={withKey}; trusted chains={trusted}";
    }
    public static void SelfTest(){
        if(!NewerStable("0.1.0-alpha.2","0.1.0")||NewerStable("0.1.0","0.1.0")||NewerStable("0.2.0","0.1.0")||NewerStable("0.1.0","0.2.0-beta.1"))throw new Exception("version regression");
        string v="0.2.0";string h=new string('a',64);var url=Asset(v,"setup.exe");
        using var release=JsonDocument.Parse(JsonSerializer.Serialize(new{tag_name="v"+v,draft=false,prerelease=false,assets=new[]{new{name=Path.GetFileName(url.AbsolutePath),browser_download_url=url.AbsoluteUri,state="uploaded",size=1024,digest="sha256:"+h}}}));
        var gates=Gates.ToDictionary(x=>x,x=>true);
        string Make(bool ready)=>JsonSerializer.Serialize(new{version=v,channel="stable",source_commit=new string('b',40),public_ready=ready,gates,artifacts=new[]{new{name=Path.GetFileName(url.AbsolutePath),bytes=1024,sha256=h}}});
        using var good=JsonDocument.Parse(Make(true));if(ValidateManifest(release.RootElement,good.RootElement,"0.1.0").Hash!=h)throw new Exception("manifest regression");
        using var bad=JsonDocument.Parse(Make(false));try{ValidateManifest(release.RootElement,bad.RootElement,"0.1.0");throw new Exception("accepted blocked release");}catch(InvalidDataException){}
        gates["defender_scan"]=false;using var blocked=JsonDocument.Parse(Make(true));try{ValidateManifest(release.RootElement,blocked.RootElement,"0.1.0");throw new Exception("accepted failed gate");}catch(InvalidDataException){}
        if(Allowed(new Uri("https://github.com.example.org/file"))||Allowed(new Uri("http://github.com/file"))||Allowed(new Uri("https://github.com:8443/file")))throw new Exception("redirect policy regression");
        string tmp=Path.GetTempFileName();try{File.WriteAllText(tmp,"not a signed executable");if(TrustedSigner(tmp)!=null)throw new Exception("accepted unsigned file");}finally{File.Delete(tmp);}
    }
}
