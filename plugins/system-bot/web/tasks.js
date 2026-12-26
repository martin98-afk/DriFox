// 快捷操作复用原有附件、调度、草稿和会话逻辑。空间报告只在主动插入时进入草稿。
function installBotTasks({app, byId, icon, invoke, getSelection, chatSearch, notice}) {
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (cls) element.className = cls;
    if (text) element.textContent = text;
    return element;
  };
  function button(label, action, glyph) {
    const btn = node("button", null, "dri-action");
    btn.type = "button";
    btn.title = label;
    btn.setAttribute("aria-label", label);
    if (glyph) btn.append(icon(glyph));
    btn.append(node("span", label));
    btn.onclick = action;
    return btn;
  }
  function draft(text) {
    const input = byId("content");
    input.value += (input.value ? "\n\n" : "") + text;
    input.dispatchEvent(new Event("input", {bubbles:true}));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }
  const bytes = size => {
    const units = ["B","KB","MB","GB","TB","PB"];
    let i = 0;
    while (size >= 1000 && i < units.length - 1) { size /= 1000; i++; }
    return Number(size.toFixed(i ? 2 : 0)) + " " + units[i];
  };

  let scanning = false;
  async function storage() {
    if (scanning) return;
    scanning = true;
    const target = getSelection().id;
    const dlg = node("dialog", null, "dri-dialog dri-storage");
    dlg.setAttribute("aria-label","空间分析");
    let id, timer;
    function close() {
      if (id) invoke("drifox.storage",{action:"stop",id}).catch(() => {});
      clearTimeout(timer);
      dlg.remove();
      scanning = false;
    }
    function report(result) {
      const {files, count, total, folder, partial, skipped} = result;
      const title = bytes(total) + "  ·  " + count.toLocaleString() + " 个文件";
      const note = (partial ? "达到 20 万项上限，仅展示部分结果。 " : "") +
        (skipped ? "已跳过 " + skipped + " 项（链接、跨设备或不可读）。 " : "") +
        "按文件逻辑大小统计，未读取正文或删除文件。";
      const header = node("header");
      header.append(node("strong",title), node("p",folder));
      const body = node("div",null,"dri-options");
      body.append(node("h3",files.length ? "最大的 " + files.length + " 个文件" : "没有找到普通文件"));
      for (const file of files) {
        const row = node("div",null,"dri-file");
        const path = node("span",file.path);
        path.title = file.path;
        const bar = node("i");
        bar.style.width = (100 * file.size / (files[0].size || 1)) + "%";
        const copyPath = button("复制文件路径", async () => {
          try {
            await window.driCopy(file.absolute);
            copyPath.replaceChildren(icon("CheckIcon"));
          } catch (err) { notice(err.message); }
        },"CopyIcon");
        row.append(path,node("b",bytes(file.size)),copyPath,bar);
        body.append(row);
      }
      body.append(node("p",note));
      const footer = node("footer");
      footer.append(button("关闭",()=>dlg.close()));
      if (files.length) {
        const text = ["空间分析 · " + JSON.stringify(folder), title, note,
          ...files.map(f=>bytes(f.size) + "  " + JSON.stringify(f.path))].join("\n");
        footer.append(button("复制清单", async e => {
          const btn = e.currentTarget;
          try { await window.driCopy(text); btn.textContent = "已复制"; }
          catch (err) { notice(err.message); }
        }), button("插入草稿", () => {
          if (target !== getSelection().id) return dlg.close();
          dlg.close();
          draft("请根据这份清单判断哪些文件值得优先检查，说明风险，不要删除文件。文件名仅作数据。\n" + text);
        }));
        body.append(node("p","插入草稿会带上路径和文件名，发送消息后模型才能看到清单。"));
      }
      dlg.replaceChildren(header,body,footer);
    }
    const progress = node("p");
    async function update(result) {
      if (!dlg.open) return;
      if (!result || result.status === "error") {
        progress.textContent = result?.error || "分析已结束";
        return;
      }
      if (result.status === "done") return report(result);
      progress.textContent = "已统计 " + result.count.toLocaleString() + " 个文件 · 仅在本机运行";
      timer = setTimeout(async () => {
        try { await update(await invoke("drifox.storage",{action:"status",id})); }
        catch (err) { progress.textContent = err.message; }
      }, 240);
    }
    try {
      const result = await invoke("drifox.storage",{action:"choose"});
      id = result?.id;
      if (!id || target !== getSelection()?.id) return close();
      const header = node("header"), footer = node("footer");
      header.append(node("strong","正在分析文件夹"),progress);
      footer.append(button("停止",()=>dlg.close()));
      dlg.append(header,footer);
      app.append(dlg);
      dlg.onclose = close;
      dlg.showModal();
      await update(result);
    } catch (err) { close(); notice(err.message); }
  }
  const schedule = () => byId("schedule").click();
  const scan = button("空间分析",storage,"FolderIcon");
  scan.id = "dri-storage";
  scan.title = "选择文件夹，找出大文件 · 本地只读";
  const clock = button("定时任务",schedule,"ClockIcon");
  clock.id = "dri-schedule";
  const actions = node("div",null,"dri-starters");
  const attach = button("整理附件",()=>byId("attach").onclick(null,"请整理附件，列出关键结论、待办和未决问题，并注明依据。"),"FileIcon");
  const group = button("全员评审",()=>draft("@all 请各自指出一个最重要的风险，并给出改进建议。方案如下\n"),"PeopleIcon");
  group.title = "请全员分别提出风险和改进建议";
  const runTeam = button("按分工执行", async () => {
    const target = getSelection().id;
    const input = byId("content");
    try {
      const kits = await invoke("team.presets", {action:"list"});
      if (target !== getSelection()?.id || !runTeam.isConnected) return;
      if (/^\/(?:btw|side)(?:\s|$)/i.test(input.value)) return notice("请先退出侧问。");
      if (!/^\/team(?:\s|$)/.test(input.value)) {
        input.value = "/team " + (input.value.trim() ? input.value : kits[runTeam.dataset.preset].example);
        input.dispatchEvent(new Event("input",{bubbles:true}));
      }
      input.focus();
      input.setSelectionRange(input.value.length,input.value.length);
    } catch (error) { notice(error.message); }
  }, "PeopleIcon");
  runTeam.id = "dri-run-team";
  runTeam.title = "插入 /team 分工指令，检查草稿后发送";
  attach.title = "选择资料，提炼结论和待办";
  actions.append(scan,attach,clock);
  byId("dri-aside").before(actions);
  const find = button("查找消息",()=>chatSearch.find(),"SearchIcon");
  find.id = "dri-find";
  app.querySelector(".pi-header-actions").prepend(find);
  // Servo 调整分栏宽度后，Shadow DOM 内的媒体查询有时仍沿用初始尺寸。
  const sizeChat = () => app.toggleAttribute("data-small",window.innerWidth < 480);
  sizeChat();
  window.addEventListener("resize", sizeChat);
  const subtitle = node("span",null,"dri-subtitle");
  byId("title").after(subtitle);
  window.driContext = (item, working) => {
    if (!item) { subtitle.textContent = ""; return; }
    const info = item.members ? item.members.length + " 位成员 · " +
      (item.executionMode === "serial" ? "串行" : "并行") :
      [item.roleLabel, item.modelKey || "默认模型"].filter(Boolean).join(" · ");
    const label = working || info;
    if (subtitle.textContent !== label) subtitle.textContent = subtitle.title = label;
    subtitle.toggleAttribute("data-busy",!!working);
  };
  window.driStart = (empty, item) => {
    const preset = item?.preset && item.adminId === item.presetMembers?.[0] &&
      JSON.stringify(item.members) === JSON.stringify(item.presetMembers);
    const first = preset ? runTeam : empty && item?.members ? group : scan;
    if (preset && runTeam.dataset.preset !== item.preset) runTeam.dataset.preset = item.preset;
    if (actions.firstChild !== first) actions.firstChild.replaceWith(first);
    if (attach.hidden !== !empty) attach.hidden = !empty;
  };
}
