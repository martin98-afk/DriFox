// 此文件由制作工具加入，操作按插件授权，不将宿主对象暴露给网页。
(() => {
  const box = document.getElementById("frontInput");
  const drafts = new Map();
  let current = "", pending = false, running = false;
  // 某些 Servo 版本在跨过媒体查询断点后，要到第一次按下鼠标才重排。
  // 窗口尺寸稳定后触发一次样式计算，避免按下与释放时按钮移位。
  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      const probe = document.createElement("style");
      probe.textContent = ":root{}";
      document.head.appendChild(probe);
      try { void document.documentElement.offsetWidth; }
      finally { probe.remove(); }
    }, 75);
  });
  // 工具摘要附在所属提问下方，展开内容只按文本显示。自绘页面可以自行接管。
  const expanded = new Set();
  function showTools(state) {
    if (window.renderTools) return window.renderTools(state);
    const questions = window.drifoxRich.targets("user");
    const groups = new Map();
    for (const call of state.tools) {
      if (!groups.has(call.turn)) groups.set(call.turn, []);
      groups.get(call.turn).push(call);
    }
    for (const [turn, rows] of groups) {
      const parent = questions[turn];
      if (!parent || !parent.isConnected) continue;
      const key = state.id + "/" + turn;
      let card = parent.querySelector("[data-front-tools]");
      if (!card) {
        card = document.createElement("details");
        card.dataset.frontTools = String(turn);
        card.style.cssText = "text-align:left;margin-top:8px;padding-top:7px;border-top:1px solid currentColor;font-size:13px;line-height:1.55;white-space:normal";
        card.addEventListener("toggle", () => {
          if (!card.isConnected) return;
          if (card.open) expanded.add(key); else expanded.delete(key);
        });
        parent.appendChild(card);
      }
      const signature = JSON.stringify(rows);
      if (card._signature === signature) continue;
      card._signature = signature;
      card.textContent = "";
      const summary = document.createElement("summary");
      summary.style.cursor = "pointer";
      summary.textContent = "工具调用 · " + rows.length + "　" + rows.slice(-4).map(r =>
        (r.status==="denied"?"已拒绝 ":r.status==="error"?"失败 ":r.status==="returned"?"↳ ":"… ") + r.name).join("  →  ");
      card.appendChild(summary);
      card.className = "df-tools";
      rows.forEach((r,i)=>window.drifoxRich.renderTool(card,r,i));
      card.open = expanded.has(key);
    }
  }
  function warn(text) {
    let banner = document.getElementById("frontError");
    if (!banner) {
      banner = document.createElement("div");
      banner.id = "frontError";
      banner.style.cssText = "position:fixed;left:8px;top:8px;z-index:9999;background:#8b2426;color:white;padding:10px";
      document.body.appendChild(banner);
    }
    banner.textContent = text;
    banner.hidden = !text;
  }
  new QWebChannel(qt.webChannelTransport, channel => {
    const link = channel.objects.desktop;
    const action = (op, id = current, text = "") => link.action(op, id, text);
    function call(action,params={}) {
      return new Promise((resolve,reject) => {
        link.call(JSON.stringify({action,params}),raw => {
          try {
            const reply=JSON.parse(raw);
            if ("error" in reply) reject(new Error(reply.error));
            else resolve(reply.result);
          } catch (e) { reject(e); }
        });
      });
    }
    const panels=new Map();
    let nextSlot=0, syncTimer=null;
    async function place(entry) {
      if (entry.busy || panels.get(entry.element)!==entry) return;
      const {element,slot,panel}=entry;
      if (!element.isConnected) return unmount(element);
      const rect=element.getBoundingClientRect();
      let x=Math.max(0,Math.round(rect.left)), y=Math.max(0,Math.round(rect.top));
      let right=Math.min(innerWidth,Math.round(rect.right)),bottom=Math.min(innerHeight,Math.round(rect.bottom));
      for(let p=element.parentElement;p && p!==document.body;p=p.parentElement){
        const css=getComputedStyle(p),r=p.getBoundingClientRect();
        if(css.overflowX && css.overflowX!=="visible") {
          x=Math.max(x,Math.round(r.left)+p.clientLeft);
          right=Math.min(right,Math.round(r.left)+p.clientLeft+p.clientWidth);
        }
        if(css.overflowY && css.overflowY!=="visible") {
          y=Math.max(y,Math.round(r.top)+p.clientTop);
          bottom=Math.min(bottom,Math.round(r.top)+p.clientTop+p.clientHeight);
        }
      }
      const w=right-x,h=bottom-y;
      const bounds=[x,y,w,h];
      const key=bounds.join(",");
      const hidden=w<1 || h<1 || getComputedStyle(element).visibility==="hidden";
      if (entry.last===(hidden?"hidden":key)) return;
      entry.busy=true;
      try {
        if(hidden) {
          await call("panels.mount",{slot,hidden:true});
          entry.last="hidden";
        } else {
          await call("panels.mount",{slot,panel,bounds});
          entry.last=key;
        }
      } finally { entry.busy=false; }
    }
    function unmount(element) {
      const entry=panels.get(element);
      if(!entry) return Promise.resolve();
      panels.delete(element);
      if(!panels.size) { clearInterval(syncTimer); syncTimer=null; }
      return call("panels.mount",{slot:entry.slot});
    }
    async function mount(element,panel) {
      if (!element || !element.isConnected || !panel) throw new Error("请提供可见的面板容器和面板 ID");
      const initial=element.getBoundingClientRect();
      if (initial.bottom>innerHeight || initial.top<0 || initial.right>innerWidth || initial.left<0)
        element.scrollIntoView({block:"nearest",inline:"nearest"});
      const prev=panels.get(element);
      const entry={element,panel,slot:prev?.slot || String(++nextSlot)};
      panels.set(element,entry);
      try { await place(entry); }
      catch(e) {
        if (prev) panels.set(element,prev); else panels.delete(element);
        throw e;
      }
      if(!syncTimer && panels.size) syncTimer=setInterval(()=>{
        for (const e of panels.values()) place(e).catch(err=>{unmount(e.element).catch(()=>{}); warn(err.message)});
      },120);
    }
    window.drifox=Object.freeze({
      call,mount,unmount,
      respond:(request,decision,text="")=>call("approval.respond",{request,decision,text})
    });
    let started=false;
    link.sessionEvent.connect(raw=>window.dispatchEvent(new CustomEvent("drifox-event",{detail:JSON.parse(raw)})));
    link.decision.connect(raw=>{
      const request=JSON.parse(raw);
      Promise.resolve().then(()=>window.renderDecision(request)).catch(err=>{
        warn(String(err));
        if(request) call("approval.render",{enabled:false}).catch(e=>warn(String(e)));
      });
    });
    link.changed.connect(raw => {
      const state = JSON.parse(raw);
      if (state.error) {
        pending = false;
        warn(state.error);
        return;
      }
      if (!started) {
        started=true;
        if (typeof window.renderDecision==="function" && state.features.includes("session.approval")) {
          call("approval.render",{enabled:true}).catch(e=>warn(String(e)));
        }
        window.dispatchEvent(new CustomEvent("drifox-ready",{detail:window.drifox}));
      }
      if (window.drifoxManual===true) {
        current=state.id;
        document.documentElement.dataset.frontBusy=state.running?"1":"0";
        try {
          window.renderChat(state);
          document.documentElement.dataset.frontReady="1";
        } catch(e) { warn(String(e)); }
        return;
      }
      if (current !== state.id) {
        if (current) drafts.set(current, box.value);
        box.value = drafts.has(state.id) ? drafts.get(state.id) : state.draft;
        current = state.id;
      }
      if (state.sent) {
        if (box.value === state.sent) box.value = "";
        pending = false;
      }
      running = state.running;
      document.documentElement.dataset.frontBusy = running ? "1" : "0";
      warn("");
      delete document.documentElement.dataset.frontReady;
      try {
        const follow = state.sent || window.drifoxRich.follow();
        window.renderChat(state);
        if (window.renderMarkdown) window.renderMarkdown(state);
        else window.drifoxRich.decorate(state,text=>action('copy',current,text));
        showTools(state);
        if (follow) requestAnimationFrame(window.drifoxRich.bottom);
        document.documentElement.dataset.frontReady = "1";
      } catch (e) { warn(String(e)); }
    });
    function send() {
      if (!current || running || pending || !box.value.trim()) return;
      pending = true;
      action("send",current,box.value);
    }
    if (window.drifoxManual===true) { action("ready"); return; }
    box.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        send();
      }
    });
    document.addEventListener("click", event => {
      const node = event.target.closest("#frontSend,#frontNew,#frontStop,#frontExit,[data-session]");
      if (!node) return;
      if (node.id === "frontExit") action("exit");
      else if (node.id === "frontStop") action("stop");
      else if (node.id === "frontSend") send();
      else if (!pending) action("open", node.dataset.session || "");
    });
    action("ready");
  });
})();