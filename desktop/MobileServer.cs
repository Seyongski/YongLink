using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Hosting.Server;
using Microsoft.AspNetCore.Hosting.Server.Features;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.AspNetCore.SignalR;
using Microsoft.AspNetCore.Http.Connections;

namespace YongLink;
internal sealed class MobileServer : IAsyncDisposable
{
    internal sealed record Request(string provider,string model,string prompt,string? requestId=null,string? previousId=null){[System.Text.Json.Serialization.JsonIgnore] public string Owner {get;init;}="legacy";}
    internal sealed record Reply(int Code,object Data);
    readonly Func<string,Request?,CancellationToken,Task<Reply>> dispatch;
    volatile bool stopped;
    readonly byte[] key=RandomNumberGenerator.GetBytes(32);
    readonly SemaphoreSlim slots=new(8,8);
    WebApplication? app;
    public string Key=>Convert.ToHexString(key).ToLowerInvariant();
    public string Url {get;private set;}="";
    readonly string? remoteOrigin;
    readonly MobileDevices? devices;
    public MobileServer(Func<string,Request?,CancellationToken,Task<Reply>> handler,string? origin=null,MobileDevices? registry=null){
        dispatch=handler;devices=registry;
        if(!string.IsNullOrWhiteSpace(origin)){
            if(!Uri.TryCreate(origin,UriKind.Absolute,out var u)||u.Scheme!="https"||!u.Host.EndsWith(".ts.net",StringComparison.OrdinalIgnoreCase)||u.UserInfo.Length!=0||u.AbsolutePath!="/"||u.Query!=""||u.Fragment!="")throw new ArgumentException("Tailnet HTTPS origin required");
            remoteOrigin=u.GetLeftPart(UriPartial.Authority);
        }
    }
    public async Task Start(){
        if(app!=null)throw new InvalidOperationException("Already started");
        string? version=System.Reflection.CustomAttributeExtensions.GetCustomAttribute<System.Reflection.AssemblyInformationalVersionAttribute>(typeof(Hub).Assembly)?.InformationalVersion.Split('+')[0];
        if(!Version.TryParse(version,out var patch)||patch.Major!=10||patch<new Version(10,0,13))throw new InvalidOperationException("Patched ASP.NET Core 10.0.13+ required");
        var b=WebApplication.CreateSlimBuilder(new WebApplicationOptions{Args=Array.Empty<string>(),ContentRootPath=AppContext.BaseDirectory});
        b.Configuration.Sources.Clear();
        b.Logging.ClearProviders();
        b.WebHost.ConfigureKestrel(k=>{
            k.Listen(IPAddress.Loopback,0,o=>o.Protocols=Microsoft.AspNetCore.Server.Kestrel.Core.HttpProtocols.Http1);
            k.AddServerHeader=false;k.Limits.MaxRequestBodySize=24000;k.Limits.MaxRequestHeadersTotalSize=8192;
            k.Limits.MaxConcurrentConnections=16;k.Limits.RequestHeadersTimeout=TimeSpan.FromSeconds(8);
            k.Limits.KeepAliveTimeout=TimeSpan.FromSeconds(15);
        });
        b.Services.AddSingleton(this);
        b.Services.AddSignalR(o=>{o.MaximumReceiveMessageSize=4096;o.MaximumParallelInvocationsPerClient=1;o.StreamBufferCapacity=4;o.EnableDetailedErrors=false;});
        var a=b.Build();
        a.Use(async (c,next)=>{
            if(c.Request.Path.StartsWithSegments("/hubs/jobs")){
                if(c.Connection.RemoteIpAddress is not { } ip||!IPAddress.IsLoopback(ip)||c.Request.Query.ContainsKey("access_token")||c.Request.Headers.ContainsKey("Origin")||Authorized(c,true)==null){c.Response.StatusCode=401;return;}
            }
            await next(c);
        });
        a.MapHub<MobileHub>("/hubs/jobs",o=>{o.Transports=HttpTransportType.WebSockets;o.ApplicationMaxBufferSize=256*1024;o.TransportMaxBufferSize=256*1024;});
        a.Map("/{**path}",Handle);
        try{await a.StartAsync();app=a;Url=a.Services.GetRequiredService<IServer>().Features.Get<IServerAddressesFeature>()!.Addresses.Single();}
        catch{await a.DisposeAsync();throw;}
    }
    internal string? Authorized(HttpContext c,bool v1){
        if(stopped||c.Request.Headers.Authorization.Count!=1)return null;
        string v=c.Request.Headers.Authorization.ToString();
        if(v.Length!=71||!v.StartsWith("Bearer ",StringComparison.Ordinal))return null;
        if(v1)return devices?.Authenticate(v[7..]);
        byte[] given;
        try{given=Convert.FromHexString(v[7..]);}catch(FormatException){return null;}
        try{return CryptographicOperations.FixedTimeEquals(given,key)?"legacy":null;}finally{CryptographicOperations.ZeroMemory(given);}
    }
    async Task Handle(HttpContext c){
        c.Response.Headers.CacheControl="no-store";
        c.Response.Headers["X-Content-Type-Options"]="nosniff";
        c.Response.Headers["Referrer-Policy"]="no-referrer";
        c.Response.Headers["X-Frame-Options"]="DENY";
        c.Response.Headers["Content-Security-Policy"]="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";
        if(c.Connection.RemoteIpAddress is not { } ip||!IPAddress.IsLoopback(ip)){c.Response.StatusCode=403;return;}
        // No CORS, cookies or trust in forwarded headers. Bearer key is mandatory for all data and actions.
        if(c.Request.Headers.TryGetValue("Origin",out var origin)&&(origin.Count!=1||(origin[0]!=Url&&origin[0]!=remoteOrigin))){c.Response.StatusCode=403;return;}
        if(c.Request.Headers.TryGetValue("Sec-Fetch-Site",out var site)&&site.ToString()=="cross-site"){c.Response.StatusCode=403;return;}
        string path=c.Request.Path.Value??"";
        if(c.Request.QueryString.HasValue){c.Response.StatusCode=400;return;}
        if(HttpMethods.IsGet(c.Request.Method)&&path is "/" or "/app.js" or "/style.css"){
            string name=path=="/"?"index.html":path[1..];
            string type=name.EndsWith(".js")?"text/javascript":name.EndsWith(".css")?"text/css":"text/html";
            c.Response.ContentType=type+"; charset=utf-8";
            await c.Response.SendFileAsync(Path.Combine(AppContext.BaseDirectory,"mobile",name));return;
        }
        if(!path.StartsWith("/api/",StringComparison.Ordinal)){c.Response.StatusCode=404;return;}
        bool v1=path.StartsWith("/api/v1/",StringComparison.Ordinal);
        bool pair=path=="/api/v1/pair"&&HttpMethods.IsPost(c.Request.Method)&&devices!=null;
        bool rotate=path=="/api/v1/refresh"&&HttpMethods.IsPost(c.Request.Method)&&devices!=null;
        string? owner=pair||rotate?null:Authorized(c,v1);
        if(!pair&&!rotate&&owner==null){c.Response.StatusCode=401;return;}
        if(!await slots.WaitAsync(0)){c.Response.StatusCode=429;return;}
        try{
            using var deadline=CancellationTokenSource.CreateLinkedTokenSource(c.RequestAborted);
            deadline.CancelAfter(TimeSpan.FromSeconds(8));
            if(rotate){
                if(c.Request.ContentLength is null or <=0 or >2048||c.Request.ContentType?.Split(';')[0]!="application/json"){c.Response.StatusCode=400;return;}
                var renewal=await JsonSerializer.DeserializeAsync<MobileDevices.RefreshRequest>(c.Request.Body,new JsonSerializerOptions{UnmappedMemberHandling=System.Text.Json.Serialization.JsonUnmappedMemberHandling.Disallow,MaxDepth=4},deadline.Token);
                if(renewal==null||!devices!.Rotate(renewal)){c.Response.StatusCode=401;return;}
                await c.Response.WriteAsJsonAsync(new{state="rotated"},cancellationToken:deadline.Token);return;
            }
            if(pair){
                if(c.Request.ContentLength is null or <=0 or >2048||c.Request.ContentType?.Split(';')[0]!="application/json"){c.Response.StatusCode=400;return;}
                var registration=await JsonSerializer.DeserializeAsync<MobileDevices.PairRequest>(c.Request.Body,new JsonSerializerOptions{UnmappedMemberHandling=System.Text.Json.Serialization.JsonUnmappedMemberHandling.Disallow,MaxDepth=4},deadline.Token);
                if(registration==null||!devices!.Register(registration)){c.Response.StatusCode=403;return;}
                c.Response.StatusCode=202;await c.Response.WriteAsJsonAsync(new{state="pending_pc_approval"},cancellationToken:deadline.Token);return;
            }
            if(v1)path="/api/"+path["/api/v1/".Length..];
            Request? req=null;
            if((path=="/api/status"||v1&&path=="/api/history")&&HttpMethods.IsGet(c.Request.Method)){req=new("","","");}
            else if((path=="/api/request"||path=="/api/cancel"||v1&&path=="/api/collaboration/approve")&&HttpMethods.IsPost(c.Request.Method)){
                if(c.Request.ContentLength is null or <=0 or >24000||c.Request.ContentType?.Split(';')[0]!="application/json"){c.Response.StatusCode=400;return;}
                req=await JsonSerializer.DeserializeAsync<Request>(c.Request.Body,new JsonSerializerOptions{UnmappedMemberHandling=System.Text.Json.Serialization.JsonUnmappedMemberHandling.Disallow,MaxDepth=4},deadline.Token);
                if(req==null||string.IsNullOrWhiteSpace(req.prompt)||req.prompt.Length>2500||req.prompt.Contains('\0')||string.IsNullOrWhiteSpace(req.provider)||req.provider.Length>50||req.model==null||req.model.Length>200){c.Response.StatusCode=400;return;}
            }else{c.Response.StatusCode=404;return;}
            if(v1&&path=="/api/request"&&(!Guid.TryParseExact(req?.requestId,"N",out _)||req?.previousId!=null&&!Guid.TryParseExact(req.previousId,"N",out _))){c.Response.StatusCode=400;return;}
            if(req!=null)req=req with{Owner=owner!};
            var r=await dispatch(path,req,deadline.Token).WaitAsync(deadline.Token);
            c.Response.StatusCode=r.Code;
            await c.Response.WriteAsJsonAsync(r.Data,cancellationToken:deadline.Token);
        }catch(JsonException){c.Response.StatusCode=400;}
        catch(OperationCanceledException){if(!c.Response.HasStarted)c.Response.StatusCode=503;}
        catch(Exception){if(!c.Response.HasStarted)c.Response.StatusCode=500;}
        finally{slots.Release();}
    }
    readonly SemaphoreSlim watchers=new(4,4);
    internal async IAsyncEnumerable<object> Watch(HttpContext context,[System.Runtime.CompilerServices.EnumeratorCancellation] CancellationToken ct){
        if(!await watchers.WaitAsync(0,ct))yield break;
        try{
            while(!ct.IsCancellationRequested&&!stopped){
                string? owner=Authorized(context,true);if(owner==null)yield break;
                using var deadline=CancellationTokenSource.CreateLinkedTokenSource(ct);deadline.CancelAfter(TimeSpan.FromSeconds(5));
                var r=await dispatch("/api/status",new Request("","",""){Owner=owner},deadline.Token).WaitAsync(deadline.Token);
                if(r.Code!=200)yield break;
                yield return r.Data;
                await Task.Delay(1000,ct);
            }
        }finally{watchers.Release();}
    }
    public async ValueTask DisposeAsync(){
        stopped=true;var a=app;app=null;
        try{if(a!=null){using var c=new CancellationTokenSource(TimeSpan.FromSeconds(3));try{await a.StopAsync(c.Token);}catch(Exception){}await a.DisposeAsync();}}finally{CryptographicOperations.ZeroMemory(key);}
    }
    public static void DeviceHttpSelfTest(){
        Task.Run(async()=>{
            string dir=Path.Combine(Path.GetTempPath(),"YL-http-"+Guid.NewGuid().ToString("N"));
            try{
                var d=new MobileDevices(Path.Combine(dir,"devices.dpapi"));
                string token=Convert.ToHexString(RandomNumberGenerator.GetBytes(32)),refresh=Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
                await using var server=new MobileServer((path,r,ct)=>Task.FromResult(new Reply(200,new{owner=r?.Owner,state="fixture"})),registry:d);
                await server.Start();
                using var h=new System.Net.Http.HttpClient{BaseAddress=new Uri(server.Url),Timeout=TimeSpan.FromSeconds(8)};
                using var body=new System.Net.Http.StringContent(JsonSerializer.Serialize(new MobileDevices.PairRequest(d.Invite(),"fixture",token,refresh)),Encoding.UTF8,"application/json");
                if((await h.PostAsync("/api/v1/pair",body)).StatusCode!=HttpStatusCode.Accepted)throw new Exception("pair HTTP");
                h.DefaultRequestHeaders.Authorization=new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer",token);
                if((await h.GetAsync("/api/v1/status")).StatusCode!=HttpStatusCode.Unauthorized)throw new Exception("before approval");
                string id=d.Pending()!.Id;d.Approve(id);
                if(!(await h.GetStringAsync("/api/v1/status")).Contains(id))throw new Exception("device owner");
                using var ws=new System.Net.WebSockets.ClientWebSocket();ws.Options.SetRequestHeader("Authorization","Bearer "+token);
                using var timeout=new CancellationTokenSource(TimeSpan.FromSeconds(10));
                await ws.ConnectAsync(new Uri(server.Url.Replace("http:","ws:")+"/hubs/jobs"),timeout.Token);
                async Task Send(string payload){await ws.SendAsync(Encoding.UTF8.GetBytes(payload+"\u001e").AsMemory(),System.Net.WebSockets.WebSocketMessageType.Text,true,timeout.Token);}
                async Task<string> Receive(){
                    using var ms=new MemoryStream();byte[] b=new byte[4096];System.Net.WebSockets.ValueWebSocketReceiveResult r;
                    do{r=await ws.ReceiveAsync(b.AsMemory(),timeout.Token);ms.Write(b,0,r.Count);}while(!r.EndOfMessage);
                    return Encoding.UTF8.GetString(ms.ToArray());
                }
                await Send("{\"protocol\":\"json\",\"version\":1}");
                if(!(await Receive()).Contains("{}"))throw new Exception("SignalR handshake");
                await Send("{\"type\":4,\"invocationId\":\"1\",\"target\":\"Watch\",\"arguments\":[]}");
                string frame="";for(int i=0;i<4&&!frame.Contains(id);i++)frame+=await Receive();
                if(!frame.Contains(id))throw new Exception("SignalR stream");
                d.Revoke(id);bool ended=false;for(int i=0;i<5&&!ended;i++){string msg=await Receive();ended=msg.Contains("\"type\":3")&&msg.Contains("\"invocationId\":\"1\"");}
                if(!ended||(await h.GetAsync("/api/v1/status")).StatusCode!=HttpStatusCode.Unauthorized)throw new Exception("revoked stream");
                ws.Abort();
            }finally{if(Directory.Exists(dir))Directory.Delete(dir,true);}
        }).GetAwaiter().GetResult();
    }
    public static void SelfTest(){
        Task.Run(async()=>{
            int queued=0;
            await using var s=new MobileServer((path,r,ct)=>Task.FromResult(new Reply(200,new{queued=path=="/api/request"?Interlocked.Increment(ref queued):queued})),"https://fixture.tailnet.ts.net");
            await s.Start();
            if(new Uri(s.Url).Host!="127.0.0.1")throw new Exception("mobile bind scope");
            using var h=new System.Net.Http.HttpClient{BaseAddress=new Uri(s.Url),Timeout=TimeSpan.FromSeconds(5)};
            if((await h.GetAsync("/")).StatusCode!=HttpStatusCode.OK||(await h.GetAsync("/api/status")).StatusCode!=HttpStatusCode.Unauthorized)throw new Exception("mobile auth");
            h.DefaultRequestHeaders.Authorization=new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer",s.Key);
            if((await h.GetAsync("/api/status")).StatusCode!=HttpStatusCode.OK)throw new Exception("mobile authorized");
            h.DefaultRequestHeaders.Add("Origin","https://untrusted.invalid");
            if((await h.GetAsync("/api/status")).StatusCode!=HttpStatusCode.Forbidden)throw new Exception("mobile origin");
            h.DefaultRequestHeaders.Remove("Origin");
            h.DefaultRequestHeaders.Add("Origin","https://fixture.tailnet.ts.net");
            if((await h.GetAsync("/api/status")).StatusCode!=HttpStatusCode.OK)throw new Exception("mobile configured origin");
            h.DefaultRequestHeaders.Remove("Origin");
            h.DefaultRequestHeaders.Add("Sec-Fetch-Site","cross-site");
            if((await h.GetAsync("/api/status")).StatusCode!=HttpStatusCode.Forbidden)throw new Exception("mobile cross-site");
            h.DefaultRequestHeaders.Remove("Sec-Fetch-Site");
            h.DefaultRequestHeaders.Authorization=new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer",new string('0',64));
            if((await h.GetAsync("/api/status")).StatusCode!=HttpStatusCode.Unauthorized)throw new Exception("mobile bad key");
            h.DefaultRequestHeaders.Authorization=new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer",s.Key);
            using var bad=new System.Net.Http.StringContent("{\"provider\":\"chatgpt\",\"model\":\"test\",\"prompt\":\"\",\"extra\":true}",Encoding.UTF8,"application/json");
            if((await h.PostAsync("/api/request",bad)).StatusCode!=HttpStatusCode.BadRequest||queued!=0)throw new Exception("mobile schema");
            using var good=new System.Net.Http.StringContent(JsonSerializer.Serialize(new Request("chatgpt","test","fixture")),Encoding.UTF8,"application/json");
            if((await h.PostAsync("/api/request",good)).StatusCode!=HttpStatusCode.OK||queued!=1)throw new Exception("mobile request");
            if((await h.GetAsync("/api/status?token=bad")).StatusCode!=HttpStatusCode.BadRequest)throw new Exception("mobile token URL");
            using var over=new System.Net.Http.StringContent(JsonSerializer.Serialize(new Request("chatgpt","test",new string('x',2501))),Encoding.UTF8,"application/json");
            if((await h.PostAsync("/api/request",over)).StatusCode!=HttpStatusCode.BadRequest||queued!=1)throw new Exception("mobile length");
            await using var other=new MobileServer((p,r,t)=>Task.FromResult(new Reply(200,new{ok=true})));
            await other.Start();using var h2=new System.Net.Http.HttpClient{BaseAddress=new Uri(other.Url)};
            h2.DefaultRequestHeaders.Authorization=h.DefaultRequestHeaders.Authorization;
            if((await h2.GetAsync("/api/status")).StatusCode!=HttpStatusCode.Unauthorized)throw new Exception("mobile key rotation");
        }).GetAwaiter().GetResult();
    }
}
