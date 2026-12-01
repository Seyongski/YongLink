using System;
using System.Linq;
using System.Text.Json;
using static YongLink.T022GraphModel;

namespace YongLink;

internal static class T022GitPolicy
{
    internal const int DiffLimit=32768;
    internal static bool Hex(string s,int length)=>s.Length==length&&s.All(c=>c is >= '0' and <= '9' or >= 'a' and <= 'f');
    internal static bool SafeBranch(string branch){
        if(string.IsNullOrWhiteSpace(branch)||branch.StartsWith("refs/",StringComparison.OrdinalIgnoreCase)||branch.StartsWith('-')||branch.Contains("..")||branch.Any(char.IsWhiteSpace)||branch.Contains('@')||branch.Contains(':')||branch.Contains('\\'))return false;
        return !new[]{"main","master","HEAD"}.Contains(branch,StringComparer.OrdinalIgnoreCase);
    }
    internal static bool Identity(JsonElement c)=>S(c,"candidate_id").Length>0&&S(c,"task_id").Length>0&&Hex(S(c,"base_sha"),40)&&Hex(S(c,"diff_sha"),64);
    internal static bool Same(JsonElement a,JsonElement b)=>Identity(a)&&Identity(b)&&
        new[]{"candidate_id","task_id","base_sha","diff_sha","receipt_id"}.All(k=>S(a,k)==S(b,k));
    internal static bool Allowed(JsonElement c,JsonElement capabilities,string action)=>
        Identity(c)&&True(capabilities,action)&&Strings(c,"allowed_actions").Contains(action,StringComparer.Ordinal);
    internal static bool TestReady(JsonElement c,JsonElement capabilities)=>
        Allowed(c,capabilities,"candidate.test")&&True(capabilities,"sandbox_verified")&&
        S(c,"validation_environment").Length>0;
    internal static bool Evidence(JsonElement c)=>Identity(c)&&S(c,"receipt_id").Length>0&&
        S(c,"review_state")=="passed"&&S(c,"test_state")=="passed"&&
        S(c,"validation_environment").Length>0&&True(c,"evidence_current")&&True(c,"base_current");
    internal static bool CompleteDiff(JsonElement c)=>Get(c,"diff").ValueKind==JsonValueKind.String&&
        S(c,"diff").Length is >0 and <=DiffLimit&&Get(c,"diff_truncated").ValueKind==JsonValueKind.False;
    internal static bool PreviewReady(JsonElement c,JsonElement capabilities)=>
        Evidence(c)&&CompleteDiff(c)&&Allowed(c,capabilities,"candidate.merge_preview")&&
        True(capabilities,"sandbox_verified")&&True(c,"integration_verified");
    internal static bool MergeReady(JsonElement c,JsonElement preview,JsonElement capabilities,long revision)=>
        PreviewReady(c,capabilities)&&Allowed(c,capabilities,"candidate.merge_approve")&&
        Same(c,preview)&&Number(preview,"expected_revision")==revision&&
        True(preview,"integration_verified")&&True(preview,"evidence_current")&&True(preview,"base_current")&&
        CompleteDiff(preview)&&S(c,"diff")==S(preview,"diff")&&Hex(S(preview,"preview_sha"),64);
    internal static string DiffText(JsonElement c){
        var diff=S(c,"diff");
        if(diff.Length==0)return "Diff 미제공";
        var shortened=diff.Length>DiffLimit;
        int length=Math.Min(diff.Length,DiffLimit);
        if(shortened&&char.IsHighSurrogate(diff[length-1]))length--;
        return diff.Substring(0,length)+(shortened||!CompleteDiff(c)?"\n[부분 미리보기 · 전체 변경 확인 전 병합 차단]":"");
    }
}
