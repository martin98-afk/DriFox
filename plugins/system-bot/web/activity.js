// 主对话是所有活动的时间线。切换活动只改变视图和下一次发送的归属。
window.createBotActivity = function ({app, $, el, icon, avatar, invoke, refresh, notice, getSelection,
  select, getState, edit, memory, schedules, modelPicker, settings, recover, find, closeDetails,
  toggleDetailAvatar, closeDetailAvatar, avatarTrigger, savePreferences, clearMessageReply}) {
  const panel = el("aside", "", "dri-activity");
  panel.id = "dri-activity";
  panel.setAttribute("aria-label", "助手详情");
  panel.hidden = true;
  const actions = app.querySelector(".pi-header-actions");
  const button = (text, run, cls = "") => {
    const node = el("button", text, cls);
    node.type = "button";
    node.onclick = event => {
      try { Promise.resolve(run(event)).catch(e => notice(e.message)); }
      catch (err) { notice(err.message); }
    };
    return node;
  };
  const action = (label, glyph, run) => {
    const node = button("", run, "bt-round dri-icon");
    node.title = label;
    node.setAttribute("aria-label", label);
    node.append(icon(glyph));
    return node;
  };
  const toggle = action("活动、文件和自定义", "ActivityListIcon", () => show(panel.hidden));
  toggle.id = "dri-activity-toggle";
  toggle.setAttribute("aria-controls", panel.id);
  toggle.setAttribute("aria-expanded", "false");
  const menu = el("div", "", "dri-main-menu");
  menu.hidden = true;
  menu.setAttribute("role", "group");
  menu.setAttribute("aria-label", "更多操作");
  const more = action("更多操作", "DotsIcon", () => showMenu(menu.hidden));
  more.id = "dri-main-more";
  const mic = action("语音输入", "MicIcon", () => audio(voiceState === "listening" ? "finish" : "dictate"));
  mic.id = "dri-main-mic";
  const phone = action("语音对话", "TalkIcon", () => audio(voiceState ? "stop" : "call"));
  phone.id = "dri-main-call";
  const audioBar = el("div", "", "dri-audio-bar");
  audioBar.setAttribute("role","status");
  audioBar.hidden = true;
  let voiceState = "", opening = false;
  function showAudio(text, buttons) {
    audioBar.hidden = !text;
    audioBar.replaceChildren(el("span", text), ...buttons);
  }
  async function audio(command) {
    if (opening || !enabled()) return;
    opening = true;
    try {
      const result = await invoke("drifox.speech",{action:command});
      if (result?.setup) {
        const setup = button("配置语音识别", () => { showAudio("", []); return invoke("drifox.openProviders"); }, "dri-action");
        showAudio("尚未连接语音识别服务", [setup, action("关闭", "CloseIcon", () => showAudio("", []))]);
      }
    } finally { opening = false; }
  }
  function speech(value) {
    voiceState = value.state;
    const active = Boolean(value.state);
    mic.setAttribute("aria-pressed", String(value.state === "listening"));
    mic.disabled = active && value.state !== "listening";
    phone.setAttribute("aria-pressed", String(active && value.call));
    phone.title = active ? "结束语音" : "语音对话";
    phone.setAttribute("aria-label", phone.title);
    mic.title = value.state === "listening" ? "结束录音" : "语音输入";
    mic.setAttribute("aria-label", mic.title);
    phone.replaceChildren(icon(active ? "CallEndIcon" : "TalkIcon"));
    if (value.message) notice(value.message, 7000);
    const buttons = [];
    if (value.state === "listening") buttons.push(button("说完了", () => audio("finish"), "dri-action"));
    if (value.call && value.state === "waiting") buttons.push(button("打断并继续说", () => audio("interrupt"), "dri-action"));
    if (["paused","speaking"].includes(value.state)) buttons.push(button("继续说", () => audio("next"), "dri-action"));
    if (active) buttons.push(button(value.call ? "挂断" : "取消", () => audio("stop"), "dri-action"));
    const status = {listening:value.call ? "正在听，停顿后发送" : "正在听写", transcribing:"正在转写…",
      waiting:"等待回复", speaking:"正在朗读", paused:"语音已暂停"};
    showAudio(status[value.state] || "", buttons);
    if (!value.draft || !enabled() || value.id !== me().id || value.activityId !== focused()) return;
    const field = $("content");
    const start = field.selectionStart ?? field.value.length, end = field.selectionEnd ?? start;
    field.value = field.value.slice(0,start) + value.draft + field.value.slice(end);
    field.dispatchEvent(new Event("input"));
    field.focus({preventScroll:true});
    field.setSelectionRange?.(start + value.draft.length, start + value.draft.length);
  }
  window.pluginBridge.on("speech", speech);
  const exit = button("", () => focus(""), "bt-round dri-icon");
  exit.title = "返回主对话";
  exit.setAttribute("aria-label", exit.title);
  exit.id = "dri-activity-exit";
  const heading = el("div", "", "dri-activity-heading");
  const header = app.querySelector(".conversation-header");
  header.prepend(exit);
  header.append(heading);
  const oldTools = [$("dri-find"), $("dri-tools"), $("dri-skip-approval")];
  const back = action("返回活动列表", "ChevronLeftIcon", () => focus(""));
  const close = action("收起侧栏", "ActivityListIcon", () => show(false));
  const top = el("div", "", "dri-activity-top");
  top.setAttribute("data-drifox-titlebar", "");
  const scroll = el("div", "", "dri-activity-scroll");
  const profile = el("div", "", "dri-profile");
  const tabs = el("div", "", "dri-tabs");
  const body = el("div", "", "dri-activity-body");
  const identity = button("", () => show(true), "dri-portrait");
  identity.title = "查看活动，拖动可悬浮到桌面";
  identity.setAttribute("aria-label", identity.title);
  header.append(identity);
  const options = action("活动选项", "DotsIcon", () => showOptions(settingsMenu.hidden));
  options.id = "dri-activity-options";
  const settingsMenu = el("div", "", "dri-main-menu dri-activity-menu");
  settingsMenu.hidden = true;
  settingsMenu.setAttribute("role", "group");
  settingsMenu.setAttribute("aria-label", "活动选项");
  function showOptions(value) {
    options.setAttribute("aria-expanded", String(value));
    settingsMenu.hidden = !value;
    if (value) settingsMenu.querySelector("button")?.focus({preventScroll:true});
  }
  top.append(back, options, settingsMenu, close);
  scroll.append(profile, tabs, body);
  panel.append(top, scroll);
  app.append(panel);
  const me = () => getState().bots.find(b => b.id === getState().primaryId);
  const enabled = () => !!getState().primaryId && getSelection()?.id === getState().primaryId;
  const focused = () => enabled() && getSelection()?.activityId || "";
  const small = () => window.innerWidth < 676;
  let main = false, tab = "活动", signature = "", portrait = "", lastFocus = "", limit = 8;
  const groups = new Map(), messageIndex = new Map(), leading = new Set(), topics = new WeakMap(), replaced = new Set();
  let drag, pulse, recentFirst = false, hideScheduled = false, detailFiles = false;
  let replyId = "";
  const replyBar = el("div", "", "dri-reply-target");
  replyBar.hidden = true;
  function replyTo(id) {
    const group = groups.get(id);
    replyId = group?.id || "";
    replyBar.hidden = !group;
    replyBar.replaceChildren();
    if (group) {
      clearMessageReply();
      const cancel = action("取消回复活动", "CloseIcon", () => replyTo(""));
      replyBar.append(icon("ReplyIcon"), el("span", "回复 " + group.title), cancel);
      if (small()) show(false);
    }
    $("content").focus({preventScroll:true});
  }
  const asset = () => identity.querySelector(".bt-raster")?.getAttribute("src")?.split("/").pop() || "";
  const tint = () => {
    const vector = identity.querySelector(".bt-mark svg");
    const ink = me()?.color || "deepseek";
    return vector ? getComputedStyle(vector).getPropertyValue("--bt-ink-" + ink).trim() : "";
  };
  const floating = action => invoke("drifox.companion", {action, asset:asset(), color:tint()});
  let onDesktop = false;
  const onCompanion = visible => {
    onDesktop = visible;
    const label = visible ? "收起悬浮助手" : "桌面悬浮";
    const command = menu.querySelector("[data-companion]");
    if (command) command.lastChild.nodeValue = label;
    if (tab === "自定义") { signature = ""; paint(); }
  };
  window.pluginBridge.on("companion", onCompanion);
  const moreItems = [
    ["查找消息", "SearchIcon", find],
    ["定时任务", "ClockIcon", () => schedules(me())],
    ["模型与偏好", "SlidersIcon", () => { if (focused()) focus(""); section("自定义"); show(true); }],
    ["桌面悬浮", "ExpandIcon", () => floating("toggle")],
  ];
  for (const [label, glyph, run] of moreItems) {
    const item = button(label, run);
    item.prepend(icon(glyph));
    if (label === "桌面悬浮") item.dataset.companion = "";
    menu.append(item);
  }
  const expandSidebar = button("展开会话列表", () => invoke("drifox.action", {button:"toggle-sidebar"}));
  expandSidebar.prepend(icon("SidebarIcon"));
  expandSidebar.id = "dri-expand-sidebar";
  menu.append(expandSidebar);
  function showMenu(value) {
    expandSidebar.hidden = !window.driCompact || !app.hasAttribute("data-single-bot");
    menu.hidden = !value;
    more.setAttribute("aria-expanded", String(value));
  }
  menu.addEventListener("click", () => showMenu(false));
  const outside = event => {
    if (!settingsMenu.hidden && !settingsMenu.contains(event.target) && !options.contains(event.target)) showOptions(false);
    if (!cancelList.hidden && !cancelList.contains(event.target) && !$("submit").contains(event.target)) hideStop();
    if (!menu.hidden && !menu.contains(event.target) && !more.contains(event.target)) showMenu(false);
  };
  app.addEventListener("mousedown", outside, true);
  function escape(event) {
    if (event.key !== "Escape" || !main || app.querySelector("dialog[open]") || !$("plus-menu").hidden) return;
    if (!cancelList.hidden) hideStop();
    else if (!settingsMenu.hidden) { showOptions(false); options.focus(); }
    else if (!menu.hidden) showMenu(false);
    else if (replyId) replyTo("");
    else if (focused()) focus("");
    else if (!panel.hidden) show(false);
    else return;
    event.preventDefault();
  }
  app.addEventListener("keydown", escape);
  for (const name of ["活动", "文件", "自定义"]) {
    const node = button(name, () => section(name));
    node.dataset.tab = name;
    tabs.append(node);
  }
  function section(value) {
    tab = value;
    showOptions(false);
    detailFiles = false;
    limit = 8;
    scroll.scrollTop = 0;
    signature = "";
    paint();
  }
  // 审批保留在原生控件里。这里只上报当前活动和可用空间，不传授权结果。
  const composer = app.querySelector(".composer-wrap");
  // 多个活动共用一个输入框。让停止键直接列出可取消的任务，且只向后端提交一次指定的 jobId。
  const cancelList = el("section", "", "dri-stop-list");
  cancelList.hidden = true;
  cancelList.setAttribute("aria-label", "选择要停止的任务");
  function hideStop() {
    cancelList.hidden = true;
    cancelList.replaceChildren();
    $("submit").removeAttribute("aria-expanded");
  }
  async function stopOne(job, trigger) {
    if (trigger.disabled) return;
    trigger.disabled = true;
    try {
      await invoke("team.job.cancel", {jobId:job.id});
      hideStop();
      await refresh();
    } finally { trigger.disabled = false; }
  }
  function chooseStop(jobs) {
    if (!cancelList.hidden) { hideStop(); return; }
    const header = el("div", "", "dri-stop-heading");
    header.append(el("strong", "选择要停止的任务"), action("关闭", "CloseIcon", hideStop));
    cancelList.replaceChildren(header);
    for (const job of jobs) {
      const queued = job.status === "queued";
      const choice = button("", () => stopOne(job, choice), "dri-stop-job");
      choice.dataset.jobId = job.id;
      const title = job.task || job.activityTitle || "当前任务";
      choice.title = title;
      choice.append(dot(status(job)), el("span",title), el("strong",queued ? "取消排队" : "停止"));
      cancelList.append(choice);
    }
    cancelList.hidden = false;
    $("submit").setAttribute("aria-expanded","true");
    cancelList.querySelector("button")?.focus({preventScroll:true});
  }
  function syncStops() {
    if (cancelList.hidden) return;
    const running = new Set(getState().jobs.filter(live).map(job => job.id));
    for (const choice of cancelList.querySelectorAll(".dri-stop-job")) {
      if (!running.has(choice.dataset.jobId)) choice.remove();
    }
    if (!cancelList.querySelector(".dri-stop-job")) hideStop();
  }
  let previousView = "";
  function syncView() {
    if (!enabled()) { previousView = ""; return; }
    const view = {id:me().id, activityId:focused(),
      drawer:panel.hidden ? 0 : small() ? innerWidth : panel.offsetWidth,
      composer:composer.offsetHeight};
    const key = JSON.stringify(view);
    if (previousView !== key) {
      previousView = key;
      invoke("drifox.activityView", view).catch(e => notice(e.message));
    }
  }
  const resizeView = new ResizeObserver(syncView);
  resizeView.observe(composer);
  resizeView.observe(panel);
  function resize() {
    app.toggleAttribute("data-activity-overlay", small());
    app.toggleAttribute("data-activity-open", !panel.hidden);
    syncView();
  }
  window.addEventListener("resize", resize);
  function show(value) {
    if (value) closeDetails();
    else if (profile.querySelector(".bt-avedit")) closeDetailAvatar();
    showOptions(false);
    panel.hidden = !value;
    toggle.setAttribute("aria-expanded", String(value));
    $("title").setAttribute("aria-expanded", String(value));
    showMenu(false);
    resize();
    if (value) paint();
    else if (main) $("content").focus({preventScroll:true});
  }
  function focus(id) {
    select("bot", me().id, null, id);
    section("活动");
    show(!small() || !id);
    if (panel.hidden || !small()) $("content").focus({preventScroll:true});
  }
  function face(bot, size) {
    return avatar(bot, size, false, true, {gaze:true, pokeable:true});
  }
  // Servo 快速拖放可能只送达按下和释放。释放时也核对距离，避免误开活动面板。
  identity.addEventListener("dragstart", event => event.preventDefault());
  identity.addEventListener("mousedown", event => {
    if (event.button !== 0) return;
    drag = {x:event.clientX, y:event.clientY};
  });
  function movePortrait(event) {
    if (!drag || drag.up || drag.moved || !enabled() || !panel.hidden) return;
    if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 9) return;
    drag.moved = true;
    floating("drag").catch(e => notice(e.message));
  }
  function releasePortrait(event) {
    if (event.button !== 0 || !drag) return;
    movePortrait(event);
    drag.up = true;
  }
  function cancelDrag() { drag = null; }
  window.addEventListener("mousemove", movePortrait, true);
  window.addEventListener("mouseup", releasePortrait, true);
  window.addEventListener("blur", cancelDrag);
  identity.addEventListener("click", event => {
    if (drag?.moved && event.detail) { event.stopImmediatePropagation(); event.preventDefault(); }
    drag = null;
  }, true);
  function previewSchedule(plan) {
    return new Promise(resolve => {
      const dialog = el("dialog", "", "dri-schedule-preview");
      dialog.setAttribute("aria-label", "确认定时任务");
      const actions = el("div");
      const finish = result => dialog.close(result);
      const cancel = button("取消", () => finish("cancel"));
      const send = button("仅发消息", () => finish("send"));
      const confirm = button("创建任务", () => finish("create"));
      confirm.id = "dri-confirm-schedule";
      actions.append(cancel, send, confirm);
      dialog.append(el("h3", plan.label), el("p", plan.prompt),
        el("small", "按本机时间执行。需要保持 DriFox 运行并已加载 Bot，结果会发回这里。"), actions);
      const visibility = visible => { if (!visible && dialog.open) finish("cancel"); };
      dialog.onclose = () => {
        window.pluginBridge.off("visible", visibility);
        dialog.remove();
        resolve(dialog.returnValue || "cancel");
      };
      app.append(dialog);
      dialog.showModal();
      window.pluginBridge.on("visible", visibility);
    });
  }
  // 取简短的正文摘要，表格分隔符和代码留在对话中。文件名里的下划线要保留。
  function clean(text) {
    const raw = String(text || "").slice(0, 500);
    const lines = raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    let summary = "";
    for (const line of lines) {
      if (/^(?:\||\x60{3}|~{3})/.test(line) || line.includes("|") && /^:?-{3}/.test(line)) break;
      summary += (summary ? " " : "") + line;
      if (summary.length >= 100) break;
    }
    const value = (summary || (lines[0]?.startsWith("|") ? "表格 · " + lines[0].split("|").map(cell => cell.trim()).filter(Boolean).join("、") :
        /^(?:\x60{3}|~{3})/.test(raw) ? "查看代码" : raw))
      .replace(/!?\[([^\]]*)\]\([^)]+\)/g, "$1").replace(/^#{1,6}\s+/,"")
      .replace(/[\x60*]|__/g, "").replace(/\s+/g," ").trim();
    const chars = Array.from(value);
    return chars.length > 86 ? chars.slice(0, 85).join("") + "…" : value;
  }
  function messagePreview(original) {
    if (!original) return "原消息已不可用";
    return clean(original.text) || original.attachments?.[0]?.name || "查看原消息";
  }
  const labels = {open:"进行中", scheduled:"已计划", running:"处理中", queued:"等待前一项完成", stopped:"已停止", completed:"已完成",
    waiting:"需要关注", interrupted:"已中断", error:"执行出错", failed:"失败", cancelled:"已取消", blocked:"受阻"};
  const live = job => ["running","queued"].includes(job.status);
  const status = job => job.needsInput ? "waiting" :
    job.status === "completed" && job.activityStatus === "open" ? "open" : job.status;
  const toolNames = {list:"列出目录", read:"读取文件", read_file:"读取文件", glob:"匹配文件", grep:"搜索内容",
    scan_repo:"检查项目", websearch:"搜索网页", webfetch:"读取网页", bash:"执行命令", write:"写入文件",
    create_file:"新建文件", edit:"修改文件", multi_edit:"批量编辑", ask_user:"等待回答", ask_form:"等待填写"};
  const delegated = row => row.temporary || row.delegated;
  function index(item) {
    groups.clear();
    messageIndex.clear();
    leading.clear();
    replaced.clear();
    const byRun = new Map(), byUser = new Map();
    for (const job of getState().jobs) {
      if (job.targetId !== item.id || !job.id || !job.userId) continue;
      const id = job.activityId || job.id;
      const entry = groups.get(id) || {id, title:job.activityTitle || clean(job.task) || "对话", runs:[]};
      const run = {id, job, rows:[]};
      entry.runs.push(run);
      entry.latest = run;
      byRun.set(job.id, run);
      byUser.set(job.userId, run);
      groups.delete(id);
      groups.set(id, entry);
    }
    let previous, lastTopic;
    for (const row of item.chat || []) {
      if (row.who === "User") previous = byUser.get(row.id);
      const run = row.runId ? byRun.get(row.runId) : previous;
      if (!run) continue;
      topics.set(row, run.id);
      if (row.id && !row.aside && !delegated(row) && (row.who === "User" || row.botId === item.id)
          && !run.job.scheduleCreated && (run.job.status === "completed" || live(run.job))) {
        messageIndex.set(row.id, row);
      }
      if (!run.hasReply && !row.unanswered && row.who !== "User" && row.who !== "System" && !delegated(row)) {
        run.hasReply = true;
        if (lastTopic !== run.id && !run.job.chatOnlyTurn) leading.add(row.id);
        lastTopic = run.id;
      }
      run.rows.push(row);
    }
    // 没有产出就停止或被拒的请求，重试后只在活动详情保留原始记录。
    // 有任何正文、工具操作或分工时都保留，避免隐去已完成的部分。
    let preceding;
    for (const run of byRun.values()) {
      const {job, rows} = run;
      const previous = job.recoveryOf ? byRun.get(job.recoveryOf) : preceding;
      preceding = run;
      const old = previous?.job;
      if (!old || old.toolCalls || old.activityId !== job.activityId) continue;
      const original = previous.rows.find(row => row.who === "User");
      const user = rows.find(row => row.who === "User");
      if (!original || !user || original.text !== user.text) continue;
      if (job.recoveryOf) {
        if (!old.dismissed) continue;
      } else {
        // 旧版可能把空结果原样写入数次。只在主对话折叠相邻、无附件和无操作的重复尝试。
        if (!previous.rows.some(row => row.unanswered) || old.directIds?.length ||
            [original, user].some(row => row.attachments?.length || row.references?.length || row.replyTo)) continue;
      }
      if (previous.rows.some(row => row.who !== "User" && row.who !== "System" &&
          ((!row.unanswered && row.text) || row.toolEvents?.length || row.assignments?.length || row.updates?.length))) continue;
      replaced.add(old.id);
    }
    for (const plan of getState().upcoming || []) {
      const entry = groups.get(plan.activityId);
      if (entry && (!entry.next || entry.next.nextAt > plan.nextAt)) entry.next = plan;
    }
    for (const group of groups.values()) {
      group.current = group.runs.find(r => r.job.status === "running") || group.latest;
      summarize(group);
    }
  }
  function summarize(group) {
    const {job, rows} = group.current;
    group.status = status(job);
    const response = rows.findLast(r => r.who !== "User" && !delegated(r) && (r.text || r.updates?.length));
    group.detail = clean(job.error || job.attention || response?.text || response?.updates?.at(-1).text);
    if (job.resolved && group.status !== "open") group.detail = "已由你结束";
    if (group.next && group.status === "completed") {
      group.status = "scheduled";
      group.detail = "下次 " + new Date(group.next.nextAt).toLocaleString("zh-CN", {
        month:"numeric", day:"numeric", hour:"2-digit", minute:"2-digit"}) + " · " + group.next.title;
    }
    if (job.status === "running") {
      const tool = rows.findLast(r => r.toolEvents?.length)?.toolEvents.at(-1);
      if (job.needsInput) group.detail = tool?.name && tool.name !== "ask_user" && tool.name !== "ask_form"
        ? "等待确认" + (toolNames[tool.name] || tool.name) : "等待你的回答";
      else if (tool?.status === "running") group.detail = toolNames[tool.name] || tool.name;
    }
  }
  // 流式片段由 host.js 原位更新，仅在活动栏可见时合并刷新摘要，避免逐字重绘历史消息。
  function progress({id}) {
    if (pulse || panel.hidden || !enabled() || id !== me().id || (tab !== "活动" && !focused())) return;
    pulse = setTimeout(() => {
      pulse = 0;
      if (panel.hidden || !enabled() || id !== me().id || !window.driVisible) return;
      for (const group of groups.values()) if (group.current.job.status === "running") summarize(group);
      paint();
    }, 240);
  }
  window.pluginBridge.on("progress", progress);
  function dot(value) {
    if (value === "scheduled") return icon("ClockIcon");
    const mark = el("span", value === "completed" ? "✓" : ["running", "queued"].includes(value) ? "" : "−", "dri-state");
    mark.dataset.status = value;
    mark.setAttribute("aria-label", labels[value] || value);
    return mark;
  }
  const description = group => {
    const label = labels[group.status] || group.status;
    return group.detail ? (group.status === "completed" ? "" : label + " · ") + group.detail : label;
  };
  function row(title, subtitle, glyph, run) {
    const node = button("", run, "dri-activity-row");
    const text = el("span");
    text.append(el("strong", title), el("small", subtitle));
    node.append(glyph, text);
    node.title = title + "\n" + subtitle;
    return node;
  }
  function expand() {
    const node = button("查看更多", () => { limit += 24; paint(); }, "dri-show-more");
    node.prepend(icon("ChevronDownIcon"));
    body.append(node);
  }
  const scheduled = group => group.next || group.runs.some(run => run.job.scheduleId || run.job.scheduleCreated);
  const casual = group => group.status === "completed" && group.runs.every(({job,rows}) =>
    job.chatOnlyTurn && !job.toolCalls && !rows.some(row => row.deliveries?.length));
  function activityOptions(group) {
    settingsMenu.replaceChildren();
    if (!group && tab === "活动" && groups.size > 1) {
      const changeOrder = button(recentFirst ? "按状态分组" : "按最近更新排序", () => {
        recentFirst = !recentFirst;
        section("活动");
      });
      changeOrder.prepend(icon(recentFirst ? "ActivityListIcon" : "ClockIcon"));
      settingsMenu.append(changeOrder);
      if (hideScheduled || [...groups.values()].some(scheduled)) {
        const filter = button(hideScheduled ? "显示定时任务" : "隐藏定时任务", () => {
          hideScheduled = !hideScheduled;
          section("活动");
        });
        filter.prepend(icon("ClockIcon"));
        settingsMenu.append(filter);
      }
    } else if (group) {
      const last = group.latest.job;
      if (!scheduled(group) && last.status === "completed" && !last.needsInput && !group.runs.some(r => live(r.job))) {
        const reopen = group.status !== "open";
        const mark = button(reopen ? "标记为进行中" : "标记为已完成", async () => {
          showOptions(false);
          await invoke("team.activity.status", {jobId:last.id, status:reopen ? "open" : "completed"});
          await refresh();
        });
        mark.dataset.track = last.id;
        mark.prepend(icon(reopen ? "ClockIcon" : "CheckIcon"));
        settingsMenu.append(mark);
      }
    }
    options.hidden = !settingsMenu.childElementCount;
    if (options.hidden) showOptions(false);
  }
  function list() {
    const items = [...groups.values()].reverse().filter(group => !casual(group) && !(hideScheduled && scheduled(group)));
    if (!items.length) {
      body.append(el("p", "发一条消息，任务和进度会显示在这里。", "dri-placeholder"));
      return;
    }
    if (recentFirst) items.sort((a,b) => {
      const updated = group => group.latest.job.endedAt || group.latest.job.at || "";
      return updated(b).localeCompare(updated(a));
    });
    let remaining = limit;
    const sections = recentFirst ? [["最近更新", null]] : [
      ["进行中", ["running", "waiting", "queued", "scheduled", "open"]],
      ["需要关注", ["error", "interrupted", "failed", "blocked"]],
      ["已完成", ["completed"]], ["已停止", ["stopped", "cancelled"]]
    ];
    for (const [label, values] of sections) {
      const section = values ? items.filter(group => values.includes(group.status)) : items;
      if (!section.length || remaining <= 0) continue;
      body.append(el("h3", label));
      for (const group of section.slice(0, remaining)) {
        const node = row(group.title, description(group), dot(group.status), () => focus(group.id));
        node.dataset.activityId = group.id;
        const entry = el("div", "", "dri-activity-item");
        const reply = action("回复 " + group.title, "ReplyIcon", () => replyTo(group.id));
        reply.dataset.replyActivity = group.id;
        entry.append(node, reply);
        body.append(entry);
        remaining--;
      }
    }
    if (items.length > limit) expand();
  }
  function detail(group) {
    const intro = el("div", "", "dri-activity-intro");
    intro.append(el("h2", group.title), el("p", description(group)));
    for (const {job} of group.runs) {
      if (!live(job)) continue;
      const stop = button(job.status === "queued" ? "取消排队" : "停止任务", () => stopOne(job, stop), "dri-action");
      stop.title = job.task;
      intro.append(stop);
    }
    if (group.next || group.runs.some(run => run.job.scheduleId)) {
      intro.append(button("查看定时任务", () => schedules(me()), "dri-action"));
    }
    const last = group.latest.job;
    const waiting = last.status === "completed" && last.needsInput;
    if ((["error","interrupted","stopped","failed"].includes(last.status) || (waiting && last.attention)) && !last.dismissed) {
      intro.append(button("核对与恢复", () => recover(last.id), "dri-action"));
    }
    if (waiting) {
      intro.append(button("结束等待", async () => {
        await invoke("team.activity.resolve", {jobId:last.id});
        await refresh();
        notice("已结束等待，仍可在这里继续。");
      }, "dri-action"));
    }
    body.append(intro);
    const files = collectFiles(group.runs.flatMap(run => run.rows));
    if (files.length) {
      const strip = el("div", "", "dri-tabs dri-activity-sections");
      for (const [name, value] of [["进度", false], ["文件 · " + files.length, true]]) {
        const tab = button(name, () => {
          detailFiles = value;
          limit = 8;
          scroll.scrollTop = 0;
          paint();
        });
        tab.dataset.activitySection = value ? "files" : "progress";
        tab.setAttribute("aria-pressed", String(value === detailFiles));
        strip.append(tab);
      }
      body.append(strip);
      if (detailFiles) return fileList(files);
    } else body.append(el("h3", "进度"));
    const timeline = el("div", "", "dri-timeline");
    const steps = [];
    for (const {job, rows} of group.runs) {
      if (job.scheduleCreated) {
        steps.push(["定时任务已创建", clean(job.task), "completed"]);
        continue;
      }
      if (job.scheduleId) steps.push(["定时任务已触发", clean(job.task), "completed"]);
      for (const message of rows) {
        for (const update of message.updates || []) {
          steps.push([clean(update.text), "", "completed"]);
        }
        for (const event of message.toolEvents || []) {
          const subject = event.file?.split(/[\\/]/).pop() || event.target;
          const name = toolNames[event.name] || event.name;
          const detail = event.status === "completed" && subject ? "" : clean(event.detail);
          steps.push([subject ? name + " · " + subject : name, detail, event.status]);
        }
        for (const step of message.assignments || []) {
          steps.push([step.name + " · " + (labels[step.status] || step.status), clean(step.error || step.task), step.status]);
        }
      }
      const result = rows.findLast(r => r.who !== "User" && !delegated(r) && r.text);
      const name = job.id === group.id ? group.title : clean(job.task);
      steps.push([name || "查看附件", clean(job.error || job.attention || result?.text) || labels[status(job)], job.resolved ? "waiting" : status(job)]);
      if (job.resolved) steps.push(["已由你结束", "", "completed"]);
    }
    if (steps.length > limit) {
      timeline.append(button("显示更早的更新", () => { limit += 24; paint(); }, "dri-earlier"));
    }
    for (const [name, text, state] of steps.slice(-limit)) {
      const step = el("div", "", "dri-event");
      const content = el("div");
      content.append(el("strong", name));
      if (text) content.append(el("p", text));
      step.append(dot(state), content);
      timeline.append(step);
    }
    body.append(timeline);
  }
  function collectFiles(messages) {
    const files = [];
    const seen = new Set();
    for (const message of [...messages].reverse()) {
      for (const file of linkedFiles(message)) {
        if (seen.has(file.path)) continue;
        seen.add(file.path);
        files.push({...file, at:message.at, lineId:message.id});
      }
    }
    return files;
  }
  function fileList(files = collectFiles(me().chat || [])) {
    if (!files.length) body.append(el("p", "这里会收集对话附件和交付的本地文件。", "dri-placeholder"));
    for (const file of files.slice(0, limit)) {
      const date = new Date(file.at);
      const when = Number.isFinite(date.getTime()) ? date.toLocaleString("zh-CN", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "";
      const node = row(file.name, [file.source,when].filter(Boolean).join(" · "),
        icon(/\.zip$/i.test(file.name) ? "FolderIcon" : "FileIcon"), () => openFile(file));
      node.dataset.file = file.lineId;
      const item = el("div", "", "dri-file-item");
      item.append(node, download(file));
      body.append(item);
    }
    if (files.length > limit) expand();
  }
  function linkedFiles(message) {
    return message.deliveries || [];
  }
  function download(file) {
    const save = action("另存为 " + file.name, "DownloadIcon", () =>
      invoke("drifox.saveFile", {path:file.path, lineId:file.lineId}));
    save.classList.add("dri-save-file");
    return save;
  }
  function openFile(file) {
    return invoke("team.file.open", {kind:"bot", id:me().id, lineId:file.lineId, href:file.path, delivery:true});
  }
  function showProfile(item) {
    // 换图时只更新按钮里的头像，保留编辑器与上传裁剪手势。
    let anchor = profile.querySelector(".bt-avatar-anchor");
    if (!anchor) {
      anchor = avatarTrigger(item, () => toggleDetailAvatar(anchor, me()), 58);
      profile.append(anchor, el("h2"));
    }
    anchor.querySelector(".bt-avatar-trigger .bt-mark").replaceWith(face(item, 58));
    const name = profile.querySelector("h2");
    if (name.querySelector("input")) return;
    const rename = button(item.name, () => {
      const field = el("input");
      field.value = me().name;
      field.setAttribute("aria-label", "助手名字");
      field.maxLength = 100;
      let done = false;
      async function finish(cancel) {
        if (done) return;
        done = true;
        const value = field.value.trim();
        name.replaceChildren(rename);
        if (!cancel && value && value !== me().name && item.id === me().id) {
          try {
            await invoke("team.bot.patch", {id:item.id, patch:{name:value}});
            await refresh();
          } catch (e) { notice(e.message); }
        }
      }
      field.onblur = () => finish(false);
      field.onkeydown = event => {
        if (event.isComposing || !["Enter", "Escape"].includes(event.key)) return;
        event.preventDefault();
        event.stopPropagation();
        finish(event.key === "Escape");
      };
      name.replaceChildren(field);
      field.focus();
      field.select();
    }, "dri-rename");
    rename.title = "更改名字";
    name.replaceChildren(rename);
  }
  let expanded = false;
  function custom() {
    const bot = me();
    const model = row("模型", bot.modelKey || "跟随 DriFox", icon("ModelIcon"), async () => {
      const choices = await invoke("team.models");
      if (!model.isConnected || me()?.id !== bot.id) return;
      if (!choices.length && !bot.modelKey) return invoke("drifox.openProviders");
      const auto = {key:"", alias:"跟随 DriFox", providerName:"默认"};
      modelPicker(model, [auto, ...choices], async key => {
        if (!model.isConnected || me()?.id !== bot.id || key === bot.modelKey) return;
        const patch = {modelKey:key};
        const levels = choices.find(entry => entry.key === key)?.thinkingLevels;
        if (key && !levels?.includes(bot.thinkingLevel)) patch.thinkingLevel = "off";
        await invoke("team.bot.patch", {id:bot.id, patch});
        await refresh();
      }, bot.modelKey || "");
    });
    model.id = "dri-main-model";
    const motion = el("div", "", "dri-motion");
    const mode = getState().prefs?.motion || "normal";
    motion.setAttribute("role", "group");
    motion.setAttribute("aria-label", "头像动效");
    motion.append(el("span","头像动效"));
    for (const [key,label] of [["quiet","静止"], ["normal","自然"], ["lively","活泼"]]) {
      const choice = button(label, () => savePreferences({motion:key}));
      choice.dataset.motion = key;
      choice.setAttribute("aria-pressed", String(key === mode));
      motion.append(choice);
    }
    const desktop = row(onDesktop ? "收起悬浮助手" : "桌面悬浮",
      onDesktop ? "拖动移动，单击回到主对话" : "在其他窗口旁显示助手", icon("ExpandIcon"), () => floating("toggle"));
    desktop.id = "dri-desktop";
    body.append(model, motion, desktop,
      row("记忆", "查看和调整偏好", icon("MemoryIcon"), () => memory(bot)),
      row("定时任务", "查看计划和执行记录", icon("ClockIcon"), () => schedules(bot)));
    const advanced = el("details", "", "dri-advanced");
    advanced.open = expanded;
    advanced.ontoggle = () => { if (advanced.isConnected) expanded = advanced.open; };
    advanced.append(el("summary", "更多设置"));
    if (getState().localSpeech) {
      const connected = getState().prefs?.speechSource === "service";
      const source = row("语音识别", connected ? "使用已配置的服务 · 切换到本机" : "Mac 本机听写 · 切换到语音服务",
        icon("MicIcon"), () => savePreferences({speechSource:connected ? "local" : "service"}));
      source.id = "dri-speech-source";
      advanced.append(source);
    }
    advanced.append(
      row("工具与权限", "修改可用工具", icon("SlidersIcon"), () => $("dri-tools").click()),
      row("助手设置", "工作目录、指令与推理选项", icon("GearIcon"), () => { show(false); return edit(bot); }),
      row("Bot 设置", "外观、成员和群聊", icon("SidePanelIcon"), settings));
    body.append(advanced);
  }
  function paint() {
    if (panel.hidden || !enabled()) return;
    const group = groups.get(focused());
    const key = JSON.stringify([tab, focused(), limit, detailFiles, recentFirst, hideScheduled, me().id, me().name, me().modelKey,
      tab === "自定义" && !group ? [getState().prefs?.motion, onDesktop, me().thinkingLevel, getState().prefs?.speechSource] :
        [me().chat.length, [...groups.values()].map(g => [g.id,g.title,g.status,g.detail,g.runs.length,g.current.job.toolCalls]),
          group?.runs.map(r => [r.job.status, r.rows.map(m => [m.toolEvents,m.assignments,m.updates,m.deliveries])]),
          tab === "文件" && me().chat.filter(m => m.deliveries?.length).map(m => [m.id,m.deliveries])]]);
    if (key === signature) return;
    signature = key;
    profile.hidden = tabs.hidden = Boolean(group);
    back.hidden = !group;
    activityOptions(group);
    for (const node of tabs.children) node.setAttribute("aria-pressed", String(node.dataset.tab === tab));
    const previous = scroll.scrollTop;
    body.replaceChildren();
    if (group) detail(group);
    else if (tab === "文件") fileList();
    else if (tab === "自定义") custom();
    else list();
    scroll.scrollTop = previous;
  }
  function update(item) {
    const next = enabled() && !!item;
    if (next !== main) {
      main = next;
      app.toggleAttribute("data-main-chat", main);
      if (main) {
        menu.append(...oldTools.slice(1));
        actions.append(more, phone, toggle, menu);
        $("submit").before(mic);
        $("send").before(cancelList, audioBar, replyBar);
        oldTools[0].hidden = true;
      } else {
        show(false);
        hideStop(); cancelList.remove(); replyBar.remove(); replyId = ""; replyBar.hidden = true;
        menu.remove(); more.remove(); toggle.remove(); phone.remove(); mic.remove(); audioBar.remove();
        showAudio("", []);
        actions.append(...oldTools);
        oldTools[0].hidden = false;
      }
    }
    if (!main) { previousView = ""; return; }
    app.toggleAttribute("data-single-bot", getState().bots.length === 1 && !getState().rooms.length);
    index(item);
    if (replyId && (focused() || !groups.has(replyId))) replyTo("");
    syncView();
    const group = groups.get(focused());
    const changed = lastFocus !== focused();
    lastFocus = focused();
    app.toggleAttribute("data-activity-focus", !!group);
    if (changed) { scroll.scrollTop = 0; hideStop(); }
    else syncStops();
    if (heading.textContent !== (group?.title || "")) heading.textContent = group?.title || "";
    const nextPortrait = JSON.stringify([item.id,item.name,item.avatar,item.color]);
    if (portrait !== nextPortrait) {
      portrait = nextPortrait;
      identity.replaceChildren(face(item, 52));
      if (onDesktop) floating("avatar").catch(e => notice(e.message));
      showProfile(item);
    }
    const active = [...groups.values()].filter(g => live(g.current.job));
    const waiting = [...groups.values()].some(g => g.status === "waiting");
    const phase = waiting ? "waiting" : active.length ? "working" : "idle";
    if (app.dataset.activityPhase !== phase) app.dataset.activityPhase = phase;
    toggle.title = waiting ? "需要关注" : active.length ? active.length + " 项正在处理" : "活动、文件和自定义";
    $("title").setAttribute("aria-expanded", String(!panel.hidden));
    paint();
  }
  function decorate(line, wrap) {
    if (!main || line.who === "User" || line.who === "System") return;
    const group = groups.get(line.activityId);
    if (group && !focused() && leading.has(line.id)) {
      const link = button("↳ " + group.title, () => focus(group.id), "dri-activity-link");
      link.title = "查看活动和进度";
      wrap.prepend(link);
    }
    if (!line.progress) {
      // 主对话只展示汇总。成员交付的文件沿用原消息 ID，打开及另存仍按原权限核对。
      const sources = [line];
      if (!focused() && group && line.kind === "summary") {
        const run = group.runs.find(r => r.job.id === line.runId);
        if (run) sources.push(...run.rows.filter(delegated));
      }
      const paths = new Set();
      for (const source of sources) for (const file of linkedFiles(source)) {
        if (paths.has(file.path)) continue;
        paths.add(file.path);
        const item = {...file,lineId:source.id};
        const entry = el("div", "", "dri-delivery");
        const open = button("", () => openFile(item));
        open.append(icon("FileIcon"), el("span",file.name));
        open.title = "打开 " + file.path;
        entry.append(open, download(item));
        wrap.append(entry);
      }
    }
  }
  return {enabled, focused, messagePreview, original:id => messageIndex.get(id), replyId:() => replyId, clearReply:() => replyTo(""), update, decorate, show, chooseStop, previewSchedule, toggle:() => show(panel.hidden),
    visible: row => !enabled() || (focused() ? (row.activityId || topics.get(row)) === focused() : !delegated(row) && !replaced.has(row.runId)),
    dispose() {
      clearTimeout(pulse);
      window.pluginBridge.off("progress",progress);
      window.pluginBridge.off("speech",speech);
      resizeView.disconnect();
      window.pluginBridge.off("companion", onCompanion);
      window.removeEventListener("resize", resize);
      app.removeEventListener("mousedown", outside, true);
      window.removeEventListener("mousemove", movePortrait, true);
      window.removeEventListener("mouseup", releasePortrait, true);
      window.removeEventListener("blur", cancelDrag); app.removeEventListener("keydown", escape); }};
};
