/* Tent mode buttons (SPRAY / RELEASE / WORK) for the 4x4. Shared by the phone page (/m) and the main dash.
   Buttons only queue a request; the tent AI loop (the only writer) applies it, runs the timer, and restores everything. */
(function(){
const root=document.getElementById("modes-root");if(!root)return;
const LAB={spray:"SPRAY MODE",release:"RELEASE MODE",work:"TENT WORK MODE"};
const DESC={spray:"150 min. Exhaust pre-set to 3+, vents hard if RH goes over 60, dehumidifier trigger 58, canopy fan stays on. Urgent phone alert at RH 64+.",
 release:"75 min. Canopy fan and exhaust off for the predator release, dehumidifier trigger 58. Exhaust returns at RH 62+ (or 80F+). Urgent phone alert at RH 64+.",
 work:"30 min. 4x4 light dimmed to 30%, exhaust off. Exhaust comes back if RH hits 62 or T goes over 82F. Light and exhaust are put back when it ends."};
const CONF={spray:"Start SPRAY MODE for 150 minutes?",release:"Start RELEASE MODE for 75 minutes?",work:"Start TENT WORK MODE for 30 minutes? The 4x4 light will be dimmed to about 30% and the exhaust fan turned off."};
const css=document.createElement("style");
css.textContent=`.tm{background:#141b17;border:1px solid #24302a;border-radius:14px;padding:12px;margin:10px 0;color:#e8f2ec;font:16px/1.4 system-ui,sans-serif}
.tm h2{font-size:15px;margin:0 0 8px;color:#8fa398;font-weight:600;text-transform:uppercase;letter-spacing:.05em}
.tm button{font:inherit;color:#e8f2ec;background:#1e2a24;border:1px solid #24302a;border-radius:12px;min-height:56px;padding:10px 12px;width:100%;margin:5px 0;text-align:left;cursor:pointer}
.tm button small{display:block;color:#8fa398;font-size:12px;font-weight:400;margin-top:2px}
.tm button:disabled{opacity:.45}.tm .sp{border-color:#3d7a52}.tm .rl{border-color:#4aa8ff}.tm .wk{border-color:#ffb74d}
.tm .on{background:#10261a;border:2px solid #3ddc84;border-radius:12px;padding:10px;margin:6px 0}
.tm .on.work{background:#2a2110;border-color:#ffb74d}.tm .on.release{background:#0f1f2e;border-color:#4aa8ff}
.tm .big{font-size:32px;font-weight:700;letter-spacing:.03em}.tm .mu{color:#8fa398;font-size:13px}
.tm .cx{background:#3a1f1f;border-color:#7a3a3a;font-weight:700;text-align:center;min-height:64px}
.tm .warn{color:#ffb74d}`;
document.head.appendChild(css);
let S=null,fetchedAt=0,busy=false;
const mmss=s=>{s=Math.max(0,Math.round(s));return String(Math.floor(s/60)).padStart(2,"0")+":"+String(s%60).padStart(2,"0")};
const hhmm=iso=>iso?new Date(iso).toLocaleTimeString([],{hour:"numeric",minute:"2-digit"}):"";
function render(){
 if(!S){root.innerHTML='<div class="tm"><h2>Tent modes · 4x4</h2><div class="mu">loading…</div></div>';return}
 const a=S.active,pend=(S.pending||[]);
 let h='<div class="tm"><h2>Tent modes · 4x4</h2>';
 if(a){
  const rem=Math.max(0,a.remaining_s-(Date.now()-fetchedAt)/1000);
  const restoring=a.phase==="restoring";
  h+=`<div class="on ${a.mode}"><div>${LAB[a.mode]||a.mode} ${restoring?"· restoring prior settings…":"is ON"}</div>
  ${restoring?"":`<div class="big" id="tm-cd">${mmss(rem)}</div><div class="mu">ends ${hhmm(a.expires)} · then it restores itself</div>`}
  ${a.tripped?'<div class="warn">Safety tripped: exhaust is back on</div>':""}</div>
  <button class="cx" id="tm-cancel" ${restoring?"disabled":""}>${restoring?"Restoring…":"CANCEL / END "+(LAB[a.mode]||"MODE")}</button>`;
 }else if(pend.length){
  h+=`<div class="on"><div>${pend[0].action==="cancel"?"Cancel":"Start "+(LAB[pend[0].mode]||"")} sent. Waiting for the loop…</div></div>`;
 }else{
  h+=`<button class="sp" data-m="spray">🧴 SPRAY MODE<small>${DESC.spray}</small></button>
  <button class="rl" data-m="release">🐞 RELEASE MODE<small>${DESC.release}</small></button>
  <button class="wk" data-m="work">🔧 TENT WORK MODE<small>${DESC.work}</small></button>`;
 }
 const m=S.msg;
 if(m&&m.text)h+=`<div class="mu" style="margin-top:6px">Loop: ${m.text}${m.ts?" · "+hhmm(m.ts):""}</div>`;
 h+='<div class="mu" style="margin-top:6px">One mode at a time. Lights are never turned on in the dark.</div></div>';
 root.innerHTML=h;
 root.querySelectorAll("[data-m]").forEach(b=>b.onclick=()=>start(b.dataset.m));
 const c=document.getElementById("tm-cancel");if(c)c.onclick=cancel;
}
async function post(body){
 const r=await fetch("/api/m/mode",{method:"POST",headers:{"Content-Type":"application/json","X-Tent-Phone":"1"},body:JSON.stringify(body)});
 return r.json();
}
async function start(m){if(busy||!confirm(CONF[m]))return;busy=true;try{const j=await post({action:"start",mode:m});if(!j.ok)alert(j.error||"failed")}catch(e){alert("failed: "+e.message)}busy=false;poll()}
async function cancel(){if(busy)return;busy=true;try{const j=await post({action:"cancel",mode:S&&S.active?S.active.mode:""});if(!j.ok)alert(j.error||"failed")}catch(e){alert("failed: "+e.message)}busy=false;poll()}
async function poll(){try{const r=await fetch("/api/mode",{cache:"no-store"});S=await r.json();fetchedAt=Date.now();render()}catch(e){}}
setInterval(()=>{if(document.hidden)return;const cd=document.getElementById("tm-cd");if(cd&&S&&S.active)cd.textContent=mmss(Math.max(0,S.active.remaining_s-(Date.now()-fetchedAt)/1000))},1000);
setInterval(()=>{if(!document.hidden)poll()},4000);
render();poll();
})();
