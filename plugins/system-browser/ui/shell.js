(() => {
"use strict";
const $ = id => document.getElementById(id);
const paths = {
  back:"M20 12H4m7-7-7 7 7 7", forward:"M4 12h16m-7-7 7 7-7 7",
  reload:"M20 10a8 8 0 1 0 0 5M20 4v6h-6", x:"m6 6 12 12M6 18 18 6", plus:"M5 12h14M12 5v14",
  menu:"M4 6h16M4 12h16M4 18h16", search:"M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
  globe:"M22 12A10 10 0 1 1 2 12a10 10 0 0 1 20 0ZM2 12h20M12 2q-9 10 0 20 9-10 0-20",
  star:"m12 2 3 6.5 7 1-5 5 1.2 7-6.2-3.4-6.2 3.4L7 14.5l-5-5 7-1Z",
  history:"M3 10a9 9 0 1 1 1 7M3 4v6h6m3-3v6l4 2",
  download:"M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  pick:"M8 3H3v5m13-5h5v5M3 16v5h5m2-11 11 4-5 2-2 5Z",
  spark:"M10 4q0 9 9 9-9 0-9 9 0-9-9-9 9 0 9-9ZM19 2v6m-3-3h6",
  hand:"M7 13V6a1.5 1.5 0 0 1 3 0v5-7a1.5 1.5 0 0 1 3 0v7-6a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-13 4l-4-6q0-3 3-1l2 2",
  external:"M12 4H4v16h16v-8M14 3h7v7M10 14 21 3",
  code:"m7 7-5 5 5 5M17 7l5 5-5 5M14 3l-4 18",
  lock:"M5 10h14v11H5ZM8 10V7a4 4 0 0 1 8 0v3",
  copy:"M8 8h12v13H8ZM15 5V3H3v13h2", settings:"M3 7h5m4 0h9M3 17h9m4 0h5M8 4h4v6H8ZM12 14h4v6h-4Z",
  camera:"M3 7h5l2-3h4l2 3h5v13H3ZM16 13a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  folder:"M3 5h7l2 3h9v12H3Z", minus:"M4 12h16", up:"m5 15 7-7 7 7", down:"m5 9 7 7 7-7",
  private:"M2 12h20M5 12 8 4l4 2 4-2 3 8M10 17a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm10 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm-10 0h4",
};
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns,"svg"), path = document.createElementNS(ns,"path");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("fill","none");
  svg.setAttribute("stroke","currentColor");
  // 16px 图标在 1× 屏幕上会跨像素行，横线需要足够的笔画宽度。
  svg.setAttribute("stroke-width","2.1");
  svg.setAttribute("stroke-linecap","round");
  svg.setAttribute("stroke-linejoin","round");
  path.setAttribute("d",paths[name]);
  svg.dataset.glyph=name;
  svg.append(path);
  return svg;
}
function el(tag, cls="", text="") {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}
function button(label, glyph, click, cls="", compact=false) {
  const b = el("button",cls);
  b.title = label;
  b.setAttribute("aria-label",label);
  if (glyph) b.append(icon(glyph));
  if (!compact) b.append(el("span","ellipsis",label));
  b.onclick = click;
  return b;
}
const tiny = (label,glyph,click) => button(label,glyph,click,"",true);
function line(...children) {
  const row=el("div","line");
  row.append(...children);
  return row;
}
function host(url) {
  try { return new URL(url).hostname.replace(/^www\./,"") || "本地文件"; }
  catch { return url; }
}
const address=$("address"), panel=$("panel"), shade=$("shade");
let bridge, state={}, current={}, active="", geometry="";
let records={history:[],downloads:[]}, errors={}, tools="source";
const send=(action,value=null)=>bridge.dispatch(action, JSON.stringify(value));
const open=name=>send("panel",name);
const navigate=value=>{ if(value.trim()) { address.blur(); send("navigate",value); } };
function layout() {
  const top=document.querySelector("header").offsetHeight, dock=$("tools").offsetHeight;
  document.documentElement.style.setProperty("--top",top+"px");
  $("home").style.bottom=dock+"px";
  if(geometry!==top+":"+dock) {
    geometry=top+":"+dock;
    send("layout",[top,dock]);
  }
}
function render(next) {
  const changed=state.url!==next.url;
  state=next;
  current=state;
  $("home").hidden=!state.home;
  $("tools").hidden=!state.tools;
  $("privacy").hidden=!state.private;
  $("quick").hidden=state.private;
  $("back").disabled=!state.back;
  $("forward").disabled=!state.forward;
  $("reload").dataset.act=current.loading?"stop":"reload";
  $("reload").title=current.loading?"停止":"刷新";
  $("reload").replaceChildren(icon(current.loading?"x":"reload"));
  $("protocol").replaceChildren(icon(state.home?"search":current.url.startsWith("https:")?"lock":"globe"));
  for(const id of ["pick","share"]){
    $(id).hidden=state.private;
    $(id).disabled=state.home;
  }
  const external=$("external");
  external.disabled=state.home;
  const verify=!state.home && !!state.turnstile;
  if (external.classList.contains("verify")!==verify) {
    external.classList.toggle("verify",verify);
    external.title=verify?"验证遇到问题时，在系统浏览器中继续。登录状态和表单内容不会同步。":"在系统浏览器打开";
    external.replaceChildren(icon("external"));
    if (verify) external.append(el("span","","系统打开"));
  }
  $("pick").classList.toggle("on",state.picking);
  $("pick").title=state.picking?"退出标注 · Esc":"选择元素或位置进行标注";
  $("pick").setAttribute("aria-pressed",String(state.picking));
  if(changed || document.activeElement!==address)address.value=state.home?"":current.url;
  if(changed)$("search").value="";
  if(active==="agent")renderPanel("agent");
  if(active==="menu")renderPanel("menu");
  layout();
}
function renderHome(){
  const recent=$("recent");
  recent.replaceChildren();
  if(records.history.length)recent.append(el("h3","","最近访问"));
  const seen=new Set();
  for(const item of records.history){
    const domain=host(item.url);
    if(seen.has(domain))continue;
    seen.add(domain);
    const title=item.title && item.title.length<80 && !item.title.includes("://")?item.title:domain;
    const b=button(title,"globe",()=>navigate(item.url));
    b.append(el("small","",domain));
    b.title=item.url;
    recent.append(b);
    if(seen.size===5)break;
  }
  layout();
}
function heading(text) {
  const h=line(el("span","",text), tiny("关闭","x",()=>open("")));
  h.className+=" heading";
  panel.append(h);
}
function action(text,glyph,fn,disabled=false){
  const b=button(text,glyph,fn,"row");
  b.disabled=disabled;
  panel.append(b);
  return b;
}
function confirmButton(label,fn){
  const b=button(label,null,()=>{
    if(b.dataset.confirmed)fn();
    else { b.dataset.confirmed="yes";b.textContent="确认"+label; b.classList.add("danger"); }
  });
  return b;
}
function renderMenu(){
  const item=(label,glyph,cmd,disabled=false)=>action(label,glyph,()=>send(cmd),disabled);
  const group=(label,glyph,name)=>action(label,glyph,()=>open(name));
  const zoom=line(el("span","","页面缩放"),tiny("缩小","minus",()=>send("zoom",-1)),
    button(state.zoom+"%",null,()=>send("zoom",0)),tiny("放大","plus",()=>send("zoom",1)));
  zoom.style.justifyContent="space-between";
  zoom.style.paddingLeft="8px";
  zoom.children[2].id="zoom";
  panel.append(zoom,el("hr"));
  item("复制链接","copy","copy",state.home);
  action("页内查找","search",()=>open("find"),state.home);
  if(!state.private) {
    item("保存视口截图","camera","screenshot",state.home);
    item("链接另存为","download","save",state.home);
    panel.append(el("hr"));
    group("历史记录","history","history");
    group("下载管理","folder","downloads");
    group("拦截设置","settings","settings");
    group("已保存的密码","lock","passwords");
  }
  panel.append(el("hr"));
  const aiLabel=state.private?"隐身浏览":state.manual?"恢复 AI 访问":state.busy?"停止 AI 操作并接管":"浏览器自动化…";
  action(aiLabel,state.manual?"hand":"spark",()=>{
    if(state.private)return open("");
    if(state.manual)return send("resume");
    if(state.busy)return send("takeover");
    open("agent");
  },state.private);
  item("新建隐身窗口","private","private");
  item("网页开发者工具","code","inspect");
  item("关闭当前标签页","x","quit");
}
function recordButton(row,kind) {
  const download=kind==="downloads";
  const name=download?row.path.split(/[\\/]/).pop():row.title||host(row.url);
  const failed=download && ["interrupted","cancelled"].includes(row.state);
  const action=failed ? ()=>send("save",row.url) : download ? ()=>send("folder",row.id) : ()=>navigate(row.url);
  const b=button(name,failed?"reload":download?"folder":"globe",action,"item record",true);
  const info=el("div");
  const status={finished:"完成",downloading:"下载中",interrupted:"中断",cancelled:"取消"};
  const detail=failed ? "未保存 · "+host(row.url) : download ?
    (status[row.state]||row.state)+" · "+Math.ceil(row.bytes_received/1024)+" KB · "+row.path : row.url;
  info.append(el("div","ellipsis",name),el("div","note",detail));
  b.append(info);
  if(failed){
    b.append(el("span","","重新下载"));
    b.setAttribute("aria-label","重新下载 "+name);
  }
  b.title=failed ? "重新下载 · "+row.url : detail;
  return b;
}
function selectRecord(e,input,openSingle=false){
  if(e.isComposing || e.keyCode===229 || !["ArrowDown","ArrowUp","Enter"].includes(e.key))return false;
  const items=Array.from(panel.querySelectorAll(".item"));
  const selected=panel.querySelector(".key-active");
  if(items.length && (e.key==="ArrowDown" || e.key==="ArrowUp")){
    e.preventDefault();
    const down=e.key==="ArrowDown";
    const index=selected ? items.indexOf(selected)+(down?1:-1) : down?0:items.length-1;
    const next=items[(index+items.length)%items.length];
    if(selected)selected.classList.remove("key-active");
    next.classList.add("key-active");
    input.setAttribute("aria-activedescendant",next.id);
    const rect=next.getBoundingClientRect(), bounds=panel.getBoundingClientRect();
    if(rect.top<bounds.top)panel.scrollTop+=rect.top-bounds.top-4;
    else if(rect.bottom>bounds.bottom)panel.scrollTop+=rect.bottom-bounds.bottom+4;
    return true;
  }
  const target=selected || (openSingle && items.length===1 && input.value.trim() ? items[0] : null);
  if(e.key==="Enter" && target){
    e.preventDefault();
    target.click();
    return true;
  }
  return false;
}
function renderRecords(kind){
  const names={history:"历史记录",downloads:"下载管理"};
  const previous=$("filter");
  const prev=previous ? previous.value : "";
  const focus=!previous || document.activeElement===previous;
  const caret=previous && [previous.selectionStart,previous.selectionEnd];
  panel.replaceChildren();
  heading(names[kind]);
  const filter=el("input"), list=el("div");
  filter.id="filter";
  filter.value=prev;
  const label=kind==="downloads"?"下载记录":"历史记录";
  filter.placeholder="筛选"+label;
  if(kind==="history"){
    filter.placeholder+=" · ↑↓ 选择，回车打开";
    filter.onkeydown=e=>{selectRecord(e,filter,true);};
  }
  filter.setAttribute("aria-label",filter.placeholder);
  const controls=line(filter,tiny("刷新","reload",()=>open(kind)));
  if(kind==="downloads")controls.append(tiny("打开下载目录","folder",()=>send("folder")));
  controls.classList.add("record-controls");
  panel.append(controls,list);
  let actionButton, filtering;
  const draw=()=>{
    // 筛选时只提供恢复完整列表的动作，同时撤销之前的清空确认。
    if(filtering!==Boolean(filter.value)){
      filtering=Boolean(filter.value);
      if(actionButton)actionButton.remove();
      if(filtering){
        actionButton=button("清除筛选",null,()=>{ filter.value=""; draw(); filter.focus(); });
      }else{
        actionButton=confirmButton("清空全部",()=>send("clear",kind));
        actionButton.disabled=!records[kind].length;
        actionButton.title="清空全部"+label;
      }
      controls.append(actionButton);
    }
    list.replaceChildren();
    filter.removeAttribute("aria-activedescendant");
    const query=filter.value.trim().toLowerCase();
    for(const row of records[kind]){
      if(![row.title,row.url,row.path].join(" ").toLowerCase().includes(query))continue;
      const item=recordButton(row,kind);
      item.id=kind+"-"+list.children.length;
      const entry=line(item);
      if(kind!=="downloads")entry.append(tiny("在新标签页中打开","plus",()=>send("new",row.url)));
      list.append(entry);
    }
    if(!list.children.length)list.append(el("p","",errors[kind]|| (filter.value?"没有匹配项":"暂无"+label)));
  };
  filter.oninput=draw;
  draw();
  if(focus){
    filter.focus();
    if(caret)filter.setSelectionRange(...caret);
  }
}
function check(label,checked=false) {
  const box=el("input"), wrap=el("label");
  box.type="checkbox"; box.checked=checked;
  wrap.append(box,el("span","check"),label);
  panel.append(wrap);
  return box;
}
function actions(...buttons){
  const row=el("div","actions");
  row.append(...buttons);
  panel.append(row);
}
function renderSettings(config){
  heading("拦截设置");
  const fields={enabled:"在 DriFox 内接管链接",intercept_web:"打开 HTTP / HTTPS 网页",intercept_html:"打开本地 HTML 文件"};
  const boxes=Object.entries(fields).map(([key,label])=>[key,check(label,config[key])]);
  actions(button("取消",null,()=>open("")),button("保存",null,
    ()=>send("settings",Object.fromEntries(boxes.map(([key,b])=>[key,b.checked]))),"primary"));
}
function renderPasswords([rows,available]) {
  active="passwords";
  shade.hidden=false;
  shade.className="";
  panel.className="";
  panel.replaceChildren();
  heading("已保存的密码");
  panel.append(el("p","","密码保存在本机系统钥匙串中。"));
  if(!available) {
    panel.append(el("p","","系统钥匙串不可用，无法安全读取或保存密码。"));
    return;
  }
  const filter=el("input"), list=el("div");
  filter.placeholder="筛选网站或用户名";
  const draw=()=>{
    list.replaceChildren();
    const query=filter.value.toLowerCase();
    for(const row of rows) {
      if(!(row.origin+" "+row.username).toLowerCase().includes(query))continue;
      const label=button(row.origin,null,()=>{},"item");
      label.onclick=()=>{};
      label.append(el("small","",row.username||"无用户名"));
      const remove=tiny("删除","x",()=>{});
      remove.onclick=()=>send("passwordRemove",row.id);
      const copy=tiny("复制密码","copy",()=>send("passwordCopy",row.id));
      list.append(line(label,copy,remove));
    }
    if(!list.children.length)list.append(el("p","",query?"没有匹配项":"尚未保存密码"));
  };
  filter.oninput=draw;
  panel.append(filter,list);
  draw();
}
function renderPasswordMatches([origin,rows]) {
  active="passwordFill";
  shade.hidden=false;
  shade.className="";
  panel.className="";
  panel.style.top=panel.style.left="";
  panel.replaceChildren();
  heading("已保存的登录信息");
  panel.append(el("p","note",origin+" · 选择后填入当前页面"));
  for(const row of rows) {
    const use=button(row.username||"无用户名","lock",()=>send("fillPassword",row.id),"row");
    panel.append(use);
  }
  actions(button("关闭",null,()=>open("")));
}
function renderPasswordPrompt([id,origin,username]) {
  active="passwordSave";
  shade.hidden=false;
  shade.className="";
  panel.className="";
  panel.style.top=panel.style.left="";
  panel.replaceChildren();
  heading("保存网页密码？");
  panel.append(el("div","",host(origin)),el("p","note","用户名 · "+username));
  panel.append(el("p","","密码只保存在本机系统钥匙串中，不会加入聊天消息或浏览历史。"));
  actions(button("暂不保存","x",()=>send("dismissPassword",id)),
    button("保存密码","lock",()=>send("savePassword",id),"primary"));
}
function renderAgent(){
  heading(state.manual?"已手动接管":"浏览器自动化");
  if(state.reason)panel.append(el("div","",state.reason));
  panel.append(el("p","",state.manual?"AI 已暂停。完成操作后，恢复访问并在对话中让 AI 继续。":"AI 可通过浏览器工具读取和操作标签页。登录或填写敏感信息前，请先手动接管。"));
  actions(button(state.manual?"恢复 AI 访问":"手动接管",state.manual?"spark":"hand",
    ()=>send(state.manual?"resume":"takeover"),"primary"));
  if(state.activity.length)panel.append(el("hr"),el("h3","","最近操作"));
  for(const text of state.activity)panel.append(el("p","",text));
}
function renderShare(){
  heading("交给 AI");
  panel.append(el("div","ellipsis",current.title),el("div","note",current.url));
  const note=el("textarea");
  note.placeholder="让 AI 做什么？";
  panel.append(note);
  const shot=check("附上当前视口截图的本地路径");
  panel.append(el("p","","网页内容会显示为一条引用。发送前可在输入框上方点 × 单独移除。"));
  actions(button("在页面标注","pick",()=>send("pick",note.value.trim())),button("添加到对话","spark",
    ()=>send("share",{note:note.value,shot:shot.checked}),"primary"));
  note.focus();
}
function renderFind(){
  const input=el("input"), matches=el("small");
  input.placeholder="在页面中查找";
  matches.id="matches";
  const find=previous=>send("find",{query:input.value,previous});
  input.onkeydown=e=>{ if(e.key==="Enter"&&!e.isComposing)find(e.shiftKey); };
  panel.append(line(input,matches,tiny("上一处","up",()=>find(true)),tiny("下一处","down",()=>find(false)),tiny("关闭","x",()=>open(""))));
  input.focus();
}
function suggestions(){
  address.removeAttribute("aria-activedescendant");
  panel.replaceChildren();
  const q=address.value.trim().toLowerCase();
  const seen=new Set();
  for(const row of records.history){
    if(!q || !(row.title+" "+row.url).toLowerCase().includes(q) || seen.has(row.url)) continue;
    seen.add(row.url);
    const item=recordButton(row,"suggest");
    item.id="suggest-"+seen.size;
    panel.append(line(item));
    if(seen.size===6)break;
  }
  if(!seen.size)open("");
}
function renderPanel(name){
  const refreshing=name===active && (name==="history" || name==="downloads");
  active=name;
  address.removeAttribute("aria-activedescendant");
  shade.hidden=!name;
  shade.className=["find","suggest"].includes(name)?"light":"";
  panel.className=["menu","link"].includes(name)?"compact":"";
  panel.style.top=panel.style.left="";
  if(!refreshing)panel.replaceChildren();
  if(name==="menu")renderMenu();
  if(name==="suggest")suggestions();
  if(name==="find")renderFind();
  if(name==="agent")renderAgent();
  if(name==="share")renderShare();
  if(["history","downloads"].includes(name))renderRecords(name);
}
function renderLink([url,x,y]){
  action("在新标签页打开","plus",()=>send("new",url));
  action("复制链接","copy",()=>send("copy",url));
  if(!state.private)action("链接另存为","download",()=>send("save",url));
  panel.style.left=Math.max(4,Math.min(x,innerWidth-panel.offsetWidth-8))+"px";
  panel.style.top=Math.max(4,Math.min(y,innerHeight-panel.offsetHeight-8)-shade.offsetTop)+"px";
}
function toolTab(name){
  tools=name;
  for(const b of document.querySelectorAll("[data-tool]")){
    $(b.dataset.tool).hidden=b.dataset.tool!==tools;
    b.classList.toggle("on",b.dataset.tool===tools);
  }
}
function renderSites(items){
  $("sites").replaceChildren();
  for(const item of items){
    const types=["cookies","local","session"].filter(k=>item[k]).join(", ");
    $("sites").append(line(el("span","",item.name+" · "+types),confirmButton("清除",()=>send("clearSite",item.name))));
  }
  if(!items.length)$("sites").textContent="暂无站点数据";
}
window.receive=(event,value)=>{
  if(event==="theme"){
    const root=document.documentElement;
    root.classList.toggle("dark",value.dark);
    // Servo 缓存 SVG 的首次着色。切换主题后重新创建静态图标。
    for(const glyph of document.querySelectorAll("svg[data-glyph]"))glyph.replaceWith(icon(glyph.dataset.glyph));
    const orbit=$("orbit").cloneNode(true);
    orbit.setAttribute("viewBox","0 0 180 116");
    $("orbit").replaceWith(orbit);
    root.style.setProperty("--size",Math.max(12,Math.min(18,Number(value.size)||14))+"px");
    if(value.font)root.style.setProperty("--family",JSON.stringify(value.font));
  } else if(event==="state"){
    render(value);
    if($("zoom"))$("zoom").textContent=state.zoom+"%";
  } else if(event==="records"){
    const [kind,rows,error]=value;
    records[kind]=rows;errors[kind]=error;
    if(kind!=="downloads")renderHome();
    if(active===kind)renderRecords(kind);
  } else if(event==="panel")renderPanel(value);
  else if(event==="settings")renderSettings(value);
  else if(event==="link")renderLink(value);
  else if(event==="matches" && $("matches"))$("matches").textContent=value;
  else if(event==="focus"){address.focus();address.select();}
  else if(event==="escape"){address.value=state.home?"":current.url;address.blur();}
  else if(event==="resetTools" || event==="toolLoading"){
    $("source").textContent="正在读取当前页面 DOM…";
    $("console").textContent="等待网页控制台输出…";
    $("network").textContent="正在读取页面请求…";
    $("sites").textContent="正在读取站点数据…";
  } else if(event==="clearNetwork"){
    $("network").textContent="等待页面请求…";
  } else if(event==="source"){
    $("source").textContent=value||"当前页面没有可显示的 DOM。";
  } else if(event==="sites")renderSites(value);
  else if(event==="passwords")renderPasswords(value);
  else if(event==="passwordMatches")renderPasswordMatches(value);
  else if(event==="passwordPrompt")renderPasswordPrompt(value);
  else if(event==="log"){
    const log=$(value[0]==="network"?"network":"console");
    log.append(el("div","","["+value[0]+"] "+value[1]));
    if(log.children.length>1000)log.firstChild.remove();
    log.scrollTop=log.scrollHeight;
  }
};
for(const b of document.querySelectorAll("[data-icon]"))b.prepend(icon(b.dataset.icon));
for(const b of document.querySelectorAll("[data-act]"))b.onclick=()=>send(b.dataset.act);
for(const b of document.querySelectorAll("[data-panel]"))b.onclick=()=>open(active===b.dataset.panel?"":b.dataset.panel);
for(const b of document.querySelectorAll("[data-tool]"))b.onclick=()=>toolTab(b.dataset.tool);
toolTab("source");
shade.onmousedown=e=>{ if(e.target===shade)open(""); };
$("go").onclick=()=>navigate($("search").value);
for(const input of [address,$("search")])input.onkeydown=e=>{
  if(e.isComposing || e.keyCode===229)return;
  if(input===address && active==="suggest"){
    if(selectRecord(e,input))return;
  }
  if(e.key==="Enter")navigate(input.value);
};
address.onfocus=()=>{ if(active && active!=="suggest")open(""); address.select(); };
address.oninput=()=>{
  if(state.private)return;
  if(active==="suggest")suggestions();
  else if(address.value.trim())open("suggest");
};
window.addEventListener("resize",()=>{ if(bridge)layout(); });
new QWebChannel(qt.webChannelTransport,channel=>{
  bridge=channel.objects.browser;
  send("ready");
});
})();
