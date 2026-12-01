using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace YongLink;
internal sealed class ChatGptService
{
    const string Auth="https://auth.openai.com/api/accounts/authorize";
    const string Token="https://auth.openai.com/api/accounts/oauth/token";
    const string Revoke="https://auth.openai.com/api/accounts/oauth/revoke";
    const string Keys="https://auth.openai.com/.well-known/jwks.json";
    const string Resource="https://api.openai.com/v1";
    const string Scope="openid profile email offline_access resource.invoke chatgpt.tokens.use.direct";
    const string Required="chatgpt.tokens.use.direct";
    readonly string root;
    readonly SemaphoreSlim gate=new(1,1);
    static readonly HttpClient http=new(new HttpClientHandler{AllowAutoRedirect=false,UseCookies=false}){Timeout=TimeSpan.FromSeconds(35)};
    static ChatGptService(){http.DefaultRequestHeaders.UserAgent.ParseAdd("YongLink/0.1.0");}
    internal sealed record Profile(string Client,string Subject,string Label,string IdToken,string Access,string Refresh,string Scopes,DateTimeOffset Expiry);
    internal sealed record Choice(string Id,string Name);
    internal sealed record Result(string Status,Dictionary<string,long?> Tokens,string? Error,string? ActualModel=null,bool TerminalVerified=false,string? ResponseId=null);
    internal sealed record BoundResult(Result Response,bool Invoked);
    internal sealed class SafeError(string message):Exception(message){}
    public ChatGptService(string? path=null){root=path??Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"YongLink","chatgpt");}
    static string B64(byte[] b)=>Convert.ToBase64String(b).TrimEnd('=').Replace('+','-').Replace('/','_');
    static byte[] Un64(string b)=>Convert.FromBase64String(b.Replace('-','+').Replace('_','/')+new string('=',(4-b.Length%4)%4));
    static string Random()=>B64(RandomNumberGenerator.GetBytes(32));
    static string Str(JsonElement e,string k)=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(k,out var p)&&p.ValueKind==JsonValueKind.String?p.GetString()??"":"";
    static long? Num(JsonElement e,string k)=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(k,out var p)&&p.ValueKind==JsonValueKind.Number&&p.TryGetInt64(out var n)&&n>=0?n:null;
    static JsonElement Prop(JsonElement e,string k)=>e.ValueKind==JsonValueKind.Object&&e.TryGetProperty(k,out var p)?p:default;
    static bool ScopeOk(string s)=>new[]{"resource.invoke",Required}.All(x=>s.Split(' ',StringSplitOptions.RemoveEmptyEntries).Contains(x,StringComparer.Ordinal));
    static bool ClientOk(string s)=>Regex.IsMatch(s,@"^oaiapp_[A-Za-z0-9_-]{1,200}$",RegexOptions.CultureInvariant);
    static string Key(string client,string sub)=>Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(client+"\n"+sub))).ToLowerInvariant();
    public static string Slot(Profile p)=>"siwc-"+Key(p.Client,p.Subject);
    string PathFor(Profile p)=>Path.Combine(root,Key(p.Client,p.Subject)+".dpapi");
    string Host(){
        Directory.CreateDirectory(root);string path=Path.Combine(root,"host-id.txt");
        if(File.Exists(path)){string s=File.ReadAllText(path).Trim();if(s.StartsWith("urn:uuid:")&&Guid.TryParse(s[9..],out _))return s;throw new SafeError("호스트 등록 정보 오류");}
        string value="urn:uuid:"+Guid.NewGuid();using var f=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None);using var w=new StreamWriter(f);w.Write(value);return value;
    }
    [StructLayout(LayoutKind.Sequential)]struct Blob{public int Size;public IntPtr Data;}
    [DllImport("crypt32.dll",SetLastError=true,CharSet=CharSet.Unicode)]static extern bool CryptProtectData(ref Blob input,string? description,IntPtr entropy,IntPtr reserved,IntPtr prompt,uint flags,out Blob output);
    [DllImport("crypt32.dll",SetLastError=true,CharSet=CharSet.Unicode)]static extern bool CryptUnprotectData(ref Blob input,IntPtr description,IntPtr entropy,IntPtr reserved,IntPtr prompt,uint flags,out Blob output);
    [DllImport("kernel32.dll")]static extern IntPtr LocalFree(IntPtr ptr);
    internal static byte[] Dpapi(byte[] bytes,bool protect,int maxBytes=1024*1024){
        var input=new Blob{Size=bytes.Length,Data=Marshal.AllocHGlobal(bytes.Length)};Blob output=default;
        try{Marshal.Copy(bytes,0,input.Data,bytes.Length);
            bool ok=protect?CryptProtectData(ref input,null,IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,1,out output):CryptUnprotectData(ref input,IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,1,out output);
            if(!ok||output.Size<=0||output.Size>maxBytes)throw new SafeError("Windows 보안 저장소 처리 실패");
            var result=new byte[output.Size];Marshal.Copy(output.Data,result,0,result.Length);return result;
        }finally{for(int i=0;i<input.Size;i++)Marshal.WriteByte(input.Data,i,0);Marshal.FreeHGlobal(input.Data);if(output.Data!=IntPtr.Zero){for(int i=0;i<output.Size;i++)Marshal.WriteByte(output.Data,i,0);LocalFree(output.Data);}}
    }
    void Save(Profile p){
        Directory.CreateDirectory(root);string path=PathFor(p),temp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        byte[] raw=JsonSerializer.SerializeToUtf8Bytes(p);
        try{File.WriteAllBytes(temp,Dpapi(raw,true));File.Move(temp,path,true);}finally{CryptographicOperations.ZeroMemory(raw);if(File.Exists(temp))File.Delete(temp);}
    }
    public List<Profile> Profiles(){
        var result=new List<Profile>();if(!Directory.Exists(root))return result;
        foreach(var path in Directory.EnumerateFiles(root,"*.dpapi").Take(100)){
            try{if(new FileInfo(path).Length>1024*1024)continue;byte[] raw=Dpapi(File.ReadAllBytes(path),false);
                try{var p=JsonSerializer.Deserialize<Profile>(raw);if(p!=null&&ClientOk(p.Client)&&!string.IsNullOrWhiteSpace(p.Subject)&&PathFor(p)==path)result.Add(p);}finally{CryptographicOperations.ZeroMemory(raw);}
            }catch(Exception){}
        }
        return result;
    }
    static async Task<byte[]> ReadSmall(HttpResponseMessage r,CancellationToken ct){
        using var src=await r.Content.ReadAsStreamAsync(ct);using var dst=new MemoryStream();byte[] b=new byte[8192];int n;
        while((n=await src.ReadAsync(b.AsMemory(),ct))>0){if(dst.Length+n>2*1024*1024)throw new SafeError("응답 크기 제한 초과");dst.Write(b,0,n);}return dst.ToArray();
    }
    static async Task<JsonElement> JsonRequest(string url,HttpMethod method,Dictionary<string,string>? form,CancellationToken ct,string? access=null){
        using var req=new HttpRequestMessage(method,url);if(form!=null)req.Content=new FormUrlEncodedContent(form);
        if(access!=null)req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",access);
        using var r=await http.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
        if(!r.IsSuccessStatusCode)throw new SafeError("공식 서버 요청 실패 (HTTP "+(int)r.StatusCode+")");
        using var d=JsonDocument.Parse(await ReadSmall(r,ct));return d.RootElement.Clone();
    }
    static (string Subject,string Label) VerifyJwt(string jwt,string client,string? nonce,JsonElement keys,DateTimeOffset now){
        string[] parts=jwt.Split('.');if(parts.Length!=3||jwt.Length>64000)throw new SafeError("ID 토큰 형식 오류");
        using var header=JsonDocument.Parse(Un64(parts[0]));using var body=JsonDocument.Parse(Un64(parts[1]));
        var h=header.RootElement;var b=body.RootElement;string kid=Str(h,"kid");
        if(Str(h,"alg")!="RS256"||kid.Length==0)throw new SafeError("ID 토큰 알고리즘 오류");
        var jwk=keys.GetProperty("keys").EnumerateArray().Where(x=>Str(x,"kid")==kid&&Str(x,"kty")=="RSA"&&(Str(x,"alg")==""||Str(x,"alg")=="RS256")&&(Str(x,"use")==""||Str(x,"use")=="sig")).ToArray();
        if(jwk.Length!=1)throw new SafeError("공개 서명 키 검증 실패");
        using var rsa=RSA.Create();rsa.ImportParameters(new RSAParameters{Modulus=Un64(Str(jwk[0],"n")),Exponent=Un64(Str(jwk[0],"e"))});
        if(rsa.KeySize<2048||!rsa.VerifyData(Encoding.ASCII.GetBytes(parts[0]+"."+parts[1]),Un64(parts[2]),HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1))throw new SafeError("ID 토큰 서명 검증 실패");
        var aud=Prop(b,"aud");bool audience=aud.ValueKind==JsonValueKind.String?aud.GetString()==client:aud.ValueKind==JsonValueKind.Array&&aud.GetArrayLength()==1&&aud[0].GetString()==client;
        string sub=Str(b,"sub");long clock=now.ToUnixTimeSeconds();
        if(Str(b,"iss")!="https://auth.openai.com"||!audience||Num(b,"exp") is not long exp||exp<=clock||sub.Length==0||(nonce!=null&&Str(b,"nonce")!=nonce)||(Num(b,"nbf") is long nbf&&nbf>clock+60)||(Str(b,"azp") is string azp&&azp!=""&&azp!=client))throw new SafeError("ID 토큰 신원·만료 검증 실패");
        string label=Str(b,"email");if(label.Length==0)label="ChatGPT 계정";return (sub,label.Length>160?label[..160]:label);
    }
    static Dictionary<string,string> Query(string q){
        var d=new Dictionary<string,string>(StringComparer.Ordinal);
        foreach(var item in q.TrimStart('?').Split('&',StringSplitOptions.RemoveEmptyEntries)){var a=item.Split('=',2);if(!d.TryAdd(WebUtility.UrlDecode(a[0]),a.Length==2?WebUtility.UrlDecode(a[1]):""))throw new SafeError("중복 콜백 항목");}
        return d;
    }
    static string Encode(Dictionary<string,string> p)=>string.Join("&",p.Select(x=>Uri.EscapeDataString(x.Key)+"="+Uri.EscapeDataString(x.Value)));
    static async Task<Dictionary<string,string>> Callback(TcpListener listener,int port,string state,CancellationToken ct){
        while(true){
            using var conn=await listener.AcceptTcpClientAsync(ct);using var stream=conn.GetStream();
            using var shortCt=CancellationTokenSource.CreateLinkedTokenSource(ct);shortCt.CancelAfter(TimeSpan.FromSeconds(8));
            try{
                var b=new List<byte>();byte[] one=new byte[1];int n;
                while(b.Count<16384&&(n=await stream.ReadAsync(one.AsMemory(),shortCt.Token))>0){
                    b.Add(one[0]);if(b.Count>=4&&b[^4]==13&&b[^3]==10&&b[^2]==13&&b[^1]==10)break;
                }
                string headers=Encoding.ASCII.GetString(b.ToArray());string[] line=headers.Split("\r\n");var start=line[0].Split(' ');
                if(start.Length!=3||start[0]!="GET"||!start[1].StartsWith("/auth/callback?",StringComparison.Ordinal)||!line.Any(x=>x.Equals("Host: 127.0.0.1:"+port,StringComparison.OrdinalIgnoreCase)))continue;
                var q=Query(start[1]["/auth/callback".Length..]);
                if(!q.TryGetValue("state",out var got)||!CryptographicOperations.FixedTimeEquals(Encoding.UTF8.GetBytes(got),Encoding.UTF8.GetBytes(state)))continue;
                const string html="<html><meta charset=utf-8><title>YongLink</title><body>Return to YongLink to finish sign-in. You may close this tab.</body></html>";
                byte[] response=Encoding.UTF8.GetBytes("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'\r\nConnection: close\r\nContent-Length: "+Encoding.UTF8.GetByteCount(html)+"\r\n\r\n"+html);
                await stream.WriteAsync(response.AsMemory(),shortCt.Token);return q;
            }catch(OperationCanceledException) when(!ct.IsCancellationRequested){}catch(IOException){}catch(SafeError){}
        }
    }
    static string Get(Dictionary<string,string> d,string k)=>d.GetValueOrDefault(k,"");
    static Profile FromTokens(JsonElement t,string client,string sub,string label,string id,Profile? old=null){
        string access=Str(t,"access_token"),refresh=Str(t,"refresh_token"),scopes=Str(t,"scope");
        if(refresh=="")refresh=old?.Refresh??"";
        if(scopes=="")scopes=old?.Scopes??"";
        if(!Str(t,"token_type").Equals("Bearer",StringComparison.OrdinalIgnoreCase)||!ScopeOk(scopes)||access.Length==0||refresh.Length==0||Num(t,"expires_in") is not long life||life<=0||life>86400*365)throw new SafeError("ChatGPT 구독 사용 권한 또는 토큰 응답 미확인");
        return new Profile(client,sub,label,id,access,refresh,scopes,DateTimeOffset.UtcNow.AddSeconds(life));
    }
    public async Task<Profile> SignIn(Profile? previous,CancellationToken ct){
        await gate.WaitAsync(ct);try{
            string state=Random(),nonce=Random(),verifier=Random();
            var listener=new TcpListener(IPAddress.Loopback,0);listener.Start();
            try{
                int port=((IPEndPoint)listener.LocalEndpoint).Port;string redirect="http://127.0.0.1:"+port+"/auth/callback";
                var args=new Dictionary<string,string>{{"client_id",previous?.Client??"dynamic_agent_client"},{"ext_agent_host_id",Host()},{"response_type","code"},{"redirect_uri",redirect},{"scope",Scope},{"resource",Resource},{"state",state},{"nonce",nonce},{"code_challenge_method","S256"},{"code_challenge",B64(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)))}};
                if(previous==null)args["agent_name_hint"]="YongLink";else if(previous.IdToken!="")args["id_token_hint"]=previous.IdToken;else if(previous.Label.Contains('@'))args["login_hint"]=previous.Label;
                Process.Start(new ProcessStartInfo(Auth+"?"+Encode(args)){UseShellExecute=true});
                var callback=await Callback(listener,port,state,ct);
                if(callback.ContainsKey("error"))throw new SafeError("사용자 동의가 완료되지 않았습니다.");
                string client=Get(callback,"client_id");if(previous!=null&&client=="")client=previous.Client;
                if(!ClientOk(client)||(previous!=null&&client!=previous.Client)||Get(callback,"code")=="")throw new SafeError("등록 응답이 올바르지 않습니다.");
                var t=await JsonRequest(Token,HttpMethod.Post,new(){{"grant_type","authorization_code"},{"client_id",client},{"code",Get(callback,"code")},{"code_verifier",verifier},{"redirect_uri",redirect},{"resource",Resource}},ct);
                string id=Str(t,"id_token");var keys=await JsonRequest(Keys,HttpMethod.Get,null,ct);
                var (sub,label)=VerifyJwt(id,client,nonce,keys,DateTimeOffset.UtcNow);
                if(previous!=null&&sub!=previous.Subject)throw new SafeError("선택한 계정과 로그인 계정이 다릅니다.");
                var profile=FromTokens(t,client,sub,label,id);Save(profile);return profile;
            }finally{listener.Stop();}
        }finally{gate.Release();}
    }
    async Task<Profile> Access(Profile p,CancellationToken ct){
        // All refreshes are serialized and use only the matching encrypted record.
        var current=Profiles().FirstOrDefault(x=>Slot(x)==Slot(p))??throw new SafeError("계정 연결이 해제되었습니다.");
        if(!ScopeOk(current.Scopes)||current.Refresh==""||current.Access=="")throw new SafeError("공식 계정 로그인 필요");
        if(current.Expiry>DateTimeOffset.UtcNow.AddMinutes(2))return current;
        var t=await JsonRequest(Token,HttpMethod.Post,new(){{"grant_type","refresh_token"},{"client_id",current.Client},{"refresh_token",current.Refresh},{"resource",Resource}},ct);
        string id=Str(t,"id_token");if(id=="")id=current.IdToken;
        else{var keys=await JsonRequest(Keys,HttpMethod.Get,null,ct);var (sub,_)=VerifyJwt(id,current.Client,null,keys,DateTimeOffset.UtcNow);if(sub!=current.Subject)throw new SafeError("갱신 계정 불일치");}
        var next=FromTokens(t,current.Client,current.Subject,current.Label,id,current);Save(next);return next;
    }
    public async Task<List<Choice>> Models(Profile p,CancellationToken ct){
        await gate.WaitAsync(ct);try{
            p=await Access(p,ct);var r=await JsonRequest(Resource+"/models",HttpMethod.Get,null,ct,p.Access);
            var list=r.GetProperty("models").EnumerateArray().Where(x=>Str(x,"visibility")=="list"&&Str(x,"slug")!="").Select(x=>new Choice(Str(x,"slug"),Str(x,"display_name")==""?Str(x,"slug"):Str(x,"display_name"))).DistinctBy(x=>x.Id).ToList();
            if(list.Count==0)throw new SafeError("계정에서 표시 가능한 모델을 제공하지 않았습니다.");return list;
        }finally{gate.Release();}
    }
    static Dictionary<string,long?> Tokens(JsonElement response){
        var u=Prop(response,"usage");return new(){{"input_tokens",Num(u,"input_tokens")},{"output_tokens",Num(u,"output_tokens")},{"thinking_tokens",Num(Prop(u,"output_tokens_details"),"reasoning_tokens")},{"cache_read_tokens",Num(Prop(u,"input_tokens_details"),"cached_tokens")},{"total_tokens",Num(u,"total_tokens")}};
    }
    static string ErrorCode(JsonElement e){
        string c=Str(Prop(Prop(e,"response"),"error"),"code");if(c=="")c=Str(Prop(e,"error"),"code");if(c=="")c=Str(e,"code");
        return c is "subscription_sharing_usage_limit_exceeded" or "subscription_sharing_usage_unavailable"?"구독 사용 제한 · ChatGPT 사용량 설정 확인":"공식 응답 실패";
    }
    sealed class BoundedLines(StreamReader reader){
        readonly char[] buffer=new char[4096];
        int at,count;bool skipLf;
        public async Task<string?> Next(CancellationToken ct){
            var line=new StringBuilder();bool has=false;
            while(true){
                if(at==count){count=await reader.ReadAsync(buffer.AsMemory(),ct);at=0;if(count==0)return has?line.ToString():null;}
                char ch=buffer[at++];
                if(skipLf){skipLf=false;if(ch=='\n')continue;}
                if(ch=='\r'||ch=='\n'){skipLf=ch=='\r';return line.ToString();}
                has=true;
                if(line.Length>=2*1024*1024)throw new SafeError("스트리밍 응답 크기 제한");
                line.Append(ch);
            }
        }
    }
    internal static async Task<Result> ReadEvents(Stream stream,Action<string> delta,CancellationToken ct,string? expectedModel=null){
        using var reader=new StreamReader(stream,Encoding.UTF8);var data=new StringBuilder();long total=0;var empty=Tokens(default);
        var bounded=expectedModel==null?null:new BoundedLines(reader);
        while((bounded==null?await reader.ReadLineAsync(ct):await bounded.Next(ct)) is string line){
            total+=line.Length+(bounded==null?0:1);if(total>16*1024*1024||line.Length>2*1024*1024)throw new SafeError("스트리밍 응답 크기 제한");
            if(line.StartsWith("data:")){data.AppendLine(line[5..].TrimStart());if(data.Length>2*1024*1024)throw new SafeError("이벤트 크기 제한");continue;}
            if(line.Length!=0||data.Length==0)continue;
            string s=data.ToString().Trim();data.Clear();if(s=="[DONE]")break;
            using var doc=JsonDocument.Parse(s);var e=doc.RootElement;
            switch(Str(e,"type")){
                case "response.output_text.delta":delta(Str(e,"delta"));break;
                case "response.completed":
                case "response.incomplete":
                case "response.failed":
                    var response=Prop(e,"response");
                    var actual=Str(response,"model");
                    var completed=Str(e,"type")=="response.completed";
                    var declared=Str(response,"status");
                    var responseId=Str(response,"id");
                    bool exact=expectedModel!=null&&actual==expectedModel&&Regex.IsMatch(responseId,@"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")&&declared==(completed?"completed":Str(e,"type")=="response.incomplete"?"incomplete":"failed");
                    if(expectedModel!=null&&!exact)return new("interrupted",Tokens(response),"공식 모델 또는 종료 상태 확인 불가",actual==""?null:actual);
                    return new(completed?"completed":"failed",Tokens(response),completed?null:Str(e,"type")=="response.incomplete"?"응답 미완료":ErrorCode(e),actual==""?null:actual,exact,exact?responseId:null);
                case "error":return new("failed",Tokens(Prop(e,"response")),ErrorCode(e));
            }
        }
        return new("failed",empty,"완료 이벤트 없이 연결 종료");
    }
    // Legacy direct path kept until LEAD installs the common Host route.
    public async Task<Result> Run(Profile p,string model,string prompt,Action<string> delta,CancellationToken ct){
        await gate.WaitAsync(ct);try{
            p=await Access(p,ct);
            return await RunCore(p,model,prompt,delta,ct,null);
        }finally{gate.Release();}
    }
    async Task<Result> RunCore(Profile p,string model,string prompt,Action<string> delta,CancellationToken ct,string? expectedModel){
        using var req=new HttpRequestMessage(HttpMethod.Post,Resource+"/responses");
        req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",p.Access);
        req.Content=new StringContent(JsonSerializer.Serialize(new{model,input=new[]{new{role="user",content=prompt}},store=false,stream=true}),Encoding.UTF8,"application/json");
        using var r=await http.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
        if(!r.IsSuccessStatusCode){
            try{using var d=JsonDocument.Parse(await ReadSmall(r,ct));return new("failed",Tokens(default),ErrorCode(d.RootElement));}catch(JsonException){return new("failed",Tokens(default),"공식 응답 오류 (HTTP "+(int)r.StatusCode+")");}
        }
        using var stream=await r.Content.ReadAsStreamAsync(ct);return await ReadEvents(stream,delta,ct,expectedModel);
    }
    // Called only by the trusted Host transport while its durable lease and
    // dispatch intent are held. Do not call from public IPC or UI approval data.
    // No accounting here: A06 settles the exact execution/reservation receipt.
    internal async Task<BoundResult> RunBound(string account,string model,string prompt,int timeout,
        Func<CancellationToken,Task<bool>> beforeLaunch,Action<string> delta,CancellationToken ct){
        if(!Regex.IsMatch(account,@"^siwc-[0-9a-f]{64}$")||
           !Regex.IsMatch(model,@"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")||
           string.IsNullOrWhiteSpace(prompt)||prompt.Length>8000||prompt.Contains('\0')||
           timeout<5||timeout>900||beforeLaunch==null)
            throw new ArgumentException("Invalid bound execution");
        using var deadline=CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(TimeSpan.FromSeconds(timeout));
        var token=deadline.Token;bool invoked=false,entered=false;
        try{
            await gate.WaitAsync(token);entered=true;
            var p=Profiles().SingleOrDefault(x=>Slot(x)==account);
            if(p==null)throw new SafeError("계정 연결이 해제되었습니다.");
            p=await Access(p,token);
            if(Slot(p)!=account||!ScopeOk(p.Scopes))throw new SafeError("계정 권한 불일치");
            // Fresh exact official model list, never substitute a display label.
            var models=await JsonRequest(Resource+"/models",HttpMethod.Get,null,token,p.Access);
            if(!models.GetProperty("models").EnumerateArray().Any(x=>Str(x,"visibility")=="list"&&Str(x,"slug")==model))
                throw new SafeError("선택 모델 사용 가능 여부 확인 실패");
            if(!await beforeLaunch(token))throw new SafeError("실행 승인 또는 예약 변경");
            token.ThrowIfCancellationRequested();
            invoked=true;
            var r=await RunCore(p,model,prompt,x=>{try{delta(x);}catch(Exception){}},token,model);
            return new(r.TerminalVerified?r:r with{Status="interrupted"},true);
        }catch(OperationCanceledException){
            // Local stream cancellation is NOT a provider terminal receipt.
            return new(new(invoked?"interrupted":"cancelled",Tokens(default),
                "중단 또는 시간 초과",null,!invoked),invoked);
        }catch(Exception){
            return new(new("interrupted",Tokens(default),"공식 실행 또는 권한 확인 실패"),invoked);
        }finally{if(entered)gate.Release();}
    }
    public async Task<bool> SignOut(Profile p,CancellationToken ct){
        await gate.WaitAsync(ct);try{
            var current=Profiles().FirstOrDefault(x=>Slot(x)==Slot(p))??p;bool ok=false;
            try{using var req=new HttpRequestMessage(HttpMethod.Post,Revoke){Content=new FormUrlEncodedContent(new Dictionary<string,string>{{"token",current.Refresh},{"token_type_hint","refresh_token"},{"client_id",current.Client}})};
                using var r=await http.SendAsync(req,ct);ok=r.StatusCode==HttpStatusCode.OK;
            }catch(Exception){}
            Save(current with{Access="",Refresh="",IdToken="",Scopes="",Expiry=DateTimeOffset.MinValue});return ok;
        }finally{gate.Release();}
    }
    public static void SelfTest(){
        if(!ScopeOk(Scope)||ScopeOk("openid resource.invoke")||ClientOk("dynamic_agent_client")||!ClientOk("oaiapp_fixture"))throw new Exception("SIWC permission gate");
        var sample=Encoding.UTF8.GetBytes("synthetic protected storage");var encrypted=Dpapi(sample,true);if(encrypted.SequenceEqual(sample)||!Dpapi(encrypted,false).SequenceEqual(sample))throw new Exception("DPAPI regression");
        using var rsa=RSA.Create(2048);var kp=rsa.ExportParameters(false);
        var now=DateTimeOffset.UtcNow;string header=B64(JsonSerializer.SerializeToUtf8Bytes(new{alg="RS256",kid="fixture"}));
        string body=B64(JsonSerializer.SerializeToUtf8Bytes(new{iss="https://auth.openai.com",aud="oaiapp_fixture",exp=now.AddMinutes(5).ToUnixTimeSeconds(),sub="synthetic",nonce="nonce"}));
        string jwt=header+"."+body+"."+B64(rsa.SignData(Encoding.ASCII.GetBytes(header+"."+body),HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1));
        using var keys=JsonDocument.Parse(JsonSerializer.Serialize(new{keys=new[]{new{kty="RSA",kid="fixture",n=B64(kp.Modulus!),e=B64(kp.Exponent!)}}}));
        if(VerifyJwt(jwt,"oaiapp_fixture","nonce",keys.RootElement,now).Subject!="synthetic")throw new Exception("JWT positive");
        foreach(var bad in new[]{"wrong",""}){try{VerifyJwt(jwt,"oaiapp_fixture",bad,keys.RootElement,now);throw new Exception("accepted wrong nonce");}catch(SafeError){}}
        try{VerifyJwt(jwt,"oaiapp_other","nonce",keys.RootElement,now);throw new Exception("accepted wrong audience");}catch(SafeError){}
        try{VerifyJwt(jwt,"oaiapp_fixture","nonce",keys.RootElement,now.AddHours(1));throw new Exception("accepted expired token");}catch(SafeError){}
        string events="data: {\"type\":\"response.output_text.delta\",\"delta\":\"OK\"}\n\ndata: {\"type\":\"response.completed\",\"response\":{\"usage\":{\"input_tokens\":3,\"output_tokens\":1,\"total_tokens\":4}}}\n\n";
        string answer="";using var stream=new MemoryStream(Encoding.UTF8.GetBytes(events));var result=ReadEvents(stream,x=>answer+=x,CancellationToken.None).GetAwaiter().GetResult();
        if(answer!="OK"||result.Status!="completed"||result.Tokens["total_tokens"]!=4||result.Tokens["thinking_tokens"]!=null)throw new Exception("SIWC stream regression");
        using var interrupted=new MemoryStream(Encoding.UTF8.GetBytes("data: {\"type\":\"response.output_text.delta\",\"delta\":\"partial\"}\n\n"));
        if(ReadEvents(interrupted,_=>{},CancellationToken.None).GetAwaiter().GetResult().Status!="failed")throw new Exception("false stream completion");
        // Strict adapter fixtures: no real credential, connection or response.
        foreach(var model in new[]{"fixture-model","other-model",""}){
            var terminal="data: "+JsonSerializer.Serialize(new{type="response.completed",response=new{id="resp_fixture",model,status="completed",usage=new{input_tokens=1,total_tokens=2}}})+"\n\n";
            using var bound=new MemoryStream(Encoding.UTF8.GetBytes(terminal));
            var b=ReadEvents(bound,_=>{},CancellationToken.None,"fixture-model").GetAwaiter().GetResult();
            if(b.TerminalVerified!=(model=="fixture-model")||b.Status!=(model=="fixture-model"?"completed":"interrupted")||
               b.Tokens["thinking_tokens"]!=null)throw new Exception("strict model/terminal receipt");
        }
        ActivationA03DirectRequest.SelfTest();
        using var missingId=new MemoryStream(Encoding.UTF8.GetBytes("data: {\"type\":\"response.completed\",\"response\":{\"model\":\"fixture-model\",\"status\":\"completed\"}}\n\n"));
        if(ReadEvents(missingId,_=>{},CancellationToken.None,"fixture-model").GetAwaiter().GetResult().TerminalVerified)
            throw new Exception("missing response ID accepted");
        using var oversized=new MemoryStream(Encoding.UTF8.GetBytes("data: "+new string('x',2*1024*1024)));
        try{ReadEvents(oversized,_=>{},CancellationToken.None,"fixture-model").GetAwaiter().GetResult();throw new Exception("oversized SSE accepted");}catch(SafeError){}
        using var eof=new MemoryStream(Encoding.UTF8.GetBytes("data: [DONE]\n\n"));
        if(ReadEvents(eof,_=>{},CancellationToken.None,"fixture-model").GetAwaiter().GetResult().TerminalVerified)
            throw new Exception("missing bound terminal accepted");

    }
}
