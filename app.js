const QDY = [["auto","自动最高"],["or4","原画"],["uhd","超清"],["hd","高清"],["sd","标清"],["ld","流畅"],["md","极速"]];
const QKS = [["auto","自动"],["flv","FLV直连"],["hls","HLS备用"]];
let SRCQ = {douyin:QDY, ks:QKS};        // 服务端 /api/state 里的 sources 会覆盖这份
function sniff(s){ return /kuaishou\.com|chenzhongtech\.com|kwai|yximgs\.com|gifshow\.com|ksapisrv/i.test(s||"") ? "ks" : "douyin"; }
let S = null, want = "auto", src = "douyin", page = location.hash.replace("#","") || "rec", tt;
const Q = () => SRCQ[src] || QDY;
const $ = s => document.querySelector(s);
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function toast(m, bad){ const t=$("#toast"); t.textContent=m; t.className=bad?"on bad":"on"; clearTimeout(tt); tt=setTimeout(()=>t.className="",2600); }
async function post(p,d){
  const r = await fetch(p,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(d||{})});
  const j = await r.json().catch(()=>({ok:false,err:"服务返回不是JSON，看命令行日志"}));
  if(j.ok === false) throw new Error(j.err||"失败了");
  return j;
}
function ago(s){ if(s==null) return "—"; if(s<60) return "刚刚"; if(s<3600) return Math.floor(s/60)+"分钟前"; if(s<86400) return Math.floor(s/3600)+"小时前"; return Math.floor(s/86400)+"天前"; }
function hm(t){ if(!t) return "--:--"; const d=new Date(t*1000), p=n=>String(n).padStart(2,"0"); return p(d.getHours())+":"+p(d.getMinutes()); }
function dur(sec){ if(!sec) return "—"; const h=Math.floor(sec/3600),m=Math.floor(sec%3600/60),s=sec%60; return h? h+":"+String(m).padStart(2,"0")+":"+String(s).padStart(2,"0") : m+":"+String(s).padStart(2,"0"); }
function tag(t){
  if(t.state==="rec") return t.live ? '<span class="tag rec"><i></i>REC</span>' : '<span class="tag wait">准备中</span>';
  if(t.state==="paused") return '<span class="tag paus">‖ 已暂停</span>';
  if(t.state==="done") return '<span class="tag done">✓ 已完成</span>';
  if(t.state==="ending") return '<span class="tag wait">合成中</span>';
  return '<span class="tag bad">! 出错了</span>';
}
function chips(){
  const c=$("#qchips"); c.innerHTML="";
  Q().forEach(([k,n])=>{ const b=document.createElement("div"); b.className="chip"+(k===want?" on":""); b.textContent=n;
    b.onclick=()=>{ want=k; chips(); }; c.appendChild(b); });
  const t=$("#qsrc"); if(t) t.textContent = src==="ks" ? "快手 · 只有一档，选的是线路" : "抖音";
}
function setSrc(k){                       // 粘的链接换了平台，档位行跟着换
  if(k===src) return;
  src=k;
  if(!Q().some(q=>q[0]===want)) want="auto";
  chips();
}
function q_opts(){                        // 设置里的默认清晰度：两家分开展
  let s = `<option value="auto">自动（各平台最高）</option>`;
  ["douyin","ks"].forEach(k=>{
    const cn = (S && S.sources && S.sources[k]) ? S.sources[k].cn : (k==="ks"?"快手":"抖音");
    const list = (SRCQ[k]||[]).filter(q=>q[0]!=="auto");
    if(list.length) s += `<optgroup label="${cn}">${list.map(q=>`<option value="${q[0]}">${q[1]}</option>`).join("")}</optgroup>`;
  });
  return s;
}
function taskCard(t){
  const d=document.createElement("div"); d.className="task"+((t.state==="rec"&&t.live)?" live":"");
  const acts={rec:[["pause","暂停","gray"],["roll","存档续录","blue"],["stop","结束并合成",""]],
              paused:[["resume","继续录","blue"],["stop","合成","gray"],["del","删除","ghost"]],
              failed:[["retry","重试","blue"],["stop","合成","gray"],["del","删除","ghost"]],
              done:[["del","删除","ghost"]], ending:[], starting:[]}[t.state]||[];
  const nc = t.state==="failed" ? "note err" : (/暂停|磁盘|下播|记得/.test(t.note||"") ? "note warn" : "note");
  const nt = t.note || (t.state==="rec"&&t.live ? "断流会自动重连" : t.state==="done" ? "已存到下载目录" : t.state==="rec" ? "正在解析流地址…" : "");
  const sb = t.src && t.src!=="douyin" ? `<span class="srcb">${esc(t.src_cn||"快手")}</span>` : "";
  d.innerHTML =
    `<div class="th"><div class="ava ${t.state==="paused"?"p":t.state==="rec"?"":"off"}">${esc(t.nick.slice(0,1))}</div>
     <div class="tm"><div class="nm">${esc(t.nick)} ${sb}${tag(t)}</div>
     <div class="ttl">${esc(t.title||"（这场没写标题）")}</div>
     <div class="sub">${hm(t.started)} 开始 · 第 ${t.segs+1} 片 · ${esc(t.q_used||"—")}${t.rate_s?" · "+esc(t.rate_s):""}${t.part>1?" · 成品"+t.part:""}</div></div></div>
     <div class="stats"><div class="st"><em>${esc(t.dur_s)}</em><small>已录时长</small></div>
     <div class="st ${t.state==="rec"?"hot":""}"><em>${esc(t.bytes_s)}</em><small>${t.cap_s&&t.state==="rec"?"录到 / "+esc(t.cap_s):"占用"}</small></div>
     <div class="st"><em>${t.segs}</em><small>分片</small></div></div>
     <div class="tf"><div class="${nc}">${esc(nt)}</div>
     ${acts.map(a=>`<button class="btn mini ${a[2]}" data-id="${t.id}" data-act="${a[0]}">${a[1]}</button>`).join("")}</div>`;
  d.querySelectorAll("button").forEach(b=>b.onclick=async()=>{
    b.disabled=true;
    try{ await post("/api/act",{id:b.dataset.id,act:b.dataset.act});
      toast(b.dataset.act==="stop"?"开始合成，稍等几秒":b.dataset.act==="roll"?"这一段在合成，接着会自动开录":"好了"); refresh(); setTimeout(refresh,2000);
    }catch(e){ toast(e.message,1); b.disabled=false; }
  });
  return d;
}
function favCard(f){
  const d=document.createElement("div"); d.className="task";
  const av = f.cover
    ? `<img class="ava" src="${esc(f.cover)}" alt="" referrerpolicy="no-referrer" data-fb="${esc(f.nick.slice(0,1))}${f.live?"":"|off"}">`
    : `<div class="ava ${f.live?"":"off"}">${esc(f.nick.slice(0,1))}</div>`;
  const sb = f.src && f.src!=="douyin" ? `<span class="srcb">${esc(f.src_cn||"快手")}</span>` : "";
  const rid = f.src==="ks"
    ? (f.web_rid?" · 快手号 "+esc(f.web_rid)+(f.room_id?" · 本场 "+esc(f.room_id):""):"")
    : (f.web_rid?" · 房号 "+esc(f.web_rid)+" · 本场 "+esc(String(f.room_id||"").slice(-8)):f.room_id?" · 房间 "+esc(String(f.room_id).slice(-8)):"");
  d.innerHTML =
    `<div class="th">${av}
     <div class="tm"><div class="nm">${esc(f.nick)} ${sb}${f.live?'<span class="tag rec"><i></i>开播中</span>':'<span class="tag wait">没在播</span>'}</div>
     ${(f.title||f.note)?`<div class="ttl">${esc(f.title||f.note)}</div>`:""}
     <div class="sub">${ago(f.ago)}查过${rid}</div></div></div>
     <div class="tf"><div class="${f.live?"note warn":"note"}">${f.live?"先看一眼再决定录不录":"没开播，等它自己查"}</div>
     <button class="btn mini${f.live?"":" gray"}" data-a="pv">预览</button>
     <button class="btn mini blue" data-a="rec">录这个</button>
     <button class="btn mini gray" data-a="chk">查一次</button>
     <button class="btn mini ghost" data-a="del">删</button></div>`;
  const im=d.querySelector("img.ava");
  if(im) im.onerror=()=>{ const p=im.dataset.fb.split("|"); const o=document.createElement("div");
    o.className="ava"+(p[1]?" off":""); o.textContent=p[0]; im.replaceWith(o); };
  d.querySelectorAll("button").forEach(b=>b.onclick=async()=>{
    b.disabled=true; const a=b.dataset.a;
    try{
      if(a==="pv"){ openPreview(f); }
      else if(a==="rec"){ await post("/api/fav/record",{id:f.id,quality:want}); toast("开录了"); go("rec"); }
      else if(a==="chk"){ await post("/api/fav/check",{id:f.id}); toast("查过了"); }
      else { await post("/api/fav/del",{id:f.id}); }
      refresh(); setTimeout(refresh,1500);
    }catch(e){ toast(e.message,1); }
    b.disabled=false;
  });
  return d;
}
function fileCard(x){
  const d=document.createElement("div"); d.className="done";
  d.innerHTML =
    `<a class="ic" href="/api/get?name=${encodeURIComponent(x.name)}">▶</a>
     <div class="d1"><div class="fn">${esc(x.name)}</div>
     <div class="meta">${dur(x.sec)} · ${(x.bytes/1073741824).toFixed(2)} GB · ${new Date(x.mtime*1000).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"})}</div></div>
     <button class="btn mini ghost">删</button>`;
  d.querySelector("button").onclick=async()=>{
    if(!confirm("删掉这个成品文件？")) return;
    try{ await post("/api/file/del",{name:x.name}); toast("删了"); refresh(); }catch(e){ toast(e.message,1); }
  };
  return d;
}
function renderSet(){
  const c=S.conf, box=$("#sets");
  if(box.dataset.built==="1"){ return; }
  box.dataset.built="1";
  box.innerHTML =
    `<div class="set"><label>每段时长（分钟）</label><input data-k="seg_minutes" type="number" min="1" value="${c.seg_minutes}"></div>
     <div class="set"><label>收藏查询间隔（分钟）</label><input data-k="fav_minutes" type="number" min="1" value="${c.fav_minutes}"></div>
     <div class="set"><label>磁盘低于多少 MB 就停</label><input data-k="min_free_mb" type="number" min="100" value="${c.min_free_mb}"></div>
     <div class="set"><label>单个成品满多少 MB 就切新的（0 不切）</label><input data-k="part_mb" type="number" min="0" value="${c.part_mb}"></div>
     <div class="set"><label>默认清晰度</label><select data-k="quality">${q_opts()}</select></div>
     <div class="set"><label>输出目录（留空自动）</label><input data-k="out_dir" value="${esc(c.out_dir)}"></div>
     <div class="set"><label>录完保留分片（默认删）</label><button class="sw ${c.keep_segs?"on":""}" data-k="keep_segs"></button></div>
     <div class="set"><label>开播 / 录完时通知</label><button class="sw ${c.notify?"on":""}" data-k="notify"></button></div>
     <div class="row"><div class="hint">改完点保存，立刻生效</div><button class="btn blue" id="save">保存</button></div>`;
  box.querySelector("select").value=c.quality;
  box.querySelectorAll(".sw").forEach(b=>b.onclick=()=>b.classList.toggle("on"));
  $("#save").onclick=async()=>{
    const body={};
    box.querySelectorAll("input,select").forEach(i=>body[i.dataset.k]=i.value);
    box.querySelectorAll(".sw").forEach(b=>body[b.dataset.k]=b.classList.contains("on"));
    try{ await post("/api/conf",body); toast("存好了"); box.dataset.built=""; S=null; refresh(); }
    catch(e){ toast(e.message,1); }
  };
  $("#about").innerHTML =
    `<div class="hint">版本 ${esc(S.version)}<br>输出：<b>${esc(S.disk.out_dir)}</b><br>本页地址：<b>${esc(location.href)}</b><br>` +
    `命令行起：<b>bash start.sh</b> ｜ 停：<b>bash stop.sh</b> ｜ 状态：<b>bash stop.sh status</b></div>`;
}
function render(){
  if(!S) return;
  if(S.sources){ Object.keys(S.sources).forEach(k=>{   // 档位表以服务端为准
    SRCQ[k] = [["auto", k==="ks"?"自动":"自动最高"]].concat((S.sources[k].qualities||[]).filter(q=>q[0]!=="auto")); }); }
  $("#hpill").textContent="● 运行中"; $("#hpill").className="pill ok";
  const fm=S.disk.free_mb;
  $("#dpill").textContent="剩余 "+(fm>1024?(fm/1024).toFixed(1)+"G":fm+"M");
  $("#dpill").className="pill"+(fm<S.conf.min_free_mb?" bad":"");
  $("#outdir").textContent=S.disk.out_dir; $("#seglb").textContent=S.conf.seg_minutes; $("#favlb").textContent=S.conf.fav_minutes;
  const pm=+S.conf.part_mb||0, pl=$("#partlb");
  if(pl) pl.textContent = pm ? (pm>=1024 ? (pm/1024).toFixed(pm%1024?1:0)+" GB" : pm+" MB") : "不限";
  $("#tnum").textContent=S.tasks.filter(t=>t.state==="rec"||t.state==="paused"||t.state==="failed").length;
  $("#fnum").textContent=S.files.length; $("#fdir").textContent=S.disk.out_dir;
  const T=$("#tasks"); T.innerHTML="";
  if(!S.tasks.length) T.innerHTML='<div class="empty">还没有任务，粘个链接开始</div>';
  S.tasks.forEach(t=>T.appendChild(taskCard(t)));
  const F=$("#favs"); F.innerHTML="";
  if(!S.favs.length) F.innerHTML='<div class="empty">还没收藏主播，去"收藏"页粘一条直播链接</div>';
  S.favs.forEach(f=>F.appendChild(favCard(f)));
  const FL=$("#files"); FL.innerHTML="";
  if(!S.files.length) FL.innerHTML='<div class="empty">还没有成品</div>';
  S.files.forEach(x=>FL.appendChild(fileCard(x)));
  $("#log").innerHTML=S.log.slice(-40).map(l=>esc(l).replace(/^(\d\d:\d\d:\d\d)/,'<span style="color:#4A5876">$1</span>')).join("<br>");
  renderSet();
}
function go(p){
  page=p;
  document.querySelectorAll(".page").forEach(e=>e.classList.add("hide"));
  const el=$("#page-"+p); if(el) el.classList.remove("hide");
  document.querySelectorAll("nav a").forEach(a=>a.classList.toggle("on",a.getAttribute("href")==="#"+p));
  if(p!=="set") $("#sets").dataset.built="";
  if(history.replaceState) history.replaceState(null,"","#"+p);
}
async function refresh(){
  try{ const r=await fetch("/api/state?t="+Date.now()); S=await r.json(); render(); }
  catch(e){ $("#hpill").textContent="● 连不上"; $("#hpill").className="pill bad"; }
}
["#url","#furl"].forEach(s=>{ const el=$(s); if(el) el.addEventListener("input",()=>setSrc(sniff(el.value))); });
$("#go").onclick=async()=>{
  const u=$("#url").value.trim(); if(!u) return toast("先粘链接",1);
  const b=$("#go"); b.disabled=true; b.textContent="解析中…";
  try{ await post("/api/add",{url:u,quality:want}); toast("开录了"); $("#url").value=""; setSrc("douyin"); refresh(); setTimeout(refresh,2500); }
  catch(e){ toast(e.message,1); }
  b.disabled=false; b.textContent="开始录制";
};
$("#fadd").onclick=async()=>{
  const u=$("#furl").value.trim(); if(!u) return toast("先粘链接",1);
  const b=$("#fadd"); b.disabled=true; b.textContent="解析中…";
  try{ await post("/api/fav/add",{url:u}); toast("收藏好了"); $("#furl").value=""; setSrc("douyin"); refresh(); }
  catch(e){ toast(e.message,1); }
  b.disabled=false; b.textContent="收藏";
};
/* ------------------------------------------------------------------ 预览直播 */
let PV = null;                       // {hls, id, q}
let pvq = "sd";                      // 预览默认标清（原画一路跑着很吃流量），点档位后会记住
let hlsReady = null;
function loadHls(){                  // 按需加载，不拖慢首页
  if(hlsReady) return hlsReady;
  hlsReady = new Promise((ok, no) => {
    if(window.Hls) return ok(window.Hls);
    const s = document.createElement("script");
    s.src = "/vendor/hls.min.js"; s.onload = () => ok(window.Hls); s.onerror = () => no(new Error("播放器脚本没加载上"));
    document.body.appendChild(s);
  });
  return hlsReady;
}
function pvTip(m, bad){ const t=$("#pvtip"); t.textContent=m||""; t.style.color=bad?"#FFB3C0":""; t.style.display=m?"":"none";
  const v=$("#pvplayer"); if(v) v.style.visibility=(bad&&m)?"hidden":""; }   // 取不到流就别摆个空播放器
function pvStop(){
  if(PV && PV.hls){ try{ PV.hls.destroy(); }catch(e){} }
  const v=$("#pvplayer"); if(v){ v.removeAttribute("src"); try{v.load();}catch(e){} }
  PV = null;
}
function pvQues(p){
  const box=$("#pvq"); box.innerHTML="";
  (p.qualities||[]).forEach(([q,cn,kind])=>{
    const b=document.createElement("div"); b.className="chip"+(q===p.q?" on":"");
    b.textContent=cn+(kind==="hls"?"":" ·播不了");
    b.onclick=()=>{ if(kind!=="hls") return toast("这一档只给了 flv，浏览器播不了"); pvq=q; pvPlay(p.id,q); };
    box.appendChild(b);
  });
}
async function pvPlay(id, quality){
  const v=$("#pvplayer"); if(!v) return;
  pvStop(); pvTip("正在取流…");
  let p;
  try{ p = await post("/api/fav/preview",{id:id,quality:quality||"auto"}); }
  catch(e){ pvTip("取不到流："+e.message,1); return; }
  if(!p.hls){ pvTip("这一场只给了 flv 地址，浏览器播不了；可以直接点「录这个」",1); return; }
  let Hls;
  try{ Hls = await loadHls(); }
  catch(e){ pvTip("播放器没加载上（ vendor/hls.min.js 得跟服务一起推上去 ）",1); return; }
  if(!Hls || !Hls.isSupported()){          // 少数安卓浏览器有原生 HLS，先试一下
    if(v.canPlayType("application/vnd.apple.mpegurl")) v.src=p.hls;
    else { pvTip("这个浏览器不支持在网页里播直播，换一个（或在抖音里看）",1); return; }
  }else{
    const h = new Hls({maxBufferLength:20, liveSyncDurationCount:2, manifestLoadingMaxRetry:2,
                       fragLoadingMaxRetry:3, levelLoadingMaxRetry:2});
    PV = {hls:h, id:id, q:quality || p.q || "auto"};
    h.on(Hls.Events.ERROR,(ev,st)=>{
      if(!st||!st.fatal) return;
      try{ h.destroy(); }catch(e){}
      if(PV) PV.hls=null;
      pvTip("流断了（"+st.type+"）。直播地址带签名会过期，点「换链接重连」",1);
    });
    h.loadSource(p.hls); h.attachMedia(v);
    h.on(Hls.Events.MANIFEST_PARSED,()=>{ pvTip(""); v.play().catch(()=>pvTip("浏览器拦了自动播放，点一下画面")); });
  }
  $("#pvnick").textContent=p.nick; $("#pvtitle").textContent=p.title||"";
  $("#pvnote").textContent="当前 "+p.q_cn+" · 地址带签名，过期点右边重取";
  p.q = p.q || quality; p.id = id; pvq = p.q || pvq; pvQues(p);
  const cv=$("#pvcover"); if(cv) cv.style.display="none";
}
async function openPreview(f){
  $("#pv").classList.add("on");
  const cv=$("#pvcover");
  if(cv){ cv.src=f.cover||""; cv.style.display=f.cover?"":"none"; }
  $("#pvnick").textContent=f.nick; $("#pvtitle").textContent=f.title||"";
  $("#pvq").innerHTML="";
  if(!f.live) pvTip("这边记的是没在播，先试一下（可能刚开播还没查到）…",1);
  else pvTip("正在取流…");
  await pvPlay(f.id, pvq);
}
$("#pvclose").onclick=()=>{ pvStop(); $("#pv").classList.remove("on"); pvTip(""); };
$("#pvreload").onclick=()=>{ if(PV) pvPlay(PV.id, PV.q); else toast("还没在播呢"); };
$("#pvrec").onclick=async()=>{
  if(!PV) return toast("先取到流再说",1);
  try{ await post("/api/fav/record",{id:PV.id,quality:PV.q||want}); toast("开录了");
       pvStop(); $("#pv").classList.remove("on"); go("rec"); refresh(); }
  catch(e){ toast(e.message,1); }
};
$("#pvplayer").onclick=e=>{ const v=e.currentTarget; v.paused ? v.play().catch(()=>{}) : v.pause(); };
document.addEventListener("keydown",e=>{ if(e.key==="Escape" && $("#pv").classList.contains("on")) $("#pvclose").click(); });

document.querySelectorAll("nav a").forEach(a=>a.onclick=e=>{ e.preventDefault(); go(a.getAttribute("href").slice(1)); refresh(); });
window.addEventListener("hashchange",()=>go(location.hash.replace("#","")||"rec"));
chips(); go(page); refresh(); setInterval(refresh,3000);
