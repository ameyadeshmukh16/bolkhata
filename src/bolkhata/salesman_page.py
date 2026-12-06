"""Mobile salesman page served at /salesman. Single file, no build step.
Mic needs HTTPS (or localhost). Audio: mic -> 16 kHz PCM16 -> /ws/salesman; model audio 24 kHz PCM16 -> speaker."""
from fastapi.responses import HTMLResponse

HTML = r"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>BolKhata salesman</title>
<style>
*{box-sizing:border-box}body{margin:0;font:16px system-ui;background:#f6f4ef;color:#1d1d1b;padding-bottom:110px}
header{background:#1d3b2f;color:#fff;padding:12px 16px;display:flex;justify-content:space-between;align-items:center}
header b{font-size:17px}#listen{display:flex;align-items:center;gap:6px;font-size:13px}
#dot{width:12px;height:12px;border-radius:50%;background:#999}#dot.on{background:#e5483b;animation:p 1s infinite}
@keyframes p{50%{opacity:.35}}
main{padding:12px;max-width:640px;margin:auto}
.card{background:#fff;border-radius:12px;padding:12px 14px;margin:10px 0;box-shadow:0 1px 3px #0002}
.state{display:inline-block;padding:3px 10px;border-radius:10px;background:#e6efe9;font-weight:700;font-size:14px}
.AWAIT_APPROVAL{background:#ffe9b8}.COMPLETE{background:#c9eed3}.RESOLVE_EXCEPTION{background:#ffd5d0}.RETRY_SAFE{background:#ffd5d0}
.line{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #eee}
.sup{font-size:12px;color:#8a4b00;background:#fff1d6;border-radius:6px;padding:1px 6px;margin-left:6px}
.sup s{opacity:.7}
.rule{border-left:4px solid #b3372b;padding-left:10px}.opt{font-size:14px;margin:4px 0;color:#333}
.me{color:#1d3b2f}.ai{color:#1b4f9c}.t{margin:4px 0;font-size:15px}
small{color:#666}
#bar{position:fixed;left:0;right:0;bottom:0;background:#fff;padding:12px 16px calc(12px + env(safe-area-inset-bottom));box-shadow:0 -2px 8px #0002;display:flex;gap:10px;align-items:center}
#mic{flex:1;font:inherit;font-weight:700;padding:16px;border:0;border-radius:14px;background:#1d7a4a;color:#fff}
#mic.live{background:#b3372b}#lang{font:inherit;padding:14px 8px;border-radius:12px;border:1px solid #ccc}
#consent{font-size:13px;color:#444}
</style>
<header><b>BolKhata</b><span id=listen><span id=dot></span><span id=lt>mic off</span></span></header>
<main>
 <div class=card id=consent>Voice is sent to Google Gemini to process this order. Tell the shopkeeper you are using it. Raw audio is not stored. Tap the red button to stop at any time.</div>
 <div class=card id=draft><span class=state id=st>NO ORDER</span> <small id=shop></small><div id=lines></div><div id=tot></div></div>
 <div class=card id=ruleCard style=display:none></div>
 <div class=card><b>Conversation</b><div id=tx></div></div>
 <div class=card><small id=meta>tokens: 0 &middot; tool calls: 0</small></div>
</main>
<div id=bar><select id=lang><option value=mr-IN>Marathi</option><option value=hi-IN>Hindi</option><option value=en-IN>English</option></select>
<button id=mic>Start talking</button></div>
<script>
const $=id=>document.getElementById(id);
let ws,ctx,stream,node,playCtx,playAt=0,sources=[],tools=0,tokens=0,lastIn=null,lastOut=null;
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function say(cls,text,ref){ // streaming transcript chunks append to the latest line of the same speaker
  let el=ref=='in'?lastIn:lastOut;
  if(!el){el=document.createElement('div');el.className='t '+cls;$('tx').appendChild(el);if(ref=='in'){lastIn=el;lastOut=null}else{lastOut=el;lastIn=null}}
  el.textContent+=text;el.scrollIntoView({block:'nearest'})}
function draw(v){
  $('st').textContent=v.state;$('st').className='state '+v.state;$('shop').textContent=v.retailer_name?(' '+v.retailer_name+' · '+v.workflow_id):(' '+v.workflow_id);
  const sup={};(v.history||[]).forEach(h=>sup[h.sku_id]=h); // last correction per item
  $('lines').innerHTML=v.lines.map(l=>{const h=sup[l.sku_id];
    return `<div class=line><span>${l.qty} × ${esc(l.name)}${h?`<span class=sup><s>${h.superseded_qty}</s> changed to ${h.new_qty}</span>`:''}</span><b>₹${l.line_total}</b></div>`}).join('');
  $('tot').innerHTML=v.lines.length?`<p><b>Total ₹${v.total}</b></p>`:'';
  const rc=$('ruleCard');
  if(v.state=='AWAIT_APPROVAL'){rc.style.display='block';rc.innerHTML='<b>Waiting for the owner to approve…</b><br><small>The owner decides this on their phone.</small>'}
  else if(v.state!='RESOLVE_EXCEPTION'){rc.style.display='none'}}
function showRule(r){ if(!r)return;const c=$('ruleCard');c.style.display='block';
  c.innerHTML=`<div class=rule><b>Rule failed: ${esc(r.rule)}</b><br><small>${esc(JSON.stringify(r.facts))}</small>`+
   r.options.map(o=>`<div class=opt>• ${esc(o.kind)} <small>${esc(JSON.stringify(o.params))}</small> ${o.requires_approval?'<b>(needs owner)</b>':''}</div>`).join('')+'</div>'}
function onMsg(e){
  if(typeof e.data!='string'){play(e.data);return}
  const d=JSON.parse(e.data);
  if(d.type=='transcript_in')say('me',d.text,'in');
  else if(d.type=='transcript_out')say('ai',d.text,'out');
  else if(d.type=='state')draw(d.view);
  else if(d.type=='tool'){tools++;if(d.result&&d.result.failed_rule)showRule(d.result.failed_rule);meta()}
  else if(d.type=='approval_notice'){say('ai','[owner decided: '+d.state+']','out');lastOut=null}
  else if(d.type=='interrupted'){stopPlayback()}
  else if(d.type=='usage'){tokens=d.total||tokens;meta()}
  else if(d.type=='closed'){say('ai','['+d.reason+']','out');stop()}
}
function meta(){$('meta').innerHTML=`tokens: ${tokens} &middot; tool calls: ${tools}`}
function play(buf){ // 24 kHz PCM16 -> scheduled buffers
  if(!playCtx)playCtx=new AudioContext({sampleRate:24000});
  const i16=new Int16Array(buf),f=new Float32Array(i16.length);for(let i=0;i<i16.length;i++)f[i]=i16[i]/32768;
  const b=playCtx.createBuffer(1,f.length,24000);b.copyToChannel(f,0);
  const s=playCtx.createBufferSource();s.buffer=b;s.connect(playCtx.destination);
  playAt=Math.max(playAt,playCtx.currentTime+0.02);s.start(playAt);playAt+=b.duration;sources.push(s);
  s.onended=()=>{sources=sources.filter(x=>x!==s)}}
function stopPlayback(){sources.forEach(s=>{try{s.stop()}catch(e){}});sources=[];playAt=0}
const WORKLET=`class P extends AudioWorkletProcessor{constructor(){super();this.buf=[];this.n=0}
process(i){const c=i[0][0];if(c){this.port.postMessage(c.slice(0))}return true}}registerProcessor('pcm',P)`;
async function start(){
  $('mic').disabled=true;
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
  }catch(e){say('ai','[microphone blocked or needs HTTPS: '+e.name+']','out');$('mic').disabled=false;return}
  ctx=new AudioContext();await ctx.resume();
  await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET],{type:'application/javascript'})));
  const src=ctx.createMediaStreamSource(stream);node=new AudioWorkletNode(ctx,'pcm');src.connect(node);
  const proto=location.protocol=='https:'?'wss':'ws';
  ws=new WebSocket(`${proto}://${location.host}/ws/salesman?salesman_id=sm1&lang=${$('lang').value}`);
  ws.binaryType='arraybuffer';ws.onmessage=onMsg;ws.onclose=()=>stop();
  const ratio=ctx.sampleRate/16000;let acc=[];
  node.port.onmessage=e=>{ // downsample to 16 kHz by averaging, batch to ~100 ms, send PCM16
    if(!ws||ws.readyState!=1)return;const x=e.data;
    for(let i=0;i<x.length;i+=ratio){let s=0,n=0;for(let j=i;j<Math.min(i+ratio,x.length);j++){s+=x[j];n++}acc.push(Math.max(-1,Math.min(1,s/n)))}
    if(acc.length>=1600){const pcm=new Int16Array(acc.length);for(let i=0;i<acc.length;i++)pcm[i]=acc[i]*32767;ws.send(pcm.buffer);acc=[]}};
  $('dot').className='on';$('lt').textContent='listening';$('mic').textContent='Stop';$('mic').className='live';$('mic').disabled=false;
}
function stop(){
  try{ws&&ws.readyState==1&&ws.send(JSON.stringify({type:'stop'}))}catch(e){}
  try{ws&&ws.close()}catch(e){}ws=null;
  if(stream){stream.getTracks().forEach(t=>t.stop());stream=null}
  if(ctx){ctx.close();ctx=null}
  stopPlayback();
  $('dot').className='';$('lt').textContent='mic off';$('mic').textContent='Start talking';$('mic').className='';$('mic').disabled=false}
$('mic').onclick=()=>ws?stop():start();
</script></html>"""


def register(app):
    @app.get("/salesman", response_class=HTMLResponse)
    def salesman_page():
        return HTML
