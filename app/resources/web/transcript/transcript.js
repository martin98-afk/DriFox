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
    var maximum = Math.max(0, el.scrollHeight - el.clientHeight);
    try {
      console.log("dfx_scroll:" + JSON.stringify({
        session: st.id,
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
    sessions.set(sid, st);
    return st;
  }

  function activeState() {
    return sessions.get(activeSid);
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
    return el;
  }

  function reorderToIndex(st, el, index) {
    if (typeof index !== "number" || index < 0 || isNaN(index)) return;
    var children = Array.prototype.filter.call(st.el.children, function (c) { return c !== el; });
    if (index >= children.length) st.el.appendChild(el);
    else st.el.insertBefore(el, children[index]);
  }

  function captureCollapse(root) {
    var out = { blocks: {}, toolSections: [] };
    if (!root || !root.querySelectorAll) return out;
    root.querySelectorAll(".cm-collapsible").forEach(function (cb) {
      var key = cb.getAttribute("data-tool-call-id") || cb.getAttribute("data-flip-key") || cb.getAttribute("data-block-key") || "";
      if (!key) return;
      out.blocks[key] = cb.getAttribute("data-expanded") === "true";
    });
    root.querySelectorAll(".tcard__tool-section").forEach(function (ts) {
      out.toolSections.push(ts.getAttribute("data-collapsed") === "true");
    });
    return out;
  }

  function restoreCollapse(root, state) {
    if (!root || !state) return;
    root.querySelectorAll(".cm-collapsible").forEach(function (cb) {
      var key = cb.getAttribute("data-tool-call-id") || cb.getAttribute("data-flip-key") || cb.getAttribute("data-block-key") || "";
      if (!key || !(key in state.blocks)) return;
      var exp = !!state.blocks[key];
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
      var collapsed = !!state.toolSections[i];
      ts.setAttribute("data-collapsed", collapsed ? "true" : "false");
      var sep = ts.querySelector(".tcard__tool-separator");
      if (sep) sep.setAttribute("aria-expanded", collapsed ? "false" : "true");
    });
  }

  function upsertOne(st, payload) {
    if (!payload || !payload.id) return;
    var id = String(payload.id);
    var keepStick = st.stick || nearBottom(st.el);
    var el = buildCard(payload);
    var existing = st.cards.get(id);
    var collapse = existing ? captureCollapse(existing) : null;
    if (existing && existing.parentNode === st.el) {
      existing.replaceWith(el);
      if (collapse) restoreCollapse(el, collapse);
      st.cards.set(id, el);
      reorderToIndex(st, el, payload.index);
    } else {
      st.cards.set(id, el);
      st.el.appendChild(el);
      reorderToIndex(st, el, payload.index);
    }
    st.stick = keepStick;
    if (st.id === activeSid && keepStick) pinToBottom(st);
    scheduleScrollReport(st);
  }

  var DFX = {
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
      if (el && el.parentNode) el.parentNode.removeChild(el);
      st.cards.delete(key);
      scheduleScrollReport(st);
    },
    clear: function (sid) {
      sid = String(sid || DEFAULT_SESSION);
      var st = ensureSession(sid);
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
    }
  };
  window.DFX = DFX;

  /* 初始会话容器立即建立，保证页面就绪后首次 setCards 有落点 */
  DFX.switchSession(DEFAULT_SESSION);
  activeSid = DEFAULT_SESSION;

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

    var summary = t.closest(".cm-collapsible__summary");
    if (summary) {
      var box = summary.closest(".cm-collapsible");
      if (box) {
        var isExpanded = box.getAttribute("data-expanded") === "true";
        var nextExpanded = !isExpanded;
        box.setAttribute("data-expanded", nextExpanded ? "true" : "false");
        summary.setAttribute("aria-expanded", nextExpanded ? "true" : "false");
        var cbody = box.querySelector(".cm-collapsible__body");
        if (cbody) {
          cbody.style.transition = "none";
          cbody.style.height = nextExpanded ? "auto" : "0px";
          cbody.style.opacity = nextExpanded ? "1" : "0";
          cbody.style.overflow = nextExpanded ? "" : "hidden";
        }
      }
      e.preventDefault();
      return;
    }

    var groupBtn = t.closest(".dfx-group-button");
    if (groupBtn) {
      var groupOpened = groupBtn.getAttribute("aria-expanded") === "true";
      var groupNext = !groupOpened;
      groupBtn.setAttribute("aria-expanded", groupNext ? "true" : "false");
      var panel = groupBtn.nextElementSibling;
      if (panel && panel.classList && panel.classList.contains("dfx-group-body")) {
        panel.toggleAttribute("data-group-hidden", !groupNext);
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
        emit(action, { card: card });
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
