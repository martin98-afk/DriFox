/* DriFox 单页消息列表页面脚本。Python 侧只推 HTML，滚动与交互都在这里处理。 */
(function () {
  "use strict";

  var root = document.getElementById("transcript");
  if (!root) return;

  var cards = new Map();
  var stick = true;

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

  function nearBottom() {
    return root.scrollHeight - root.scrollTop - root.clientHeight < 64;
  }

  function pinToBottom() {
    root.scrollTop = root.scrollHeight;
  }

  root.addEventListener("scroll", function () { stick = nearBottom(); }, { passive: true });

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

  var DFX = {
    setCards: function (list) {
      root.innerHTML = "";
      cards.clear();
      var frag = document.createDocumentFragment();
      (list || []).forEach(function (payload) {
        if (!payload || !payload.id) return;
        var el = buildCard(payload);
        cards.set(String(payload.id), el);
        frag.appendChild(el);
      });
      root.appendChild(frag);
      stick = true;
      pinToBottom();
    },
    upsertCard: function (payload) {
      if (!payload || !payload.id) return;
      var id = String(payload.id);
      var keepStick = stick || nearBottom();
      var el = buildCard(payload);
      var existing = cards.get(id);
      if (existing && existing.parentNode === root) existing.replaceWith(el);
      else root.appendChild(el);
      cards.set(id, el);
      stick = keepStick;
      if (keepStick) pinToBottom();
    },
    upsertCards: function (list) {
      (list || []).forEach(function (payload) { DFX.upsertCard(payload); });
    },
    removeCard: function (id) {
      var key = String(id);
      var el = cards.get(key);
      if (el && el.parentNode) el.parentNode.removeChild(el);
      cards.delete(key);
    },
    clear: function () {
      root.innerHTML = "";
      cards.clear();
      stick = true;
    },
    scrollToBottom: function () {
      stick = true;
      pinToBottom();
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
    }
  };
  window.DFX = DFX;

  document.addEventListener("click", function (e) {
    var t = e.target;
    if (!t || !t.closest) return;

    var summary = t.closest(".cm-collapsible__summary");
    if (summary) {
      var box = summary.closest(".cm-collapsible");
      if (box) {
        var isExpanded = box.getAttribute("data-expanded") === "true";
        box.setAttribute("data-expanded", isExpanded ? "false" : "true");
        summary.setAttribute("aria-expanded", isExpanded ? "false" : "true");
      }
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

  console.log("dfx_ready");
})();
