using System;
using System.Collections.Generic;
using System.Threading;
using Microsoft.AspNetCore.SignalR;

namespace YongLink;
internal sealed class MobileHub(MobileServer server):Hub
{
    public IAsyncEnumerable<object> Watch(CancellationToken ct){
        var c=Context.GetHttpContext()??throw new HubException("Connection missing");
        if(server.Authorized(c,true)==null)throw new HubException("Unauthorized");
        return server.Watch(c,ct);
    }
}
