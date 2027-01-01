// PI Bot 0.3.110 renderer, Apache-2.0. DriFox split-pane adaptation. See NOTICE.txt.
// 对话输入、历史定位、消息渲染、互动表单和成员状态。
const DriBotConversation = (() => {
  const {
    el, icon, menuVisible, leaveMenu, createListMotion, morphWidth, morphHeight, aboutContent, INKS, isHex,
    luminance, MAIN_LOOK, colorOf, lookOf, mark, avatarEditor, download
  } = DriBotControls;
  const {
    soft, detailUsageLabel
  } = DriBotSettings;

  // chat-colors.mjs
  function privateBubble(bot, prefs = {}, dark = false) {
    const accent = String(prefs.accent || "").toLowerCase();
    if (!bot || ["#000000", "#141416"].includes(accent)) return null;
    const color = colorOf(bot), background = isHex(color) ? color : INKS[color][dark ? 1 : 0];
    const light = (luminance(background) + 0.05) / 0.05;
    const white = 1.05 / (luminance(background) + 0.05);
    return { background, ink: light >= white ? "#000000" : "#ffffff" };
  }
  function applyChatColors(transcript, bot, prefs, dark) {
    const colors = privateBubble(bot, prefs, dark);
    for (const [key, value] of [["--pi-user-bg", colors?.background], ["--pi-user-ink", colors?.ink]]) {
      if (value) {
        if (transcript.style.getPropertyValue(key) !== value) transcript.style.setProperty(key, value);
      } else transcript.style.removeProperty(key);
    }
    transcript.toggleAttribute("data-bot-colors", Boolean(colors));
  }

  // chat-search.mjs
  function createChatSearch({ app, pages, call, getState, openChat, openArchived, avatar: avatar2, cluster, transcript, header, reveal, notice }) {
    const dialog = el("dialog", "", "bt-palette pi-search-dialog"), head = el("div", "", "bt-palette-head"), glyph = el("span", "", "bt-palette-glyph"), input3 = el("input"), clear = el("button", "", "bt-palette-clear"), list = el("div", "", "bt-palette-list"), status = el("div", "", "pi-search-status");
    dialog.setAttribute("aria-label", "搜索 Bot、群聊和消息");
    input3.placeholder = "搜索 Bot、群聊、消息或附件名";
    input3.setAttribute("aria-label", "搜索 Bot、群聊和消息");
    input3.setAttribute("role", "combobox");
    input3.setAttribute("aria-controls", "pi-search-list");
    input3.setAttribute("aria-expanded", "true");
    input3.setAttribute("autocomplete", "off");
    list.id = "pi-search-list";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "搜索结果");
    status.setAttribute("role", "status");
    clear.type = "button";
    clear.setAttribute("aria-label", "清空搜索");
    glyph.append(icon("SearchIcon"));
    clear.append(icon("CloseIcon"));
    head.append(glyph, input3, clear);
    dialog.append(head, list, status);
    app.append(dialog);
    let timer, generation = 0, rows = [], cursor = 0, disposed = false;
    const close = () => {
      generation++;
      clearTimeout(timer);
      dialog.close();
    };
    function activate(index, scroll = true) {
      cursor = Math.max(0, Math.min(index, rows.length - 1));
      for (const [i, row3] of rows.entries()) row3.node.setAttribute("aria-selected", String(i === cursor));
      const active2 = rows[cursor]?.node;
      if (active2) {
        input3.setAttribute("aria-activedescendant", active2.id);
        if (scroll) active2.scrollIntoView({ block: "nearest" });
      } else input3.removeAttribute("aria-activedescendant");
    }
    function add(title, subtitle, mark2, run2) {
      const node = el("button", "", "bt-palette-row"), lead = el("span", "", "bt-palette-lead"), copy2 = el("span", "", "bt-palette-text");
      node.type = "button";
      node.tabIndex = -1;
      node.setAttribute("role", "option");
      node.id = "pi-search-" + rows.length;
      lead.append(mark2);
      copy2.append(el("span", title, "bt-palette-title"), el("span", subtitle, "bt-palette-sub"));
      node.append(lead, copy2);
      const index = rows.length;
      node.onpointermove = () => activate(index, false);
      node.onclick = () => {
        close();
        Promise.resolve().then(run2).catch((e) => notice(e.message || "无法打开搜索结果。"));
      };
      rows.push({ node, run: run2 });
      list.append(node);
    }
    function names2() {
      rows = [];
      list.replaceChildren();
      cursor = 0;
      const q = input3.value.trim().toLocaleLowerCase(), state = getState(), matches = [];
      for (const [kind, items] of [["bot", state.bots], ["room", state.rooms]]) for (const item of items) {
        if (!q || [item.name, item.roleLabel, kind === "bot" ? item.role === "Administrator" ? "管理员 主 Bot" : "执行成员" : "群聊"].some((s) => String(s || "").toLocaleLowerCase().includes(q))) matches.push({ kind, item });
      }
      if (matches.length) list.append(el("div", "Bot 和群聊", "bt-palette-section"));
      for (const { kind, item } of matches.slice(0, 40)) add(item.name, (item.hidden ? "已隐藏 · " : "") + (kind === "room" ? item.members.length + " 位成员" : item.roleLabel || (item.role === "Administrator" ? "主 Bot" : "Bot")), kind === "bot" ? avatar2(item, 24, false, false) : cluster(item), () => openChat(kind, item.id));
      activate(0, false);
      clear.hidden = !input3.value;
      return q;
    }
    async function search() {
      const ticket = ++generation, q = names2();
      status.replaceChildren();
      if (!q) {
        status.textContent = "↑ ↓ 选择 · Enter 打开 · Esc 关闭";
        return;
      }
      status.textContent = "正在搜索消息和附件…";
      try {
        const result = await call("team.history.search", { query: q });
        if (disposed || ticket !== generation || !dialog.open) return;
        if (result.results?.length) list.append(el("div", "消息与附件", "bt-palette-section"));
        for (const hit of result.results || []) add(hit.name + " · " + hit.who, hit.text, icon("ChatsIcon"), () => hit.archived ? openArchived(hit) : openChat(hit.kind, hit.targetId, hit.lineId));
        if (!rows.length) {
          const empty = el("div", "", "bt-palette-empty");
          empty.append(el("span", "没有找到结果", "bt-palette-empty-label"), el("span", "试试 Bot 名称、消息内容或附件名。", "bt-palette-empty-hint"));
          list.append(empty);
        }
        activate(cursor, false);
        status.textContent = rows.length + " 条结果 · ↑ ↓ 选择 · Enter 打开";
      } catch {
        if (ticket !== generation || !dialog.open) return;
        status.replaceChildren(el("span", "消息搜索失败，已保留 Bot 和群聊结果。"));
        const retry = el("button", "重试");
        retry.type = "button";
        retry.onclick = search;
        status.append(retry);
      }
    }
    input3.oninput = () => {
      ++generation;
      clearTimeout(timer);
      names2();
      status.textContent = "正在搜索…";
      timer = setTimeout(search, 180);
    };
    clear.onclick = () => {
      input3.value = "";
      search();
      input3.focus();
    };
    input3.onkeydown = (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (["ArrowDown", "ArrowUp", "Enter"].includes(e.key)) {
        e.preventDefault();
        if (e.key === "Enter") rows[cursor]?.node.click();
        else activate(cursor + (e.key === "ArrowDown" ? 1 : -1));
      }
    };
    dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      close();
    });
    dialog.addEventListener("close", () => {
      generation++;
      clearTimeout(timer);
    });
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) {
        const r = dialog.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
      }
    });
    const bar = el("div", "", "pi-chat-find"), find = el("input"), count = el("span", "", "pi-find-count"), prev = el("button", "", "bt-round"), next = el("button", "", "bt-round"), dismiss = el("button", "", "bt-round");
    bar.hidden = true;
    find.placeholder = "在当前聊天中查找";
    find.setAttribute("aria-label", "在当前聊天中查找");
    count.setAttribute("role", "status");
    for (const [button4, label5, glyph2] of [[prev, "上一个匹配", "ChevronLeftIcon"], [next, "下一个匹配", "ChevronRightIcon"], [dismiss, "关闭聊天查找", "CloseIcon"]]) {
      button4.type = "button";
      button4.title = label5;
      button4.setAttribute("aria-label", label5);
      button4.append(icon(glyph2));
    }
    bar.append(icon("SearchIcon"), find, count, prev, next, dismiss);
    header.after(bar);
    let hits = [], at = 0, frame = 0, lastQuery = "";
    const allKey = "pi-bot-find", activeKey = "pi-bot-find-active";
    function clean() {
      if (globalThis.CSS?.highlights) {
        CSS.highlights.delete(allKey);
        CSS.highlights.delete(activeKey);
      }
      for (const n of transcript.querySelectorAll("[data-find-current]")) n.removeAttribute("data-find-current");
    }
    function showHit(scroll) {
      clean();
      count.textContent = hits.length ? at + 1 + " / " + hits.length : "无匹配";
      prev.disabled = next.disabled = !hits.length;
      if (!hits.length) return;
      const hit = hits[at];
      if (!hit.line?.isConnected && scroll) {
        const node = pages.locate(hit.id);
        if (!node) return;
        const found = rendered(node, lastQuery);
        Object.assign(hit, found[hit.index] || found[0] || {line:node});
      }
      if (!hit.line?.isConnected) return;
      if (globalThis.CSS?.highlights && globalThis.Highlight && hit.range) {
        CSS.highlights.set(allKey, new Highlight(...hits.filter(h => h.line?.isConnected && h.range).map(h => h.range)));
        CSS.highlights.set(activeKey, new Highlight(hit.range));
      }
      hit.line.setAttribute("data-find-current", "");
      if (scroll) reveal(hit.range?.startContainer?.parentElement || hit.line);
    }
    function rendered(line, q) {
      const bubble = line.querySelector(".bt-ububble,.bt-bubble");
      if (!bubble) return [];
      const walker = document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT, { acceptNode: (n) => n.parentElement.closest("button,script,style,[hidden]") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT }), nodes = [];
      let node, text = "";
      while (node = walker.nextNode()) {
        nodes.push({ node, start: text.length });
        text += node.textContent;
      }
      const result = [], lower = text.toLocaleLowerCase();
      for (let offset = lower.indexOf(q); offset >= 0 && result.length < 1000; offset = lower.indexOf(q, offset + q.length)) {
        const end = offset + q.length, startNode = nodes.findLast(n => n.start <= offset), endNode = nodes.findLast(n => n.start < end);
        if (!startNode || !endNode) continue;
        const range = document.createRange();
        range.setStart(startNode.node, offset - startNode.start);
        range.setEnd(endNode.node, end - endNode.start);
        result.push({ range, line, index:result.length, id:line.dataset.lineId });
      }
      return result;
    }
    function scan(scroll = false) {
      const q = find.value.trim().toLocaleLowerCase(), prior = hits[at];
      hits = [];
      if (q) {
        const current = new Map([...transcript.querySelectorAll("[data-line-id]")].map(node => [node.dataset.lineId, node]));
        const records = pages.all.length ? pages.all : [...current.keys()].map(id => ({id}));
        for (const {id,text} of records) {
          const line = current.get(id);
          if (line) {
            hits.push(...rendered(line, q).slice(0, 1000 - hits.length));
          } else {
            // 未挂载的正文直接检索，选中时才绘制该页并解析精确的高亮范围。
            const raw = String(text || "").toLowerCase();
            let index = 0;
            for (let pos = raw.indexOf(q); pos >= 0 && hits.length < 1000; pos = raw.indexOf(q, pos + q.length)) {
              hits.push({id,index:index++});
            }
          }
          if (hits.length >= 1000) break;
        }
      }
      const kept = q === lastQuery && prior ? hits.findIndex(h => h.id === prior.id && h.index === prior.index) : -1;
      at = kept >= 0 ? kept : 0;
      lastQuery = q;
      if (!q) {
        clean();
        count.textContent = "";
        prev.disabled = next.disabled = true;
        return;
      }
      showHit(scroll);
    }
    function closeFind() {
      bar.hidden = true;
      clean();
      hits = [];
      cancelAnimationFrame(frame);
      frame = 0;
    }
    function step(delta) {
      if (hits.length) {
        at = (at + delta + hits.length) % hits.length;
        showHit(true);
      }
    }
    find.oninput = () => scan(true);
    find.onkeydown = (e) => {
      if (e.isComposing) return;
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeFind();
      }
      if (e.key === "Enter") {
        e.preventDefault();
        step(e.shiftKey ? -1 : 1);
      }
    };
    prev.onclick = () => step(-1);
    next.onclick = () => step(1);
    dismiss.onclick = closeFind;
    const observer = new MutationObserver(() => {
      if (!bar.hidden && !frame) frame = requestAnimationFrame(() => {
        frame = 0;
        scan(false);
      });
    });
    observer.observe(transcript, { subtree: true, childList: true, characterData: true });
    return { open(query = "") {
      if (!dialog.open) dialog.showModal();
      input3.value = query;
      search();
      input3.focus();
      input3.select();
    }, find() {
      bar.hidden = false;
      scan(false);
      find.focus();
      find.select();
    }, closeFind, dispose() {
      disposed = true;
      close();
      closeFind();
      observer.disconnect();
      dialog.remove();
      bar.remove();
    } };
  }

  // context-menu.mjs
  function createContextMenu({ app, run: run2, onError }) {
    let menu = null, origin = null;
    const close = (restoreFocus = false) => {
      leaveMenu(menu);
      menu = null;
      if (restoreFocus && origin?.isConnected) origin.focus({ preventScroll: true });
      origin = null;
    };
    function open({ x, y, label: label5, groups: groups2, source, keyboard = false, className = "" }) {
      close();
      origin = source;
      menu = el("div", "", "bt-menu pi-context-menu" + (className ? " " + className : ""));
      menu.setAttribute("role", "menu");
      menu.setAttribute("aria-label", label5);
      for (const [index, group] of groups2.filter((g) => g.length).entries()) {
        if (index) {
          const line = el("div", "", "bt-menu-sep");
          line.setAttribute("role", "separator");
          menu.append(line);
        }
        for (const item of group) {
          const button4 = el("button", "", item.danger ? "bt-danger" : "");
          button4.type = "button";
          button4.tabIndex = -1;
          button4.setAttribute("role", "menuitem");
          button4.append(icon(item.icon), el("span", item.label, "bt-menu-label"));
          if (item.chevron) button4.append(icon("ChevronRightIcon"));
          if (item.shortcut) button4.append(el("kbd", item.shortcut));
          button4.disabled = Boolean(item.disabled);
          button4.onclick = () => {
            if (item.danger && !button4.dataset.confirm) {
              button4.dataset.confirm = "yes";
              button4.querySelector(".bt-menu-label").textContent = "再次点击确认删除";
              button4.focus({ preventScroll: true });
              return;
            }
            close();
            Promise.resolve().then(() => run2(item.action)).catch(onError);
          };
          menu.append(button4);
        }
      }
      menu.addEventListener("contextmenu", (event) => event.preventDefault());
      app.append(menu);
      const width = menu.offsetWidth, height = menu.offsetHeight;
      Object.assign(menu.style, { left: Math.max(8, Math.min(x, innerWidth - width - 8)) + "px", top: Math.max(8, Math.min(y, innerHeight - height - 8)) + "px" });
      if (keyboard) menu.querySelector("button:not(:disabled)")?.focus({ preventScroll: true });
    }
    const outside = (event) => {
      if (menu && !event.composedPath().includes(menu)) close();
    };
    const key = (event) => {
      if (!menu) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close(true);
        return;
      }
      if (event.key === "Tab") {
        close();
        return;
      }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      const buttons = [...menu.querySelectorAll("button:not(:disabled)")], active2 = event.composedPath().find((n) => buttons.includes(n)), index = buttons.indexOf(active2);
      if (!buttons.length) return;
      const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : event.key === "ArrowDown" ? (index + 1) % buttons.length : index < 0 ? buttons.length - 1 : (index - 1 + buttons.length) % buttons.length;
      buttons[next]?.focus({ preventScroll: true });
    };
    const scroll = (event) => {
      if (menu && !event.composedPath().includes(menu)) close();
    };
    const resized = () => close();
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", key, true);
    document.addEventListener("scroll", scroll, true);
    app.addEventListener("scroll", scroll, true);
    window.addEventListener("resize", resized);
    return { open, close, dispose() {
      close();
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", key, true);
      document.removeEventListener("scroll", scroll, true);
      app.removeEventListener("scroll", scroll, true);
      window.removeEventListener("resize", resized);
    } };
  }
  function revealScrollThumb(node) {
    let timer;
    const scroll = () => {
      node.dataset.scrolling = "";
      clearTimeout(timer);
      timer = setTimeout(() => {
        delete node.dataset.scrolling;
      }, 800);
    };
    node.addEventListener("scroll", scroll, { passive: true });
    return () => {
      clearTimeout(timer);
      node.removeEventListener("scroll", scroll);
      delete node.dataset.scrolling;
    };
  }

  // chat-interactions.mjs
  function insertQuote(input3, text, insertion) {
    const excerpt = String(text || "").replace(/\s+/g, " ").trim();
    if (!excerpt) return false;
    const quote = "> " + (excerpt.length > 200 ? excerpt.slice(0, 200) + "…" : excerpt) + "\n\n";
    const start = Math.min(input3.value.length, insertion?.start ?? input3.selectionStart ?? input3.value.length), end = Math.max(start, Math.min(input3.value.length, insertion?.end ?? input3.selectionEnd ?? start));
    input3.setRangeText(quote, start, end, "end");
    input3.dispatchEvent(new Event("input", { bubbles: true }));
    input3.focus();
    return true;
  }
  function userQuote(text, render) {
    const source = String(text || ""), match = source.match(/^((?:>[^\n]*(?:\n|$))+)(\n?)([\s\S]*)$/);
    if (!match) return render(source);
    const wrap = el("span"), quote = el("blockquote", "", "pi-user-quote");
    quote.append(render(match[1].replace(/^> ?/gm, "").trimEnd()));
    wrap.append(quote, render(match[3]));
    return wrap;
  }
  function createTextQuote({ app, transcript, input: input3, invoke, enabled, onError = () => {
  } }) {
    const pill = el("button", "引用", "pi-selection-quote");
    pill.type = "button";
    pill.prepend(icon("QuoteIcon"));
    pill.hidden = true;
    pill.title = "引用选中文字（Ctrl+L）";
    pill.setAttribute("aria-label", "引用选中文字");
    app.append(pill);
    let selectedText = "", insertion, menuOpen = false, generation = 0;
    const getSelection = () => transcript.getRootNode().getSelection?.() || window.getSelection();
    const menu = createContextMenu({ app, run: (action) => {
      menuOpen = false;
      return action();
    }, onError });
    let hostLocale = "", disposed = false;
    const language = () => {
      const value = document.documentElement.lang || hostLocale;
      return /^zh(?:-|_|$)/i.test(value && !/^(auto|system)$/i.test(value) ? value : navigator.language || "en") ? "zh" : "en";
    };
    const words = () => language() === "zh" ? ["撤销", "重做", "剪切", "复制", "粘贴", "粘贴并匹配样式", "全选"] : ["Undo", "Redo", "Cut", "Copy", "Paste", "Paste and Match Style", "Select All"];
    function localize() {
      const zh = language() === "zh";
      pill.lastChild.textContent = zh ? "引用" : "Quote";
      pill.title = zh ? "引用选中文字（Ctrl+L）" : "Quote selected text (Ctrl+L)";
      pill.setAttribute("aria-label", zh ? "引用选中文字" : "Quote selected text");
    }
    const localeChanged = () => {
      localize();
      menuOpen = false;
      menu.close();
    };
    const localeObserver = new MutationObserver(localeChanged);
    localeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
    const refreshLocale = () => {
      if (!invoke) return;
      Promise.resolve().then(() => invoke("team.appearance")).then((value) => {
        if (!disposed) {
          hostLocale = value?.locale || "";
          localize();
        }
      }).catch(() => {
      });
    };
    localize();
    refreshLocale();
    window.addEventListener("focus", refreshLocale);
    const saveCaret = () => {
      const root = transcript.getRootNode(), selection = root.getSelection?.() || window.getSelection();
      if (selection && !selection.isCollapsed && transcript.contains(selection.anchorNode)) return;
      insertion = { start: input3.selectionStart, end: input3.selectionEnd };
    };
    transcript.addEventListener("pointerdown", saveCaret, true);
    for (const type of ["select", "input", "keyup", "pointerup"]) input3.addEventListener(type, saveCaret);
    function capture() {
      const root = transcript.getRootNode(), selection = root.getSelection?.() || window.getSelection();
      if (menuOpen) {
        pill.hidden = true;
        return;
      }
      if (!enabled() || !selection || selection.isCollapsed || !transcript.contains(selection.anchorNode) || !transcript.contains(selection.focusNode)) {
        pill.hidden = true;
        selectedText = "";
        return;
      }
      selectedText = selection.toString().trim().slice(0, 32e3);
      if (!selectedText) {
        pill.hidden = true;
        return;
      }
      const r = selection.getRangeAt(0).getBoundingClientRect();
      pill.hidden = false;
      const base = app.getBoundingClientRect();
      pill.style.left = Math.max(8, Math.min(r.left - base.left + (r.width - pill.offsetWidth) / 2, base.width - pill.offsetWidth - 8)) + "px";
      pill.style.top = Math.max(8, r.top - base.top - pill.offsetHeight - 8) + "px";
    }
    function quote() {
      capture();
      if (!selectedText) return false;
      const text = selectedText;
      pill.hidden = true;
      selectedText = "";
      return insertQuote(input3, text, insertion);
    }
    pill.onpointerdown = (e) => e.preventDefault();
    pill.onclick = quote;
    const item = (label5, shortcut, action, disabled = false) => ({ label: label5, shortcut, action, disabled, icon: "CopyIcon" });
    function context(event) {
      if (!enabled()) return;
      const field5 = event.target.closest("textarea,input"), bubble = event.target.closest(".bt-bubble,.bt-ububble");
      if (field5 && field5 !== input3 || field5 !== input3 && !bubble) return;
      event.preventDefault();
      event.stopPropagation();
      const selection = getSelection(), text = field5 === input3 ? input3.value.slice(input3.selectionStart, input3.selectionEnd) : selection && !selection.isCollapsed && transcript.contains(selection.anchorNode) && transcript.contains(selection.focusNode) ? selection.toString() : "";
      const caret = field5 === input3 ? { start: input3.selectionStart, end: input3.selectionEnd } : insertion, original = input3.value, token = ++generation, valid = () => generation === token && input3.value === original && enabled();
      const editing = field5 === input3 && !input3.disabled && !input3.readOnly, labels2 = words();
      if (editing) {
        input3.focus({ preventScroll: true });
        input3.setSelectionRange(caret.start, caret.end);
      }
      const groups2 = [
        [item(labels2[0], "Ctrl+Z", () => edit("undo"), !editing || !document.queryCommandEnabled("undo")), item(labels2[1], "Ctrl+Y", () => edit("redo"), !editing || !document.queryCommandEnabled("redo"))],
        [item(labels2[2], "Ctrl+X", async () => {
          await window.driCopy(text);
          if (valid()) edit("delete");
        }, !editing || !text), item(labels2[3], "Ctrl+C", () => window.driCopy(text), !text), item(labels2[4], "Ctrl+V", () => paste(false), !editing), item(labels2[5], "Ctrl+Shift+V", () => paste(true), !editing)],
        [item(labels2[6], "Ctrl+A", () => {
          if (field5 === input3) {
            input3.focus();
            input3.select();
          } else {
            const range = document.createRange();
            range.selectNodeContents(bubble);
            const selected2 = getSelection();
            selected2.removeAllRanges();
            selected2.addRange(range);
            capture();
          }
        }, field5 === input3 ? !input3.value : !bubble.textContent)]
      ];
      function edit(command) {
        input3.focus({ preventScroll: true });
        input3.setSelectionRange(caret.start, caret.end);
        document.execCommand(command);
        input3.dispatchEvent(new Event("input", { bubbles: true }));
      }
      async function paste(plainOnly) {
        const data = new DataTransfer();
        if (plainOnly) data.setData("text/plain", await navigator.clipboard.readText());
        else if (navigator.clipboard.read) {
          const values = await navigator.clipboard.read();
          for (const value of values) {
            const image = value.types.find((t) => t.startsWith("image/"));
            if (image) data.items.add(new File([await value.getType(image)], "pasted-image." + (image.split("/")[1] || "png"), { type: image }));
            else if (value.types.includes("text/plain")) data.setData("text/plain", await (await value.getType("text/plain")).text());
          }
        } else data.setData("text/plain", await navigator.clipboard.readText());
        if (!valid()) return;
        input3.focus({ preventScroll: true });
        input3.setSelectionRange(caret.start, caret.end);
        const handled = !plainOnly && !input3.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: data }));
        if (!handled && data.getData("text/plain")) {
          document.execCommand("insertText", false, data.getData("text/plain"));
          input3.dispatchEvent(new Event("input", { bubbles: true }));
        }
      }
      const source = field5 === input3 ? input3 : bubble, rect = source.getBoundingClientRect(), keyboard = !event.clientX && !event.clientY;
      menuOpen = true;
      pill.hidden = true;
      menu.open({ x: keyboard ? rect.left + 16 : event.clientX, y: keyboard ? rect.bottom : event.clientY, label: language() === "zh" ? "文字操作" : "Text actions", className: "pi-text-menu", groups: groups2, source, keyboard });
    }
    const releaseMenu = (event) => {
      if (!event.composedPath().some((n) => n?.classList?.contains("pi-context-menu"))) menuOpen = false;
    };
    const menuKey = (event) => {
      if (event.key === "Escape" || event.key === "Tab") menuOpen = false;
    };
    app.addEventListener("contextmenu", context);
    document.addEventListener("pointerdown", releaseMenu, true);
    document.addEventListener("keydown", menuKey, true);
    document.addEventListener("selectionchange", capture);
    transcript.addEventListener("pointerup", capture);
    const hide = () => {
      pill.hidden = true;
    };
    window.addEventListener("resize", hide);
    transcript.parentElement.addEventListener("scroll", hide, { passive: true });
    return { quote, close() {
      generation++;
      menuOpen = false;
      menu.close();
      hide();
    }, dispose() {
      disposed = true;
      generation++;
      localeObserver.disconnect();
      window.removeEventListener("focus", refreshLocale);
      menu.dispose();
      app.removeEventListener("contextmenu", context);
      document.removeEventListener("pointerdown", releaseMenu, true);
      document.removeEventListener("keydown", menuKey, true);
      document.removeEventListener("selectionchange", capture);
      transcript.removeEventListener("pointerup", capture);
      transcript.removeEventListener("pointerdown", saveCaret, true);
      for (const type of ["select", "input", "keyup", "pointerup"]) input3.removeEventListener(type, saveCaret);
      window.removeEventListener("resize", hide);
      transcript.parentElement.removeEventListener("scroll", hide);
      pill.remove();
    } };
  }
  var RECENT_KEY = "pi-bot.recentEmoji";
  var DEFAULT_EMOJI = ["👍", "❤️", "😂", "😮", "😢", "🙏"];
  function recentEmoji() {
    try {
      return [.../* @__PURE__ */ new Set([...JSON.parse(localStorage.getItem(RECENT_KEY) || "[]").filter((e) => DEFAULT_EMOJI.includes(e)), ...DEFAULT_EMOJI])].slice(0, 6);
    } catch {
      return [...DEFAULT_EMOJI];
    }
  }
  function rememberEmoji(emoji) {
    try {
      localStorage.setItem(RECENT_KEY, JSON.stringify([emoji, ...recentEmoji().filter((e) => e !== emoji)].slice(0, 6)));
    } catch {
    }
  }
  function createChatShortcuts({ enabled, isModal, actions }) {
    const keydown = (e) => {
      if (!enabled() || e.defaultPrevented || e.repeat || e.isComposing || e.keyCode === 229) return;
      const key = String(e.key || "").toLowerCase(), mod = (e.ctrlKey || e.metaKey) && !e.altKey;
      if (isModal()) return;
      let run2;
      if (mod && key === "k" || mod && e.shiftKey && key === "f") run2 = actions.search;
      else if (mod && !e.shiftKey && key === "f") run2 = actions.find;
      else if (mod && !e.shiftKey && key === "b") run2 = actions.sidebar;
      else if (mod && !e.shiftKey && key === "n") run2 = actions.newChat;
      else if (mod && !e.shiftKey && key === ",") run2 = actions.settings;
      else if (mod && !e.shiftKey && key === "l") run2 = () => {
        if (!actions.quote()) actions.focus();
      };
      else if (mod && !e.shiftKey && key === "i") run2 = actions.focus;
      else if (mod && !e.shiftKey && key === "enter") run2 = actions.send;
      else if (!mod && e.altKey && !e.shiftKey && ["arrowup", "arrowdown"].includes(key)) run2 = () => actions.move(key === "arrowup" ? -1 : 1);
      else if (mod && !e.shiftKey && /^[1-9]$/.test(key)) run2 = () => actions.index(Number(key) - 1);
      if (!run2) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      run2();
    };
    window.addEventListener("keydown", keydown, true);
    return () => window.removeEventListener("keydown", keydown, true);
  }

  // active-read.mjs
  function createActiveRead({ getSelection, getItem, enabled, acknowledge, onChange, getStamp }) {
    const pending = /* @__PURE__ */ new Set(), cooldown = /* @__PURE__ */ new Map(), seenStamps = /* @__PURE__ */ new Map();
    let manual = "", closed = false;
    const key = () => {
      const s = getSelection();
      return s ? s.kind + ":" + s.id : "";
    };
    const stamp = getStamp || ((item) => JSON.stringify([item?.chat?.at(-1)?.id, item?.chat?.at(-1)?.at, item?.log?.at(-1)?.id, item?.log?.at(-1)?.at]));
    function check() {
      if (closed || !enabled()) return;
      const selection = getSelection(), id = key(), item = getItem();
      if (!item?.unread || !id || id === manual) return;
      const seen = stamp(item);
      if (seenStamps.get(id) === seen) {
        item.unread = false;
        return;
      }
      if (pending.has(id) || Date.now() < (cooldown.get(id) || 0)) return;
      pending.add(id);
      seenStamps.set(id, seen);
      while (seenStamps.size > 128) seenStamps.delete(seenStamps.keys().next().value);
      queueMicrotask(() => {
        if (!closed && key() === id && id !== manual && getItem() && stamp(getItem()) === seen) {
          getItem().unread = false;
          onChange();
        }
      });
      Promise.resolve().then(() => acknowledge({ ...selection })).then(() => {
        if (closed) return;
        const current = getItem();
        if (key() === id && id !== manual && current?.unread && stamp(current) === seen) {
          current.unread = false;
          onChange();
        }
      }, () => {
        seenStamps.delete(id);
        cooldown.set(id, Date.now() + 1e4);
        if (!closed && key() === id && getItem()) {
          getItem().unread = true;
          onChange();
        }
      }).finally(() => {
        pending.delete(id);
        check();
      });
    }
    const focus = () => {
      manual = "";
      check();
    }, visibility = () => {
      if (document.visibilityState === "visible") focus();
    };
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", visibility);
    return { check, selected() {
      manual = "";
      check();
    }, manual(target = getSelection()) {
      manual = target ? target.kind + ":" + target.id : "";
      seenStamps.delete(manual);
    }, dispose() {
      closed = true;
      seenStamps.clear();
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", visibility);
    } };
  }

  // upstream/mentions.mjs
  var ALL_WORDS = ["all", "everyone", "所有人", "全体"];
  var NAME_GOES_ON = /^(?:[a-z0-9_\-/\\]|\.[a-z0-9_-])/i;
  var ADDRESS_BEFORE = /[a-z0-9_./]/i;
  var LITERAL = /```[\s\S]*?(?:```|$)|`[^`\n]*`|\[[^\]\n]*\]\([^)\s]*(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\)/g;
  var fitsAt = (text, at, word) => text.slice(at, at + word.length).toLowerCase() === word.toLowerCase() && !NAME_GOES_ON.test(text.slice(at + word.length));
  var overlaps = (spans, start, end) => spans.some((span) => start < span.end && span.start < end);
  function nameProblem(name) {
    const text = String(name ?? "").trim();
    if (text === "") return "A Bot needs a name";
    if (/[@`\r\n]/.test(text)) return "A Bot name cannot contain @, ` or a line break";
    if (ALL_WORDS.includes(text.toLowerCase())) return `"${text}" calls everyone in a group, so it cannot be a Bot name`;
    return void 0;
  }
  function referenceSpans(text, labels2 = []) {
    const spans = [];
    for (const label5 of [...labels2].sort((a, b) => b.length - a.length)) {
      const mention = `@${label5}`;
      for (let at = text.indexOf(mention); at !== -1; at = text.indexOf(mention, at + 1)) {
        const end = at + mention.length;
        if (at > 0 && ADDRESS_BEFORE.test(text[at - 1]) || NAME_GOES_ON.test(text.slice(end)) || overlaps(spans, at, end)) continue;
        spans.push({ start: at, end, label: label5 });
        break;
      }
    }
    return spans.sort((a, b) => a.start - b.start);
  }
  function mentionSpans(text, bots, { references = [] } = {}) {
    const value = String(text ?? "");
    const skip = [
      ...[...value.matchAll(LITERAL)].map((match) => ({ start: match.index, end: match.index + match[0].length })),
      ...referenceSpans(value, references)
    ];
    const byLength = bots.filter((bot) => bot?.name).sort((a, b) => b.name.length - a.name.length);
    const spans = [];
    for (let at = value.indexOf("@"); at !== -1; at = value.indexOf("@", at + 1)) {
      if (at > 0 && ADDRESS_BEFORE.test(value[at - 1]) || overlaps(skip, at, at + 1)) continue;
      const bot = byLength.find((candidate) => fitsAt(value, at + 1, candidate.name));
      const all = bot ? void 0 : ALL_WORDS.find((word) => fitsAt(value, at + 1, word));
      if (!bot && !all) continue;
      const end = at + 1 + (bot ? bot.name.length : all.length);
      spans.push(bot ? { start: at, end, bot } : { start: at, end, all: true });
      at = end - 1;
    }
    return spans;
  }

  // message-table.mjs
  function tableCsv(headers, rows) {
    return [headers, ...rows].map((row3) => row3.map((value) => '"' + String(value).replace(/^[\s\uFEFF]*[=+@-]/, (value2) => "'" + value2).replaceAll('"', '""') + '"').join(",")).join("\r\n");
  }
  function tableCells(line) {
    const input3 = line.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, ""), cells = [];
    let value = "", ticks = 0;
    for (let i = 0; i < input3.length; i++) {
      const c = input3[i];
      if (c === "\\" && input3[i + 1] === "|") {
        value += "|";
        i++;
        continue;
      }
      if (c === "`") {
        let n = 1;
        while (input3[i + n] === "`") n++;
        ticks = ticks === n ? 0 : ticks || n;
        value += "`".repeat(n);
        i += n - 1;
        continue;
      }
      if (c === "|" && !ticks) {
        cells.push(value.trim());
        value = "";
      } else value += c;
    }
    cells.push(value.trim());
    return cells;
  }
  function messageTable(headers, rows, inline) {
    const card2 = el("section", "", "pi-message-table"), tools2 = el("div", "", "pi-table-tools"), searchBar = el("div", "", "pi-table-searchbar"), search = el("input"), count = el("span"), viewport = el("div", "", "pi-table-viewport"), feedback = el("span", "", "pi-table-feedback");
    card2.setAttribute("aria-label", "消息表格");
    search.type = "search";
    search.placeholder = "搜索表格";
    search.setAttribute("aria-label", "搜索表格");
    count.setAttribute("role", "status");
    feedback.setAttribute("role", "status");
    searchBar.append(search, count);
    searchBar.hidden = rows.length <= 8;
    let order = rows.map((_, i) => i), sort = -1, descending = false;
    const csv2 = () => tableCsv(headers, order.map((i) => rows[i]));
    function action(label5, glyph, run2) {
      const b = el("button", "", "pi-table-action");
      b.type = "button";
      b.title = label5;
      b.setAttribute("aria-label", label5);
      b.append(icon(glyph));
      b.onclick = run2;
      tools2.append(b);
      return b;
    }
    action("复制表格", "CopyIcon", async () => {
      try {
        await window.driCopy(csv2());
        feedback.textContent = "表格已复制";
      } catch {
        feedback.textContent = "复制失败，请重试";
      }
    });
    action("下载表格", "DownloadIcon", () => {
      download("table.csv", "\uFEFF" + csv2(), "text/csv");
    });
    const expand = action("放大表格", "ExpandIcon", () => {
      const dialog = el("dialog", "", "pi-table-dialog"), head = el("header"), close = el("button", "关闭", "soft-button"), title = el("h2", "表格"), large = messageTable(headers, order.map((i) => rows[i]), inline);
      large.querySelector('[aria-label="放大表格"]').remove();
      close.type = "button";
      close.onclick = () => dialog.close();
      head.append(title, close);
      dialog.append(head, large);
      card2.append(dialog);
      dialog.addEventListener("close", () => {
        dialog.remove();
        if (expand.isConnected) expand.focus();
      });
      dialog.showModal();
      close.focus();
    });
    function paint() {
      const query = search.value.trim().toLocaleLowerCase();
      order = rows.map((_, i) => i).filter((i) => rows[i].some((v) => String(v).toLocaleLowerCase().includes(query)));
      if (sort >= 0) order.sort((a, b) => (descending ? -1 : 1) * String(rows[a][sort] || "").localeCompare(String(rows[b][sort] || ""), void 0, { numeric: true }));
      count.textContent = order.length + " / " + rows.length + " 行 · " + headers.length + " 列";
      const table = el("table"), thead = el("thead"), tr = el("tr"), tbody = el("tbody");
      headers.forEach((value, i) => {
        const th = el("th"), button4 = el("button");
        inline(button4, value);
        button4.type = "button";
        button4.title = "按此列排序";
        button4.onclick = () => {
          descending = sort === i ? !descending : false;
          sort = i;
          paint();
        };
        if (sort === i) th.setAttribute("aria-sort", descending ? "descending" : "ascending");
        th.append(button4);
        tr.append(th);
      });
      thead.append(tr);
      for (const i of order) {
        const tr2 = el("tr");
        for (let j = 0; j < headers.length; j++) {
          const td = el("td");
          inline(td, rows[i][j] || "");
          tr2.append(td);
        }
        tbody.append(tr2);
      }
      table.append(thead, tbody);
      viewport.replaceChildren(table);
    }
    search.oninput = paint;
    card2.append(tools2, searchBar, viewport, feedback);
    paint();
    return card2;
  }

  // markdown.mjs
  // 简单算式保留为可选择的文本。复杂公式、代码和复制的原文保持不变。
  function inlineMath(value) {
    if (!value.includes("\\(")) return value;
    const fractions = {"12":"½", "13":"⅓", "23":"⅔", "14":"¼", "34":"¾", "15":"⅕", "18":"⅛"};
    return value.replace(/\\\(([^()\n]{1,160})\\\)/g, (original, body) => {
      if (!/\d/.test(body)) return original;
      const result = body.replace(/\\(?:d?frac)\s*(?:\{(\d+)\}|(\d))\s*(?:\{(\d+)\}|(\d))/g, (_, a, b, c, d) => {
        const top = a || b, bottom = c || d;
        return fractions[top + bottom] || top + "⁄" + bottom;
      }).replace(/\\(?:times|cdot)(?![A-Za-z])/g, "×").replace(/\\div(?![A-Za-z])/g, "÷")
        .replace(/\\%/g, "%").replace(/\\[,; ]/g, " ");
      return /^[\d\s×÷=+\-−.%,⁄½⅓⅔¼¾⅕⅛]+$/.test(result) ? result : original;
    });
  }
  function markdown(text, renderText = (value) => document.createTextNode(value), openFile) {
    const plain = value => renderText(inlineMath(value));
    const root = el("div"), lines = String(text ?? "").split("\n");
    function inline(target, value) {
      const pattern = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\(([^\s)]+)\)|~~([^~\n]+)~~|\*([^*\n]+)\*/g;
      let last = 0;
      for (const match of value.matchAll(pattern)) {
        target.append(plain(value.slice(last, match.index)));
        if (match[1]) target.append(el("code", match[1]));
        else if (match[2]) {
          const strong = el("strong");
          strong.append(plain(match[2]));
          target.append(strong);
        } else if (match[5] || match[6]) {
          const node = el(match[5] ? "del" : "em");
          node.append(plain(match[5] || match[6]));
          target.append(node);
        } else if (/^https?:\/\//i.test(match[4])) {
          const a = el("a", match[3]);
          a.href = match[4];
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          target.append(a);
        } else if (openFile && !/^[a-z][\w+.-]*:/i.test(match[4])) {
          const b = el("button", match[3], "pi-file-link");
          b.type = "button";
          b.title = match[4];
          b.onclick = () => openFile(match[4]);
          target.append(b);
        } else target.append(plain(match[0]));
        last = match.index + match[0].length;
      }
      target.append(plain(value.slice(last)));
    }
    const isTable = (i) => i + 1 < lines.length && lines[i].includes("|") && tableCells(lines[i + 1]).length === tableCells(lines[i]).length && tableCells(lines[i + 1]).every((c) => /^:?-{3,}:?$/.test(c));
    let index = 0;
    while (index < lines.length) {
      const line = lines[index];
      if (/^\s*```/.test(line)) {
        const code = [];
        index++;
        while (index < lines.length && !/^\s*```/.test(lines[index])) code.push(lines[index++]);
        index++;
        const pre = el("pre"), block = el("div", "", "markdown-code"), copy2 = el("button", "复制代码", "soft-button");
        copy2.type = "button";
        copy2.onclick = async () => {
          try {
            await window.driCopy(code.join("\n"));
            copy2.textContent = "已复制";
          } catch {
            copy2.textContent = "复制失败";
          }
        };
        pre.append(el("code", code.join("\n")));
        block.append(copy2, pre);
        root.append(block);
        continue;
      }
      if (!line.trim()) {
        index++;
        continue;
      }
      const heading = /^(#{1,6})\s+(.+)$/.exec(line);
      if (heading) {
        const node = el("h" + heading[1].length);
        inline(node, heading[2]);
        root.append(node);
        index++;
        continue;
      }
      const listItem = /^\s*(?:[-*]|\d+[.)])\s+/;
      if (listItem.test(line)) {
        const ordered = /^\s*\d+/.test(line), list = el(ordered ? "ol" : "ul");
        let ordinal = ordered ? Number(line.match(/\d+/)[0]) : 0;
        if (ordered) list.start = ordinal;
        while (index < lines.length && listItem.test(lines[index]) && /^\s*\d+/.test(lines[index]) === ordered) {
          const li = el("li"), value = lines[index++].replace(listItem, ""), task = /^\[([ xX])\]\s+/.exec(value);
          // Servo paints every native ordered-list marker as zero.
          if (ordered) {
            const marker = el("span", ordinal++ + ".", "dri-ordinal");
            marker.setAttribute("aria-hidden", "true");
            li.append(marker);
          }
          if (task) {
            const cb = el("input");
            cb.type = "checkbox";
            cb.disabled = true;
            cb.checked = task[1] !== " ";
            li.append(cb);
            inline(li, value.slice(task[0].length));
          } else inline(li, value);
          list.append(li);
        }
        root.append(list);
        continue;
      }
      if (isTable(index)) {
        const headers = tableCells(line), rows = [];
        index += 2;
        while (index < lines.length && lines[index].trim() && lines[index].includes("|")) rows.push(tableCells(lines[index++]));
        root.append(messageTable(headers, rows, inline));
        continue;
      }
      const quote = /^>\s?/.test(line), paragraph = el(quote ? "blockquote" : "div", "", "message-paragraph"), parts = [];
      while (index < lines.length && lines[index].trim() && !isTable(index) && !/^\s*```|^#{1,6}\s|^\s*(?:[-*]|\d+[.)])\s+/.test(lines[index])) {
        if (/^>\s?/.test(lines[index]) !== quote) break;
        parts.push(lines[index++].replace(quote ? /^>\s?/ : /^$/, ""));
      }
      inline(paragraph, parts.join("\n"));
      root.append(paragraph);
    }
    return root;
  }

  // appearance-saver.mjs
  function createAppearanceSaver({ save, onSaved, onError, delayMs = 180 }) {
    const pending = /* @__PURE__ */ new Map(), overrides = /* @__PURE__ */ new Map();
    let timer, running2, closed = false;
    function flush() {
      clearTimeout(timer);
      if (running2) return running2;
      running2 = (async () => {
        while (pending.size) {
          const [botId, item] = pending.entries().next().value;
          try {
            const result = await save({ botId, ...item.patch });
            if (pending.get(botId) === item) {
              pending.delete(botId);
              onSaved?.(result);
            }
          } catch (error) {
            if (pending.get(botId) === item) {
              pending.delete(botId);
              overrides.delete(botId);
              onError?.(error);
            }
          }
        }
      })().finally(() => {
        running2 = null;
      });
      return running2;
    }
    return {
      choose(botId, patch) {
        if (closed) return;
        const item = { patch: { ...overrides.get(botId), ...patch } };
        pending.set(botId, item);
        overrides.set(botId, item.patch);
        clearTimeout(timer);
        timer = setTimeout(flush, delayMs);
      },
      overlay(state) {
        for (const [id, patch] of overrides) {
          const bot = state.bots.find((b) => b.id === id);
          if (!bot) continue;
          const matches = Object.entries(patch).every(([key, value]) => JSON.stringify(bot[key] ?? null) === JSON.stringify(value ?? null));
          if (!pending.has(id) && matches) overrides.delete(id);
          else Object.assign(bot, patch);
        }
        return state;
      },
      flush,
      close() {
        closed = true;
        return flush();
      }
    };
  }

  // preference-saver.mjs
  function createPreferenceSaver({ getState, save, onChange, onBoundary }) {
    const overrides = /* @__PURE__ */ new Map(), confirmed = /* @__PURE__ */ new Map();
    let pending, running2, serial = 0, closed = false;
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    function overlay(state) {
      state.prefs = { ...state.prefs };
      for (const [key, item] of overrides) state.prefs[key] = item.value;
      return state;
    }
    function paint() {
      if (closed) return;
      overlay(getState());
      onChange();
    }
    function flush() {
      if (running2) return;
      running2 = true;
      void (async () => {
        while (pending) {
          const item = pending;
          pending = null;
          try {
            const result = await save({ ...item.patch, compact: true });
            for (const key of Object.keys(item.patch)) {
              const value = result.prefs[key];
              confirmed.set(key, { had: Object.hasOwn(result.prefs, key), value });
              const latest = overrides.get(key);
              if (latest?.serial === item.versions[key]) {
                latest.value = value;
                latest.pending = false;
              }
            }
            for (const waiter of item.waiters) waiter.resolve(result);
          } catch (error) {
            for (const key of Object.keys(item.patch)) if (overrides.get(key)?.serial === item.versions[key]) {
              overrides.delete(key);
              const before = confirmed.get(key), prefs = getState().prefs ??= {};
              if (before?.had) prefs[key] = before.value;
              else delete prefs[key];
            }
            for (const waiter of item.waiters) waiter.reject(error);
          } finally {
            if (!closed) {
              onBoundary?.();
              paint();
            }
          }
        }
        running2 = false;
      })();
    }
    return {
      choose(patch) {
        if (closed) return Promise.reject(Error("设置页面已关闭。"));
        const prefs = getState().prefs || {}, version = ++serial;
        pending ??= { patch: {}, versions: {}, waiters: [] };
        for (const [key, value] of Object.entries(patch)) {
          if (!overrides.has(key)) confirmed.set(key, { had: Object.hasOwn(prefs, key), value: prefs[key] });
          overrides.set(key, { value, serial: version, pending: true });
          pending.patch[key] = value;
          pending.versions[key] = version;
        }
        const result = new Promise((resolve2, reject) => pending.waiters.push({ resolve: resolve2, reject }));
        onBoundary?.();
        paint();
        flush();
        return result;
      },
      overlay,
      receive(state) {
        for (const [key, item] of overrides) if (!item.pending && same(state.prefs?.[key], item.value)) overrides.delete(key);
        return overlay(state);
      },
      close() {
        closed = true;
      }
    };
  }

  // settings-pickers.mjs
  function createSettingsPickers({ app, $, workspaces }) {
    let openMenu = null, trigger = null;
    const close = () => {
      leaveMenu(openMenu);
      openMenu = null;
      trigger?.setAttribute("aria-expanded", "false");
      trigger = null;
    };
    const triggerButton = (label5) => {
      const b = el("button", "", "bt-model-trigger");
      b.type = "button";
      b.setAttribute("aria-haspopup", "menu");
      b.setAttribute("aria-expanded", "false");
      b.setAttribute("aria-label", label5);
      return b;
    };
    const text = (button4, name, sub) => {
      const copy2 = el("span", "", "bt-model-copy");
      copy2.append(el("span", name, "bt-model-name"));
      if (sub) copy2.append(el("span", sub, "bt-model-provider"));
      button4.replaceChildren(copy2, el("span", "⌄", "bt-model-caret"));
    };
    function show2(button4, label5) {
      close();
      trigger = button4;
      button4.setAttribute("aria-expanded", "true");
      const menu = el("div", "", "bt-menu bt-model-menu pi-settings-menu");
      menu.setAttribute("role", "menu");
      menu.setAttribute("aria-label", label5);
      (button4.closest("dialog[open]") || app).append(menu);
      openMenu = menu;
      const rect = button4.getBoundingClientRect(), width = Math.min(300, innerWidth - 16), below = innerHeight - rect.bottom;
      Object.assign(menu.style, { position: "fixed", width: width + "px", left: Math.max(8, Math.min(rect.right - width, innerWidth - width - 8)) + "px", maxHeight: Math.max(100, Math.min(400, Math.max(below, rect.top) - 16)) + "px" });
      if (below > 250 || below >= rect.top) menu.style.top = rect.bottom + 4 + "px";
      else menu.style.bottom = innerHeight - rect.top + 4 + "px";
      return menu;
    }
    function choice(menu, label5, selected2, run2, sub = "") {
      const b = el("button");
      b.type = "button";
      b.setAttribute("role", "menuitemradio");
      b.setAttribute("aria-checked", String(selected2));
      const copy2 = el("span", "", "bt-folder-copy");
      copy2.append(el("span", label5, "bt-menu-label"));
      if (sub) copy2.append(el("span", sub, "bt-folder-path"));
      const tick = el("span", selected2 ? "✓" : "", "bt-model-tick" + (selected2 ? " bt-pop-in" : ""));
      tick.setAttribute("aria-hidden", "true");
      b.append(copy2, tick);
      b.onclick = () => {
        close();
        run2();
      };
      menu.append(b);
    }
    const model = $("bot-model"), thinking = $("bot-thinking"), modelButton = triggerButton("选择模型与思考强度");
    model.after(modelButton);
    model.hidden = true;
    thinking.closest("label").hidden = true;
    const updateModel = () => {
      const selected2 = model.selectedOptions[0];
      modelButton.disabled = !selected2 || selected2.disabled;
      text(modelButton, selected2?.textContent || "正在读取模型…", thinking.value && thinking.value !== "off" ? "思考强度 · " + thinking.value : "");
      modelButton.title = selected2?.value || "使用 DriFox 默认模型";
    };
    modelButton.onclick = () => {
      if (openMenu && trigger === modelButton) {
        close();
        return;
      }
      const menu = show2(modelButton, "模型与思考强度");
      let provider = "";
      for (const option of model.options) {
        const name = option.dataset.provider || "DriFox 模型";
        if (name !== provider) {
          provider = name;
          menu.append(el("div", provider, "bt-model-group"));
        }
        choice(menu, option.textContent, option.value === model.value, () => {
          model.value = option.value;
          model.dispatchEvent(new Event("change"));
          updateModel();
        });
      }
      if (thinking.options.length > 1) {
        menu.append(el("div", "", "bt-menu-sep"), el("div", "思考强度", "bt-model-group"));
        for (const option of thinking.options) choice(menu, option.textContent, option.value === thinking.value, () => {
          thinking.value = option.value;
          thinking.dispatchEvent(new Event("change"));
          updateModel();
        });
      }
    };
    model.addEventListener("change", updateModel);
    thinking.addEventListener("change", updateModel);
    const folderButtons = /* @__PURE__ */ new Map();
    const folderName2 = (value) => String(value).replace(/[\\/]+$/, "").split(/[\\/]/).pop() || value;
    for (const kind of ["bot", "room"]) {
      const field5 = $(kind + "-work-dir"), button4 = triggerButton(kind === "bot" ? "选择机器人工作文件夹" : "选择群聊工作文件夹");
      field5.after(button4);
      field5.hidden = true;
      field5.closest("label").classList.remove("bt-bs-stack");
      folderButtons.set(kind, { field: field5, button: button4 });
      button4.onclick = async () => {
        if (openMenu && trigger === button4) {
          close();
          return;
        }
        const menu = show2(button4, "工作文件夹");
        choice(menu, "当前 DriFox 工作区", !field5.value, () => choose2(""));
        const type = el("button", "输入路径…");
        type.type = "button";
        type.onclick = () => {
          menu.replaceChildren();
          const back = el("button", "返回", "dri-folder-back"), entry = el("input", "", "bt-folder-input"), use = el("button", "使用此文件夹");
          back.prepend(icon("ChevronLeftIcon"));
          back.type = use.type = "button";
          entry.value = field5.value;
          entry.setAttribute("aria-label", "完整文件夹路径");
          entry.placeholder = "完整文件夹路径";
          back.onclick = () => {
            close();
            button4.click();
          };
          use.onclick = () => {
            if (entry.value.trim()) choose2(entry.value.trim());
          };
          entry.onkeydown = (event) => {
            if (event.key === "Enter" && !event.isComposing) {
              event.preventDefault();
              use.click();
            }
          };
          menu.append(back, entry, use);
          entry.focus();
        };
        menu.append(type);
        function choose2(value) {
          close();
          field5.value = value;
          field5.dispatchEvent(new Event("blur"));
          updateFolders();
        }
        try {
          const view = await workspaces();
          if (menu !== openMenu) return;
          const paths = [...new Set([field5.value, view.current, ...(view.projects || []).map((p) => p.path)].filter(Boolean))];
          if (paths.length) {
            const group = el("div", "文件夹", "bt-model-group");
            type.before(group);
            for (const value of paths) {
              const holder = el("div");
              choice(holder, folderName2(value), field5.value === value, () => choose2(value), value);
              type.before(...holder.children);
            }
          }
        } catch {
        }
      };
    }
    function updateFolders() {
      for (const { field: field5, button: button4 } of folderButtons.values()) {
        text(button4, field5.value ? folderName2(field5.value) : "当前 DriFox 工作区", field5.value || "");
        button4.title = field5.value || "使用当前 DriFox 工作区";
      }
    }
    const outside = (event) => {
      const nodes = event.composedPath();
      if (openMenu && !nodes.includes(openMenu) && !nodes.includes(trigger)) close();
    };
    const escape = (event) => {
      if (event.key === "Escape" && openMenu) {
        event.preventDefault();
        event.stopPropagation();
        const prior = trigger;
        close();
        prior?.focus();
      }
    };
    const scroll = (event) => {
      if (openMenu && !event.composedPath().includes(openMenu)) close();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape, true);
    app.addEventListener("scroll", scroll, true);
    function chooseModel(button, models, select, currentKey) {
      if (trigger === button) return close();
      const menu = show2(button, "选择聊天模型");
      let group = "";
      for (const item of models) {
        if (group !== item.providerName) {
          group = item.providerName;
          menu.append(el("div", group, "bt-model-group"));
        }
        choice(menu, item.alias || item.label || item.key, currentKey === item.key, () => select(item.key));
      }
      menu.querySelector("button")?.focus();
    }
    return { update() {
      updateModel();
      updateFolders();
    }, chooseModel, close, dispose() {
      close();
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape, true);
      app.removeEventListener("scroll", scroll, true);
    } };
  }

  // host-theme.mjs
  function followHostTheme({ app, button: button4, invoke, getPreferences = () => ({}), savePreferences, onChange, onError }) {
    const host = document.documentElement, media = matchMedia("(prefers-color-scheme: dark)");
    let closed = false, saving = false, pending = null, desired = null, revision = 0, configuration = "";
    const prefs = () => getPreferences() || {};
    const independent = () => prefs().appearanceMode === "independent";
    const resolved = () => ["light", "dark"].includes(host.dataset.theme) ? host.dataset.theme : media.matches ? "dark" : "light";
    function apply(value) {
      if (closed || app.hasAttribute("data-ds-dark-theme") === (value === "dark")) return;
      app.toggleAttribute("data-ds-dark-theme", value === "dark");
      onChange();
    }
    function update() {
      if (closed || desired) return;
      const p = prefs(), key = JSON.stringify([p.appearanceMode || "host", p.appearance || "light"]);
      if (key === configuration) return;
      configuration = key;
      revision++;
      apply(independent() ? p.appearance === "dark" ? "dark" : "light" : resolved());
      if (button4) button4.title = independent() ? "切换 Bot 独立外观" : "切换外观（同步 DriFox）";
    }
    const sync = () => {
      revision++;
      if (!independent() && !desired) apply(resolved());
    };
    const observer = new MutationObserver(sync);
    observer.observe(host, { attributes: true, attributeFilter: ["data-theme"] });
    media.addEventListener("change", sync);
    update();
    const initialRevision = revision;
    if (!["light", "dark"].includes(host.dataset.theme)) Promise.resolve().then(() => invoke("team.appearance")).then((value) => {
      if (!closed && !desired && !independent() && revision === initialRevision && !host.dataset.theme) apply(["light", "dark"].includes(value?.base) ? value.base : resolved());
    }).catch(() => {
    });
    async function flush() {
      if (saving || closed) return;
      saving = true;
      try {
        while (pending && !closed) {
          const entry = pending;
          pending = null;
          try {
            if (entry.own) await savePreferences({ appearance: entry.value });
            else await invoke("team.theme", { theme: entry.value });
          } catch (error) {
            if (!pending && !closed) onError(error, entry.own);
          }
        }
      } finally {
        saving = false;
        if (!closed) {
          desired = null;
          configuration = JSON.stringify([prefs().appearanceMode || "host", prefs().appearance || "light"]);
        }
      }
    }
    if (button4) button4.onclick = () => {
      if (closed) return;
      revision++;
      desired = app.hasAttribute("data-ds-dark-theme") ? "light" : "dark";
      pending = { value: desired, own: independent() };
      apply(desired);
      flush();
    };
    const close = () => {
      closed = true;
      pending = null;
      observer.disconnect();
      media.removeEventListener("change", sync);
      if (button4) button4.onclick = null;
    };
    close.update = update;
    return close;
  }

  // transcript-navigation.mjs
  function createTranscriptNavigation({ pages, scroller, transcript, composer }) {
    const chip = el("div", "", "bt-news pi-bot-to-bottom"), jump = el("button", "", "bt-news-jump"), label5 = el("span"), dismiss = el("button", "", "bt-news-x");
    chip.hidden = true;
    chip.dataset.direction = "down";
    jump.type = dismiss.type = "button";
    const glyph = el("span", "", "bt-news-ico");
    glyph.setAttribute("aria-hidden", "true");
    jump.append(glyph, label5);
    dismiss.append(icon("CloseIcon"));
    dismiss.setAttribute("aria-label", "忽略新消息提示");
    chip.append(jump, dismiss);
    composer.append(chip);
    const divider = el("div", "", "pi-new-messages");
    divider.setAttribute("role", "separator");
    divider.setAttribute("aria-label", "新消息");
    divider.append(el("span", "新消息"));
    const identity = (line) => String(line.jobId || line.id), cursors = /* @__PURE__ */ new Map();
    let currentIds = /* @__PURE__ */ new Map();
    try {
      for (const row3 of JSON.parse(localStorage.getItem("pi-bot.read-cursors") || "[]").slice(-200)) if (Array.isArray(row3) && typeof row3[0] === "string" && typeof row3[1] === "string") cursors.set(row3[0], row3[1]);
    } catch {
    }
    let selection, known = /* @__PURE__ */ new Set(), unread = /* @__PURE__ */ new Set(), pinned = true, frame = 0, closed = false, lastTop = 0, boundary = null, latestId = null, linger = 0, fade = 0;
    const visible = () => window.driVisible && document.visibilityState !== "hidden";
    function remember() {
      if (!visible() || !pinned || !selection || !latestId || cursors.get(selection) === latestId) return;
      cursors.delete(selection);
      cursors.set(selection, latestId);
      while (cursors.size > 200) cursors.delete(cursors.keys().next().value);
      try {
        localStorage.setItem("pi-bot.read-cursors", JSON.stringify([...cursors]));
      } catch {
      }
    }
    function clearDivider() {
      clearTimeout(linger);
      clearTimeout(fade);
      linger = fade = 0;
      boundary = null;
      divider.remove();
      divider.classList.remove("pi-new-messages-fading");
    }
    function placeDivider() {
      const node = [...transcript.querySelectorAll("[data-line-id]")].find((n) => n.dataset.lineId === currentIds.get(boundary));
      if (!node) divider.remove();
      else if (node.previousSibling !== divider) node.before(divider);
    }
    const topInset = () => Math.max(12, parseFloat(getComputedStyle(scroller).scrollPaddingTop) || 0);
    function readDivider() {
      if (!divider.isConnected || !visible()) return;
      const a = divider.getBoundingClientRect(), b = scroller.getBoundingClientRect();
      if (a.top >= b.top + topInset() && a.bottom <= b.bottom) {
        if (!linger && !fade) linger = setTimeout(() => {
          linger = 0;
          if (!visible()) return;
          divider.classList.add("pi-new-messages-fading");
          fade = setTimeout(clearDivider, 480);
        }, 1200);
      } else if (linger) {
        clearTimeout(linger);
        linger = 0;
      }
    }
    const atBottom = () => !pages.hasLater && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= 24;
    function paint() {
      if (pinned && chip.hidden) return;
      chip.hidden = pinned || scroller.scrollHeight <= scroller.clientHeight + 24;
      chip.dataset.unread = String(unread.size);
      dismiss.hidden = !unread.size;
      label5.textContent = unread.size ? unread.size + " 条新消息" : "";
      jump.setAttribute("aria-label", unread.size ? unread.size + " 条新消息 · 回到底部" : "回到底部");
      jump.title = jump.getAttribute("aria-label");
    }
    // Servo may apply a resize one frame after updating Markdown or status.
    // Only explicit upward scrolling may release the bottom lock.
    let manual = false;
    function follow() {
      if (!pinned || closed || !scroller.clientHeight) return;
      const bottom = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
      if (Math.abs(scroller.scrollTop - bottom) > 0.5) scroller.scrollTop = bottom;
      lastTop = scroller.scrollTop;
    }
    function settle() {
      follow();
      if (!frame && !closed) frame = requestAnimationFrame(() => {
        frame = 0;
        follow();
        paint();
      });
    }
    function latest() {
      pages.latest();
      manual = false;
      pinned = true;
      unread.clear();
      clearDivider();
      remember();
      settle();
      paint();
    }
    jump.onclick = latest;
    dismiss.onclick = () => {
      unread.clear();
      paint();
    };
    function onScroll() {
      const top = scroller.scrollTop;
      scroller.parentElement.toggleAttribute("data-dri-scrolled", top > 2);
      if (top < lastTop - 1 && (manual || !atBottom())) pinned = false;
      if (atBottom() && top >= lastTop) pinned = true;
      if (!pinned && top !== lastTop && pages.edge(top < lastTop)) {
        lastTop = scroller.scrollTop;
        manual = false;
        paint();
        return;
      }
      lastTop = top;
      manual = false;
      if (pinned) unread.clear();
      remember();
      readDivider();
      paint();
    }
    const interrupt = event => {
      manual = true;
      if (event.type === "wheel") {
        if (event.ctrlKey || event.metaKey || !event.deltaY) return;
        // Nested code blocks, tables and text fields own their scroll first.
        for (let child = event.target; child && child !== scroller; child = child.parentElement) {
          if (child.scrollHeight > child.clientHeight + 1 &&
              /auto|scroll/.test(getComputedStyle(child).overflowY) &&
              (event.deltaY < 0 ? child.scrollTop > 0 : child.scrollTop + child.clientHeight < child.scrollHeight - 1)) return;
        }
        if (event.deltaY < 0 && scroller.scrollHeight > scroller.clientHeight) pinned = false;
        else if (atBottom()) { pinned = true; settle(); }
      }
      if (event.type === "keydown") {
        if (event.key === "End") latest();
        else if (["Home","PageUp","ArrowUp"].includes(event.key)) pinned = false;
      }
    };
    for (const event of ["wheel", "pointerdown", "keydown"]) scroller.addEventListener(event, interrupt, { passive: true });
    scroller.addEventListener("scroll", onScroll, { passive: true });
    const onFocus = () => {
      remember();
      readDivider();
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    const observer = new ResizeObserver(entries => {
      // 附件和多行草稿改变悬浮栏高度，复用消息列表的跟随状态，保留翻阅位置。
      if (entries.some(entry => entry.target === composer)) {
        scroller.style.setProperty("--draft-height", composer.offsetHeight + "px");
      }
      settle();
    });
    observer.observe(composer);
    observer.observe(scroller);
    observer.observe(transcript);
    return {
      get pinned() { return pinned; },
      beforeRender(key, lines) {
        const replies = lines.filter((l) => l.who !== "User" && l.navigationReply !== false && !l.activityOnly && String(l.text || "").trim()), keys = new Set(replies.map(identity));
        currentIds = new Map(replies.map((l) => [identity(l), String(l.id)]));
        latestId = replies.length ? identity(replies.at(-1)) : null;
        if (key !== selection) {
          clearDivider();
          selection = key;
          known = keys;
          unread.clear();
          pinned = true;
          manual = false;
          // A normal chat switch always opens at the latest reply. An explicit
          // search result is positioned by reveal() after this render.
        } else {
          if (!pinned || !visible()) {
            for (const id of keys) if (!known.has(id)) {
              unread.add(id);
              if (!boundary) boundary = id;
            }
          }
          for (const id of keys) known.add(id);
        }
      },
      afterRender() {
        if (boundary) placeDivider();
        // settle() runs after timestamps and the working row are mounted.
        remember();
        readDivider();
        paint();
      },
      latest, settle,
      reveal(node) {
        manual = false;
        pinned = false;
        const row = node.getBoundingClientRect(), view = scroller.getBoundingClientRect();
        const header = scroller.parentElement?.querySelector(".conversation-header")?.getBoundingClientRect();
        const inset = Math.max(topInset(), (header?.bottom || 0) - view.top + 10);
        if (row.height > view.height - inset - composer.offsetHeight) {
          // 超过一屏的原消息要从开头读。居中会把标题和第一项藏到屏幕上方。
          scroller.scrollTop += row.top - view.top - inset;
        } else node.scrollIntoView({ block: "center", behavior: "instant" });
        lastTop = scroller.scrollTop;
        paint();
      },
      close() {
        closed = true;
        clearDivider();
        cancelAnimationFrame(frame);
        observer.disconnect();
        window.removeEventListener("focus", onFocus);
        document.removeEventListener("visibilitychange", onFocus);
        scroller.removeEventListener("scroll", onScroll);
        for (const event of ["wheel", "pointerdown", "keydown"]) scroller.removeEventListener(event, interrupt);
        chip.remove();
      }
    };
  }

  // outbox.mjs
  function createOutbox({ send, onChange }) {
    const entries = /* @__PURE__ */ new Map();
    async function deliver(entry) {
      if (entry.delivery === "sending") return;
      entry.delivery = "sending";
      delete entry.error;
      onChange();
      try {
        await send(entry);
        if (entries.has(entry.id)) {
          entry.delivery = "received";
          onChange();
        }
      } catch (error) {
        if (entries.has(entry.id)) {
          entry.delivery = "failed";
          entry.error = error.message || String(error);
          onChange();
        }
      }
    }
    return {
      submit(target, content, attachments = [], references = [], noTools = false) {
        const entry = { id: crypto.randomUUID(), clientMessageId: null, target: { ...target }, content, noTools, attachments: structuredClone(attachments), references: structuredClone(references), at: (/* @__PURE__ */ new Date()).toISOString() };
        entry.clientMessageId = entry.id;
        entries.set(entry.id, entry);
        void deliver(entry);
        return entry;
      },
      retry(id) {
        const entry = entries.get(id);
        if (entry?.delivery === "failed") void deliver(entry);
      },
      discard(id) {
        if (entries.get(id)?.delivery !== "failed") return false;
        entries.delete(id);
        onChange();
        return true;
      },
      reconcile(state) {
        const accepted = new Set([...state.rooms.flatMap((r) => r.log || []), ...state.bots.flatMap((b) => b.chat || []), ...state.jobs, ...state.asides || []].map((row3) => row3.clientMessageId).filter(Boolean));
        for (const id of accepted) entries.delete(id);
      },
      lines(target) {
        return [...entries.values()].filter((e) => e.target.kind === target?.kind && e.target.id === target?.id).map((e) => ({ id: e.id, clientMessageId: e.id, who: "User", text: e.content, activityId:e.target.activityId, attachments: e.attachments, references:e.references, noTools:e.noTools, at: e.at, delivery: e.delivery, error: e.error }));
      }
    };
  }

  // reactions.mjs
  function createReactions({ save, onChange, onError }) {
    const entries = /* @__PURE__ */ new Map();
    let boundary = 0, closed = false;
    const key = (target, lineId) => JSON.stringify([target.kind, target.id, lineId]);
    const paint = () => {
      if (!closed) onChange();
    };
    async function flush(entry) {
      if (entry.running) return;
      entry.running = true;
      let sent;
      do {
        sent = entry.version;
        const reaction = entry.desired;
        try {
          const result = await save({ ...entry.target, lineId: entry.lineId, reaction, compact: true });
          if (result?.kind !== entry.target.kind || result.id !== entry.target.id || result.lineId !== entry.lineId || result.reaction !== reaction) throw Error("表情保存结果无效，请重试。");
          entry.confirmed = result.reaction;
          if (sent === entry.version) entry.desired = entry.confirmed;
        } catch (error) {
          if (sent === entry.version) entry.desired = entry.confirmed;
          if (!closed) onError(error);
        }
        entry.boundary = ++boundary;
        paint();
      } while (sent !== entry.version);
      entry.running = false;
    }
    return {
      toggle(target, line, emoji) {
        if (closed || !target?.id || !line?.id) return;
        const id = key(target, line.id);
        let entry = entries.get(id);
        if (!entry) {
          entry = { target: { kind: target.kind, id: target.id }, lineId: line.id, confirmed: line.reaction || null, desired: line.reaction || null, version: 0, running: false, boundary: Infinity };
          entries.set(id, entry);
        }
        entry.desired = entry.desired === emoji ? null : emoji;
        entry.version++;
        paint();
        void flush(entry);
      },
      value(target, line) {
        const entry = target && entries.get(key(target, line.id));
        return entry ? entry.desired : line.reaction;
      },
      beginRead() {
        return boundary;
      },
      receive(readBoundary) {
        for (const [id, entry] of entries) if (!entry.running && readBoundary >= entry.boundary) entries.delete(id);
      },
      // Finish already accepted choices, but never repaint a disposed view.
      close() {
        closed = true;
      }
    };
  }

  // new-chat.mjs
  function createNewChat({ host, trigger, getBots, avatar: avatar2, openBot, openSettings, openDepartment, openTeam, createRoom, send, onOpen, onError }) {
    const pane = el("div", "", "bt-newchat pi-new-chat");
    pane.hidden = true;
    pane.setAttribute("role", "dialog");
    pane.setAttribute("aria-label", "新建聊天");
    const to = el("div", "", "bt-to"), label5 = el("span", "发给：", "bt-to-label"), tokens = el("span", "", "pi-recipients");
    const input3 = el("input");
    input3.setAttribute("aria-label", "收件人");
    const create = el("button", "新建群聊", "bt-send bt-to-create");
    create.type = "button";
    const dismiss = el("button", "", "bt-x");
    dismiss.append(icon("CloseIcon"));
    dismiss.type = "button";
    dismiss.setAttribute("aria-label", "关闭新建聊天");
    to.append(label5, tokens, input3, create, dismiss);
    const drop = el("div", "", "bt-drop"), list = el("div", "", "bt-drop-list");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "收件人列表");
    drop.append(list);
    const error = el("div", "", "bt-error");
    error.setAttribute("role", "alert");
    error.hidden = true;
    const composer = el("div", "", "bt-nc-compose"), card2 = el("div", "", "bt-nc-card"), plus = el("span", "", "bt-nc-plus");
    plus.append(icon("PlusIcon"));
    const message = el("textarea");
    message.rows = 1;
    message.setAttribute("aria-label", "新聊天消息");
    const submit = el("button", "", "bt-nc-send");
    submit.type = "button";
    submit.setAttribute("aria-label", "发送新聊天消息");
    submit.append(icon("ArrowUpIcon"));
    card2.append(plus, message, submit);
    composer.append(card2);
    pane.append(to, drop, el("div", "", "bt-nc-spacer"), error, composer);
    host.append(pane);
    let group = false, admin = null, picked = [], cursor = 0, options = [], busy = false, epoch = 0;
    const bots = () => getBots(), byId = (id) => bots().find((bot) => bot.id === id);
    function close(restoreFocus = false) {
      epoch++;
      pane.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
      if (restoreFocus) trigger.focus();
    }
    function show2() {
      if (!pane.hidden) {
        close(true);
        return;
      }
      onOpen();
      group = false;
      admin = null;
      picked = [];
      cursor = 0;
      busy = false;
      input3.value = "";
      message.value = "";
      error.hidden = true;
      pane.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      draw();
      input3.focus();
    }
    function report(failure) {
      error.textContent = failure.message || String(failure);
      error.hidden = false;
      onError?.(failure);
    }
    async function run2(task) {
      if (busy) return;
      const token = epoch;
      busy = true;
      error.hidden = true;
      draw();
      try {
        await task(token);
      } catch (failure) {
        if (token === epoch) report(failure);
      } finally {
        if (token === epoch) {
          busy = false;
          draw();
        }
      }
    }
    function startBot() {
      const name = input3.value.trim();
      close();
      openSettings(name);
    }
    function pick(bot) {
      if (group) {
        if (admin === null) admin = bot.id;
        else picked.push(bot.id);
        input3.value = "";
        cursor = 0;
        draw();
        input3.focus();
        return;
      }
      const text = message.value;
      close();
      openBot(bot);
      if (text.trim()) send({ kind: "bot", id: bot.id }, text);
    }
    async function makeGroup(token) {
      if (!admin || !picked.length) return;
      const target = await createRoom({ members: [admin, ...picked], adminId: admin });
      if (token !== epoch) return;
      const text = message.value;
      close();
      openBot(target, "room");
      if (text.trim()) send({ kind: "room", id: target.id }, text);
    }
    const listMotion = createListMotion(list);
    function draw() {
      morphHeight(drop, drawContent);
    }
    function drawContent() {
      const positions = listMotion.before();
      const choosing = group && admin === null, wanted = input3.value.trim().toLowerCase();
      input3.placeholder = choosing ? "选择群管理员" : group ? "想和谁聊…" : "和谁聊…";
      tokens.replaceChildren();
      for (const id of [admin, ...picked].filter(Boolean)) {
        const bot = byId(id);
        if (!bot) continue;
        const chip = el("span", "", "bt-token" + (id === admin ? " bt-token-admin" : ""));
        chip.append(avatar2(bot, 16, false, false), el("span", bot.name));
        if (id === admin) {
          const star = el("span", "", "bt-admin-star");
          star.title = "管理员";
          star.append(icon("StarLineIcon"));
          chip.append(star);
        }
        const remove = el("button");
        remove.append(icon("CloseIcon"));
        remove.type = "button";
        remove.setAttribute("aria-label", "移除 " + bot.name);
        remove.onclick = () => {
          if (busy) return;
          if (id === admin) admin = null;
          else picked = picked.filter((value) => value !== id);
          draw();
          input3.focus();
        };
        chip.append(remove);
        tokens.append(chip);
      }
      create.hidden = !group || admin === null;
      create.disabled = busy || !picked.length;
      create.textContent = busy ? "正在创建…" : "新建群聊";
      pane.setAttribute("aria-busy", String(busy));
      message.placeholder = admin ? "发送给 " + [admin, ...picked].map(byId).filter(Boolean).map((bot) => bot.name).join(" 和 ") : "发送消息给 Bot";
      submit.disabled = busy || !message.value.trim() || !admin || !picked.length;
      input3.disabled = message.disabled = busy;
      options = [];
      if (!group && !wanted) {
        options.push({ label: "新建 Bot", ico: "PlusIcon", run: startBot }, { label: "新建群聊", ico: "PeopleIcon", run: () => {
          group = true;
          cursor = 0;
          draw();
          input3.focus();
        } });
      }
      if (!group && !wanted && openTeam) options.push({ label:"组建工作组", ico:"PeopleIcon", run:() => {
        close();
        openTeam();
      } });
      if (!group && !wanted && openDepartment) options.push({ label: "新建部门", ico: "FolderIcon", run: () => {
        close();
        openDepartment();
      } });
      for (const bot of bots().filter((bot2) => (!group || !bot2.private) && bot2.id !== admin && !picked.includes(bot2.id) && (!wanted || [bot2.name, bot2.role].some((value) => String(value || "").toLowerCase().includes(wanted))))) {
        options.push({ label: bot.name, bot, hint: choosing ? "设为管理员" : group ? "加入群聊" : "", run: () => pick(bot) });
      }
      if (!group && wanted && !bots().some((bot) => bot.name.toLowerCase() === wanted)) options.push({ label: "新建 Bot “" + input3.value.trim() + "”", ico: "PlusIcon", run: startBot });
      cursor = Math.max(0, Math.min(cursor, options.length - 1));
      list.replaceChildren();
      if (!options.length) list.append(el("div", "没有匹配的 Bot", "bt-hint"));
      options.forEach((option, index) => {
        const button4 = el("button", "", "bt-option");
        button4.type = "button";
        button4.dataset.id = option.bot ? "bot:" + option.bot.id : option.label;
        button4.disabled = busy;
        button4.setAttribute("role", "option");
        button4.setAttribute("aria-selected", String(index === cursor));
        if (option.bot) button4.append(avatar2(option.bot, 22, false, false));
        else {
          const ico = el("span", "", "bt-option-icon");
          ico.append(icon(option.ico));
          button4.append(ico);
        }
        button4.append(el("span", option.label, "bt-option-label"));
        if (option.hint) button4.append(el("span", option.hint, "bt-option-hint"));
        button4.onmouseenter = () => {
          cursor = index;
          for (const [i, row3] of [...list.querySelectorAll(".bt-option")].entries()) row3.setAttribute("aria-selected", String(i === index));
        };
        button4.onpointerdown = (event) => event.preventDefault();
        button4.onclick = () => {
          if (!busy) option.run();
        };
        list.append(button4);
      });
      listMotion.after(positions);
      drop.style.top = to.offsetHeight + "px";
    }
    input3.oninput = () => {
      cursor = 0;
      draw();
    };
    input3.onkeydown = (event) => {
      if (event.isComposing || event.keyCode === 229) return;
      if (["ArrowDown", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        cursor = Math.max(0, Math.min(options.length - 1, cursor + (event.key === "ArrowDown" ? 1 : -1)));
        draw();
        list.querySelectorAll(".bt-option")[cursor]?.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter") {
        event.preventDefault();
        if (!busy) options[cursor]?.run();
      } else if (event.key === "Backspace" && !input3.value) {
        if (picked.length) picked.pop();
        else admin = null;
        draw();
      }
    };
    message.oninput = () => {
      message.style.height = "34px";
      message.style.height = Math.min(140, message.scrollHeight) + "px";
      draw();
    };
    message.onkeydown = (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        if (!event.repeat && !submit.disabled) run2(makeGroup);
      }
    };
    submit.onclick = create.onclick = () => run2(makeGroup);
    dismiss.onclick = () => close(true);
    function escape(event) {
      if (!pane.hidden && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close(true);
      }
    }
    window.addEventListener("keydown", escape, true);
    const resize = new ResizeObserver(() => {
      if (!pane.hidden) drop.style.top = to.offsetHeight + "px";
    });
    resize.observe(to);
    return { show: show2, close, dispose() {
      close();
      listMotion.dispose();
      resize.disconnect();
      window.removeEventListener("keydown", escape, true);
      pane.remove();
    } };
  }

  // create-bot.mjs
  function createBotPage({ host, getBots, models, create, onCreated, onOpen, onBack, notice, onLibrary }) {
    const pane = el("section", "", "bt-create pi-create-bot");
    pane.hidden = true;
    pane.setAttribute("role", "dialog");
    pane.setAttribute("aria-label", "创建 Bot");
    const head = el("div", "", "bt-create-head"), back = el("button", "", "bt-icon-btn"), closeButton = el("button", "", "bt-icon-btn");
    for (const [button4, label5, ico] of [[back, "返回新建聊天", "ChevronLeftIcon"], [closeButton, "关闭创建 Bot", "CloseIcon"]]) {
      button4.type = "button";
      button4.setAttribute("aria-label", label5);
      button4.append(icon(ico));
    }
    head.append(back, el("span", "创建 Bot", "bt-create-title"), closeButton);
    const body = el("div", "", "bt-create-body"), card2 = el("form", "", "bt-create-card");
    const preview = el("div", "", "bt-create-preview"), picture = el("span", "", "bt-create-pop"), title = el("span", "", "bt-create-name");
    preview.append(picture, title);
    const looks = el("div", "", "bt-create-looks"), nameField = el("label", "", "bt-field"), name = el("input", "", "bt-input");
    name.maxLength = 200;
    name.setAttribute("aria-label", "新 Bot 名称");
    nameField.append(el("span", "名字", "bt-field-label"), name);
    const modelField = el("label", "", "bt-field"), model = el("select", "", "bt-input");
    model.setAttribute("aria-label", "新 Bot 模型");
    modelField.append(el("span", "模型", "bt-field-label"), model, el("span", "Bot 会使用这个模型，以后可以在详情里修改。", "bt-note"));
    const error = el("div", "", "bt-error");
    error.setAttribute("role", "alert");
    error.hidden = true;
    const footer2 = el("div", "", "bt-create-foot"), cancel = el("button", "后退", "bt-soft"), submit = el("button", "创建", "bt-send bt-create-go");
    cancel.type = "button";
    submit.type = "submit";
    footer2.append(cancel, submit);
    card2.append(preview, el("div", "形象", "bt-create-step"), looks, nameField, modelField, error, footer2);
    body.append(card2);
    pane.append(head, body);
    host.append(pane);
    let draft, editor, revision = 0, busy = false;
    function fallback() {
      let next = "新 Bot", n = 2;
      while (getBots().some((bot) => bot.name.toLowerCase() === next.toLowerCase())) next = "新 Bot " + n++;
      return next;
    }
    function paint() {
      const finalName = name.value.trim() || name.placeholder;
      title.textContent = finalName;
      picture.replaceChildren(mark(lookOf(draft), 88, true, { id: "new-bot", gaze: true, pokeable: true }));
      const problem = nameProblem(finalName) || (getBots().some((bot) => bot.name.toLowerCase() === finalName.toLowerCase()) ? "这个名字已被使用，请换一个。" : "");
      error.textContent = problem || "";
      error.hidden = !problem;
      submit.disabled = busy || Boolean(problem);
    }
    function close() {
      revision++;
      pane.hidden = true;
      editor?.dispose();
      editor = null;
      looks.replaceChildren();
    }
    function backToChat() {
      if (busy) return;
      close();
      onBack();
    }
    function show2(start = "") {
      if (busy) return;
      notice("");
      onOpen();
      close();
      const token = revision;
      draft = { role: "Worker", instructions: "", modelKey: "", avatar: { shape: MAIN_LOOK.shape }, color: MAIN_LOOK.color };
      name.value = start;
      name.placeholder = fallback();
      model.replaceChildren();
      const option = el("option", "使用 DriFox 默认模型");
      option.value = "";
      model.append(option);
      model.disabled = false;
      editor = avatarEditor({ bot: draft, anchor: looks, onLibrary, onClose: () => {
      }, onError: (message) => notice(message), onSave: (patch) => {
        Object.assign(draft, patch);
        paint();
      } });
      editor.node.setAttribute("role", "group");
      editor.node.setAttribute("aria-label", "新 Bot 形象");
      looks.append(editor.node);
      pane.hidden = false;
      paint();
      body.scrollTop = 0;
      name.focus();
      models().then((catalog) => {
        if (pane.hidden || token !== revision) return;
        for (const item of catalog) {
          const option2 = el("option", (item.alias || item.label || String(item.key).split("/").pop()) + (item.providerName ? " · " + item.providerName : ""));
          option2.value = item.key;
          option2.title = item.key;
          model.append(option2);
        }
      }).catch(() => {
        if (!pane.hidden && token === revision) notice("模型列表读取失败，仍可使用 DriFox 默认模型创建 Bot。");
      });
    }
    name.oninput = paint;
    back.onclick = cancel.onclick = backToChat;
    closeButton.onclick = () => {
      if (!busy) close();
    };
    card2.onsubmit = async (event) => {
      event.preventDefault();
      if (busy) return;
      paint();
      if (submit.disabled) return;
      busy = true;
      submit.disabled = true;
      submit.textContent = "创建中…";
      name.disabled = model.disabled = cancel.disabled = back.disabled = closeButton.disabled = true;
      looks.inert = true;
      const token = revision;
      try {
        const bot = await create({ ...draft, name: name.value.trim() || name.placeholder, modelKey: model.value });
        if (token !== revision) return;
        close();
        onCreated(bot);
      } catch (failure) {
        if (token === revision) {
          error.textContent = failure.message || String(failure);
          error.hidden = false;
        }
      } finally {
        busy = false;
        submit.textContent = "创建";
        submit.disabled = false;
        name.disabled = model.disabled = cancel.disabled = back.disabled = closeButton.disabled = false;
        looks.inert = false;
      }
    };
    const escape = (event) => {
      if (!pane.hidden && event.key === "Escape" && !busy) {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    };
    window.addEventListener("keydown", escape, true);
    return { show: show2, close, isOpen: () => !pane.hidden, dispose() {
      close();
      window.removeEventListener("keydown", escape, true);
      pane.remove();
    } };
  }

  // drawer-motion.mjs
  function createDrawerMotion({ panel, conversation, trigger, onClose, onChange }) {
    let opened = false, animation = null, revision = 0, disposed = false;
    const reduce = matchMedia("(prefers-reduced-motion: reduce)");
    function set(next) {
      if (disposed || next === opened) return;
      if (next) panel.getRootNode().host?.dispatchEvent(new CustomEvent("pi-bot:details-open"));
      const ticket = ++revision, wasHidden = panel.hidden;
      const from = wasHidden ? "translateX(100%)" : getComputedStyle(panel).transform;
      animation?.cancel();
      opened = next;
      trigger.setAttribute("aria-expanded", String(next));
      conversation.toggleAttribute("data-details-open", next);
      onChange?.(next);
      panel.hidden = false;
      panel.inert = !next;
      panel.setAttribute("aria-hidden", String(!next));
      panel.style.transform = next ? "translateX(0)" : "translateX(100%)";
      if (!next) {
        onClose?.();
        if (panel.contains(panel.getRootNode().activeElement)) trigger.focus();
      }
      if (reduce.matches) {
        panel.hidden = !next;
        return;
      }
      panel.getBoundingClientRect();
      animation = panel.animate([{ transform: from === "none" ? "translateX(0)" : from }, { transform: panel.style.transform }], { duration: 300, easing: "cubic-bezier(.2,0,0,1)", fill: "both" });
      animation.finished.then(() => {
        if (ticket === revision && !disposed) {
          panel.hidden = !opened;
          animation?.cancel();
          animation = null;
        }
      }, () => {
      });
    }
    return { set, isOpen: () => opened, dispose() {
      disposed = true;
      revision++;
      animation?.cancel();
    } };
  }

  // frame-layout.mjs
  var MIN_CHAT = 420;
  var RAIL_WIDTH = 64;
  var SIDEBAR_MIN = 220;
  var SIDEBAR_MAX = 420;
  function frameLayout({ viewport, width = 280, collapsed = false, drawer = false, panel = false, panelWidth = 320, requested = false }) {
    width = Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, width));
    let left = collapsed ? "rail" : viewport >= width + MIN_CHAT ? "open" : drawer ? "drawer" : "rail";
    let occupied = left === "open" ? width : RAIL_WIDTH, panelState = panel ? "shown" : "none";
    if (panel && viewport < occupied + MIN_CHAT + panelWidth) {
      if (!requested) panelState = "folded";
      else {
        if (left === "open") {
          left = "rail";
          occupied = RAIL_WIDTH;
        }
        panelState = viewport < occupied + MIN_CHAT + panelWidth ? "overlay" : "shown";
      }
    }
    return { left, panel: panelState, width, room: Math.max(0, viewport - occupied) };
  }
  function dragColumn(x) {
    return x < (RAIL_WIDTH + SIDEBAR_MIN) / 2 ? { collapsed: true, width: 280 } : { collapsed: false, width: Math.round(Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, x))) };
  }
  function createFrameLayout({ app, splitter, button: button4, getPanel, getPanelWidth = () => 320, closePanel }) {
    const storage = globalThis.localStorage;
    const read = (key, fallback) => {
      try {
        return storage.getItem(key) ?? fallback;
      } catch {
        return fallback;
      }
    };
    const save = (key, value) => {
      try {
        storage.setItem(key, String(value));
      } catch {
      }
    };
    let width = Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, Number(read("pi-bot.sidebarWidth", 280)) || 280)), collapsed = read("pi-bot.sidebarCollapsed", "false") === "true", drawer = false, requested = false, dragging = false, disposed = false, frame = 0, applying = false;
    function apply() {
      if (disposed || applying) return;
      applying = true;
      try {
        const layout = frameLayout({ viewport: app.getBoundingClientRect().width, width, collapsed, drawer, panel: getPanel(), panelWidth: getPanelWidth(), requested });
        layout.left = window.driSide && (window.driCompact || window.innerWidth < 124) ? "rail" : "open";
        layout.panel = getPanel() ? window.innerWidth >= 420 + getPanelWidth() ? "shown" : "overlay" : "none";
        if (layout.panel === "folded") closePanel();
        if (app.dataset.frameLayout !== layout.left) app.dataset.frameLayout = layout.left;
        app.toggleAttribute("data-sidebar-collapsed", layout.left === "rail");
        app.toggleAttribute("data-sidebar-drawer", layout.left === "drawer");
        app.toggleAttribute("data-details-docked", layout.panel === "shown");
        app.querySelector(".bt-side").classList.toggle("bt-rail", layout.left === "rail");
        if (app.style.getPropertyValue("--pi-sidebar-width") !== width + "px") app.style.setProperty("--pi-sidebar-width", width + "px");
        splitter.hidden = layout.left === "rail" && !dragging;
        splitter.setAttribute("aria-valuemin", layout.left === "rail" ? RAIL_WIDTH : SIDEBAR_MIN);
        splitter.setAttribute("aria-valuemax", SIDEBAR_MAX);
        splitter.setAttribute("aria-valuenow", layout.left === "rail" ? RAIL_WIDTH : width);
        button4.setAttribute("aria-label", layout.left === "rail" ? "展开侧栏" : "收起侧栏");
        button4.title = button4.getAttribute("aria-label");
      } finally {
        applying = false;
      }
    }
    function schedule() {
      if (!disposed && !frame) frame = requestAnimationFrame(() => {
        frame = 0;
        drawer = false;
        requested = false;
        apply();
      });
    }
    function setCollapsed(value) {
      collapsed = value;
      drawer = !value;
      save("pi-bot.sidebarCollapsed", value);
      apply();
    }
    splitter.onpointerdown = (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      dragging = true;
      splitter.setPointerCapture?.(event.pointerId);
      splitter.classList.add("dragging");
      app.setAttribute("data-column-resizing", "");
    };
    splitter.onpointermove = (event) => {
      if (!dragging) return;
      const next = dragColumn(event.clientX - app.getBoundingClientRect().left);
      collapsed = next.collapsed;
      if (!collapsed) width = next.width;
      drawer = !collapsed;
      apply();
    };
    const finish = () => {
      if (!dragging) return;
      dragging = false;
      splitter.classList.remove("dragging");
      app.removeAttribute("data-column-resizing");
      save("pi-bot.sidebarWidth", width);
      save("pi-bot.sidebarCollapsed", collapsed);
      apply();
    };
    splitter.onpointerup = finish;
    splitter.onpointercancel = finish;
    splitter.onlostpointercapture = finish;
    const separatorKey = (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      width = event.key === "Home" ? SIDEBAR_MIN : event.key === "End" ? SIDEBAR_MAX : Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, width + (event.key === "ArrowLeft" ? -16 : 16)));
      collapsed = false;
      save("pi-bot.sidebarWidth", width);
      save("pi-bot.sidebarCollapsed", false);
      apply();
    };
    splitter.tabIndex = 0;
    splitter.setAttribute("aria-orientation", "vertical");
    splitter.addEventListener("keydown", separatorKey);
    const outside = (event) => {
      if (!app.hasAttribute("data-sidebar-drawer") || event.target.closest(".sidebar")) return;
      drawer = false;
      apply();
    };
    app.addEventListener("pointerdown", outside);
    const observer = new ResizeObserver(schedule);
    observer.observe(app);
    apply();
    return { setCollapsed, panelChanged(open) {
      requested = open;
      apply();
    }, dispose() {
      disposed = true;
      observer.disconnect();
      cancelAnimationFrame(frame);
      app.removeEventListener("pointerdown", outside);
      splitter.removeEventListener("keydown", separatorKey);
      splitter.onpointerdown = splitter.onpointermove = splitter.onpointerup = splitter.onpointercancel = splitter.onlostpointercapture = null;
    } };
  }

  // details-resize.mjs
  function createDetailsResize({ app, panel, onChange }) {
    const min = 260, max = 520, key = "pi-bot.detailsWidth";
    let preferred = 320, dragging = false, pointer = null;
    try {
      preferred = Math.max(min, Math.min(max, Number(localStorage.getItem(key)) || 320));
    } catch {
    }
    const grip = document.createElement("div");
    grip.className = "pi-details-splitter";
    grip.tabIndex = 0;
    grip.setAttribute("role", "separator");
    grip.setAttribute("aria-label", "调整详情侧栏宽度");
    grip.setAttribute("aria-orientation", "vertical");
    panel.append(grip);
    function apply() {
      app.style.setProperty("--pi-details-width", preferred + "px");
      grip.setAttribute("aria-valuemin", min);
      grip.setAttribute("aria-valuemax", max);
      grip.setAttribute("aria-valuenow", preferred);
      onChange?.();
    }
    function persist() {
      try {
        localStorage.setItem(key, String(preferred));
      } catch {
      }
    }
    const down = (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      dragging = true;
      pointer = event.pointerId;
      grip.setPointerCapture(pointer);
      app.setAttribute("data-column-resizing", "");
    };
    const move = (event) => {
      if (!dragging || event.pointerId !== pointer) return;
      preferred = Math.round(Math.max(min, Math.min(max, app.getBoundingClientRect().right - event.clientX)));
      apply();
    };
    const finish = () => {
      if (!dragging) return;
      dragging = false;
      pointer = null;
      app.removeAttribute("data-column-resizing");
      persist();
    };
    const keydown = (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      preferred = event.key === "Home" ? min : event.key === "End" ? max : Math.max(min, Math.min(max, preferred + (event.key === "ArrowLeft" ? 16 : -16)));
      apply();
      persist();
    };
    grip.addEventListener("pointerdown", down);
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", finish);
    grip.addEventListener("pointercancel", finish);
    grip.addEventListener("lostpointercapture", finish);
    grip.addEventListener("keydown", keydown);
    apply();
    return { width: () => preferred, dispose() {
      finish();
      grip.remove();
    } };
  }

  // learning.mjs
  function createLearning({ app, chat, call, refresh, notice }) {
    const library = el("dialog", "", "pi-learning-dialog pi-learning-library"), head = el("header"), close = soft("关闭工作经验", () => library.close()), host = el("section", "", "pi-learning-suggestions");
    head.append(el("h2", "工作经验"), close);
    library.append(head, host);
    app.append(library);
    let dialog, key = "", disposed = false, lastState, lastSelected;
    const expanded = /* @__PURE__ */ new Map();
    async function text(id, part) {
      let result = "", offset = 0;
      for (let i = 0; i < 4; i++) {
        const chunk = await call("team.learning", { action: "text", id, part, offset });
        result += chunk.text;
        if (chunk.next >= chunk.total) return result;
        if (chunk.next <= offset) throw Error("提案内容读取中断，请重试。");
        offset = chunk.next;
      }
      throw Error("提案内容超出预览范围。");
    }
    async function open(proposal) {
      dialog?.remove();
      const view = el("dialog", "", "pi-learning-dialog");
      dialog = view;
      const title = el("h2", proposal.kind === "skill" ? "保存工作经验为 Skill" : "更新项目规则 AGENTS.md"), close2 = soft("关闭", () => view.close()), head2 = el("header");
      head2.append(title, close2);
      const content = el("div", "正在读取提案…", "pi-learning-body"), status = el("p", "", "pi-learning-status");
      status.setAttribute("role", "status");
      view.append(head2, content, status);
      app.append(view);
      view.addEventListener("close", () => {
        view.remove();
        if (dialog === view) dialog = null;
      });
      view.showModal();
      try {
        const [after, before] = await Promise.all([text(proposal.id, "content"), proposal.kind === "agents" ? text(proposal.id, "before") : Promise.resolve("")]);
        if (disposed || dialog !== view) return;
        content.replaceChildren();
        content.append(el("p", proposal.reason));
        if (proposal.path) content.append(el("p", proposal.path, "pi-learning-path"));
        if (proposal.kind === "skill") content.append(el("h3", proposal.name), el("p", proposal.description || ""));
        if (proposal.private && proposal.kind === "skill") content.append(el("p", "这是私密 Bot 的经验提案。确认保存会将下方内容加入所有 Bot 都可读取的共享能力库；请先检查并确认愿意共享。", "pi-learning-status"));
        if (proposal.kind === "agents") {
          const previous = el("details");
          previous.append(el("summary", "修改前"), el("pre", before || "（原文件不存在或为空）"));
          content.append(previous);
        }
        content.append(el("h3", proposal.kind === "skill" ? "Skill 内容" : "修改后"), el("pre", after));
        const actions = el("div", "", "bt-actions"), decline = soft("拒绝", () => answer(false)), approve = soft(proposal.status === "applying" ? "核对保存状态" : "确认保存", () => answer(true));
        decline.disabled = proposal.status === "applying";
        actions.append(decline, approve);
        content.append(actions);
        async function answer(approved) {
          approve.disabled = decline.disabled = true;
          view.setAttribute("aria-busy", "true");
          status.textContent = approved ? "正在核对并保存…" : "正在保存拒绝记录…";
          try {
            await call("team.learning", { action: "answer", id: proposal.id, approve: approved });
            view.close();
            notice(approved ? proposal.kind === "skill" ? "Skill 已保存并分配给提出建议的 Bot。" : "项目规则已保存。" : "已拒绝，未修改文件或能力。");
            await refresh();
          } catch (error) {
            status.textContent = error.message || "保存未确认，请重试。";
            approve.disabled = false;
            decline.disabled = proposal.status === "applying";
          } finally {
            view.removeAttribute("aria-busy");
          }
        }
      } catch (error) {
        if (dialog === view) {
          content.textContent = error.message || "无法读取提案。";
        }
      }
    }
    function update(state, selected2) {
      lastState = state;
      lastSelected = selected2;
      if (library.open && library.dataset.botId !== selected2?.id) library.close();
      const news = state.learningNews || { pending: [], running: [] }, botId = selected2?.kind === "bot" ? selected2.id : null, proposals = (news.pending || []).filter((p) => p.botId === botId), running2 = (news.running || []).includes(botId), review = news.reviews?.[botId];
      const next = JSON.stringify([botId, proposals, running2, review]);
      if (next === key) return;
      key = next;
      host.hidden = !botId;
      if (!botId) return;
      host.replaceChildren();
      const panel = el("details", "", "pi-learning-panel"), summary = el("summary", "工作经验", "pi-learning-label"), body = el("div", "", "pi-learning-content");
      panel.open = true;
      panel.addEventListener("toggle", () => expanded.set(botId, panel.open));
      if (proposals.length) summary.append(el("span", String(proposals.length), "pi-learning-count"));
      if (running2) summary.append(el("span", "复盘中", "pi-learning-count"));
      panel.append(summary, body);
      host.append(panel);
      const head2 = el("div", "", "pi-learning-heading"), status = el("span", running2 ? "正在复盘已完成的任务…" : proposals.length ? proposals.length + " 条工作经验建议待确认" : "将完成的工作整理成经验，确认后才保存。");
      status.setAttribute("role", "status");
      const reviewButton = soft("复盘经验", async () => {
        try {
          const result = await call("team.learning", { action: "review", botId });
          notice(result.busy ? "已有经验复盘正在进行。" : "正在复盘，生成的建议会显示在这里；不会自动写入。");
          await refresh();
        } catch (error) {
          notice(error.message);
        }
      });
      reviewButton.title = "将已完成任务整理成经验建议，由你确认后保存";
      reviewButton.disabled = running2;
      head2.append(status, reviewButton);
      body.append(head2);
      if (review?.error) body.append(el("p", "上次复盘未完成：" + review.error, "pi-learning-hint"));
      else if (review && review.proposed === 0) body.append(el("p", "最近这次复盘没有发现需要新增的通用经验。", "pi-learning-hint"));
      for (const p of proposals) {
        const card2 = el("div", "", "pi-learning-card"), copy2 = el("div");
        copy2.append(el("strong", p.kind === "skill" ? "建议保存 Skill：" + p.name : "建议更新 AGENTS.md"), el("p", p.reason));
        card2.append(copy2, soft("查看并确认", () => open(p)));
        body.append(card2);
      }
    }
    return { update, show(botId) {
      if (!botId || lastSelected?.id !== botId) return;
      library.dataset.botId = botId;
      if (!library.open) library.showModal();
    }, review(botId) {
      if (!botId || lastSelected?.id !== botId) return;
      this.show(botId);
      host.querySelector(".pi-learning-heading button")?.click();
    }, dispose() {
      disposed = true;
      dialog?.remove();
      library.remove();
    } };
  }

  // details-preview.mjs
  var folderName = (value) => String(value).replace(/[\\/]+$/, "").split(/[\\/]/).pop() || value;
  function createDetailsPreview({ app, body, tabs, getState, getSelection, call, patch, openSettings, openNative, openBrowser, openWorkspace, openSkills, openMemory, openSchedules, openUsage, isActive }) {
    let key = "", tab = "details", fingerprint = "", menu = null, anchor = null, disposed = false;
    let models = null, workspaces = null, catalogPending = false, catalogAt = 0;
    const previews = /* @__PURE__ */ new Map(), pending = /* @__PURE__ */ new Set();
    const openAbout = /* @__PURE__ */ new Set();
    const safe = (action) => () => Promise.resolve().then(action).catch(() => {
    });
    function close() {
      leaveMenu(menu);
      menu = null;
      anchor?.setAttribute("aria-expanded", "false");
      anchor = null;
    }
    function button4(label5, cls, action) {
      const b = el("button", label5, cls);
      b.type = "button";
      b.onclick = safe(action);
      return b;
    }
    function section2(label5, ...nodes) {
      const box2 = el("section", "", "pi-detail-section"), surface = el("div", "", "pi-detail-surface");
      if (label5) box2.append(el("h3", label5, "bt-section-title"));
      surface.append(...nodes);
      box2.append(surface);
      return box2;
    }
    function chip(name) {
      const box2 = el("span", "", "pi-detail-icon");
      box2.append(icon(name));
      return box2;
    }
    function card2(label5, sub, action, aria, field5 = "") {
      const b = button4("", "bt-model-trigger pi-detail-select", action);
      b.dataset.wide = "";
      b.setAttribute("aria-label", aria);
      b.setAttribute("aria-haspopup", "menu");
      b.setAttribute("aria-expanded", "false");
      b.title = [label5, sub].filter(Boolean).join(" · ");
      const copy2 = el("span", "", "bt-model-copy");
      copy2.append(el("span", label5, "bt-model-name"));
      if (sub) copy2.append(el("span", sub, "bt-model-provider"));
      b.append(chip(field5 ? "ModelIcon" : "FolderIcon"));
      if (field5) {
        b.classList.add("pi-detail-model");
        b.append(el("span", field5, "pi-detail-label"));
      }
      b.append(copy2, icon("ChevronDownIcon"));
      return b;
    }
    function showMenu(trigger, label5) {
      if (anchor === trigger) {
        close();
        return null;
      }
      close();
      anchor = trigger;
      trigger.setAttribute("aria-expanded", "true");
      menu = el("div", "", "bt-menu bt-model-menu pi-settings-menu");
      menu.setAttribute("role", "menu");
      menu.setAttribute("aria-label", label5);
      app.append(menu);
      const r = trigger.getBoundingClientRect(), width = Math.min(300, innerWidth - 16), below = innerHeight - r.bottom;
      Object.assign(menu.style, { position: "fixed", width: width + "px", left: Math.max(8, Math.min(r.right - width, innerWidth - width - 8)) + "px", maxHeight: Math.max(100, Math.min(400, Math.max(below, r.top) - 16)) + "px" });
      if (below > 250 || below >= r.top) menu.style.top = r.bottom + 4 + "px";
      else menu.style.bottom = innerHeight - r.top + 4 + "px";
      return menu;
    }
    function choice(target, label5, checked, action, sub = "") {
      const b = button4("", "", () => {
        close();
        return action();
      });
      b.setAttribute("role", "menuitemradio");
      b.setAttribute("aria-checked", String(checked));
      const copy2 = el("span", "", "bt-folder-copy");
      copy2.append(el("span", label5, "bt-menu-label"));
      if (sub) copy2.append(el("span", sub, "bt-folder-path"));
      b.append(copy2, el("span", checked ? "✓" : "", "bt-model-tick" + (checked ? " bt-pop-in" : "")));
      target.append(b);
    }
    function modelMenu(trigger, item) {
      const target = showMenu(trigger, "选择模型");
      if (!target) return;
      choice(target, "使用 DriFox 默认模型", !item.modelKey, () => patch(item.id, { modelKey: "" }));
      if (models === null) {
        target.append(el("div", "模型读取失败，请重开详情重试", "bt-note"));
        return;
      }
      let provider = "";
      for (const model of models) {
        const group = model.providerName || model.providerId || "DriFox 模型";
        if (provider !== group) {
          provider = group;
          target.append(el("div", group, "bt-model-group"));
        }
        choice(target, model.alias || model.label || String(model.key).split("/").pop(), item.modelKey === model.key, () => patch(item.id, { modelKey: model.key }));
      }
    }
    function folderMenu(trigger, item) {
      const target = showMenu(trigger, "工作文件夹");
      if (!target) return;
      choice(target, "当前 DriFox 工作区", !item.workDir, () => patch(item.id, { workDir: "" }));
      const paths = [...new Set([item.workDir, workspaces?.current, ...(workspaces?.projects || []).map((p) => p.path)].filter(Boolean))];
      for (const path of paths) choice(target, folderName(path), item.workDir === path, () => patch(item.id, { workDir: path }), path);
      target.append(button4("输入路径…", "", () => {
        target.replaceChildren();
        const entry = el("input", "", "bt-folder-input"), use = button4("使用此文件夹", "", () => {
          const value = entry.value.trim();
          if (value) {
            close();
            return patch(item.id, { workDir: value });
          }
        });
        entry.value = item.workDir || "";
        entry.setAttribute("aria-label", "完整文件夹路径");
        entry.placeholder = "完整文件夹路径";
        entry.onkeydown = (e) => {
          if (e.key === "Enter" && !e.isComposing) {
            e.preventDefault();
            use.click();
          }
        };
        target.append(entry, use);
        entry.focus();
      }));
    }
    function load(item) {
      const now = Date.now();
      if (!catalogPending && now - catalogAt > 3e4) {
        catalogPending = true;
        catalogAt = now;
        Promise.allSettled([call("team.models", {}), call("team.workspaces", {})]).then(([m, w]) => {
          catalogPending = false;
          if (disposed) return;
          models = m.status === "fulfilled" && Array.isArray(m.value) ? m.value : null;
          workspaces = w.status === "fulfilled" ? w.value : null;
          renderCurrent();
        });
      }
      const saved = previews.get(item.id);
      if (!pending.has(item.id) && (!saved || now - saved.at > 15e3)) {
        pending.add(item.id);
        call("team.bot.preview", { botId: item.id }).then((value) => {
          if (!disposed) {
            previews.set(item.id, { ...value, at: Date.now() });
            renderCurrent();
          }
        }, () => {
          if (!disposed) previews.set(item.id, { at: Date.now(), permissionStatus: "unavailable" });
        }).finally(() => pending.delete(item.id));
      }
    }
    function renderCurrent() {
      if (!isActive()) return;
      const selection = getSelection();
      if (selection?.kind === "bot") {
        const item = getState().bots.find((b) => b.id === selection.id);
        if (item) render(item);
      }
    }
    function setTab(next) {
      if (tab === next) return;
      close();
      tab = next;
      fingerprint = "";
      renderCurrent();
      body.dataset.move = "tab";
    }
    function render(item) {
      if (disposed) return;
      const selection = getSelection();
      if (selection?.kind !== "bot" || selection.id !== item.id) return;
      if (key !== item.id) {
        key = item.id;
        tab = "details";
        fingerprint = "";
        close();
      }
      load(item);
      const state = getState(), preview = previews.get(item.id), usage = state.usageSummaries?.["bot:" + item.id], tasks = (state.schedules?.tasks || []).filter((t) => t.targetKind === "bot" && t.targetId === item.id && t.enabled);
      const next = JSON.stringify([item.modelKey, item.workDir, item.instructions, item.name, item.role, item.agentMode, item.hostTools, item.capabilities, preview?.memoryCount, models, workspaces, usage, tasks, tab]);
      if (next === fingerprint) return;
      if (menu) return;
      fingerprint = next;
      tabs.hidden = false;
      tabs.replaceChildren();
      tabs.setAttribute("role", "tablist");
      tabs.setAttribute("aria-label", "机器人详情");
      for (const [value, label5] of [["details", "详情"], ["library", "资料库"], ["computer", "电脑"]]) {
        const b = button4(label5, "bt-tab", () => setTab(value));
        b.setAttribute("role", "tab");
        b.setAttribute("aria-selected", String(tab === value));
        b.setAttribute("aria-controls", "detail-body");
        b.id = "preview-tab-" + value;
        b.onkeydown = (event) => {
          if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
            event.preventDefault();
            const order = ["details", "library", "computer"];
            setTab(event.key === "Home" ? order[0] : event.key === "End" ? order[2] : order[(order.indexOf(tab) + (event.key === "ArrowRight" ? 1 : 2)) % 3]);
            tabs.querySelector("[aria-selected=true]")?.focus();
          }
        };
        tabs.append(b);
      }
      body.setAttribute("role", "tabpanel");
      body.setAttribute("aria-labelledby", "preview-tab-" + tab);
      body.replaceChildren();
      if (tab === "computer") {
        const box2 = el("div", "", "pi-browser-card");
        box2.append(icon("GlobeIcon"), el("div", "DriFox 浏览器", "pi-preview-heading"), el("div", "使用当前 DriFox 浏览器的登录状态。", "bt-note"), button4("打开网页", "bt-soft bt-soft-sm", () => openBrowser(item)), button4("打开工作台", "bt-soft bt-soft-sm", () => openWorkspace(item)), button4("查找聊天记录", "bt-soft bt-soft-sm", () => openNative(item)));
        body.append(box2);
        return;
      }
      if (tab === "library") {
        body.append(el("p", "在这里管理这个 Bot 的记忆、技能和工作文件夹。", "pi-library-hint"));
        const row3 = (name, label5, value, action) => {
          const b = button4("", "pi-detail-row pi-library-row", action);
          b.append(chip(name), el("span", label5, "pi-detail-label"), el("span", value, "pi-detail-value"), icon("ChevronRightIcon"));
          return b;
        };
        const count = preview?.memoryCount, memory = row3("MemoryIcon", "它记住了什么", Number.isFinite(count) ? count ? count + " 条" : "还没有" : "查看", () => openMemory(item));
        const skills = row3("SkillIcon", "技能", item.capabilities?.length ? item.capabilities.length + " 项" : "无", () => openSkills(item));
        let folder2;
        folder2 = row3("FolderIcon", "工作文件夹", item.workDir ? folderName(item.workDir) : "当前 DriFox 工作区", () => folderMenu(folder2, item));
        folder2.setAttribute("aria-label", "选择机器人工作文件夹");
        folder2.setAttribute("aria-haspopup", "menu");
        folder2.setAttribute("aria-expanded", "false");
        folder2.title = item.workDir || workspaces?.current || "跟随 DriFox 当前工作区";
        body.append(section2("", memory, skills, folder2));
        return;
      }
      const model = models?.find((m) => m.key === item.modelKey) || (item.modelKey ? null : models?.find((m) => m.isDefault) || models?.[0]);
      let modelButton;
      modelButton = card2(model?.alias || model?.label || String(model?.key || "").split("/").pop() || (item.modelKey ? item.modelKey.split("/").at(-1) : models === null ? "正在读取模型…" : "使用 DriFox 默认模型"), model?.providerName || model?.providerId || "", () => modelMenu(modelButton, item), "选择机器人模型", "模型");
      body.append(section2("", modelButton));
      if (models === null && !catalogPending) modelButton.querySelector(".bt-model-name").textContent = "模型读取失败，点击重试";
      if (models === null) modelButton.onclick = safe(() => {
        catalogAt = 0;
        load(item);
      });
      const manage = button4("管理工具", "bt-more", () => window.driTools(item.id));
      const note = el("div", "选择这位成员可使用的工具。要减少确认，请在 Bot 面板右上角开启「免授权」。", "bt-note");
      body.append(section2("工具与权限", manage, note));
      if (item.instructions) body.append(section2("说明", aboutContent(item.instructions, { open: openAbout.has(item.id), onToggle: (value) => value ? openAbout.add(item.id) : openAbout.delete(item.id) })));
      else body.append(section2("说明", button4("在 Bot 设置里添加说明", "bt-more", () => openSettings(item))));
      const usageRow = button4("", "pi-preview-usage pi-detail-row", openUsage), stats = detailUsageLabel(usage);
      usageRow.title = stats;
      usageRow.append(chip("GaugeIcon"), el("span", "用量", "pi-detail-label"), el("span", stats, "pi-detail-value"), icon("ChevronRightIcon"));
      const schedules = el("div", "", "bt-task-list");
      if (tasks.length) {
        for (const task of tasks.slice(0, 3)) {
          const b = button4("", "bt-task-line pi-detail-row", () => openSchedules(item));
          b.append(chip("ClockIcon"), el("span", task.title, "bt-task-line-title"), icon("ChevronRightIcon"));
          schedules.append(b);
        }
      } else {
        const b = button4("", "pi-detail-row", () => openSchedules(item));
        b.append(chip("ClockIcon"), el("span", "定时任务", "pi-detail-label"), el("span", "添加", "pi-detail-value"), icon("ChevronRightIcon"));
        schedules.append(b);
      }
      body.append(section2("这个 Bot", usageRow, schedules));
    }
    const outside = (e) => {
      if (menu && !e.composedPath().includes(menu) && !e.composedPath().includes(anchor)) {
        close();
        renderCurrent();
      }
    };
    const escape = (e) => {
      if (e.key === "Escape" && menu) {
        e.preventDefault();
        e.stopPropagation();
        const prior = anchor;
        close();
        renderCurrent();
        prior?.focus();
      }
    };
    const scroll = (e) => {
      if (menu && !e.composedPath().includes(menu)) {
        close();
        renderCurrent();
      }
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape, true);
    app.addEventListener("scroll", scroll, true);
    return { render, close, reset() {
      key = "";
      fingerprint = "";
      close();
    }, preview: (id) => previews.get(id), dispose() {
      disposed = true;
      close();
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape, true);
      app.removeEventListener("scroll", scroll, true);
    } };
  }

  // questions.mjs
  function createQuestions({ app, getQuestions, answer, nameOf, onError }) {
    const drafts = /* @__PURE__ */ new Map(), sending = /* @__PURE__ */ new Set();
    let closed = false;
    const optionsOf = (q) => q.options || q.choices?.map((label5) => ({ label: label5 })) || [];
    const stateOf = (q) => {
      if (!drafts.has(q.id)) drafts.set(q.id, { custom: "", selected: [] });
      return drafts.get(q.id);
    };
    async function submit(q, input3) {
      if (sending.has(q.id)) return;
      sending.add(q.id);
      paintBusy(q.id, true);
      try {
        await answer({ id: q.id, ...input3 });
        drafts.delete(q.id);
      } catch (error) {
        onError(error);
      } finally {
        sending.delete(q.id);
        if (!closed) paintBusy(q.id, false);
      }
    }
    function paintBusy(id, busy) {
      for (const card2 of app.querySelectorAll("[data-question-id]")) if (card2.dataset.questionId === id) {
        card2.setAttribute("aria-busy", String(busy));
        for (const button4 of card2.querySelectorAll("button")) button4.disabled = busy;
        card2.update?.();
      }
    }
    function render(q) {
      const settled = q.status !== "pending", options = optionsOf(q), draft = stateOf(q);
      const card2 = el("form", "", "bt-q question-card" + (settled ? " bt-q-settled" : ""));
      card2.dataset.questionId = q.id;
      if (q.creationGreeting) card2.dataset.greeting = "";
      card2.setAttribute("aria-label", q.text);
      const head = el("div", "", "bt-q-head"), text = el("div", "", "bt-q-text");
      text.append(el("strong", nameOf(q.botId) + " 向你提问", "bt-q-detail"), el("p", q.text, "bt-q-title"));
      if (q.detail) text.append(el("div", q.detail, "bt-q-detail"));
      head.append(text);
      card2.append(head);
      if (settled) {
        if (q.status === "dismissed") card2.append(el("div", "已跳过", "bt-q-detail"));
        else {
          const rows2 = el("div", "", "bt-q-list"), chosen = [...q.selected || [], ...q.custom ? [q.custom] : []];
          for (const label5 of chosen.length ? chosen : [q.answer || "已回答"]) {
            const row3 = el("div", "", "bt-q-opt"), body = el("span", "", "bt-q-body"), check = el("span", "", "bt-q-check");
            body.append(el("span", label5, "bt-q-label"));
            check.append(icon("CheckIcon"));
            row3.append(body, check);
            rows2.append(row3);
          }
          card2.append(rows2);
        }
        if (q.deliveryPending) {
          card2.append(el("div", q.deliveryError ? "回答已保存，等待重试派发：" + q.deliveryError : "回答已保存，正在派发…", "bt-q-detail"));
          const retry = el("button", "重试派发", "bt-q-submit");
          retry.type = "button";
          retry.onclick = () => submit(q, { text: q.answer });
          card2.append(retry);
        }
        return card2;
      }
      const dismiss = el("button", "", "bt-q-x");
      dismiss.type = "button";
      dismiss.setAttribute("aria-label", "跳过问题");
      dismiss.append(icon("CloseIcon"));
      dismiss.onclick = () => submit(q, { dismissed: true });
      head.append(dismiss);
      const rows = el("div", "", "bt-q-list");
      rows.setAttribute("role", "group");
      card2.append(rows);
      const controls = [];
      let custom, send;
      const update = () => {
        controls.forEach((b, i) => {
          const selected2 = draft.selected.includes(options[i].label);
          if (q.multiSelect || q.native) {
            b.setAttribute("aria-pressed", String(selected2));
            b.querySelector(".bt-q-check").hidden = !selected2;
          }
        });
        if (send) send.disabled = sending.has(q.id) || !draft.selected.length && !draft.custom.trim();
      };
      const choose2 = (label5) => {
        if (sending.has(q.id)) return;
        if (q.multiSelect || q.native) {
          draft.selected = q.multiSelect ? draft.selected.includes(label5) ? draft.selected.filter((v) => v !== label5) : [...draft.selected, label5] : [label5];
          update();
          for (const b of controls) b.setAttribute("aria-pressed", String(draft.selected.includes(b.getAttribute("aria-label"))));
        } else submit(q, { selected: [label5] });
      };
      options.forEach((option, i) => {
        const pick = el("button", "", "bt-q-opt");
        pick.type = "button";
        pick.setAttribute("aria-label", option.label);
        pick.setAttribute("aria-keyshortcuts", String.fromCharCode(97 + i));
        pick.append(el("span", String.fromCharCode(65 + i), "bt-key"));
        const body = el("span", "", "bt-q-body");
        body.append(el("span", option.label, "bt-q-label"));
        if (option.description) body.append(el("span", option.description, "bt-q-desc"));
        pick.append(body);
        if (q.multiSelect || q.native) {
          const check = el("span", "", "bt-q-check");
          check.append(icon("CheckIcon"));
          pick.append(check);
        }
        pick.onclick = () => choose2(option.label);
        controls.push(pick);
        rows.append(pick);
      });
      if (q.allowCustom === true || !q.options) {
        const wrap = el("div", "", "bt-q-custom"), field5 = el("label", "", "bt-q-field");
        custom = el("textarea", "", "bt-q-input");
        custom.rows = 1;
        custom.placeholder = "输入自己的回答";
        custom.setAttribute("aria-label", "自己的回答");
        custom.value = draft.custom;
        custom.oninput = () => {
          draft.custom = custom.value;
          update();
        };
        custom.onkeydown = (e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
            e.preventDefault();
            card2.requestSubmit();
          }
        };
        field5.append(custom);
        wrap.append(field5);
        card2.append(wrap);
        if (q.creationGreeting) {
          wrap.hidden = !draft.custom && !draft.customOpen;
          card2.openCustom = () => {
            draft.customOpen = true;
            wrap.hidden = false;
            custom.focus();
          };
          const other = el("button", "", "bt-q-opt");
          other.type = "button";
          other.append(el("span", String.fromCharCode(65 + options.length), "bt-key"), el("span", "其他事情", "bt-q-label"));
          other.onclick = card2.openCustom;
          rows.append(other);
        }
      }
      if (q.multiSelect || custom) {
        const foot = el("div", "", "bt-q-foot");
        if (q.native) {
          const reject = el("button", "拒绝本次提问", "bt-soft");
          reject.type = "button";
          reject.onclick = () => submit(q, { rejectRequest: true });
          foot.append(reject);
        }
        send = el("button", q.native ? "提交回答" : "回答", "bt-q-submit");
        send.type = "submit";
        foot.append(send);
        card2.append(foot);
      }
      card2.onsubmit = (e) => {
        e.preventDefault();
        if (draft.selected.length || draft.custom.trim()) submit(q, { selected: draft.selected, custom: draft.custom });
      };
      card2.pick = choose2;
      card2.customInput = custom;
      card2.update = update;
      update();
      if (sending.has(q.id)) queueMicrotask(() => paintBusy(q.id, true));
      return card2;
    }
    function onKey(event) {
      if (event.defaultPrevented || event.isComposing || event.repeat || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || event.key.length !== 1) return;
      const typing = (node) => node?.matches?.('input,textarea,select,[contenteditable]:not([contenteditable="false"])');
      if (event.composedPath().some(typing) || typing(app.getRootNode().activeElement) || [...app.querySelectorAll('dialog[open],[role="dialog"],[aria-modal="true"]')].some((node) => !node.hidden && node.getClientRects().length)) return;
      const q = getQuestions().find((q2) => q2.status === "pending");
      if (!q) return;
      const card2 = [...app.querySelectorAll("[data-question-id]")].find((n) => n.dataset.questionId === q.id);
      if (!card2) return;
      const index = event.key.toUpperCase().charCodeAt(0) - 65, options = optionsOf(q);
      if (index >= 0 && index < options.length) {
        event.preventDefault();
        card2.pick(options[index].label);
      } else if (index === options.length && card2.customInput) {
        event.preventDefault();
        if (card2.openCustom) card2.openCustom();
        else card2.customInput.focus();
      }
    }
    app.addEventListener("keydown", onKey);
    return { render, close() {
      closed = true;
      drafts.clear();
      app.removeEventListener("keydown", onKey);
    } };
  }

  // upstream/formula.mjs
  var FUNCTIONS = {
    min: { args: [1, Infinity], run: (...values) => Math.min(...values.map(num2)) },
    max: { args: [1, Infinity], run: (...values) => Math.max(...values.map(num2)) },
    abs: { args: [1, 1], run: (value) => Math.abs(num2(value)) },
    floor: { args: [1, 1], run: (value) => Math.floor(num2(value)) },
    ceil: { args: [1, 1], run: (value) => Math.ceil(num2(value)) },
    sqrt: { args: [1, 1], run: (value) => Math.sqrt(num2(value)) },
    pow: { args: [2, 2], run: (base, power) => num2(base) ** num2(power) },
    round: { args: [1, 2], run: (value, digits = 0) => roundTo(num2(value), digitsOf(digits)) },
    clamp: { args: [3, 3], run: (value, low, high) => Math.min(Math.max(num2(value), num2(low)), num2(high)) },
    fixed: { args: [1, 2], run: (value, digits = 0) => roundTo(num2(value), digitsOf(digits)).toFixed(digitsOf(digits)) },
    format: { args: [1, 2], run: (value, digits = 0) => grouped(num2(value), digitsOf(digits)) },
    percent: { args: [1, 2], run: (value, digits = 0) => `${grouped(num2(value) * 100, digitsOf(digits))}%` }
  };
  var FORMULA_FUNCTIONS = Object.keys(FUNCTIONS);
  var CONSTANTS = /* @__PURE__ */ new Map([["true", true], ["false", false]]);
  var MAX_NESTING = 64;
  var FormulaError = class extends Error {
  };
  var fail = (message) => {
    throw new FormulaError(message);
  };
  function num2(value) {
    if (typeof value === "number") return value;
    if (typeof value === "boolean") return value ? 1 : 0;
    const parsed = Number(value);
    if (typeof value === "string" && value.trim() !== "" && !Number.isNaN(parsed)) return parsed;
    return fail(`${JSON.stringify(value)} is not a number`);
  }
  var digitsOf = (digits) => {
    const value = num2(digits);
    if (!Number.isInteger(value) || value < 0 || value > 10) fail("digits must be a whole number from 0 to 10");
    return value;
  };
  var roundTo = (value, digits) => {
    const scale = 10 ** digits;
    return Math.round(value * scale) / scale;
  };
  function grouped(value, digits) {
    if (!Number.isFinite(value)) return String(value);
    const [whole, part] = Math.abs(roundTo(value, digits)).toFixed(digits).split(".");
    const sign = value < 0 && Number(whole + (part ?? "")) !== 0 ? "-" : "";
    return `${sign}${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${part ? `.${part}` : ""}`;
  }
  var IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/;
  var isName = (value) => typeof value === "string" && IDENT.test(value);
  var OPERATORS = ["==", "!=", "<=", ">=", "&&", "||", "+", "-", "*", "/", "%", "<", ">", "!", "?", ":", "(", ")", ","];
  function tokenize(source) {
    const tokens = [];
    let at = 0;
    while (at < source.length) {
      const char = source[at];
      if (/\s/.test(char)) {
        at += 1;
        continue;
      }
      const number = /^(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/.exec(source.slice(at));
      if (number) {
        tokens.push({ kind: "number", value: Number(number[0]), at });
        at += number[0].length;
        continue;
      }
      const name = /^[A-Za-z_][A-Za-z0-9_]*/.exec(source.slice(at));
      if (name) {
        tokens.push({ kind: "name", value: name[0], at });
        at += name[0].length;
        continue;
      }
      if (char === '"' || char === "'") {
        let end = at + 1;
        let text = "";
        while (end < source.length && source[end] !== char) {
          if (source[end] === "\\" && end + 1 < source.length) {
            text += source[end + 1];
            end += 2;
            continue;
          }
          text += source[end];
          end += 1;
        }
        if (end >= source.length) fail(`unclosed string at ${at + 1}`);
        tokens.push({ kind: "string", value: text, at });
        at = end + 1;
        continue;
      }
      const operator = OPERATORS.find((op) => source.startsWith(op, at));
      if (operator === void 0) fail(`unexpected ${JSON.stringify(char)} at ${at + 1}`);
      tokens.push({ kind: "op", value: operator, at });
      at += operator.length;
    }
    return tokens;
  }
  var BINARY = [["||"], ["&&"], ["==", "!="], ["<", "<=", ">", ">="], ["+", "-"], ["*", "/", "%"]];
  function parse(source) {
    const tokens = tokenize(source);
    let index = 0;
    let depth = 0;
    const peek = () => tokens[index];
    const isOp = (value) => peek()?.kind === "op" && peek().value === value;
    const expect = (value) => {
      if (!isOp(value)) fail(peek() ? `expected "${value}" at ${peek().at + 1}` : `expected "${value}" at the end`);
      index += 1;
    };
    const nest = (read) => {
      depth += 1;
      if (depth > MAX_NESTING) fail(`nested more than ${MAX_NESTING} levels`);
      const node = read();
      depth -= 1;
      return node;
    };
    const ternary = () => nest(() => {
      const test = binary2(0);
      if (!isOp("?")) return test;
      index += 1;
      const yes = ternary();
      expect(":");
      return { type: "if", test, yes, no: ternary() };
    });
    const binary2 = (level) => {
      if (level === BINARY.length) return unary();
      let left = binary2(level + 1);
      while (peek()?.kind === "op" && BINARY[level].includes(peek().value)) {
        const op = peek().value;
        index += 1;
        left = { type: "binary", op, left, right: binary2(level + 1) };
      }
      return left;
    };
    const unary = () => {
      if (isOp("-") || isOp("!") || isOp("+")) {
        const op = peek().value;
        index += 1;
        return nest(() => ({ type: "unary", op, value: unary() }));
      }
      return primary();
    };
    const primary = () => {
      const token = peek();
      if (token === void 0) fail("the formula ends too early");
      index += 1;
      if (token.kind === "number" || token.kind === "string") return { type: "value", value: token.value };
      if (token.kind === "op" && token.value === "(") {
        const inner = ternary();
        expect(")");
        return inner;
      }
      if (token.kind !== "name") fail(`unexpected "${token.value}" at ${token.at + 1}`);
      if (!isOp("(")) return CONSTANTS.has(token.value) ? { type: "value", value: CONSTANTS.get(token.value) } : { type: "name", name: token.value };
      const fn = Object.hasOwn(FUNCTIONS, token.value) ? FUNCTIONS[token.value] : void 0;
      if (fn === void 0) fail(`unknown function "${token.value}"; allowed: ${FORMULA_FUNCTIONS.join(", ")}`);
      index += 1;
      const args = [];
      if (!isOp(")")) {
        args.push(ternary());
        while (isOp(",")) {
          index += 1;
          args.push(ternary());
        }
      }
      expect(")");
      if (args.length < fn.args[0] || args.length > fn.args[1]) {
        fail(`${token.value}() takes ${fn.args[0] === fn.args[1] ? fn.args[0] : fn.args[1] === Infinity ? `at least ${fn.args[0]}` : `${fn.args[0]} or ${fn.args[1]}`} argument${fn.args[1] === 1 ? "" : "s"}; got ${args.length}`);
      }
      return { type: "call", name: token.value, args };
    };
    if (tokens.length === 0) fail("the formula is empty");
    const tree = ternary();
    if (index < tokens.length) fail(`unexpected "${peek().value}" at ${peek().at + 1}`);
    return tree;
  }
  function namesIn(node, found = /* @__PURE__ */ new Set()) {
    if (node.type === "name") found.add(node.name);
    else if (node.type === "unary") namesIn(node.value, found);
    else if (node.type === "binary") {
      namesIn(node.left, found);
      namesIn(node.right, found);
    } else if (node.type === "if") {
      namesIn(node.test, found);
      namesIn(node.yes, found);
      namesIn(node.no, found);
    } else if (node.type === "call") for (const arg of node.args) namesIn(arg, found);
    return found;
  }
  function compileFormula(source) {
    if (typeof source !== "string") return { error: "expected a formula string" };
    try {
      const tree = parse(source);
      return { tree, names: [...namesIn(tree)] };
    } catch (error) {
      if (error instanceof FormulaError) return { error: error.message };
      throw error;
    }
  }
  function run(node, lookup) {
    switch (node.type) {
      case "value":
        return node.value;
      case "name":
        return lookup(node.name);
      case "unary": {
        const value = run(node.value, lookup);
        if (node.op === "!") return !truthy(value);
        return node.op === "-" ? -num2(value) : num2(value);
      }
      case "if":
        return truthy(run(node.test, lookup)) ? run(node.yes, lookup) : run(node.no, lookup);
      case "call":
        return FUNCTIONS[node.name].run(...node.args.map((arg) => run(arg, lookup)));
      default:
        return binary(node, lookup);
    }
  }
  var truthy = (value) => typeof value === "string" ? value !== "" : Boolean(value);
  function binary(node, lookup) {
    if (node.op === "&&") return truthy(run(node.left, lookup)) ? run(node.right, lookup) : false;
    if (node.op === "||") {
      const left2 = run(node.left, lookup);
      return truthy(left2) ? left2 : run(node.right, lookup);
    }
    const left = run(node.left, lookup);
    const right = run(node.right, lookup);
    switch (node.op) {
      case "+":
        return typeof left === "string" || typeof right === "string" ? `${show(left)}${show(right)}` : num2(left) + num2(right);
      case "-":
        return num2(left) - num2(right);
      case "*":
        return num2(left) * num2(right);
      case "/":
        return num2(left) / num2(right);
      case "%":
        return num2(left) % num2(right);
      case "==":
        return left === right;
      case "!=":
        return left !== right;
      case "<":
        return num2(left) < num2(right);
      case "<=":
        return num2(left) <= num2(right);
      case ">":
        return num2(left) > num2(right);
      default:
        return num2(left) >= num2(right);
    }
  }
  function show(value) {
    if (typeof value === "number") return Number.isFinite(value) ? String(Number(value.toPrecision(12))) : String(value);
    return String(value);
  }
  function createScope(inputs, lets) {
    const done2 = /* @__PURE__ */ new Map();
    const busy = /* @__PURE__ */ new Set();
    const lookup = (name) => {
      if (inputs.has(name)) return inputs.get(name);
      if (done2.has(name)) return done2.get(name);
      const tree = lets.get(name);
      if (tree === void 0) fail(`unknown name "${name}"`);
      if (busy.has(name)) fail(`"${name}" refers to itself`);
      busy.add(name);
      try {
        const value = run(tree, lookup);
        done2.set(name, value);
        return value;
      } finally {
        busy.delete(name);
      }
    };
    return lookup;
  }
  function evaluate(tree, lookup) {
    try {
      return { value: run(tree, lookup) };
    } catch (error) {
      if (error instanceof FormulaError) return { error: error.message };
      if (error instanceof RangeError) return { error: "the formula is too deep to work out" };
      throw error;
    }
  }

  // upstream/views.mjs
  var LAYOUT = ["stack", "row"];
  var DISPLAY = ["text", "metric", "table", "chart", "progress", "callout", "sources", "html"];
  var INPUT_TYPES = ["slider", "choice", "toggle", "number"];
  var ANSWERS = ["options", "confirm", "form", "submit"];
  var COMPONENTS = [...LAYOUT, ...DISPLAY, ...INPUT_TYPES, ...ANSWERS];
  var TONES = ["good", "warn", "bad"];
  var TEXT_TONES = ["muted"];
  var CALLOUT_TONES = ["info", "good", "warn", "bad"];
  var CHART_KINDS = ["bar", "hbar", "line", "area", "donut"];
  var INTERACTIVE = new Set(ANSWERS);
  var INPUTS = new Set(INPUT_TYPES);
  var PROPS = {
    stack: ["children", "let"],
    row: ["children", "let"],
    text: ["text", "tone"],
    metric: ["label", "value", "tone", "caption"],
    table: ["columns", "rows"],
    chart: ["kind", "categories", "series", "unit", "caption"],
    progress: ["label", "percent", "value", "max", "valueLabel", "tone"],
    callout: ["text", "tone"],
    sources: ["items"],
    html: ["html", "summary", "height"],
    slider: ["id", "label", "min", "max", "step", "value", "unit"],
    choice: ["id", "label", "options", "value"],
    toggle: ["id", "label", "value"],
    number: ["id", "label", "min", "max", "step", "value", "unit"],
    options: ["id", "options", "multi"],
    confirm: ["id", "confirmLabel", "cancelLabel"],
    form: ["id", "fields", "submitLabel"],
    submit: ["id", "label"]
  };
  var MAX_DEPTH = 8;
  var MAX_NODES = 64;
  var MAX_CHILDREN = 16;
  var MAX_TEXT = 2e3;
  var MAX_CELL = 200;
  var MAX_COLUMNS = 8;
  var MAX_ROWS = 50;
  var MAX_OPTIONS = 8;
  var MAX_FIELDS = 6;
  var RESERVED = /* @__PURE__ */ new Set(["true", "false"]);
  var VIEW_BYTE_LIMIT = 8192;
  var isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  var quoted = (value) => JSON.stringify(value);
  var allowed = (list) => list.join(", ");
  var isNumber = (value) => typeof value === "number" && Number.isFinite(value);
  var isScalar = (value) => typeof value === "string" || typeof value === "boolean" || isNumber(value);
  var isFormula = (value) => isRecord(value) && Object.keys(value).length === 1 && Object.hasOwn(value, "=");
  function viewBytes(title, view) {
    return new TextEncoder().encode(`${JSON.stringify(view) ?? ""}${title ?? ""}`).length;
  }
  var NUMERIC = ["value", "percent", "min", "max", "step", "height"];
  var numeric = (value) => typeof value === "string" && value.trim() !== "" && !Number.isNaN(Number(value)) ? Number(value) : value;
  function normalizeView(value) {
    if (Array.isArray(value)) return value.map(normalizeView);
    if (!isRecord(value)) return value;
    const keys = Object.keys(value);
    if (keys.length === 1 && keys[0] === "item") {
      const inner = normalizeView(value.item);
      if (Array.isArray(inner)) return inner;
    }
    const out = {};
    for (const key of keys) Object.defineProperty(out, key, { value: normalizeView(value[key]), writable: true, enumerable: true, configurable: true });
    for (const field5 of NUMERIC) if (Object.hasOwn(out, field5)) out[field5] = numeric(out[field5]);
    if (Array.isArray(out.values)) out.values = out.values.map(numeric);
    return out;
  }
  function validateView(view) {
    const ctx = { ids: /* @__PURE__ */ new Set(), nodes: 0, interactive: false, inputs: /* @__PURE__ */ new Map(), lets: /* @__PURE__ */ new Map(), formulas: [] };
    const error = checkNode(view, "view", 1, ctx) ?? checkFormulas(ctx);
    return error === void 0 ? { ok: true, interactive: ctx.interactive } : { ok: false, error };
  }
  function checkShownView(title, sent) {
    let bytes;
    try {
      bytes = viewBytes(title, sent);
    } catch {
      return { error: "The view is not JSON data." };
    }
    if (bytes > VIEW_BYTE_LIMIT) return { error: `The view is ${bytes} bytes; the limit is ${VIEW_BYTE_LIMIT}.` };
    if (title !== void 0 && title !== null && typeof title !== "string") return { error: "title: expected a string" };
    const named = String(title ?? "").trim();
    const view = normalizeView(sent);
    const checked = validateView(view);
    if (!checked.ok) return { error: checked.error };
    return { title: named, view, interactive: checked.interactive };
  }
  function checkNode(node, path, depth, ctx) {
    if (!isRecord(node)) return `${path}: expected a component object`;
    if (depth > MAX_DEPTH) return `${path}: ${depth} levels exceeds the limit of ${MAX_DEPTH}`;
    ctx.nodes += 1;
    if (ctx.nodes > MAX_NODES) return `${path}: ${ctx.nodes} components exceeds the limit of ${MAX_NODES}`;
    const type = node.type;
    if (!COMPONENTS.includes(type)) return `${path}.type: unknown component ${quoted(type)}; allowed: ${allowed(COMPONENTS)}`;
    const props = PROPS[type];
    for (const key of Object.keys(node)) {
      if (key === "type" || props.includes(key)) continue;
      return `${path}.${key}: unknown property ${quoted(key)}; allowed: ${allowed(props)}`;
    }
    if (INTERACTIVE.has(type)) ctx.interactive = true;
    switch (type) {
      case "stack":
      case "row":
        return checkLayout(node, path, depth, ctx);
      case "text":
        return checkText(node, path, ctx);
      case "metric":
        return checkMetric(node, path, ctx);
      case "table":
        return checkTable(node, path, ctx);
      case "chart":
        return checkChart(node, path, ctx);
      case "progress":
        return checkProgress(node, path, ctx);
      case "callout":
        return checkCallout(node, path, ctx);
      case "sources":
        return checkSources(node, path);
      case "html":
        return checkHtml(node, path);
      case "slider":
      case "number":
        return checkNumberInput(node, path, ctx);
      case "choice":
        return checkChoice(node, path, ctx);
      case "toggle":
        return checkToggle(node, path, ctx);
      case "options":
        return checkOptions(node, path, ctx);
      case "confirm":
        return checkConfirm(node, path, ctx);
      case "form":
        return checkForm(node, path, ctx);
      default:
        return checkSubmit(node, path, ctx);
    }
  }
  function checkLayout(node, path, depth, ctx) {
    if (node.let !== void 0) {
      if (depth !== 1) return `${path}.let: only the outermost component can define names`;
      if (!isRecord(node.let)) return `${path}.let: expected an object of names to formulas`;
      for (const [name, source] of Object.entries(node.let)) {
        if (!isName(name) || RESERVED.has(name)) return `${path}.let.${name}: a name is letters, digits and _, and starts with a letter or _`;
        if (typeof source !== "string") return `${path}.let.${name}: expected a formula string`;
        ctx.lets.set(name, { source, path: `${path}.let.${name}` });
      }
    }
    if (!Array.isArray(node.children)) return `${path}.children: expected an array of 1 to ${MAX_CHILDREN} components`;
    if (node.children.length < 1 || node.children.length > MAX_CHILDREN) return `${path}.children: expected 1 to ${MAX_CHILDREN} children; got ${node.children.length}`;
    for (let index = 0; index < node.children.length; index += 1) {
      const error = checkNode(node.children[index], `${path}.children[${index}]`, depth + 1, ctx);
      if (error !== void 0) return error;
    }
    return void 0;
  }
  function checkValue(node, key, path, ctx, kind, { required = false, max = MAX_TEXT } = {}) {
    const value = node[key];
    const at = `${path}.${key}`;
    if (value === void 0) return required ? `${at}: ${expected(kind)}` : void 0;
    if (isFormula(value)) {
      ctx.formulas.push({ source: value["="], path: at, kind });
      return void 0;
    }
    if (kind === "number") return isNumber(value) ? void 0 : `${at}: ${expected(kind)}`;
    if (Array.isArray(kind)) return kind.includes(value) ? void 0 : `${at}: unknown tone ${quoted(value)}; allowed: ${allowed(kind)}`;
    if (kind === "string") {
      if (typeof value !== "string") return `${at}: ${expected(kind)}`;
      return value.length > max ? `${at}: ${value.length} characters exceeds the limit of ${max}` : void 0;
    }
    if (!isScalar(value)) return `${at}: ${expected(kind)}`;
    return void 0;
  }
  var expected = (kind) => kind === "number" ? "expected a number" : kind === "string" ? "expected a string" : Array.isArray(kind) ? `expected one of ${allowed(kind)}` : "expected a string or a number";
  function checkText(node, path, ctx) {
    return checkValue(node, "text", path, ctx, "string", { required: true }) ?? checkValue(node, "tone", path, ctx, TEXT_TONES);
  }
  function checkMetric(node, path, ctx) {
    if (typeof node.label !== "string") return `${path}.label: expected a string`;
    if (node.value === void 0) return `${path}.value: expected a string or a number`;
    if (typeof node.value === "number" && !Number.isFinite(node.value)) return `${path}.value: expected a finite number`;
    return checkValue(node, "value", path, ctx, "scalar") ?? checkValue(node, "tone", path, ctx, TONES) ?? checkValue(node, "caption", path, ctx, "string");
  }
  function checkTable(node, path, ctx) {
    if (!Array.isArray(node.columns)) return `${path}.columns: expected an array of at most ${MAX_COLUMNS} columns`;
    if (node.columns.length > MAX_COLUMNS) return `${path}.columns: ${node.columns.length} columns exceeds the limit of ${MAX_COLUMNS}`;
    for (let index = 0; index < node.columns.length; index += 1) {
      const column = node.columns[index];
      const at = `${path}.columns[${index}]`;
      if (!isRecord(column)) return `${at}: expected a column object`;
      for (const key of Object.keys(column)) {
        if (key !== "key" && key !== "label") return `${at}.${key}: unknown property ${quoted(key)}; allowed: key, label`;
      }
      if (typeof column.key !== "string" || column.key === "") return `${at}.key: expected a non-empty string`;
      if (typeof column.label !== "string") return `${at}.label: expected a string`;
    }
    if (!Array.isArray(node.rows)) return `${path}.rows: expected an array of at most ${MAX_ROWS} rows`;
    if (node.rows.length > MAX_ROWS) return `${path}.rows: ${node.rows.length} rows exceeds the limit of ${MAX_ROWS}`;
    for (let row3 = 0; row3 < node.rows.length; row3 += 1) {
      const cells = node.rows[row3];
      if (!Array.isArray(cells)) return `${path}.rows[${row3}]: expected an array of cells`;
      for (let column = 0; column < cells.length; column += 1) {
        const at = `${path}.rows[${row3}][${column}]`;
        if (isFormula(cells[column])) {
          ctx.formulas.push({ source: cells[column]["="], path: at, kind: "scalar" });
          continue;
        }
        const text = cellText(cells[column]);
        if (text.length > MAX_CELL) return `${at}: ${text.length} characters exceeds the limit of ${MAX_CELL}`;
      }
    }
    return void 0;
  }
  function checkChart(node, path, ctx) {
    if (node.kind !== void 0 && !CHART_KINDS.includes(node.kind)) return `${path}.kind: unknown chart ${quoted(node.kind)}; allowed: ${allowed(CHART_KINDS)}`;
    if (!Array.isArray(node.categories) || node.categories.length === 0) return `${path}.categories: expected a non-empty array of labels`;
    for (let index = 0; index < node.categories.length; index += 1) {
      const label5 = node.categories[index];
      if (typeof label5 !== "string" && !isNumber(label5)) return `${path}.categories[${index}]: expected a string`;
    }
    if (!Array.isArray(node.series) || node.series.length === 0) return `${path}.series: expected a non-empty array of { name?, values }`;
    if (node.kind === "donut" && node.series.length > 1) return `${path}.series: a donut takes one series; got ${node.series.length}`;
    for (let index = 0; index < node.series.length; index += 1) {
      const series = node.series[index];
      const at = `${path}.series[${index}]`;
      if (!isRecord(series)) return `${at}: expected a series object`;
      for (const key of Object.keys(series)) {
        if (key !== "name" && key !== "values") return `${at}.${key}: unknown property ${quoted(key)}; allowed: name, values`;
      }
      if (series.name !== void 0 && typeof series.name !== "string") return `${at}.name: expected a string`;
      if (!Array.isArray(series.values)) return `${at}.values: expected an array of numbers`;
      if (series.values.length !== node.categories.length) return `${at}.values: ${series.values.length} values for ${node.categories.length} categories`;
      for (let item = 0; item < series.values.length; item += 1) {
        const value = series.values[item];
        if (isFormula(value)) ctx.formulas.push({ source: value["="], path: `${at}.values[${item}]`, kind: "number" });
        else if (!isNumber(value)) return `${at}.values[${item}]: expected a number`;
      }
    }
    if (node.unit !== void 0 && typeof node.unit !== "string") return `${path}.unit: expected a string`;
    if (node.caption !== void 0 && typeof node.caption !== "string") return `${path}.caption: expected a string`;
    return void 0;
  }
  function checkProgress(node, path, ctx) {
    if (node.label !== void 0 && typeof node.label !== "string") return `${path}.label: expected a string`;
    if (node.percent === void 0 === (node.value === void 0)) return `${path}: give percent (0 to 100), or value with max`;
    if (node.percent !== void 0 && !isFormula(node.percent)) {
      if (typeof node.percent !== "number" || !Number.isFinite(node.percent) || node.percent < 0 || node.percent > 100) return `${path}.percent: expected a number from 0 to 100`;
    }
    if (node.value !== void 0 && node.max === void 0) return `${path}.max: expected a number with value`;
    if (node.value === void 0 && node.max !== void 0) return `${path}.value: expected a number with max`;
    return checkValue(node, "percent", path, ctx, "number") ?? checkValue(node, "value", path, ctx, "number") ?? checkValue(node, "max", path, ctx, "number") ?? checkValue(node, "valueLabel", path, ctx, "scalar") ?? checkValue(node, "tone", path, ctx, TONES);
  }
  function checkCallout(node, path, ctx) {
    return checkValue(node, "text", path, ctx, "string", { required: true }) ?? checkValue(node, "tone", path, ctx, CALLOUT_TONES);
  }
  function checkSources(node, path) {
    if (!Array.isArray(node.items) || node.items.length === 0) return `${path}.items: expected a non-empty array of { label, url }`;
    for (let index = 0; index < node.items.length; index += 1) {
      const item = node.items[index];
      const at = `${path}.items[${index}]`;
      if (!isRecord(item)) return `${at}: expected a { label, url } object`;
      for (const key of Object.keys(item)) {
        if (key !== "label" && key !== "url") return `${at}.${key}: unknown property ${quoted(key)}; allowed: label, url`;
      }
      if (typeof item.label !== "string" || item.label.trim() === "") return `${at}.label: expected a non-empty string`;
      if (typeof item.url !== "string" || !/^https?:\/\/[^\s]+$/i.test(item.url)) return `${at}.url: expected an http(s) address`;
    }
    return void 0;
  }
  function checkHtml(node, path) {
    if (typeof node.html !== "string" || node.html.trim() === "") return `${path}.html: expected a non-empty string`;
    if (typeof node.summary !== "string" || node.summary.trim() === "") return `${path}.summary: expected one line that says what the view shows`;
    if (node.height !== void 0 && (!isNumber(node.height) || node.height <= 0)) return `${path}.height: expected a positive number of pixels`;
    return void 0;
  }
  function checkInputId(node, path, ctx) {
    if (!isName(node.id) || RESERVED.has(node.id)) return `${path}.id: an input id is letters, digits and _, and starts with a letter or _, so formulas can use it`;
    if (ctx.ids.has(node.id)) return `${path}.id: duplicate id ${quoted(node.id)}`;
    ctx.ids.add(node.id);
    if (typeof node.label !== "string") return `${path}.label: expected a string`;
    return void 0;
  }
  function checkNumberInput(node, path, ctx) {
    const idError = checkInputId(node, path, ctx);
    if (idError !== void 0) return idError;
    for (const key of ["min", "max", "step"]) {
      if (node[key] !== void 0 && !isNumber(node[key])) return `${path}.${key}: expected a number`;
    }
    if (node.type === "slider" && (node.min === void 0 || node.max === void 0)) return `${path}: a slider needs min and max`;
    if (node.min !== void 0 && node.max !== void 0 && node.max <= node.min) return `${path}.max: expected more than min (${node.min})`;
    if (node.step !== void 0 && node.step <= 0) return `${path}.step: expected more than 0`;
    if (!isNumber(node.value)) return `${path}.value: expected a number`;
    if (node.min !== void 0 && node.value < node.min || node.max !== void 0 && node.value > node.max) return `${path}.value: expected a number from ${node.min ?? "-∞"} to ${node.max ?? "∞"}`;
    if (node.unit !== void 0 && typeof node.unit !== "string") return `${path}.unit: expected a string`;
    ctx.inputs.set(node.id, node.value);
    return void 0;
  }
  function checkChoice(node, path, ctx) {
    const idError = checkInputId(node, path, ctx);
    if (idError !== void 0) return idError;
    if (!Array.isArray(node.options) || node.options.length === 0) return `${path}.options: expected a non-empty array of { label, value }`;
    const labels2 = /* @__PURE__ */ new Set();
    const values = /* @__PURE__ */ new Set();
    for (let index = 0; index < node.options.length; index += 1) {
      const option = node.options[index];
      const at = `${path}.options[${index}]`;
      if (!isRecord(option)) return `${at}: expected a { label, value } object`;
      for (const key of Object.keys(option)) {
        if (key !== "label" && key !== "value") return `${at}.${key}: unknown property ${quoted(key)}; allowed: label, value`;
      }
      if (typeof option.label !== "string" || option.label.trim() === "") return `${at}.label: expected a non-empty string`;
      if (labels2.has(option.label)) return `${at}.label: duplicate label ${quoted(option.label)}`;
      labels2.add(option.label);
      const value = option.value ?? option.label;
      if (!isScalar(value)) return `${at}.value: expected a string, a number or true/false`;
      if (values.has(value)) return `${at}.value: duplicate value ${quoted(value)}`;
      values.add(value);
    }
    const chosen = node.value ?? choiceValue(node.options[0]);
    if (!values.has(chosen)) return `${path}.value: expected one of the options' values`;
    ctx.inputs.set(node.id, chosen);
    return void 0;
  }
  function checkToggle(node, path, ctx) {
    const idError = checkInputId(node, path, ctx);
    if (idError !== void 0) return idError;
    if (node.value !== void 0 && typeof node.value !== "boolean") return `${path}.value: expected true or false`;
    ctx.inputs.set(node.id, node.value === true);
    return void 0;
  }
  function checkOptions(node, path, ctx) {
    const idError = checkId(node, path, ctx);
    if (idError !== void 0) return idError;
    if (node.multi !== void 0 && typeof node.multi !== "boolean") return `${path}.multi: expected a boolean`;
    if (!Array.isArray(node.options)) return `${path}.options: expected an array of 1 to ${MAX_OPTIONS} options`;
    if (node.options.length < 1 || node.options.length > MAX_OPTIONS) return `${path}.options: expected 1 to ${MAX_OPTIONS} options; got ${node.options.length}`;
    const labels2 = /* @__PURE__ */ new Set();
    for (let index = 0; index < node.options.length; index += 1) {
      const option = node.options[index];
      const at = `${path}.options[${index}]`;
      if (!isRecord(option)) return `${at}: expected an option object`;
      for (const key of Object.keys(option)) {
        if (key !== "label" && key !== "description") return `${at}.${key}: unknown property ${quoted(key)}; allowed: label, description`;
      }
      if (typeof option.label !== "string" || option.label.trim() === "") return `${at}.label: expected a non-empty string`;
      if (labels2.has(option.label)) return `${at}.label: duplicate label ${quoted(option.label)}`;
      labels2.add(option.label);
      if (option.description !== void 0 && typeof option.description !== "string") return `${at}.description: expected a string`;
    }
    return void 0;
  }
  function checkConfirm(node, path, ctx) {
    const idError = checkId(node, path, ctx);
    if (idError !== void 0) return idError;
    if (node.confirmLabel !== void 0 && typeof node.confirmLabel !== "string") return `${path}.confirmLabel: expected a string`;
    if (node.cancelLabel !== void 0 && typeof node.cancelLabel !== "string") return `${path}.cancelLabel: expected a string`;
    return void 0;
  }
  function checkForm(node, path, ctx) {
    const idError = checkId(node, path, ctx);
    if (idError !== void 0) return idError;
    if (node.submitLabel !== void 0 && typeof node.submitLabel !== "string") return `${path}.submitLabel: expected a string`;
    if (!Array.isArray(node.fields)) return `${path}.fields: expected an array of at most ${MAX_FIELDS} fields`;
    if (node.fields.length > MAX_FIELDS) return `${path}.fields: ${node.fields.length} fields exceeds the limit of ${MAX_FIELDS}`;
    const seen = /* @__PURE__ */ new Set();
    for (let index = 0; index < node.fields.length; index += 1) {
      const field5 = node.fields[index];
      const at = `${path}.fields[${index}]`;
      if (!isRecord(field5)) return `${at}: expected a field object`;
      for (const key of Object.keys(field5)) {
        if (key !== "id" && key !== "label" && key !== "placeholder") return `${at}.${key}: unknown property ${quoted(key)}; allowed: id, label, placeholder`;
      }
      if (typeof field5.id !== "string" || field5.id === "") return `${at}.id: expected a non-empty string`;
      if (field5.id === "__proto__") return `${at}.id: "__proto__" cannot be an id`;
      if (seen.has(field5.id)) return `${at}.id: duplicate field id ${quoted(field5.id)}`;
      seen.add(field5.id);
      if (typeof field5.label !== "string") return `${at}.label: expected a string`;
      if (field5.placeholder !== void 0 && typeof field5.placeholder !== "string") return `${at}.placeholder: expected a string`;
    }
    return void 0;
  }
  function checkSubmit(node, path, ctx) {
    const idError = checkId(node, path, ctx);
    if (idError !== void 0) return idError;
    if (node.label !== void 0 && typeof node.label !== "string") return `${path}.label: expected a string`;
    return void 0;
  }
  function checkId(node, path, ctx) {
    if (typeof node.id !== "string" || node.id === "") return `${path}.id: expected a non-empty string`;
    if (node.id === "__proto__") return `${path}.id: "__proto__" cannot be an id`;
    if (ctx.ids.has(node.id)) return `${path}.id: duplicate id ${quoted(node.id)}`;
    ctx.ids.add(node.id);
    return void 0;
  }
  function checkFormulas(ctx) {
    const known = /* @__PURE__ */ new Set([...ctx.inputs.keys(), ...ctx.lets.keys()]);
    const lets = /* @__PURE__ */ new Map();
    for (const [name, entry] of ctx.lets) {
      if (ctx.inputs.has(name)) return `${entry.path}: ${quoted(name)} is already an input id`;
      const compiled2 = compileFormula(entry.source);
      if (compiled2.error !== void 0) return `${entry.path}: ${compiled2.error}`;
      const unknown = compiled2.names.find((item) => !known.has(item));
      if (unknown !== void 0) return `${entry.path}: unknown name ${quoted(unknown)}; known: ${allowed([...known]) || "(none)"}`;
      lets.set(name, compiled2.tree);
    }
    const lookup = createScope(ctx.inputs, lets);
    for (const [name, entry] of ctx.lets) {
      const result = evaluate(lets.get(name), lookup);
      if (result.error !== void 0) return `${entry.path}: ${result.error}`;
    }
    for (const formula of ctx.formulas) {
      const compiled2 = compileFormula(formula.source);
      if (compiled2.error !== void 0) return `${formula.path}: ${compiled2.error}`;
      const unknown = compiled2.names.find((item) => !known.has(item));
      if (unknown !== void 0) return `${formula.path}: unknown name ${quoted(unknown)}; known: ${allowed([...known]) || "(none)"}`;
      const result = evaluate(compiled2.tree, lookup);
      if (result.error !== void 0) return `${formula.path}: ${result.error}`;
      const problem = kindProblem(result.value, formula.kind);
      if (problem !== void 0) return `${formula.path}: the formula gives ${quoted(result.value)}; ${problem}`;
    }
    return void 0;
  }
  function kindProblem(value, kind) {
    if (kind === "number") return isNumber(value) ? void 0 : "expected a number";
    if (Array.isArray(kind)) return kind.includes(value) ? void 0 : `expected one of ${allowed(kind)}`;
    if (kind === "string") return isScalar(value) ? void 0 : "expected text";
    return isScalar(value) ? void 0 : "expected a string or a number";
  }
  function cellText(value) {
    if (typeof value === "string") return value;
    const text = JSON.stringify(value);
    return typeof text === "string" ? text : "";
  }
  var compiled = /* @__PURE__ */ new WeakMap();
  var treeOf = (formula) => {
    let entry = compiled.get(formula);
    if (entry === void 0) {
      entry = compileFormula(formula["="]);
      compiled.set(formula, entry);
    }
    return entry;
  };
  var choiceValue = (option) => option?.value ?? option?.label;
  function walk(node, visit) {
    if (!isRecord(node)) return;
    visit(node);
    if (LAYOUT.includes(node.type) && Array.isArray(node.children)) for (const child of node.children) walk(child, visit);
  }
  function viewInputs(view) {
    const found = [];
    walk(view, (node) => {
      if (INPUTS.has(node.type)) found.push(node);
    });
    return found;
  }
  function inputDefault(node) {
    if (node.type === "toggle") return node.value === true;
    if (node.type === "choice") return node.value ?? choiceValue(Array.isArray(node.options) ? node.options[0] : void 0);
    return node.value;
  }
  function viewScope(view, values = {}) {
    const inputs = /* @__PURE__ */ new Map();
    for (const node of viewInputs(view)) inputs.set(node.id, Object.hasOwn(values, node.id) ? values[node.id] : inputDefault(node));
    const lets = /* @__PURE__ */ new Map();
    for (const [name, source] of Object.entries(isRecord(view?.let) ? view.let : {})) {
      const entry = compileFormula(source);
      if (entry.tree !== void 0) lets.set(name, entry.tree);
    }
    return createScope(inputs, lets);
  }
  function resolve(value, lookup, fallback = void 0) {
    if (!isFormula(value)) return value;
    const entry = treeOf(value);
    if (entry.tree === void 0) return fallback;
    const result = evaluate(entry.tree, lookup);
    return result.error === void 0 ? result.value : fallback;
  }
  var asText = (value) => value === void 0 || value === null ? "" : show(value);

  // view-widgets.mjs
  var palette = ["#4d6bfe", "#ee9347", "#38a879", "#a376da", "#479ccc", "#dd799c", "#c3a12c", "#29a6ad"];
  var svgNode = (tag, attrs = {}) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
    return node;
  };
  var csv = (value) => '"' + (typeof value === "number" ? String(value) : String(value).replace(/^[\s\uFEFF]*[=+@-]/, "'$&")).replaceAll('"', '""') + '"';
  function chart(node, lookup) {
    const box2 = el("figure", "", "pi-chart"), series = node.series.map((s) => ({ ...s, values: s.values.map((v) => Number(resolve(v, lookup, 0)) || 0) }));
    box2.style.margin = "0";
    const categories = node.categories.map(String), kind = node.kind || "bar", width = 600, height = 280, pad = 50;
    const svg = svgNode("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": node.caption || "数据图表" });
    const title = svgNode("title");
    title.textContent = node.caption || "数据图表";
    svg.append(title);
    const titleFor = (shape, text2) => {
      const t = svgNode("title");
      t.textContent = text2;
      shape.append(t);
      return shape;
    };
    const values = series.flatMap((s) => s.values), low = Math.min(0, ...values), high = Math.max(0, ...values), range = high - low || 1;
    const y = (v) => height - pad - (v - low) / range * (height - pad * 2), x = (i) => pad + (i + 0.5) * (width - 2 * pad) / categories.length;
    const text = (label5, x2, y2, attrs = {}) => {
      const t = svgNode("text", { x: x2, y: y2, fill: "var(--bt-ink-2)", "font-size": 11, ...attrs });
      t.textContent = label5;
      return t;
    };
    const line = (x1, y1, x2, y2) => svgNode("line", { x1, y1, x2, y2, stroke: "var(--bt-line-2)" });
    if (kind === "donut") {
      const vals = series[0].values.map((v) => Math.max(0, v)), total = vals.reduce((a, b) => a + b, 0);
      let angle = -Math.PI / 2;
      if (total === 0) svg.append(text("暂无正值数据", 300, 140, { "text-anchor": "middle" }));
      vals.forEach((v, i) => {
        if (!v) return;
        const next = angle + v / total * Math.PI * 2, cx = 300, cy = 130, r = 96, inner = 58;
        let path;
        if (v === total) {
          path = svgNode("circle", { cx, cy, r: 77, fill: "none", stroke: palette[i % palette.length], "stroke-width": 38 });
        } else {
          const point = (a, r2) => `${cx + Math.cos(a) * r2} ${cy + Math.sin(a) * r2}`, large = next - angle > Math.PI ? 1 : 0;
          path = svgNode("path", { d: `M ${point(angle, r)} A ${r} ${r} 0 ${large} 1 ${point(next, r)} L ${point(next, inner)} A ${inner} ${inner} 0 ${large} 0 ${point(angle, inner)} Z`, fill: palette[i % palette.length] });
        }
        svg.append(titleFor(path, `${categories[i]}：${v} ${node.unit || ""}`));
        angle = next;
      });
    } else if (kind === "hbar") {
      const labelWidth = 120, plot = width - labelWidth - pad, row3 = (height - 30) / categories.length, baseline = labelWidth + (0 - low) / range * plot;
      categories.forEach((label5, i) => {
        svg.append(text(label5.slice(0, 12), labelWidth - 8, 15 + i * row3 + row3 / 2, { "text-anchor": "end" }));
        series.forEach((s, j) => {
          const end = labelWidth + (s.values[i] - low) / range * plot, h = Math.max(1, row3 * 0.65 / series.length), rect = svgNode("rect", { x: Math.min(end, baseline), y: 15 + i * row3 + j * h, width: Math.abs(end - baseline), height: h - 1, rx: 2, fill: palette[j % palette.length] });
          svg.append(titleFor(rect, `${label5} · ${s.name || "数值"}：${s.values[i]} ${node.unit || ""}`));
        });
      });
    } else {
      for (let i = 0; i <= 4; i++) {
        const v = low + range * i / 4, at = y(v);
        svg.append(line(pad, at, width - pad, at), text(asText(Number(v.toPrecision(4))), pad - 8, at + 4, { "text-anchor": "end" }));
      }
      categories.forEach((label5, i) => {
        if (categories.length <= 12 || i % Math.ceil(categories.length / 12) === 0) svg.append(text(label5.slice(0, 9), x(i), height - 24, { "text-anchor": "middle" }));
      });
      series.forEach((s, j) => {
        const color = palette[j % palette.length];
        if (kind === "bar") {
          const w = (width - pad * 2) / categories.length * 0.72 / series.length;
          s.values.forEach((v, i) => {
            const r = svgNode("rect", { x: x(i) - w * series.length / 2 + j * w, y: Math.min(y(0), y(v)), width: Math.max(1, w - 2), height: Math.abs(y(v) - y(0)), rx: 2, fill: color });
            svg.append(titleFor(r, `${categories[i]} · ${s.name || "数值"}：${v} ${node.unit || ""}`));
          });
        } else {
          const points = s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ");
          if (kind === "area") svg.append(svgNode("polygon", { points: `${x(0)},${y(0)} ${points} ${x(categories.length - 1)},${y(0)}`, fill: color, opacity: 0.16 }));
          svg.append(svgNode("polyline", { points, fill: "none", stroke: color, "stroke-width": 2.5, "stroke-linejoin": "round" }));
          s.values.forEach((v, i) => svg.append(titleFor(svgNode("circle", { cx: x(i), cy: y(v), r: 4, fill: color }), `${categories[i]} · ${s.name || "数值"}：${v} ${node.unit || ""}`)));
        }
      });
    }
    box2.append(svg);
    const legend = el("div", "", "pi-chart-legend");
    (kind === "donut" ? categories : series.map((s, i) => s.name || "数列 " + (i + 1))).forEach((label5, i) => {
      const item = el("span"), dot = el("i");
      dot.style.background = palette[i % palette.length];
      item.append(dot, document.createTextNode(label5));
      legend.append(item);
    });
    box2.append(legend);
    if (node.caption) box2.append(el("figcaption", node.caption));
    const details = el("details"), summary = el("summary", "查看数据表"), table = el("table", "", "pi-view-table"), header = el("tr");
    header.append(el("th", "项目"));
    series.forEach((s, i) => header.append(el("th", s.name || "数列 " + (i + 1))));
    table.append(header);
    categories.forEach((label5, i) => {
      const row3 = el("tr");
      row3.append(el("th", label5));
      series.forEach((s) => row3.append(el("td", asText(s.values[i]) + (node.unit || ""))));
      table.append(row3);
    });
    details.append(summary, table);
    box2.append(details);
    const actions = el("div", "", "bt-actions"), exportData = el("button", "导出 CSV", "bt-soft bt-soft-sm"), exportSvg = el("button", "保存图表", "bt-soft bt-soft-sm");
    exportData.type = exportSvg.type = "button";
    exportData.onclick = () => download("DriFox-Bot-chart.csv", "\uFEFF" + [["项目", ...series.map((s, i) => s.name || "数列 " + (i + 1))], ...categories.map((c, i) => [c, ...series.map((s) => s.values[i])])].map((r) => r.map(csv).join(",")).join("\r\n"), "text/csv;charset=utf-8");
    exportSvg.onclick = () => {
      const copy2 = svg.cloneNode(true);
      copy2.setAttribute("xmlns", "http://www.w3.org/2000/svg");
      for (const node2 of copy2.querySelectorAll("[fill],[stroke]")) for (const attr of ["fill", "stroke"]) if (node2.getAttribute(attr)?.startsWith("var(")) node2.setAttribute(attr, node2.getAttribute(attr).includes("ink") ? "#555555" : "#dddddd");
      download("DriFox-Bot-chart.svg", new XMLSerializer().serializeToString(copy2), "image/svg+xml");
    };
    actions.append(exportData, exportSvg);
    box2.append(actions);
    return box2;
  }
  function inputWidget(node, values, { disabled, onInput }) {
    const label5 = el("label", "", "pi-view-control"), caption = el("span", node.label), output = el("output");
    let input3;
    if (node.type === "choice") {
      input3 = el("select");
      node.options.forEach((option, i) => {
        const o = el("option", option.label);
        o.value = String(i);
        if (choiceValue(option) === values[node.id]) o.selected = true;
        input3.append(o);
      });
    } else {
      input3 = el("input");
      input3.type = node.type === "toggle" ? "checkbox" : node.type === "slider" ? "range" : "number";
      if (node.type === "toggle") input3.checked = values[node.id];
      else {
        input3.value = values[node.id];
        for (const key of ["min", "max", "step"]) if (node[key] !== void 0) input3[key] = String(node[key]);
      }
    }
    input3.name = node.id;
    input3.setAttribute("aria-label", node.label);
    input3.disabled = disabled;
    input3.dataset.viewAction = node.id;
    const paint = () => output.textContent = asText(values[node.id]) + (node.unit ? " " + node.unit : "");
    paint();
    const change = () => {
      const value = node.type === "choice" ? choiceValue(node.options[Number(input3.value)]) : node.type === "toggle" ? input3.checked : input3.valueAsNumber;
      if (typeof value === "number" && !Number.isFinite(value)) return;
      values[node.id] = value;
      paint();
      onInput();
    };
    input3.addEventListener(node.type === "choice" || node.type === "toggle" ? "change" : "input", change);
    label5.append(caption, input3, output);
    return label5;
  }
  var FRAME_POLICY = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none'";
  function htmlWidget(node, host) {
    const frame = el("iframe", "", "pi-view-frame");
    frame.title = node.summary;
    frame.setAttribute("sandbox", "");
    frame.referrerPolicy = "no-referrer";
    frame.style.height = Math.max(24, Math.min(node.height || 200, 1200)) + "px";
    const colors = getComputedStyle(host), ink = colors.getPropertyValue("--bt-ink").trim(), bg = colors.getPropertyValue("--bt-main").trim();
    const safe = (value) => value.replace(/[<>{};]/g, "");
    const doc = new DOMParser().parseFromString(node.html, "text/html");
    for (const n of doc.querySelectorAll("script,iframe,frame,object,embed,meta,base,link,form,foreignObject,animate,set")) n.remove();
    for (const n of doc.querySelectorAll("*")) for (const attr of [...n.attributes]) if (/^on/i.test(attr.name) || ["href", "xlink:href", "action", "formaction", "srcdoc", "target", "srcset", "ping"].includes(attr.name.toLowerCase()) || attr.name.toLowerCase() === "src" && !/^data:image\/(png|jpeg|gif|webp);base64,/i.test(attr.value)) n.removeAttribute(attr.name);
    frame.srcdoc = '<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' + FRAME_POLICY + '"><style>html,body{margin:0;padding:8px;box-sizing:border-box;background:' + safe(bg) + ";color:" + safe(ink) + ";font:14px/1.6 system-ui}*{box-sizing:border-box}img,svg,canvas{max-width:100%}</style></head><body>" + doc.body.innerHTML + "</body></html>";
    return frame;
  }

  // views.mjs
  function createViews({ app, getViews, answer, nameOf, onError }) {
    const drafts = /* @__PURE__ */ new Map(), sending = /* @__PURE__ */ new Set();
    let closed = false;
    const draftOf = (id) => {
      if (!drafts.has(id)) drafts.set(id, { selected: [], fields: {} });
      return drafts.get(id);
    };
    const paintBusy = () => {
      if (!closed) for (const card2 of app.querySelectorAll("[data-view-id]")) card2.updateBusy?.();
    };
    async function submit(record, action, values, dismissed = false) {
      if (sending.has(record.id)) return;
      sending.add(record.id);
      paintBusy();
      try {
        const inputs = drafts.get(record.id + ":inputs");
        if (inputs && viewInputs(record.view).length) values = { ...values, inputs: Object.fromEntries(viewInputs(record.view).map((input3) => [input3.id, inputs[input3.id]])) };
        await answer({ id: record.id, action, values, ...dismissed ? { dismissed: true } : {} });
        for (const key of drafts.keys()) if (key.startsWith(record.id + ":")) drafts.delete(key);
      } catch (error) {
        onError(error);
      } finally {
        sending.delete(record.id);
        paintBusy();
      }
    }
    function render(record) {
      const checked = checkShownView(record.title, record.view);
      if (checked.error) return el("div", "卡片无法显示：" + checked.error, "message-error");
      const settled = record.status !== "pending", form = el("section", "", "bt-q pi-view-card" + (settled ? " bt-q-settled" : ""));
      form.dataset.viewId = record.id;
      form.setAttribute("aria-label", record.title);
      const head = el("header", "", "pi-view-head");
      head.append(el("strong", nameOf(record.botId) + " · " + record.title));
      if (!settled) {
        const close = el("button", "", "bt-q-x");
        close.type = "button";
        close.setAttribute("aria-label", "跳过卡片");
        close.append(icon("CloseIcon"));
        close.onclick = () => submit(record, "", {}, true);
        head.append(close);
      }
      form.append(head);
      const values = draftOf(record.id + ":inputs");
      for (const input3 of viewInputs(record.view)) if (!Object.hasOwn(values, input3.id)) values[input3.id] = inputDefault(input3);
      if (settled && record.values?.inputs) Object.assign(values, record.values.inputs);
      const updates = [];
      const lookup = () => viewScope(record.view, values);
      const val = (value) => resolve(value, lookup(), "");
      const refresh = () => updates.forEach((update) => update());
      const bind = (box2, update) => {
        updates.push(update);
        update();
        return box2;
      };
      const setBusy = () => {
        form.setAttribute("aria-busy", String(sending.has(record.id)));
        for (const button4 of form.querySelectorAll("button")) button4.disabled = sending.has(record.id);
        for (const input3 of form.querySelectorAll("input,select")) input3.disabled = (input3.dataset.localInput === "true" ? settled && checked.interactive : settled) || sending.has(record.id);
      };
      form.updateBusy = setBusy;
      function node(value) {
        if (value.type === "stack" || value.type === "row") {
          const stack = el("div", "", value.type === "row" ? "pi-view-row" : "pi-view-stack");
          for (const child of value.children) stack.append(node(child));
          return stack;
        }
        if (value.type === "text" || value.type === "callout") {
          const text = el("p", "", value.type === "callout" ? "pi-view-callout" : "pi-view-text");
          return bind(text, () => {
            text.textContent = asText(val(value.text));
            text.dataset.tone = asText(val(value.tone));
          });
        }
        if (["slider", "number", "choice", "toggle"].includes(value.type)) {
          const control = inputWidget(value, values, { disabled: settled && checked.interactive || sending.has(record.id), onInput: refresh });
          control.querySelector("input,select").dataset.localInput = "true";
          return control;
        }
        if (value.type === "chart") {
          const box2 = el("div");
          return bind(box2, () => box2.replaceChildren(chart(value, lookup())));
        }
        if (value.type === "html") return htmlWidget(value, app);
        if (value.type === "sources") {
          const list = el("ul", "", "pi-view-sources");
          for (const item of value.items) {
            const a = el("a", item.label), li = el("li");
            a.href = item.url;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            li.append(a);
            list.append(li);
          }
          return list;
        }
        if (value.type === "submit") return submitButton(value.label || "提交", () => submit(record, value.id, { inputs: { ...Object.fromEntries(viewInputs(record.view).map((input3) => [input3.id, values[input3.id]])) } }));
        if (value.type === "metric") {
          const box2 = el("div", "", "pi-view-metric"), metric = el("strong");
          box2.append(el("span", value.label), metric);
          if (value.caption) box2.append(el("small", value.caption));
          return bind(box2, () => {
            metric.textContent = asText(val(value.value));
            box2.className = "pi-view-metric pi-view-" + asText(val(value.tone));
          });
        }
        if (value.type === "progress") {
          const box2 = el("div", "", "pi-view-progress"), track = el("div", "", "pi-view-track"), bar = el("span", "", "pi-view-bar"), label5 = el("small");
          if (value.label) box2.append(el("span", value.label));
          track.append(bar);
          box2.append(track, label5);
          return bind(box2, () => {
            const percent = value.percent !== void 0 ? Number(val(value.percent)) : Number(val(value.value)) / Number(val(value.max)) * 100;
            const n = Number.isFinite(percent) ? Math.max(0, Math.min(100, percent)) : 0;
            bar.style.width = n + "%";
            label5.textContent = value.valueLabel !== void 0 ? asText(val(value.valueLabel)) : asText(Number(n.toFixed(1))) + "%";
          });
        }
        if (value.type === "table") {
          const scroll = el("div", "", "pi-view-table-scroll");
          return bind(scroll, () => {
            const table = el("table", "", "pi-view-table"), head2 = el("tr");
            for (const column of value.columns) head2.append(el("th", column.label));
            const thead = el("thead");
            thead.append(head2);
            table.append(thead);
            const tbody = el("tbody");
            for (const cells of value.rows) {
              const tr = el("tr");
              for (const [index, column] of value.columns.entries()) tr.append(el("td", asText(val(cells[index] ?? ""))));
              tbody.append(tr);
            }
            table.append(tbody);
            scroll.replaceChildren(table);
          });
        }
        if (value.type === "options") return options(value);
        if (value.type === "confirm") return confirm(value);
        if (value.type === "form") return fields(value);
        return el("span");
      }
      function submitButton(label5, run2) {
        const button4 = el("button", label5, "bt-q-submit");
        button4.type = "button";
        button4.onclick = () => {
          run2();
          setBusy();
        };
        return button4;
      }
      function options(value) {
        const draft = draftOf(record.id + ":" + value.id);
        if (settled) draft.selected = record.action === value.id ? record.values?.selected || [] : [];
        const box2 = el("fieldset", "", "pi-view-options");
        box2.append(el("legend", value.multi ? "可多选" : "请选择一项"));
        for (const option of value.options) {
          const label5 = el("label", "", "pi-view-option"), input3 = el("input");
          input3.type = value.multi ? "checkbox" : "radio";
          input3.name = record.id + "-" + value.id;
          input3.dataset.viewAction = value.id;
          input3.value = option.label;
          input3.checked = draft.selected.includes(option.label);
          input3.disabled = settled || sending.has(record.id);
          input3.onchange = () => {
            draft.selected = value.multi ? input3.checked ? [...draft.selected, option.label] : draft.selected.filter((item) => item !== option.label) : [option.label];
          };
          const caption = el("span", "", "pi-view-option-label");
          caption.append(el("strong", option.label));
          if (option.description) caption.append(el("small", option.description));
          label5.append(input3, caption);
          box2.append(label5);
        }
        if (!settled) {
          const button4 = submitButton(value.multi ? "提交所选" : "提交", () => {
            if (!draft.selected.length) {
              onError(new Error("请先选择卡片选项。"));
              return;
            }
            submit(record, value.id, { selected: draft.selected });
          });
          box2.append(button4);
        }
        return box2;
      }
      function confirm(value) {
        const box2 = el("div", "", "pi-view-confirm");
        if (!settled) {
          box2.append(submitButton(value.confirmLabel || "确认", () => submit(record, value.id, { confirmed: true })), submitButton(value.cancelLabel || "取消", () => submit(record, value.id, { confirmed: false })));
        } else if (record.status === "answered" && record.action === value.id) box2.append(el("small", record.values?.confirmed ? "已确认" : "已取消"));
        else box2.hidden = true;
        return box2;
      }
      function fields(value) {
        const draft = draftOf(record.id + ":" + value.id), box2 = el("form", "", "pi-view-form");
        for (const field5 of value.fields) {
          const label5 = el("label", "", "pi-view-field");
          label5.append(el("span", field5.label));
          const input3 = el("input");
          input3.type = "text";
          input3.maxLength = 2e3;
          input3.name = field5.id;
          input3.dataset.viewAction = value.id;
          input3.placeholder = field5.placeholder || "";
          input3.value = settled ? record.action === value.id ? record.values?.fields?.[field5.id] || "" : "" : draft.fields[field5.id] || "";
          input3.disabled = settled || sending.has(record.id);
          input3.oninput = () => {
            draft.fields[field5.id] = input3.value;
          };
          label5.append(input3);
          box2.append(label5);
        }
        if (!settled) {
          const button4 = el("button", value.submitLabel || "提交", "bt-q-submit");
          button4.type = "submit";
          box2.append(button4);
        }
        box2.onsubmit = (event) => {
          event.preventDefault();
          submit(record, value.id, { fields: { ...draft.fields } });
        };
        return box2;
      }
      form.append(node(record.view));
      if (settled) {
        const label5 = { answered: "已回答", dismissed: "已跳过", superseded: "已被新消息替代", interrupted: "已中断", displayed: "展示完成" }[record.status];
        form.append(el("div", label5 || record.status, "pi-view-status"));
        if (record.deliveryPending) {
          form.append(el("div", record.deliveryError ? "回答已保存，等待重试派发：" + record.deliveryError : "回答已保存，正在派发…", "bt-q-detail"));
          const retry = submitButton("重试派发", () => submit(record, record.action, record.values));
          form.append(retry);
        }
      }
      setBusy();
      return form;
    }
    return { render, close() {
      closed = true;
      drafts.clear();
    }, get closed() {
      return closed;
    } };
  }

  // asides.mjs
  function renderAside(record, { act, onError }) {
    const card2 = el("section", "", "pi-view-card pi-btw-card");
    card2.dataset.btwId = record.id;
    card2.setAttribute("aria-label", "临时侧问");
    const head = el("header", "", "pi-view-head"), close = el("button", "", "bt-q-x");
    close.type = "button";
    close.setAttribute("aria-label", "关闭侧问");
    close.append(icon("CloseIcon"));
    const action = async (button4, kind) => {
      button4.disabled = true;
      try {
        await act({ id: record.id, action: kind });
      } catch (error) {
        onError(error);
      } finally {
        button4.disabled = false;
      }
    };
    close.setAttribute("title", record.status === "answering" ? "关闭并取消侧问" : "删除已结束的侧问");
    close.onclick = () => action(close, record.status === "answering" ? "dismiss" : "delete");
    head.append(el("strong", "临时侧问 · /btw · /side"), close);
    card2.append(head, el("p", record.question, "pi-view-text"));
    if (record.answer) {
      const text = el("div", "", "pi-btw-answer");
      text.append(markdown(record.answer));
      card2.append(text);
    }
    const status = el("p", { answering: "正在回答… 主任务继续运行", answered: "已回答 · 不写入主对话上下文", cancelled: "已取消", error: record.error || "回答失败" }[record.status], "pi-view-status");
    status.setAttribute("role", "status");
    card2.append(status);
    if (record.status === "answering") {
      const cancel = el("button", "取消回答", "bt-soft bt-soft-sm");
      cancel.type = "button";
      cancel.onclick = () => action(cancel, "cancel");
      card2.append(cancel);
    }
    return card2;
  }

  // avatar-motion.mjs
  function toolState(name) {
    return /^(message_bot|stop_bot|create_bot|update_bot|create_group|update_group|delete_group|post_to_group)$/.test(name) ? "sending" : /search|fetch|browse|read|grep|glob|list|recall/i.test(name) ? "searching" : "working";
  }
  function avatarState(state, id) {
    if (id === state.primaryId && state.primaryNeedsInput) return "alert";
    if ((state.questions || []).some((q) => q.botId === id && q.status === "pending")) return "alert";
    const jobs = (state.jobs || []).filter((j) => j.botId === id);
    if (jobs.some((j) => j.status === "waiting") || state.waiting?.includes(id) || jobs.at(-1)?.needsInput) return "alert";
    const job = jobs.find((j) => j.status === "running") || jobs.find((j) => j.status === "launching");
    if (job) {
      if (job.currentTool && ["running", "pending", "waiting"].includes(job.currentToolStatus)) return toolState(job.currentTool);
      return "thinking";
    }
    if (state.bots?.find((b) => b.id === id)?.planning) return "thinking";
    return state.botActivity?.[id]?.state === "waiting_teammates" ? "waiting" : "idle";
  }
  function attachAvatarMotion(app) {
    const stopBlinks = window.attachBotBlinks(app);
    let frame = 0, point = null;
    const previous = /* @__PURE__ */ new Map(), settled = /* @__PURE__ */ new Map();
    const reset = () => {
      point = null;
      for (const node of app.querySelectorAll("[data-gaze]")) {
        node.style.setProperty("--bt-gx", "0");
        node.style.setProperty("--bt-gy", "0");
      }
    };
    function draw() {
      frame = 0;
      if (!point) return;
      for (const node of app.querySelectorAll("[data-gaze]")) {
        const box2 = node.getBoundingClientRect();
        if (!box2.width || !box2.height) continue;
        const clamp2 = (n) => Math.max(-1, Math.min(1, n)).toFixed(2);
        node.style.setProperty("--bt-gx", clamp2((point.x - box2.left - box2.width / 2) / 160));
        node.style.setProperty("--bt-gy", clamp2((point.y - box2.top - box2.height / 2) / 160));
      }
    }
    const move = (event) => {
      if (app.hasAttribute("data-motion-paused")) return;
      point = { x: event.clientX, y: event.clientY };
      if (!frame) frame = requestAnimationFrame(draw);
    };
    window.addEventListener("pointermove", move, { passive: true });
    document.documentElement.addEventListener("pointerleave", reset);
    function paint(id, value) {
      for (const node of app.querySelectorAll(".bt-mark[data-bot-id]")) if (node.dataset.botId === id && !node.hasAttribute("data-voice-state") && node.dataset.state !== value) node.dataset.state = value;
    }
    function sync(state) {
      const ids = new Set((state.bots || []).map((b) => b.id));
      for (const [id, timer] of settled) if (!ids.has(id)) {
        clearTimeout(timer);
        settled.delete(id);
        previous.delete(id);
      }
      for (const id of ids) {
        const next = avatarState(state, id), prior = previous.get(id);
        previous.set(id, next);
        if (next !== "idle") {
          clearTimeout(settled.get(id));
          settled.delete(id);
        } else if (prior && prior !== "idle" && prior !== "alert") {
          clearTimeout(settled.get(id));
          settled.set(id, setTimeout(() => {
            settled.delete(id);
            paint(id, "idle");
          }, 1800));
        }
        paint(id, next === "idle" && settled.has(id) ? "done" : next);
      }
    }
    return { sync, dispose() {
      stopBlinks();
      cancelAnimationFrame(frame);
      for (const timer of settled.values()) clearTimeout(timer);
      settled.clear();
      previous.clear();
      window.removeEventListener("pointermove", move);
      document.documentElement.removeEventListener("pointerleave", reset);
    } };
  }

  // member-status.mjs
  var ACTIVE = ["queued", "launching", "running", "waiting", "waiting_teammates"];
  var rank = { waiting: 0, running: 1, launching: 2, queued: 3, waiting_teammates: 4 };
  var toolWords = { read: "读取文件", Read: "读取文件", write: "写入文件", Write: "写入文件", edit: "修改文件", Edit: "修改文件", bash: "运行命令", Bash: "运行命令", shell: "运行命令", web_search: "搜索资料", message_bot: "联系成员", read_group_chat: "查看群聊", read_own_chat: "查看私聊" };
  var phaseWords = { starting: "正在启动", preparing: "准备执行", compacting: "整理上下文", recovering: "恢复会话", retrying: "等待重试", "waiting-subagents": "等待子任务完成" };
  function activityLabel(job) {
    if (!job) return "空闲";
    if (job.status === "waiting") return "等待你的批准";
    if (job.status === "waiting_teammates") return "等待队友交回结果";
    if (job.status === "queued") return job.fromBotId ? "尚未读取" : "排队等待";
    if (job.status === "launching") return "正在启动";
    if (phaseWords[job.activityPhase]) return phaseWords[job.activityPhase];
    if (job.currentTool && ["running", "pending", "waiting"].includes(job.currentToolStatus)) return (toolWords[job.currentTool] || "使用 " + job.currentTool) + (job.toolCalls ? " · " + job.toolCalls + " 次工具调用" : "");
    const progress = String(job.progress || "").replace(/\s+/g, " ").trim();
    return progress ? progress.slice(-120) : "正在处理任务";
  }
  function memberWork(state, room) {
    return room.members.map((id) => {
      const active2 = state.jobs.filter((j) => j.botId === id && ACTIVE.includes(j.status));
      const here = active2.filter((j) => j.roomId === room.id).sort((a, b) => rank[a.status] - rank[b.status]);
      const job = here[0] || active2.sort((a, b) => rank[a.status] - rank[b.status])[0];
      return { id, bot: state.bots.find((b) => b.id === id), job, here: here.length > 0, queued: here.filter((j) => j.status === "queued").length, unread: here.filter((j) => j.status === "queued" && j.fromBotId).length };
    }).filter((entry) => entry.bot);
  }
  function createMemberDock({ composer, avatar: avatar2, openGroup }) {
    const dock = el("button", "", "pi-member-dock");
    dock.type = "button";
    dock.hidden = true;
    composer.prepend(dock);
    let key = "";
    return { render(state, selection) {
      const room = selection?.kind === "room" ? state.rooms.find((r) => r.id === selection.id) : null;
      const entries = room ? memberWork(state, room).filter((e) => e.here) : state.jobs.filter((j) => j.botId === selection?.id && j.roomId && ACTIVE.includes(j.status)).map((job) => ({ id: job.botId, bot: state.bots.find((b) => b.id === job.botId), job, room: state.rooms.find((r) => r.id === job.roomId) })).filter((e) => e.bot && e.room);
      const sorted = entries.sort((a, b) => rank[a.job.status] - rank[b.job.status]), next = JSON.stringify([selection, sorted.map((e) => [e.id, e.bot.name, e.bot.avatar, e.bot.color, e.room?.name, e.job.id, e.job.status, e.job.activityPhase, e.job.currentTool, e.job.currentToolStatus, e.job.toolCalls, e.job.progress])]);
      if (next === key) return;
      const previousWidth = dock.getBoundingClientRect().width;
      key = next;
      if (!sorted.length) {
        menuVisible(dock, false, { delay: 160 });
        return;
      }
      menuVisible(dock, true);
      dock.replaceChildren();
      const faces = el("span", "", "pi-member-faces");
      for (const entry of sorted.slice(0, 3)) faces.append(avatar2(entry.bot, 20, avatarState(state, entry.bot.id), false));
      const asks = sorted.filter((e) => e.job.status === "waiting"), workers = sorted.filter((e) => e.job.status !== "waiting"), copy2 = el("span", "", "pi-member-dock-copy");
      if (asks.length) copy2.append(el("span", (room ? "" : "在 " + asks[0].room.name + " · ") + asks.slice(0, 2).map((e) => e.bot.name).join("、") + (asks.length > 2 ? " 等 " + asks.length + " 位" : "") + " 等待你的批准", "pi-member-waiting"));
      const unread = sorted.reduce((count, entry) => count + (entry.unread || 0), 0);
      if (unread) copy2.append(el("span", "尚未读取 · " + unread + " 条待办", "pi-member-unread"));
      if (workers.length) {
        const first = workers[0];
        copy2.append(el("span", (room ? first.bot.name : "在 " + first.room.name) + " · " + activityLabel(first.job) + (workers.length > 1 ? " +" + (workers.length - 1) : "")));
      }
      dock.append(faces, copy2, icon("ChevronRightIcon"));
      morphWidth(dock, () => {
      }, previousWidth);
      dock.setAttribute("aria-label", room ? "查看群聊工作状态" : "查看正在执行的群聊");
      dock.onclick = () => openGroup(room?.id || sorted[0].room.id);
    }, dispose() {
      menuVisible(dock, false, { immediate: true });
      for (const animation of dock.getAnimations()) animation.cancel();
      dock.remove();
    } };
  }

  return Object.freeze({
    applyChatColors, createChatSearch, createContextMenu, revealScrollThumb, insertQuote, userQuote,
    createTextQuote, recentEmoji, rememberEmoji, createChatShortcuts, createActiveRead, mentionSpans,
    markdown, createAppearanceSaver, createPreferenceSaver, createSettingsPickers, followHostTheme,
    createTranscriptNavigation, createOutbox, createReactions, createNewChat, createBotPage,
    createDrawerMotion, createFrameLayout, createDetailsResize, createLearning, createDetailsPreview,
    createQuestions, createViews, renderAside, attachAvatarMotion, activityLabel, memberWork,
    createMemberDock
  });
})();
