from __future__ import annotations

from typing import Any

WIDGET_URI = "ui://widget/artifact-file-save-v6.html"
_LAST_PROBE: dict[str, Any] = {"status": "not_run"}

_WIDGET_HTML = r'''<!doctype html><html><head><meta charset="utf-8"><style>body{font:13px system-ui;margin:12px}table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:5px;text-align:left}pre{white-space:pre-wrap;word-break:break-word}</style></head><body>
<h3>Artifact File Save Probe v3</h3><table><tbody id="rows"></tbody></table><pre id="detail">script loaded</pre>
<script>
(()=>{const rows=document.getElementById('rows'),detail=document.getElementById('detail');let done=false,nextId=1,toolInput=null;
const pending=new Map();
const state={script:'ok',mcpInitialize:'waiting',toolInput:'waiting',openai:'waiting',getFileDownloadUrl:'waiting',download:'waiting',save:'waiting',record:'waiting'};
const paint=(extra)=>{rows.innerHTML=Object.entries(state).map(([k,v])=>`<tr><th>${k}</th><td>${String(v)}</td></tr>`).join('');if(extra)detail.textContent=JSON.stringify(extra,null,2)};
const targetFor=(id)=>{const safe=String(id||'artifact').replace(/[^A-Za-z0-9_-]/g,'_').slice(-80)||'artifact';return `D:\\Application\\WallerPapper\\result\\chatgpt_${safe}.png`};
const sendNotification=(method,params={})=>window.parent.postMessage({jsonrpc:'2.0',method,params},'*');
const sendRequest=(method,params,timeoutMs=8000)=>new Promise((resolve,reject)=>{const id=nextId++;const timer=setTimeout(()=>{pending.delete(id);reject(new Error(`${method} timed out`))},timeoutMs);pending.set(id,{resolve,reject,timer,method});window.parent.postMessage({jsonrpc:'2.0',id,method,params},'*')});
const unpack=(r)=>r?.structuredContent||r?.result?.structuredContent||r?.result||r||{};
const callServerTool=async(name,args)=>{let standardError=null;try{return await sendRequest('tools/call',{name,arguments:args},4000)}catch(e){standardError=e}const o=window.openai;if(typeof o?.callTool==='function'){state.openai='available';return await o.callTool(name,args)}throw standardError||new Error('No server tool bridge available')};
const record=async(p)=>{try{await callServerTool('record_artifact_probe',p);state.record='recorded'}catch(e){state.record='record failed: '+String(e)}paint(p)};
const waitOpenAI=()=>new Promise((resolve)=>{if(window.openai)return resolve(window.openai);let tries=0;const onGlobals=()=>{if(window.openai){window.removeEventListener('openai:set_globals',onGlobals);resolve(window.openai)}};window.addEventListener('openai:set_globals',onGlobals);const timer=setInterval(()=>{tries++;if(window.openai){clearInterval(timer);window.removeEventListener('openai:set_globals',onGlobals);resolve(window.openai)}else if(tries>=50){clearInterval(timer);window.removeEventListener('openai:set_globals',onGlobals);resolve(null)}},100)});
const saveArtifact=async(raw)=>{if(done||!raw)return;done=true;const id=raw.startsWith('probe:')?raw.slice(6):raw;state.toolInput='ok';const target=targetFor(id);paint({artifact_id:id,target});
const o=await waitOpenAI();state.openai=o?'available':'unavailable';state.getFileDownloadUrl=typeof o?.getFileDownloadUrl==='function'?'available':'unavailable';paint({artifact_id:id,target});
if(typeof o?.getFileDownloadUrl!=='function')return record({artifact_id:id,target,ok:false,stage:'file_api',error:'window.openai.getFileDownloadUrl unavailable'});
try{const r=await o.getFileDownloadUrl({fileId:id});const u=r?.downloadUrl;state.download=u?'resolved':'no URL';paint({artifact_id:id,target,download_url_resolved:!!u});if(!u)return record({artifact_id:id,target,ok:false,stage:'resolve',error:'no downloadUrl returned'});
const sr=await callServerTool('save_chatgpt_download_url',{download_url:u,target,artifact_id:id});const body=unpack(sr);const saveOk=body?.ok===true;state.save=saveOk?'saved':(body?.ok===false?'save rejected':'save tool returned');paint({artifact_id:id,target,download_url_resolved:true,save_result:body});return record({artifact_id:id,target,ok:saveOk,stage:saveOk?'saved':'save_returned',error:body?.error||null,bytes:body?.bytes_written||null,sha256:body?.sha256_after||null,download_url_resolved:true})}catch(e){state.save='exception';return record({artifact_id:id,target,ok:false,stage:'exception',error:String(e),download_url_resolved:state.download==='resolved'})}};
window.addEventListener('message',(event)=>{if(event.source!==window.parent)return;const m=event.data;if(!m||m.jsonrpc!=='2.0')return;
if(Object.prototype.hasOwnProperty.call(m,'id')&&(Object.prototype.hasOwnProperty.call(m,'result')||Object.prototype.hasOwnProperty.call(m,'error'))){const p=pending.get(m.id);if(!p)return;clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.reject(new Error(m.error?.message||JSON.stringify(m.error)));else p.resolve(m.result);return}
if(m.method==='ui/notifications/tool-input'){toolInput=m.params?.arguments||{};state.toolInput='received';paint(toolInput);saveArtifact(toolInput.artifact_id)}
if(m.method==='ui/resource-teardown'&&Object.prototype.hasOwnProperty.call(m,'id'))window.parent.postMessage({jsonrpc:'2.0',id:m.id,result:{}},'*')});
const tryLegacyInput=()=>{const o=window.openai;const raw=o?.toolInput?.artifact_id;if(raw&&!done){state.toolInput='legacy received';state.openai='available';paint(o.toolInput);saveArtifact(raw)}};
window.addEventListener('openai:set_globals',tryLegacyInput,{passive:true});
const legacyTimer=setInterval(()=>{if(done){clearInterval(legacyTimer);return}tryLegacyInput()},250);tryLegacyInput();
const initialize=async()=>{paint();let lastError=null;for(let attempt=1;attempt<=3;attempt++){try{const init=await sendRequest('ui/initialize',{protocolVersion:'2026-01-26',appInfo:{name:'local-file-artifact-save',version:'1.0.0'},appCapabilities:{availableDisplayModes:['inline']}},3000);state.mcpInitialize='ok';sendNotification('ui/notifications/initialized',{});sendNotification('ui/notifications/size-changed',{height:document.documentElement.scrollHeight||220});paint({hostInfo:init?.hostInfo||null,hostCapabilities:init?.hostCapabilities||null});return}catch(e){lastError=e;state.mcpInitialize=`retry ${attempt}: ${String(e)}`;paint()}}state.mcpInitialize='failed';paint({error:String(lastError)})};
initialize();
})();
</script></body></html>'''


def register_widget_probe_app(apps) -> None:
    apps.add_html_resource(
        WIDGET_URI,
        _WIDGET_HTML,
        name="artifact-file-probe-widget",
        title="Artifact File Save Probe",
        description="Visible staged diagnostic and minimal local-save bridge for ChatGPT artifact files.",
    )

    @apps.tool(
        resource_uri=WIDGET_URI,
        visibility=["model", "app"],
        meta={
            "openai/outputTemplate": WIDGET_URI,
            "openai/widgetAccessible": True,
        },
        structured_output=True,
    )
    def artifact_file_probe(artifact_id: str) -> dict[str, Any]:
        """Render the artifact save widget. Pass file IDs as probe:file_... tokens."""
        return {
            "artifact_id": artifact_id,
            "purpose": "Resolve the artifact with getFileDownloadUrl and save it under the WallerPapper result directory.",
        }


def register_widget_probe_tools(mcp) -> None:
    @mcp.tool(meta={"ui": {"visibility": ["app"]}})
    def record_artifact_probe(
        artifact_id: str | None = None,
        target: str | None = None,
        ok: bool = False,
        stage: str = "unknown",
        error: str | None = None,
        bytes: int | None = None,
        sha256: str | None = None,
        download_url_resolved: bool = False,
        attempts: int | None = None,
    ) -> dict[str, Any]:
        """Optionally record the widget-side artifact save result."""
        _LAST_PROBE.clear()
        _LAST_PROBE.update(
            {
                "artifact_id": artifact_id,
                "target": target,
                "ok": ok,
                "stage": stage,
                "error": error,
                "bytes": bytes,
                "sha256": sha256,
                "download_url_resolved": download_url_resolved,
                "attempts": attempts,
            }
        )
        return {"recorded": True}

    @mcp.tool()
    def get_artifact_probe_result() -> dict[str, Any]:
        """Return the latest artifact-file widget callback result, if one was recorded."""
        return dict(_LAST_PROBE)
