using System;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;

namespace YongLink;

// Internal typed port: request material, not authority.
internal sealed record ActivationA03DirectRequest(
    string Provider,string Account,string Model,string Prompt,string Workspace,
    int Timeout,string? QueueJobId,string? RequestSha256)
{
    // Match Python json.dumps(sort_keys=True,ensure_ascii=True,separators=(",",":")).
    static string Quote(string value){
        var b=new StringBuilder(value.Length+2);b.Append('"');
        foreach(char c in value){
            switch(c){
                case '"':b.Append("\\\"");break;
                case '\\':b.Append("\\\\");break;
                case '\b':b.Append("\\b");break;
                case '\f':b.Append("\\f");break;
                case '\n':b.Append("\\n");break;
                case '\r':b.Append("\\r");break;
                case '\t':b.Append("\\t");break;
                default:if(c<32||c>126)b.Append("\\u").Append(((int)c).ToString("x4",CultureInfo.InvariantCulture));else b.Append(c);break;
            }
        }
        return b.Append('"').ToString();
    }
    public string MaterialSha256(){
        string canonical="{\"account\":"+Quote(Account)+",\"model\":"+Quote(Model)+",\"prompt\":"+Quote(Prompt)+
            ",\"provider\":"+Quote(Provider)+",\"timeout\":"+Timeout.ToString(CultureInfo.InvariantCulture)+",\"workspace\":"+Quote(Workspace)+"}";
        return Convert.ToHexString(SHA256.HashData(Encoding.ASCII.GetBytes(canonical))).ToLowerInvariant();
    }
    public bool Matches(ActivationA03DirectResult? result){
        return result!=null&&result.Provider==Provider&&result.Account==Account&&result.Model==Model&&
            result.QueueJobId==QueueJobId&&result.RequestSha256==MaterialSha256()&&
            (QueueJobId==null?RequestSha256==null:RequestSha256==result.RequestSha256)&&
            result.Status is ("completed" or "failed" or "cancelled" or "interrupted")&&
            (result.TotalTokens==null||result.TotalTokens>=0)&&
            (result.Status!="completed"||(result.Settled&&!string.IsNullOrWhiteSpace(result.UsageId)));
    }
    internal static void SelfTest(){
        var req=new ActivationA03DirectRequest("chatgpt","siwc-"+new string('a',64),"fixture","한\U0001F600\\\"\n","text-only",180,null,null);
        string digest=req.MaterialSha256();
        if(digest!="3427c2221a4d294b397ca693cbf0354bb08a2cefed29e1a483f2b0ee688419c7")throw new Exception("A03 canonical request digest");
        var r=new ActivationA03DirectResult(req.Provider,req.Account,req.Model,"completed","usage",null,true,null,digest);
        if(!req.Matches(r)||req.Matches(r with{Model="other"})||req.Matches(r with{RequestSha256=null})||
            req.Matches(r with{Settled=false})||req.Matches(r with{TotalTokens=-1})||
            (req with{Prompt="changed"}).Matches(r))throw new Exception("A03 direct receipt binding");
    }
}
internal sealed record ActivationA03DirectResult(
    string Provider,string Account,string Model,string Status,string? UsageId,
    long? TotalTokens,bool Settled,string? QueueJobId,string? RequestSha256);
