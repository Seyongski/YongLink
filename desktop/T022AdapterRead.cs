using System;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using System.Threading;

namespace YongLink;
internal sealed partial class MainWindow
{
    // Host-only injection; default null preserves the existing DPAPI/legacy UI.
    // A registered facade must serve the entire T022 revision domain, including
    // existing drafts/catalog. Do not enable just a subset with divergent CAS.
    Func<string,JsonElement,CancellationToken,Task<JsonElement>>? t023RuntimeFacade=null;
    bool t023RegistrationPending;
    T023RuntimeSession? t023RuntimeSession;
    internal sealed record T023RuntimeSession(
        Func<string,JsonElement,CancellationToken,Task<JsonElement>> CallRuntimeAsync,JsonElement Registration,Func<CancellationToken,Task> CloseAsync);
    static readonly string[] T023RequiredReads={"project.list","project.get","agents.list","budget.simulate",
        "plan.get","policy.review","command.get","graph.get","candidate.list","candidate.get",
        "history.list","work.summary","queue.list","queue.get","queue.log","scheduler.get"};
    // Called by the LEAD at explicit cutover, before enabling collaboration.
    // connect is a private authenticated persistent client factory, not an IPC
    // request supplied by the user. It owns mutual session/owner verification,
    // the canonical import and the private authority broker.
    internal async Task RegisterT023RuntimeFacadeAsync(string backupDirectory,
        Func<T022AdapterDraft.MigrationCopy,CancellationToken,Task<T023RuntimeSession>> connect,
        CancellationToken ct)
    {
        Dispatcher.VerifyAccess();
        ArgumentNullException.ThrowIfNull(connect);
        await t022Gate.WaitAsync(ct);
        try{
            if(t023RuntimeFacade!=null)throw new InvalidOperationException("Runtime facade already registered");
            t023RegistrationPending=true;
            await t022Draft.WithMigrationCopyAsync(backupDirectory,async source=>{
                ct.ThrowIfCancellationRequested();
                var session=await connect(source,ct);
                try{
                    ct.ThrowIfCancellationRequested();
                    ValidateT023Registration(session.Registration,source);
                    ArgumentNullException.ThrowIfNull(session.CallRuntimeAsync);
                    ArgumentNullException.ThrowIfNull(session.CloseAsync);
                    t023RuntimeSession=session;t023RuntimeFacade=session.CallRuntimeAsync;
                    return true;
                }catch{
                    // On failed handshake close only this owned transport; do
                    // not remove the cutover marker or retry a mutation.
                    if(session.CloseAsync!=null)await session.CloseAsync(CancellationToken.None);
                    throw;
                }
            });
        }finally{t022Gate.Release();}
    }
    // Application service shutdown only, never called from page unload.
    internal async Task CloseT023RuntimeFacadeAsync(CancellationToken ct)
    {
        Dispatcher.VerifyAccess();
        await t022Gate.WaitAsync(ct);
        try{
            var session=t023RuntimeSession;
            t023RegistrationPending=true;t023RuntimeFacade=null;
            if(session!=null){await session.CloseAsync(ct);t023RuntimeSession=null;}
        }finally{t022Gate.Release();}
    }
    internal static void ValidateT023Registration(JsonElement data,T022AdapterDraft.MigrationCopy source)
    {
        string[] Strings(string key){
            if(T022Field(data,key).ValueKind!=JsonValueKind.Array)
                throw new InvalidOperationException("Missing runtime manifest field");
            return T022Array(data,key).Select(x=>x.ValueKind==JsonValueKind.String?
                x.GetString()!:throw new InvalidOperationException("Runtime manifest field")).OrderBy(x=>x,StringComparer.Ordinal).ToArray();
        }
        if(T022Number(data,"protocol")!=1||T022Number(data,"revision") is not long revision||revision<source.Version||
            T022Text(data,"source_sha256")!=source.Sha256||T022Number(data,"source_revision")!=source.Version||
            T022Field(data,"catalog_committed").ValueKind!=JsonValueKind.True||
            !Strings("project_ids").SequenceEqual(source.ProjectIds)||!Strings("receipt_ids").SequenceEqual(source.ReceiptIds)||
            !Strings("read_actions").SequenceEqual(T023RequiredReads.OrderBy(x=>x,StringComparer.Ordinal)))
            throw new InvalidOperationException("Incomplete canonical domain or migration receipt");
    }
    // Existing isolated WPF fixture only. Production must use verified
    // registration above; no fallback to this overload on failure.
    internal void RegisterT023RuntimeFacade(Func<string,JsonElement,CancellationToken,Task<JsonElement>> persistentClient)
    {
        Dispatcher.VerifyAccess();
        if(!testing)throw new InvalidOperationException("Private runtime registration handshake required");
        ArgumentNullException.ThrowIfNull(persistentClient);
        if(t023RuntimeFacade!=null)throw new InvalidOperationException("Runtime facade already registered");
        t023RuntimeFacade=persistentClient;
    }
    // LEAD must register the dedicated read-only IPC route; never fall back to
    // queue_list/history because those initialize DBs on first access.
    async Task<JsonElement> T022ReadBackendAsync(string? jobId=null)
    {
        var scope=LinkedIds().Where(id=>accounts.ContainsKey(id)).ToDictionary(id=>id,id=>accounts[id]);
        var reader=new Bridge{Python=bridge.Python,Agy=bridge.Agy};
        JsonElement result=default;
        object request=jobId==null?(object)new{version=1,action="t022_read",accounts=scope}:
            new{version=1,action="t022_read",accounts=scope,job_id=jobId};
        await reader.CallAsync(request,e=>{
            if(Str(e,"type")=="t022_read")result=Prop(e,"data").Clone();
        });
        if(result.ValueKind!=JsonValueKind.Object)throw new InvalidOperationException("T022 read unavailable");
        return result;
    }
    async Task<JsonElement> T022SchedulerBackendAsync()
    {
        var reader=new Bridge{Python=bridge.Python,Agy=bridge.Agy};
        JsonElement result=default;
        await reader.CallAsync(new{version=1,action="t020_status"},e=>{
            if(Str(e,"type")=="t020_status")result=e.Clone();
        });
        if(result.ValueKind!=JsonValueKind.Object||
            T022Field(result,"configured").ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            throw new InvalidOperationException("Scheduler status unavailable");
        return result;
    }
    JsonElement T022AgentCatalog()=>JsonSerializer.SerializeToElement(CollaborationChoices().Select(a=>new{
        provider_id=a.Provider,account_slot=a.Account,model_id=a.Model,label=a.Label,
        eligible=true,dispatch_eligible=false,reason="계정/모델 선택 가능 · 자동 실행 권한과 예약 경계 미검증"
    }).ToArray());
}
