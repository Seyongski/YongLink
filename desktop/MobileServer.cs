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

namespace YongLink;
internal sealed class MobileServer : IAsyncDisposable
{
    internal sealed record Request(string provider,string model,string prompt);
    internal sealed record Reply(int Code,object Data);
    readonly Func<string,Request?,CancellationToken,Task<Reply>> dispatch;
    volatile bool stopped;
    readonly byte[] key=RandomNumberGenerator.GetBytes(32);
    readonly SemaphoreSlim slots=new(8,8);
    WebApplication? app;
    public string Key=>Convert.ToHexString(key).ToLowerInvariant();
    public string Url {get;private set;}="";
    readonly string? remoteOrigin;
    public MobileServer(Func<string,Request?,CancellationToken,Task<Reply>> handler,string? origin=null){
        dispatch=handler;
        if(!string.IsNullOrWhiteSpace(origin)){
            if(!Uri.TryCreate(origin,UriKind.Absolute,out var u)||u.Scheme!="https"||!u.Host.EndsWith(".ts.net",StringComparison.OrdinalIgnoreCase)||u.UserInfo.Length!=0||u.AbsolutePath!="/"||u.Query!=""||u.Fragment!="")throw new ArgumentException("Tailnet HTTPS origin required");
            remoteOrigin=u.GetLeftPart(UriPartial.Authority);
        }
    }
    public async Task Start(){
        if(app!=null)throw new InvalidOperationException("Already started");
        var b=WebApplication.CreateSlimBuilder(new WebApplicationOptions{Args=Array.Empty<string>(),ContentRootPath=AppContext.BaseDirectory});
        b.Configuration.Sources.Clear();
        b.Logging.ClearProviders();
        b.WebHost.ConfigureKestrel(k=>{
            k.Listen(IPAddress.Loopback,0,o=>o.Protocols=Microsoft.AspNetCore.Server.Kestrel.Core.HttpProtocols.Http1);
            k.AddServerHeader=false;k.Limits.MaxRequestBodySize=24000;k.Limits.MaxRequestHeadersTotalSize=8192;
            k.Limits.MaxConcurrentConnections=16;k.Limits.RequestHeadersTimeout=TimeSpan.FromSeconds(8);
            k.Limits.KeepAliveTimeout=TimeSpan.FromSeconds(15);
        });
        var a=b.Build();
        a.Run(Handle);
        try{await a.StartAsync();app=a;Url=a.Services.GetRequiredService<IServer>().Features.Get<IServerAddressesFeature>()!.Addresses.Single();}
        catch{await a.DisposeAsync();throw;}
    }
    bool Authorized(HttpContext c){
        if(stopped||c.Request.Headers.Authorization.Count!=1)return false;
        string v=c.Request.Headers.Authorization.ToString();
        if(v.Length!=71||!v.StartsWith("Bearer ",StringComparison.Ordinal))return false;
        byte[] given;
        try{given=Convert.FromHexString(v[7..]);}catch(FormatException){return false;}
        try{return CryptographicOperations.FixedTimeEquals(given,key);}finally{CryptographicOperations.ZeroMemory(given);}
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
        if(!Authorized(c)){c.Response.StatusCode=401;return;}
        if(!await slots.WaitAsync(0)){c.Response.StatusCode=429;return;}
        try{
            using var deadline=CancellationTokenSource.CreateLinkedTokenSource(c.RequestAborted);
            deadline.CancelAfter(TimeSpan.FromSeconds(8));
            Request? req=null;
            if(path=="/api/status"&&HttpMethods.IsGet(c.Request.Method)){}
            else if((path=="/api/request"||path=="/api/cancel")&&HttpMethods.IsPost(c.Request.Method)){
                if(c.Request.ContentLength is null or <=0 or >24000||c.Request.ContentType?.Split(';')[0]!="application/json"){c.Response.StatusCode=400;return;}
                req=await JsonSerializer.DeserializeAsync<Request>(c.Request.Body,new JsonSerializerOptions{UnmappedMemberHandling=System.Text.Json.Serialization.JsonUnmappedMemberHandling.Disallow,MaxDepth=4},deadline.Token);
                if(req==null||string.IsNullOrWhiteSpace(req.prompt)||req.prompt.Length>2500||req.prompt.Contains('\0')||string.IsNullOrWhiteSpace(req.provider)||req.provider.Length>50||req.model==null||req.model.Length>200){c.Response.StatusCode=400;return;}
            }else{c.Response.StatusCode=404;return;}
            var r=await dispatch(path,req,deadline.Token).WaitAsync(deadline.Token);
            c.Response.StatusCode=r.Code;
            await c.Response.WriteAsJsonAsync(r.Data,cancellationToken:deadline.Token);
        }catch(JsonException){c.Response.StatusCode=400;}
        catch(OperationCanceledException){if(!c.Response.HasStarted)c.Response.StatusCode=503;}
        catch(Exception){if(!c.Response.HasStarted)c.Response.StatusCode=500;}
        finally{slots.Release();}
    }
    public async ValueTask DisposeAsync(){
        stopped=true;var a=app;app=null;
        try{if(a!=null){using var c=new CancellationTokenSource(TimeSpan.FromSeconds(3));try{await a.StopAsync(c.Token);}catch(Exception){}await a.DisposeAsync();}}finally{CryptographicOperations.ZeroMemory(key);}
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
