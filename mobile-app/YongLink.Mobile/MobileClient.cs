using System.Net.Http.Headers;
using System.Text;
using Microsoft.AspNetCore.SignalR.Client;
using Microsoft.AspNetCore.Http.Connections;
using System.Text.Json;
using System.Security.Cryptography;

namespace YongLink.Mobile;
internal sealed class MobileClient:IDisposable{
    readonly HttpClient http=new(new HttpClientHandler{AllowAutoRedirect=false,UseCookies=false}){Timeout=TimeSpan.FromSeconds(10)};
    public string Origin{get;}
    public string Token{get;private set;}
    public string Refresh{get;private set;}
    public MobileClient(string origin,string token,string refresh){
        if(!Uri.TryCreate(origin,UriKind.Absolute,out var u)||u.Scheme!="https"||!u.Host.EndsWith(".ts.net",StringComparison.OrdinalIgnoreCase)||u.UserInfo!=""||u.AbsolutePath!="/"||u.Query!=""||u.Fragment!="")throw new ArgumentException("Tailscale HTTPS 주소만 지원합니다.");
        if(token.Length!=64||!token.All(Uri.IsHexDigit)||refresh.Length!=64||!refresh.All(Uri.IsHexDigit))throw new ArgumentException("접속 키 형식");
        Origin=u.GetLeftPart(UriPartial.Authority);Token=token;Refresh=refresh;
    }
    public static string NewToken()=>Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
    public async Task<(int Code,JsonElement Data)> Call(string path,object? payload=null,CancellationToken ct=default){
        using var deadline=CancellationTokenSource.CreateLinkedTokenSource(ct);deadline.CancelAfter(TimeSpan.FromSeconds(12));ct=deadline.Token;
        using var req=new HttpRequestMessage(payload==null?HttpMethod.Get:HttpMethod.Post,Origin+"/api/v1/"+path);
        req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",Token);
        if(payload!=null)req.Content=new StringContent(JsonSerializer.Serialize(payload),Encoding.UTF8,"application/json");
        using var response=await http.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
        if(!response.IsSuccessStatusCode)return ((int)response.StatusCode,default);
        await using var stream=await response.Content.ReadAsStreamAsync(ct);
        using var ms=new MemoryStream();byte[] b=new byte[8192];int n;
        while((n=await stream.ReadAsync(b,ct))>0){if(ms.Length+n>2*1024*1024)throw new InvalidDataException("응답 크기 제한");ms.Write(b,0,n);}
        using var doc=JsonDocument.Parse(ms.ToArray(),new JsonDocumentOptions{MaxDepth=20});return ((int)response.StatusCode,doc.RootElement.Clone());
    }
    public async Task<bool> Rotate(CancellationToken ct){
        string token=NewToken(),next=NewToken();
        var r=await Call("refresh",new{refresh=Refresh,token,nextRefresh=next},ct);
        if(r.Code!=200)return false;Token=token;Refresh=next;return true;
    }
    public async IAsyncEnumerable<JsonElement> Watch([System.Runtime.CompilerServices.EnumeratorCancellation] CancellationToken ct){
        await using var hub=new HubConnectionBuilder().WithUrl(Origin+"/hubs/jobs",o=>{
            o.Transports=HttpTransportType.WebSockets;o.SkipNegotiation=true;o.AccessTokenProvider=()=>Task.FromResult<string?>(Token);
        }).Build();
        using var connect=CancellationTokenSource.CreateLinkedTokenSource(ct);connect.CancelAfter(TimeSpan.FromSeconds(8));
        await hub.StartAsync(connect.Token);
        await foreach(var value in hub.StreamAsync<JsonElement>("Watch",ct))yield return value;
    }
    public void Dispose()=>http.Dispose();
}
