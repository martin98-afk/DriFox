function browserInteraction(op, args) {
  const success = result => ({ok:true, result});
  const error = message => ({ok:false, error:message});
  function visible(node) {
    const box=node.getBoundingClientRect();
    return box.width>0 && box.height>0 && getComputedStyle(node).visibility!=="hidden";
  }
  function selector(node) {
    const parts=[];
    for(let n=node; n && n!==document.documentElement; n=n.parentElement) {
      if(n.id && window.CSS && CSS.escape && document.querySelectorAll("#"+CSS.escape(n.id)).length===1){
        parts.unshift("#"+CSS.escape(n.id));
        break;
      }
      let i=1;
      for(let prev=n.previousElementSibling; prev; prev=prev.previousElementSibling)i++;
      parts.unshift(n.localName+":nth-child("+i+")");
    }
    return parts.join(" > ");
  }
  try {
    if(op==="snapshot"){
      const elements=[];
      const nodes=document.querySelectorAll("a[href],button,input,textarea,select,summary,[role],[tabindex],[contenteditable]");
      for(const n of nodes){
        if(!visible(n))continue;
        const r=n.getBoundingClientRect();
        const name=n.getAttribute("aria-label") || n.labels?.[0]?.innerText || n.placeholder || n.title || n.innerText || "";
        elements.push({selector:selector(n),role:n.getAttribute("role")||n.localName,
          name:name.trim().slice(0,160),disabled:!!n.disabled,
          center:[Math.round(r.x+r.width/2),Math.round(r.y+r.height/2)]});
        if(elements.length>=150)break;
      }
      return success({title:document.title,url:location.href,viewport:[innerWidth,innerHeight],
        text:(document.body?.innerText||"").slice(0,12000),elements});
    }
    if(op==="scroll"){
      const amount=Math.max(1,Math.min(100000,Number(args.amount)||600));
      if(args.direction==="top")window.scrollTo(0,0);
      else if(args.direction==="bottom")window.scrollTo(0,document.documentElement.scrollHeight);
      else window.scrollBy(0,args.direction==="up"?-amount:amount);
      return success(args.direction||"down");
    }
    const n=document.querySelectorAll(args.selector)[args.index??0];
    if(op==="wait"){
      return n && visible(n)?success("visible"):{ok:false,pending:true,error:"等待可见元素超时"};
    }
    if(!n)return error("没有匹配的元素，请重新获取快照");
    if(!visible(n)||n.disabled)return error("元素不可见或已禁用");
    n.scrollIntoView({block:"center",inline:"nearest"});
    if(op==="click"){n.click();return success("clicked");}
    if(op==="hover"){
      const r=n.getBoundingClientRect();
      return success([r.x+r.width/2,r.y+r.height/2]);
    }
    if(op==="select"){
      if(n.localName!=="select" || !Array.from(n.options).some(o=>o.value===args.value && !o.disabled))
        return error("选项不可用");
      n.value=args.value;
    } else if(op==="type"){
      if(n.readOnly || n.type==="file")return error("无法写入此字段");
      n.focus();
      if(n.isContentEditable)n.textContent=args.text;
      else {
        const proto=n.localName==="textarea"?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto,"value").set.call(n,args.text);
      }
    } else return error("未知网页动作");
    n.dispatchEvent(new Event("input",{bubbles:true}));
    n.dispatchEvent(new Event("change",{bubbles:true}));
    return success("updated");
  } catch(e) {return error(String(e));}
}