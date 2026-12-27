(() => {
  const style = document.createElement('style');
  style.textContent = `
.df-md{min-width:0;max-width:100%;white-space:normal!important;text-align:left;overflow-wrap:anywhere;line-height:1.55;user-select:text}
.df-md :is(h1,h2,h3,h4,h5,h6){color:inherit;line-height:1.28;margin:1.1em 0 .45em;letter-spacing:0}
.df-md h1{font-size:1.52em}.df-md h2{font-size:1.3em}.df-md h3{font-size:1.13em}
.df-md p,.df-md ul,.df-md ol,.df-md dl{margin:.65em 0}
.df-md ul,.df-md ol{padding-left:1.6em}.df-md li{margin:.22em 0}
.df-md blockquote{margin:.7em 0;border-left:3px solid currentColor;padding:.1em 1em;background:rgba(127,147,160,.12)}
.df-md a{color:inherit;text-decoration:underline;cursor:pointer}
.df-md img{max-width:100%;display:block}
.df-md :not(pre)>code{background:rgba(122,148,160,.16);border-radius:4px;padding:.1em .33em}
.df-md table{border-collapse:collapse;min-width:50%;font-size:.96em}
.df-md td,.df-md th{border:1px solid rgba(140,153,167,.48);padding:.38em .78em;text-align:left}
.df-md th,.df-md tr:nth-child(even){background:rgba(136,155,167,.14)}
.df-md>:first-child{margin-top:0}.df-md>:last-child{margin-bottom:0}
.df-code,.df-wrap{max-width:100%;overflow:auto;margin:.7em 0}
.df-code,.df-tool{background:#12222e;color:#e3edf3;border-radius:9px;padding:0;overflow:hidden;text-align:left;font:13px/1.53 system-ui,sans-serif}
.df-code header,.df-tool header{display:flex;align-items:center;gap:8px;justify-content:space-between;background:#213746;padding:6px 12px;font:600 12px/1.55 system-ui,sans-serif;color:#c5e0ed}
.df-code pre,.df-tool pre{margin:0;padding:10px 12px;max-width:100%;overflow:auto;tab-size:4;white-space:pre;font:13px/1.58 ui-monospace,monospace;color:#e7f1f8;background:#12222e}
.df-tool{margin-top:8px;overflow:auto;max-height:300px;white-space:normal;user-select:text}
.df-tools{max-height:320px;overflow:auto;min-width:0;margin-top:8px;text-align:left}
.df-tools summary{cursor:pointer;padding:6px 0;font-weight:600;white-space:normal}
.df-tools button,.df-code button,.df-md button{min-width:0;height:auto;border:1px solid #6b889e;border-radius:5px;padding:4px 8px;color:inherit;cursor:pointer;font:12px system-ui;background:transparent}
.df-tool .df-plus{background:#123d38;color:#a6f5c5}.df-tool .df-minus{background:#512a39;color:#ffbec7}
.df-tool .df-range{background:#253e55;color:#a4d5ff}.df-tool .df-row{display:block;white-space:pre-wrap;overflow-wrap:anywhere;padding:2px 8px;min-height:1em;font:13px/1.5 ui-monospace,monospace}
.df-tool pre.df-wraptext{white-space:pre-wrap;overflow-wrap:anywhere}
.df-tool summary{font-size:12px;padding:6px 10px;color:#c2d6e4}.df-tool .df-label{color:#92dace;overflow-wrap:anywhere}
.df-tool .df-alert{color:#ffb6b6}
`;
  document.head.appendChild(style);

  const node=(parent,tag,text,cls="")=>{
    const e=document.createElement(tag); e.className=cls;
    if(text!=null)e.textContent=String(text); parent.appendChild(e); return e;
  };
  function renderTool(parent,r,index){
    const card=node(parent,"section",null,"df-tool");
    card.dataset.kind=r.kind||"generic";
    const head=node(card,"header");
    const status={pending:"等待结果",returned:"已返回",error:"失败",denied:"已拒绝"}[r.status];
    node(head,"span",(index+1)+"　"+r.name+"　"+(r.path||r.pattern||""),"df-label");
    node(head,"span",status,["error","denied"].includes(r.status)?"df-alert":"");
    const delta=r.patch||r.proposal;
    if(delta){
      const lines=delta.split("\n");
      const plus=lines.filter(x=>x.startsWith("+")&&!x.startsWith("+++")).length;
      const minus=lines.filter(x=>x.startsWith("-")&&!x.startsWith("---")).length;
      const bar=node(card,"header");
      node(bar,"span",(r.status==="denied"?"已拒绝的请求":r.patch?"工具差异":"请求差异")+"　+"+plus+"　−"+minus);
      const toggle=node(bar,"button","仅看改动");
      const diff=node(card,"div",null,"df-diff");
      for(const row of lines){
        const type=row.startsWith("@@")?"range":row.startsWith("+")?"plus":row.startsWith("-")?"minus":"context";
        node(diff,"span",row,"df-row df-"+type);
      }
      let filtered=false;
      toggle.onclick=()=>{filtered=!filtered;toggle.textContent=filtered?"显示上下文":"仅看改动";
        for(const e of diff.querySelectorAll(".df-context,.df-range"))e.style.display=filtered?"none":"";};
    }else if(r.kind==="command"){
      node(card,"pre","$ "+r.command,"df-wraptext");
    }else if(r.kind==="tasks"){
      for(const task of r.items)node(card,"div",(task.status==="completed"?"☑ ":"☐ ")+task.title,"df-row");
    }else if(r.source!=null)node(card,"pre",r.source);
    if(r.output && (r.kind==="file"||r.kind==="search")){
      const list=node(card,"div"),lines=r.output.split("\n");
      lines.forEach((s,i)=>node(list,"div",r.kind==="file"?String((+r.start||1)+i).padStart(3)+"  "+s:s,"df-row"));
    }else if(r.output||r.result)node(card,"pre",r.output||r.result,"df-wraptext");
    if(r.arguments){
      const args=node(card,"details");node(args,"summary","查看参数");node(args,"pre",r.arguments,"df-wraptext");
    }
  }

  function math(root){
    if(!window.katex)return;
    const nodes=[];
    function visit(n){
      if(n.nodeType===3){if(n.nodeValue.includes("$"))nodes.push(n);return}
      if(!["CODE","PRE","BUTTON"].includes(n.tagName))for(const child of n.childNodes)visit(child);
    }
    visit(root);
    for(const n of nodes){
      const value=n.nodeValue,re=/\$\$([^$]+)\$\$|\$([^$\n]+)\$/g;
      let m,last=0;
      const frag=document.createDocumentFragment();
      while((m=re.exec(value))){
        frag.appendChild(document.createTextNode(value.slice(last,m.index)));
        const span=node(frag,"span","");
        try{window.katex.render(m[1]||m[2],span,{displayMode:!!m[1],trust:false,throwOnError:false,maxSize:15,maxExpand:500})}
        catch(e){span.textContent=m[0]}
        last=re.lastIndex;
      }
      if(last){frag.appendChild(document.createTextNode(value.slice(last)));n.parentNode.replaceChild(frag,n)}
    }
  }
  function targets(role){
    const sel='[data-role="'+role+'"]';
    return Array.from(document.querySelectorAll(sel)).filter(e=>!e.querySelector(sel));
  }
  function scrollArea(){
    const nodes=document.querySelectorAll("[data-role]");
    for(let n=nodes[nodes.length-1]?.parentElement;n;n=n.parentElement){
      if(["auto","scroll"].includes(getComputedStyle(n).overflowY))return n;
    }
  }
  function follow(){
    const area=scrollArea();
    return !area || area.scrollHeight-area.scrollTop-area.clientHeight<48;
  }
  function bottom(){
    const area=scrollArea();
    if(area)area.scrollTop=area.scrollHeight;
  }
  function decorate(state,copy){
    const nodes=targets("assistant");
    const replies=state.messages.filter(m=>m.role==="assistant");
    nodes.forEach((e,i)=>{
      const item=replies[i];if(!item||!item.html)return;
      if(e._md===item.html&&e.querySelector(".df-md"))return;
      e._md=item.html;
      e.textContent="";
      const root=node(e,"div",null,"df-md");
      // 只使用宿主通过标签白名单重建的内容。
      root.innerHTML=item.html;
      for(const table of root.querySelectorAll("table")){
        const wrap=document.createElement("div");wrap.className="df-wrap";
        table.parentNode.insertBefore(wrap,table);wrap.appendChild(table);
      }
      for(const li of root.querySelectorAll("li")){
        const first=li.firstChild;
        if(first?.nodeType===3&&/^\[[ xX]\] /.test(first.nodeValue)){
          first.nodeValue=(first.nodeValue[1]===" "?"☐ ":"☑ ")+first.nodeValue.slice(4);
          li.style.listStyle="none";
        }
      }
      for(const a of root.querySelectorAll("[data-foot]")){
        a.onclick=()=>Array.from(root.querySelectorAll("[data-note]")).find(n=>n.dataset.note===a.dataset.foot)?.scrollIntoView({block:"nearest"});
      }
      for(const b of root.querySelectorAll("[data-copy-code]"))b.onclick=()=>{
        copy(b.closest("section").querySelector("code").textContent);
        b.textContent="已复制";setTimeout(()=>b.textContent="复制代码",1400);
      };
      for(const b of root.querySelectorAll("[data-load-image]"))b.onclick=()=>{
        const img=document.createElement("img");img.referrerPolicy="no-referrer";img.alt=b.textContent;
        img.src=b.dataset.loadImage;b.parentNode.replaceChild(img,b);
      };
      math(root);
    });
  }
  window.drifoxRich={renderTool,decorate,targets,follow,bottom};
})();