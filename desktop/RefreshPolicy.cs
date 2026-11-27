using System;

namespace YongLink;
internal static class RefreshPolicy
{
    public static readonly int[] Choices={60,120,180,300,600};
    public static int Validated(int seconds,int fallback)=>Array.IndexOf(Choices,seconds)>=0?seconds:fallback;
    public static bool Due(bool mainVisible,bool miniVisible,bool busy,bool connected,long elapsedMs,int mainSeconds,int miniSeconds)
    {
        if(busy||!connected||(!mainVisible&&!miniVisible))return false;
        return elapsedMs>=1000L*(mainVisible?mainSeconds:miniSeconds);
    }
}
