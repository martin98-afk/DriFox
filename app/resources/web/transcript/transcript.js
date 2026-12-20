/* DriFox 单页消息列表页面脚本。
   全局只加载一份页面：每个会话一个独立 <section class="tsession"> 容器（各自 DOM 与
   滚动位置），Python 侧按 session_id 推送卡片。 */
(function () {
  "use strict";

  var root = document.getElementById("transcript");
  if (!root) return;

  var DEFAULT_SESSION = "default";
  var sessions = new Map();
  var activeSid = "";

  function emit(action, data) {
    var evt = { action: action };
    if (data) {
      for (var key in data) {
        if (Object.prototype.hasOwnProperty.call(data, key)) evt[key] = data[key];
      }
    }
    try {
      console.log("dfx_event:" + JSON.stringify(evt));
    } catch (err) {
      /* 忽略序列化失败 */
    }
  }

  function emitScroll(st) {
    if (!st) return;
    var el = st.el;
    if (st.id !== activeSid) return;
    var slots = [];
    // 只定位可见卡片。长历史滚动时避免逐张读取所有 DOM 的几何。
    var cards = el.children;
    var lo = 0, hi = cards.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (cards[mid].getBoundingClientRect().bottom < 0) lo = mid + 1;
      else hi = mid;
    }
    for (var i = lo; i < cards.length; i++) {
      var card = cards[i];
      var r = card.getBoundingClientRect();
      if (r.top > el.clientHeight) break;
      if (!card.classList.contains("tcard--native")) continue;
      var body = card.querySelector(".tcard__body");
      slots.push([card.getAttribute("data-card-id"), Math.round(r.x), Math.round(r.y),
        Math.round(r.width), body ? body.offsetHeight : 0]);
    }
    var maximum = Math.max(0, el.scrollHeight - el.clientHeight);
    try {
      console.log("dfx_scroll:" + JSON.stringify({
        session: st.id,
        slots: slots,
        top: Math.round(el.scrollTop),
        maximum: Math.round(maximum),
        page: Math.round(el.clientHeight)
      }));
    } catch (err) {
      /* 忽略 */
    }
  }

  function nearBottom(el) {
    return el.scrollHeight - el.scrollTop - el.clientHeight < 64;
  }

  function pinToBottom(st) {
    st.el.scrollTop = st.el.scrollHeight;
  }

  function scheduleScrollReport(st) {
    if (st.raf) return;
    var raf = window.requestAnimationFrame || function (fn) { return setTimeout(fn, 16); };
    st.raf = raf(function () {
      st.raf = 0;
      emitScroll(st);
    });
  }

  function ensureSession(sid) {
    sid = String(sid || DEFAULT_SESSION);
    var st = sessions.get(sid);
    if (st) return st;
    var el = document.createElement("section");
    el.className = "tsession";
    el.setAttribute("data-session-id", sid);
    el.setAttribute("role", "log");
    el.style.display = "none";
    root.appendChild(el);
    st = { id: sid, el: el, cards: new Map(), stick: true, raf: 0 };
    el.addEventListener("scroll", function () {
      st.stick = nearBottom(el);
      scheduleScrollReport(st);
    }, { passive: true });
    el.addEventListener("wheel", function (event) {
      if (event.deltaY < 0 && el.scrollTop > 0) st.stick = false;
    }, { passive: true });
    sessions.set(sid, st);
    return st;
  }

  function activeState() {
    return sessions.get(activeSid);
  }

  var chartLoads = {};
  var chartResizeObserver = typeof ResizeObserver === "function" ? new ResizeObserver(function (entries) {
    entries.forEach(function (entry) {
      var el = entry.target;
      if (el._chartInstance && entry.contentRect.width > 1 && entry.contentRect.height > 1) {
        try { el._chartInstance.resize(); } catch (err) { /* chart may be disposing */ }
      }
    });
  }) : null;

  function encodeB64(value) {
    return btoa(unescape(encodeURIComponent(value || "")));
  }

  function attachChartToolbar(el, type) {
    if (!el || el._dfxToolbarAttached) return;
    el._dfxToolbarAttached = true;
    var bar = document.createElement("div");
    bar.className = "chart-toolbar";
    var expand = document.createElement("button");
    expand.type = "button";
    expand.className = "chart-toolbar__button";
    expand.title = "放大查看";
    expand.setAttribute("data-tooltip", "放大查看");
    expand.setAttribute("aria-label", "放大查看");
    var icons = window.DFX_CHART_ICONS || {};
    if (icons.expand) expand.innerHTML = '<img alt="" src="' + icons.expand + '">';
    else expand.textContent = "⛶";
    var save = document.createElement("button");
    save.type = "button";
    save.className = "chart-toolbar__button";
    save.title = "导出 PNG（3x）";
    save.setAttribute("data-tooltip", "导出 PNG（3x）");
    save.setAttribute("aria-label", "导出 PNG（3x）");
    if (icons.save) save.innerHTML = '<img alt="" src="' + icons.save + '">';
    else save.textContent = "⇩";
    bar.appendChild(expand);
    bar.appendChild(save);
    el.appendChild(bar);
    expand.addEventListener("click", function (event) {
      event.stopPropagation();
      try {
        var payload = "";
        if (type === "echarts" && el._chartInstance) payload = JSON.stringify(el._chartInstance.getOption());
        else {
          var svg = el.querySelector("svg");
          if (!svg) return;
          payload = new XMLSerializer().serializeToString(svg);
        }
        emit("chart_expand", { card: cardIdOf(el), chartType: type, payload: encodeB64(payload) });
      } catch (err) { /* invalid chart snapshot */ }
    });
    save.addEventListener("click", function (event) {
      event.stopPropagation();
      try {
        if (type === "echarts" && el._chartInstance) {
          el._chartInstance.resize();
          var data = el._chartInstance.getDataURL({
            type: "png", pixelRatio: 3, backgroundColor: getComputedStyle(el).backgroundColor || "#FFFFFF"
          });
          var png = data.split(",", 2)[1] || "";
          if (png && png.length <= 8 * 1024 * 1024) {
            emit("save_chart_png", { card: cardIdOf(el), name: "chart", png: png });
          }
        } else {
          var svg = el.querySelector("svg");
          if (svg) emit("export_mermaid", { card: cardIdOf(el), svg: encodeB64(new XMLSerializer().serializeToString(svg)) });
        }
      } catch (err) { /* invalid chart export */ }
    });
  }

  function loadScript(url, done) {
    if (!url) { done(false); return; }
    var script = document.createElement("script");
    script.src = url;
    script.onload = function () { done(true); };
    script.onerror = function () { done(false); };
    document.head.appendChild(script);
  }

  function ensureMermaid(done) {
    if (window.mermaid) { done(true); return; }
    if (chartLoads.mermaid) { chartLoads.mermaid.push(done); return; }
    chartLoads.mermaid = [done];
    var cfg = window.DFX_CHART_URLS || {};
    function finish(ok) {
      var waiters = chartLoads.mermaid || [];
      delete chartLoads.mermaid;
      waiters.forEach(function (fn) { fn(ok); });
    }
    loadScript(cfg.mermaidMetrics, function (metricsOk) {
      if (!metricsOk) { finish(false); return; }
      loadScript(cfg.mermaid, function (ok) { finish(ok && !!window.mermaid); });
    });
  }

  function decodeB64(value) {
    try { return decodeURIComponent(escape(atob(value || ""))); }
    catch (err) { try { return atob(value || ""); } catch (_) { return ""; } }
  }

  var mermaidId = 0;

  function hydrateCharts(rootEl) {
    if (!rootEl || !rootEl.querySelectorAll) return;
    rootEl.querySelectorAll(".think-content.loading, .think-streaming-preview.loading").forEach(function (item) {
      item.classList.remove("loading");
    });
    var mermaids = Array.prototype.filter.call(rootEl.querySelectorAll(".mermaid-block[data-mermaid-src]"), function (el) {
      return !el.getAttribute("data-dfx-rendered");
    });
    mermaids.forEach(function (el) { el.setAttribute("data-dfx-rendered", "pending"); });
    if (mermaids.length) ensureMermaid(function (ok) {
      function failure(el) {
        el.classList.remove("mermaid-pending");
        el.innerHTML = '<div class="chart-failure"><span>流程图未显示：请检查 Mermaid 语法。</span>' +
          '<button type="button" class="code-btn" data-action="copy" aria-label="复制图表源码"><span class="ci ci-copy"></span></button></div>';
        el.querySelector("button").setAttribute("data-copy", el.getAttribute("data-mermaid-src"));
        el.removeAttribute("data-dfx-rendered");
      }
      if (!ok) { mermaids.forEach(failure); return; }
      window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "base",
        flowchart: {htmlLabels: false}, themeVariables: Object.assign({
          fontFamily: '"Microsoft YaHei","微软雅黑","PingFang SC","Noto Sans CJK SC",sans-serif'
        },window.DFX_MMD_THEME)
      });
      mermaids.forEach(function (el) {
        var source = decodeB64(el.getAttribute("data-mermaid-src"));
        if (!source || !el.isConnected) return;
        var token = String(++mermaidId);
        window.mermaid.render("dfx-mmd-" + token, source)
          .then(function (result) {
            if (!el.isConnected) return;
            el.innerHTML = result.svg || "";
            var svg = el.querySelector("svg");
            if (!svg) { failure(el); return; }
            el.classList.remove("mermaid-pending");
            el.setAttribute("data-dfx-rendered", "true");
            el.setAttribute("data-preview-id", token);
            attachChartToolbar(el, "mermaid");
            emit("outline_mermaid", {token: token, svg: new XMLSerializer().serializeToString(svg)});
          })
          .catch(function () { failure(el); });
      });
    });
    var charts = Array.prototype.filter.call(rootEl.querySelectorAll(".echarts-container[data-echarts-json]"), function (el) {
      return !el.getAttribute("data-dfx-rendered");
    });
    if (charts.length) {
      function draw() {
        charts.forEach(function (el) {
          try {
            var option = JSON.parse(decodeB64(el.getAttribute("data-echarts-json")));
            var instance = el._chartInstance || window.echarts.init(el);
            el._chartInstance = instance;
            instance.setOption(option, true);
            if (chartResizeObserver) chartResizeObserver.observe(el);
            attachChartToolbar(el, "echarts");
            requestAnimationFrame(function () {
              if (el.isConnected && el._chartInstance) {
                try { el._chartInstance.resize(); } catch (err) { /* chart may be disposing */ }
              }
            });
            el.setAttribute("data-dfx-rendered", "true");
          } catch (err) { /* 保留空容器，等待后续内容更新 */ }
        });
      }
      if (window.echarts) draw();
      else ensureLibrary("echarts", (window.DFX_CHART_URLS || {}).echarts, function (ok) {
        if (ok && window.echarts) draw();
      });
    }
  }

  function ensureLibrary(name, url, done) {
    if (window[name]) { done(true); return; }
    if (chartLoads[name]) { chartLoads[name].push(done); return; }
    chartLoads[name] = [done];
    loadScript(url, function (ok) {
      var waiters = chartLoads[name] || [];
      delete chartLoads[name];
      var loaded = ok && !!window[name];
      waiters.forEach(function (fn) { fn(loaded); });
    });
  }

  function cardIdOf(node) {
    if (!node || !node.closest) return "";
    var el = node.closest("[data-card-id]");
    return el ? el.getAttribute("data-card-id") || "" : "";
  }

  function buildCard(payload) {
    var tpl = document.createElement("template");
    tpl.innerHTML = String((payload && payload.html) || "").trim();
    var el = tpl.content.firstElementChild;
    if (!el) {
      el = document.createElement("article");
      el.className = "tcard";
    }
    if (payload && payload.id) el.setAttribute("data-card-id", String(payload.id));
    if (payload && payload.role && !el.getAttribute("data-role")) {
      el.setAttribute("data-role", String(payload.role));
    }
    if (payload.margins) {
      el.style.paddingTop = payload.margins[0] + "px";
      el.style.paddingBottom = payload.margins[1] + "px";
    }
    return el;
  }

  function reorderToIndex(st, el, index) {
    if (typeof index !== "number" || index < 0 || isNaN(index)) return;
    if (st.el.children[index] === el) return;
    var children = Array.prototype.filter.call(st.el.children, function (c) { return c !== el; });
    if (index >= children.length) st.el.appendChild(el);
    else st.el.insertBefore(el, children[index]);
  }

  function captureCollapse(root) {
    var out = { blocks: Object.create(null), toolSections: [], groups: Object.create(null), streaming: root.classList.contains("is-streaming") };
    if (!root || !root.querySelectorAll) return out;
    root.querySelectorAll(".cm-collapsible").forEach(function (cb) {
      var key = cb.getAttribute("data-tool-call-id") || cb.getAttribute("data-flip-key") || cb.getAttribute("data-block-key") || "";
      if (!key) return;
      out.blocks[key] = cb.getAttribute("data-expanded") === "true";
    });
    root.querySelectorAll(".tcard__tool-section").forEach(function (ts) {
      var tools = ts.querySelector(".tcard__tools");
      var bottomGap = tools ? tools.scrollHeight - tools.clientHeight - tools.scrollTop : 0;
      out.toolSections.push({
        collapsed: ts.getAttribute("data-collapsed") === "true",
        top: tools ? tools.scrollTop : 0,
        followTail: tools && (typeof tools._dfxFollowTail === "boolean" ? tools._dfxFollowTail : bottomGap <= 24)
      });
    });
    root.querySelectorAll(".dfx-group-button[data-group-start]").forEach(function (button) {
      var panel = button.nextElementSibling;
      if (!panel || !panel.classList.contains("dfx-group-body")) return;
      var key = button.getAttribute("data-group-start");
      var bottomGap = panel.scrollHeight - panel.clientHeight - panel.scrollTop;
      out.groups[key] = {
        manual: button.hasAttribute("data-manual"),
        opened: button.getAttribute("aria-expanded") === "true",
        top: panel.scrollTop,
        followTail: typeof panel._dfxFollowTail === "boolean" ? panel._dfxFollowTail : bottomGap <= 24
      };
    });
    return out;
  }

  function restoreCollapse(root, state) {
    if (!root || !state) return;
    root.querySelectorAll(".cm-collapsible").forEach(function (cb) {
      var key = cb.getAttribute("data-tool-call-id") || cb.getAttribute("data-flip-key") || cb.getAttribute("data-block-key") || "";
      if (!key || !(key in state.blocks)) return;
      var exp = !!state.blocks[key];
      if ((cb.getAttribute("data-expanded") === "true") === exp) return;
      cb.setAttribute("data-expanded", exp ? "true" : "false");
      var summary = cb.querySelector(".cm-collapsible__summary");
      if (summary) summary.setAttribute("aria-expanded", exp ? "true" : "false");
      var body = cb.querySelector(".cm-collapsible__body");
      if (body) {
        body.style.transition = "none";
        body.style.height = exp ? "auto" : "0px";
        body.style.opacity = exp ? "1" : "0";
        body.style.overflow = exp ? "" : "hidden";
      }
    });
    root.querySelectorAll(".tcard__tool-section").forEach(function (ts, i) {
      if (i >= state.toolSections.length) return;
      var saved = state.toolSections[i];
      // 兼容此页面旧版状态对象，只记录折叠状态的情况。
      if (typeof saved !== "object" || saved === null) saved = { collapsed: !!saved };
      var collapsed = !!saved.collapsed;
      ts.setAttribute("data-collapsed", collapsed ? "true" : "false");
      var sep = ts.querySelector(".tcard__tool-separator");
      if (sep) sep.setAttribute("aria-expanded", collapsed ? "false" : "true");
      var tools = ts.querySelector(".tcard__tools");
      if (tools && !collapsed && typeof saved.top === "number") {
        tools._dfxFollowTail = !!saved.followTail;
        tools.scrollTop = saved.followTail ? tools.scrollHeight : saved.top;
      }
    });
    root.querySelectorAll(".dfx-group-button[data-group-start]").forEach(function (button) {
      var key = button.getAttribute("data-group-start");
      var saved = state.groups && state.groups[key];
      if (!saved) return;
      var panel = button.nextElementSibling;
      if (!panel || !panel.classList.contains("dfx-group-body")) return;
      if (saved.manual && state.streaming === root.classList.contains("is-streaming")) {
        button.setAttribute("data-manual", "");
        button.setAttribute("aria-expanded", saved.opened ? "true" : "false");
        panel.toggleAttribute("data-group-hidden", !saved.opened);
      }
      if (panel.hasAttribute("data-live") && saved.opened && panel.clientHeight) {
        panel._dfxFollowTail = saved.followTail;
        panel.scrollTop = saved.followTail ? panel.scrollHeight : saved.top;
      }
    });
  }

  function prepareLiveGroups(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll(".dfx-group-body[data-live], .tcard__tools").forEach(function (panel) {
      if (panel._dfxScrollBound) return;
      panel._dfxScrollBound = true;
      var hadFollowState = typeof panel._dfxFollowTail === "boolean";
      if (!hadFollowState) panel._dfxFollowTail = true;
      panel.addEventListener("scroll", function () {
        var gap = panel.scrollHeight - panel.clientHeight - panel.scrollTop;
        panel._dfxFollowTail = gap <= 24;
      }, { passive: true });
      panel.addEventListener("wheel", function (event) {
        if (event.deltaY < 0 && panel.scrollTop > 0) panel._dfxFollowTail = false;
        else if (event.deltaY > 0 && panel.scrollHeight - panel.clientHeight - panel.scrollTop <= 24) {
          panel._dfxFollowTail = true;
        }
      }, { passive: true });
      if (!hadFollowState && panel._dfxFollowTail) panel.scrollTop = panel.scrollHeight;
    });
  }

  // 每个活动块自己的揭示队列，节拍与 dev _v2LiveStep 一致。
  function reveal(live, target) {
    if (target === live._target) return;
    live._target = target;
    if (!target.startsWith(live.textContent) || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      live.textContent = target;
      return;
    }
    live._rate = Math.max(0.10, (target.length - live.textContent.length) / 300);
    if (live._frame) return;
    var last = performance.now(), credit = 0;
    function step(now) {
      live._frame = 0;
      if (!live.isConnected) return;
      var shown = live.textContent.length;
      var remaining = live._target.length - shown;
      if (remaining <= 0) return;
      credit += Math.min(64, Math.max(0, now - last)) * live._rate;
      last = now;
      var n = Math.min(remaining, Math.floor(credit));
      if (n > 0) {
        var code = live._target.charCodeAt(shown + n);
        if (code >= 0xdc00 && code <= 0xdfff) n++;
        var part = live._target.slice(shown, shown + n);
        if (live.lastChild) live.lastChild.appendData(part);
        else live.appendChild(document.createTextNode(part));
        if (live.classList.contains("think-compact")) live.scrollTop = live.scrollHeight;
        credit = Math.max(0, credit - n);
      }
      if (n < remaining) live._frame = requestAnimationFrame(step);
    }
    live._frame = requestAnimationFrame(step);
  }

  // 流式只换变化的块。保留滚动容器和按下中的按钮，否则释放鼠标时目标已不存在。
  function patchChildren(parent, fresh) {
    var next = parent.firstElementChild;
    Array.from(fresh.children).forEach(function (child) {
      if (!next) {
        parent.appendChild(child);
        return;
      }
      var old = next;
      next = old.nextElementSibling;
      var sameClass = old.tagName === child.tagName && old.className === child.className;
      if (sameClass && child.matches(".tcard__body,.dfx-group-body,.dfx-group-items,.tcard__tools,.tcard__tool-section")) {
        ["data-group-hidden", "data-live"].forEach(function (attr) {
          old.toggleAttribute(attr, child.hasAttribute(attr));
        });
        patchChildren(old, child);
      } else if (sameClass && child.classList.contains("dfx-group-button") &&
                 old.dataset.groupStart === child.dataset.groupStart &&
                 old.hasAttribute("data-group-complete") === child.hasAttribute("data-group-complete")) {
        if (old.innerHTML !== child.innerHTML) old.innerHTML = child.innerHTML;
        if (!old.hasAttribute("data-manual")) old.setAttribute("aria-expanded",child.getAttribute("aria-expanded"));
        old.style.cssText = child.style.cssText;
        old.toggleAttribute("data-group-icon-mono", child.hasAttribute("data-group-icon-mono"));
      } else if (sameClass && child.hasAttribute("data-render-key") &&
                 old.getAttribute("data-render-key") === child.getAttribute("data-render-key")) {
        var live = old.querySelector(".v2-live-text");
        if (live && child.querySelector(".v2-live-text")) {
          reveal(live, child.textContent);
        }
        return;
      } else if (!old.isEqualNode(child)) {
        parent.replaceChild(child, old);
      }
    });
    while (next) {
      var remove = next;
      next = next.nextElementSibling;
      remove.remove();
    }
  }

  function upsertOne(st, payload) {
    if (!payload || !payload.id) return;
    var id = String(payload.id);
    var keepStick = st.stick;
    var el = buildCard(payload);
    var existing = st.cards.get(id);
    var collapse = existing ? captureCollapse(existing) : null;
    if (existing && existing.parentNode === st.el) {
      if (el.classList.contains("tcard--native") && existing.className === el.className) {
        patchChildren(existing, el);
        el = existing;
      } else {
        existing.replaceWith(el);
      }
      if (collapse) restoreCollapse(el, collapse);
      st.cards.set(id, el);
      reorderToIndex(st, el, payload.index);
    } else {
      st.cards.set(id, el);
      st.el.appendChild(el);
      reorderToIndex(st, el, payload.index);
    }
    if (existing && el !== existing) layoutObserver.unobserve(existing.querySelector(".tcard__body") || existing);
    if (el !== existing) layoutObserver.observe(el.querySelector(".tcard__body") || el);
    el.querySelectorAll(".v2-live-text").forEach(function (live) {
      if (live._target !== undefined) return;
      var target = live.textContent;
      live.textContent = "";
      reveal(live, target);
    });
    prepareLiveGroups(el);
    st.stick = keepStick;
    hydrateCharts(el);
    if (st.id === activeSid && keepStick) pinToBottom(st);
    scheduleScrollReport(st);
  }

  var layoutObserver = new ResizeObserver(function (entries) {
    var st = activeState();
    if (!st) return;
    // 与原版 offsetHeight + 2 的 Qt 整数高度一致，避免整列产生亚像素偏移。
    var changes = [];
    entries.forEach(function (entry) {
      var body = entry.target;
      var card = body.parentElement;
      if (card && card.parentElement === st.el && card.classList.contains("tcard--native")) {
        var height = body.offsetHeight + "px";
        if (card.style.height !== height) changes.push([card, height]);
      }
    });
    changes.forEach(function (item) { item[0].style.height = item[1]; });
    if (st.stick && changes.length) pinToBottom(st);
    scheduleScrollReport(st);
  });
  layoutObserver.observe(root);

  var DFX = {
    showMermaid: function (token, data) {
      var el = document.querySelector('.mermaid-block[data-preview-id="' + token + '"]');
      var svg = el && el.querySelector("svg");
      if (!svg) return;
      var image = document.createElement("img");
      image.className = "mermaid-preview";
      image.alt = Array.from(svg.querySelectorAll("text"), function (t) { return t.textContent; }).join("，");
      image.style.width = "100%";
      image.style.maxWidth = svg.style.maxWidth || "100%";
      image.onload = function () {
        if (!el.isConnected || el.querySelector("svg") !== svg) return;
        el.insertBefore(image, svg);
        el.classList.add("mermaid-outlined");
      };
      image.src = "data:image/svg+xml;base64," + data;
    },
    nativeMargins: function (sid, id, before, after) {
      var st = sessions.get(sid);
      var card = st && st.cards.get(id);
      if (!card) return;
      card.style.paddingTop = before + "px";
      card.style.paddingBottom = after + "px";
      if (st.stick && sid === activeSid) pinToBottom(st);
      scheduleScrollReport(st);
    },
    switchSession: function (sid) {
      sid = String(sid || DEFAULT_SESSION);
      var st = ensureSession(sid);
      var prev = sessions.get(activeSid);
      if (prev && prev !== st) {
        prev.el.classList.remove("is-active");
        prev.el.style.display = "none";
      }
      activeSid = sid;
      st.el.classList.add("is-active");
      st.el.style.display = "flex";
      if (st.stick) pinToBottom(st);
      scheduleScrollReport(st);
    },
    setCards: function (sid, list) {
      sid = String(sid || DEFAULT_SESSION);
      var st = ensureSession(sid);
      st.cards.forEach(function (card) { layoutObserver.unobserve(card.querySelector(".tcard__body") || card); });
      st.el.innerHTML = "";
      st.cards.clear();
      var frag = document.createDocumentFragment();
      (list || []).forEach(function (payload) {
        if (!payload || !payload.id) return;
        var el = buildCard(payload);
        st.cards.set(String(payload.id), el);
        frag.appendChild(el);
      });
      st.el.appendChild(frag);
      st.cards.forEach(function (card) { layoutObserver.observe(card.querySelector(".tcard__body") || card); prepareLiveGroups(card); });
      hydrateCharts(st.el);
      st.stick = true;
      if (st.id === activeSid) pinToBottom(st);
      scheduleScrollReport(st);
    },
    upsertCard: function (sid, payload) {
      sid = String(sid || DEFAULT_SESSION);
      upsertOne(ensureSession(sid), payload);
    },
    upsertCards: function (sid, list) {
      sid = String(sid || DEFAULT_SESSION);
      var st = ensureSession(sid);
      (list || []).forEach(function (payload) { upsertOne(st, payload); });
    },
    removeCard: function (sid, id) {
      sid = String(sid || DEFAULT_SESSION);
      var st = ensureSession(sid);
      var key = String(id);
      var el = st.cards.get(key);
      if (el) layoutObserver.unobserve(el.querySelector(".tcard__body") || el);
      if (el && el.parentNode) el.parentNode.removeChild(el);
      st.cards.delete(key);
      scheduleScrollReport(st);
    },
    clear: function (sid) {
      sid = String(sid || DEFAULT_SESSION);
      var st = ensureSession(sid);
      st.cards.forEach(function (card) { layoutObserver.unobserve(card.querySelector(".tcard__body") || card); });
      st.el.innerHTML = "";
      st.cards.clear();
      st.stick = true;
      scheduleScrollReport(st);
    },
    scrollToBottom: function (sid, smooth) {
      sid = String(sid || activeSid || DEFAULT_SESSION);
      var st = ensureSession(sid);
      st.stick = true;
      if (smooth && st.el.scrollTo) {
        st.el.scrollTo({ top: st.el.scrollHeight, behavior: "smooth" });
      } else {
        pinToBottom(st);
      }
      scheduleScrollReport(st);
    },
    setTheme: function (vars) {
      var style = document.documentElement.style;
      for (var key in (vars || {})) {
        if (!Object.prototype.hasOwnProperty.call(vars, key)) continue;
        var name = key.indexOf("--") === 0 ? key : "--" + key;
        style.setProperty(name, String(vars[key]));
      }
    },
    setBaseCss: function (css) {
      var el = document.getElementById("dfx-base-css");
      if (el) el.textContent = String(css || "");
    },
    setHighlightCss: function (css) {
      var el = document.getElementById("hl-css");
      if (el) el.textContent = String(css || "");
    },
    setFont: function (font) {
      var style = document.documentElement.style;
      if (font && font.family) style.setProperty("--dfx-font-family", font.family);
      if (font && font.mono) style.setProperty("--dfx-font-mono", font.mono);
      if (font && font.size) style.setProperty("--dfx-font-size", Number(font.size) + "px");
    },
    setCompact: function (compact) {
      document.documentElement.classList.toggle("compact-reading", !!compact);
      document.body.classList.toggle("dfx-grouped", !!compact);
    },
    fillToolBody: function (cardId, toolCallId, html) {
      var card = document.querySelector('[data-card-id="' + String(cardId).replace(/"/g, '\\"') + '"]');
      if (!card) return;
      var blocks = card.querySelectorAll(".tool-block[data-tool-call-id]");
      for (var i = 0; i < blocks.length; i++) {
        var block = blocks[i];
        if (block.getAttribute("data-tool-call-id") !== String(toolCallId)) continue;
        var body = block.querySelector(".cm-collapsible__body, .tool-block__body");
        if (!body) return;
        body.innerHTML = String(html || "");
        block.removeAttribute("data-lazy-body");
        block.removeAttribute("data-lazy-loading");
        block.setAttribute("data-expanded", "true");
        var summary = block.querySelector(".cm-collapsible__summary");
        if (summary) summary.setAttribute("aria-expanded", "true");
        body.style.transition = "none";
        body.style.height = "auto";
        body.style.opacity = "1";
        body.style.overflow = "";
        hydrateCharts(body);
        return;
      }
    }
  };
  window.DFX = DFX;

  /* 初始会话容器立即建立，保证页面就绪后首次 setCards 有落点 */
  DFX.switchSession(DEFAULT_SESSION);
  activeSid = DEFAULT_SESSION;

  function fold(node, from, to, done) {
    if (node._foldFrame) cancelAnimationFrame(node._foldFrame);
    if (Math.abs(to - from) < 1 || Math.max(to, from) > 4000 ||
        node.closest(".is-streaming") || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      node.removeAttribute("data-fold-motion");
      done();
      return;
    }
    var start = performance.now();
    function frame(now) {
      if (!node.isConnected) return;
      var t = Math.max(0, (now - start) / 120);
      if (t >= 1) {
        node.removeAttribute("data-fold-motion");
        node.style.removeProperty("--dfx-fold-height");
        done();
        return;
      }
      node.setAttribute("data-fold-motion", "");
      node.style.setProperty("--dfx-fold-height", (to + (from - to) * (1 - t) * (1 - t)) + "px");
      node._foldFrame = requestAnimationFrame(frame);
    }
    frame(start);
  }

  document.addEventListener("click", function (e) {
    var t = e.target;
    if (!t || !t.closest) return;

    var toolSep = t.closest(".tcard__tool-separator");
    if (toolSep) {
      var section = toolSep.closest(".tcard__tool-section");
      if (section) {
        var collapsed = section.getAttribute("data-collapsed") === "true";
        section.setAttribute("data-collapsed", collapsed ? "false" : "true");
        toolSep.setAttribute("aria-expanded", collapsed ? "true" : "false");
      }
      e.preventDefault();
      return;
    }

    var path = t.closest(".tool-path-link[data-open-path]");
    if (path) {
      emit("open_file", {card: cardIdOf(path), path: path.getAttribute("data-open-path"),
                         tool_call_id: path.getAttribute("data-tool-call-id") || ""});
      e.preventDefault();
      return;
    }

    var summary = t.closest(".cm-collapsible__summary");
    if (summary) {
      var box = summary.closest(".cm-collapsible");
      if (box) {
        var isExpanded = box.getAttribute("data-expanded") === "true";
        var nextExpanded = !isExpanded;
        if (nextExpanded && box.getAttribute("data-lazy-body") === "1") {
          if (box.getAttribute("data-lazy-loading") !== "1") {
            box.setAttribute("data-lazy-loading", "1");
            emit("expand_tool", {
              card: cardIdOf(box),
              tool_call_id: box.getAttribute("data-tool-call-id") || ""
            });
          }
          e.preventDefault();
          return;
        }
        var cbody = box.querySelector(".cm-collapsible__body");
        var from = cbody ? cbody.getBoundingClientRect().height : 0;
        box.setAttribute("data-expanded", nextExpanded ? "true" : "false");
        summary.setAttribute("aria-expanded", nextExpanded ? "true" : "false");
        if (cbody) {
          cbody.removeAttribute("data-fold-motion");
          cbody.style.transition = "none";
          cbody.style.height = nextExpanded ? "auto" : "0px";
          cbody.style.opacity = "1";
          cbody.style.overflow = nextExpanded ? "" : "hidden";
          fold(cbody, from, cbody.getBoundingClientRect().height, function () {
            cbody.style.opacity = nextExpanded ? "1" : "0";
            cbody.style.transition = "none";
          });
        }
      }
      e.preventDefault();
      return;
    }

    var groupBtn = t.closest(".dfx-group-button");
    if (groupBtn) {
      var groupOpened = groupBtn.getAttribute("aria-expanded") === "true";
      var groupNext = !groupOpened;
      groupBtn.setAttribute("data-manual", "");
      groupBtn.setAttribute("aria-expanded", groupNext ? "true" : "false");
      var panel = groupBtn.nextElementSibling;
      if (panel && panel.classList && panel.classList.contains("dfx-group-body")) {
        var groupFrom = panel.getBoundingClientRect().height;
        panel.removeAttribute("data-fold-motion");
        panel.removeAttribute("data-group-hidden");
        fold(panel, groupFrom, groupNext ? panel.getBoundingClientRect().height : 0, function () {
          panel.toggleAttribute("data-group-hidden", !groupNext);
        });
      }
      e.preventDefault();
      return;
    }

    var ctxTag = t.closest(".context-tag");
    if (ctxTag) {
      var tagType = ctxTag.getAttribute("data-type") || ctxTag.getAttribute("data-action") || "";
      var tagSession = ctxTag.getAttribute("data-session-id") || "";
      var tagContent = tagSession || ctxTag.getAttribute("data-content") || ctxTag.getAttribute("data-title") || "";
      emit("context_action", {
        card: cardIdOf(ctxTag),
        type: tagType,
        content: encodeURIComponent(tagContent)
      });
      e.preventDefault();
      return;
    }

    var btn = t.closest("[data-action]");
    if (btn) {
      var action = btn.getAttribute("data-action") || "";
      var card = cardIdOf(btn);
      if (action === "copy") {
        emit("copy_code", {
          card: card,
          data: btn.getAttribute("data-copy") || "",
          lang: btn.getAttribute("data-lang") || ""
        });
      } else if (action === "save_file") {
        emit("save_code", {
          card: card,
          data: btn.getAttribute("data-copy") || "",
          lang: btn.getAttribute("data-lang") || ""
        });
      } else if (action === "model_click") {
        emit("model_click", {
          card: card,
          model: btn.getAttribute("data-model") || "",
          config: btn.getAttribute("data-config") || "",
          provider: btn.getAttribute("data-provider") || ""
        });
      } else if (action === "welcome_mode") {
        emit("welcome_mode", {
          card: card,
          mode: btn.getAttribute("data-mode") || ""
        });
      } else if (action === "plugin_footer") {
        emit("plugin_footer", {
          card: card,
          action_id: btn.getAttribute("data-action-id") || ""
        });
      } else {
        emit(action, { card: card, index: btn.getAttribute("data-index") });
      }
      e.preventDefault();
      return;
    }

    var link = t.closest("a[href]");
    if (link) {
      emit("open_url", { card: cardIdOf(link), url: link.href });
      e.preventDefault();
      return;
    }

    var img = t.closest("img");
    if (img) {
      emit("preview_image", { card: cardIdOf(img), src: img.src });
      e.preventDefault();
    }
  });

  var searchTimer = 0;
  document.addEventListener("input", function (e) {
    var t = e.target;
    if (!t || !t.classList || !t.classList.contains("welcome-session-search")) return;
    clearTimeout(searchTimer);
    var query = t.value || "";
    searchTimer = setTimeout(function () {
      emit("context_action", {
        card: cardIdOf(t),
        type: "welcome_search",
        content: encodeURIComponent(query)
      });
    }, 240);
  });

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter" && e.key !== " ") return;
    var sep = e.target && e.target.closest ? e.target.closest(".tcard__tool-separator") : null;
    if (sep) {
      e.preventDefault();
      sep.click();
      return;
    }
    var tag = e.target && e.target.closest ? e.target.closest(".context-tag") : null;
    if (!tag || !tag.matches || !tag.matches(".welcome-session-card, .welcome-hero")) return;
    e.preventDefault();
    tag.click();
  });

  console.log("dfx_ready");
})();
