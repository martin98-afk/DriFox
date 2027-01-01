// DriFox's two WebViews share one Python controller. Keep PI's renderer and drafts local.
document.documentElement.dataset.theme = window.driTheme.base;
window.driCopy = text => window.pluginBridge.invoke("drifox.copy", {text});
if (!window.FontFace) window.FontFace = class { load() { return Promise.resolve(this); } };
try { localStorage.getItem("test"); } catch {
  const values = new Map();
  Object.defineProperty(window, "localStorage", { value: {
    getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key), clear: () => values.clear(),
    key: i => [...values.keys()][i] ?? null, get length() { return values.size; }
  }});
}
window.connectDriFox = function ({app, shadow, icon, openRowMenu, sidebarSections, drawer, chatSearch, newChat, markdown, mentionMarkup, readable, transcriptNavigation, select, refresh, render, invoke, contextAction, notice, getState, getSelection, ready}) {
  const side = window.driSide;
  // mount 在所有样式表落地前隐藏容器。桥就绪或 loadFinished 都不代表可见内容已绘制。
  const container = app.parentElement;
  const visible = () => {
    if (container.style.visibility === "hidden" || !container.getClientRects().length) return;
    observer.disconnect();
    requestAnimationFrame(() => requestAnimationFrame(() => {
      window.pluginBridge.invoke("drifox.presentation").catch(() => {});
    }));
  };
  const observer = new MutationObserver(visible);
  observer.observe(container, { attributes: true, attributeFilter: ["style"] });
  visible();
  if (!side) installBotSelects(app, shadow, icon);
  const byId = id => shadow.getElementById(id);
  const css = document.createElement("style");
  css.textContent = [
    ".pi-bot-app[data-dri]{grid-template-columns:minmax(0,1fr)!important;--pi-sidebar-width:0px!important}",
    "#chat{overflow-anchor:none;scroll-behavior:auto!important}#transcript [data-bt-enter]{animation:none!important;opacity:1!important;transform:none!important}",
    "#sidebar-hide,.pi-bot-splitter{display:none!important}",
    ".pi-bot-app[data-dri] .notice{left:12px;max-width:calc(100% - 24px)}",
    side ? ".conversation{display:none!important}.pi-bot-app[data-dri]>.sidebar{grid-column:1!important;min-width:0!important;width:100%!important;border-right:0;transform:none!important}.bt-account-menu{max-width:calc(100vw - 12px)}" :
      ".sidebar{display:none!important}.pi-bot-app[data-dri]>.conversation{grid-column:1!important;min-width:0!important;width:100%!important}",
    "#dri-tools{width:auto;padding:0 10px;font-size:13px}",
    ".dri-dialog{border:none;border-radius:20px;padding:24px;min-width:280px;max-width:min(420px,90vw);background:var(--bt-main);color:var(--bt-ink);box-shadow:0 8px 48px #0002}",
    ".dri-dialog label{display:flex;gap:8px;align-items:center;margin:14px 0}.dri-dialog p{color:var(--bt-ink-2);font-size:13px}",
    ".dri-dialog footer{display:flex;gap:8px;justify-content:flex-end;margin-top:24px}"
  ].join("\n");
  const layout = document.createElement("link");
  layout.rel = "stylesheet";
  layout.href = new URL("layout.css",document.baseURI).href;
  shadow.append(css,layout);
  if (!side) {
    const activity = document.createElement("link");
    activity.rel = "stylesheet";
    activity.href = new URL("activity.css",document.baseURI).href;
    shadow.append(activity);
  }
  app.dataset.dri = side ? "list" : "chat";
  const on = (name, handler) => window.pluginBridge.on(name, handler);
  on("visible", value => window.driVisible = value);
  on("theme", value => {
    window.driTheme = value;
    if (document.documentElement.dataset.theme !== value.base) document.documentElement.dataset.theme = value.base;
    // 同为浅色或深色时不会触发 data-theme 的观察器。
    window.driRecolor?.();
  });
  on("error", notice);
  on("saved", message => notice(message, message.startsWith("已保存") ? 3400 : 8000));
  let revealFrame;
  function revealSelected() {
    // Switching between avatar and text rows changes the height of every preceding row.
    cancelAnimationFrame(revealFrame);
    revealFrame = requestAnimationFrame(() => {
      byId("list").querySelector('[aria-current="page"]')?.scrollIntoView({block:"nearest",behavior:"instant"});
    });
  }
  function sizeList() {
    const rail = !!window.driCompact || window.innerWidth < 124;
    if (app.hasAttribute("data-rail") !== rail) revealSelected();
    app.toggleAttribute("data-rail", rail);
    app.toggleAttribute("data-narrow", window.innerWidth < 205);
  }
  if (side) {
    sizeList();
    window.addEventListener("resize", sizeList);
  }
  function updateToggle() {
    if (side) return;
    const toggle = byId("sidebar-show");
    toggle.hidden = !window.driCompact;
    toggle.onclick = () => forward({button:"toggle-sidebar"});
  }
  updateToggle();
  on("compact", value => {
    window.driCompact = value;
    updateToggle();
    if (side && value) clearFilter();
    window.dispatchEvent(new Event("resize"));
  });
  const forward = payload => invoke("drifox.action", payload).catch(e => notice(e.message));
  const filter = byId("search"), searchBox = byId("search-wrap");
  function clearFilter() {
    searchBox.hidden = true;
    byId("dri-no-match")?.remove();
    if (filter.value) { filter.value = ""; render(); }
  }
  function dismissPanels() {
    for (const dialog of app.querySelectorAll("dialog[open]")) dialog.close();
    newChat.close();
    drawer.set(false);
    chatSearch.closeFind();
  }
  function focusChat() {
    requestAnimationFrame(() => byId("content").focus({preventScroll:true}));
  }
  let selected, pendingSelection, revision = 0;
  const tools = document.createElement("button");
  tools.type = "button";
  tools.id = "dri-tools";
  tools.textContent = "工具";
  tools.className = "bt-round";
  const skip = document.createElement("button");
  skip.type = "button";
  skip.id = "dri-skip-approval";
  skip.textContent = "免授权";
  skip.setAttribute("role", "switch");
  skip.setAttribute("aria-label", "Bot 免授权");
  skip.onclick = () => invoke("drifox.skipApproval", {}).catch(error => notice(error.message));
  if (!side) app.querySelector(".pi-header-actions")?.prepend(skip, tools);
  window.driSelected = s => {
    if (!s) return;
    const enabled = !!getState().skipApproval;
    if (skip.getAttribute("aria-checked") !== String(enabled)) {
      skip.setAttribute("aria-checked", String(enabled));
      skip.title = enabled ? "已开启免授权，点击恢复逐次确认" : "开启免授权，适用于本机所有 Bot 私聊和群聊的手动任务";
    }
    const review = s.activityId ? !!getState().reviewActivities?.includes(s.activityId) :
      !!getState().waiting?.includes(s.id);
    if (!side && app.hasAttribute("data-review") !== review) app.toggleAttribute("data-review",review);
    if (selected === s.id) return;
    selected = s.id;
    if (side) revealSelected();
    if (ready()) invoke("drifox.select", s).catch(e => notice(e.message));
  };
  on("sync", async s => {
    window.driVisible = true;
    const seq = ++revision;
    const loading = refresh();
    pendingSelection = !side && s.id !== getSelection()?.id ? loading : null;
    try {
      await loading;
    } finally {
      if (seq === revision) pendingSelection = null;
    }
    if (seq !== revision || !ready() || s.id === getSelection()?.id) return;
    selected = s.id;
    if (!side) dismissPanels();
    else if (filter.value) clearFilter();
    select(s.kind, s.id);
    if (!side) focusChat();
    else revealSelected();
  });
  on("aside", card => {
    if (side || !ready() || card.targetId !== getSelection()?.id) return;
    const current = getState().asides.find(c => c.id === card.id);
    if (!current || current.status !== "answering") return;
    current.answer = card.answer;
    const wrap = [...byId("transcript").querySelectorAll("[data-btw-id]")].find(node => node.dataset.btwId === card.id);
    if (!wrap) return render();
    let body = wrap.querySelector(".pi-btw-answer");
    if (!body) {
      body = document.createElement("div");
      body.className = "pi-btw-answer";
      wrap.insertBefore(body,wrap.querySelector(".pi-view-status"));
    }
    window.driMarkdown(body,markdown(card.answer));
    transcriptNavigation.settle();
  });
  on("progress", ({id, rows}) => {
    if (side || !ready() || id !== getSelection()?.id) return;
    const state = getState();
    const log = state.bots.find(b => b.id === id)?.chat || state.rooms.find(r => r.id === id)?.log;
    if (!log) return;
    // Text deltas do not touch the toolbar, hidden sidebar, drafts or past messages.
    // Structural updates still go through the original renderer and keyed row cache.
    let structural = false;
    const patches = [];
    for (let row of rows) {
      const current = log.findLast(m => m.id === row.id);
      if (row.baseCursor) {
        if (current?.streamCursor === row.streamCursor) continue;
        if (!current?.progress || current.streamCursor !== row.baseCursor) {
          // 切换会话或重载时可能漏过一帧。重新取快照，不能拼接缺段的文本。
          refresh().catch(error => notice(error.message));
          return;
        }
        row = {...current, streamCursor:row.streamCursor, text:current.text + row.appendText,
          thinking:(current.thinking || "") + row.appendThinking};
      }
      if (!current) {
        log.push(row);
        structural = true;
        continue;
      }
      if (Boolean(current.progress) !== Boolean(row.progress) ||
          current.toolStop !== row.toolStop ||
          current.updates?.length !== row.updates?.length ||
          JSON.stringify(current.assignments) !== JSON.stringify(row.assignments) ||
          Boolean(current.thinking) !== Boolean(row.thinking) ||
          JSON.stringify(current.toolEvents) !== JSON.stringify(row.toolEvents)) structural = true;
      if (row.progress && (current.text !== row.text || current.thinking !== row.thinking)) patches.push(row);
      Object.assign(current, row);
    }
    if (structural) return render();
    if (!patches.length) return;
    for (const row of patches) {
      if (getSelection()?.activityId && row.activityId !== getSelection().activityId) continue;
      if (!getSelection()?.activityId && (row.temporary || row.delegated)) continue;
      const wrap = byId("transcript").querySelector('[data-line-id="' + row.id.replace(/[^a-zA-Z0-9_-]/g, "") + '"]');
      if (!wrap && byId("dri-later")) continue; // 正在翻阅早期消息，当前页没有此回复。
      const bubble = wrap?.querySelector(".bt-bubble");
      const body = bubble?.firstElementChild;
      if (!body) return render();
      const text = readable(row.text);
      if (text && bubble.parentElement.hidden) bubble.parentElement.hidden = false;
      if (bubble._driText !== text) {
        const open = href => invoke("team.file.open", {kind:getSelection().kind, id, lineId:row.id, href}).catch(e => notice(e.message));
        window.driMarkdown(body, markdown(text, mentionMarkup, open));
        bubble._driText = text;
      }
      const thinking = wrap.querySelector(".pi-reasoning-lines");
      if (thinking && thinking.textContent !== row.thinking) thinking.textContent = row.thinking || "";
    }
    transcriptNavigation.settle();
  });
  if (side) {
    const list = byId("list");
    let hint;
    list.addEventListener("mouseover", event => {
      if (!window.driCompact) return;
      const row = event.target.closest("[data-id]");
      if (!row || row.contains(event.relatedTarget)) return;
      clearTimeout(hint);
      hint = setTimeout(() => {
        if (row.isConnected) invoke("drifox.hint", {title:row.title});
      },300);
    });
    list.addEventListener("mouseout", event => {
      if (!window.driCompact || event.target.closest("[data-id]")?.contains(event.relatedTarget)) return;
      clearTimeout(hint);
      invoke("drifox.hint", {title:""});
    });
    function navigate({delta, index}) {
      const rows = [...list.querySelectorAll("[data-id]")].filter(n => n.offsetHeight);
      if (!rows.length) return;
      const current = rows.findIndex(n => n.hasAttribute("aria-current"));
      const target = rows[index ?? ((Math.max(0,current) + delta + rows.length) % rows.length)];
      if (target) {
        target.scrollIntoView({block:"nearest",behavior:"instant"});
        target.click();
      }
    }
    on("navigate", navigate);
    const header = app.querySelector(".bt-side-top"), account = byId("account");
    const title = document.createElement("span");
    title.textContent = "智能体";
    account.title = "Bot 菜单";
    account.setAttribute("aria-label", account.title);
    byId("brand").replaceChildren(account, title);
    const settings = document.createElement("button");
    settings.id = "dri-settings";
    settings.type = "button";
    settings.title = "Bot 设置";
    settings.setAttribute("aria-label",settings.title);
    settings.append(icon("GearIcon"));
    settings.onclick = () => forward({button:"bot-settings-item"});
    header.insertBefore(settings,byId("new"));
    byId("new").title = "创建智能体、群聊或部门";
    const history = document.createElement("button");
    history.type = "button";
    history.id = "dri-history";
    history.textContent = "搜消息";
    history.onclick = () => forward({button:"history-search", query:filter.value});
    searchBox.append(history);
    filter.placeholder = "筛选智能体和群聊";
    filter.addEventListener("input", () => {
      byId("dri-no-match")?.remove();
      if (!byId("list").querySelector("[data-id]")) {
        const hint = document.createElement("div");
        hint.id = "dri-no-match";
        hint.textContent = "按回车搜索聊天记录";
        byId("list").append(hint);
      }
    });
    filter.onkeydown = event => {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") clearFilter();
      if (event.key === "Enter") {
        event.preventDefault();
        const first = byId("list").querySelector("[data-id]");
        if (first && !event.shiftKey) { first.click(); clearFilter(); }
        else history.click();
      }
    };
    byId("search-toggle").title = "筛选列表，或用 Ctrl / ⌘ K 搜索消息";
    byId("search-toggle").onclick = () => {
      if (searchBox.hidden) { searchBox.hidden = false; filter.focus(); }
      else clearFilter();
    };
    window.addEventListener("keydown", event => {
      if (event.isComposing || event.defaultPrevented) return;
      const key = event.key.toLowerCase();
      if (event.ctrlKey || event.metaKey) {
        if (/^[1-9]$/.test(key)) {event.preventDefault(); navigate({index:Number(key)-1}); return;}
        const button = ({k:"history-search",n:"new",b:"toggle-sidebar",",":"bot-settings-item",f:"find",i:"resume"})[key];
        if (button) { event.preventDefault(); forward({button,query:filter.value}); }
      } else if (["arrowdown","arrowup"].includes(key)) {
        if (event.altKey) {event.preventDefault(); navigate({delta:key==="arrowup"?-1:1}); return;}
        const rows = [...byId("list").querySelectorAll("[data-id]")].filter(n => n.offsetHeight);
        const index = rows.indexOf(shadow.activeElement);
        if (!rows.length) return;
        event.preventDefault();
        rows[(index + (key==="arrowdown"?1:-1) + rows.length) % rows.length].focus();
      }
    },true);
    app.addEventListener("click", event => {
      const button = event.target.closest("button")?.id;
      if (!button || (!button.endsWith("-item") && !["new","add-bot","add-room","native"].includes(button))) return;
      event.stopImmediatePropagation();
      event.preventDefault();
      byId("settings-menu").hidden = true;
      byId("new-menu").hidden = true;
      invoke("drifox.action", {button}).catch(e => notice(e.message));
    }, true);
    return;
  }
  on("action", async p => {
    if (!ready()) return;
    try {
      // 切换会话要先刷新数据，再关闭旧面板。紧跟着的新建操作必须排在这一步之后。
      if (pendingSelection) {
        const seq = revision;
        await pendingSelection;
        if (!ready() || seq !== revision) return;
      }
      dismissPanels();
      if (p.button==="main") {
        select("bot", getState().primaryId, null, "");
        byId("dri-activity-toggle")?.getAttribute("aria-expanded") === "true" && byId("dri-activity-toggle").click();
        focusChat();
      } else if (p.button==="resume") {
        transcriptNavigation.latest();
        focusChat();
      } else if (p.button==="history-search") chatSearch.open(p.query || "");
      else if (p.button==="find") chatSearch.find();
      else if (p.button==="department") sidebarSections.editName(p.departmentId,p.target);
      else if (p.button==="row-menu") openRowMenu(p.kind,p.id,byId("title"),12,45,true);
      else if (p.button) byId(p.button)?.click();
      else {
        if (p.type === "edit" && getSelection()?.id !== p.id) select(p.kind,p.id);
        await contextAction(p);
      }
    } catch (e) { notice(e.message); }
  });
  const aside = document.createElement("button");
  aside.type = "button";
  aside.id = "dri-aside";
  aside.setAttribute("role", "menuitem");
  const asideLabel = document.createElement("span");
  aside.append(icon("ReplyIcon"), asideLabel);
  aside.title = "临时侧问，不写入主对话上下文";
  aside.setAttribute("aria-label",aside.title);
  function asideMode() {
    const active = /^\/(?:btw|side)(?:\s|$)/i.test(byId("content").value);
    asideLabel.textContent = active ? "退出侧问" : "侧问";
    const clock = byId("schedule");
    if (clock) {
      const scheduleDraft = !active && byId("content").value.trim() && byId("attachments-draft").hidden;
      clock.title = scheduleDraft ? "把这段草稿设为定时任务" : "查看和新建定时任务";
      clock.setAttribute("aria-label", clock.title);
    }
    aside.setAttribute("aria-pressed", String(active));
  }
  aside.onclick = () => {
    const input = byId("content");
    input.value = /^\/(?:btw|side)(?:\s|$)/i.test(input.value) ?
      input.value.replace(/^\/(?:btw|side)\s*/i, "") : "/btw " + input.value;
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.focus();
    input.setSelectionRange(input.value.length,input.value.length);
  };
  byId("plus-menu").append(aside);
  installComposerSelection(byId("content"));
  installBotTasks({app, byId, icon, invoke, getSelection, chatSearch, notice});
  window.driFillMaterial = (roomId, template) => {
    if (getSelection()?.id !== roomId) select("room", roomId);
    if (getSelection()?.id !== roomId) return;
    const input = byId("content");
    if (!input.value.trim() && byId("attachments-draft").hidden) {
      input.value = template.trim() + "\n";
      input.dispatchEvent(new Event("input", {bubbles:true}));
    } else if (input.value.trim() !== template.trim()) {
      notice("已保留当前草稿，请先处理草稿后再补充材料。");
    }
    focusChat();
  };
  window.driAsideMode = asideMode;
  asideMode();
  tools.onclick = async () => {
    return window.driTools(getSelection().id);
  };
  window.driTools = async targetId => {
    try {
      const bot = getState().bots.find(b => b.id === targetId);
      if (!bot) {
        const room = getState().rooms.find(r => r.id === targetId);
        const dlg = document.createElement("dialog");
        dlg.className = "dri-dialog";
        dlg.innerHTML = "<header><strong>群聊工具</strong><p>选择成员管理工具。更改也适用于该成员的私聊和其他群聊。</p></header><div class='dri-options'></div><footer><button class='bt-soft'>关闭</button></footer>";
        for (const member of getState().bots.filter(b=>room?.members.includes(b.id))) {
          const btn = document.createElement("button");
          btn.className = "bt-soft";
          btn.textContent = member.name;
          btn.onclick = () => {dlg.close(); configure(member, room.id);};
          dlg.querySelector(".dri-options").append(btn);
        }
        dlg.querySelector("footer button").onclick = () => dlg.close();
        app.append(dlg); dlg.onclose = () => dlg.remove(); dlg.showModal();
        return;
      }
      await configure(bot);
    } catch(e) {notice(e.message);}
  };
  async function configure(bot, roomId) {
    try {
      const id = bot.id;
      const {tools:names, hostTools, workspace, explicitFolder, modelName} = await invoke("drifox.tools", {id, roomId});
      const dlg = document.createElement("dialog");
      dlg.className = "dri-dialog";
      dlg.innerHTML = "<header><strong></strong><p></p><p></p></header><div class='dri-options'></div>";
      dlg.querySelector("strong").textContent = bot.name + " · 工具";
      dlg.querySelector("p").textContent = modelName ? "当前模型　" + modelName : "请先在智能体设置中选择可用的聊天模型";
      const directory = dlg.querySelector("p:last-child");
      directory.textContent = "起始目录　" + workspace;
      directory.title = workspace;
      directory.className = "dri-directory";
      const scope = document.createElement("p");
      scope.textContent = "这里只选择该成员能使用的工具。所有成员共用面板右上角的「免授权」开关。";
      dlg.querySelector("header").append(scope);
      const options = dlg.querySelector(".dri-options");
      function category(title) {
        const heading = document.createElement("h3");
        heading.textContent = title;
        options.append(heading);
      }
      function option(title, enabled, name="", description="") {
        const label = document.createElement("label"), box = document.createElement("input");
        box.type = "checkbox"; box.checked = !!enabled;
        label.append(box, title);
        label.title = description || title;
        if (name) {
          const code = document.createElement("small");
          code.textContent = name;
          label.append(code);
          box.name = name;
        }
        options.append(label);
        return box;
      }
      const local = [];
      for (const group of new Set(hostTools.map(t => t.group))) {
        category(group);
        for (const t of hostTools.filter(t => t.group === group)) local.push(option(t.label,t.enabled,t.name,t.description));
      }
      if (!local.length) category("没有可用的宿主工具，请检查系统插件与工具权限");
      category("Bot 交互");
      const questions = option("向我提问和收集表单", bot.questions);
      const files = option(explicitFolder ? "额外启用仅限指定目录的文件工具" : "目录内文件工具（请先设置工作文件夹）", bot.files);
      files.disabled = !explicitFolder;
      category(names.length ? "MCP" : "MCP · 暂无已连接的工具");
      const boxes = names.map(name => option(name, bot.mcp?.includes(name)));
      const all = [...local, questions, files, ...boxes];
      const saved = all.map(box => box.checked);
      const shortcuts = document.createElement("div");
      shortcuts.className = "dri-presets";
      const counter = document.createElement("span");
      const count = () => {
        counter.textContent = "已选 " + all.filter(box => box.checked && !box.disabled).length + " 项";
      };
      shortcuts.append(counter);
      const read = new Set(["read","list","glob","grep","scan_repo"]);
      for (const [label, match] of [
        ["仅文件读取", box => read.has(box.name)], ["全不选", () => false], ["还原", (_, i) => saved[i]]
      ]) {
        const preset = document.createElement("button");
        preset.className = "dri-action";
        preset.textContent = label;
        preset.onclick = () => { all.forEach((box,i) => { box.checked = match(box,i); }); count(); };
        shortcuts.append(preset);
      }
      options.before(shortcuts);
      options.onchange = count;
      count();
      const footer = document.createElement("footer");
      footer.innerHTML = '<button class="bt-soft">取消</button><button class="bt-soft">保存</button>';
      footer.dataset.hint = "仅此成员 · 下一轮生效";
      footer.firstChild.onclick = () => dlg.close();
      footer.lastChild.onclick = async () => {
        try {
          await invoke("drifox.tools", {id, roomId, save:true, hostTools:local.filter(b=>b.checked).map(b=>b.name), files:files.checked, questions:questions.checked, mcp:names.filter((_, i) => boxes[i].checked)});
          dlg.close();
        } catch(e) { notice(e.message); }
      };
      dlg.append(footer); app.append(dlg); dlg.onclose = () => dlg.remove(); dlg.showModal();
      options.scrollTop = 0;
    } catch(e) { notice(e.message); }
  };
};

// Keep the actual select for form values and change handlers. Servo's native
// popup uses window coordinates, which are wrong in a split, scrolled WebView.
function installBotSelects(app, shadow, icon) {
  let current;
  function close(focus = false) {
    if (!current) return;
    const {select, menu, observer} = current;
    current = null;
    observer.disconnect();
    menu.remove();
    select.setAttribute("aria-expanded", "false");
    select.removeAttribute("aria-controls");
    select.removeAttribute("aria-activedescendant");
    if (focus && select.isConnected) select.focus({preventScroll:true});
  }
  function show(select) {
    if (current?.select === select) return;
    close();
    const host = select.closest("dialog[open]") || app;
    const menu = document.createElement("div");
    menu.id = "dri-select-menu";
    menu.setAttribute("role","listbox");
    menu.setAttribute("aria-label", select.getAttribute("aria-label") || "选择");
    const items = [];
    function choose(index) {
      close(true);
      if (select.selectedIndex === index) return;
      select.selectedIndex = index;
      select.dispatchEvent(new Event("input", {bubbles:true}));
      select.dispatchEvent(new Event("change", {bubbles:true}));
    }
    for (const [index, option] of Array.from(select.options).entries()) {
      if (option.hidden) continue;
      const item = document.createElement("button");
      item.id = "dri-option-" + index;
      item.type = "button";
      item.setAttribute("role","option");
      item.setAttribute("aria-selected", String(option.selected));
      item.textContent = option.label || option.textContent;
      item.title = option.title || item.textContent;
      if (option.selected) item.append(icon("CheckIcon"));
      item.disabled = option.disabled || option.parentElement.disabled;
      item.tabIndex = -1;
      item.onmousedown = e => e.preventDefault();
      item.onclick = () => choose(index);
      menu.append(item);
      if (!item.disabled) items.push(item);
    }
    if (!items.length) return;
    select.focus({preventScroll:true});
    host.append(menu);
    // Opening the settings dialog and changing pages both animate its bounds.
    // Re-measure while those transitions settle, including scaled WebViews.
    function position() {
      const box = select.getBoundingClientRect(), bounds = host.getBoundingClientRect();
      const left = Math.max(0, bounds.left) + 8, right = Math.min(innerWidth, bounds.right) - 8;
      const above = box.top - Math.max(0, bounds.top) - 12;
      const below = Math.min(innerHeight, bounds.bottom) - box.bottom - 12;
      menu.style.minWidth = Math.min(Math.max(166,box.width), right-left) + "px";
      menu.style.maxWidth = Math.min(380, right-left) + "px";
      const up = below < Math.min(288,menu.scrollHeight+2) && above > below;
      menu.style.maxHeight = Math.min(288, up ? above : below) + "px";
      const rect = menu.getBoundingClientRect();
      const x = Math.max(left, Math.min(box.right-rect.width, right-rect.width));
      const y = Math.max(8, bounds.top+8, Math.min(Math.min(innerHeight,bounds.bottom)-rect.height-8,
        up ? box.top-rect.height-4 : box.bottom+4));
      if (Math.abs(rect.left-x) > .25) menu.style.left = (parseFloat(menu.style.left)||0) + x-rect.left + "px";
      if (Math.abs(rect.top-y) > .25) menu.style.top = (parseFloat(menu.style.top)||0) + y-rect.top + "px";
    }
    position();
    const until = performance.now() + 500;
    requestAnimationFrame(function follow() {
      if (current?.menu !== menu) return;
      position();
      if (performance.now() < until) requestAnimationFrame(follow);
    });
    select.setAttribute("aria-expanded","true");
    select.setAttribute("aria-controls",menu.id);
    let pos = 0;
    function move(index) {
      items[pos].removeAttribute("data-active");
      pos = Math.max(0, Math.min(items.length-1,index));
      const item = items[pos];
      item.setAttribute("data-active","");
      select.setAttribute("aria-activedescendant",item.id);
      if (item.offsetTop < menu.scrollTop) menu.scrollTop = item.offsetTop;
      else if (item.offsetTop+item.offsetHeight > menu.scrollTop+menu.clientHeight)
        menu.scrollTop = item.offsetTop+item.offsetHeight-menu.clientHeight;
    }
    const observer = new MutationObserver(() => {
      if (!select.isConnected || !menu.isConnected || select.disabled || !select.getClientRects().length) close();
    });
    observer.observe(host, {childList:true,subtree:true});
    current = {select, menu, observer, key(e) {
      if (e.key === "Escape") close(true);
      else if (e.key === "Enter" || e.key === " ") items[pos].click();
      else if (e.key === "ArrowDown") move(pos+1);
      else if (e.key === "ArrowUp") move(pos-1);
      else if (e.key === "Home") move(0);
      else if (e.key === "End") move(items.length-1);
      else if (e.key === "Tab") { close(); return; }
      else if (e.key.length === 1) {
        const i = items.findIndex(b => b.textContent.toLowerCase().startsWith(e.key.toLowerCase()));
        if (i !== -1) move(i);
      } else return;
      e.preventDefault();
      e.stopPropagation();
    }};
    move(items.findIndex(item => item.getAttribute("aria-selected") === "true"));
  }
  function control(e) {
    const s = e.target.closest?.("select");
    return s && !s.multiple && s.size <= 1 && !s.disabled ? s : null;
  }
  shadow.addEventListener("mousedown", e => {
    if (current?.menu.contains(e.target)) return;
    const select = control(e);
    if (!select || e.button !== 0) { close(); return; }
    e.preventDefault();
    select.focus({preventScroll:true});
  }, true);
  shadow.addEventListener("click", e => {
    const select = control(e);
    if (!select) {
      if (!current?.menu.contains(e.target)) close();
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    if (current?.select === select) close(true);
    else show(select);
  }, true);
  shadow.addEventListener("keydown", e => {
    if (current) return current.key(e);
    const select = control(e);
    if (!select || !["ArrowDown","ArrowUp","Enter"," "].includes(e.key)) return;
    e.preventDefault();
    e.stopPropagation();
    show(select);
  }, true);
  shadow.addEventListener("scroll", e => {
    if (current && e.target.contains(current.select)) close();
  }, true);
  shadow.addEventListener("close", () => close(), true);
  window.addEventListener("resize", () => close());
  window.addEventListener("blur", () => close());
}
