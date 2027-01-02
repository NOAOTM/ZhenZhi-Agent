"use client";
/* 2026-12-27 定版增强面板：真实数据源、本地偏好、合规替代如实标注。 */
import { useEffect, useState } from "react";

export type Profile = { name: string; school: string; grade: string; topics: string[] };
export const TOPIC_OPTIONS = ["人工智能","机器学习","生物医学","材料科学","化学","物理","环境科学","教育学","经济学","计算机视觉","新能源","临床医学"];
const TOPIC_EN: Record<string,string> = {"人工智能":"artificial intelligence","机器学习":"machine learning","生物医学":"biomedicine","材料科学":"materials science","化学":"chemistry","物理":"physics","环境科学":"environmental science","教育学":"education","经济学":"economics","计算机视觉":"computer vision","新能源":"renewable energy","临床医学":"clinical medicine"};
export function getProfile(): Profile {
  try { const p = JSON.parse(localStorage.getItem("zz-profile") || "{}");
    return { name: p.name||"", school: p.school||"", grade: p.grade||"", topics: Array.isArray(p.topics)&&p.topics.length?p.topics:["人工智能"] };
  } catch { return { name:"", school:"", grade:"", topics:["人工智能"] }; }
}
export function saveProfile(p: Profile) { localStorage.setItem("zz-profile", JSON.stringify(p)); }
const box: React.CSSProperties = { border:"1px solid #dbe4f0", borderRadius:14, padding:16, margin:"14px 0", background:"#fbfdff" };
const btn: React.CSSProperties = { background:"#2563eb", color:"#fff", border:0, borderRadius:8, padding:"7px 14px", cursor:"pointer" };
const chip = (on:boolean): React.CSSProperties => ({ border:"1px solid #b9c9e2", borderRadius:999, padding:"4px 12px", cursor:"pointer", background:on?"#2563eb":"#fff", color:on?"#fff":"#234" });
const inp: React.CSSProperties = { border:"1px solid #c4d2e6", borderRadius:8, padding:"7px 10px", marginRight:8 };

export function ProfilePanel() {
  const [p, setP] = useState<Profile>({name:"",school:"",grade:"",topics:["人工智能"]});
  const [msg, setMsg] = useState("");
  useEffect(()=>{ setP(getProfile()); },[]);
  const toggle = (t:string)=> setP({...p, topics: p.topics.includes(t)?p.topics.filter(x=>x!==t):[...p.topics,t]});
  return (<section style={box}><h3>个人资料与研究方向偏好</h3>
    <p style={{color:"#567"}}>研究方向会喂给文献库、灵感前沿与智能对话推荐问题；保存在本机浏览器。</p>
    <input style={inp} placeholder="姓名/昵称" value={p.name} onChange={e=>setP({...p,name:e.target.value})} />
    <input style={inp} placeholder="学校" value={p.school} onChange={e=>setP({...p,school:e.target.value})} />
    <select style={inp} value={p.grade} onChange={e=>setP({...p,grade:e.target.value})}>
      <option value="">年级</option>{["大一","大二","大三","大四","硕士","博士","教师","校外人员"].map(g=><option key={g}>{g}</option>)}
    </select>
    <div style={{display:"flex",flexWrap:"wrap",gap:8,margin:"12px 0"}}>{TOPIC_OPTIONS.map(t=><button key={t} style={chip(p.topics.includes(t))} onClick={()=>toggle(t)}>{t}</button>)}</div>
    <button style={btn} onClick={()=>{saveProfile(p);setMsg("已保存，文献库/灵感/对话推荐将按此方向更新");}}>保存偏好</button> <span>{msg}</span>
  </section>);
}

type Slide = { title: string; body: string };
export function PptEditor({ initial }: { initial: Slide[] }) {
  const [slides, setSlides] = useState<Slide[]>(initial);
  const [tpl, setTpl] = useState("学术蓝");
  const templates: Record<string,{bg:string;fg:string;accent:string}> = {
    "学术蓝":{bg:"0F2B5B",fg:"FFFFFF",accent:"7FB3FF"}, "清新绿":{bg:"EAF7EF",fg:"123524",accent:"1E9E6A"},
    "暖阳橙":{bg:"FFF3E6",fg:"4A2400",accent:"F07B1D"}, "简约白":{bg:"FFFFFF",fg:"111827",accent:"2563EB"}};
  useEffect(()=>{ setSlides(initial); },[initial]);
  async function exportPptx() {
    const PptxGenJS = (await import("pptxgenjs")).default;
    const pptx = new PptxGenJS(); const t = templates[tpl];
    slides.forEach((s,i)=>{ const sl = pptx.addSlide();
      sl.background = { color: t.bg };
      sl.addText(s.title, { x:0.6,y:0.5,w:8.8,h:1,fontSize:i===0?32:26,bold:true,color:t.fg });
      sl.addText(s.body, { x:0.6,y:1.7,w:8.8,h:3.6,fontSize:16,color:t.fg,lineSpacing:26 });
      sl.addText("ZhenZhi-Agent · 免费普惠", { x:0.6,y:5.1,w:8,h:0.3,fontSize:10,color:t.accent }); });
    await pptx.writeFile({ fileName: "zhenzhi-slides.pptx" });
  }
  if (!slides.length) return null;
  return (<section style={box}><h3>PPT 在线编辑与重新导出</h3>
    <label>模板：<select style={inp} value={tpl} onChange={e=>setTpl(e.target.value)}>{Object.keys(templates).map(t=><option key={t}>{t}</option>)}</select></label>
    {slides.map((s,i)=>(<div key={i} style={{margin:"10px 0"}}>
      <input style={{...inp,width:"92%",fontWeight:700}} value={s.title} onChange={e=>setSlides(slides.map((x,j)=>j===i?{...x,title:e.target.value}:x))} />
      <textarea style={{...inp,width:"92%",minHeight:70,marginTop:6}} value={s.body} onChange={e=>setSlides(slides.map((x,j)=>j===i?{...x,body:e.target.value}:x))} />
    </div>))}
    <button style={btn} onClick={()=>setSlides([...slides,{title:"新幻灯",body:""}])}>加一页</button>{" "}
    <button style={btn} onClick={exportPptx}>按所选模板导出 PPTX</button>
  </section>);
}

type Paper = { title:string; authors:string[]; journal:string; date:string; summary:string; summary_note:string; url:string; source:string; topic:string };
export function LiteraturePanel() {
  const [topics, setTopics] = useState<string[]>(["人工智能"]);
  const [items, setItems] = useState<Paper[]>([]);
  const [state, setState] = useState("选择研究方向后，每天打开即拉取最新文献");
  const [favs, setFavs] = useState<string[]>([]);
  const [slides, setSlides] = useState<Slide[]>([]);
  useEffect(()=>{ setTopics(getProfile().topics); try{setFavs(JSON.parse(localStorage.getItem("zz-fav-papers")||"[]"));}catch{} },[]);
  async function load() {
    setState("正在从 OpenAlex / arXiv 拉取最新文献…");
    const q = topics.map(t=>TOPIC_EN[t]||t).join(",");
    try { const r = await fetch(`/api/enhance/literature?topics=${encodeURIComponent(q)}&days=30`);
      const d = await r.json(); setItems(d.items||[]);
      setState(`已更新：${(d.items||[]).length} 篇（${d.since} 至今，OpenAlex + arXiv 真实数据源）`);
      const p = getProfile(); saveProfile({...p, topics});
    } catch { setState("拉取失败，请稍后重试（数据源网络问题，不会用编造文献填充）"); }
  }
  function fav(p:Paper){ const n = favs.includes(p.url)?favs.filter(x=>x!==p.url):[...favs,p.url]; setFavs(n); localStorage.setItem("zz-fav-papers",JSON.stringify(n)); }
  function makeSlides(p:Paper){ setSlides([
    {title:p.title, body:`${p.authors.join(", ")}\n${p.journal} · ${p.date}`},
    {title:"一句话看懂", body:p.summary||"（该条目暂无摘要，请点来源链接查看原文）"},
    {title:"为什么值得读", body:"与你的研究方向「"+p.topic+"」相关；建议结合原文方法与数据进一步核验。"},
    {title:"来源", body:p.url}]); }
  return (<section style={box}><h3>文献库 · 按研究方向每日更新</h3>
    <div style={{display:"flex",flexWrap:"wrap",gap:8}}>{TOPIC_OPTIONS.map(t=><button key={t} style={chip(topics.includes(t))} onClick={()=>setTopics(topics.includes(t)?topics.filter(x=>x!==t):[...topics,t])}>{t}</button>)}</div>
    <p><button style={btn} onClick={load}>更新今日文献</button> <span style={{color:"#567"}}>{state}</span></p>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fill,minmax(300px,1fr))",gap:12}}>
    {items.map((p,i)=>(<article key={i} style={{border:"1px solid #e2eaf5",borderRadius:12,padding:12,background:"#fff"}}>
      <b>{p.title}</b><div style={{color:"#567",fontSize:13,margin:"6px 0"}}>{p.authors.join(", ")} · {p.journal} · {p.date} · {p.source}</div>
      <p style={{fontSize:14}}>{p.summary||"暂无摘要"}</p><div style={{color:"#889",fontSize:12}}>{p.summary_note}</div>
      <p><a href={p.url} target="_blank" rel="noreferrer">来源链接</a>{" "}
      <button onClick={()=>fav(p)}>{favs.includes(p.url)?"★ 已收藏":"☆ 收藏"}</button>{" "}
      <button onClick={()=>makeSlides(p)}>一键生成讲义/PPT</button></p></article>))}
    </div><PptEditor initial={slides} /></section>);
}

export function NewsPanel() {
  const [items,setItems]=useState<any[]>([]); const [state,setState]=useState("按你的研究方向拉取全球真实新闻");
  async function load(){ setState("正在拉取真实新闻 RSS…");
    const q=getProfile().topics.map(t=>TOPIC_EN[t]||t).join(",");
    try{ const d=await (await fetch(`/api/enhance/news?topics=${encodeURIComponent(q)}`)).json();
      setItems(d.items||[]); setState(`已更新 ${(d.items||[]).length} 条，每条带来源链接可核验`);
    }catch{ setState("新闻源暂时不可达，不会用模型编造新闻填充"); } }
  useEffect(()=>{ load(); },[]);
  return (<section style={box}><h3>灵感前沿 · 全球新闻（真实数据源）</h3><p style={{color:"#567"}}>{state}</p>
    <button style={btn} onClick={load}>刷新今日新闻</button>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fill,minmax(300px,1fr))",gap:12,marginTop:12}}>
    {items.map((n,i)=>(<article key={i} style={{border:"1px solid #e2eaf5",borderRadius:12,padding:12,background:"#fff"}}>
      <b>{n.title}</b><div style={{color:"#567",fontSize:13,margin:"6px 0"}}>{n.source} · {n.date}</div>
      <p style={{fontSize:14}}>{n.summary}</p><a href={n.url} target="_blank" rel="noreferrer">来源链接</a></article>))}</div></section>);
}

export function FoodPanel() {
  const [items,setItems]=useState<any[]>([]); const [q,setQ]=useState("");
  const [state,setState]=useState("授权浏览器定位后，卡片式推荐附近美食；也可直接搜索地点");
  async function load(lat:number,lon:number,kw:string){ setState("正在查询 OpenStreetMap 合规地点数据…");
    try{ const d=await (await fetch(`/api/enhance/food?lat=${lat}&lon=${lon}&q=${encodeURIComponent(kw)}`)).json();
      setItems(d.items||[]); setState(`${d.note}；共 ${(d.items||[]).length} 家`);
    }catch{ setState("地点数据暂时不可达，请稍后重试"); } }
  function locate(){ if(!navigator.geolocation){setState("浏览器不支持定位，请用搜索");return;}
    setState("等待定位授权…");
    navigator.geolocation.getCurrentPosition(p=>load(p.coords.latitude,p.coords.longitude,q),
      ()=>setState("定位未授权：可输入城市/学校名搜索，如「杭州 面馆」"),{timeout:10000}); }
  return (<section style={box}><h3>美食推荐 · 附近卡片</h3><p style={{color:"#567"}}>{state}</p>
    <input style={inp} placeholder="搜索：菜系/店名/城市" value={q} onChange={e=>setQ(e.target.value)} />
    <button style={btn} onClick={locate}>定位找附近美食</button>{" "}
    <button style={btn} onClick={()=>load(0,0,q)}>搜索</button>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fill,minmax(240px,1fr))",gap:12,marginTop:12}}>
    {items.map((f,i)=>(<article key={i} style={{border:"1px solid #f0dfc8",borderRadius:14,padding:14,background:"linear-gradient(160deg,#fff8ef,#fff)"}}>
      <div style={{fontSize:26}}>🍜</div><b>{f.name}</b>
      <div style={{color:"#765",fontSize:13,margin:"6px 0"}}>{f.cuisine||f.kind}{f.distance_m!=null?` · 约 ${f.distance_m} 米`:""}</div>
      <div style={{fontSize:13}}>{f.address}</div>
      <p><a href={f.url} target="_blank" rel="noreferrer">来源：{f.source}</a>{" · "}
      <a href={`https://www.openstreetmap.org/directions?to=${f.lat},${f.lon}`} target="_blank" rel="noreferrer">导航</a></p></article>))}</div>
    <p style={{color:"#889",fontSize:12}}>合规说明：小红书式卡片体验，数据来自 OpenStreetMap，不抓取小红书帖子内容。</p></section>);
}

export function Chart2DPanel() {
  const [chart,setChart]=useState("line"); const [style,setStyle]=useState("python");
  const [img,setImg]=useState(""); const [state,setState]=useState("Excel/CSV 直接导入：第一列为类别，其余列为数值系列");
  async function run(file:File){ setState("正在渲染 2D 图…");
    const fd=new FormData(); fd.append("file",file); fd.append("chart",chart); fd.append("style",style);
    const r=await fetch("/api/enhance/chart2d",{method:"POST",body:fd});
    if(!r.ok){ setState("渲染失败："+(await r.text()).slice(0,160)); return; }
    setImg(URL.createObjectURL(await r.blob())); setState("已生成，可下载 PNG"); }
  return (<section style={box}><h3>数据图表 · 2D 常用图 + Excel 导入</h3><p style={{color:"#567"}}>{state}</p>
    <select style={inp} value={chart} onChange={e=>setChart(e.target.value)}>
      <option value="line">折线图</option><option value="bar">柱状图</option><option value="scatter">散点图</option>
      <option value="pie">饼图</option><option value="area">面积图</option></select>
    <select style={inp} value={style} onChange={e=>setStyle(e.target.value)}>
      <option value="origin">Origin 风格</option><option value="matlab">MATLAB 风格</option><option value="python">Python 风格</option></select>
    <input type="file" accept=".xlsx,.csv,.tsv" onChange={e=>e.target.files?.[0]&&run(e.target.files[0])} />
    {img&&<div><img src={img} alt="2D图表" style={{maxWidth:"100%",marginTop:12}} /><p><a href={img} download="chart2d.png">下载 PNG</a></p></div>}
    <p style={{color:"#889",fontSize:12}}>原有五种 3D 图保留在下方/原图表区。</p></section>);
}

export function DiagramPanel() {
  const [kind,setKind]=useState("flow"); const [title,setTitle]=useState("实验流程示意图");
  const [steps,setSteps]=useState("样品制备,反应测量,数据采集,分析处理,结果输出"); const [svg,setSvg]=useState("");
  async function run(){ const r=await fetch("/api/enhance/diagram",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({kind,title,steps:steps.split(/[,，]/)})});
    setSvg(URL.createObjectURL(await r.blob())); }
  return (<section style={box}><h3>科研绘图 · 示意图生成</h3>
    <select style={inp} value={kind} onChange={e=>setKind(e.target.value)}>
      <option value="flow">流程图</option><option value="apparatus">实验装置示意图</option></select>
    <input style={inp} value={title} onChange={e=>setTitle(e.target.value)} />
    <input style={{...inp,width:"46%"}} value={steps} onChange={e=>setSteps(e.target.value)} placeholder="步骤用逗号分隔" />
    <button style={btn} onClick={run}>生成示意图</button>
    {svg&&<div><img src={svg} alt="示意图" style={{maxWidth:"100%",marginTop:12}} /><p><a href={svg} download="diagram.svg">下载 SVG</a></p></div>}</section>);
}


async function preprocessCourseImage(file:File){
  const url=URL.createObjectURL(file); const img=new Image();
  await new Promise<void>((res,rej)=>{img.onload=()=>res(); img.onerror=()=>rej(new Error("图片加载失败")); img.src=url;});
  const scale=Math.min(3,Math.max(1,2200/Math.max(1,img.naturalWidth)));
  const c=document.createElement("canvas"); c.width=Math.round(img.naturalWidth*scale); c.height=Math.round(img.naturalHeight*scale);
  const ctx=c.getContext("2d")!; ctx.fillStyle="#fff"; ctx.fillRect(0,0,c.width,c.height); ctx.drawImage(img,0,0,c.width,c.height);
  const id=ctx.getImageData(0,0,c.width,c.height); const d=id.data;
  for(let i=0;i<d.length;i+=4){ const g=0.299*d[i]+0.587*d[i+1]+0.114*d[i+2]; const v=g>185?255:g<95?0:Math.round((g-95)*255/90); d[i]=d[i+1]=d[i+2]=v; }
  ctx.putImageData(id,0,0); URL.revokeObjectURL(url); return c;
}
export function CoursePanel() {
  const [courses,setCourses]=useState<any[]>([]); const [state,setState]=useState("导入 Excel 课表或图片表格（OCR），自动加入日程");
  useEffect(()=>{ try{setCourses(JSON.parse(localStorage.getItem("zz-courses")||"[]"));}catch{} },[]);
  function save(list:any[]){ const all=[...courses,...list]; setCourses(all); localStorage.setItem("zz-courses",JSON.stringify(all));
    setState(`已识别并加入日程 ${list.length} 门课（共 ${all.length} 条）`); }
  async function importExcel(file:File){ setState("正在识别课表…"); const fd=new FormData(); fd.append("file",file);
    const r=await fetch("/api/enhance/course-import",{method:"POST",body:fd}); const d=await r.json();
    if(d.courses?.length) save(d.courses); else setState(d.note||d.error||"未识别到课程"); }
  async function importImage(file:File){ setState("正在 OCR 识别图片表格（浏览器端 Tesseract）…");
    try{ const w=window as any;
      if(!w.Tesseract){ await new Promise<void>((res,rej)=>{ const s=document.createElement("script");
        s.src="https://cdn.jsdelivr.net/npm/tesseract.js@5/dist/tesseract.min.js"; s.onload=()=>res(); s.onerror=()=>rej(); document.head.appendChild(s); }); }
      const canvas=await preprocessCourseImage(file); const {data}=await w.Tesseract.recognize(canvas,"chi_sim+eng",{tessedit_pageseg_mode:"6"}); (window as any).__lastCourseOcrText=data.text;
      const d=await (await fetch("/api/enhance/course-ocr-text",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:data.text})})).json();
      if(d.courses?.length) save(d.courses); else setState(`OCR 完成（${d.ocr_chars} 字）但未识别到课程行，请换清晰图片或用 Excel 导入`);
    }catch{ setState("OCR 组件加载失败（网络/CDN），请改用 Excel 导入"); } }
  return (<section style={box}><h3>今日课程 · 课表导入与学习通</h3><p style={{color:"#567"}}>{state}</p>
    <label>Excel 课表 <input type="file" accept=".xlsx,.csv" onChange={e=>e.target.files?.[0]&&importExcel(e.target.files[0])} /></label>{" "}
    <label>图片表格 OCR <input type="file" accept="image/*" onChange={e=>e.target.files?.[0]&&importImage(e.target.files[0])} /></label>
    <p><a href="https://i.chaoxing.com/" target="_blank" rel="noreferrer" style={{...btn,textDecoration:"none",display:"inline-block"}}>打开超星学习通（新窗口）</a></p>
    <p style={{color:"#889",fontSize:12}}>学习通不保存你的密码；登录态由学习通平台/浏览器本身保持。因平台限制无法可靠嵌入，故新窗口打开。</p>
    <ul>{courses.map((c,i)=><li key={i}>周{c.weekday} {c.start}–{c.end} · {c.name}{c.place?` · ${c.place}`:""}</li>)}</ul></section>);
}

export function ChatEnhance() {
  const [topics,setTopics]=useState<string[]>([]); const [q,setQ]=useState("");
  const [items,setItems]=useState<any[]>([]); const [state,setState]=useState("");
  useEffect(()=>{ setTopics(getProfile().topics); },[]);
  const recs = topics.flatMap(t=>[`最近${t}领域有什么重要进展？`,`用通俗的话解释${t}的一个核心概念`,`给我一份${t}入门学习路线`]);
  async function search(){ setState("联网搜索中（Bing 真实结果）…");
    try{ const d=await (await fetch(`/api/enhance/websearch?q=${encodeURIComponent(q)}`)).json();
      setItems(d.items||[]); setState(`找到 ${(d.items||[]).length} 条，带来源链接`);
    }catch{ setState("联网搜索暂时不可达"); } }
  return (<section style={box}><h3>智能对话增强：多轮记忆 · 联网搜索 · 方向推荐</h3>
    <p style={{color:"#567"}}>同会话多轮记忆：下方对话会带上本会话上下文（追问「那它呢」也能接上）。按你的研究方向推荐问题：</p>
    <div style={{display:"flex",flexWrap:"wrap",gap:8}}>{recs.slice(0,6).map((r,i)=><button key={i} style={chip(false)} onClick={()=>setQ(r)}>{r}</button>)}</div>
    <p><input style={{...inp,width:"62%"}} placeholder="联网搜索关键词（真实数据源带链接）" value={q} onChange={e=>setQ(e.target.value)} />
    <button style={btn} onClick={search}>联网搜索</button> <span>{state}</span></p>
    <ul>{items.map((it,i)=><li key={i}><a href={it.url} target="_blank" rel="noreferrer">{it.title}</a><div style={{color:"#567",fontSize:13}}>{it.summary}</div></li>)}</ul></section>);
}

function diffLines(a:string,b:string){
  const A=a.split(/\n/),B=b.split(/\n/); const out:{t:string;k:string}[]=[];
  const setB=new Set(B),setA=new Set(A);
  A.forEach(l=>{ if(l.trim()) out.push({t:l,k:setB.has(l)?"same":"del"}); });
  B.forEach(l=>{ if(l.trim()&&!setA.has(l)) out.push({t:l,k:"add"}); });
  return out;
}

async function textTransform(kind:string,text:string,extra:any={}){
  const r=await fetch("/api/enhance/text-transform",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({kind,text,...extra})});
  const d=await r.json().catch(()=>({})); if(!r.ok) throw new Error(d.detail||("请求失败 "+r.status)); return d;
}
export function PolishEnhance(){
  const [orig,setOrig]=useState(""); const [pol,setPol]=useState(""); const [style,setStyle]=useState("学术"); const [busy,setBusy]=useState(false); const [err,setErr]=useState("");
  async function run(){ if(!orig.trim())return; setBusy(true); setErr(""); try{ const d=await textTransform("polish",orig,{style}); setPol(d.result||""); }catch(e:any){ setErr(e.message||"润色失败"); } setBusy(false); }
  const rows=diffLines(orig,pol);
  return (<section style={box}><h3>润色 · 自动改动对照（红删绿增）</h3>
    <p style={{color:"#567"}}>粘贴原文后点“生成润色”，结果会自动填入右侧并在下方逐行对照，无需再粘贴。</p>
    <div style={{display:"grid",gridTemplateColumns:"1fr 1fr",gap:12}}>
      <textarea style={{...inp,minHeight:150}} placeholder="原文" value={orig} onChange={e=>setOrig(e.target.value)} />
      <textarea style={{...inp,minHeight:150}} placeholder="润色结果将自动出现在这里" value={pol} onChange={e=>setPol(e.target.value)} />
    </div>
    <select style={inp} value={style} onChange={e=>setStyle(e.target.value)}><option>学术</option><option>简洁</option><option>正式</option><option>通顺</option></select>
    <button style={btn} disabled={busy||!orig.trim()} onClick={run}>{busy?"润色中…":"生成润色并自动对照"}</button>
    {err&&<p style={{color:"#c00"}}>{err}</p>}
    {pol&&<div data-testid="polish-diff" style={{marginTop:12}}><h4>原文 / 润色逐行改动对照</h4>{rows.map((r,i)=>(<div key={i} style={{fontFamily:"monospace",fontSize:13,padding:"3px 8px",background:r.t==="del"?"#ffecec":r.t==="add"?"#e9f9ee":"transparent",color:r.t==="del"?"#b00020":r.t==="add"?"#137333":"inherit",textDecoration:r.t==="del"?"line-through":"none",whiteSpace:"pre-wrap"}}>{r.t==="del"?"- ":r.t==="add"?"+ ":"  "}{r.k}</div>))}</div>}
  </section>);
}
export function TranslateEnhance(){
  const [orig,setOrig]=useState(""); const [tr,setTr]=useState(""); const [lang,setLang]=useState("中文"); const [busy,setBusy]=useState(false); const [err,setErr]=useState("");
  async function run(){ if(!orig.trim())return; setBusy(true); setErr(""); try{ const d=await textTransform("translate",orig,{target_lang:lang}); setTr(d.result||""); }catch(e:any){ setErr(e.message||"翻译失败"); } setBusy(false); }
  const a=orig.split(String.fromCharCode(10)+String.fromCharCode(10)).filter(x=>x.trim()); const b=tr.split(String.fromCharCode(10)+String.fromCharCode(10)).filter(x=>x.trim()); const n=Math.max(a.length,b.length);
  return (<section style={box}><h3>翻译 · 自动段落对照</h3>
    <p style={{color:"#567"}}>粘贴原文（可整页文献）后点“生成翻译”，译文会自动按段与原文并列对照，无需再粘贴。</p>
    <textarea style={{...inp,minHeight:140,width:"100%"}} placeholder="原文" value={orig} onChange={e=>setOrig(e.target.value)} />
    <select style={inp} value={lang} onChange={e=>setLang(e.target.value)}><option>中文</option><option>英文</option><option>日文</option></select>
    <button style={btn} disabled={busy||!orig.trim()} onClick={run}>{busy?"翻译中…":"生成翻译并自动对照"}</button>
    {err&&<p style={{color:"#c00"}}>{err}</p>}
    {tr&&<div data-testid="translate-compare" style={{marginTop:12}}><h4>原文 / 译文段落对照</h4><table style={{width:"100%",borderCollapse:"collapse",fontSize:13}}><thead><tr><th style={{textAlign:"left",padding:6,borderBottom:"1px solid #ddd",width:"50%"}}>原文</th><th style={{textAlign:"left",padding:6,borderBottom:"1px solid #ddd"}}>译文</th></tr></thead><tbody>{Array.from({length:n}).map((_,i)=>(<tr key={i}><td style={{verticalAlign:"top",padding:6,borderBottom:"1px solid #eee",whiteSpace:"pre-wrap"}}>{a[i]||""}</td><td style={{verticalAlign:"top",padding:6,borderBottom:"1px solid #eee",whiteSpace:"pre-wrap",background:"#f6fff8"}}>{b[i]||""}</td></tr>))}</tbody></table></div>}
  </section>);
}

export function ImageEnhance() {
  const [preset,setPreset]=useState("写实摄影"); const [prompt,setPrompt]=useState("");
  const presets:Record<string,string>={"写实摄影":"photorealistic, detailed, natural light","动漫插画":"anime illustration, vibrant","水彩国风":"watercolor, chinese ink painting style","赛博朋克":"cyberpunk, neon lights","极简海报":"minimalist poster design","3D渲染":"3d render, octane, soft studio light"};
  return (<section style={box}><h3>AI 文生图 · 风格预设（本地 DreamShaper）</h3>
    <div style={{display:"flex",flexWrap:"wrap",gap:8}}>{Object.keys(presets).map(p=><button key={p} style={chip(preset===p)} onClick={()=>setPreset(p)}>{p}</button>)}</div>
    <p><input style={{...inp,width:"62%"}} placeholder="描述你想生成的画面" value={prompt} onChange={e=>setPrompt(e.target.value)} /></p>
    <p style={{color:"#567"}}>把这句粘到下方文生图输入框即可：<b>{prompt?`${prompt}, ${presets[preset]}`:presets[preset]}</b></p>
    <p style={{color:"#889",fontSize:12}}>生成进度/排队提示与生成历史在下方原图区显示（本地 DreamShaper，不收费）。</p></section>);
}
