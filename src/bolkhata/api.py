"""HTTP surface: tool endpoint for the voice gateway, owner approval card, workflow console.
Run: BOLKHATA_DB=bolkhata.db uvicorn bolkhata.api:app --reload"""
import os
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from .db import connect, jl
from .seed import seed
from .tools import TOOLS, ToolRunner
from .workflow import Engine, Injection, PolicyError

DB = os.environ.get("BOLKHATA_DB", "bolkhata.db")
if not os.path.exists(DB):
    seed(DB)
inject = Injection()
engine = Engine(DB, inject=inject)
runner = ToolRunner(engine)
app = FastAPI(title="BolKhata")
from .access import AccessKey
app.add_middleware(AccessKey, key=os.environ.get("BOLKHATA_ACCESS_KEY"))  # no-op when unset (local dev)


def _mount_live():
    from .live_gateway import register
    register(app, engine)


from .salesman_page import register as _register_page
_register_page(app)
_mount_live()  # session_factory defaults to the real Gemini Live adapter; tests call register() themselves


class ToolCall(BaseModel):
    name: str
    args: dict = {}


class Decision(BaseModel):
    approver_id: str = "owner1"
    decision: str
    note: str = ""


@app.get("/api/tools")
def tools():
    return TOOLS


@app.post("/api/tool")
def tool(call: ToolCall):
    t0 = time.perf_counter()
    out = runner.call(call.name, call.args)
    out["_tool_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


@app.get("/api/workflows")
def workflows():
    c = connect(DB)
    return [dict(r) for r in c.execute("SELECT id,state,salesman_id,retailer_id,updated_at FROM workflows ORDER BY updated_at DESC LIMIT 50")]


@app.get("/api/workflows/{wf_id}")
def workflow(wf_id: str):
    try:
        view = engine.get_status(wf_id)
    except PolicyError as e:
        raise HTTPException(404, str(e))
    c = connect(DB)
    view["audit"] = [{"ts": r["ts"], "actor": r["actor"], "event": r["event"], "detail": jl(r["detail"])}
                     for r in c.execute("SELECT * FROM audit WHERE workflow_id=? ORDER BY id", (wf_id,))]
    return view


@app.get("/api/approvals")
def approvals():
    return engine.pending_approvals()


@app.post("/api/approvals/{wf_id}")
def decide(wf_id: str, d: Decision):
    try:
        return engine.decide_approval(wf_id, d.approver_id, d.decision, d.note)
    except PolicyError as e:
        raise HTTPException(400, str(e))


@app.post("/api/inject/{mode}")
def inject_failure(mode: str):
    if mode not in ("timeout_after_commit", "timeout_before_commit"):
        raise HTTPException(400, "unknown mode")
    setattr(inject, mode, True)
    return {"armed": mode}


@app.post("/api/reset")
def reset():
    seed(DB)
    return {"ok": True}


PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>BolKhata</title><style>
body{font:15px system-ui;margin:0;background:#f6f4ef;color:#1d1d1b}header{background:#1d3b2f;color:#fff;padding:12px 16px;font-weight:600}
main{padding:14px;max-width:880px;margin:auto}.card{background:#fff;border-radius:10px;padding:12px 14px;margin:10px 0;box-shadow:0 1px 3px #0002}
.state{display:inline-block;padding:2px 8px;border-radius:8px;background:#e6efe9;font-weight:600}.AWAIT_APPROVAL{background:#ffe9b8}.COMPLETE{background:#c9eed3}.RESOLVE_EXCEPTION{background:#ffd5d0}
button{font:inherit;padding:10px 16px;border:0;border-radius:8px;margin-right:8px;cursor:pointer}.ok{background:#1d7a4a;color:#fff}.no{background:#b3372b;color:#fff}
small{color:#666}pre{white-space:pre-wrap;font-size:12px}</style>
<header>BolKhata __TITLE__</header><main id=m>loading</main>
<script>
const MODE="__MODE__";
async function j(u,o){return (await fetch(u,o)).json()}
async function decide(id,d){await j('/api/approvals/'+id,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({decision:d,note:d=='approved'?'approved from card':'rejected from card'})});draw()}
async function draw(){
 const m=document.getElementById('m');
 if(MODE=='approve'){const a=await j('/api/approvals');m.innerHTML=a.length?a.map(x=>`<div class=card><b>${x.summary.retailer}</b> <span class="state AWAIT_APPROVAL">${x.status}</span>
 <p>Rule failed: <b>${x.summary.rule}</b> &middot; over limit by <b>Rs ${x.summary.amount_at_risk}</b><br>Requested: ${x.summary.requested_action}<br><small>${x.summary.payment_history}</small></p>
 <button class=ok onclick="decide('${x.workflow_id}','approved')">Approve</button><button class=no onclick="decide('${x.workflow_id}','rejected')">Reject</button><small>${x.workflow_id}</small></div>`).join(''):'<div class=card>No pending approvals</div>';return}
 const w=await j('/api/workflows');let h='';
 for(const x of w.slice(0,6)){const d=await j('/api/workflows/'+x.id);
  h+=`<div class=card><b>${x.id}</b> <span class="state ${d.state}">${d.state}</span> <small>${d.retailer_name||''} &middot; Rs ${d.total}</small>
  <div>${d.lines.map(l=>l.qty+' x '+l.name).join('<br>')}</div>
  ${d.failed_rule?`<p>Rule: <b>${d.failed_rule.rule}</b> ${JSON.stringify(d.failed_rule.facts)}<br>Options: ${d.failed_rule.options.map(o=>o.kind).join(', ')}</p>`:''}
  <details><summary>audit (${d.audit.length})</summary><pre>${d.audit.map(e=>e.actor+' '+e.event+' '+JSON.stringify(e.detail)).join('\\n')}</pre></details></div>`}
 m.innerHTML=h||'<div class=card>No workflows yet</div>'}
draw();setInterval(draw,2000)
</script>"""


@app.get("/", response_class=HTMLResponse)
@app.get("/console", response_class=HTMLResponse)
def console():
    return PAGE.replace("__TITLE__", "workflow console").replace("__MODE__", "console")


@app.get("/approve", response_class=HTMLResponse)
def approve_card():
    return PAGE.replace("__TITLE__", "owner approval").replace("__MODE__", "approve")
