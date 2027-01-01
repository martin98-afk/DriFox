// PI Bot 0.3.110 renderer, Apache-2.0. DriFox split-pane adaptation. See NOTICE.txt.
// 组装左右分栏。选中项、会话、草稿和回调只属于当前页面的 mount。
(() => {
  const {
    el, icon, menuVisible, createInteractionMotion, createListMotion, aboutContent, checkAttachmentBatch,
    releaseAttachmentDraft, createAttachmentComposer, attachmentCard, createMessageAttachments, toolRecord,
    isWorkingStatus, workingJobs, createWorkingStatus, createVoiceView, createVoice, createDictationView,
    createMicrophoneSettings, inkText, MAIN_LOOK, defaultColor, lookOf, clusterSeats, mark, avatarEditor,
    avatarTrigger, download
  } = DriBotControls;
  const {
    profileLook, applyPreferences, createFeatures
  } = DriBotSettings;
  const {
    applyChatColors, createChatSearch, createContextMenu, revealScrollThumb, insertQuote, userQuote,
    createTextQuote, recentEmoji, rememberEmoji, createChatShortcuts, createActiveRead, mentionSpans,
    markdown, createAppearanceSaver, createPreferenceSaver, createSettingsPickers, followHostTheme,
    createTranscriptNavigation, createOutbox, createReactions, createNewChat, createBotPage,
    createDrawerMotion, createFrameLayout, createDetailsResize, createLearning, createDetailsPreview,
    createQuestions, createViews, renderAside, attachAvatarMotion, activityLabel, memberWork,
    createMemberDock
  } = DriBotConversation;

  // settings-markup.mjs
  var copy = (label5, hint = "") => `<span class="bt-set-copy"><span class="bt-bs-label">${label5}</span>${hint ? `<span class="bt-set-hint">${hint}</span>` : ""}</span>`;
  var card = (title, body, id = "") => `<section class="bt-set-section"${id ? ` id="${id}"` : ""}><h3>${title}</h3><div class="bt-set-card">${body}</div></section>`;
  var row2 = (label5, control, hint = "", stack = false) => `<label class="bt-set-row bt-bs-row${stack ? " bt-bs-stack" : ""}">${copy(label5, hint)}${control}</label>`;
  var input2 = (id, label5, extra = "") => `<input id="${id}" class="bt-bs-input" aria-label="${label5}" ${extra}>`;
  var area = (id, label5, extra = "") => `<textarea id="${id}" class="bt-bs-input bt-bs-area" rows="4" aria-label="${label5}" ${extra}></textarea>`;
  var link2 = (id, label5, hint = "", danger = false) => `<button type="button" id="${id}" class="bt-set-row bt-bs-row${danger ? " bt-bs-danger" : ""}">${copy(label5, hint)}<span class="bt-chevron">›</span></button>`;
  var toggle = (id, label5, hint = "") => `<div class="bt-set-row bt-bs-row">${copy(label5, hint)}<button id="${id}" type="button" class="bt-switch" role="switch" aria-checked="false" aria-label="${label5}"><span class="bt-switch-knob"></span></button></div>`;
  var footer = (kind) => `<div class="bt-set-hint settings-save-status" id="${kind}-save-status" role="status"></div><footer id="${kind}-footer"><button type="button" data-close="${kind}-dialog">取消</button><button type="submit">创建</button></footer>`;
  var folder = (kind, label5) => row2("文件夹", input2(kind + "-work-dir", label5, 'list="work-directories" placeholder="使用当前 DriFox 工作区"'), "留空时使用 DriFox 当前工作区，没有工作区时使用 Bot 工作目录。", true);
  var botSettingsMarkup = `<dialog id="bot-dialog"><form id="bot-form"><div class="bt-bs">
  <div class="bt-bs-hero"><div id="avatar-anchor" class="bt-avatar-anchor"></div><div class="bt-bs-who"><span id="bs-name" class="bt-bs-name"></span><span id="bs-sub" class="bt-bs-sub"></span></div></div><input id="bot-id" type="hidden"><select id="bot-role" hidden><option value="Worker">执行成员</option><option value="Administrator">管理员</option></select><textarea id="bot-memory" hidden></textarea>
  ${card("个人资料", row2("名称", input2("bot-name", "名称", 'required maxlength="200"')) + row2("标签", input2("bot-role-label", "职责标签", 'maxlength="200" placeholder="研究、管理…"'), "可选，显示在名称下方。"))}
  ${card("模型", row2("模型", '<select id="bot-model" class="bt-bs-input" aria-label="模型"></select>') + row2("思考强度", '<select id="bot-thinking" class="bt-bs-input" aria-label="思考强度"><option value="off">关闭</option></select>'))}
  ${card("工作文件夹", folder("bot", "工作目录"))}
  ${card("隐私", toggle("bot-private", "私密 Bot", "阻止其他 Bot 通过 团队工具读取它的聊天和记忆；不能加入群聊或自动共享内容。请先设置独立工作目录。这是插件层隔离，文件、命令和 MCP 工具仍由 DriFox 权限控制。"), "bot-privacy-section")}
  ${card("指令", row2("这个 Bot 做什么", area("bot-instructions", "职责与操作要求", 'maxlength="16000" placeholder="这个 Bot 在团队中负责什么…"'), "它在团队中的职责，会作为系统提示的一部分。", true))}
  ${card("能力", link2("bot-tools", "工具与权限", "配置文件、终端、网页、提问和 MCP 工具。") + link2("bot-capabilities", "能力配置", "为这个 Bot 分配 Skill 与能力包。") + link2("bot-mcp", "MCP 授权", "独立授权本地连接器和工具。") + link2("bot-secrets", "密钥管理", "加密保存此 Bot 的凭据，支持加密迁移。"), "bot-abilities-section")}
  ${card("记忆", link2("memory-open", "长期记忆", '<span id="memory-count">管理记忆条目</span>'), "bot-memory-section")}
  ${card("任务", link2("bot-schedules", "自动化任务", "查看和管理发送给这个 Bot 的定时任务。"), "bot-tasks-section")}
  ${card("主机器人", toggle("bot-main", "主机器人", "可以管理团队、分派和汇总任务。") + row2("私聊执行方式", '<select id="bot-agent-mode" class="bt-bs-input" aria-label="主机器人私聊执行方式"><option value="planner">调用工具，按需分派</option><option value="agent">直接执行，不分派</option></select>', "两种方式都能使用已启用的工具。群聊按群设置运行。", true))}
  ${card("侧栏", toggle("bot-pinned", "置顶", "保持在其他会话上方。") + toggle("bot-hidden", "从侧栏隐藏", "仍然可以搜索到这个 Bot。"), "bot-sidebar-section")}
  ${card("管理", link2("bot-duplicate", "复制这个机器人", "复制职责与模型，使用新的记忆。") + link2("bot-delete", "删除机器人", "从团队中移除，对话将归档。", true), "bot-manage-section")}
  ${footer("bot")}
</div></form></dialog>`;
  var roomSettingsMarkup = `<dialog id="room-dialog"><form id="room-form"><div class="bt-bs">
  <div class="bt-bs-hero"><div id="room-avatar"></div><div class="bt-bs-who"><span id="rs-name" class="bt-bs-name"></span><span id="rs-sub" class="bt-bs-sub"></span></div></div><input id="room-id" type="hidden"><select id="room-admin" aria-label="管理员" hidden></select>
  ${card("个人资料", row2("名称", input2("room-name", "群聊名称", 'maxlength="200" placeholder="使用成员名称"'), "留空时使用群成员的名字。") + row2("公告", area("room-notice", "群公告", 'maxlength="16000" placeholder="所有成员发言前都会阅读的共同指令…"'), "每位成员在群里发言前都会阅读。", true))}
  ${card("谁来回复", '<div class="bt-set-row bt-bs-row bt-bs-stack"><div class="pi-segment" role="group" aria-label="普通消息回复方式"><button type="button" data-reply="admin">管理员主导</button><button type="button" data-reply="everyone">所有执行成员</button></div><span id="room-reply-hint" class="bt-set-hint"></span><select id="room-reply" hidden><option value="admin">管理员主导</option><option value="everyone">所有执行成员</option></select></div>')}
  ${card("工作文件夹", folder("room", "群聊工作目录"))}
  ${card("工具与权限", link2("room-tools", "成员工具", "每位成员使用自己的工具设置。面板右上角可统一开启免授权。"))}
  ${card("执行方式", row2("运行方式", '<select id="room-execution" class="bt-bs-input" aria-label="执行方式"><option value="parallel">并行 · 多 Bot 独立执行</option><option value="serial">串行 · 依次读取前面的结果</option></select>', "并行同时执行；串行等待前一位完成，再读取结果。", true))}
  ${card('成员 · <span id="room-member-count">0</span>', '<div id="room-members"></div><div id="room-add-picker" hidden></div><button type="button" id="room-add-member" class="bt-set-row bt-bs-row bt-gs-add">添加成员</button><div class="bt-set-row bt-gs-note"><span id="room-admin-hint" class="bt-set-hint"></span></div>')}
  ${card("侧栏", toggle("room-pinned", "置顶", "保持在其他会话上方。") + toggle("room-hidden", "从侧栏隐藏", "搜索仍然可以找到这个群聊。"), "room-sidebar-section")}
  ${card("管理", link2("room-delete", "删除群聊", "只移除这个群聊，机器人保留。", true), "room-manage-section")}
  ${footer("room")}
</div></form></dialog><datalist id="work-directories"></datalist></div>`;

  // sidebar-unread.mjs
  function sidebarUnread(list) {
    const button4 = el("button", "", "pi-sidebar-unread");
    button4.type = "button";
    button4.hidden = true;
    button4.append(icon("ArrowDownIcon"), el("span", "更多未读消息"));
    list.parentElement.append(button4);
    let frame = 0, closed = false, next = null;
    const update = () => {
      frame = 0;
      if (closed) return;
      const box2 = list.getBoundingClientRect();
      next = [...list.querySelectorAll("[data-id]")].find((row3) => row3.getClientRects().length && row3.querySelector(".bt-unread") && row3.getBoundingClientRect().top >= box2.bottom - 1);
      button4.hidden = !next || box2.height === 0;
    };
    const schedule = () => {
      if (!frame && !closed) frame = requestAnimationFrame(update);
    };
    button4.onclick = () => {
      if (next) list.scrollTo({ top: list.scrollTop + next.getBoundingClientRect().top - list.getBoundingClientRect().top - 12, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
    };
    list.addEventListener("scroll", schedule, { passive: true });
    const size = new ResizeObserver(schedule), changes = new MutationObserver(schedule);
    size.observe(list);
    changes.observe(list, { childList: true, subtree: true });
    schedule();
    return () => {
      closed = true;
      cancelAnimationFrame(frame);
      size.disconnect();
      changes.disconnect();
      list.removeEventListener("scroll", schedule);
      button4.remove();
    };
  }

  // sidebar-sections.mjs
  function createSidebarSections({ app, list, getState, row: row3, openRowMenu, save, onChange, notice: onNotice }) {
    let closed = false, dialog = null, drag = null, suppressClickUntil = 0, writes = Promise.resolve();
    const notice = (value) => {
      if (!closed) onNotice(value);
    };
    const pendingCollapse = /* @__PURE__ */ new Map();
    const config = () => getState().sidebarSections || { departments: [], groupsCollapsed: false };
    const menu = createContextMenu({ app, run: (action) => {
      if (action.type === "create") return editName(null, action.target);
      if (action.type === "rename") return editName(action.departmentId);
      return change(action.input, action.message);
    }, onError: (error) => notice(error.message || String(error)) });
    function receive(response) {
      const state = getState();
      state.sidebarSections = response.sidebarSections;
      const itemAt = (value) => (value.kind === "room" ? state.rooms : state.bots).find((item) => item.id === value.id);
      if (response.removedDepartmentId) {
        for (const item of [...state.bots, ...state.rooms]) if (item.departmentId === response.removedDepartmentId) {
          delete item.departmentId;
          delete item.sidebarOrder;
        }
      }
      if (response.placement) {
        const item = itemAt(response.placement);
        if (item) {
          if (response.placement.departmentId) item.departmentId = response.placement.departmentId;
          else delete item.departmentId;
          delete item.sidebarOrder;
        }
      }
      for (const value of response.order || []) {
        const item = itemAt(value);
        if (item) item.sidebarOrder = value.sidebarOrder;
      }
    }
    function change(input3, message) {
      const result = writes.catch(() => {
      }).then(async () => {
        const response = await save(input3);
        if (closed) return;
        receive(response);
        onChange();
        if (message) notice(message);
        return response;
      });
      writes = result.catch(() => {
      });
      return result;
    }
    function closeDialog() {
      if (dialog) {
        dialog.close();
        dialog.remove();
        dialog = null;
      }
    }
    function editName(departmentId = null, target) {
      if (window.driSide) return window.pluginBridge.invoke("drifox.action", {button:"department", departmentId, target});
      closeDialog();
      const department = config().departments.find((d) => d.id === departmentId);
      if (departmentId && !department) throw Error("这个部门已被删除。");
      const node = el("dialog", "", "pi-department-dialog"), form = el("form"), heading = el("h2", department ? "重命名部门" : "新建部门"), label5 = el("label", "部门名称"), input3 = el("input"), hint = el("p", target ? "创建后，会把当前会话移入这个部门。" : "可以把 Bot 和群聊移到部门里，方便分类查找。", "pi-department-hint"), status = el("p", "", "pi-department-status"), footer2 = el("footer"), cancel = el("button", "取消"), submit = el("button", department ? "保存" : "创建");
      input3.name = "department";
      input3.maxLength = 60;
      input3.required = true;
      input3.value = department?.name || "";
      input3.setAttribute("aria-label", "部门名称");
      submit.type = "submit";
      cancel.type = "button";
      heading.id = "pi-department-dialog-title";
      node.setAttribute("aria-labelledby", heading.id);
      status.setAttribute("role", "status");
      label5.append(input3);
      footer2.append(cancel, submit);
      form.append(heading, label5, hint, status, footer2);
      node.append(form);
      app.append(node);
      dialog = node;
      cancel.onclick = closeDialog;
      node.addEventListener("close", () => {
        node.remove();
        if (dialog === node) dialog = null;
      });
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (submit.disabled) return;
        submit.disabled = true;
        input3.disabled = true;
        status.textContent = "正在保存…";
        try {
          await change(department ? { action: "rename", departmentId, name: input3.value } : { action: "create", name: input3.value, ...target }, department ? "部门名称已更新。" : "部门已创建。");
          if (node.isConnected) closeDialog();
        } catch (error) {
          status.textContent = error.message || String(error);
        } finally {
          submit.disabled = false;
          input3.disabled = false;
        }
      };
      node.showModal();
      input3.focus();
      input3.select();
    }
    const entry = (label5, icon3, action, extra = {}) => ({ label: label5, icon: icon3, action, ...extra });
    function openMove(kind, id, source, x, y, keyboard = false) {
      const item = (kind === "room" ? getState().rooms : getState().bots).find((item2) => item2.id === id);
      if (!item) return;
      const target = { kind, id }, current = item.departmentId || null;
      menu.open({ x, y, source, keyboard, label: "移至部门", groups: [
        [entry((current === null ? "✓ " : "") + (kind === "room" ? "群组聊天（默认）" : "默认列表"), "FolderIcon", { input: { action: "move", ...target, departmentId: null }, message: "已移回默认分类。" }, { disabled: current === null })],
        config().departments.map((section3) => entry((section3.id === current ? "✓ " : "") + section3.name, "FolderIcon", { input: { action: "move", ...target, departmentId: section3.id }, message: "已移至“" + section3.name + "”。" }, { disabled: section3.id === current })),
        [entry("新建部门…", "PlusIcon", { type: "create", target })]
      ] });
    }
    function openSectionMenu(section3, source, x, y, keyboard = false) {
      menu.open({ x, y, source, keyboard, label: section3.name + " 部门操作", groups: [
        [entry("重命名部门", "PencilIcon", { type: "rename", departmentId: section3.id }), entry("新建部门…", "PlusIcon", { type: "create" })],
        [entry("删除部门（保留会话）", "TrashIcon", { input: { action: "remove", departmentId: section3.id }, message: "部门已删除，会话已移回默认分类。" }, { danger: true })]
      ] });
    }
    function collapsed(id) {
      return pendingCollapse.get(id)?.value ?? (id === null ? config().groupsCollapsed : config().departments.find((d) => d.id === id)?.collapsed) ?? false;
    }
    function toggle2(id) {
      const pending = { value: !collapsed(id) };
      pendingCollapse.set(id, pending);
      onChange();
      change({ action: "collapse", departmentId: id, collapsed: pending.value }).catch((error) => notice("分类折叠未保存：" + error.message)).finally(() => {
        if (pendingCollapse.get(id) === pending) pendingCollapse.delete(id);
        if (!closed) onChange();
      });
    }
    function clearDrop() {
      for (const node of list.querySelectorAll("[data-drop]")) delete node.dataset.drop;
    }
    function endDrag() {
      const active2 = Boolean(drag);
      drag = null;
      clearDrop();
      for (const node of list.querySelectorAll("[data-dragging]")) delete node.dataset.dragging;
      if (active2 && !closed) onChange();
    }
    const dropError = (error) => notice("没有移动会话：" + error.message);
    function decorateRow(entry2) {
      const node = row3(entry2.kind, entry2.item), wrap = el("div", "", "pi-sidebar-row-wrap"), more = el("button", "", "pi-row-menu");
      more.type = "button";
      more.draggable = false;
      more.setAttribute("aria-label", entry2.item.name + " 操作");
      more.title = "更多操作";
      more.append(icon("DotsIcon"));
      wrap.append(node, more);
      more.onclick = () => {
        menu.close();
        const rect = more.getBoundingClientRect();
        openRowMenu(entry2.kind, entry2.item.id, more, rect.left, rect.bottom, true);
      };
      more.addEventListener("dragstart", (event) => event.preventDefault());
      if (entry2.kind === "bot" && entry2.item.role === "Administrator") return wrap;
      node.draggable = true;
      node.addEventListener("dragstart", (event) => {
        if (!event.dataTransfer) return;
        menu.close();
        drag = { kind: entry2.kind, id: entry2.item.id };
        node.dataset.dragging = "";
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("application/x-pi-bot-sidebar", entry2.kind + ":" + entry2.item.id);
      });
      node.addEventListener("dragend", endDrag);
      node.addEventListener("dragover", (event) => {
        if (!drag || drag.id === entry2.item.id && drag.kind === entry2.kind) return;
        event.preventDefault();
        event.stopPropagation();
        event.dataTransfer.dropEffect = "move";
        clearDrop();
        node.dataset.drop = event.clientY < node.getBoundingClientRect().top + node.offsetHeight / 2 ? "before" : "after";
      });
      node.addEventListener("drop", (event) => {
        if (!drag || !node.dataset.drop) return;
        event.preventDefault();
        event.stopPropagation();
        const input3 = { action: "reorder", ...drag, targetKind: entry2.kind, targetId: entry2.item.id, after: node.dataset.drop === "after" };
        suppressClickUntil = Date.now() + 250;
        endDrag();
        change(input3, "排序已保存。").catch(dropError);
      });
      return wrap;
    }
    function section2(name, id, entries, custom) {
      const wrap = el("section", "", "pi-sidebar-section"), header = el("div", "", "pi-section-header"), button4 = el("button", "", "pi-section-toggle"), count = el("span", String(entries.length), "pi-section-count"), body = el("div", "", "pi-section-rows"), isCollapsed = collapsed(id);
      wrap.dataset.sectionKey = id || "groups";
      wrap.toggleAttribute("data-collapsed", isCollapsed);
      button4.type = "button";
      button4.setAttribute("aria-label", (isCollapsed ? "展开" : "收起") + name);
      button4.setAttribute("aria-expanded", String(!isCollapsed));
      button4.append(icon("ChevronRightIcon"), el("span", name, "pi-section-name"), count);
      button4.onclick = () => toggle2(id);
      const unread = entries.filter((entry2) => entry2.item.unread).length;
      if (unread) {
        const dot = el("span", "", "pi-section-unread");
        dot.title = unread + " 个会话未读";
        button4.append(dot);
      }
      header.append(button4);
      if (custom) {
        const more = el("button", "", "pi-section-more");
        more.type = "button";
        more.setAttribute("aria-label", name + " 部门操作");
        more.append(icon("DotsIcon"));
        more.onclick = () => {
          const rect = more.getBoundingClientRect();
          openSectionMenu(custom, more, rect.left, rect.bottom, true);
        };
        header.append(more);
        header.oncontextmenu = (event) => {
          event.preventDefault();
          openSectionMenu(custom, button4, event.clientX, event.clientY);
        };
      }
      header.addEventListener("dragover", (event) => {
        if (!drag) return;
        if (id === null && drag.kind !== "room") return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        clearDrop();
        header.dataset.drop = "into";
      });
      header.addEventListener("drop", (event) => {
        if (!drag || header.dataset.drop !== "into") return;
        event.preventDefault();
        const input3 = { action: "move", ...drag, departmentId: id };
        suppressClickUntil = Date.now() + 250;
        endDrag();
        change(input3, "已移动到“" + name + "”。").catch(dropError);
      });
      body.append(...entries.map(decorateRow));
      if (!entries.length && custom) body.append(el("p", "右键会话 → 移至部门，也可直接拖到这里", "pi-section-empty"));
      wrap.append(header, body);
      list.append(wrap);
    }
    // 折叠状态只改分区自身的属性：重建行会换掉头像节点，上层浮动的管理员头像会闪一下。
    function collapseSignature(query = "") {
      const flag = (id) => (!query && collapsed(id) ? 1 : 0);
      return [flag(null), ...config().departments.map((d) => d.id + ":" + flag(d.id))].join(",");
    }
    function applyCollapsed(query = "") {
      if (closed) return;
      for (const wrap of list.querySelectorAll(".pi-sidebar-section")) {
        const key = wrap.dataset.sectionKey || "groups", isCollapsed = !query && collapsed(key === "groups" ? null : key);
        if (wrap.hasAttribute("data-collapsed") !== isCollapsed) wrap.toggleAttribute("data-collapsed", isCollapsed);
        const toggle3 = wrap.querySelector(".pi-section-toggle");
        if (!toggle3) continue;
        const next = (isCollapsed ? "展开" : "收起") + (wrap.querySelector(".pi-section-name")?.textContent || "");
        if (toggle3.getAttribute("aria-expanded") !== String(!isCollapsed)) toggle3.setAttribute("aria-expanded", String(!isCollapsed));
        if (toggle3.getAttribute("aria-label") !== next) toggle3.setAttribute("aria-label", next);
      }
    }
    function render(entries, { query = "" }) {
      const departments = config().departments, known = new Set(departments.map((d) => d.id));
      const unassigned = entries.filter((entry2) => !known.has(entry2.item.departmentId));
      for (const entry2 of unassigned.filter((entry3) => entry3.kind === "bot")) list.append(decorateRow(entry2));
      const rooms = unassigned.filter((entry2) => entry2.kind === "room");
      if (rooms.length) section2("群组聊天", null, rooms);
      for (const department of departments) {
        const items = entries.filter((entry2) => entry2.item.departmentId === department.id);
        if (query && !items.length) continue;
        section2(department.name, department.id, items, department);
      }
      applyCollapsed(query);
    }
    const preventDragClick = (event) => {
      if (Date.now() < suppressClickUntil) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    };
    list.addEventListener("click", preventDragClick, true);
    return { render, applyCollapsed, collapseSignature, openMove, dragging: () => Boolean(drag), reveal(kind, id) {
      const item = (kind === "room" ? getState().rooms : getState().bots).find((item2) => item2.id === id);
      if (!item || kind === "bot" && item.role === "Administrator") return;
      const sectionId = item.departmentId || null;
      if ((sectionId || kind === "room") && collapsed(sectionId)) toggle2(sectionId);
    }, editName, newDepartment: () => editName(), closeMenu: () => menu.close(), dispose() {
      closed = true;
      endDrag();
      menu.dispose();
      closeDialog();
      list.removeEventListener("click", preventDragClick, true);
    } };
  }

  // sidebar-order.mjs
  function compareSidebarEntries(a, b) {
    return Number(Boolean(b.item.pinned)) - Number(Boolean(a.item.pinned)) || (a.item.sidebarOrder ?? Number.MAX_SAFE_INTEGER) - (b.item.sidebarOrder ?? Number.MAX_SAFE_INTEGER) || String(b.item.log?.at(-1)?.at || b.item.chat?.at(-1)?.at || "").localeCompare(String(a.item.log?.at(-1)?.at || a.item.chat?.at(-1)?.at || ""));
  }

  // native-ownership.mjs
  function nativeTargets(state) {
    const targets = (state.jobs || []).filter((j) => ["launching", "running", "waiting"].includes(j.status) && j.sessionId);
    for (const room of state.rooms || []) {
      const c = room.planningClaim;
      if (room.planning && c && ["submitting", "accepted"].includes(c.status)) targets.push({ ...c, id: "planning:" + c.planningId, botId: room.adminId, roomId: room.id, status: c.turnId ? "running" : "launching", planning: true });
    }
    for (const bot of state.bots || []) {
      const c = bot.privatePlanningClaim;
      if (bot.planning && c && ["submitting", "accepted"].includes(c.status)) targets.push({ ...c, id: "planning:" + c.planningId, botId: bot.id, status: c.turnId ? "running" : "launching", planning: true });
    }
    return targets;
  }
  function nativeOwners(state) {
    const owners = /* @__PURE__ */ new Map(), ambiguous = /* @__PURE__ */ new Set();
    const add = (sessionId, owner) => {
      if (!sessionId) return;
      const old = owners.get(sessionId);
      if (old && (old.botId !== owner.botId || old.roomId !== owner.roomId)) ambiguous.add(sessionId);
      else owners.set(sessionId, owner);
    };
    for (const bot of state.bots || []) for (const [scope, sessionId] of Object.entries(bot.sessions || {})) {
      if (scope === "private") add(sessionId, { botId: bot.id });
      else if ((state.rooms || []).some((r) => r.id === scope && r.members.includes(bot.id))) add(sessionId, { botId: bot.id, roomId: scope });
    }
    for (const target of nativeTargets(state)) add(target.sessionId, { botId: target.botId, roomId: target.roomId });
    for (const sessionId of ambiguous) owners.delete(sessionId);
    return owners;
  }

  // live-responses.mjs
  function createLiveResponses({ getState, onChange, onEnded = () => {
  }, hasPending = () => false, source = globalThis.piDesktop, now = () => Date.now() }) {
    const turns = /* @__PURE__ */ new Map();
    let off, frame = 0, closed = false, lastSync = 0;
    const notify = () => {
      if (!frame && !closed) frame = setTimeout(() => {
        frame = 0;
        if (!closed) onChange();
      }, 40);
    };
    const key = (session, turn) => session + "\0" + turn;
    function receive(envelope) {
      const { sessionId, event, parentToolCallId } = envelope || {};
      let turnId = envelope?.turnId;
      if (closed || parentToolCallId || typeof sessionId !== "string" || !event) return;
      const state = getState(), jobs = nativeTargets(state);
      if (typeof turnId !== "string") {
        const candidates = jobs.filter((j) => j.sessionId === sessionId && j.turnId);
        if (candidates.length !== 1) return;
        const candidate = candidates[0];
        if (!Number.isFinite(envelope.ts) || envelope.ts < Date.parse(candidate.startedAt || candidate.at || "")) return;
        turnId = candidate.turnId;
      }
      const job = jobs.find((j) => j.sessionId === sessionId && j.turnId === turnId);
      const ended = (state.jobs || []).find((j) => j.sessionId === sessionId && j.turnId === turnId && !["launching", "running", "waiting"].includes(j.status));
      if (ended && !job) return;
      if (job && !["launching", "running", "waiting"].includes(job.status)) return;
      const owned = job || (state.bots || []).some((b) => Object.values(b.sessions || {}).includes(sessionId));
      if (!owned && !hasPending() && !jobs.some((j) => ["queued", "launching"].includes(j.status))) return;
      const id = key(sessionId, turnId);
      let turn = turns.get(id);
      if (!turn) {
        turn = { messages: /* @__PURE__ */ new Map(), at: now() };
        turns.set(id, turn);
      }
      turn.at = now();
      for (const [k, value] of turns) if (now() - value.at > 12e4 && !jobs.some((j) => key(j.sessionId, j.turnId) === k && ["launching", "running", "waiting"].includes(j.status))) turns.delete(k);
      if (["message_start", "message_update", "message_end"].includes(event.type)) {
        const msg = event.message;
        if (!msg || msg.role !== "assistant" || msg.parentToolCallId || typeof msg.id !== "string") return;
        const replaced = event.type === "message_end" && event.replacesMessageId;
        if (replaced && replaced !== msg.id && turn.messages.has(replaced)) {
          turn.messages = new Map([...turn.messages].filter(([id2]) => id2 !== msg.id).map(([id2, text2]) => [id2 === replaced ? msg.id : id2, text2]));
        }
        const previous = turn.messages.get(msg.id) ?? (event.stream === "delta" ? typeof msg.content === "string" ? msg.content : "" : "");
        let text = event.type === "message_update" && event.stream === "delta" ? event.resetText ? event.deltaText || "" : previous + (event.deltaText || "") : typeof msg.content === "string" ? msg.content : Array.isArray(msg.content) ? msg.content.filter((b) => b.type === "text").map((b) => b.text || "").join("\n") : previous;
        if (typeof text !== "string") return;
        turn.messages.set(msg.id, text);
        if (text !== previous) notify();
      }
      if (["turn_end", "agent_end", "asktool_request", "status"].includes(event.type)) {
        if (owned) onEnded();
      }
      if (!owned && now() - lastSync > 500) {
        lastSync = now();
        onEnded();
      }
    }
    try {
      const channel = source?.channels?.event?.agentMessage;
      if (channel && typeof source.on === "function") off = source.on(channel, receive);
    } catch {
    }
    return {
      receive,
      progress(job) {
        if (!["launching", "running", "waiting"].includes(job.status)) return "";
        const value = turns.get(key(job.sessionId, job.turnId));
        if (!value) return "";
        return [...value.messages.values()].join("\n").replace(/<tool_call>[\s\S]*?(?:<\/tool_call>|$)/g, "").replace(/<function=[\w.-]+>[\s\S]*?(?:<\/function>|$)/g, "").trim();
      },
      planning(claim) {
        if (!claim || !["submitting", "accepted"].includes(claim.status)) return "";
        const value = turns.get(key(claim.sessionId, claim.turnId));
        const text = value ? [...value.messages.values()].join("\n") : "";
        const match = text.match(/"reply"\s*:\s*"((?:\\.|[^"\\])*)/);
        if (!match) return "";
        try {
          return JSON.parse('"' + match[1].replace(/[\u0000-\u001f]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0")) + '"');
        } catch {
          return "";
        }
      },
      reconcile() {
        const jobs = nativeTargets(getState());
        for (const [id, turn] of turns) {
          const job = jobs.find((j) => key(j.sessionId, j.turnId) === id);
          if (job ? !["launching", "running", "waiting"].includes(job.status) : now() - turn.at > 12e4) turns.delete(id);
        }
      },
      close() {
        closed = true;
        clearTimeout(frame);
        off?.();
        turns.clear();
      }
    };
  }

  // native-questions.mjs
  function createNativeQuestions({ getState, getSelection = () => null, onChange, onError = () => {
  }, source = globalThis.piDesktop, intervalMs = 1500 }) {
    const entries = /* @__PURE__ */ new Map(), inflight = /* @__PURE__ */ new Set();
    let closed = false, timer, off;
    const channels = source?.channels;
    const available = typeof source?.invoke === "function" && channels?.invoke?.pendingInteractive && channels?.invoke?.askToolResolve;
    const key = (r) => r.sessionId + "\0" + r.requestId;
    function receive(request) {
      const owner = nativeOwners(getState()).get(request?.sessionId);
      if (!owner || typeof request.requestId !== "string" || !Array.isArray(request.questions) || !request.questions.length) return;
      const id = key(request), old = entries.get(id);
      if (old) return;
      const entry = { request: structuredClone(request), owner, answers: [], at: (/* @__PURE__ */ new Date()).toISOString(), status: "pending" };
      entries.set(id, entry);
      onChange();
    }
    async function sync() {
      if (closed || !available) return;
      const state = getState(), owners = nativeOwners(state), selected2 = getSelection();
      const sessions = new Set(nativeTargets(state).map((t) => t.sessionId));
      for (const [id, owner] of owners) if (selected2 && (selected2.kind === "room" ? owner.roomId === selected2.id : !owner.roomId && owner.botId === selected2.id)) sessions.add(id);
      for (const [id, entry] of entries) if (!owners.has(entry.request.sessionId)) {
        entries.delete(id);
        onChange();
      }
      await Promise.allSettled([...sessions].filter((id) => owners.has(id) && !inflight.has(id)).map(async (sessionId) => {
        inflight.add(sessionId);
        const baseline = [...entries].filter(([, e]) => e.request.sessionId === sessionId && !e.sending).map(([id]) => id);
        try {
          const result = await source.invoke(channels.invoke.pendingInteractive, { sessionId });
          if (closed || !nativeOwners(getState()).has(sessionId)) return;
          const requests = (result?.asks || []).filter((r) => r.sessionId === sessionId), ids = new Set(requests.map(key));
          for (const id of baseline) if (!ids.has(id)) {
            entries.delete(id);
            onChange();
          }
          requests.forEach(receive);
        } finally {
          inflight.delete(sessionId);
        }
      }));
    }
    function list() {
      const owners = nativeOwners(getState());
      return [...entries].filter(([, e]) => owners.has(e.request.sessionId)).flatMap(([id, e]) => e.request.questions.map((q, index) => ({
        id: "native:" + id + ":" + index,
        native: true,
        nativeRequest: id,
        nativeIndex: index,
        ...e.owner,
        text: String(q.question || ""),
        options: (q.options || []).map((o) => typeof o === "string" ? { label: o } : o).filter((o) => o?.label),
        multiSelect: q.multiSelect === true,
        allowCustom: true,
        at: e.at,
        detail: e.request.questions.length > 1 ? "问题 " + (index + 1) + " / " + e.request.questions.length + " · 回答全部问题后继续原任务" : "回答后继续原任务",
        status: e.status === "pending" ? index in e.answers ? e.answers[index] === null ? "dismissed" : "answered" : "pending" : e.status,
        selected: e.answers[index] || [],
        answer: e.answers[index]?.join("\n") || ""
      })));
    }
    async function answer(input3) {
      const card2 = list().find((q) => q.id === input3.id);
      if (!card2) throw Error("提问已结束，请刷新会话。");
      const entry = entries.get(card2.nativeRequest), owner = nativeOwners(getState()).get(entry.request.sessionId);
      if (!owner || entry.sending || entry.status !== "pending") throw Error("提问已处理或正在提交。");
      const previous = entry.answers.slice();
      if (input3.rejectRequest === true) entry.answers = entry.request.questions.map(() => null);
      else if (input3.dismissed === true) entry.answers[card2.nativeIndex] = null;
      else {
        const selected2 = [...new Set(input3.selected || [])], custom = String(input3.custom ?? input3.text ?? "").trim();
        if (selected2.some((label5) => !card2.options.some((o) => o.label === label5)) || !card2.multiSelect && selected2.length > 1) throw Error("无效的问题选项。");
        const values = [...selected2, ...custom ? [custom] : []];
        if (!values.length || values.join("\n").length > 8e3) throw Error("请先选择选项或填写回答。");
        entry.answers[card2.nativeIndex] = values;
      }
      if (!entry.request.questions.every((_, i) => i in entry.answers)) {
        onChange();
        return;
      }
      entry.sending = true;
      try {
        await source.invoke(channels.invoke.askToolResolve, { sessionId: entry.request.sessionId, requestId: entry.request.requestId, answers: entry.answers });
        if (closed) return;
        entry.status = entry.answers.every((a) => a === null) ? "dismissed" : "answered";
        onChange();
      } catch (error) {
        entry.answers = previous;
        onChange();
        throw error;
      } finally {
        entry.sending = false;
      }
    }
    if (available) {
      const channel = channels.event?.agentMessage;
      if (channel && typeof source.on === "function") off = source.on(channel, (envelope) => {
        if (!closed && !envelope?.parentToolCallId && envelope?.event?.type === "asktool_request" && envelope.event.request?.sessionId === envelope.sessionId) receive(envelope.event.request);
      });
      timer = setInterval(() => void sync().catch(onError), intervalMs);
    }
    return { list, answer, sync, receive, close() {
      closed = true;
      clearInterval(timer);
      off?.();
      entries.clear();
    } };
  }

  // state-sync.mjs
  function createStateSync() {
    let cursor, state;
    return {
      request() {
        return { sync: true, cursor };
      },
      receive(response) {
        if (response.state) state = response.state;
        else {
          if (!state) throw Error("会话同步中，请稍后重试。");
          state = { ...state, ...response.patch };
          for (const [key, change] of Object.entries(response.lists || {})) {
            const rows = new Map((state[key] || []).map((row3) => [row3.id, row3]));
            for (const row3 of change.upsert) rows.set(row3.id, row3);
            for (const delta of change.update || []) {
              const row3 = { ...rows.get(delta.id), ...delta.set };
              for (const key2 of delta.removed || []) delete row3[key2];
              rows.set(delta.id, row3);
            }
            state[key] = change.ids.map((id) => rows.get(id));
            if (state[key].some((row3) => !row3)) {
              cursor = void 0;
              throw Error("会话同步中，请稍后重试。");
            }
          }
          for (const key of response.removed || []) delete state[key];
        }
        cursor = response.cursor;
        return structuredClone(state);
      }
    };
  }

  // memory-notice.mjs
  function createMemoryNotice({ onChange, now = () => Date.now() }) {
    let initialized = false, timer, closed = false;
    const entries = /* @__PURE__ */ new Map();
    return {
      update(news = {}) {
        for (const [id, entry] of Object.entries(news)) if (entries.get(id)?.at !== entry.at) entries.set(id, { ...entry, seen: initialized ? now() : 0 });
        for (const id of entries.keys()) if (!Object.hasOwn(news, id)) entries.delete(id);
        initialized = true;
      },
      latest(ids) {
        const newest = ids.map((id) => ({ id, ...entries.get(id) })).filter((e) => e.seen > 0 && now() - e.seen < 3200).sort((a, b) => b.seen - a.seen)[0];
        clearTimeout(timer);
        if (newest && !closed) timer = setTimeout(() => {
          if (!closed) onChange();
        }, Math.max(1, newest.seen + 3200 - now()));
        return newest;
      },
      close() {
        closed = true;
        clearTimeout(timer);
        entries.clear();
      }
    };
  }

  // text-selection.mjs
  function preserveTextSelection(transcript) {
    const root = transcript.getRootNode(), selection = root.getSelection?.() || window.getSelection();
    if (!selection || selection.isCollapsed) return () => {
    };
    function point(node, offset) {
      if (!transcript.contains(node)) return null;
      const line = (node.nodeType === 1 ? node : node.parentElement)?.closest("[data-line-id]");
      if (!line) return null;
      const range = document.createRange();
      range.selectNodeContents(line);
      range.setEnd(node, offset);
      return { id: line.dataset.lineId, offset: range.toString().length };
    }
    const anchor = point(selection.anchorNode, selection.anchorOffset), focus = point(selection.focusNode, selection.focusOffset), text = selection.toString();
    if (!anchor || !focus) return () => {
    };
    function resolve2(point2) {
      const line = [...transcript.querySelectorAll("[data-line-id]")].find((node2) => node2.dataset.lineId === point2.id);
      if (!line) return null;
      const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
      let remaining = point2.offset, node;
      while (node = walker.nextNode()) {
        if (remaining <= node.length) return { node, offset: remaining };
        remaining -= node.length;
      }
      return null;
    }
    return () => {
      const a = resolve2(anchor), b = resolve2(focus);
      if (!a || !b) return;
      const range = document.createRange(), forward = anchor.id === focus.id ? anchor.offset <= focus.offset : Boolean(a.node.compareDocumentPosition(b.node) & Node.DOCUMENT_POSITION_FOLLOWING);
      const start = forward ? a : b, end = forward ? b : a;
      range.setStart(start.node, start.offset);
      range.setEnd(end.node, end.offset);
      if (range.toString() === text) selection.setBaseAndExtent(a.node, a.offset, b.node, b.offset);
    };
  }

  // message-time.mjs
  function messageTime(value) {
    if (value === void 0 || value === null || value === "") return null;
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return null;
    return { iso: date.toISOString(), label: date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }), full: date.toLocaleString("zh-CN") };
  }
  function replyDuration(value) {
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "";
    const seconds = Math.floor(value / 1e3);
    if (seconds < 1) return "<1 秒";
    return seconds < 60 ? seconds + " 秒" : Math.floor(seconds / 60) + " 分" + (seconds % 60 ? " " + seconds % 60 + " 秒" : "");
  }
  function stampMessages(transcript, lines) {
    const rows = new Map([...transcript.querySelectorAll("[data-line-id]")].map((node) => [node.dataset.lineId, node]));
    for (const line of lines) {
      const row3 = rows.get(line.id);
      if (!row3 || row3.classList.contains("dri-system")) continue;
      const time = line.progress ? null : messageTime(line.at), duration = !line.progress && line.who !== "User" ? replyDuration(line.durationMs) : "";
      let meta = row3.querySelector(".pi-message-meta"), took = row3.querySelector(".pi-message-duration");
      if (time) {
        if (!meta) {
          meta = el("span", "", "pi-message-meta");
          meta.append(el("time"));
        }
        const clock = meta.querySelector("time");
        if (clock.dateTime !== time.iso) {
          clock.textContent = time.label;
          clock.dateTime = time.iso;
          clock.title = time.full;
        }
        const target = row3.querySelector(".bt-tools") || row3;
        if (meta.parentElement !== target) target.append(meta);
      } else meta?.remove();
      if (duration) {
        if (!took) {
          took = el("span", "", "pi-message-duration");
          took.title = "从开始处理到本次回复结束";
          (row3.querySelector(".bt-group-name") || row3).append(took);
        }
        const label5 = "耗时 " + duration;
        if (took.textContent !== label5) took.textContent = label5;
      } else took?.remove();
    }
  }

  // app.mjs
  var statuses = { queued: "等待本成员", launching: "启动中", running: "执行中", waiting: "待工具审批", waiting_teammates: "等待队友交回", completed: "已结束", not_started: "未执行", needs_review: "待检查", error: "失败", aborted: "已中断", interrupted: "启动被中断" };
  function readable(value) {
    try {
      const parsed = JSON.parse(value);
      if (typeof parsed.reply === "string") return parsed.reply;
    } catch {
    }
    return value;
  }
  function avatar(bot, size = 36, working = false, live = true, options = {}) {
    const span = mark(lookOf(bot), size, live, { id: bot?.id || "", ...options });
    if (working) span.dataset.state = typeof working === "string" ? working : "working";
    // 历史消息和候选列表用悬停反馈，避免同一个助手在长对话里重复播放上百个动画。
    if (!live && bot?.id) span.dataset.botHover = "";
    return span;
  }
  var markup = [
    '<div class="pi-bot-app"><aside class="sidebar"><div class="bt-side-top"><button id="sidebar-hide" class="bt-round" title="收起侧栏" aria-label="收起侧栏"></button><span class="bt-brand" id="brand"><span style="font-weight:600;font-size:14px">Bot</span></span><button id="search-toggle" class="bt-round" title="搜索会话" aria-label="搜索会话"></button><button id="new" class="bt-round" title="新建" aria-label="新建"></button></div><div id="new-menu" class="bt-menu" role="menu" hidden><button id="add-bot" role="menuitem"><span class="bt-menu-label">创建机器人</span></button><button id="add-room" role="menuitem"><span class="bt-menu-label">创建群聊</span></button></div><label class="sidebar-search" id="search-wrap" hidden><input id="search" placeholder="搜索机器人和群聊" aria-label="搜索机器人和群聊"></label><div class="bt-side"><div class="bt-list" id="list" aria-label="机器人和群聊"></div><div id="settings-menu" class="bt-menu bt-menu-up bt-account-menu" role="menu" aria-label="设置" hidden><button id="usage-item" class="bt-menu-item" role="menuitem"></button><button id="connectors-item" class="bt-menu-item" role="menuitem"></button><button id="automation-item" class="bt-menu-item" role="menuitem"></button><button id="bot-settings-item" class="bt-menu-item" role="menuitem"></button><button id="general-item" class="bt-menu-item" role="menuitem">外观与记忆设置</button><button id="history-item" class="bt-menu-item" role="menuitem">搜索聊天记录</button><button id="capabilities-item" class="bt-menu-item" role="menuitem">能力库</button><button id="recovery-item" class="bt-menu-item" role="menuitem">任务恢复中心</button><button id="secrets-item" class="bt-menu-item" role="menuitem">Bot 密钥管理</button><button id="backup-item" class="bt-menu-item" role="menuitem">备份与恢复</button><button id="extensions-item" class="bt-menu-item" role="menuitem">扩展功能</button><button id="about-item" class="bt-menu-item" role="menuitem">关于 DriFox Bot</button></div><div class="bt-side-foot"><button id="account" class="bt-round" title="设置" aria-label="设置"></button><button id="native" class="bt-return" title="连接插件"><span>连接插件</span></button></div></div></aside>',
    '<section class="conversation"><header class="conversation-header"><button id="sidebar-show" class="bt-round pi-sidebar-show" aria-label="展开侧栏" title="展开侧栏" hidden></button><div class="bt-head"><button id="title" class="bt-pill" aria-label="查看会话详情" aria-expanded="false"></button></div><div class="pi-header-actions" role="group" aria-label="聊天工具"></div></header><div id="permission-context" class="pi-permission-context" role="status" hidden></div><div id="chat" class="chat"><div id="transcript" class="transcript" aria-live="polite"></div></div><div class="composer-wrap"><form id="send" class="composer" data-composer-card><button type="button" id="plus" class="bt-plus" aria-label="添加" title="添加" aria-expanded="false"></button><div id="attachments-draft" class="attachments-draft" hidden></div><textarea id="content" placeholder="发送消息" aria-label="消息" required rows="1"></textarea><button type="button" id="dictate" class="bt-round pi-composer-voice bt-mic" aria-label="语音输入" title="语音输入"></button><button type="button" id="continuous-voice" class="bt-round pi-composer-voice pi-call-button bt-voice" aria-label="语音对话" title="语音对话"></button><button type="submit" class="send-button _primary" id="submit" disabled aria-label="发送消息"></button></form><div class="bt-menu bt-menu-up bt-plus-menu" id="plus-menu" role="menu" aria-label="添加" hidden><button id="attach" role="menuitem"><span class="bt-menu-label">添加文件</span></button><button id="reference" role="menuitem"><span class="bt-menu-label">引用对话</span></button><button id="schedule" role="menuitem"><span class="bt-menu-label">定时任务</span></button></div></div><aside class="details-drawer bt-panel-view" id="details-drawer" hidden><div class="bt-drawer-top" id="detail-top"><button id="share" class="bt-round" title="复制会话" aria-label="复制会话"></button><button id="edit" class="bt-round" title="编辑会话" aria-label="编辑会话" data-info-row="settings"></button><button id="close-details" class="bt-round" aria-label="关闭详情"></button></div><div class="bt-drawer-id" id="detail-id"></div><div id="detail-tabs" class="bt-tabs"></div><div class="bt-drawer-body" id="detail-body"></div><div id="settings-body" class="bt-drawer-body bt-set-body" hidden></div></aside><aside class="task-drawer" id="task-drawer" hidden><div class="bt-drawer-top"><button id="close-tasks" class="bt-round" aria-label="关闭任务"></button></div><h2>执行任务</h2><div id="jobs"></div></aside></section>',
    '<div id="notice" class="notice" role="status" hidden><span id="notice-text"></span><button id="dismiss" aria-label="关闭提示"></button></div>',
    botSettingsMarkup,
    '<dialog id="memory-dialog"><form method="dialog" class="memory-form"><header><button id="memory-close" type="button" aria-label="返回设置"></button><h2>长期记忆</h2></header><div id="memory-list"></div><textarea id="memory-new" placeholder="告诉机器人要长期记住什么…" aria-label="新增记忆"></textarea><footer><button type="button" id="memory-add">添加记忆</button><button value="cancel">关闭</button></footer></form></dialog>',
    roomSettingsMarkup
  ].join("");
  async function mount(target, invoke, onNative) {
    const shadow = target.attachShadow({ mode: "open" });
    const styles = [];
    for (const file of ["upstream/style.css", "upstream/settings-pages.css", "style.css"]) {
      const link3 = document.createElement("link");
      link3.rel = "stylesheet";
      link3.href = new URL(file, document.baseURI).href;
      styles.push(new Promise((resolve2) => {
        link3.onload = resolve2;
        link3.onerror = resolve2;
      }));
      shadow.append(link3);
    }
    const container = el("div");
    container.style.cssText = "height:100%;visibility:hidden";
    container.innerHTML = markup;
    shadow.append(container);
    Promise.all(styles).then(() => {
      container.style.visibility = "";
    });
    const $ = (id) => shadow.getElementById(id), app = container.firstElementChild, stopAvatarMotion = attachAvatarMotion(app), interactionMotion = createInteractionMotion(app), listMotion = createListMotion($("list"));
    const startup = el("div", "", "pi-startup");
    startup.setAttribute("role", "status");
    startup.innerHTML = '<span class="pi-startup-dot" aria-hidden="true"></span><span>正在载入机器人与会话…</span>';
    app.append(startup);
    app.setAttribute("aria-busy", "true");
    app.querySelector(".bt-side-top").setAttribute("aria-label", "DriFox Bot 顶栏");
    const splitter = document.createElement("div");
    splitter.className = "pi-bot-splitter";
    splitter.setAttribute("role", "separator");
    splitter.setAttribute("aria-label", "调整侧栏宽度");
    app.append(splitter);
    let frameLayoutUI;
    let editing = false, settingsRequest = false, settingsFormKind = null;
    const expandedDetails = /* @__PURE__ */ new Set(), openRoomAbout = /* @__PURE__ */ new Set();
    let transcriptSelection = "";
    let streamShape = "";
    const beginTranscript = window.driTranscript($("transcript"));
    let state = { bots: [], rooms: [], jobs: [] }, selected2 = null, refreshing = null, closed = false, chatKey = "", animationSelection = "", seenLines = /* @__PURE__ */ new Set(), listKey = "", collapseKey = "", titleKey = "", chosenAvatar = "", booting = true;
    try {
      selected2 = JSON.parse(localStorage.getItem("pi-bot.selection") || "null");
    } catch {
    }
    const showHostNotice = (event) => notice(event.detail);
    target.addEventListener("pi-bot:notice", showHostNotice);
    const touchTools = (event) => {
      if (event.pointerType !== "touch") return;
      const row4 = event.target.closest(".bt-group-msg,.bt-urow");
      if (!row4 || event.target.closest("button,a,input,textarea,select")) return;
      for (const other of $("transcript").querySelectorAll(".pi-touch-tools")) if (other !== row4) other.classList.remove("pi-touch-tools");
      row4.classList.toggle("pi-touch-tools");
    };
    $("transcript").addEventListener("pointerup", touchTools);
    let noticeTimeout;
    const notice = (value, duration = 5000) => {
      clearTimeout(noticeTimeout);
      if (value && duration) noticeTimeout = setTimeout(() => notice(""), duration);
      $("notice-text").textContent = value;
      $("notice").hidden = !value;
    };
    async function call(channel, payload) {
      try {
        return await invoke(channel, payload);
      } catch (error) {
        if (channel !== "team.attachment.upload") notice(error.message || String(error));
        throw error;
      }
    }
    const messageAttachments = createMessageAttachments({ host: app, call: invoke });
    const workingStatus = createWorkingStatus({ transcript: $("transcript"), avatar });
    const bot = (id) => state.bots.find((b) => b.id === id), current = () => selected2?.kind === "room" ? state.rooms.find((r) => r.id === selected2.id) : bot(selected2?.id);
    const liveResponses = createLiveResponses({ getState: () => state, hasPending: () => outbox.lines(selected2).some((e) => e.delivery === "sending" || e.delivery === "received"), onChange: () => {
      if (!booting && !closed) render();
    }, onEnded: () => refresh().catch(() => {
    }) });
    const memoryNotice = createMemoryNotice({ onChange: () => {
      if (!closed) render();
    } });
    let memoryTarget = null, activity = null;
    let attachmentsDraft = [], referencesDraft = [], answerSending = false, composerEdited = false;
    const expandedLongMessages = /* @__PURE__ */ new Set();
    const nativeQuestions = createNativeQuestions({ getState: () => state, getSelection: () => selected2, onChange: () => {
      if (!booting && !closed) render();
    } });
    const chatQuestions = () => [...state.questions || [], ...nativeQuestions.list()].filter((q) =>
      ["pending", "answered", "dismissed"].includes(q.status) && inChat(q));
    function pendingQuestion(text) {
      const questions = chatQuestions().filter(q => q.status === "pending");
      if (!activity?.enabled()) return questions[0];
      const topic = selected2?.activityId || activity.replyId();
      if (topic) {
        const matches = questions.filter(q => q.activityId === topic);
        return matches.length === 1 ? matches[0] : null;
      }
      // 不把另一项工作误交给正在提问的活动。多任务时仍可直接用卡片答复。
      if (questions.length !== 1 || /^(?:另外|新任务|另起|顺便|another |new task)/i.test(text.trim())) return null;
      const active = workingJobs(state, selected2);
      return active.every(job => !job.activityId || job.activityId === questions[0].activityId) ? questions[0] : null;
    }
    const answerChatQuestion = async (input3) => {
      if (nativeQuestions.list().some((q) => q.id === input3.id)) await nativeQuestions.answer(input3);
      else await call("team.question.answer", input3);
      await refresh();
    };
    const questionsUI = createQuestions({ app, getQuestions: chatQuestions, answer: answerChatQuestion, nameOf: (id) => bot(id)?.name || "Bot", onError: (error) => notice(error.message || String(error)) });
    const composerDrafts = /* @__PURE__ */ new Map(), selectionKey = (value) => value ? value.kind + ":" + value.id + (value.activityId ? ":" + value.activityId : "") : "";
    const outbox = createOutbox({ send: (entry) => invoke(entry.target.kind === "room" ? "team.group.send" : "team.private.send", { [entry.target.kind === "room" ? "roomId" : "botId"]: entry.target.id, content: entry.content, activityId: entry.target.activityId, attachments: entry.attachments, references: entry.references, noTools: entry.noTools, clientMessageId: entry.id }), onChange: () => {
      if (!closed) render();
    } });
    const reactions = createReactions({ save: (input3) => invoke("team.react", input3), onChange: () => {
      if (!closed) render();
    }, onError: (error) => notice("表情未能保存：" + (error.message || String(error)) + " 请重试。") });
    const features = createFeatures({ app, call, getState: () => state, update: (value) => {
      state = value;
      render();
    }, savePreferences: (patch) => preferenceSaver.choose(patch), selectChat: select2, onNative, notice, avatar, cluster, assignCapabilities: (input3) => rosterMutation(async () => {
      const result = await call("team.capability.attach", input3);
      for (const item of result.assignments || []) {
        const target2 = bot(item.botId);
        if (target2) target2.capabilities = item.names;
      }
      render();
      return result;
    }), editEntity: (kind, value) => {
      settingsRequest = true;
      return kind === "bot" ? editBot(value) : editRoom(value);
    } });
    const voice = createVoice({ call, getTarget: () => selected2, getState: () => state, notice, insert: (text) => {
      $("content").value += ($("content").value ? "\n" : "") + text;
      $("content").dispatchEvent(new Event("input"));
      $("content").focus();
    }, send: (text, target2) => outbox.submit(target2, text, [], []), onStatus: (text, continuous, details) => {
      dictationView?.update(text, continuous, details);
      $("continuous-voice").setAttribute("aria-pressed", String(continuous));
      voiceView?.update(text, continuous, details);
    } });
    const dictationView = createDictationView({ host: app.querySelector(".composer-wrap"), button: $("dictate"), onStop: () => voice.toggle(), onCancel: () => voice.stop(), enabled: () => !closed && !target.inert && target.getBoundingClientRect().width > 0 && getComputedStyle(target).display !== "none" });
    const microphoneSettings = createMicrophoneSettings({ host: app, call, notice });
    const openMicrophone = () => void microphoneSettings.open();
    app.addEventListener("pi-microphone-setup", openMicrophone);
    let voiceView = createVoiceView({ host: app.querySelector(".conversation"), getTarget: () => selected2, getState: () => state, avatar, cluster, onPause: () => voice.pause(), onClose: () => voice.stop(), onSetup: () => features.extensions(selected2?.kind === "bot" ? selected2.id : void 0).catch(() => {
    }) });
    const learningUI = createLearning({ app, chat: $("chat"), call, refresh, notice });
    const inChat = card => (!selected2?.activityId || card.activityId === selected2.activityId) &&
      (selected2?.kind === "room" ? card.roomId === selected2.id : selected2?.kind === "bot" && !card.roomId && (card.targetId || card.botId) === selected2.id);
    const chatAsides = () => (state.asides || []).filter(card => !card.dismissed && inChat(card));
    const chatViews = () => (state.views || []).filter(inChat);
    const viewsUI = createViews({ app, getViews: chatViews, answer: async (input3) => {
      await call("team.view.answer", input3);
      await refresh();
    }, nameOf: (id) => bot(id)?.name || "Bot", onError: (error) => notice(error.message || String(error)) });
    const voiceMode = (event) => {
      if (event.detail === false) {
        voice.stop();
        microphoneSettings.close();
      }
    };
    window.addEventListener("pi-bot:mode", voiceMode);
    $("dictate").onclick = () => voice.toggle();
    $("continuous-voice").onclick = () => voice.continuous();
    $("extensions-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.extensions(selected2?.kind === "bot" ? selected2.id : void 0).catch(() => {
      });
    };
    const contextMenu = createContextMenu({ app, run: contextAction, onError: (error) => notice(error.message || String(error)) });
    function setSidebar(collapsed) {
      frameLayoutUI?.setCollapsed(collapsed);
    }
    $("sidebar-hide").append(icon("SidebarIcon"));
    $("sidebar-show").append(icon("SidebarIcon"));
    $("sidebar-hide").onclick = () => setSidebar(!app.hasAttribute("data-sidebar-collapsed"));
    $("sidebar-show").onclick = () => setSidebar(false);
    const stopScrollReveal = revealScrollThumb($("list"));
    const listArea = el("div", "", "pi-sidebar-list-area");
    $("list").before(listArea);
    listArea.append($("list"));
    const stopUnread = sidebarUnread($("list"));
    const sidebarSections = createSidebarSections({ app, list: $("list"), getState: () => state, row: row3, openRowMenu, save: (input3) => rosterMutation(() => call("team.sidebar.sections", input3)), onChange: () => render(), notice });
    const relayStrip = el("div", "", "pi-relay-strip");
    relayStrip.hidden = true;
    const relayCopy = el("span"), relayContinue = el("button", "继续", "bt-soft bt-soft-sm");
    relayContinue.type = "button";
    relayContinue.onclick = async () => {
      relayContinue.disabled = true;
      try {
        await call("team.group.continue", { roomId: selected2.id });
        await refresh();
      } catch {
      } finally {
        relayContinue.disabled = false;
      }
    };
    relayStrip.append(relayCopy, relayContinue);
    app.querySelector(".composer-wrap").prepend(relayStrip);
    const stoppingGroups = /* @__PURE__ */ new Set(), stoppingBots = /* @__PURE__ */ new Set();
    $("submit").onclick = (event) => {
      const item = current();
      if (conversationWorking(item)) {
        event.preventDefault();
        (selected2.kind === "room" ? stopRoomWork(item) : stopBotWork(item)).catch(() => {
        });
      }
    };
    function groupWorking(room) {
      return Boolean(room && (room.planning || room.pendingMessages || room.stoppingWork || stoppingGroups.has(room.id) || room.pausedRelays?.length || workingJobs(state, { kind: "room", id: room.id }).length));
    }
    function conversationWorking(item = current()) {
      const draft = $("content").value;
      // 运行中编辑文字或加入附件即可继续发送；切回未动过的草稿时保留“停止”动作。
      if (activity?.enabled() && ((composerEdited && draft.trim()) || attachmentsDraft.length) &&
          workingJobs(state, selected2).every(job => job.activityId)) return false;
      if (/^\/(?:btw|side)(?:\s|$)/i.test(draft) || (draft.trim() && !attachmentsDraft.length &&
          !referencesDraft.length && pendingQuestion(draft))) return false;
      return Boolean(item && (selected2?.kind === "room" ? groupWorking(item) : selected2?.kind === "bot" && (stoppingBots.has(item.id) || workingJobs(state, selected2).length)));
    }
    let chatOnly = false;
    const chatOnlyButton = el("button", "仅对话", "dri-action");
    chatOnlyButton.type = "button";
    chatOnlyButton.id = "dri-chat-only";
    chatOnlyButton.title = "仅本次消息，所有参与成员都不调用工具。再次点击取消。";
    chatOnlyButton.onclick = () => {
      chatOnly = !chatOnly;
      updateComposerAction();
      $("content").focus({preventScroll:true});
    };
    chatOnlyButton.setAttribute("role", "menuitemcheckbox");
    chatOnlyButton.prepend(icon("ChatsIcon"));
    $("plus-menu").append(chatOnlyButton);
    const chatOnlyTag = el("button", "仅对话", "dri-draft-tag");
    chatOnlyTag.type = "button";
    chatOnlyTag.hidden = true;
    chatOnlyTag.title = "取消仅对话";
    chatOnlyTag.append(icon("CloseIcon"));
    chatOnlyTag.onclick = () => chatOnlyButton.click();
    $("submit").before(chatOnlyTag);
    function updateComposerAction() {
      window.driAsideMode?.();
      const item = current(), group = selected2?.kind === "room", working = conversationWorking(item), stopping = Boolean(working && (group ? item.stoppingWork || stoppingGroups.has(item.id) : stoppingBots.has(item.id))), submit = $("submit"), action = working ? "stop" : "send";
      if (submit.dataset.action !== action) {
        const glyph = working ? el("span", "", "pi-stop-square") : icon("ArrowUpIcon");
        glyph.setAttribute("aria-hidden", "true");
        submit.replaceChildren(glyph);
        submit.dataset.action = action;
      }
      submit.type = working ? "button" : "submit";
      const missingMaterial = window.driCheckMaterial?.();
      const materialReview = group && $("content").value.trimStart().startsWith(window.driReviewPrompt);
      chatOnlyButton.hidden = working || materialReview || /^\/(?:btw|side)(?:\s|$)/i.test($("content").value);
      chatOnlyTag.hidden = !chatOnly || chatOnlyButton.hidden;
      chatOnlyButton.setAttribute("aria-checked", String(chatOnly));
      chatOnlyButton.setAttribute("aria-pressed", String(chatOnly));
      chatOnlyButton.setAttribute("aria-label", chatOnly ? "本次仅对话，不调用工具，点击取消" : "本次仅对话，不调用工具");
      submit.disabled = working ? stopping : missingMaterial || !item || attachmentComposer.busy || /^\/(?:btw|side)\s*$/i.test($("content").value) || !$("content").value.trim() && !attachmentsDraft.length;
      submit.setAttribute("aria-label", working ? stopping ? group ? "正在停止本群" : "正在停止" : group ? "停止本群" : "停止回复" : "发送消息");
      submit.title = working ? stopping ? "正在停止…" : group ? "停止本群全部工作" : "停止当前对话的回复和执行" : "发送消息";
      submit.setAttribute("aria-busy", String(stopping));
      $("send").toggleAttribute("data-working", working);
      $("send").toggleAttribute("data-group-working", Boolean(group && working));
    }
    async function stopBotWork(item) {
      if (stoppingBots.has(item.id)) return;
      const jobs = workingJobs(state, selected2);
      if (activity?.enabled() && jobs.length > 1) {
        activity.chooseStop(jobs);
        return;
      }
      if (!jobs.length) return;
      stoppingBots.add(item.id);
      updateComposerAction();
      try {
        const results = await Promise.allSettled(jobs.map((job) => invoke("team.job.cancel", { jobId: job.id })));
        const errors = results.filter((result) => result.status === "rejected");
        notice(errors.length ? "部分任务未确认停止，请重试 " + (errors[0].reason?.message || String(errors[0].reason)) : "已请求停止，已完成的文件修改会保留。", 3600);
      } finally {
        try {
          await refresh();
        } finally {
          stoppingBots.delete(item.id);
          render();
        }
      }
    }
    async function stopRoomWork(room) {
      if (stoppingGroups.has(room.id)) return;
      stoppingGroups.add(room.id);
      detailRoomKey = "";
      render();
      try {
        await call("team.group.stop", { roomId: room.id });
        notice("已请求停止本群工作；已完成的文件修改不会撤销。");
      } finally {
        detailRoomKey = "";
        try {
          await refresh();
        } finally {
          stoppingGroups.delete(room.id);
          detailRoomKey = "";
          render();
        }
      }
    }
    const drawer = createDrawerMotion({ panel: $("details-drawer"), conversation: app.querySelector(".conversation"), trigger: $("title"), onClose: () => {
      detailsPreview.close();
      closeDetailAvatar();
    }, onChange: (open) => frameLayoutUI?.panelChanged(open) });
    const detailsResize = createDetailsResize({ app, panel: $("details-drawer"), onChange: () => frameLayoutUI?.panelChanged(drawer.isOpen()) });
    frameLayoutUI = createFrameLayout({ app, splitter, button: $("sidebar-hide"), getPanel: () => drawer.isOpen(), getPanelWidth: () => detailsResize.width(), closePanel: () => drawer.set(false) });
    const closeForWorkspace = () => drawer.set(false);
    target.addEventListener("pi-bot:workspace-open", closeForWorkspace);
    const detailsPreview = createDetailsPreview({
      app,
      body: $("detail-body"),
      tabs: $("detail-tabs"),
      getState: () => state,
      getSelection: () => selected2,
      isActive: () => !editing && drawer.isOpen(),
      call,
      patch: async (id, patch) => {
        state = appearanceSaver.overlay(await call("team.bot.patch", { id, patch }));
        render();
      },
      openSettings: (item) => editBot(item),
      openNative: openBotNative,
      openBrowser: (item) => features.openBrowser(item),
      openWorkspace: () => invoke("drifox.action",{button:"workspace"}),
      openSkills: (item) => features.capabilities(void 0, item.id),
      openMemory: (item) => features.memory(item),
      openSchedules: (item) => features.schedules(void 0, item.id),
      openUsage: () => features.usage()
    });
    function openBotNative() {
      drawer.set(false);
      chatSearch.find();
    }
    const pages = window.driTranscriptWindow($("chat"), $("transcript"), render);
    const transcriptNavigation = createTranscriptNavigation({ pages, scroller: $("chat"), transcript: $("transcript"), composer: app.querySelector(".composer-wrap") });
    const interactive = () => !closed && !target.inert && !target.closest("[hidden],[inert]") && target.getBoundingClientRect().width > 0 && getComputedStyle(target).display !== "none";
    const activeRead = createActiveRead({ getSelection: () => selected2, getItem: current, getStamp: (item) => JSON.stringify([item?.chat?.at(-1), item?.log?.at(-1), state.jobs.filter((j) => selected2?.kind === "room" ? j.roomId === selected2.id : j.botId === selected2?.id && !j.roomId).map((j) => [j.id, j.status, j.endedAt, j.result?.length])]), enabled: () => !window.driSide && window.driVisible && !booting && interactive() && document.visibilityState === "visible" && document.hasFocus(), acknowledge: ({ kind, id }) => invoke("team.pin", { kind, id, unread: false, compact: true }), onChange: () => render() });
    const chatSearch = createChatSearch({ app, pages, call: invoke, getState: () => state, openChat: select2, openArchived: (hit) => features.archivedHistory(hit), avatar, cluster, transcript: $("transcript"), header: app.querySelector(".conversation-header"), reveal: (node) => transcriptNavigation.reveal(node), notice });
    const textQuote = createTextQuote({ app, transcript: $("transcript"), input: $("content"), invoke, enabled: () => interactive() && !features.isSettingsOpen(), onError: (error) => notice(error.message || String(error)) });
    const memberDock = createMemberDock({ composer: app.querySelector(".composer-wrap"), avatar, openGroup: (id) => {
      if (selected2?.kind !== "room" || selected2.id !== id) select2("room", id);
      if (editing) closeSettings();
      drawer.set(true);
      renderDetails();
    } });
    let detailHeaderKey = "", detailRoomKey = "", detailAvatarEditor = null;
    function closeDetailAvatar() {
      if (!detailAvatarEditor) return;
      detailAvatarEditor.node.parentElement?.querySelector(".bt-avatar-trigger")?.setAttribute("aria-expanded", "false");
      detailAvatarEditor.dispose();
      detailAvatarEditor.node.remove();
      detailAvatarEditor = null;
    }
    function toggleDetailAvatar(anchor, item) {
      if (detailAvatarEditor) {
        closeDetailAvatar();
        return;
      }
      const id = item.id;
      anchor.querySelector(".bt-avatar-trigger")?.setAttribute("aria-expanded", "true");
      detailAvatarEditor = avatarEditor({ bot: item, anchor, onClose: closeDetailAvatar, onLibrary: (input3) => call("team.avatar.library", input3), onError: notice, onSave: (patch) => {
        const b = bot(id);
        if (!b) return;
        Object.assign(b, patch);
        appearanceSaver.choose(id, patch);
        chatKey = "";
        render();
      } });
      anchor.append(detailAvatarEditor.node);
    }
    let renamingTarget = null;
    const chatLines = (kind, item) => {
      if (kind === "room") {
        const lines = (item?.log || []).map((line) => {
          const admin = line.who === "System" && !line.botId && !line.recoveryId ? bot(item.adminId) : null;
          const row4 = admin ? { ...line, who: admin.name, botId: admin.id, coordinator: true, kind: "notice" } : line;
          return row4.planning && row4.progress ? { ...row4, text: liveResponses.planning(item.planningClaim) || row4.text } : row4;
        });
        for (const job of state.jobs.filter((j) => j.roomId === item?.id)) {
          const text = liveResponses.progress(job);
          if (!text) continue;
          const index = lines.findIndex((l) => l.jobId === job.id);
          const prior = index < 0 ? {} : lines[index];
          const line = { ...prior, id: prior.id || job.id + ":result", jobId: job.id, botId: job.botId, who: bot(job.botId)?.name || "Bot", at: prior.at || job.startedAt || job.at, text, progress: true };
          if (index < 0) lines.push(line);
          else lines[index] = line;
        }
        return lines;
      }
      return [...(item?.chat || []).map((line) => line.planning && line.progress ? { ...line, text: liveResponses.planning(item.privatePlanningClaim) || line.text } : line), ...state.jobs.filter((j) => !j.persisted && j.botId === item?.id && !j.roomId && !j.handoffRootId).flatMap((j) => {
        const partial = liveResponses.progress(j) || j.progress;
        return [{ id: j.id + ":input", who: j.fromName || "User", attachmentJobId: j.id, attachments: j.attachments, text: j.sourceUserContent || j.task, at: j.at, reaction: j.reactions?.[j.id + ":input"] }, { id: j.id + ":result", who: item.name, activityOnly: !j.result && !partial && !j.error && ["queued", "launching", "running", "waiting", "waiting_teammates"].includes(j.status), navigationReply: Boolean(j.result || partial || j.error), text: j.result || partial || j.error || statuses[j.status], progress: Boolean(partial && !j.result && ["launching", "running", "waiting"].includes(j.status)), at: j.endedAt || j.at, durationMs: j.durationMs, status: j.status, thinking: j.thinking, toolEvents: j.toolEvents, reaction: j.reactions?.[j.id + ":result"] }];
      })].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
    };
    const busy = (id) => Boolean(bot(id)?.planning) || state.jobs.some((j) => j.botId === id && ["running", "waiting", "launching"].includes(j.status));
    function cluster(room, size = 24, live = false) {
      const people = room.members.map(bot).filter(Boolean), seats = clusterSeats(Math.min(people.length, 4), size), wrap = el("span", "", "bt-cluster");
      wrap.style.cssText = "width:" + size + "px;height:" + size + "px";
      seats.forEach(([x, y, s], index) => {
        const seat = el("span");
        seat.style.cssText = "left:" + x + "px;top:" + y + "px;width:" + s + "px;height:" + s + "px";
        if (people.length > 4 && index === 3) {
          seat.className = "bt-cluster-more";
          seat.textContent = "+" + (people.length - 3);
          Object.assign(seat.style, { width: s * 0.92 + "px", height: s * 0.92 + "px", margin: s * 0.04 + "px", fontSize: Math.max(8, Math.round(s * 0.36)) + "px" });
        } else seat.append(avatar(people[index], s, false, live));
        wrap.append(seat);
      });
      return wrap;
    }
    function select2(kind, id, lineId, activityId = "") {
      if (!setupHint.hidden) pickers.close();
      setupHint.hidden = true;
      if (!window.driSide) newChat.close();
      messageAttachments.close();
      textQuote.close();
      closeDetailAvatar();
      botCreator.close();
      chatSearch.closeFind();
      voice.selectionChanged();
      contextMenu.close();
      renamingTarget = null;
      detailsPreview.reset();
      if (editing) closeSettings();
      composerDrafts.set(selectionKey(selected2), { content: $("content").value, attachments: attachmentsDraft, references: referencesDraft, chatOnly, composerEdited });
      selected2 = activityId ? { kind, id, activityId } : { kind, id };
      localStorage.setItem("pi-bot.selection", JSON.stringify({kind,id}));
      chatKey = "";
      const saved = composerDrafts.get(selectionKey(selected2));
      $("content").value = saved?.content || "";
      attachmentsDraft = saved?.attachments || [];
      referencesDraft = saved?.references || [];
      chatOnly = saved?.chatOnly || false;
      composerEdited = saved?.composerEdited || false;
      $("content").style.height = "28px";
      hideMentions();
      renderDraft();
      sidebarSections.reveal(kind, id);
      render();
      $("content").style.height = Math.min(150, $("content").scrollHeight) + "px";
      if (lineId) {
        const node = pages.locate(lineId);
        if (node) transcriptNavigation.reveal(node);
      }
      activeRead.selected();
    }
    function preview(kind, item) {
      const active2 = state.jobs.filter((j) => ["waiting", "running", "launching", "queued", "waiting_teammates"].includes(j.status) && (kind === "room" ? j.roomId === item.id : j.botId === item.id));
      const job = active2.find((j) => j.status === "waiting") || active2.find((j) => j.status === "running") || active2[0];
      if (job?.status === "waiting_teammates") return "等 " + (state.botActivity?.[item.id]?.waitingFor || []).join("、") + " 交回";
      if (job) return (kind === "room" ? bot(job.botId)?.name + " · " : job.roomId ? "在 " + (state.rooms.find((r) => r.id === job.roomId)?.name || "群聊") + " · " : "") + activityLabel(job);
      const unread = kind === "bot" ? state.botActivity?.[item.id]?.unreadMessages?.length || 0 : 0;
      if (unread) return "尚未读取 · " + unread + " 条待办";
      if (kind === "room") return item.log?.at(-1)?.text || "群聊";
      if (item.chat?.length) return item.chat.at(-1).text || "附件";
      if (item.roleLabel) return item.roleLabel;
      const last = state.jobs.filter((j) => j.botId === item.id).at(-1);
      return last ? last.result || last.error || statuses[last.status] : item.role === "Administrator" ? "管理员 · 规划与执行" : "执行成员";
    }
    function row3(kind, item, tile = false) {
      const button4 = el("button", "", "bt-" + (tile ? "tile" : "row"));
      button4.type = "button";
      button4.dataset.id = item.id;
      button4.onclick = () => {
        if (window.driSide && selected2?.id === item.id) return invoke("drifox.action", {button:item.id === state.primaryId ? "main" : "resume"});
        select2(kind, item.id);
      };
      button4.oncontextmenu = (event) => {
        event.preventDefault();
        const rect = button4.getBoundingClientRect(), keyboard = event.clientX === 0 && event.clientY === 0;
        openRowMenu(kind, item.id, button4, keyboard ? rect.left + 16 : event.clientX, keyboard ? rect.bottom : event.clientY, keyboard);
      };
      button4.onkeydown = (event) => {
        if (event.key === "ContextMenu" || event.shiftKey && event.key === "F10") {
          event.preventDefault();
          const rect = button4.getBoundingClientRect();
          openRowMenu(kind, item.id, button4, rect.left + 16, rect.bottom, true);
        }
      };
      if (tile) button4.append(el("span", "", "bt-tile-name"), el("span", "", "bt-chip"));
      else {
        const body = el("span", "", "bt-row-body");
        body.append(el("span", "", "bt-row-name"), el("span", "", "bt-row-preview"));
        button4.append(body);
      }
      return button4;
    }
    function syncRow(row, kind, item) {
      const tile = row.classList.contains("bt-tile");
      const faceKey = JSON.stringify(kind === "room" ? item.members.slice(0,4).map(id => {
        const member = bot(id);
        return [id, member?.avatar, member?.color, item.members.length];
      }) : [item.avatar, item.color, item.role]);
      if (row._faceKey !== faceKey) {
        row._faceKey = faceKey;
        const face = kind === "room" ? cluster(item, 30) : avatar(item, 30);
        if (kind === "bot" && item.role === "Administrator") {
          const badge = el("span", "", "bt-badge bt-badge-admin");
          badge.setAttribute("role", "img");
          badge.setAttribute("aria-label", "管理员");
          badge.innerHTML = '<svg viewBox="0 0 10 10" aria-hidden="true"><path fill="white" d="M5 .6l1.3 2.8 3 .3-2.3 2 .7 3L5 7.2 2.3 8.7l.7-3L.7 3.7l3-.3z"/></svg>';
          face.append(badge);
        }
        if (row._face) row._face.replaceWith(face);
        else row.prepend(face);
        row._face = face;
      }
      if (row.title !== item.name) {
        row.title = item.name;
        row.setAttribute("aria-label", item.name);
        row.parentNode.querySelector(".pi-row-menu")?.setAttribute("aria-label", item.name + " 操作");
      }
      if ((selected2?.id === item.id) !== row.hasAttribute("aria-current")) {
        if (selected2?.id === item.id) row.setAttribute("aria-current", "page");
        else row.removeAttribute("aria-current");
      }
      const name = row.querySelector(tile ? ".bt-tile-name" : ".bt-row-name");
      const label = (!tile && item.pinned ? "📌 " : "") + item.name;
      if (name.textContent !== label) name.textContent = label;
      const subtitle = row.querySelector(tile ? ".bt-chip" : ".bt-row-preview");
      const pending = state.waiting?.includes(item.id);
      row.toggleAttribute("data-review", !!pending);
      const text = pending ? "待确认" : tile ? (workingJobs(state, {kind,id:item.id}).length ? "执行中" : item.id === state.primaryId ? "主对话" : "管理员")
        : preview(kind, item).replace(/\s+/g, " ").slice(0,100);
      if (subtitle.textContent !== text) subtitle.textContent = text;
      let dot = row.querySelector(".bt-unread");
      if (item.unread && !dot) {
        dot = el("span", "", "bt-unread");
        dot.setAttribute("aria-label", "未读");
        row.append(dot);
      } else if (!item.unread) dot?.remove();
      const waiting = kind === "bot" && state.botActivity?.[item.id]?.state === "waiting_teammates";
      row.toggleAttribute("data-waiting-teammates", waiting);
      if (kind === "bot") {
        const activity = waiting ? "waiting" : "idle";
        if (row._face.dataset.state !== activity) row._face.dataset.state = activity;
      }
    }
    function openRowMenu(kind, id, source, x, y, keyboard = false) {
      if (window.driSide && window.driCompact) {
        invoke("drifox.action", {button:"row-menu",kind,id});
        return;
      }
      const item = kind === "room" ? state.rooms.find((r) => r.id === id) : bot(id);
      if (!item) return;
      const main = kind === "bot" && item.role === "Administrator", tile = main && state.bots.find((b) => b.role === "Administrator")?.id === id;
      const entry = (label5, ico, action, danger = false) => ({ label: label5, icon: ico, action: { kind, id, type: action }, danger });
      const groups2 = [
        [...tile ? [] : [entry(item.pinned ? "取消置顶" : "置顶", "PinIcon", "pin")], entry("标为未读", "UnreadIcon", "unread"), ...!main ? [{ ...entry("移至部门", "FolderIcon", "department"), chevron: true }] : []],
        kind === "bot" ? [entry("重命名 Bot", "PencilIcon", "rename"), entry("编辑 Bot", "GearIcon", "edit"), entry("复制 Bot", "DuplicateIcon", "duplicate"), ...!main ? [entry("设为主机器人", "StarLineIcon", "main")] : state.bots.filter((b) => b.role === "Administrator").length > 1 ? [entry("取消主机器人身份", "StarLineIcon", "main")] : []] : [entry("群聊设置", "GearIcon", "edit"), entry("重命名群聊", "PencilIcon", "rename")],
        [entry("复制会话 ID", "CopyIcon", "copy"), ...kind === "bot" ? [entry("工作经验", "MemoryIcon", "learning")] : []],
        main ? [] : [entry(item.hidden ? "在侧栏显示" : "从侧栏隐藏", "HideIcon", "hide"), entry(kind === "room" ? "删除群聊" : "删除 Bot", "TrashIcon", "delete", true)]
      ];
      for (const id2 of ["new-menu", "settings-menu", "plus-menu"]) menuVisible($(id2), false);
      $("plus").setAttribute("aria-expanded", "false");
      contextMenu.open({ x, y, groups: groups2, source, keyboard, label: item.name + " 操作" });
    }
    async function contextAction({ kind, id, type }) {
      if (window.driSide && (["rename", "edit", "learning", "delete"].includes(type) || (window.driCompact && type === "department"))) return invoke("drifox.action", { kind, id, type });
      const item = kind === "room" ? state.rooms.find((r) => r.id === id) : bot(id);
      if (!item) throw Error("这个会话已被移除。");
      if (type === "department") {
        const source = $("list").querySelector('[data-id="' + id + '"]'), rect = source?.getBoundingClientRect();
        sidebarSections.openMove(kind, id, source, rect?.left || 16, rect?.top || 60, true);
        return;
      }
      if (type === "learning") {
        select2(kind, id);
        learningUI.show(id);
        return;
      }
      if (type === "unread") activeRead.manual({ kind, id });
      if (type === "edit") {
        if (editing) closeSettings();
        return kind === "bot" ? editBot(item) : editRoom(item);
      }
      if (type === "rename") {
        select2(kind, id);
        renamingTarget = { kind, id };
        drawer.set(true);
        renderDetails();
        const field5 = $("detail-id").querySelector("input");
        field5?.focus();
        field5?.select();
        return;
      }
      if (type === "copy") {
        await window.driCopy(kind === "bot" ? item.sessions?.private || item.id : item.id);
        notice("会话 ID 已复制。", 1800);
        return;
      }
      if (type === "duplicate") {
        const before = new Set(state.bots.map((b) => b.id));
        state = await call("team.bot.duplicate", { botId: id });
        const copy2 = state.bots.find((b) => !before.has(b.id));
        if (copy2) select2("bot", copy2.id);
        else render();
        return;
      }
      if (type === "main") state = await call("team.bot.patch", { id, patch: { role: item.role === "Administrator" ? "Worker" : "Administrator" } });
      else if (type === "pin" || type === "hide" || type === "unread") state = await call("team.pin", { kind, id, ...type === "pin" ? { pinned: !item.pinned } : type === "hide" ? { hidden: !item.hidden } : { unread: true } });
      else if (type === "delete") return kind === "bot" ? removeBotFromUI(id) : removeRoomFromUI(id);
      state = appearanceSaver.overlay(state);
      render();
    }
    function render() {
      if (closed) return;
      state = preferenceSaver.overlay(state);
      liveResponses.reconcile();
      memoryNotice.update(state.memoryNews);
      stopTheme.update();
      applyPreferences(app, state.prefs);
      const account = $("account"), profile = state.prefs?.profileAvatar || "";
      const profileKey = JSON.stringify(profile);
      if (account._profileAvatar !== profileKey) {
        account._profileAvatar = profileKey;
        account.replaceChildren(avatar(profileLook(profile), 36, false, false));
      }
      if (!current()) {
        selected2 = state.rooms[0] ? { kind: "room", id: state.rooms[0].id } : state.bots[0] ? { kind: "bot", id: state.bots[0].id } : null;
      }
      const item = current(), query = $("search").value.trim().toLowerCase();
      updateChatColors();
      activeRead.check();
      // Only a change of order or grouping requires rebuilding the section wrappers.
      // Settings, previews and selection do not own the lifetime of a row's graphics.
      if (!sidebarSections.dragging()) {
        const chiefs = state.bots.filter(b => b.role === "Administrator");
        const entries = [...state.bots.filter(b => query || b.role !== "Administrator").map(item => ({kind:"bot",item})),
          ...state.rooms.map(item => ({kind:"room",item}))].filter(e => (query || !e.item.hidden) && e.item.name.toLowerCase().includes(query));
        entries.sort(compareSidebarEntries);
        const nextList = JSON.stringify([chiefs.map(b=>b.id),entries.map(e=>[e.item.id,e.item.departmentId]),
          (state.sidebarSections?.departments || []).map(d => [d.id, d.name]), Boolean(query)]);
        const restructure = nextList !== listKey;
        const collapse = sidebarSections.collapseSignature(query), collapseChanged = collapse !== collapseKey;
        const beforeList = restructure || collapseChanged ? listMotion.before() : null;
        if (restructure) {
          listKey = nextList;
          collapseKey = collapse;
          $("list").replaceChildren();
          if (chiefs.length && !query) {
            const wrap = el("div", "", "bt-tile-wrap");
            for (const admin of chiefs) wrap.append(row3("bot", admin, true));
            $("list").append(wrap);
          }
          sidebarSections.render(entries, {query});
        } else if (collapseChanged) {
          collapseKey = collapse;
          sidebarSections.applyCollapsed(query);
        }
        const byId = new Map(entries.map(e=>[e.item.id,e]));
        for (const item of chiefs) byId.set(item.id,{kind:"bot",item});
        for (const row of $("list").querySelectorAll("button[data-id]")) {
          const entry = byId.get(row.dataset.id);
          if (entry) syncRow(row,entry.kind,entry.item);
        }
        for (const section of $("list").querySelectorAll(".pi-sidebar-section")) {
          const count = section.querySelectorAll(".bt-unread").length;
          let dot = section.querySelector(".pi-section-unread");
          if (count) {
            if (!dot) {
              dot = el("span", "", "pi-section-unread");
              section.querySelector(".pi-section-toggle").append(dot);
            }
            const tip = count + " 个会话未读";
            if (dot.title !== tip) dot.title = tip;
          } else dot?.remove();
        }
        if (restructure || collapseChanged) listMotion.after(beforeList);
      }
      window.driSelected?.(selected2);
      if (window.driSide) {
        stopAvatarMotion.sync(state);
        return;
      }
      activity.update(item);
      window.driContext?.(item, state.waiting?.includes(item?.id) ? "等待确认" :
        workingJobs(state, selected2).length ? "正在处理" : "");
      const news = memoryNotice.latest(item ? [item.id] : []);
      memoryTarget = news?.id || null;
      const titleLabel = activity.enabled() ? "活动、文件和自定义" : news ? "记忆已更新，打开 " + item.name + " 的记忆" : "查看会话详情";
      if ($("title").getAttribute("aria-label") !== titleLabel) $("title").setAttribute("aria-label", titleLabel);
      $("title").toggleAttribute("data-memory", Boolean(news));
      const nextTitle = JSON.stringify([news?.at, selected2, item?.name, item?.avatar, item?.color, item?.members?.map((id) => {
        const b = bot(id);
        return [id, b?.avatar, b?.color];
      })]);
      if (nextTitle !== titleKey) {
        titleKey = nextTitle;
        $("title").replaceChildren();
        if (item) {
          $("title").append(selected2.kind === "room" ? cluster(item) : avatar(item, 24, busy(item.id), true, {gaze:true}), el("span", item.name, "bt-pill-name"));
        } else $("title").textContent = "Bot";
        if (news) {
          const note = el("span", "", "pi-memory-notice");
          note.setAttribute("role", "status");
          note.append(icon("MemoryIcon"), el("span", "记忆已更新"));
          $("title").append(note);
        }
        const go = el("span", "", "bt-pill-go");
        go.append(icon("ChevronRightIcon"));
        $("title").append(go);
      }
      const requests = (state.permissionRequests || []).filter((r) => selected2?.kind === "room" ? r.roomId === selected2.id : r.botId === selected2?.id);
      $("permission-context").hidden = !requests.length;
      $("permission-context").textContent = requests.map((r) => "正在等待确认：" + r.botName + " · " + r.label + "。允许一次后继续，拒绝则停止这次启动。").join("\n");
      $("edit").hidden = !item;
      $("content").placeholder = item ? "发送消息" : "选择一个机器人或群聊";
      voice.update(state);
      updateComposerAction();
      if (drawer.isOpen() && !editing) renderDetails();
      memberDock.render(state, selected2);
      learningUI.update(state, selected2);
      relayStrip.hidden = !(selected2?.kind === "room" && item?.pausedRelays?.length);
      relayCopy.textContent = relayStrip.hidden ? "" : "自动交接已暂停 · " + item.pausedRelays.length + " 项待继续";
      outbox.reconcile(state);
      const history = [...chatLines(selected2?.kind, item), ...outbox.lines(selected2)].filter(activity.visible);
      history.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
      const lines = pages.project(selectionKey(selected2), history, activity.enabled(), transcriptNavigation.pinned)
        .map(line => ({ ...line, text: readable(line.text), reaction: reactions.value(selected2, line) }));
      const questions = chatQuestions(), views = chatViews(), asides = chatAsides();
      const emptyChat = !lines.length && !questions.length && !views.length && !asides.length;
      window.driStart(emptyChat, item);
      const nextChat = JSON.stringify([selected2, history.length, lines, item?.planning, questions, views, asides, state.bots.map((b) => [b.id, b.name, b.avatar, b.color])]);
      const nextShape = JSON.stringify([selected2, history.length, lines.map(({ reaction, ...l }) => l.progress ? { ...l, text: null, thinking: Boolean(l.thinking) } : l), item?.planning, questions, views, asides, state.bots.map((b) => [b.id, b.name, b.avatar, b.color])]);
      const restoreSelection = nextChat !== chatKey && transcriptSelection === selectionKey(selected2) ? preserveTextSelection($("transcript")) : () => {
      };
      if (nextChat !== chatKey && nextShape === streamShape) {
        transcriptNavigation.beforeRender(selectionKey(selected2), history);
        const rows = new Map([...$("transcript").querySelectorAll("[data-line-id]")].map((n) => [n.dataset.lineId, n]));
        for (const line of lines) {
          const wrap = rows.get(line.id), bubble = wrap?.querySelector(".bt-bubble,.bt-ububble");
          if (line.progress && bubble && bubble._driText !== line.text) {
            bubble._driText = line.text;
            const body = bubble.firstElementChild;
            if (body) window.driMarkdown(body, markdown(line.text, mentionMarkup, (href2) => call("team.file.open", { kind: selected2.kind, id: selected2.id, lineId: line.id, href: href2 }).catch(() => {
          })));
          }
          const thinking = wrap?.querySelector(".pi-reasoning-lines");
          if (thinking && thinking.textContent !== line.thinking) thinking.textContent = line.thinking || "";
          const pill = bubble?.querySelector(":scope > .pi-reaction-pill");
          if ((pill?.textContent || null) !== (line.reaction || null)) {
            pill?.remove();
            if (bubble && line.reaction) bubble.append(reactionPill(line));
          }
          const tools2 = wrap?.querySelector(".bt-tools");
          if (tools2) {
            tools2._reactionLine = line;
            for (const button4 of tools2.querySelectorAll(".bt-react-strip button")) button4.setAttribute("aria-pressed", String(button4.textContent === line.reaction));
          }
        }
        chatKey = nextChat;
        transcriptNavigation.afterRender();
      } else if (nextChat !== chatKey) {
        streamShape = nextShape;
        const animationKey = selectionKey(selected2), freshConversation = animationSelection !== animationKey;
        if (freshConversation) {
          seenLines.clear();
          animationSelection = animationKey;
        }
        const active2 = shadow.activeElement, focus = active2?.closest?.("[data-question-id],[data-view-id]"), focusState = focus && active2.matches("textarea,input") ? { id: focus.dataset.questionId, viewId: focus.dataset.viewId, name: active2.name, action: active2.dataset.viewAction, value: active2.value, start: active2.selectionStart, end: active2.selectionEnd } : null;
        const scroller = $("chat");
        chatKey = nextChat;
        const selection = selectionKey(selected2);
        transcriptNavigation.beforeRender(selection, history);
        if (transcriptSelection === selection) {
          for (const node of $("transcript").querySelectorAll("details[data-key]")) {
            if (node.open) expandedDetails.add(node.dataset.key);
            else expandedDetails.delete(node.dataset.key);
          }
        } else {
          expandedDetails.clear();
          transcriptSelection = selection;
        }
        const rows = beginTranscript(selection, line => {
          const author = line.who === "User" ? null : bot(line.botId) || state.bots.find(b => b.name === line.who) || (selected2?.kind === "bot" ? item : null);
          const visuals = b => b && [b.id,b.name,b.avatar,b.color];
          const mentions = line.text?.includes("@") ? mentionSpans(line.text,state.bots).map(span => visuals(span.bot)) : [];
          return [visuals(author),mentions,line.assignedBotIds?.map(id=>visuals(bot(id)))];
        });
        if (emptyChat) {
          const empty = el("div", "", "empty-state");
          if (activity.enabled()) {
            empty.append(el("h1", "今天想做什么？"), el("p", "直接告诉我，进展和结果都会发到这里。"));
          } else {
          empty.append(item?.members ? cluster(item, 40) : avatar(item, 44), el("h1", item?.name || "Bot"));
          empty.append(el("p", item?.roleLabel || (item?.members ? "发送消息，或用 @ 指定成员" : "在下方输入消息开始对话")));
          }
          rows.append(empty);
        }
        pages.before(rows);
        if (lines.length) rows.time(el("div", new Date(lines[0].at).toLocaleString("zh-CN", {year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false}), "bt-time-sep"));
        for (const line of [...lines, ...questions.map((question) => ({ question, at: question.at })), ...views.map((view) => ({ view, at: view.at })), ...asides.map((aside) => ({ aside, at: aside.at }))].sort((a, b) => Date.parse(a.at) - Date.parse(b.at))) {
          if (line.activityOnly || rows.reuse(line)) continue;
          if (line.aside) {
            rows.append(renderAside(line.aside, { act: async (input3) => {
              await call("team.btw.action", input3);
              await refresh();
            }, onError: (error) => notice(error.message) }));
            continue;
          }
          if (line.view) {
            rows.append(viewsUI.render(line.view));
            continue;
          }
          if (line.question) {
            rows.append(questionsUI.render(line.question));
            continue;
          }
          if (line.who === "User") {
            const wrap2 = el("div", "", "bt-urow"), bubble2 = el("div", "", "bt-ububble");
            wrap2.dataset.lineId = line.id;
            wrap2.toggleAttribute("data-activity-message", Boolean(line.activityId || (activity.enabled() && line.delivery)));
            if (!freshConversation && !seenLines.has(line.jobId || line.id)) wrap2.dataset.btEnter = "new";
            if (line.noTools || line.switchedToChat) bubble2.append(el("small", line.switchedToChat ? "中途转为仅对话" : "仅对话", "dri-chat-stamp"));
            if (line.replyTo && activity.enabled()) {
              const original = activity.original(line.replyTo);
              const label = activity.messagePreview(original);
              const quote = el("button", label, "dri-message-reply");
              quote.type = "button";
              quote.disabled = !original;
              quote.title = original ? "查看原消息" : label;
              quote.dataset.replyTo = line.replyTo;
              quote.onclick = () => {
                const node = pages.locate(line.replyTo);
                if (node) transcriptNavigation.reveal(node);
                else notice("原消息已不可用。");
              };
              bubble2.append(quote);
            }
            appendAttachments(bubble2, line);
            for (const [index, ref] of (line.references || []).entries()) {
              if (!ref.text) continue;
              const quote = el("details", "", "dri-reference");
              quote.dataset.key = line.id + ":ref:" + index;
              quote.open = expandedDetails.has(quote.dataset.key);
              quote.append(el("summary", "引用 · " + [ref.name, ref.who].filter(Boolean).join(" · ")), el("div", ref.text));
              bubble2.append(quote);
            }
            bubble2.append(foldMessage(line.text, () => userQuote(line.text, mentionMarkup), false, 1500));
            wrap2.append(bubble2);
            if (line.delivery) {
              const status = el("div", line.delivery === "failed" ? "发送失败" : line.delivery === "received" ? "已接收" : "发送中…", "delivery-status");
              if (line.delivery === "failed") {
                status.title = line.error || "";
                const retry = el("button", "重试");
                retry.type = "button";
                retry.onclick = () => outbox.retry(line.id);
                const remove = el("button", "删除");
                remove.type = "button";
                remove.title = "移除这条发送失败的本地消息";
                remove.onclick = () => outbox.discard(line.id);
                status.append(retry, remove);
                status.classList.add("message-error");
              }
              wrap2.append(status);
            } else wrap2.append(messageActions(line.text, line));
            if (line.memorySuggestion) wrap2.append(memorySuggestion(line, selected2.id));
            if (line.reaction) bubble2.append(reactionPill(line));
            rows.add(line, wrap2);
            continue;
          }
          if (line.unanswered || (line.who === "System" && !line.botId)) {
            const note = el("div", line.text, "dri-system");
            note.dataset.lineId = line.id;
            note.setAttribute("role","status");
            if (line.canReanswer && activity?.enabled()) {
              const retry = el("button", "重新回答", "dri-action");
              retry.type = "button";
              retry.dataset.reanswer = line.runId;
              retry.title = "使用当前模型重新处理这条请求";
              retry.onclick = async () => {
                if (retry.disabled) return;
                retry.disabled = true;
                try {
                  await call("team.recovery", {action:"retry", jobId:line.runId, confirm:true});
                  await refresh();
                  transcriptNavigation.latest();
                } catch { retry.disabled = false; }
              };
              note.append(retry);
            }
            if (line.canRecover && line.modelIssue && activity?.enabled()) {
              const pick = el("button", "换模型重试", "dri-action");
              pick.type = "button";
              pick.dataset.modelRetry = line.recoveryId;
              pick.title = "选择后将切换主助手的模型，并重新发送这条消息及附件";
              pick.setAttribute("aria-haspopup", "menu");
              pick.onclick = async () => {
                try {
                  const models = await call("team.models");
                  if (!pick.isConnected) return;
                  if (!models.length) return await call("drifox.openProviders");
                  pickers.chooseModel(pick, models, async modelKey => {
                    if (!pick.isConnected || pick.disabled) return;
                    pick.disabled = true;
                    try {
                      await call("team.recovery", {action:"retry", jobId:line.recoveryId, confirm:true, modelKey});
                      await refresh();
                      transcriptNavigation.latest();
                    } catch { pick.disabled = false; }
                  });
                } catch { /* call 会显示失败原因 */ }
              };
              const login = el("button", "供应商设置", "dri-action");
              login.type = "button";
              login.onclick = () => call("drifox.openProviders").catch(() => {});
              note.append(pick, login);
            }
            if (line.canRecover) {
              const recover = el("button", "核对与恢复", "dri-action");
              recover.type = "button";
              recover.onclick = () => features.recovery(line.recoveryId).catch(error => notice(error.message));
              note.append(recover);
            }
            rows.add(line, note);
            continue;
          }
          const wrap = el("div", "", "bt-group-msg"), author = bot(line.botId) || state.bots.find((b) => b.name === line.who);
          wrap.dataset.lineId = line.id;
          wrap.toggleAttribute("data-activity-message", Boolean(line.activityId));
          wrap.toggleAttribute("data-delegated", Boolean(line.temporary || line.delegated));
          if (!freshConversation && !seenLines.has(line.jobId || line.id)) wrap.dataset.btEnter = "new";
          const nameLine = el("div", "", "bt-group-name");
          nameLine.style.color = inkTextOf(author);
          nameLine.append(messageAvatar(author || (selected2?.kind === "bot" ? item : null)),
            line.who + (line.kind === "summary" ? " · 汇总" : line.coordinator ? " · 管理员" : ""));
          wrap.append(nameLine);
          if (activity.enabled()) for (const update of line.updates || []) {
            const step = el("div", "", "dri-progress-text");
            window.driMarkdown(step, markdown(update.text, mentionMarkup, href =>
              call("team.file.open", {kind:"bot",id:item.id,lineId:line.id,href})));
            wrap.append(step);
          }
          const msg = el("div", "", "bt-msg-line");
          const bubble = el("div", "", "bt-bubble");
          bubble.append(foldMessage(line.text, () => markdown(line.text, mentionMarkup, (href2) => call("team.file.open", { kind: selected2.kind, id: selected2.id, lineId: line.id, href: href2 }).catch(() => {
          })), true, selected2?.kind === "bot" && line.who === item.name ? 2e4 : 1500));
          const assigned = line.activityId && activity.enabled() && !activity.focused() ? null : assignmentMarkup(line);
          if (assigned) bubble.append(assigned);
          msg.append(bubble);
          if (!line.progress) msg.append(messageActions(line.text, line));
          wrap.append(msg);
          if (line.thinking) {
            const details = el("details", "", "thinking-block");
            details.dataset.key = line.id + ":thinking";
            details.open = expandedDetails.has(details.dataset.key);
            details.append(el("summary", "思考过程"), Object.assign(el("div", line.thinking), { className: "pi-reasoning-lines" }));
            wrap.insertBefore(details, msg);
          }
          if (line.toolEvents?.length) {
            wrap.insertBefore(toolRecord(line, expandedDetails), msg);
          }
          // 保留流式写入的节点；首字出现前不绘制空气泡或操作栏。
          if (!line.text && !assigned && (line.toolEvents?.length || line.activityId)) msg.hidden = true;
          if (line.reaction) bubble.append(reactionPill(line));
          if (line.status && !isWorkingStatus(line.status)) wrap.append(el("div", statuses[line.status] || line.status, "message-status" + (["error", "not_started", "needs_review"].includes(line.status) ? " message-error" : "")));
          activity.decorate(line, wrap);
          rows.add(line, wrap);
        }
        pages.after(rows);
        rows.finish();
        if (focusState) {
          const card2 = [...$("transcript").querySelectorAll("[data-question-id],[data-view-id]")].find((n) => focusState.viewId ? n.dataset.viewId === focusState.viewId : n.dataset.questionId === focusState.id), field5 = focusState.viewId ? [...card2?.querySelectorAll("input") || []].find((n) => n.name === focusState.name && n.dataset.viewAction === focusState.action && (focusState.start !== null || n.value === focusState.value)) : card2?.querySelector("textarea");
          if (field5) {
            field5.focus({ preventScroll: true });
            if (focusState.start !== null) field5.setSelectionRange(focusState.start, focusState.end);
          }
        }
        seenLines = new Set(lines.map((line) => line.jobId || line.id));
        transcriptNavigation.afterRender();
      }
      for (const details of $("transcript").querySelectorAll(".thinking-block:not(.pi-tool-record)")) {
        const hidden = state.prefs?.showThinking !== true;
        if (details.hidden !== hidden) details.hidden = hidden;
      }
      workingStatus.update(state, selected2, { pending: outbox.lines(selected2).some((l) => l.delivery === "sending" || l.delivery === "received"), liveProgress: (job) => liveResponses.progress(job) });
      stampMessages($("transcript"), lines);
      transcriptNavigation.settle();
      restoreSelection();
      if (!$("task-drawer").hidden) renderJobs();
      stopAvatarMotion.sync(state);
    }
    function foldMessage(text, full, streaming = false, limit = 1500) {
      text = String(text || "");
      if (streaming || text.length <= limit && text.split("\n").length <= 25) return full();
      const box2 = el("div", "", "pi-long-message"), content = el("div"), toggle2 = el("button", "", "pi-long-toggle"), key = selectionKey(selected2) + "\0" + text;
      toggle2.type = "button";
      let opened = expandedLongMessages.has(key);
      function paint() {
        content.replaceChildren(opened ? full() : markdown(text.split("\n").slice(0, 10).join("\n").slice(0, 600) + "…", mentionMarkup));
        toggle2.textContent = opened ? "收起" : "显示全部 · " + text.length.toLocaleString() + " 字";
        toggle2.setAttribute("aria-expanded", String(opened));
      }
      toggle2.onclick = () => {
        opened = !opened;
        if (opened) {
          if (expandedLongMessages.size >= 200) expandedLongMessages.delete(expandedLongMessages.values().next().value);
          expandedLongMessages.add(key);
        } else expandedLongMessages.delete(key);
        paint();
      };
      paint();
      box2.append(content, toggle2);
      return box2;
    }
    function appendAttachments(target2, line) {
      messageAttachments.append(target2, line, { ...selected2 });
    }
    function messageAvatar(author, size = 22, working = false) {
      if (!author) return avatar(null, size, false, false);
      const lead = el("button", "", "bt-lead");
      lead.type = "button";
      const group = selected2?.kind === "room";
      lead.setAttribute("aria-label", group ? "打开 " + author.name + " 的私聊" : "打开 " + author.name + " 的设置");
      lead.title = lead.getAttribute("aria-label");
      lead.append(avatar(author, size, false, false));
      lead.onclick = () => {
        if (!bot(author.id)) return;
        if (group) {
          closeDetails();
          select2("bot", author.id);
        } else {
          editBot(bot(author.id)).catch(() => {
          });
        }
      };
      return lead;
    }
    function renderJobs() {
      $("jobs").replaceChildren();
      const jobs = state.jobs.filter((j) => selected2?.kind === "room" ? j.roomId === selected2.id : j.botId === selected2?.id);
      if (!jobs.length) $("jobs").append(el("p", "还没有执行任务。"));
      for (const job of [...jobs].reverse()) {
        const box2 = el("div", "", "job");
        box2.append(el("strong", bot(job.botId)?.name || "成员"), el("span", statuses[job.status] || job.status, "badge"), el("p", job.task.slice(0, 200)), el("small", job.error || (job.toolCalls !== void 0 ? "工具调用 " + job.toolCalls + " 次 · " : "") + new Date(job.at).toLocaleString()));
        const actions = el("div", "", "actions");
        if (job.sessionId) {
          const open = el("button", "打开执行会话", "soft-button");
          open.onclick = async () => {
            try {
              await call("team.session.open", { sessionId: job.sessionId });
            } catch {
            }
          };
          actions.append(open);
        }
        if (["queued", "launching", "running", "waiting"].includes(job.status)) {
          const stop = el("button", "中断", "soft-button");
          stop.onclick = async () => {
            try {
              await call("team.job.cancel", { jobId: job.id });
              await refresh();
            } catch {
            }
          };
          actions.append(stop);
        }
        box2.append(actions);
        $("jobs").append(box2);
      }
    }
    const appearanceSaver = createAppearanceSaver({ save: (input3) => call("team.bot.appearance", input3), onSaved: (value) => {
      const b = bot(value.id);
      if (b) Object.assign(b, value);
    }, onError: () => {
      notice("头像未保存成功，请重选后重试。");
    } });
    const stateSync = createStateSync();
    let refreshAgain = false, refreshEpoch = 0, rosterPending = 0;
    const deletingBots = /* @__PURE__ */ new Set(), deletingRooms = /* @__PURE__ */ new Set();
    async function rosterMutation(task) {
      rosterPending++;
      refreshEpoch++;
      try {
        return await task();
      } finally {
        rosterPending--;
        refreshEpoch++;
        if (!rosterPending) refresh().catch(() => {
        });
      }
    }
    async function removeBotFromUI(id) {
      if (deletingBots.has(id)) return;
      const item = bot(id);
      if (!item) return;
      if (item.role === "Administrator") {
        notice("请先移除主机器人身份。");
        return;
      }
      if (state.rooms.some((room) => room.adminId === id)) {
        notice("请先更换群管理员。");
        return;
      }
      deletingBots.add(id);
      const priorSelected = selected2, priorRooms = state.rooms.filter((room) => room.members.includes(id)).map((room) => ({ id: room.id, members: [...room.members], name: room.name }));
      state.bots = state.bots.filter((bot2) => bot2.id !== id);
      for (const room of state.rooms) {
        room.members = room.members.filter((member) => member !== id);
        if (room.named === false) room.name = room.members.map((id2) => bot(id2)?.name || "已移除成员").join("、").slice(0, 200);
      }
      if (editing && draft?.id === id) closeSettings();
      if (selected2?.kind === "bot" && selected2.id === id) {
        selected2 = null;
        closeDetails();
      }
      render();
      try {
        await rosterMutation(() => call("team.bot.delete", { botId: id, compact: true }));
      } catch (error) {
        if (!bot(id)) state.bots.push(item);
        for (const old of priorRooms) {
          const room = state.rooms.find((room2) => room2.id === old.id);
          if (room) Object.assign(room, old);
        }
        selected2 = priorSelected;
        notice(error.message || "删除失败，请重试。");
        render();
      } finally {
        deletingBots.delete(id);
      }
    }
    async function removeRoomFromUI(id) {
      if (deletingRooms.has(id)) return;
      const index = state.rooms.findIndex((room) => room.id === id), item = state.rooms[index];
      if (!item) return;
      if (item.planning || state.jobs.some((job) => job.roomId === id && ["queued", "launching", "running", "waiting", "waiting_teammates"].includes(job.status))) {
        notice("请等待群聊任务完成后再删除。");
        return;
      }
      deletingRooms.add(id);
      const priorSelected = selected2;
      state.rooms = state.rooms.filter((room) => room.id !== id);
      if (editing && roomDraft?.id === id) closeSettings();
      if (selected2?.kind === "room" && selected2.id === id) {
        selected2 = null;
        closeDetails();
      }
      render();
      const fallback = selected2;
      try {
        await rosterMutation(() => call("team.room.delete", { roomId: id, compact: true }));
      } catch (error) {
        if (!state.rooms.some((room) => room.id === id)) state.rooms.splice(index, 0, item);
        if (selected2 === fallback) selected2 = priorSelected;
        notice(error.message || "删除群聊失败，请重试。");
        render();
      } finally {
        deletingRooms.delete(id);
      }
    }
    function createRoomFromUI(input3) {
      return rosterMutation(async () => {
        const { room } = await call("team.room.save", { ...input3, compact: true });
        if (!room?.id) throw Error("群聊没有创建成功，请重试。");
        state.rooms = state.rooms.filter((item) => item.id !== room.id);
        state.rooms.push(room);
        render();
        return room;
      });
    }
    const botCreator = createBotPage({
      host: app.querySelector(".conversation"),
      getBots: () => state.bots,
      models: () => call("team.models"),
      notice,
      onLibrary: (input3) => call("team.avatar.library", input3),
      onOpen: () => {
        if (editing) closeSettings();
        closeDetails();
        contextMenu.close();
      },
      onBack: () => newChat.show(),
      create: (input3) => rosterMutation(async () => {
        const result = await call("team.bot.save", { ...input3, compact: true });
        state.bots = state.bots.filter((bot2) => bot2.id !== result.bot.id);
        state.bots.push(result.bot);
        render();
        return result.bot;
      }),
      onCreated: (item) => select2("bot", item.id)
    });
    async function refresh() {
      if (closed || booting || rosterPending) return;
      if (refreshing) {
        // 连续同步（新建群聊后立即发送等）必须等到最新一轮快照，避免用旧成员表回选 Chief。
        refreshAgain = true;
        return refreshing;
      }
      refreshing = (async () => {
        do {
          refreshAgain = false;
          const epoch = refreshEpoch, reactionRead = reactions.beginRead(), response = await call("team.state", stateSync.request());
          if (closed) return;
          if (epoch !== refreshEpoch || rosterPending) {
            refreshAgain = !rosterPending;
            continue;
          }
          state = preferenceSaver.receive(appearanceSaver.overlay(stateSync.receive(response)));
          void nativeQuestions.sync();
          reactions.receive(reactionRead);
          render();
        } while (refreshAgain && !closed);
      })().finally(() => { refreshing = null; });
      return refreshing;
    }
    async function bootstrap(retry = false) {
      notice("");
      startup.innerHTML = '<span class="pi-startup-dot" aria-hidden="true"></span><span>正在载入机器人与会话…</span>';
      try {
        let progress = await invoke("team.startup", { retry });
        while (progress.phase === "loading" || progress.phase === "idle") {
          if (closed) return;
          startup.lastElementChild.textContent = progress.message;
          await new Promise((resolve2) => setTimeout(resolve2, 600));
          if (closed) return;
          progress = await invoke("team.startup", {});
        }
        if (progress.phase !== "ready") throw Error(progress.message || "DriFox Bot 尚未就绪。");
        let value;
        try {
          value = await invoke("team.bootstrap", { selection: selected2 });
        } catch {
          value = await invoke("team.state");
        }
        if (closed) return;
        state = appearanceSaver.overlay(value);
        selected2 = value.selection || selected2;
        render();
        startup.remove();
        app.removeAttribute("aria-busy");
        booting = false;
        activeRead.check();
        void nativeQuestions.sync();
        if (value.startupPreview) refresh().catch(() => {
        });
      } catch (error) {
        if (closed) return;
        startup.replaceChildren(el("span", error.message || "会话载入失败，请重试。"));
        const retry2 = el("button", "重新加载", "soft-button");
        retry2.onclick = () => {
          retry2.disabled = true;
          bootstrap(true);
        };
        startup.append(retry2);
        notice(error.message || String(error));
      }
    }
    let draft = null, roomDraft = null, editorDispose = null, confirming = null, sessionToken = 0, modelsReady = false;
    const fieldSavers = /* @__PURE__ */ new Map();
    let settingPending = 0;
    function renderHero() {
      const anchor = $("avatar-anchor");
      if (!anchor || !draft) return;
      const key = JSON.stringify([draft.id, draft.avatar, draft.color]);
      const old = anchor.querySelector(".bt-avatar-anchor");
      if (!old || anchor._avatarKey !== key) {
        anchor._avatarKey = key;
        const trigger = avatarTrigger(draft, () => {
          anchor.querySelector(".bt-avedit") ? closeAvatarEditor() : openAvatarEditor();
        }, 64);
        trigger.querySelector(".bt-avatar-trigger").setAttribute("aria-expanded", String(Boolean(anchor.querySelector(".bt-avedit"))));
        if (old) old.replaceWith(trigger);
        else anchor.prepend(trigger);
      }
      $("bs-name").textContent = draft.name || "新机器人";
      $("bs-sub").textContent = [draft.roleLabel, draft.private ? "私密 Bot" : "", draft.role === "Administrator" ? draft.agentMode === "agent" ? "主机器人 · 直接执行" : "主机器人 · 规划与分派" : ""].filter(Boolean).join(" · ") || "Bot";
    }
    function openAvatarEditor() {
      if (!draft) return;
      closeAvatarEditor();
      const editor = avatarEditor({ bot: draft, onSave: saveAvatar, onLibrary: (input3) => call("team.avatar.library", input3), onError: notice, onClose: closeAvatarEditor, anchor: $("avatar-anchor") });
      editorDispose = editor.dispose;
      $("avatar-anchor").append(editor.node);
      $("avatar-anchor").querySelector(".bt-avatar-trigger")?.setAttribute("aria-expanded", "true");
    }
    function closeAvatarEditor() {
      const anchor = $("avatar-anchor");
      if (!anchor) return;
      anchor.querySelector(".bt-avedit")?.remove();
      editorDispose?.();
      editorDispose = null;
      anchor.querySelector(".bt-avatar-trigger")?.setAttribute("aria-expanded", "false");
    }
    let appearanceFrame;
    function saveAvatar(patch) {
      if (!draft) return;
      draft = { ...draft, avatar: patch.avatar === void 0 ? draft.avatar ?? null : patch.avatar, color: patch.color === void 0 ? draft.color ?? null : patch.color };
      if (draft.id) {
        const b = bot(draft.id);
        if (b) Object.assign(b, { avatar: draft.avatar, color: draft.color });
        appearanceSaver.choose(draft.id, patch);
      }
      renderHero();
      clearTimeout(appearanceFrame);
      appearanceFrame = setTimeout(() => {
        chatKey = "";
        render();
      }, 80);
    }
    async function openBotSettings(value, openEditor) {
      modelsReady = false;
      draft = value ? { ...value } : { name: "", role: "Worker", instructions: "", memory: "", modelKey: "", avatar: null, color: null, private: false };
      const token = String((Number(sessionToken) || 0) + 1);
      sessionToken = Number(token);
      $("bot-id").value = draft.id || "";
      $("bot-name").value = draft.name || "";
      $("bot-role").value = draft.role || "Worker";
      $("bot-instructions").value = draft.instructions || "";
      $("bot-role-label").value = draft.roleLabel || "";
      $("bot-memory").value = draft.memory || "";
      $("bot-model").replaceChildren();
      const pending = el("option", "正在读取模型…");
      pending.value = "";
      pending.disabled = true;
      $("bot-model").append(pending);
      pickers.update();
      confirming = null;
      $("bot-delete").querySelector(".bt-bs-label").textContent = "删除机器人";
      $("bot-delete").removeAttribute("data-confirm");
      renderHero();
      openSettings("bot");
      syncBotControls();
      if (openEditor) openAvatarEditor();
      $("bot-work-dir").value = draft.workDir || "";
      resetInline("bot");
      pickers.update();
      fillDirectories().catch(() => {
      });
      try {
        const models = await call("team.models");
        if (sessionToken !== Number(token)) return;
        $("bot-model").replaceChildren();
        const option = el("option", "使用 DriFox 默认模型");
        option.value = "";
        $("bot-model").append(option);
        for (const model of models) {
          const opt = el("option", (model.providerName ? model.providerName + " / " : "") + (model.alias || model.label || String(model.key).split("/").pop()));
          opt.value = model.key;
          opt.title = model.key;
          opt.dataset.provider = model.providerName || model.providerId || "DriFox 模型";
          $("bot-model").append(opt);
        }
        if (draft.modelKey && !models.some((m) => m.key === draft.modelKey)) {
          const unavailable = el("option", "模型不可用 · " + draft.modelKey);
          unavailable.value = draft.modelKey;
          $("bot-model").append(unavailable);
        }
        $("bot-model").value = draft.modelKey || "";
        const fillThinking = (level = draft.thinkingLevel || "off") => {
          const current2 = models.find((m) => m.key === $("bot-model").value) || models.find((m) => m.isDefault) || models[0];
          $("bot-thinking").replaceChildren();
          for (const value2 of [.../* @__PURE__ */ new Set(["off", ...current2?.thinkingLevels || []])]) {
            const option2 = el("option", value2 === "off" ? "关闭" : value2);
            option2.value = value2;
            $("bot-thinking").append(option2);
          }
          $("bot-thinking").value = level;
        };
        fillThinking();
        $("bot-model").onchange = () => {
          fillThinking("off");
          saveBotPatch({ modelKey: $("bot-model").value, thinkingLevel: $("bot-thinking").value }).catch(() => {
            $("bot-model").value = draft.modelKey || "";
            fillThinking();
            pickers.update();
          });
        };
        modelsReady = true;
        pickers.update();
      } catch {
      }
    }
    async function fillDirectories() {
      const view = await call("team.workspaces");
      if (closed) return;
      const paths = [...new Set([view.current, ...(view.projects || []).map((p) => p.path)].filter(Boolean))];
      $("work-directories").replaceChildren(...paths.map((value) => {
        const option = el("option");
        option.value = value;
        return option;
      }));
    }
    function editBot(value) {
      if (!value?.id) {
        settingsRequest = false;
        return botCreator.show(value?.name || "");
      }
      return openBotSettings(value, false);
    }
    async function openMemoryPanel() {
      try {
        await features.memory(draft || current());
      } catch {
      }
    }
    $("memory-open").onclick = openMemoryPanel;
    $("bot-tools").onclick = () => window.driTools(draft.id);
    $("bot-mcp").onclick = () => features.mcp(draft?.id).catch(() => {
    });
    $("bot-secrets").onclick = () => features.secrets(draft?.id).catch(() => {
    });
    $("recovery-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.recovery().catch(() => {
      });
    };
    $("secrets-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.secrets().catch(() => {
      });
    };
    $("bot-agent-mode").onchange = () => saveBotPatch({ agentMode: $("bot-agent-mode").value }).catch(() => {
      $("bot-agent-mode").value = draft.agentMode || "planner";
    });
    $("bot-capabilities").onclick = () => features.capabilities(void 0, draft?.id).catch(() => {
    });
    $("bot-private").onclick = async () => {
      const token = sessionToken;
      $("bot-private").disabled = true;
      try {
        await saveBotPatch({ private: !draft.private });
      } catch (error) {
        notice(error.message);
      } finally {
        if (token === sessionToken) syncBotControls();
      }
    };
    function switchValue(id, value) {
      const checked = String(Boolean(value));
      if ($(id).getAttribute("aria-checked") !== checked) $(id).setAttribute("aria-checked", checked);
    }
    function syncBotControls() {
      if (!draft) return;
      const exists = Boolean(draft.id), main = draft.role === "Administrator";
      $("bot-agent-mode").value = draft.agentMode || "planner";
      $("bot-agent-mode").closest("label").hidden = !main;
      switchValue("bot-main", main);
      switchValue("bot-pinned", draft.pinned);
      switchValue("bot-hidden", draft.hidden);
      switchValue("bot-private", draft.private);
      $("bot-private").disabled = main || !exists;
      $("bot-private").title = main ? "主 Bot 不能设为私密。" : !exists ? "请先创建 Bot，再设置私密。" : "";
      $("bot-privacy-section").hidden = !exists || main;
      $("bot-main").disabled = main && state.bots.filter((b) => b.role === "Administrator").length === 1;
      $("bot-main").title = $("bot-main").disabled ? "团队至少保留一位主机器人，请先将另一位设为主机器人。" : "";
      for (const id of ["bot-abilities-section", "bot-memory-section", "bot-tasks-section", "bot-manage-section"]) $(id).hidden = !exists;
      $("bot-sidebar-section").hidden = !exists || main;
      $("bot-footer").hidden = exists;
      $("bot-save-status").textContent = exists ? "修改后自动保存" : "";
      $("bot-delete").hidden = main;
      $("memory-count").textContent = "管理记忆条目";
    }
    async function saveBotPatch(patch) {
      if (!draft?.id) {
        Object.assign(draft, patch);
        $("bot-role").value = draft.role || "Worker";
        renderHero();
        syncBotControls();
        return;
      }
      const id = draft.id, token = sessionToken;
      settingPending++;
      $("bot-save-status").textContent = "正在保存…";
      try {
        state = appearanceSaver.overlay(await call("team.bot.patch", { id, patch }));
        if (token === sessionToken && draft?.id === id) {
          Object.assign(draft, patch);
          renderHero();
          syncBotControls();
          pickers.update();
        }
        render();
      } catch (error) {
        throw error;
      } finally {
        settingPending--;
        if (token === sessionToken) $("bot-save-status").textContent = settingPending ? "正在保存…" : "修改后自动保存";
      }
    }
    async function saveRoomPatch(patch) {
      if (!roomDraft?.id) {
        Object.assign(roomDraft, patch);
        syncRoomControls();
        return;
      }
      const id = roomDraft.id, token = sessionToken;
      settingPending++;
      $("room-save-status").textContent = "正在保存…";
      try {
        state = await call("team.room.patch", { id, patch });
        if (token === sessionToken && roomDraft?.id === id) {
          roomDraft = structuredClone(state.rooms.find((r) => r.id === id));
          syncRoomControls();
        }
        render();
      } finally {
        settingPending--;
        if (token === sessionToken) $("room-save-status").textContent = settingPending ? "正在保存…" : "修改后自动保存";
      }
    }
    function inline(id, kind, key) {
      const node = $(id);
      let saved = node.value;
      fieldSavers.set(id, () => {
        saved = node.value;
      });
      const commit = async () => {
        if (!$(kind + "-id").value) return;
        const value = node.value, prior = saved, token = sessionToken;
        if (value === saved) return;
        if (node.required && !value.trim()) {
          node.value = prior;
          return;
        }
        saved = value;
        try {
          await (kind === "bot" ? saveBotPatch : saveRoomPatch)({ [key]: value });
        } catch {
          if (sessionToken === token && node.value === value) {
            node.value = prior;
            saved = prior;
          }
          $(kind + "-save-status").textContent = "保存失败，请修改后重试。";
        }
      };
      node.addEventListener("blur", commit);
      node.addEventListener("keydown", (event) => {
        if (event.isComposing) return;
        if (event.key === "Escape") {
          event.preventDefault();
          node.value = saved;
          node.blur();
        } else if (event.key === "Enter" && node.tagName !== "TEXTAREA") {
          event.preventDefault();
          node.blur();
        }
      });
    }
    function resetInline(kind) {
      for (const [id, reset] of fieldSavers) if (id.startsWith(kind + "-")) reset();
    }
    for (const [id, key] of Object.entries({ "bot-name": "name", "bot-role-label": "roleLabel", "bot-instructions": "instructions", "bot-work-dir": "workDir" })) inline(id, "bot", key);
    for (const [id, key] of Object.entries({ "room-name": "name", "room-notice": "notice", "room-work-dir": "workDir" })) inline(id, "room", key);
    $("bot-thinking").onchange = () => {
      if (modelsReady) saveBotPatch({ thinkingLevel: $("bot-thinking").value }).catch(() => {
        $("bot-thinking").value = draft.thinkingLevel || "off";
      });
    };
    $("bot-main").onclick = () => saveBotPatch({ role: draft.role === "Administrator" ? "Worker" : "Administrator" }).then(() => {
      $("bot-role").value = draft.role;
    }).catch(() => {
    });
    async function flags(kind, key) {
      const item = kind === "bot" ? draft : roomDraft;
      if (!item?.id) return;
      try {
        state = await call("team.pin", { kind, id: item.id, [key]: !item[key] });
        Object.assign(item, kind === "bot" ? bot(item.id) : state.rooms.find((r) => r.id === item.id));
        kind === "bot" ? syncBotControls() : syncRoomControls();
        render();
      } catch {
      }
    }
    for (const kind of ["bot", "room"]) for (const key of ["pinned", "hidden"]) $(kind + "-" + key).onclick = () => flags(kind, key);
    $("bot-schedules").onclick = () => features.schedules(void 0, draft?.id).catch(() => {
    });
    const pickers = createSettingsPickers({ app, $, workspaces: () => call("team.workspaces") });
    function editRoom(value) {
      sessionToken++;
      roomDraft = value ? structuredClone(value) : { name: "", notice: "", workDir: "", members: state.bots.filter((b) => !b.private).map((b) => b.id), adminId: state.bots.find((b) => b.role === "Administrator")?.id ?? null, executionMode: "parallel", replyMode: "admin", permissionMode: "inherit" };
      $("room-id").value = roomDraft.id || "";
      $("room-name").value = roomDraft.named === false ? "" : roomDraft.name;
      $("room-notice").value = roomDraft.notice || "";
      $("room-work-dir").value = roomDraft.workDir || "";
      confirming = null;
      $("room-delete").querySelector(".bt-bs-label").textContent = "删除群聊";
      $("room-delete").removeAttribute("data-confirm");
      $("room-add-picker").hidden = true;
      openSettings("room");
      syncRoomControls();
      resetInline("room");
      fillDirectories().catch(() => {
      });
    }
    function syncRoomControls() {
      const value = roomDraft;
      if (!value) return;
      const admin = bot(value.adminId), members = value.members.map(bot).filter(Boolean);
      $("room-avatar").replaceChildren(cluster(value, 64, false));
      $("rs-name").textContent = value.name || "新建群聊";
      $("rs-sub").textContent = members.length + " 位成员 · " + (admin ? "管理员 " + admin.name : "无管理员");
      $("room-admin").replaceChildren();
      const none = el("option", "无管理员");
      none.value = "";
      $("room-admin").append(none);
      for (const b of members) {
        const opt = el("option", b.name);
        opt.value = b.id;
        $("room-admin").append(opt);
      }
      $("room-admin").value = value.adminId || "";
      $("room-member-count").textContent = members.length;
      $("room-members").replaceChildren();
      for (const member of members) {
        const row4 = el("div", "", "bt-set-row bt-bs-row bt-gs-member"), who = el("button", "", "bt-gs-who");
        who.type = "button";
        who.append(avatar(member, 26, false, false), el("span", member.name, "bt-row-title"));
        who.onclick = () => {
          closeSettings();
          select2("bot", member.id);
        };
        row4.append(who);
        const leads = value.adminId === member.id;
        if (leads) who.append(el("span", "管理员", "bt-tag"));
        const lead = el("button", leads ? "取消" : "设为管理员", "bt-mini");
        lead.type = "button";
        lead.setAttribute("aria-label", leads ? "取消 " + member.name + " 的群管理员" : "将 " + member.name + " 设为群管理员");
        lead.onclick = () => saveRoomPatch({ adminId: leads ? null : member.id }).catch(() => {
        });
        row4.append(lead);
        if (members.length > 2) {
          const remove = el("button", "", "bt-x");
          remove.append(icon("CloseIcon"));
          remove.type = "button";
          remove.setAttribute("aria-label", "从群聊移除 " + member.name);
          remove.onclick = () => saveRoomPatch({ members: value.members.filter((id) => id !== member.id), ...leads ? { adminId: null } : {} }).catch(() => {
          });
          row4.append(remove);
        }
        $("room-members").append(row4);
      }
      $("room-execution").value = value.executionMode;
      $("room-reply").value = admin ? value.replyMode : "everyone";
      $("room-tools").disabled = !value.id;
      for (const button4 of $("room-form").querySelectorAll("[data-reply]")) {
        button4.setAttribute("aria-pressed", String(button4.dataset.reply === $("room-reply").value));
        button4.disabled = button4.dataset.reply === "admin" && !admin;
      }
      $("room-reply-hint").textContent = ($("room-reply").value === "admin" ? "普通消息先交给管理员，由它 @成员分派。" : "普通消息交给所有执行成员。") + " @提及始终决定谁回复。";
      $("room-admin-hint").textContent = admin ? admin.name + " 管理群聊，负责分派与汇总，不作为本群的执行成员。" : "未设置管理员，普通消息由所有执行成员回复。";
      switchValue("room-pinned", value.pinned);
      switchValue("room-hidden", value.hidden);
      $("room-sidebar-section").hidden = !value.id;
      $("room-manage-section").hidden = !value.id;
      $("room-footer").hidden = Boolean(value.id);
      $("room-save-status").textContent = value.id ? "修改后自动保存" : "";
      pickers.update();
      const outside = state.bots.filter((b) => !b.private && !value.members.includes(b.id));
      $("room-add-member").hidden = !outside.length;
      const picker = $("room-add-picker");
      picker.replaceChildren();
      for (const b of outside) {
        const add = el("button", "", "bt-set-row bt-bs-row bt-gs-pick");
        add.type = "button";
        add.append(avatar(b, 26, false, false), el("span", b.name, "bt-set-copy"), el("span", "添加", "bt-set-hint"));
        add.onclick = () => {
          picker.hidden = true;
          saveRoomPatch({ members: [...roomDraft.members, b.id] }).catch(() => {
          });
        };
        picker.append(add);
      }
    }
    $("room-add-member").prepend(icon("PlusIcon"));
    $("room-add-member").onclick = () => {
      $("room-add-picker").hidden = !$("room-add-picker").hidden;
    };
    $("room-execution").onchange = () => saveRoomPatch({ executionMode: $("room-execution").value }).catch(() => syncRoomControls());
    $("room-tools").onclick = () => window.driTools(roomDraft.id);
    for (const button4 of $("room-form").querySelectorAll("[data-reply]")) button4.onclick = () => saveRoomPatch({ replyMode: button4.dataset.reply }).catch(() => syncRoomControls());
    for (const [id, name] of Object.entries({ "new": "PlusIcon", "add-bot": "PlusIcon", "add-room": "ChatsIcon", "search-toggle": "SearchIcon", edit: "GearIcon", plus: "PlusIcon", dictate: "MicIcon", "continuous-voice": "VoiceIcon", reference: "ChatsIcon", schedule: "ClockIcon", attach: "PaperclipIcon", submit: "ArrowUpIcon", share: "ShareIcon", "close-details": "CloseIcon", "close-tasks": "CloseIcon" })) $(id).prepend(icon(name));
    for (const id of ["bot-duplicate", "bot-delete", "room-delete"]) $(id).querySelector(".bt-chevron").append(icon("ChevronRightIcon"));
    const brand = el("span", "", "bt-brand-whale");
    brand.append(avatar({ avatar: { shape: MAIN_LOOK.shape }, color: MAIN_LOOK.color }, 22, false, false));
    $("brand").prepend(brand);
    $("native").hidden = true;
    $("search-wrap").prepend(icon("SearchIcon"));
    $("dismiss").append(icon("CloseIcon"));
    $("memory-close").append(icon("ChevronLeftIcon"));
    $("dismiss").onclick = () => notice("");
    $("add-bot").onclick = () => {
      $("new-menu").hidden = true;
      editBot();
    };
    $("add-room").onclick = () => {
      $("new-menu").hidden = true;
      editRoom();
    };
    $("search-toggle").title = "搜索 Bot、群聊和消息（Ctrl+K）";
    $("search-toggle").setAttribute("aria-label", "搜索 Bot、群聊和消息");
    $("search-toggle").onclick = () => chatSearch.open();
    $("search").oninput = render;
    const editCurrent = () => {
      if (editing) {
        closeSettings();
        return;
      }
      const value = current();
      if (value) selected2.kind === "room" ? editRoom(value) : editBot(value);
    };
    $("edit").onclick = editCurrent;
    function closeSettings() {
      if (settingsFormKind) {
        features.settings(settingsFormKind === "bot" ? "bots" : "groups").catch(() => {
        });
        return;
      }
      pickers.close();
      detailsPreview.reset();
      sessionToken++;
      editing = false;
      closeAvatarEditor();
      for (const kind of ["bot", "room"]) {
        const form = $(kind + "-form");
        if (form) $(kind + "-dialog").append(form);
      }
      $("settings-body").hidden = true;
      $("detail-top").hidden = false;
      $("detail-id").hidden = false;
      $("detail-tabs").hidden = false;
      $("detail-body").hidden = false;
      for (const id of ["detail-top", "detail-id", "detail-tabs", "detail-body"]) $(id).dataset.move = "in";
      renderDetails();
    }
    function openSettings(kind) {
      closeDetailAvatar();
      if (settingsRequest) {
        settingsRequest = false;
        const form2 = $(kind + "-form"), name = kind === "bot" ? draft?.name || "新 Bot" : roomDraft?.name || "新建群聊";
        features.presentEntity(kind, name, form2, () => {
          pickers.close();
          sessionToken++;
          closeAvatarEditor();
          $(kind + "-dialog").append(form2);
          editing = false;
          settingsFormKind = null;
        });
        settingsFormKind = kind;
        editing = true;
        return;
      }
      detailsPreview.close();
      editing = true;
      drawer.set(true);
      for (const id of ["detail-id", "detail-tabs", "detail-body"]) $(id).hidden = true;
      $("detail-top").hidden = false;
      for (const other of ["bot", "room"]) {
        const form2 = $(other + "-form");
        if (form2) $(other + "-dialog").append(form2);
      }
      const body = $("settings-body");
      body.dataset.move = "in";
      body.hidden = false;
      body.replaceChildren();
      const head = el("div", "", "bt-subhead"), back = el("button", "", "bt-icon-btn");
      back.type = "button";
      back.setAttribute("aria-label", "返回详情");
      back.append(icon("ChevronLeftIcon"));
      back.onclick = closeSettings;
      head.append(back, el("span", kind === "bot" ? "机器人设置" : "群聊设置", "bt-subhead-title"));
      const form = $(kind + "-form");
      if (form) body.append(head, form);
      else body.append(head);
    }
    function renderDetails() {
      const item = current();
      if (!item) return;
      if (renamingTarget?.id === item.id && $("detail-id").querySelector("input")) return;
      const idBox = $("detail-id"), nextHeader = JSON.stringify([selected2, item.name, item.role, item.roleLabel, item.avatar, item.color, item.members?.map((id) => {
        const b = bot(id);
        return [id, b?.avatar, b?.color];
      }), renamingTarget]);
      if (nextHeader !== detailHeaderKey) {
        detailHeaderKey = nextHeader;
        const savedAnchor = selected2.kind === "bot" && idBox.querySelector('[data-detail-avatar="' + CSS.escape(item.id) + '"]');
        if (!savedAnchor) closeDetailAvatar();
        idBox.replaceChildren();
        if (selected2.kind === "room") idBox.append(cluster(item, 64));
        else {
          const fresh = avatarTrigger(item, () => toggleDetailAvatar(savedAnchor || fresh, item), 80);
          fresh.dataset.detailAvatar = item.id;
          if (savedAnchor) {
            savedAnchor.querySelector(".bt-avatar-trigger").replaceWith(fresh.querySelector(".bt-avatar-trigger"));
            savedAnchor.querySelector(".bt-avatar-trigger").setAttribute("aria-expanded", String(Boolean(detailAvatarEditor)));
            idBox.append(savedAnchor);
          } else idBox.append(fresh);
        }
        if (renamingTarget?.id === item.id) {
          const target2 = { ...renamingTarget }, field5 = el("input", "", "pi-detail-rename");
          field5.value = item.named === false ? "" : item.name;
          field5.maxLength = 200;
          field5.required = target2.kind === "bot";
          field5.setAttribute("aria-label", target2.kind === "room" ? "重命名群聊" : "重命名 Bot");
          let saving = false, cancelled = false;
          const commit = async () => {
            if (saving || cancelled) return;
            const name = field5.value.trim();
            if (target2.kind === "bot" && !name) {
              renamingTarget = null;
              renderDetails();
              return;
            }
            if (name === item.name) {
              renamingTarget = null;
              renderDetails();
              return;
            }
            saving = true;
            field5.disabled = true;
            try {
              state = appearanceSaver.overlay(await call("team." + target2.kind + ".patch", { id: target2.id, patch: { name } }));
              renamingTarget = null;
              render();
            } catch {
              saving = false;
              field5.disabled = false;
              field5.focus();
            }
          };
          field5.onblur = () => {
            commit().catch(() => {
            });
          };
          field5.onkeydown = (event) => {
            if (event.isComposing) return;
            if (event.key === "Escape") {
              event.preventDefault();
              cancelled = true;
              renamingTarget = null;
              renderDetails();
            } else if (event.key === "Enter") {
              event.preventDefault();
              commit().catch(() => {
              });
            }
          };
          idBox.append(field5);
        } else {
          const name = el("button", item.name, "bt-drawer-name");
          name.type = "button";
          name.setAttribute("aria-label", "重命名 " + item.name);
          name.onclick = () => {
            closeDetailAvatar();
            renamingTarget = { ...selected2 };
            renderDetails();
            const field5 = idBox.querySelector("input");
            field5?.focus();
            field5?.select();
          };
          idBox.append(name);
        }
        if (selected2.kind === "room" || selected2.kind === "bot") idBox.append(el("div", selected2.kind === "room" ? "群聊" : item.roleLabel || (item.role === "Administrator" ? "管理员 · 规划与执行" : "执行成员"), "bt-drawer-role"));
      }
      stopAvatarMotion.sync(state);
      $("detail-tabs").hidden = selected2.kind !== "bot";
      if (selected2.kind === "bot") {
        detailRoomKey = "";
        delete $("detail-body").dataset.room;
        detailsPreview.render(item);
        return;
      }
      detailsPreview.reset();
      const work = memberWork(state, item), roomKey = JSON.stringify([item.id, item.planning, item.stoppingWork, item.pausedRelays?.length, item.notice, item.workDir, item.permissionMode, item.pinned, work.map((e) => [e.id, e.bot.name, e.bot.avatar, e.bot.color, e.job?.id, e.job?.status, e.job?.currentTool, e.job?.currentToolStatus, e.job?.activityPhase, e.job?.progress, e.job?.toolCalls, e.here])]);
      if (roomKey === detailRoomKey && $("detail-body").dataset.room === item.id) return;
      detailRoomKey = roomKey;
      $("detail-body").dataset.room = item.id;
      const body = $("detail-body");
      body.removeAttribute("role");
      body.removeAttribute("aria-labelledby");
      body.replaceChildren();
      body.append(el("div", "群公告", "bt-section-title"), aboutContent(item.notice || "尚未填写", { open: openRoomAbout.has(item.id), onToggle: (value) => value ? openRoomAbout.add(item.id) : openRoomAbout.delete(item.id) }));
      const folder2 = el("button", "工作目录：" + (item.workDir || "跟随 DriFox 当前工作区"), "bt-more");
      folder2.onclick = () => editRoom(item);
      body.append(folder2);
      const permission = el("button", "管理成员工具", "bt-more");
      permission.type = "button";
      permission.onclick = () => window.driTools(item.id);
      body.append(permission);
      body.append(el("p", "输入 @成员名 指定回答者，或用 @all 邀请所有成员。右上角的「免授权」对所有成员生效。终端命令可能修改文件或联网。如需纯讨论，在「＋」中选择「仅对话」。", "pi-relay-help"));
      const workspaceEntry = el("button", "打开工作台", "bt-more");
      workspaceEntry.type = "button";
      workspaceEntry.onclick = () => invoke("drifox.action",{button:"workspace"});
      body.append(workspaceEntry);
      const groupMemory = el("button", "群聊记忆", "bt-more");
      groupMemory.type = "button";
      groupMemory.onclick = () => features.memory(item, { group: true }).catch((error) => notice(error.message));
      body.append(groupMemory);
      if (selected2.kind === "room") {
        const members = el("div", "", "bt-members");
        const memberHead = el("div", "", "pi-member-heading");
        memberHead.append(el("div", "成员 · " + item.members.length, "bt-section-title"));
        const stopping = item.stoppingWork || stoppingGroups.has(item.id), stopAll = el("button", stopping ? "正在停止…" : "全部停止", "bt-mini");
        stopAll.type = "button";
        stopAll.setAttribute("aria-label", "停止本群全部工作");
        stopAll.disabled = Boolean(stopping) || !groupWorking(item);
        stopAll.onclick = () => stopRoomWork(item).catch(() => {
        });
        memberHead.append(stopAll);
        members.append(memberHead);
        for (const entry of work) {
          const { id, bot: member, job, here } = entry, line = el("div", "", "pi-member-row"), who = el("button", "", "bt-member-name"), copy2 = el("span", "", "pi-member-copy"), name = el("span", member.name);
          who.type = "button";
          if (id === item.adminId) name.append(el("span", "管理员", "bt-tag"));
          copy2.append(name, el("span", job ? (here ? "" : "其他会话 · ") + activityLabel(job) : member.planning ? "正在安排分工" : "空闲", "pi-member-action"));
          who.append(avatar(member, 26), copy2);
          who.onclick = () => {
            select2("bot", id);
            renderDetails();
          };
          line.append(who);
          if (here && job) {
            const stop = el("button", "停止", "bt-mini");
            stop.type = "button";
            stop.setAttribute("aria-label", "停止 " + member.name + " 的群聊任务");
            stop.onclick = async () => {
              stop.disabled = true;
              try {
                await call("team.job.cancel", { jobId: job.id });
                await refresh();
              } catch {
                stop.disabled = false;
              }
            };
            line.append(stop);
          }
          if (here && job?.status === "waiting" && job.sessionId) {
            const approval = el("button", "查看工具调用 ›", "pi-member-approval");
            approval.type = "button";
            approval.onclick = async () => {
              try {
                await call("team.session.open", { sessionId: job.sessionId });
              } catch {
              }
            };
            line.append(approval);
          }
          members.append(line);
        }
        body.append(members);
      }
      const pin = el("button", item.pinned ? "取消置顶" : "置顶聊天", "bt-more");
      pin.onclick = async () => {
        try {
          state = await call("team.pin", { kind: selected2.kind, id: item.id, pinned: !item.pinned });
          render();
        } catch {
        }
      };
      body.append(pin);
      const tasks = el("button", "执行任务", "bt-more");
      tasks.onclick = () => {
        $("task-drawer").hidden = false;
        $("task-drawer").querySelector("h2").textContent = "执行任务";
        renderJobs();
      };
      body.append(tasks);
    }
    function memberToken(member) {
      const token = el("button", "", "bt-token");
      token.type = "button";
      token.title = member.name;
      token.dataset.botId = member.id;
      token.setAttribute("aria-label", "打开机器人：" + member.name);
      token.append(avatar(member, 16, false, false), el("span", member.name));
      token.style.color = inkTextOf(member);
      token.onclick = () => select2("bot", member.id);
      return token;
    }
    function memorySuggestion(line, targetId) {
      const suggestion = line.memorySuggestion;
      const panel = el("section", "", "dri-memory-suggestion");
      const scope = suggestion.scope === "group" ? "本群记忆" : "当前 Bot 的记忆";
      const title = el("strong", (suggestion.replaceId ? "更新" : "加入") + scope + "？");
      panel.append(title);
      if (suggestion.before) panel.append(el("del", suggestion.before));
      panel.append(el("p", (suggestion.topic ? suggestion.topic + " · " : "") + suggestion.text));
      const controls = el("div");
      for (const [action, label] of [["dismiss", "忽略"], ["save", suggestion.replaceId ? "确认更新" : "记住"]]) {
        const button = el("button", label, "dri-action");
        button.type = "button";
        button.dataset.memory = action;
        button.onclick = async () => {
          for (const b of controls.children) b.disabled = true;
          try {
            await call("team.memory.decide", { targetId, lineId:line.id, suggestion, action });
            await refresh();
          } catch (error) {
            notice(error.message);
            for (const b of controls.children) b.disabled = false;
          }
        };
        controls.append(button);
      }
      panel.append(controls);
      return panel;
    }
    function assignmentMarkup(line) {
      if (line.assignments?.length) {
        const board = el("section", "", "dri-assignments");
        board.setAttribute("aria-label", "分工进度");
        const names = new Map(line.assignments.map(step => [step.botId, step.name]));
        const done = line.assignments.filter(step => step.status === "completed").length;
        board.append(el("strong", "分工进度  " + done + " / " + line.assignments.length));
        const labels = { queued:"待执行", running:"执行中", completed:"已交回", failed:"失败",
                         blocked:"受阻", cancelled:"已停止", interrupted:"已中断", error:"失败" };
        for (const step of line.assignments) {
          const part = el("div", "", "dri-step");
          part.dataset.status = step.status;
          part.append(el("b", step.name), el("span", step.reused ? "沿用结果" : labels[step.status] || step.status), el("p", step.task));
          if (step.dependsOn?.length) {
            const deps = step.dependsOn.map(id => names.get(id) || "未知成员");
            part.append(el("small", "上游 · " + deps.join("、")));
          }
          if (step.error) part.append(el("small", step.error, "dri-step-error"));
          board.append(part);
        }
        return board;
      }
      if (!line.coordinator || !Array.isArray(line.assignedBotIds)) return null;
      const ids = [...new Set(line.assignedBotIds)], members = ids.map((id) => ({ id, member: bot(id) }));
      if (!members.length) return null;
      const row4 = el("div", "", "bt-assignment-members");
      row4.setAttribute("aria-label", "本次分派成员");
      row4.append(el("span", "已分派给", "bt-assignment-label"));
      for (const { id, member } of members) {
        if (member) row4.append(memberToken(member));
        else {
          const missing = el("span", "已移除成员", "bt-chip");
          missing.dataset.botId = id;
          row4.append(missing);
        }
      }
      return row4;
    }
    function mentionMarkup(text) {
      const wrap = el("span"), source = String(text ?? "");
      let last = 0;
      for (const span of mentionSpans(source, state.bots)) {
        wrap.append(document.createTextNode(source.slice(last, span.start)));
        if (span.all) wrap.append(document.createTextNode(source.slice(span.start, span.end)));
        else {
          wrap.append(memberToken(span.bot));
        }
        last = span.end;
      }
      wrap.append(document.createTextNode(source.slice(last)));
      return wrap;
    }
    function inkTextOf(botValue) {
      const color = botValue?.color || (botValue?.role === "Administrator" ? "deepseek" : defaultColor(String(botValue?.id || "")));
      return inkText(color);
    }
    function reactionPill(line) {
      const pill = el("button", line.reaction, "bt-react pi-reaction-pill");
      pill.type = "button";
      pill.title = "点击移除我的表情回应";
      pill.setAttribute("aria-label", "移除表情 " + line.reaction);
      const target2 = { ...selected2 };
      pill.onclick = () => reactions.toggle(target2, line, line.reaction);
      return pill;
    }
    function messageActions(text, line) {
      const row4 = el("div", "", "bt-tools"), reactionTarget = { ...selected2 };
      row4._reactionLine = line;
      const actionIcon = (name) => {
        const glyph = icon(name);
        glyph.classList.add("pi-message-action-icon");
        glyph.setAttribute("width", "20");
        glyph.setAttribute("height", "20");
        glyph.setAttribute("viewBox", name === "DotsIcon" ? "3 3 14 14" : "1 1 18 18");
        return glyph;
      };
      const react = el("button", "", "bt-tool");
      react.type = "button";
      react.title = "添加反应";
      react.setAttribute("aria-label", "添加反应");
      react.setAttribute("aria-expanded", "false");
      react.append(actionIcon("SmileIcon"));
      const reply = el("button", "", "bt-tool");
      reply.type = "button";
      reply.title = "回复";
      reply.setAttribute("aria-label", "回复这条消息");
      reply.append(actionIcon("ReplyIcon"));
      const more = el("button", "", "bt-tool");
      more.type = "button";
      more.title = "更多";
      more.setAttribute("aria-label", "更多消息操作");
      more.setAttribute("aria-expanded", "false");
      more.append(actionIcon("DotsIcon"));
      const reactionBar = el("div", "", "bt-react-strip");
      reactionBar.hidden = true;
      for (const emoji of recentEmoji()) {
        const b = el("button", emoji);
        b.type = "button";
        b.setAttribute("aria-label", emoji);
        b.setAttribute("aria-pressed", String(line?.reaction === emoji));
        b.onclick = () => {
          reactionBar.hidden = true;
          react.setAttribute("aria-expanded", "false");
          if (!line?.id) return;
          rememberEmoji(emoji);
          reactions.toggle(reactionTarget, row4._reactionLine, emoji);
        };
        reactionBar.append(b);
      }
      const moreMenu = el("div", "", "bt-menu");
      moreMenu.hidden = true;
      moreMenu.setAttribute("role", "menu");
      moreMenu.setAttribute("aria-label", "消息操作");
      const copy2 = el("button", "", "bt-menu-item");
      copy2.type = "button";
      copy2.setAttribute("role", "menuitem");
      copy2.append(icon("CopyIcon"), el("span", "复制", "bt-menu-label"));
      let resetCopy;
      copy2.onclick = async () => {
        try {
          await window.driCopy(text);
          // 在原按钮上反馈，避免常驻通知遮住紧接着打开的聊天查找。
          clearTimeout(resetCopy);
          copyAction.replaceChildren(actionIcon("CheckIcon"));
          copyAction.title = "已复制";
          copyAction.setAttribute("aria-label", "消息已复制");
          resetCopy = setTimeout(() => {
            copyAction.replaceChildren(actionIcon("CopyIcon"));
            copyAction.title = "复制";
            copyAction.setAttribute("aria-label", "复制消息");
          }, 1600);
        } catch (error) {
          notice(error.message || String(error));
        }
        moreMenu.hidden = true;
        more.setAttribute("aria-expanded", "false");
      };
      const download3 = el("button", "", "bt-menu-item");
      download3.type = "button";
      download3.setAttribute("role", "menuitem");
      download3.append(icon("DownloadIcon"), el("span", "下载", "bt-menu-label"));
      download3.onclick = () => {
        download("message.md", text, "text/markdown");
        moreMenu.hidden = true;
        more.setAttribute("aria-expanded", "false");
      };
      const read = el("button", "朗读 / Read aloud", "bt-menu-item");
      read.type = "button";
      read.setAttribute("role", "menuitem");
      read.onclick = () => {
        voice.speak(text);
        moreMenu.hidden = true;
      };
      const stopRead = el("button", "停止朗读", "bt-menu-item");
      stopRead.type = "button";
      stopRead.onclick = () => voice.stop();
      moreMenu.append(copy2, download3);
      if (state.capabilities?.speech) moreMenu.append(read,stopRead);
      if (selected2?.kind === "bot") {
        const botId = selected2.id, section2 = el("details", "", "pi-learning-menu"), summary = el("summary", "工作经验"), show2 = el("button", "查看工作经验", "bt-menu-item"), review = el("button", "复盘经验", "bt-menu-item");
        const count = (state.learningNews?.pending || []).filter((p) => p.botId === botId).length;
        if (count) summary.append(el("span", String(count), "pi-learning-count"));
        for (const b of [show2, review]) {
          b.type = "button";
          b.setAttribute("role", "menuitem");
        }
        show2.onclick = () => {
          moreMenu.hidden = true;
          more.setAttribute("aria-expanded", "false");
          learningUI.show(botId);
        };
        review.onclick = () => {
          moreMenu.hidden = true;
          more.setAttribute("aria-expanded", "false");
          learningUI.review(botId);
        };
        section2.append(summary, show2, review);
        moreMenu.append(section2);
      }
      const copyAction = el("button", "", "bt-tool");
      copyAction.type = "button";
      copyAction.title = "复制";
      copyAction.setAttribute("aria-label","复制消息");
      copyAction.append(actionIcon("CopyIcon"));
      copyAction.onclick = copy2.onclick;
      row4.append(copyAction, reply, react, more, reactionBar, moreMenu);
      react.onclick = () => {
        reactionBar.hidden = !reactionBar.hidden;
        if (!reactionBar.hidden) {
          const above = row4.getBoundingClientRect().top - $("chat").getBoundingClientRect().top;
          reactionBar.toggleAttribute("data-below", above < reactionBar.offsetHeight + 10);
        }
        moreMenu.hidden = true;
        react.setAttribute("aria-expanded", String(!reactionBar.hidden));
        more.setAttribute("aria-expanded", "false");
      };
      more.onclick = () => {
        moreMenu.hidden = !moreMenu.hidden;
        reactionBar.hidden = true;
        more.setAttribute("aria-expanded", String(!moreMenu.hidden));
        if (!moreMenu.hidden) {
          const chat = $("chat").getBoundingClientRect();
          const box = row4.getBoundingClientRect();
          const above = box.top - chat.top, below = chat.bottom - box.bottom;
          const openAbove = below < moreMenu.scrollHeight + 10 && above > below;
          moreMenu.toggleAttribute("data-above", openAbove);
          moreMenu.style.maxHeight = Math.max(50, (openAbove ? above : below) - 10) + "px";
        }
        react.setAttribute("aria-expanded", "false");
      };
      reply.onclick = () => {
        const original = activity?.enabled() && activity.original(line?.id);
        if (!original) return insertQuote($("content"), text);
        if (activity.replyId()) activity.clearReply();
        if (referencesDraft.length >= 5 && !referencesDraft.some(r => r.reply)) {
          return notice("最多引用 5 条消息。");
        }
        clearMessageReply();
        const excerpt = activity.messagePreview(original);
        const preview = Array.from(excerpt).slice(0, 40).join("");
        referencesDraft.push({id:selected2.id, lineId:original.id, who:original.who, reply:true,
          name:"回复 · " + preview + (preview.length < excerpt.length ? "…" : "")});
        renderDraft();
        $("content").focus({preventScroll:true});
      };
      return row4;
    }
    function closeDetails() {
      drawer.set(false);
    }
    $("title").onclick = () => {
      if (activity.enabled()) return activity.toggle();
      if (memoryTarget && current()) {
        features.memory(current(), { group: selected2?.kind === "room" }).catch((error) => notice(error.message));
        return;
      }
      if (editing) closeSettings();
      drawer.set(!drawer.isOpen());
      if (drawer.isOpen()) renderDetails();
    };
    $("close-details").onclick = () => {
      if (editing) closeSettings();
      closeDetails();
    };
    $("close-tasks").onclick = () => {
      $("task-drawer").hidden = true;
    };
    $("share").onclick = async () => {
      const item = current();
      const lines = chatLines(selected2.kind, item);
      try {
        await window.driCopy(lines.map((l) => "**" + l.who + ":** " + readable(l.text)).join("\n\n"));
      } catch (error) {
        notice(error.message);
      }
    };
    function setPlus(open) {
      const node = $("plus-menu"), anchor = $("plus"), r = $("send").getBoundingClientRect();
      anchor.setAttribute("aria-expanded", String(open));
      node.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 210)) + "px";
      node.style.maxHeight = Math.max(80, r.top - 20) + "px";
      node.style.top = "auto";
      node.style.bottom = window.innerHeight - r.top + 8 + "px";
      menuVisible(node, open);
    }
    function showLocalPanel(title, text) {
      $("task-drawer").hidden = false;
      $("task-drawer").querySelector("h2").textContent = title;
      $("jobs").replaceChildren(el("p", text));
    }
    const newChat = createNewChat({
      host: app.querySelector(".conversation"),
      trigger: $("new"),
      getBots: () => state.bots,
      avatar,
      openDepartment: () => sidebarSections.newDepartment(),
      openTeam: () => features.settings("presets").catch(error => notice(error.message)),
      onOpen: () => {
        notice("");
        if (editing) closeSettings();
        closeDetails();
        contextMenu.close();
        $("plus-menu").hidden = true;
      },
      openBot: (item, kind = "bot") => select2(kind, item.id),
      openSettings: (name) => editBot({ name, role: "Worker", instructions: "", memory: "", modelKey: "", avatar: null, color: null }),
      createRoom: async (input3) => {
        try {
          return await createRoomFromUI(input3);
        } catch (error) {
          notice("");
          throw error;
        }
      },
      send: (target2, content) => {
        outbox.submit(target2, content, [], []);
        transcriptNavigation.latest();
      }
    });
    $("list").addEventListener("click", () => newChat.close());
    $("new").onclick = newChat.show;
    $("plus-menu").addEventListener("click", event => {
      if (event.target.closest("button")) setPlus(false);
    });
    $("plus").onclick = () => setPlus($("plus").getAttribute("aria-expanded") !== "true");
    shadow.addEventListener("click", (event) => {
      if (!event.composedPath().includes($("plus")) && !event.composedPath().includes($("plus-menu"))) {
        setPlus(false);
      }
      if (!event.composedPath().includes($("account")) && !event.composedPath().includes($("settings-menu"))) menuVisible($("settings-menu"), false);
      if (!event.composedPath().includes($("new")) && !event.composedPath().includes($("new-menu"))) $("new-menu").hidden = true;
    });
    const menuKey = (event) => {
      if (event.key !== "Escape") return;
      for (const [id, trigger] of [["plus-menu", "plus"], ["settings-menu", "account"]]) {
        const menu = $(id);
        if (!menu.hidden && !menu.hasAttribute("data-leaving")) {
          event.preventDefault();
          event.stopPropagation();
          if (id === "plus-menu") setPlus(false);
          else menuVisible(menu, false);
          $(trigger).focus();
          return;
        }
      }
    };
    document.addEventListener("keydown", menuKey, true);
    const filePicker = el("input");
    filePicker.type = "file";
    filePicker.multiple = true;
    filePicker.hidden = true;
    filePicker.setAttribute("data-pi-attachment-picker", "");
    app.append(filePicker);
    $("attach").onclick = async (event, prompt) => {
      setPlus(false);
      const target = selected2;
      try {
        const picked = await call("drifox.attach");
        if (target !== selected2 || !picked.length) return;
        checkAttachmentBatch(attachmentsDraft, picked);
        attachmentsDraft.push(...picked);
        if (prompt && !$("content").value.trim()) {
          $("content").value = prompt;
          $("content").dispatchEvent(new Event("input",{bubbles:true}));
        }
        renderDraft();
        $("content").focus();
      } catch (error) { notice(error.message); }
    };
    $("content").required = false;
    $("send").before($("attachments-draft"));
    const attachmentComposer = createAttachmentComposer({ input: $("content"), dropTarget: app.querySelector(".composer-wrap"), picker: filePicker, call, getTarget: () => selected2, getAttachments: () => attachmentsDraft, add: (file) => {
      attachmentsDraft.push(file);
      renderDraft();
    }, onChange: renderDraft, notice, onBusy: (busy2) => {
      if (busy2) $("send").setAttribute("aria-busy", "true");
      else $("send").removeAttribute("aria-busy");
      updateComposerAction();
    } });
    $("schedule").onclick = () => {
      setPlus(false);
      const prompt = $("content").value.trim();
      const fromDraft = prompt && !/^\/(?:btw|side)(?:\s|$)/i.test(prompt) &&
        !attachmentsDraft.length && !referencesDraft.length;
      if (fromDraft && chatOnly) return notice("仅对话只适用于本次发送。请先取消仅对话，再设置定时任务。");
      if (fromDraft && window.driCheckMaterial?.()) return notice("请补充材料后再创建定时任务。");
      const task = fromDraft ? {prompt} : null;
      features.schedules(task, void 0, selected2).catch(error => notice(error.message));
    };
    function clearMessageReply() {
      if (!referencesDraft.some(r => r.reply)) return;
      referencesDraft = referencesDraft.filter(r => !r.reply);
      renderDraft();
    }
    function renderDraft() {
      const box2 = $("attachments-draft");
      box2.replaceChildren();
      box2.hidden = !attachmentsDraft.length && !referencesDraft.length;
      for (const file of attachmentsDraft) box2.append(attachmentCard(file, { remove: () => {
        const index = attachmentsDraft.indexOf(file);
        if (index >= 0) attachmentsDraft.splice(index, 1);
        releaseAttachmentDraft(file);
        renderDraft();
      }, retry: () => attachmentComposer.retry(file) }));
      referencesDraft.forEach((value, index) => {
        const chip = el("button", value.name, "draft-chip dri-reference-chip");
        chip.append(icon("CloseIcon"));
        chip.setAttribute("aria-label", "移除引用 " + value.name);
        chip.title = value.reply ? value.name : value.who + " · " + value.text;
        if (value.reply) {
          chip.dataset.replyTo = value.lineId;
          chip.setAttribute("aria-label", "取消" + value.name);
        }
        chip.type = "button";
        chip.onclick = () => {
          referencesDraft.splice(index, 1);
          renderDraft();
        };
        box2.append(chip);
      });
      attachmentComposer.sync();
    }
    $("reference").onclick = () => {
      setPlus(false);
      if (referencesDraft.length >= 5) return notice("最多引用 5 条消息。");
      const target = selected2.id;
      chooseBotReference(app, state, target, ref => {
        if (target !== selected2?.id) return;
        const index = referencesDraft.findIndex(r => r.id === ref.id && r.lineId === ref.lineId);
        if (index >= 0) referencesDraft[index] = ref;
        else referencesDraft.push(ref);
        renderDraft();
        $("content").focus({preventScroll:true});
      });
    };
    function updateChatColors() {
      applyChatColors($("transcript"), selected2?.kind === "bot" ? current() : null, state.prefs, app.hasAttribute("data-ds-dark-theme"));
    }
    const preferenceSaver = createPreferenceSaver({ getState: () => state, save: (input3) => invoke("team.prefs", input3), onBoundary: () => {
      refreshEpoch++;
    }, onChange: () => {
      stopTheme.update();
      applyPreferences(app, state.prefs);
      updateChatColors();
      render();
    } });
    window.driRecolor = () => applyPreferences(app, state.prefs);
    const stopTheme = followHostTheme({ app, invoke, getPreferences: () => state.prefs, savePreferences: (input3) => preferenceSaver.choose(input3), onChange: () => {
      applyPreferences(app, state.prefs);
      updateChatColors();
      queueMicrotask(() => {
        if (!closed && !booting) render();
      });
    }, onError: (error, own) => notice((own ? "保存 Bot 外观失败：" : "同步 DriFox 外观失败：") + error.message) });
    for (const [id, label5, ico] of [["usage-item", "用量", "GaugeIcon"], ["connectors-item", "连接器", "ConnectorIcon"], ["automation-item", "自动化任务", "ClockIcon"], ["bot-settings-item", "Bot 设置", "GearIcon"]]) {
      $(id).append(icon(ico), el("span", label5, "bt-menu-label"));
    }
    for (const id of ["general-item", "history-item", "capabilities-item", "recovery-item", "secrets-item", "backup-item", "extensions-item", "about-item"]) $(id).hidden = true;
    const menuSeparator = el("div", "", "bt-menu-sep"), classic = el("button", "切换到编码", "bt-menu-item");
    classic.type = "button";
    classic.setAttribute("role", "menuitem");
    classic.prepend(icon("SwitchIcon"));
    classic.onclick = () => {
      menuVisible($("settings-menu"), false);
      onNative();
    };
    $("settings-menu").append(menuSeparator, classic);
    $("account").onclick = () => {
      const menu = $("settings-menu"), r = $("account").getBoundingClientRect();
      menuVisible(menu, menu.hidden || menu.hasAttribute("data-leaving"));
      menu.style.left = Math.max(8, r.left) + "px";
      menu.style.bottom = innerHeight - r.top + 6 + "px";
    };
    $("bot-settings-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.settings("general").catch(() => {
      });
    };
    $("usage-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.usage().catch(() => {
      });
    };
    $("connectors-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.connectors().catch(() => {
      });
    };
    $("automation-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.schedules().catch(() => {
      });
    };
    $("general-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.preferences();
    };
    $("history-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.history($("search").value).catch(() => {
      });
    };
    $("capabilities-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.capabilities().catch(() => {
      });
    };
    $("backup-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.backups().catch(() => {
      });
    };
    $("about-item").onclick = () => {
      menuVisible($("settings-menu"), false);
      features.about();
    };
    for (const button4 of shadow.querySelectorAll("[data-close]")) button4.onclick = closeSettings;
    const botPayload = () => ({ id: $("bot-id").value || void 0, name: $("bot-name").value, role: $("bot-role").value, agentMode: $("bot-agent-mode").value, avatar: draft?.avatar ?? null, color: draft?.color ?? null, modelKey: $("bot-model").value, workDir: $("bot-work-dir").value, thinkingLevel: $("bot-thinking").value, instructions: $("bot-instructions").value, roleLabel: $("bot-role-label").value, memory: $("bot-memory").value, private: draft?.private === true });
    $("bot-form").onsubmit = async (event) => {
      event.preventDefault();
      if ($("bot-id").value) return;
      if (!modelsReady) {
        notice("模型信息尚未读取成功，请稍后再保存设置。");
        return;
      }
      try {
        const wasNew = !$("bot-id").value;
        const name = $("bot-name").value.trim();
        await appearanceSaver.flush();
        state = await call("team.bot.save", botPayload());
        if (wasNew) {
          const saved = [...state.bots].reverse().find((b) => b.name === name);
          if (saved) selected2 = { kind: "bot", id: saved.id };
        }
        closeSettings();
        render();
      } catch {
      }
    };
    $("room-form").onsubmit = async (event) => {
      event.preventDefault();
      if (roomDraft?.id) return;
      try {
        const saved = await createRoomFromUI({ ...roomDraft, name: $("room-name").value, notice: $("room-notice").value, workDir: $("room-work-dir").value, executionMode: $("room-execution").value, replyMode: $("room-reply").value });
        if (saved) selected2 = { kind: "room", id: saved.id };
        closeSettings();
        render();
      } catch {
      }
    };
    $("bot-duplicate").onclick = async () => {
      const id = $("bot-id").value;
      if (!id) return;
      try {
        state = await call("team.bot.duplicate", { botId: id });
        const copy2 = [...state.bots].reverse().find((b) => b.id !== id && b.name.startsWith(draft?.name || ""));
        if (copy2) selected2 = { kind: "bot", id: copy2.id };
        closeSettings();
        render();
      } catch {
      }
    };
    $("bot-delete").onclick = async () => {
      const id = $("bot-id").value;
      if (!id) return;
      const label5 = $("bot-delete").querySelector(".bt-bs-label");
      if (confirming !== "bot") {
        confirming = "bot";
        label5.textContent = "再次点击确认删除";
        $("bot-delete").setAttribute("data-confirm", "");
        return;
      }
      confirming = null;
      await removeBotFromUI(id);
    };
    $("room-delete").onclick = async () => {
      const id = $("room-id").value;
      if (!id) return;
      const label5 = $("room-delete").querySelector(".bt-bs-label");
      if (confirming !== "room") {
        confirming = "room";
        label5.textContent = "再次点击确认删除";
        $("room-delete").setAttribute("data-confirm", "");
        return;
      }
      confirming = null;
      await removeRoomFromUI(id);
    };
    const mentionPicker = el("div", "", "mention-picker");
    mentionPicker.hidden = true;
    $("content").closest(".composer-wrap").append(mentionPicker);
    let mentionRange = null;
    function hideMentions() {
      mentionPicker.hidden = true;
      mentionRange = null;
    }
    function pickMention(name) {
      const field5 = $("content");
      if (!mentionRange) return;
      field5.value = field5.value.slice(0, mentionRange.start) + "@" + name + " " + field5.value.slice(mentionRange.end);
      field5.selectionStart = field5.selectionEnd = mentionRange.start + name.length + 2;
      hideMentions();
      field5.dispatchEvent(new Event("input"));
      field5.focus();
    }
    $("content").oninput = () => {
      composerEdited = true;
      const field5 = $("content");
      updateComposerAction();
      field5.style.height = "28px";
      field5.style.height = Math.min(150, field5.scrollHeight) + "px";
      const before = field5.value.slice(0, field5.selectionStart), match = /(?:^|\s)@([^@\n]*)$/.exec(before);
      if (!match || selected2?.kind !== "room") {
        hideMentions();
        return;
      }
      const room = current(), query = match[1].toLowerCase(), members = room.members.map(bot).filter((b) => b && b.name.toLowerCase().startsWith(query));
      mentionPicker.replaceChildren();
      if (!members.length && !"all".startsWith(query)) {
        hideMentions();
        return;
      }
      mentionRange = { start: before.length - match[1].length - 1, end: field5.selectionStart };
      for (const member of members) {
        const choice = el("button", member.name);
        choice.type = "button";
        choice.prepend(avatar(member, 20, false, false));
        choice.onmousedown = (e) => e.preventDefault();
        choice.onclick = () => pickMention(member.name);
        mentionPicker.append(choice);
      }
      if ("all".startsWith(query)) {
        const all = el("button", "@all · 全部执行成员");
        all.type = "button";
        all.onclick = () => pickMention("all");
        mentionPicker.append(all);
      }
      mentionPicker.hidden = false;
    };
    let composing = false;
    $("content").addEventListener("compositionstart", () => {
      composing = true;
    });
    $("content").addEventListener("compositionend", () => {
      composing = false;
    });
    $("content").onkeydown = (event) => {
      if (event.isComposing || composing || event.keyCode === 229) return;
      if (!mentionPicker.hidden && event.key === "Escape") {
        event.preventDefault();
        hideMentions();
        return;
      }
      if (!mentionPicker.hidden && (event.key === "Enter" || event.key === "Tab")) {
        event.preventDefault();
        mentionPicker.querySelector("button")?.click();
        return;
      }
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        if (!event.repeat) $("send").requestSubmit();
      }
    };
    const setupHint = el("div", "", "dri-model-setup");
    setupHint.hidden = true;
    setupHint.setAttribute("role", "status");
    $("send").prepend(setupHint);
    function showModelSetup(missing) {
      const member = bot(missing.botId);
      const choose = member && missing.models.length;
      const message = choose ? "请为 " + member.name + " 选择聊天模型" : "请先配置聊天模型";
      const provider = el("button", "配置供应商", "dri-action");
      provider.type = "button";
      provider.onclick = async () => {
        // 切换到设置前完成布局。被遮挡的 WebView 可能在下一次提交后才收到旧回执。
        const origin = selectionKey(selected2);
        setupHint.hidden = true;
        try {
          await call("drifox.openProviders");
        } catch {
          if (selectionKey(selected2) === origin && setupHint.contains(provider)) setupHint.hidden = false;
        }
      };
      setupHint.replaceChildren(el("span", "未发送，" + message + "。"));
      if (choose) {
        const pick = el("button", "选择模型", "dri-action");
        pick.type = "button";
        pick.setAttribute("aria-haspopup", "menu");
        pick.onclick = () => pickers.chooseModel(pick, missing.models, async (modelKey) => {
          if (setupHint.hidden || !setupHint.contains(pick)) return;
          pick.disabled = true;
          try {
            const patch = { modelKey, thinkingLevel: "off" };
            state = appearanceSaver.overlay(await call("team.bot.patch", { id: member.id, patch }));
            render();
            if (!setupHint.hidden && setupHint.contains(pick)) {
              setupHint.hidden = true;
              $("content").focus();
            }
          } catch {
            pick.disabled = false;
          }
        });
        setupHint.append(pick);
      }
      setupHint.append(provider);
      setupHint.hidden = false;
    }
    $("send").onsubmit = async (event) => {
      event.preventDefault();
      if (answerSending || attachmentComposer.busy || conversationWorking()) return;
      if (!selected2 || !current() || composing || !$("content").value.trim() && !attachmentsDraft.length) return;
      const target2 = { ...selected2 }, content = $("content").value.trim() ? $("content").value : "请查看附件。", attachments = attachmentsDraft, references = referencesDraft;
      const aside = /^\/(?:btw|side)(?:\s|$)/i.test(content);
      const replyId = activity?.replyId() || "";
      const question = aside ? null : pendingQuestion(content);
      if (question && !attachments.length && !references.length) {
        answerSending = true;
        try {
          await answerChatQuestion({ id: question.id, text: content });
          if (selectionKey(selected2) === selectionKey(target2) && $("content").value === content &&
              (activity?.replyId() || "") === replyId) {
            if (replyId) activity.clearReply();
            $("content").value = "";
            $("content").style.height = "28px";
          }
          await refresh();
        } catch {
        } finally {
          answerSending = false;
        }
        return;
      }
      if (window.driCheckMaterial?.()) {
        $("content").focus();
        return;
      }
      // 提交前只读检查。等待期间切换会话或修改草稿，都不能让旧的回调清空新输入。
      const input = $("content").value, files = attachments.slice(), refs = references.slice(), noTools = chatOnly;
      answerSending = true;
      try {
        const suggestSchedule = activity?.enabled() && !aside && !noTools && !files.length && !refs.length;
        const activityId = replyId || target2.activityId || "";
        const missing = await call("drifox.modelSetup", { id: target2.id, aside, content, suggestSchedule, activityId });
        const unchanged = (now, before) => now.length === before.length && now.every((item, i) => item === before[i]);
        const stale = () => closed || selectionKey(selected2) !== selectionKey(target2) || $("content").value !== input ||
          (activity?.replyId() || "") !== replyId ||
          chatOnly !== noTools || !unchanged(attachmentsDraft, files) || !unchanged(referencesDraft, refs) ||
          composing || attachmentComposer.busy || conversationWorking();
        if (stale()) return;
        if (missing?.schedule) {
          const action = await activity.previewSchedule(missing.schedule);
          if (stale() || action === "cancel") return;
          if (action === "create") {
            await call("drifox.confirmSchedule", {token:missing.schedule.token, activityId});
            if (stale()) return;
            if (replyId) activity.clearReply();
            $("content").value = "";
            $("content").style.height = "28px";
            composerEdited = false;
            setupHint.hidden = true;
            renderDraft();
            await refresh();
            if (selectionKey(selected2) === selectionKey(target2)) {
              transcriptNavigation.latest();
              $("content").focus();
            }
            return;
          }
        } else if (missing) {
          showModelSetup(missing);
          return;
        }
      } catch {
        return;
      } finally {
        answerSending = false;
      }
      setupHint.hidden = true;
      $("content").value = "";
      $("content").style.height = "28px";
      attachmentsDraft = [];
      referencesDraft = [];
      composerEdited = false;
      if (!aside) chatOnly = false;
      hideMentions();
      renderDraft();
      notice("");
      if (replyId) {
        target2.activityId = replyId;
        activity.clearReply();
      }
      outbox.submit(target2, content, attachments, references, noTools);
      transcriptNavigation.latest();
      $("content").focus();
    };
    const stopShortcuts = createChatShortcuts({ enabled: () => !window.driSide && interactive(), isModal: () => Boolean(app.querySelector("dialog[open],.pi-new-chat:not([hidden]),.bt-avedit")), actions: { search: () => chatSearch.open(), find: () => chatSearch.find(), sidebar: () => invoke("drifox.action", {button:"toggle-sidebar"}), newChat: () => newChat.show(), settings: () => features.settings("general").catch(() => {
    }), quote: () => textQuote.quote(), focus: () => $("content").focus(), send: () => $("send").requestSubmit(), move: delta => invoke("drifox.action", {button:"navigate",delta}),
    index: index => invoke("drifox.action", {button:"navigate",index}) } });
    window.connectDriFox({ app, shadow, icon, openRowMenu, sidebarSections, closeSettings, markdown, mentionMarkup, readable, transcriptNavigation, select: select2, refresh, render, invoke, contextAction, notice, getState: () => state, getSelection: () => selected2, ready: () => !booting && !closed, features, chatSearch, newChat, drawer });
    app.querySelector(".bt-side-top")?.setAttribute("data-drifox-titlebar", "");
    app.querySelector(".conversation-header")?.setAttribute("data-drifox-titlebar", "");
    $("title").setAttribute("data-drifox-drag-title", "");
    if (!window.driSide) {
      activity = window.createBotActivity({
        app, $, el, icon, avatar, invoke, refresh, notice, clearMessageReply, getSelection: () => selected2, getState: () => state,
        select: select2, edit: editBot, memory: b => features.memory(b, {single:true}), schedules: b => features.schedules(void 0, b.id),
        modelPicker: pickers.chooseModel, settings: () => features.settings("general"), recover: id => features.recovery(id),
        find: () => chatSearch.find(), closeDetails, toggleDetailAvatar, closeDetailAvatar, avatarTrigger,
        savePreferences: patch => preferenceSaver.choose(patch)
      });
    }
    bootstrap();
    let lastRefresh = Date.now();
    const timer = setInterval(() => {
      if (window.driVisible && Date.now() - lastRefresh > 60000 && !state.jobs.some(j => isWorkingStatus(j.status))) {
        lastRefresh = Date.now();
        refresh().catch(() => {
        });
      }
    }, 500);
    const dispose = () => {
      sidebarSections.dispose();
      activity?.dispose();
      workingStatus.dispose();
      messageAttachments.dispose();
      closeDetailAvatar();
      closed = true;
      reactions.close();
      $("transcript").removeEventListener("pointerup", touchTools);
      target.removeEventListener("pi-bot:workspace-open", closeForWorkspace);
      target.removeEventListener("pi-bot:notice", showHostNotice);
      attachmentComposer.dispose();
      stopShortcuts();
      chatSearch.dispose();
      textQuote.dispose();
      activeRead.dispose();
      liveResponses.close();
      nativeQuestions.close();
      memoryNotice.close();
      document.removeEventListener("keydown", menuKey, true);
      stopAvatarMotion.dispose();
      memberDock.dispose();
      listMotion.dispose();
      window.removeEventListener("pi-bot:mode", voiceMode);
      voice.dispose();
      voiceView.dispose();
      dictationView.dispose();
      microphoneSettings.dispose();
      app.removeEventListener("pi-microphone-setup", openMicrophone);
      clearInterval(timer);
      clearTimeout(appearanceFrame);
      learningUI.dispose();
      frameLayoutUI.dispose();
      detailsResize.dispose();
      drawer.dispose();
      detailsPreview.dispose();
      newChat.dispose();
      botCreator.dispose();
      preferenceSaver.close();
      stopTheme();
      questionsUI.close();
      viewsUI.close();
      transcriptNavigation.close();
      closeAvatarEditor();
      pickers.dispose();
      contextMenu.dispose();
      stopScrollReveal();
      stopUnread();
      appearanceSaver.close().catch(() => {
      });
      try {
        features.close();
      } finally {
        interactionMotion.dispose();
        target.replaceChildren();
      }
    };
    dispose.workspaceSession = () => {
      if (!selected2) return null;
      const item = selected2?.kind === "bot" ? state.bots.find((b) => b.id === selected2.id) : null;
      return item?.sessions?.private || state.jobs.findLast((j) => (selected2?.kind === "room" ? j.roomId === selected2.id : j.botId === selected2?.id) && j.sessionId)?.sessionId || null;
    };
    return dispose;
  }

  // panel.js
  mount(document.getElementById("app"), (channel, payload) => window.pluginBridge.invoke(channel, payload), () => window.pluginBridge.invoke("ui.closePanel"));
})();
