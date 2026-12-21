# -*- coding: utf-8 -*-
"""右侧工作台「开始页」——浏览器式新标签页（WebView 渲染）。

开始页是工作台的默认落地页：搜索（插件 / 网页）与插件网格都在这里。
页签条与插件页仍是 Qt 控件，本模块只负责开始页这一块 Web 内容：

- ``WorkbenchStartPage``：QWidget 壳 + 懒创建的 ``WebView``（Servo）；
- QWebChannel 桥：JS 的「打开插件 / 搜索网页 / 保存管理偏好」→ Python 信号；
- ``build_document``：内联 HTML（主题变量来自 design_tokens，无外链资源）；
- 管理偏好（排序 / 隐藏）存 app_state（本机，不进 app.config / 云同步）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

PREFS_STATE_KEY = "workbench_start_page"

_CSP = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none';\">"
)


# ── 管理偏好（排序 / 隐藏）────────────────────────────────────────────

def load_prefs() -> Dict[str, List[str]]:
    """读取开始页管理偏好：{"order": [key...], "hidden": [key...]}"""
    try:
        from app.utils.app_state import get as state_get

        raw = state_get(PREFS_STATE_KEY, {})
    except Exception:  # noqa: BLE001 - 状态损坏按默认走
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    order = raw.get("order")
    hidden = raw.get("hidden")
    return {
        "order": [str(x) for x in order if isinstance(x, str)] if isinstance(order, list) else [],
        "hidden": [str(x) for x in hidden if isinstance(x, str)] if isinstance(hidden, list) else [],
    }


def save_prefs(order: List[str], hidden: List[str]) -> None:
    """保存开始页管理偏好（app_state，本机）"""
    try:
        from app.utils.app_state import set as state_set

        state_set(PREFS_STATE_KEY, {"order": [str(x) for x in order], "hidden": [str(x) for x in hidden]})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[WorkbenchStartPage] 保存管理偏好失败: {e}")


def clear_prefs() -> None:
    """清空开始页管理偏好（恢复默认）"""
    try:
        from app.utils.app_state import set as state_set

        state_set(PREFS_STATE_KEY, {})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[WorkbenchStartPage] 清空管理偏好失败: {e}")


# ── 主题令牌 → CSS 变量 ───────────────────────────────────────────────

# 开始页 CSS 里用到的字号档位（px 设计值）→ --fs-<name> 变量
_FONT_SIZES = (
    ("10", 10), ("10-5", 10.5), ("11", 11), ("12", 12),
    ("12-5", 12.5), ("13", 13), ("14", 14), ("15", 15),
)


def _css_color(value: str) -> str:
    """把主题色值规范成 CSS 合法颜色。

    主题色表里 alpha 有两种写法：CSS 0~1（rgba(67, 54, 115, 0.12)）和
    Qt 0~255（rgba(255, 255, 255, 15)）。WebView 的 CSS 会把 >1 的 alpha
    clamp 成 1，6% 的分隔线/边框会变成纯白。这里把 0~255 换算回 0~1。
    """
    m = re.match(r"\s*rgba\(([^)]*)\)\s*$", value)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        if len(parts) == 4:
            try:
                alpha = float(parts[3])
            except ValueError:
                return value
            if alpha > 1:
                parts[3] = f"{alpha / 255:.3f}"
                return "rgba(" + ", ".join(parts) + ")"
    return value


def theme_snapshot() -> Tuple[str, bool]:
    """当前主题 → (:root 变量串, 是否深色)。主题未就绪时回退默认浅色。"""
    theme: Dict[str, Any] = {}
    dark = False
    try:
        from app.utils.design_tokens import Colors

        Colors.refresh()
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.utils.theme_manager import theme_manager

        theme = theme_manager.get_current_colors() or {}
        dark = not theme_manager.is_light_theme()
    except Exception:  # noqa: BLE001
        theme = {}
        dark = False

    def pick(key: str, fallback: str) -> str:
        value = theme.get(key)
        return _css_color(str(value)) if value else fallback

    pairs = [
        ("--surface", pick("card_bg_solid", "rgba(255, 255, 255, 252)")),
        ("--border", pick("border", "rgba(15, 23, 42, .16)")),
        ("--text", pick("text_primary", "#0f172a")),
        ("--text-2", pick("text_secondary", "rgba(15, 23, 42, .62)")),
        ("--text-3", pick("text_muted", "rgba(15, 23, 42, .45)")),
        ("--accent", pick("accent", "#2563eb")),
        ("--hover", pick("hover_bg", "rgba(15, 23, 42, .05)")),
        ("--selected", pick("selected_bg", "rgba(37, 99, 235, .18)")),
        ("--divider", pick("divider_color", "rgba(15, 23, 42, .08)")),
    ]
    # 界面字体族：放进变量表，字体切换随 __startApplyTheme 一起刷新。
    # Qt 字体名在 WebView 里可能不可用（如 macOS 的「楷体」），必须带无衬线回退，
    # 否则 Servo 回退到默认衬线体，与 Qt 界面（回退系统字体）不一致。
    try:
        from app.utils.design_tokens import _get_global_font

        family = str(_get_global_font()).replace("'", "").strip()
    except Exception:  # noqa: BLE001
        family = ""
    fallback = f"'{family}', " if family else ""
    pairs.append(("--font-family", fallback + "'PingFang SC', 'Microsoft YaHei', sans-serif"))
    # 字号随界面字号档位缩放（scale_font_size 同源 delta）
    try:
        from app.utils.design_tokens import FONT_SIZE_OPTIONS, get_ui_font_size_key

        delta = FONT_SIZE_OPTIONS[get_ui_font_size_key()]["delta"]
    except Exception:  # noqa: BLE001
        delta = 0
    pairs += [
        (f"--fs-{name}", f"{max(8, round(size + delta))}px")
        for name, size in _FONT_SIZES
    ]
    body = "; ".join(f"{name}: {value}" for name, value in pairs)
    return f":root {{ {body}; }}", dark


# ── 页面资源（内联，无外部依赖）──────────────────────────────────────

_START_HTML = """
<div id="app" class="start">
  <div class="view" id="view">
    <div class="content">
      <div class="search-wrap">
        <div class="search-box">
          <span class="s-ic"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg></span>
          <input id="q" type="text" placeholder="搜索网页、插件…" autocomplete="off" spellcheck="false">
          <span class="kbd">Ctrl K</span>
        </div>
        <div class="pop" id="pop"></div>
      </div>
      <div class="sec-head">
        <span class="sec-title">插件</span>
        <button type="button" class="ghost-btn" id="manageBtn">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h9"/><path d="M17 6h3"/><circle cx="15" cy="6" r="2"/><path d="M4 12h3"/><path d="M11 12h9"/><circle cx="9" cy="12" r="2"/><path d="M4 18h9"/><path d="M17 18h3"/><circle cx="15" cy="18" r="2"/></svg>
          <span>管理</span>
        </button>
      </div>
      <div class="grid" id="grid"></div>
      <div class="empty" id="empty">还没有可用的插件</div>
    </div>
  </div>
  <div class="manager" id="manager">
    <div class="mgr-head">
      <span class="mgr-title">管理插件</span>
      <button type="button" class="done-btn" id="mgrDone">完成</button>
    </div>
    <div class="mgr-hint">拖动排序 · 点眼睛隐藏 / 恢复</div>
    <ul class="mgr-list" id="mgrList"></ul>
    <div class="mgr-foot"><button type="button" class="linkbtn" id="mgrReset">恢复默认</button></div>
  </div>
</div>
"""

_START_CSS = r"""
*{box-sizing:border-box}
html,body{margin:0;padding:0;height:100%;background:transparent}
html{color-scheme:light}
html[data-theme="dark"]{color-scheme:dark}
body{
  font-family:var(--font-family);
  color:var(--text);
  font-size:var(--fs-13);
  line-height:1.5;
  overflow:hidden;
  -webkit-font-smoothing:antialiased;
}
button{font-family:inherit}

.start{height:100%;display:flex;flex-direction:column;overflow:hidden}
.view{flex:1;min-height:0;overflow:auto;padding:0 18px 22px;display:flex;flex-direction:column}
.content{width:100%;max-width:860px;margin:auto;padding:22px 0;display:flex;flex-direction:column;align-self:center}
.manager{flex:1;min-height:0;display:none;flex-direction:column;overflow:hidden;padding:12px 16px 14px}
.start.managing .view{display:none}
.start.managing .manager{display:flex}

.search-wrap{position:relative;flex:0 0 auto}
.search-box{display:flex;align-items:center;gap:10px;height:46px;padding:0 12px 0 14px;
  background:var(--surface);border:1px solid var(--divider);border-radius:12px;
  transition:border-color .14s,box-shadow .14s}
.search-box:focus-within{border-color:var(--accent);box-shadow:0 0 0 3px var(--hover)}
.search-box .s-ic{display:inline-flex;color:var(--text-3);flex:0 0 auto}
.search-box input{flex:1;min-width:0;border:0;outline:0;background:transparent;
  font-family:inherit;font-size:var(--fs-14);color:var(--text)}
.search-box input::placeholder{color:var(--text-3)}
.kbd{flex:0 0 auto;font-size:var(--fs-10);color:var(--text-3);border:1px solid var(--divider);
  border-radius:4px;padding:1px 5px;line-height:1.4}

.pop{position:absolute;top:calc(100% + 5px);left:0;right:0;z-index:20;display:none;
  background:var(--surface);border:1px solid var(--border);border-radius:10px;
  box-shadow:0 12px 30px rgba(0,0,0,.22);padding:5px}
.pop.open{display:block}
.pop-label{font-size:var(--fs-10-5);color:var(--text-3);padding:5px 8px 3px}
.pop-item{appearance:none;border:0;background:transparent;width:100%;text-align:left;
  display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:7px;
  font-size:var(--fs-12-5);color:var(--text);cursor:pointer}
.pop-item:hover,.pop-item.sel{background:var(--selected)}
.pop-ic{display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;
  color:var(--text-2);flex:0 0 auto}
.pop-ic img.ic{width:15px;height:15px}
.pop-sub{margin-left:auto;font-size:var(--fs-10-5);color:var(--text-3)}
.pop-divider{height:1px;background:var(--divider);margin:4px 6px}
.pop-foot{padding:4px 8px 2px;font-size:var(--fs-10-5);color:var(--text-3)}

.sec-head{display:flex;align-items:center;justify-content:space-between;margin:22px 2px 10px}
.sec-title{font-size:var(--fs-13);font-weight:600;color:var(--text);letter-spacing:.01em}
.ghost-btn{appearance:none;border:0;background:transparent;color:var(--text-3);font-size:var(--fs-12);
  cursor:pointer;border-radius:6px;padding:3px 7px;display:inline-flex;align-items:center;gap:5px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:8px}
.pcard{appearance:none;font-family:inherit;display:flex;flex-direction:row;align-items:center;
  justify-content:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--divider);
  border-radius:12px;background:var(--surface);color:var(--text);cursor:pointer;text-align:left;
  transition:border-color .14s,transform .14s}
.pcard:hover{border-color:var(--accent);transform:translateY(-1px)}
.pcard:active{transform:translateY(0)}
.pcard .pic{width:32px;height:32px;border-radius:8px;background:var(--hover);color:var(--accent);
  display:inline-flex;align-items:center;justify-content:center;overflow:hidden;flex:0 0 auto}
.pcard .pname{flex:1;min-width:0;font-size:var(--fs-14);font-weight:500;color:var(--text);overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
img.ic{display:block;width:19px;height:19px;object-fit:contain}
html[data-theme="light"] img.ic.d{display:none}
html[data-theme="dark"] img.ic.l{display:none}
html[data-theme="dark"] img.ic.d.invert{filter:brightness(0) invert(1);opacity:.9}
.first-char{font-size:var(--fs-12-5);font-weight:600;color:var(--accent);line-height:1}
.empty{display:none;padding:26px 0;text-align:center;color:var(--text-3);font-size:var(--fs-12)}
@media (min-width: 620px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr))}
}

.mgr-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:2px}
.mgr-title{font-size:var(--fs-13);font-weight:600}
.done-btn{appearance:none;border:0;font-family:inherit;font-size:var(--fs-12);font-weight:500;
  color:var(--accent);background:var(--selected);padding:4px 10px;border-radius:7px;cursor:pointer}
.mgr-hint{font-size:var(--fs-11);color:var(--text-3);margin:2px 0 9px}
.mgr-list{list-style:none;margin:0;padding:2px 2px 2px 0;flex:1;min-height:0;overflow:auto;
  display:flex;flex-direction:column;gap:6px}
.mrow{display:flex;align-items:center;gap:8px;padding:7px 8px;border:1px solid var(--divider);
  border-radius:9px;background:var(--surface);font-size:var(--fs-12-5);cursor:grab;
  user-select:none;-webkit-user-select:none;touch-action:none;
  transition:transform .18s cubic-bezier(.25,.46,.45,.94),border-color .14s}
.mrow .grip{display:inline-flex;color:var(--text-3);cursor:grab;padding:2px 0}
.mrow .mpic{width:24px;height:24px;border-radius:7px;background:var(--hover);color:var(--accent);
  display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;overflow:hidden}
.mrow .mpic img.ic{width:15px;height:15px}
.mrow .mname{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mrow.off{opacity:.5}
.mrow.dragging{opacity:.96;border-color:var(--accent);box-shadow:0 10px 26px rgba(0,0,0,.22);
  cursor:grabbing;transition:none;position:relative}
.mplaceholder{list-style:none;flex:0 0 auto;border:1px dashed var(--divider);border-radius:9px;
  background:transparent}
.eye{appearance:none;border:0;background:transparent;color:var(--text-3);width:26px;height:26px;
  border-radius:6px;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex:0 0 auto}
.eye:hover{background:var(--hover);color:var(--text)}
.mgr-foot{padding-top:8px}
.linkbtn{appearance:none;border:0;background:transparent;font-family:inherit;font-size:var(--fs-12);
  color:var(--text-3);cursor:pointer;padding:2px 0}
.linkbtn:hover{color:var(--text);text-decoration:underline}
"""

_START_JS = r"""
(function () {
  'use strict';

  var entries = [];
  var query = '';
  var sel = 0;
  var bridge = null;
  var drag = null;

  var ICON_GRIP = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="9" cy="6" r="1.4"/><circle cx="15" cy="6" r="1.4"/><circle cx="9" cy="12" r="1.4"/><circle cx="15" cy="12" r="1.4"/><circle cx="9" cy="18" r="1.4"/><circle cx="15" cy="18" r="1.4"/></svg>';
  var ICON_EYE = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>';
  var ICON_EYE_OFF = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.4 10.4 0 0 1 12 5c6.5 0 10 7 10 7a13 13 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13 13 0 0 0 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.39-1.61"/><path d="m2 2 20 20"/></svg>';
  var ICON_GLOBE = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/></svg>';

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function findEntry(key) {
    for (var i = 0; i < entries.length; i++) {
      if (entries[i].key === key) return entries[i];
    }
    return null;
  }

  // ── 与宿主握手（plugin_webview.setHtml 注入的传输通道）──

  window.__drifoxConnectChannel = function (transport) {
    if (bridge) return;
    new QWebChannel(transport, function (channel) {
      bridge = channel.objects.start;
      if (bridge && bridge.ready) bridge.ready();
    });
  };

  window.__startApplyState = function (raw) {
    try {
      var data = JSON.parse(raw);
      entries = (data && data.entries) || [];
    } catch (e) {
      entries = [];
    }
    renderAll();
  };

  window.__startApplyTheme = function (css, dark) {
    var style = $('theme');
    if (style) style.textContent = css;
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    if (query.trim()) renderPop();
  };

  function send(action) {
    if (bridge && bridge.action) bridge.action(JSON.stringify(action));
  }

  function savePrefs() {
    if (!bridge || !bridge.savePrefs) return;
    var order = entries.map(function (e) { return e.key; });
    var hidden = entries.filter(function (e) { return !!e.hidden; }).map(function (e) { return e.key; });
    bridge.savePrefs(JSON.stringify({ order: order, hidden: hidden }));
  }

  // ── 渲染 ──

  function iconHtml(e) {
    if (!e.hasIcon) {
      return '<span class="first-char">' + esc((String(e.title || '?')).charAt(0) || '?') + '</span>';
    }
    var inv = e.invert ? ' invert' : '';
    return '<img class="ic l" src="' + esc(e.light || '') + '" alt="">' +
           '<img class="ic d' + inv + '" src="' + esc(e.dark || '') + '" alt="">';
  }

  function renderGrid() {
    var grid = $('grid');
    var items = entries.filter(function (e) { return !e.hidden; });
    grid.innerHTML = items.map(function (e) {
      return '<button type="button" class="pcard" data-key="' + esc(e.key) + '" title="打开 ' + esc(e.title) + '">' +
        '<span class="pic">' + iconHtml(e) + '</span>' +
        '<span class="pname">' + esc(e.title) + '</span>' +
      '</button>';
    }).join('');
    $('empty').style.display = items.length ? 'none' : 'block';
  }

  function renderManager() {
    if (drag) finishDrag();
    var list = $('mgrList');
    list.innerHTML = entries.map(function (e) {
      return '<li class="mrow' + (e.hidden ? ' off' : '') + '" data-key="' + esc(e.key) + '">' +
        '<span class="grip">' + ICON_GRIP + '</span>' +
        '<span class="mpic">' + iconHtml(e) + '</span>' +
        '<span class="mname">' + esc(e.title) + '</span>' +
        '<button type="button" class="eye" data-eye="' + esc(e.key) + '" title="' +
          (e.hidden ? '显示' : '隐藏') + '">' + (e.hidden ? ICON_EYE_OFF : ICON_EYE) + '</button>' +
      '</li>';
    }).join('');
  }

  function matchEntries() {
    var q = query.trim().toLowerCase();
    if (!q) return [];
    return entries.filter(function (e) {
      return !e.hidden && String(e.title || '').toLowerCase().indexOf(q) !== -1;
    });
  }

  function popIcon(e) {
    if (!e.hasIcon) {
      return '<span style="font-size:var(--fs-11);font-weight:600">' + esc(String(e.title || '?').charAt(0)) + '</span>';
    }
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    var src = dark ? (e.dark || e.light) : (e.light || e.dark);
    return '<img class="ic" src="' + esc(src || '') + '" alt="">';
  }

  function renderPop() {
    var pop = $('pop');
    var q = query.trim();
    if (!q) { pop.className = 'pop'; pop.innerHTML = ''; return; }
    var hits = matchEntries();
    var html = '';
    var idx = 0;
    if (hits.length) {
      html += '<div class="pop-label">插件</div>';
      hits.forEach(function (e) {
        html += '<button type="button" class="pop-item' + (sel === idx ? ' sel' : '') + '" data-pick="' + idx + '">' +
          '<span class="pop-ic">' + popIcon(e) + '</span>' +
          '<span>' + esc(e.title) + '</span>' +
        '</button>';
        idx++;
      });
      html += '<div class="pop-divider"></div>';
    }
    html += '<div class="pop-label">网页</div>' +
      '<button type="button" class="pop-item' + (sel === idx ? ' sel' : '') + '" data-pick="' + idx + '">' +
        '<span class="pop-ic">' + ICON_GLOBE + '</span>' +
        '<span>在浏览器中搜索“' + esc(q) + '”</span>' +
      '</button>' +
      '<div class="pop-foot">↑↓ 选择 · ↵ 打开 · Esc 关闭</div>';
    pop.innerHTML = html;
    pop.className = 'pop open';
  }

  function renderAll() {
    renderGrid();
    renderManager();
    if (query.trim()) renderPop();
  }

  // ── 交互 ──

  function closePop() {
    query = '';
    sel = 0;
    var input = $('q');
    if (input) input.value = '';
    var pop = $('pop');
    if (pop) { pop.className = 'pop'; pop.innerHTML = ''; }
  }

  function openEntry(e) {
    send({ type: 'open', kind: e.kind, id: e.id });
  }

  function pick(idx) {
    var hits = matchEntries();
    if (idx < hits.length) {
      openEntry(hits[idx]);
      return;
    }
    var q = query.trim();
    if (q) send({ type: 'webSearch', query: q });
    closePop();
  }

  function bind() {
    var input = $('q');
    input.addEventListener('input', function () {
      query = input.value;
      sel = 0;
      renderPop();
    });
    input.addEventListener('focus', function () {
      if (query.trim()) renderPop();
    });
    input.addEventListener('keydown', function (ev) {
      if (!query.trim()) return;
      var total = matchEntries().length + 1;
      if (ev.key === 'ArrowDown') {
        ev.preventDefault(); sel = (sel + 1) % total; renderPop();
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault(); sel = (sel - 1 + total) % total; renderPop();
      } else if (ev.key === 'Enter') {
        ev.preventDefault(); pick(sel);
      } else if (ev.key === 'Escape') {
        ev.preventDefault(); closePop();
      }
    });

    $('pop').addEventListener('mousedown', function (ev) {
      var item = ev.target.closest ? ev.target.closest('.pop-item') : null;
      if (!item) return;
      ev.preventDefault();
      pick(Number(item.getAttribute('data-pick')));
    });

    document.addEventListener('mousedown', function (ev) {
      var wrap = document.querySelector('.search-wrap');
      if (wrap && wrap.contains(ev.target)) return;
      var pop = $('pop');
      if (pop && pop.className.indexOf('open') !== -1) { pop.className = 'pop'; }
    });

    $('grid').addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('.pcard') : null;
      if (!btn) return;
      var e = findEntry(btn.getAttribute('data-key'));
      if (e) openEntry(e);
    });

    $('manageBtn').addEventListener('click', function () {
      closePop();
      $('app').classList.add('managing');
      renderManager();
    });
    $('mgrDone').addEventListener('click', function () {
      $('app').classList.remove('managing');
      renderGrid();
    });
    $('mgrReset').addEventListener('click', function () {
      if (bridge && bridge.resetPrefs) bridge.resetPrefs();
    });

    $('mgrList').addEventListener('click', function (ev) {
      var eye = ev.target.closest ? ev.target.closest('[data-eye]') : null;
      if (!eye) return;
      var e = findEntry(eye.getAttribute('data-eye'));
      if (!e) return;
      e.hidden = !e.hidden;
      renderManager();
      renderGrid();
      savePrefs();
    });

    // 管理列表拖拽排序：pointer 事件（Servo 不支持 HTML5 drag & drop）
    // 被拖行 fixed 跟随指针 + 占位符换位 + FLIP 补位动画
    $('mgrList').addEventListener('pointerdown', function (ev) {
      var row = ev.target.closest ? ev.target.closest('.mrow') : null;
      if (!row) return;
      if (ev.target.closest && ev.target.closest('[data-eye]')) return;
      if (typeof ev.button === 'number' && ev.button !== 0) return;
      if (drag) return;
      ev.preventDefault();
      try { row.setPointerCapture(ev.pointerId); } catch (e) {}
      beginDrag(ev, row);
    });
    document.addEventListener('pointermove', function (ev) {
      if (!drag) return;
      drag.row.style.top = (drag.top + ev.clientY - drag.startY) + 'px';
      placePlaceholder(ev.clientY);
    });
    document.addEventListener('pointerup', finishDrag);
    document.addEventListener('pointercancel', finishDrag);

    document.addEventListener('keydown', function (ev) {
      if ((ev.ctrlKey || ev.metaKey) && String(ev.key || '').toLowerCase() === 'k') {
        ev.preventDefault();
        input.focus();
        input.select();
      }
    });
  }

  function sameOrder(a, b) {
    if (a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i].key !== b[i].key) return false;
    }
    return true;
  }


  function reorderWithFlip(mutate) {
    var list = $('mgrList');
    var nodes = [];
    var kids = list.children;
    for (var i = 0; i < kids.length; i++) {
      if (kids[i].classList && kids[i].classList.contains('mrow')) nodes.push(kids[i]);
    }
    // 先落定上一轮动画（清 transform）再测布局位置，避免叠加错位
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].style.transition = 'none';
      nodes[i].style.transform = '';
    }
    var tops = [];
    for (var i = 0; i < nodes.length; i++) tops.push(nodes[i].getBoundingClientRect().top);
    mutate();
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var after = n.getBoundingClientRect().top;
      var d = tops[i] - after;
      if (Math.abs(d) > 0.5) {
        n.style.transform = 'translateY(' + d + 'px)';
        void n.offsetHeight; // 强制回流：让过渡从偏移值起跳
        n.style.transition = 'transform .18s cubic-bezier(.25,.46,.45,.94)';
        n.style.transform = '';
      } else {
        n.style.transition = '';
      }
    }
  }

  function beginDrag(ev, row) {
    var list = $('mgrList');
    var rect = row.getBoundingClientRect();
    var ph = document.createElement('li');
    ph.className = 'mplaceholder';
    ph.style.height = rect.height + 'px';
    list.insertBefore(ph, row);
    list.removeChild(row);
    document.body.appendChild(row);
    row.style.position = 'fixed';
    row.style.left = rect.left + 'px';
    row.style.top = rect.top + 'px';
    row.style.width = rect.width + 'px';
    row.style.height = rect.height + 'px';
    row.style.margin = '0';
    row.style.zIndex = '40';
    row.style.pointerEvents = 'none';
    row.classList.add('dragging');
    drag = { row: row, ph: ph, startY: ev.clientY, top: rect.top, pointerId: ev.pointerId };
  }

  function placePlaceholder(clientY) {
    if (!drag) return;
    var list = $('mgrList');
    var rows = list.querySelectorAll('.mrow'); // 被拖行已移到 body，不在其中
    var after = null;
    for (var i = 0; i < rows.length; i++) {
      var b = rows[i].getBoundingClientRect();
      if (clientY < b.top + b.height / 2) { after = rows[i]; break; }
    }
    var curNext = drag.ph.nextElementSibling;
    if ((after || null) === (curNext || null)) return;
    reorderWithFlip(function () {
      if (after) list.insertBefore(drag.ph, after); else list.appendChild(drag.ph);
    });
  }

  function finishDrag() {
    if (!drag) return;
    var list = $('mgrList');
    var row = drag.row;
    var ph = drag.ph;
    if (ph.parentNode) {
      list.insertBefore(row, ph);
      list.removeChild(ph);
    } else {
      list.appendChild(row);
    }
    row.style.position = '';
    row.style.left = '';
    row.style.top = '';
    row.style.width = '';
    row.style.height = '';
    row.style.margin = '';
    row.style.zIndex = '';
    row.style.pointerEvents = '';
    row.classList.remove('dragging');
    drag = null;
    var rows = list.querySelectorAll('.mrow');
    var byKey = {};
    entries.forEach(function (e) { byKey[e.key] = e; });
    var next = [];
    for (var i = 0; i < rows.length; i++) {
      var e = byKey[rows[i].getAttribute('data-key')];
      if (e) next.push(e);
    }
    if (next.length === entries.length && !sameOrder(next, entries)) {
      entries = next;
      savePrefs();
    }
  }

  bind();
})();
"""


def build_document(theme_css: str, dark: bool) -> str:
    """组装开始页文档（内联样式/脚本，主题变量由宿主注入）"""
    font_css = ""
    try:
        from app.utils.utils import get_font_family_css

        font_css = get_font_family_css()
    except Exception:  # noqa: BLE001
        font_css = ""
    return (
        '<!DOCTYPE html>\n<html lang="zh-CN" data-theme="' + ("dark" if dark else "light") + '">\n<head>\n'
        '<meta charset="utf-8">\n'
        + _CSP + "\n"
        + '<style id="theme">' + theme_css + "</style>\n"
        + "<style>body{" + font_css + "}" + _START_CSS + "</style>\n"
        + "</head>\n<body>\n"
        + _START_HTML
        + '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>\n'
        + "<script>" + _START_JS + "</script>\n"
        + "</body>\n</html>\n"
    )


# ── QWebChannel 桥 ────────────────────────────────────────────────────

class _StartBridge(QObject):
    """JS → Python：握手 / 打开插件 / 网页搜索 / 管理偏好。"""

    def __init__(self, page: "WorkbenchStartPage"):
        super().__init__(page)
        self._page = page

    @pyqtSlot()
    def ready(self) -> None:
        self._page._on_bridge_ready()

    @pyqtSlot(str)
    def action(self, payload: str) -> None:
        self._page._on_action(payload)

    @pyqtSlot(str)
    def savePrefs(self, payload: str) -> None:  # noqa: N802 - 与 JS 侧方法名对齐
        self._page._on_save_prefs(payload)

    @pyqtSlot()
    def resetPrefs(self) -> None:  # noqa: N802 - 与 JS 侧方法名对齐
        self._page._on_reset_prefs()


# ── 页面 widget ───────────────────────────────────────────────────────

# 开始页隐藏超过该时长即释放 Servo 视图，让共享插件宿主随最后一个视图消失而
# 自行退出（空闲插件宿主实测常驻 272 MiB）；再次显示时由 showEvent 懒重建。
_IDLE_RELEASE_MS = 120_000


class WorkbenchStartPage(QWidget):
    """右侧工作台开始页（WebView 渲染）。

    信号：
        pluginRequested(kind, id)：点击插件卡片或搜索选中的插件
        webSearchRequested(query)：搜索框里的「在浏览器中搜索」
        prefsChanged(order, hidden)：管理视图改动排序/隐藏
        prefsResetRequested()：恢复默认
    """

    pluginRequested = pyqtSignal(str, str)
    webSearchRequested = pyqtSignal(str)
    prefsChanged = pyqtSignal(list, list)
    prefsResetRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._view = None
        self._channel = None
        self._bridge: _StartBridge | None = None
        self._ready = False
        self._entries: List[Dict[str, Any]] = []
        self._theme_css, self._dark = theme_snapshot()
        self._push_pending = False
        self._idle_release_timer = QTimer(self)
        self._idle_release_timer.setSingleShot(True)
        self._idle_release_timer.timeout.connect(self._release_view)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    # ── 数据 ──

    def set_entries(self, entries: List[Dict[str, Any]]) -> None:
        """更新插件条目（顺序即网格/管理视图的显示顺序）"""
        self._entries = [dict(e) for e in (entries or [])]
        self._schedule_push()

    def refresh_theme(self) -> None:
        """主题切换：重新取主题令牌并刷到页面（不重建文档）"""
        self._theme_css, self._dark = theme_snapshot()
        self._schedule_push()

    # 面板切页/刷新沿用的通用协议名
    def refresh_data(self) -> None:
        self._schedule_push()

    # ── WebView 生命周期（懒创建：工作台没有展开过时不创建 Servo 视图）──

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._idle_release_timer.stop()
        self._ensure_view()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        super().hideEvent(event)
        if self._view is not None and _IDLE_RELEASE_MS > 0:
            self._idle_release_timer.start(_IDLE_RELEASE_MS)

    def _release_view(self) -> None:
        """隐藏超时后释放 Servo 视图：共享插件宿主随最后一个视图销毁退出。"""
        view = self._view
        if view is None:
            return
        self._view = None
        self._ready = False
        self._push_pending = False
        channel, self._channel = self._channel, None
        bridge, self._bridge = self._bridge, None
        try:
            self._layout.removeWidget(view)
        except RuntimeError:
            pass
        view.deleteLater()
        for obj in (bridge, channel):
            if obj is None:
                continue
            try:
                obj.deleteLater()
            except RuntimeError:
                pass

    def _ensure_view(self) -> None:
        if self._view is not None:
            return
        try:
            from PyQt5.QtWebChannel import QWebChannel

            from app.widgets.plugin_webview import WebView
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WorkbenchStartPage] WebView 不可用: {e}")
            return
        view = WebView(self)
        self._view = view
        self._channel = QWebChannel(self)
        self._bridge = _StartBridge(self)
        self._channel.registerObject("start", self._bridge)
        view.page().setWebChannel(self._channel)
        self._layout.addWidget(view)
        try:
            view.setHtml(build_document(self._theme_css, self._dark))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WorkbenchStartPage] 加载开始页失败: {e}")

    def _run_js(self, script: str) -> None:
        view = self._view
        if view is None:
            return
        try:
            view.page().runJavaScript(script)
        except RuntimeError:
            pass

    # ── 推送（合并到下一事件循环，避免在 QWebChannel 槽里重入 JS）──

    def _schedule_push(self) -> None:
        if not self._ready or self._push_pending:
            return
        self._push_pending = True
        QTimer.singleShot(0, self._flush_push)

    def _flush_push(self) -> None:
        self._push_pending = False
        if not self._ready:
            return
        state = json.dumps({"entries": self._entries}, ensure_ascii=False)
        self._run_js(
            "window.__startApplyTheme && window.__startApplyTheme("
            + json.dumps(self._theme_css) + ", " + ("true" if self._dark else "false") + ");"
            "window.__startApplyState && window.__startApplyState(" + json.dumps(state) + ");"
        )

    # ── JS 回调 ──

    def _on_bridge_ready(self) -> None:
        self._ready = True
        self._schedule_push()

    def _on_action(self, payload: str) -> None:
        try:
            data = json.loads(payload or "{}")
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind == "open":
            entry_kind = str(data.get("kind") or "")
            entry_id = str(data.get("id") or "")
            if entry_kind and entry_id:
                self.pluginRequested.emit(entry_kind, entry_id)
        elif kind == "webSearch":
            q = str(data.get("query") or "").strip()
            if q:
                self.webSearchRequested.emit(q)

    def _on_save_prefs(self, payload: str) -> None:
        try:
            data = json.loads(payload or "{}")
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        order = [str(x) for x in data.get("order", []) if isinstance(x, str)]
        hidden = [str(x) for x in data.get("hidden", []) if isinstance(x, str)]
        self.prefsChanged.emit(order, hidden)

    def _on_reset_prefs(self) -> None:
        self.prefsResetRequested.emit()
