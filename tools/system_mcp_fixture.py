"""Fixed local diagnostic only. No caller-selected server, path, argv or account."""
from pathlib import Path
from tempfile import TemporaryDirectory
from .tool_broker import McpManager, ToolBroker, sha

def verify():
    m=McpManager()
    b=ToolBroker(m)
    with TemporaryDirectory(prefix="YongLink-MCP-fixture-") as folder:
        root=Path(folder).resolve()
        (root/"fixture.txt").write_text("synthetic",encoding="utf-8")
        m.connect_fixture("fixture",approved=True)
        try:
            args={"path":"fixture.txt"}
            preview=b.preview("fixture-job","fixture","read",args,root)
            grant=b.authorize("fixture-job","fixture","read",args,root,expected_sha256=sha(preview),approved=True)
            out=b.invoke(grant,"fixture-job","fixture","read",args,root)
            if out.get("trust")!="untrusted_tool_data":raise RuntimeError("unexpected trust boundary")
            try:b.invoke(grant,"fixture-job","fixture","read",args,root)
            except PermissionError:pass
            else:raise RuntimeError("grant replay")
            catalog=m.catalog()
            if len(catalog)!=1:raise RuntimeError("fixture catalog")
        finally:
            b.revoke(server="fixture")
            m.disconnect("fixture")
        if m.catalog():raise RuntimeError("session cleanup")
    return {"status":"passed","mode":"synthetic_local","external_enabled":False}
