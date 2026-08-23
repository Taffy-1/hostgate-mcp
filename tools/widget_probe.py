from __future__ import annotations

from typing import Any

WIDGET_URI = "ui://widget/artifact-file-probe.html"
_LAST_PROBE: dict[str, Any] = {"status": "not_run"}

_WIDGET_HTML = r'''<!doctype html><html><head><meta charset="utf-8"><style>body{font:13px system-ui;margin:12px}table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:5px;text-align:left}pre{white-space:pre-wrap;word-break:break-word}</style></head><body>
<h3>Artifact File Probe</h3><table><tbody id="rows"></tbody></table><pre id="detail">script loaded</pre>
<script>
(()=>{const rows=document.getElementById('rows'),detail=document.getElementById('detail');let done=false,attempt=0;
const state={script:'ok',openai:'waiting',toolInput:'waiting',token:'waiting',getFileDownloadUrl:'waiting',download:'waiting',fetch:'waiting',callTool:'not attempted'};
const paint=(extra)=>{rows.innerHTML=Object.entries(state).map(([k,v])=>`<tr><th>${k}</th><td>${String(v)}</td></tr>`).join('');if(extra)detail.textContent=JSON.stringify(extra,null,2)};
const callback=async(o,p)=>{if(!o?.callTool){state.callTool='unavailable';paint(p);return}try{await o.callTool('record_artifact_probe',p);state.callTool='ok'}catch(e){state.callTool='failed: '+String(e)}paint(p)};
const run=async()=>{if(done)return;attempt++;const o=window.openai;if(!o){state.openai=`waiting (${attempt})`;paint();return}state.openai='ok';state.getFileDownloadUrl=typeof o.getFileDownloadUrl==='function'?'available':'unavailable';state.callTool=typeof o.callTool==='function'?'available':'unavailable';const raw=o.toolInput?.artifact_id;if(!raw){state.toolInput=`waiting (${attempt})`;paint();return}state.toolInput='ok';const id=raw.startsWith('probe:')?raw.slice(6):raw;state.token=id.startsWith('file_')?'decoded file id':'decoded non-file id';paint({artifact_id:id});if(typeof o.getFileDownloadUrl!=='function'){done=true;return callback(o,{artifact_id:id,ok:false,stage:'api',error:'getFileDownloadUrl unavailable'})}try{const r=await o.getFileDownloadUrl({fileId:id});const u=r?.downloadUrl;state.download=u?'resolved':'no URL';paint({artifact_id:id,download_url_resolved:!!u});if(!u){done=true;return callback(o,{artifact_id:id,ok:false,stage:'resolve',error:'no downloadUrl returned'})}const resp=await fetch(u);state.fetch=`HTTP ${resp.status}`;if(!resp.ok){done=true;return callback(o,{artifact_id:id,ok:false,stage:'fetch',error:`HTTP ${resp.status}`})}const blob=await resp.blob();done=true;state.fetch=`ok ${blob.size} bytes`;return callback(o,{artifact_id:id,ok:true,stage:'complete',bytes:blob.size,mime_type:blob.type||resp.headers.get('content-type')||null,download_url_resolved:true})}catch(e){done=true;state.download='exception';return callback(o,{artifact_id:id,ok:false,stage:'exception',error:String(e)})}};
paint();window.addEventListener('openai:set_globals',run,{passive:true});run();const timer=setInterval(()=>{if(done||attempt>=24){clearInterval(timer);if(!done){done=true;callback(window.openai,{ok:false,stage:'timeout',error:'ChatGPT host globals/toolInput not ready',attempts:attempt})}return}run()},250);
})();
</script></body></html>'''


def register_widget_probe_tools(mcp) -> None:
    @mcp.resource(WIDGET_URI, name="artifact-file-probe-widget", title="Artifact File Probe", description="Visible staged diagnostic for ChatGPT artifact-file access.", mime_type="text/html+skybridge")
    def artifact_file_probe_widget() -> str:
        return _WIDGET_HTML

    @mcp.tool(meta={"ui": {"resourceUri": WIDGET_URI}, "openai/outputTemplate": WIDGET_URI, "openai/widgetAccessible": True}, structured_output=True)
    def artifact_file_probe(artifact_id: str) -> dict[str, Any]:
        """Render a staged widget diagnostic. Pass file IDs as probe:file_... tokens."""
        return {"artifact_id": artifact_id, "purpose": "Diagnose widget access to getFileDownloadUrl and referenced bytes."}

    @mcp.tool(meta={"ui": {"visibility": ["app"]}})
    def record_artifact_probe(artifact_id: str | None = None, ok: bool = False, stage: str = "unknown", error: str | None = None, bytes: int | None = None, mime_type: str | None = None, download_url_resolved: bool = False, attempts: int | None = None) -> dict[str, Any]:
        """Optionally record the widget-side artifact probe result."""
        _LAST_PROBE.clear()
        _LAST_PROBE.update({"artifact_id": artifact_id, "ok": ok, "stage": stage, "error": error, "bytes": bytes, "mime_type": mime_type, "download_url_resolved": download_url_resolved, "attempts": attempts})
        return {"recorded": True}

    @mcp.tool()
    def get_artifact_probe_result() -> dict[str, Any]:
        """Return the latest artifact-file widget callback result, if one was recorded."""
        return dict(_LAST_PROBE)
