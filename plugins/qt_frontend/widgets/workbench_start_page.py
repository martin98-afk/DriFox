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
import sys
from typing import Any, Dict, List, Tuple

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QApplication, QSizePolicy, QVBoxLayout, QWidget

from .web_drag_sort import STYLE as DRAG_SORT_STYLE, SCRIPT as DRAG_SORT_SCRIPT

PREFS_STATE_KEY = "workbench_start_page"
_RECENT_PLUGINS_KEY = "workbench_recent_plugins"

_CSP = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none';\">"
)


# ── 管理偏好（排序 / 隐藏）────────────────────────────────────────────

def load_prefs() -> Dict[str, List[str]]:
    """读取开始页管理偏好：{"order": [key...], "hidden": [key...]}"""
    try:
        from ..dependencies import base_state

        raw = base_state.get(PREFS_STATE_KEY, {})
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
        from ..dependencies import base_state

        base_state.set(PREFS_STATE_KEY, {"order": [str(x) for x in order], "hidden": [str(x) for x in hidden]})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[WorkbenchStartPage] 保存管理偏好失败: {e}")


def clear_prefs() -> None:
    """清空开始页管理偏好（恢复默认）"""
    try:
        from ..dependencies import base_state

        base_state.set(PREFS_STATE_KEY, {})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[WorkbenchStartPage] 清空管理偏好失败: {e}")


def _recent_plugins() -> list[str]:
    from ..dependencies import base_state

    keys = base_state.get(_RECENT_PLUGINS_KEY, [])
    return [k for k in keys if isinstance(k, str)][:24] if isinstance(keys, list) else []


def remember_plugin(key: str) -> None:
    """只保存可再次打开的入口键，不记录页签标题、网页地址或动态实例 id。"""
    from ..dependencies import base_state

    try:
        keys = _recent_plugins()
        if not keys or keys[0] != key:
            base_state.set(_RECENT_PLUGINS_KEY, [key, *(k for k in keys if k != key)][:24])
    except OSError as exc:
        logger.warning(f"[WorkbenchStartPage] 保存最近插件失败: {exc}")


def _web_suggestions(rows: list[dict]) -> list[dict[str, str]]:
    """从浏览器历史选取最近的普通网页，过滤本地文件、内部页和带登录信息的地址。"""
    pages = []
    seen = set()
    for row in rows:
        url = str(row.get("url") or "").strip()
        parsed = QUrl(url)
        if not parsed.isValid() or parsed.scheme() not in ("http", "https") or not parsed.host() or parsed.userInfo():
            continue
        if url in seen:
            continue
        seen.add(url)
        title = str(row.get("title") or "").strip()
        if not title or title == url:
            title = parsed.host() + parsed.path()
        pages.append({"url": url, "host": parsed.host(), "title": title[:160]})
        if len(pages) == 3:
            break
    return pages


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
        from ..utils.design_tokens import Colors

        Colors.refresh()
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..utils.theme_manager import theme_manager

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
        from ..utils.design_tokens import _get_global_font

        family = str(_get_global_font()).replace("'", "").strip()
    except Exception:  # noqa: BLE001
        family = ""
    fallback = f"'{family}', " if family else ""
    pairs.append(("--font-family", fallback + "'PingFang SC', 'Microsoft YaHei', sans-serif"))
    # 字号随界面字号档位缩放（scale_font_size 同源 delta）
    try:
        from ..utils.design_tokens import FONT_SIZE_OPTIONS, get_ui_font_size_key

        delta = FONT_SIZE_OPTIONS[get_ui_font_size_key()]["delta"]
    except Exception:  # noqa: BLE001
        delta = 0
    pairs += [
        (f"--fs-{name}", f"{max(8, round(size + delta))}px")
        for name, size in _FONT_SIZES
    ]
    from ..utils.design_tokens import Animations

    motion = Animations.motion_enabled()
    pairs.append(("--reorder-ms", f"{Animations.EXPAND_MS if motion else 0}ms"))
    pairs.append(("--feedback", f"{Animations.HOVER_MS if motion else 0}ms"))
    body = "; ".join(f"{name}: {value}" for name, value in pairs)
    css = f":root {{ {body}; }}"
    if not motion:
        css += ".start .pcard:hover { transform:none } .start * { transition:none !important; animation:none !important }"
    return css, dark


# ── 页面资源（内联，无外部依赖）──────────────────────────────────────

_START_HTML = """
<div id="app" class="start">
  <div class="view" id="view">
    <div class="content">
      <div class="search-wrap">
        <div class="search-box">
          <span class="s-ic"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg></span>
          <input id="q" type="text" role="combobox" aria-controls="pop" aria-expanded="false" aria-autocomplete="list"
            aria-keyshortcuts="PageUp PageDown"
            aria-label="搜索网页或插件" placeholder="搜索网页、插件…" autocomplete="off" spellcheck="false">
          <span class="kbd" id="shortcut">Ctrl K</span>
          <button type="button" id="clearSearch" aria-label="清空搜索" title="清空搜索" hidden>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
              stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
          </button>
        </div>
        <div class="pop" id="pop" role="listbox"></div>
      </div>
      <div class="sec-head">
        <span class="sec-title">插件</span>
        <button type="button" class="ghost-btn" id="manageBtn">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h9"/><path d="M17 6h3"/><circle cx="15" cy="6" r="2"/><path d="M4 12h3"/><path d="M11 12h9"/><circle cx="9" cy="12" r="2"/><path d="M4 18h9"/><path d="M17 18h3"/><circle cx="15" cy="18" r="2"/></svg>
          <span>管理</span>
        </button>
      </div>
      <div class="grid" id="grid"></div>
      <div class="empty" id="empty">
        <span id="emptyLabel"></span>
        <button type="button" class="linkbtn" id="showHidden">选择要显示的插件</button>
      </div>
    </div>
  </div>
  <div class="manager" id="manager">
    <div class="mgr-head">
      <span class="mgr-title">管理插件</span>
      <span class="mgr-count" id="mgrCount" role="status"></span>
      <button type="button" class="done-btn" id="mgrDone">完成</button>
    </div>
    <div class="mgr-hint">拖动或 Alt + ↑↓ 排序 · 点眼睛隐藏 / 恢复</div>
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
.search-box{position:relative;display:flex;align-items:center;gap:10px;height:46px;padding:0 12px 0 14px;
  background:var(--surface);border:1px solid var(--divider);border-radius:12px;
  transition:border-color var(--feedback,120ms) ease-out,box-shadow var(--feedback,120ms) ease-out}
.search-box:focus-within{border-color:var(--accent);box-shadow:0 0 0 3px var(--hover)}
.search-box::after{content:'';position:absolute;left:40px;bottom:5px;width:24px;height:2px;border-radius:1px;
  pointer-events:none;background:var(--accent);transform-origin:left;transform:scaleX(0);
  transition:transform var(--feedback,120ms) ease-out}
.search-box.composing::after{transform:scaleX(1)}
.search-box .s-ic{display:inline-flex;color:var(--text-2);flex:0 0 auto}
.search-box:focus-within .s-ic{color:var(--accent)}
.search-box input{flex:1;min-width:0;border:0;outline:0;background:transparent;
  font-family:inherit;font-size:var(--fs-14);color:var(--text)}
.search-box input::placeholder{color:var(--text-3)}
#clearSearch{flex:0 0 auto;width:26px;height:26px;line-height:0;padding:0;border:0;
  border-radius:50%;background:transparent;color:var(--text-2);cursor:pointer}
#clearSearch:hover,#clearSearch:focus-visible{background:var(--hover);color:var(--text)}
#showHidden{color:var(--accent);margin-left:4px}
.kbd{flex:0 0 auto;font-size:var(--fs-10);color:var(--text-3);border:1px solid var(--divider);
  border-radius:4px;padding:1px 5px;line-height:1.4}

.pop{position:absolute;top:calc(100% + 5px);left:0;right:0;z-index:20;display:none;
  background:linear-gradient(var(--surface),var(--surface)),var(--surface);
  border:1px solid var(--border);border-radius:10px;
  box-shadow:0 12px 30px rgba(0,0,0,.22);padding:5px}
.pop.open{display:block;animation:open-results var(--feedback,120ms) ease-out}
@keyframes open-results{from{opacity:.78}to{opacity:1}}
.result-track{position:relative}
.result-track .pop-item{position:absolute;left:0}
#hitMeter{display:inline-block;position:relative;margin-left:6px;color:var(--text-2);font-variant-numeric:tabular-nums}
#hitPosition{color:var(--accent)}
#hitMeter::after{content:'';position:absolute;bottom:-2px;left:0;right:0;height:2px;border-radius:1px;
  background:var(--accent);transform-origin:left;transform:scaleX(var(--progress,0));
  transition:transform var(--feedback,120ms) ease-out}
@media (max-height:260px){
  .pop.searching>.pop-label,.pop.searching #pluginHits>.pop-label{display:none}
}
.pop-results{position:relative;min-height:0;max-height:min(360px,40vh);overflow-y:auto;overscroll-behavior:contain}
.pop-label{font-size:var(--fs-10-5);color:var(--text-2);padding:5px 8px 3px}
.pop-item{appearance:none;border:0;background:transparent;width:100%;text-align:left;
  display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:7px;
  font-size:var(--fs-12-5);color:var(--text);cursor:pointer}
.pop-item:hover{background:var(--hover)}
.pop-item.sel{background:linear-gradient(var(--accent),var(--accent)) 2px center / 3px 1.15em no-repeat var(--selected);
  animation:point-result var(--feedback,120ms) ease-out}
.pop-item:hover .pop-ic,.pop-item.sel .pop-ic{color:var(--accent)}
@keyframes point-result{from{background-size:3px .55em}to{background-size:3px 1.15em}}
.pop-item>span:nth-child(2){min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pop-item,.ghost-btn{transition:background-color var(--feedback,120ms) ease-out}
.pcard:focus-visible,.ghost-btn:focus-visible,.eye:focus-visible,.done-btn:focus-visible,.linkbtn:focus-visible{
  outline:2px solid var(--accent);outline-offset:-2px}
.pop-ic{display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;
  color:var(--text-2);flex:0 0 auto;transition:opacity var(--feedback,120ms) ease-out}
.pop-item:active .pop-ic{opacity:.72}
.pop-ic img.ic{width:15px;height:15px}
.pop-sub{margin-left:auto;flex-shrink:0;max-width:42%;overflow:hidden;white-space:nowrap;
  text-overflow:ellipsis;font-size:var(--fs-10-5);color:var(--text-3)}
.pop-divider{height:1px;background:var(--divider);margin:4px 6px}
.pop-foot{padding:4px 8px 2px;font-size:var(--fs-10-5);color:var(--text-2)}
.page-keys{display:none}
@media (min-width:420px){.pop.paged .page-keys{display:inline}}

.sec-head{display:flex;align-items:center;justify-content:space-between;margin:22px 2px 10px}
.sec-title{font-size:var(--fs-13);font-weight:600;color:var(--text);letter-spacing:.01em}
.ghost-btn:hover,.done-btn:hover{background:var(--hover);color:var(--accent)}
.ghost-btn{appearance:none;border:0;background:transparent;color:var(--text-3);font-size:var(--fs-12);
  cursor:pointer;border-radius:6px;padding:3px 7px;display:inline-flex;align-items:center;gap:5px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:8px}
.pcard{height:max(54px,calc(var(--fs-14) * 1.5 + 22px));appearance:none;font-family:inherit;display:flex;flex-direction:row;align-items:center;
  justify-content:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--divider);
  border-radius:12px;background:var(--surface);color:var(--text);cursor:pointer;text-align:left;
  transition:border-color var(--feedback,120ms) ease-out,transform var(--feedback,120ms) ease-out}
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

.mgr-head{display:flex;align-items:center;gap:8px;margin-bottom:2px}
.mgr-count{margin-right:auto;color:var(--text-2);font-size:var(--fs-11);font-variant-numeric:tabular-nums}
.mgr-title{font-size:var(--fs-13);font-weight:600}
.done-btn{appearance:none;border:0;font-family:inherit;font-size:var(--fs-12);font-weight:500;
  color:var(--accent);background:var(--selected);padding:4px 10px;border-radius:7px;cursor:pointer}
.mgr-hint{font-size:var(--fs-11);color:var(--text-3);margin:2px 0 9px}
.mgr-list{position:relative;list-style:none;margin:0;padding:2px 2px 2px 0;flex:1;min-height:0;overflow:auto;
  display:flex;flex-direction:column;gap:6px}
.mrow{height:max(42px,calc(1.5em + 16px));display:flex;align-items:center;gap:8px;padding:7px 8px;border:1px solid var(--divider);
  border-radius:9px;background:var(--surface);font-size:var(--fs-12-5);cursor:grab;
  user-select:none;-webkit-user-select:none;touch-action:none;
  flex:0 0 auto;transition:border-color var(--feedback,120ms) ease-out}
.mrow:hover,.mrow:focus-within,.mgr-list .wds-placeholder{border-color:var(--accent)}
.mgr-list .wds-placeholder{background:var(--selected)}
.mrow:focus-within .grip,.mrow.wds-dragging .grip{color:var(--accent)}
@keyframes mgr-settle{from{background:var(--selected);border-color:var(--accent)}}
.mrow.just-moved{animation:mgr-settle var(--reorder-ms,180ms) ease-out}
.mrow .mpic,.mrow .mname{transition:opacity var(--feedback,120ms) ease-out}
.mrow .grip{display:inline-flex;align-items:center;color:var(--text-2);cursor:grab;padding:2px 0;opacity:1}
.mrow .mpic{width:24px;height:24px;border-radius:7px;background:var(--hover);color:var(--accent);
  display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;overflow:hidden}
.mrow .mpic img.ic{width:15px;height:15px}
.mrow .mname{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mrow.off{border-style:dashed}
.mrow.off .mpic,.mrow.off .mname{opacity:.58}
.mrow.off .eye{color:var(--accent);background:var(--selected)}
.eye,.done-btn{transition:background-color var(--feedback,120ms) ease-out}
.eye{appearance:none;border:0;background:transparent;color:var(--text-3);width:26px;height:26px;
  border-radius:6px;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex:0 0 auto}
.eye:hover{background:var(--hover);color:var(--text)}
.mgr-foot{padding-top:8px}
.linkbtn{appearance:none;border:0;background:transparent;font-family:inherit;font-size:var(--fs-12);
  color:var(--text-3);cursor:pointer;padding:2px 0}
.linkbtn:hover{color:var(--text);text-decoration:underline}
@media (prefers-reduced-motion:reduce){
  *{transition:none!important}
  .pcard:hover{transform:none}
  .pop.open,.pop-item.sel{animation:none}
  .mrow.just-moved{animation:none}
}
"""

_START_JS = r"""
(function () {
  'use strict';

  var entries = [], entriesByKey = new Map();
  var deferAbove = 128;
  var recentPlugins = [], recentPages = [];
  var popRequested = false;
  var query = '';
  var sel = 0;
  var hits = [];
  var options = [], activeOption = null;
  var bridge = null;
  var mgrSort = null;
  var managerDirty = true, gridDirty = true;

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
    return entriesByKey.get(key) || null;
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
    entriesByKey.clear();
    entries.forEach(function (e) { entriesByKey.set(e.key, e); });
    searchRows.clear();
    changedTiles.clear();
    managerDirty = gridDirty = true;
    renderAll();
  };

  window.__startApplyRecent = function (keys, pages) {
    recentPlugins = keys;
    recentPages = pages;
    if (popRequested && !query.trim()) renderPop();
  };

  window.__startApplyTheme = function (css, dark) {
    searchRows.clear();
    resultWindow = null;
    resultStep = 0;
    var style = $('theme');
    if (style) style.textContent = css;
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    fillCatalogView();
    if (popRequested) {
      if ($('popResults')) $('popResults').style.maxHeight = '';
      renderPop();
    }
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

  function tileContent(e) {
    return '<span class="pic">' + iconHtml(e) + '</span><span class="pname">' + esc(e.title) + '</span>';
  }

  function tileHtml(e, defer) {
    var title = esc(e.title);
    return '<button type="button" class="pcard" data-key="' + esc(e.key) + '" title="打开 ' + title +
      '" aria-label="' + title + '">' + (defer ? '' : tileContent(e)) + '</button>';
  }

  // 两个视图保留完整的滚动范围和 Tab 顺序。点击、拖动期间都按稳定键取内容。
  function fillEntry(node, managing) {
    if (!node || node.firstElementChild) return;
    var entry = findEntry(node.getAttribute('data-key'));
    if (!entry) return;
    node.innerHTML = managing ? managerContent(entry) : tileContent(entry);
    if (managing) {
      node.removeAttribute('tabindex');
      node.removeAttribute('aria-label');
    }
  }

  function fillCatalogView() {
    if (entries.length <= deferAbove) return;
    var managing = $('app').classList.contains('managing');
    var list = $(managing ? 'mgrList' : 'grid');
    var first = list.firstElementChild;
    if (!first) return;
    var rect = first.getBoundingClientRect();
    if (!rect.height || !rect.width) return;
    // 工作台随宽度换列，大字号时两种卡片都可能长高。一次测量后批量填入。
    var step = rect.height + (managing ? 6 : 8);
    var columns = managing ? 1 : Math.max(1, Math.round((list.clientWidth + 8) / (rect.width + 8)));
    var top = managing ? list.scrollTop : -rect.top;
    var bottom = top + (managing ? list.clientHeight : window.innerHeight);
    var start = Math.max(0, Math.floor(top / step) - 5) * columns;
    var end = Math.min(list.children.length, (Math.ceil(bottom / step) + 5) * columns);
    for (var i = start; i < end; i++) fillEntry(list.children[i], managing);
  }

  // 宿主替换清单时一次性重建。管理页内的隐藏、恢复和排序只改动对应的卡片。
  var tiles = new Map(), changedTiles = new Set();
  function updateEmpty(hasVisible) {
    $('empty').style.display = hasVisible ? 'none' : 'block';
    if (hasVisible) return;
    $('emptyLabel').textContent = entries.length ? '插件已全部隐藏' : '还没有可用的插件';
    $('showHidden').hidden = !entries.length;
  }

  function renderGrid() {
    if (!gridDirty) {
      if (changedTiles.size) syncTiles();
      fillCatalogView();
      return;
    }
    gridDirty = false;
    var grid = $('grid'), items = entries.filter(function (e) { return !e.hidden; });
    // 窄屏 auto-fill 最多三列，较宽时为两列。首屏不依赖同步布局读数。
    var initial = entries.length <= deferAbove ? items.length : (Math.ceil(window.innerHeight / 62) + 5) * 3;
    grid.innerHTML = items.map(function (e, i) { return tileHtml(e, i >= initial); }).join('');
    tiles.clear();
    items.forEach(function (entry, i) { tiles.set(entry, grid.children[i]); });
    updateEmpty(items.length);
    if (items.length > initial && $('view').scrollTop) fillCatalogView();
  }

  // 管理期间只更新可见列表和偏好。返回时逆序合并同一项的多次改动，
  // 后一张可见卡已就位，即使连续移动、隐藏和恢复也能作为插入锚点。
  function syncTiles() {
    var grid = $('grid'), next = null;
    for (var i = entries.length - 1; i >= 0; i--) {
      var entry = entries[i], tile = tiles.get(entry);
      if (changedTiles.has(entry)) {
        if (entry.hidden) {
          if (tile && tile.parentNode) tile.remove();
        } else {
          if (!tile) {
            var tmp = document.createElement('div');
            tmp.innerHTML = tileHtml(entry);
            tile = tmp.firstElementChild;
            tiles.set(entry, tile);
          }
          if (tile.parentNode !== grid || tile.nextElementSibling !== next) grid.insertBefore(tile, next);
        }
      }
      if (!entry.hidden) next = tile;
    }
    changedTiles.clear();
    updateEmpty(next);
  }

  function updateCount() {
    var shown = entries.filter(function (e) { return !e.hidden; }).length;
    $('mgrCount').textContent = '已显示 ' + shown + ' / ' + entries.length;
  }

  function eyeLabel(e) { return (e.hidden ? '显示' : '隐藏') + '「' + e.title + '」'; }

  // 拖动排序依赖真实兄弟节点。长目录保留每行的高度、顺序和 Tab 停靠点，
  // 只在接近视口时解析图标和操作按钮，已显示的行继续复用。
  function managerContent(e) {
    var label = esc(eyeLabel(e));
    return '<span class="grip">' + window.WebDragSort.gripHtml + '</span>' +
      '<span class="mpic">' + iconHtml(e) + '</span>' +
      '<span class="mname">' + esc(e.title) + '</span>' +
      '<button type="button" class="eye" aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown" data-eye="' +
        esc(e.key) + '" title="' + label + '" aria-label="' + label + '">' +
        (e.hidden ? ICON_EYE_OFF : ICON_EYE) + '</button>';
  }

  function renderManager() {
    if (!managerDirty) { fillCatalogView(); return; }
    managerDirty = false;
    updateCount();
    if (mgrSort && mgrSort.isDragging()) mgrSort.cancel();
    var list = $('mgrList');
    var initial = entries.length <= deferAbove ? entries.length : Math.ceil(window.innerHeight / 48) + 5;
    list.innerHTML = entries.map(function (e, i) {
      var start = '<li class="mrow' + (e.hidden ? ' off' : '') + '" data-key="' + esc(e.key) + '"';
      if (i >= initial) return start + ' tabindex="0" aria-label="' + esc(eyeLabel(e)) + '"></li>';
      return start + '>' + managerContent(e) + '</li>';
    }).join('');
    if (entries.length > initial && list.scrollTop) fillCatalogView();
  }

  function matchEntries() {
    var q = query.trim().toLowerCase();
    if (!q) return [];
    var words = q.split(/\s+/);
    return entries.filter(function (e) {
      if (e.hidden) return false;
      var text = String(e.title || '').toLowerCase();
      var id = String(e.id || '').toLowerCase();
      return words.every(function (word) {
        return text.indexOf(word) !== -1 || id.indexOf(word) !== -1;
      });
    });
  }

  function popIcon(e) {
    if (!e.hasIcon) {
      return '<span style="font-size:var(--fs-11);font-weight:600">' + esc(String(e.title || '?').charAt(0)) + '</span>';
    }
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    var src = dark ? (e.dark || e.light) : (e.light || e.dark);
    var iconClass = dark && e.invert ? 'ic d invert' : 'ic';
    return '<img class="' + iconClass + '" src="' + esc(src || '') + '" alt="">';
  }

  function hitHtml(e, index) {
    var web = !!e.host;
    return '<button type="button" class="pop-item" role="option" tabindex="-1" id="hit-' + index +
      '" data-pick="' + index + '" title="' + esc(e.title) + '">' +
      '<span class="pop-ic">' + (web ? ICON_GLOBE : popIcon(e)) + '</span>' +
      '<span>' + esc(e.title) + '</span>' +
      (web ? '<span class="pop-sub">' + esc(e.host) + '</span>' : '') + '</button>';
  }

  function recentHtml() {
    var html = '<div class="pop-results" id="popResults">';
    if (recentPages.length) {
      html += '<div class="pop-label">最近访问</div>' + recentPages.map(hitHtml).join('');
    }
    if (hits.length > recentPages.length) {
      if (recentPages.length) html += '<div class="pop-divider"></div>';
      html += '<div class="pop-label">最近使用的插件</div>';
      for (var i = recentPages.length; i < hits.length; i++) html += hitHtml(hits[i], i);
    }
    return html + '</div>';
  }

  // 仅本次下拉中复用条目。清单、主题切换和收起都会释放旧图标。
  var searchRows = new Map(), maxSearchRows = 256;
  function resultRow(i) {
    var entry = hits[i], row = searchRows.get(entry);
    if (!row) {
      var tmp = document.createElement('div');
      tmp.innerHTML = hitHtml(entry, i);
      row = tmp.firstElementChild;
      if (searchRows.size >= maxSearchRows) searchRows.clear();
      searchRows.set(entry, row);
    } else if (row.id !== 'hit-' + i) {
      row.id = 'hit-' + i;
      row.setAttribute('data-pick', i);
    }
    return row;
  }

  // 大目录仅挂载可视行、上下缓冲和键盘目标。网页搜索始终在滚动区域外。
  var resultWindow = null, resultStep = 0;

  function mountResults(target) {
    var state = resultWindow;
    if (!state) return;
    var list = state.list, step = state.step;
    // 新输入定位到首行。大目录一定铺满 fitPopup 写入的高度，先挂行再复位滚动，
    // 避免在替换轨道和创建行之间强制同步排版。
    var top = target === 0 ? 0 : list.scrollTop;
    var height = parseFloat(list.style.maxHeight) || list.clientHeight;
    if (target != null && target < hits.length) {
      var y = target * step;
      if (y < top) top = list.scrollTop = y;
      else if (y + step > top + height) top = list.scrollTop = y + step - height;
    }
    var start = Math.max(0, Math.floor(top / step) - 4);
    var end = Math.min(hits.length, Math.ceil((top + height) / step) + 4);
    var keep = target == null ? sel : target;
    state.rows.forEach(function (row, i) {
      if (i === keep || (i >= start && i < end)) return;
      row.remove();
      state.rows.delete(i);
      options[i] = null;
    });
    function mount(i) {
      if (i >= hits.length || options[i]) return;
      var row = resultRow(i);
      row.style.top = (i * step) + 'px';
      row.style.height = step + 'px';
      row.setAttribute('aria-posinset', i + 1);
      row.setAttribute('aria-setsize', options.length);
      state.track.appendChild(row);
      state.rows.set(i, row);
      options[i] = row;
    }
    for (var i = start; i < end; i++) mount(i);
    mount(keep);
  }

  function renderSearch(pop, q) {
    if (!pop.classList.contains('searching')) {
      pop.className = 'pop open searching';
      pop.innerHTML = '<div id="pluginHits"><div class="pop-label">插件<span id="hitMeter"><span id="hitPosition"></span><span id="hitCount"></span></span></div>' +
        '<div class="pop-results" id="popResults"></div><div class="pop-divider"></div></div>' +
        '<div class="pop-label">网页</div>' +
        '<button type="button" class="pop-item" role="option" tabindex="-1">' +
        '<span class="pop-ic">' + ICON_GLOBE + '</span><span id="searchText"></span></button>' + FOOT;
    }
    var text = $('searchText'), web = text.parentNode, list = $('popResults');
    text.textContent = '在浏览器中搜索“' + q + '”';
    if (web.id !== 'hit-' + hits.length) {
      web.id = 'hit-' + hits.length;
      web.setAttribute('data-pick', hits.length);
      web.setAttribute('aria-posinset', hits.length + 1);
      web.setAttribute('aria-setsize', hits.length + 1);
      $('pluginHits').hidden = !hits.length;
      $('hitCount').textContent = hits.length;
      $('hitPosition').textContent = '';
      $('hitMeter').style.removeProperty('--progress');
      // 结果区最高 360 px，每行至少 28 px。长列表且宽度足够时再展示翻页提示。
      pop.classList.toggle('paged', hits.length > 12);
    }
    // 连续输入同一批插件共有的前缀时，仅更新网页搜索文案和键盘目标。
    var previous = resultWindow;
    if (previous && previous.items.length === hits.length &&
        hits.every(function (entry, i) { return entry === previous.items[i]; })) return previous.slots;
    // 复用跨阈值的插件行，先断开旧轨道，避免缓存一行就连带保留整组。
    if (previous) previous.track.replaceChildren();
    resultWindow = null;
    list.onscroll = null;
    if (hits.length > 128) {
      var track = document.createElement('div');
      track.className = 'result-track';
      if (!resultStep) {
        // 网页入口和插件使用同一行样式，按实际字号取整。筛选跨过阈值时保持行距。
        resultStep = Math.max(28, Math.ceil(web.getBoundingClientRect().height));
      }
      track.style.height = (hits.length * resultStep) + 'px';
      list.replaceChildren(track);
      var slots = new Array(hits.length + 1);
      slots[hits.length] = web;
      resultWindow = {list:list, track:track, step:resultStep, rows:new Map(), items:hits, slots:slots};
      list.onscroll = function () { if (resultWindow && resultWindow.list === list) mountResults(); };
      return slots;
    }
    var missing = hits.filter(function (entry) { return !searchRows.has(entry); });
    if (searchRows.size + missing.length > maxSearchRows) {
      searchRows.clear();
      missing = hits;
    }
    if (missing.length) {
      var tmp = document.createElement('div');
      tmp.innerHTML = missing.map(hitHtml).join('');
      missing.forEach(function (entry, i) { searchRows.set(entry, tmp.children[i]); });
    }
    var rows = hits.map(function (entry, i) {
      var row = resultRow(i);
      if (row.hasAttribute('aria-posinset')) {
        row.style.top = row.style.height = '';
        row.removeAttribute('aria-posinset');
        row.removeAttribute('aria-setsize');
      }
      return row;
    });
    if (rows.length !== list.children.length || rows.some(function (r,i) { return r !== list.children[i]; })) {
      list.replaceChildren.apply(list, rows);
    }
    return rows.concat(web);
  }

  var FOOT = '<div class="pop-foot">↑↓ 选择 · <span class="page-keys">PgUp / PgDn 翻页 · </span>↵ 打开 · Esc 关闭</div>';

  // 只在展开或几何变化时测量。标题、网页操作和键盘提示留在结果滚动区之外。
  function fitPopup() {
    var pop = $('pop'), list = $('popResults');
    if (!list) return;
    if (!hits.length) { list.style.maxHeight = ''; return; }
    var bounds = pop.getBoundingClientRect(), reserved = bounds.height - list.getBoundingClientRect().height;
    var available = Math.min(360, Math.floor(window.innerHeight - bounds.top - reserved - 8));
    // 插件列表等高，按整行收口，避免最后一行只露出半截字。推荐列表含分组标题。
    if (pop.classList.contains('searching')) {
      var step = resultWindow ? resultWindow.step : list.firstElementChild.getBoundingClientRect().height;
      available = Math.min(available, window.innerHeight * 0.4);
      if (step > 0) available = Math.max(1, Math.floor(available / step)) * step;
    }
    list.style.maxHeight = Math.max(1, available) + 'px';
  }

  function renderPop() {
    var pop = $('pop'), q = query.trim();
    // 清单热更新跟随已选条目。空输入没有「网页搜索」兜底项。
    var previous = hits[sel], web = options.length && sel === hits.length;
    if (q) {
      hits = matchEntries();
    } else {
      var plugins = recentPlugins.map(findEntry).filter(function (e) { return e && !e.hidden; });
      hits = recentPages.concat(plugins.slice(0, 3));
      if (!hits.length) { hidePop(true); return; }
    }
    if (previous) sel = Math.max(0, hits.findIndex(function (e) { return e.key === previous.key; }));
    else if (web) sel = hits.length;
    if (q) {
      options = renderSearch(pop, q);
    } else {
      resultWindow = null;
      searchRows.clear();
      pop.innerHTML = recentHtml() + FOOT;
      pop.className = 'pop open recents';
      options = pop.querySelectorAll('.pop-item');
    }
    $('q').setAttribute('aria-expanded', 'true');
    if (hits.length && !$('popResults').style.maxHeight) fitPopup();
    selectHit(sel);
  }

  // 搜索结果变化后才重建列表。方向键只移动当前项，并且只滚动弹层。
  function selectHit(index) {
    if (resultWindow) mountResults(index);
    var row = options[index];
    if (!row) return;
    // 先读几何再写选中样式，避免每次按键在样式更新后强制排版。
    // 字号缩放会产生小数行高。用真实边界计算溢出，防止整数 offsetHeight 截掉最后一行。
    if (!resultWindow && index < hits.length) {
      var list = $('popResults');
      if (index === 0) list.scrollTop = 0;
      else {
        var rect = row.getBoundingClientRect(), view = list.getBoundingClientRect();
        if (rect.top < view.top) list.scrollTop -= Math.ceil(view.top - rect.top);
        else if (rect.bottom > view.bottom) list.scrollTop += Math.ceil(rect.bottom - view.bottom);
      }
    }
    // 连续输入时同一行可能换了序号。只更新指向，不重播选中动效。
    if (activeOption !== row) {
      if (activeOption) {
        activeOption.classList.remove('sel');
        activeOption.setAttribute('aria-selected', 'false');
      }
      activeOption = row;
      row.classList.add('sel');
      row.setAttribute('aria-selected', 'true');
    }
    sel = index;
    if (hits.length > 1 && $('hitPosition')) {
      var position = index < hits.length ? (index + 1) + ' / ' : '';
      if ($('hitPosition').textContent !== position) $('hitPosition').textContent = position;
      $('hitMeter').style.setProperty('--progress', position ? (index + 1) / hits.length : 0);
    }
    var input = $('q');
    if (input.getAttribute('aria-activedescendant') !== row.id) input.setAttribute('aria-activedescendant', row.id);
    if (resultWindow && index === 0) resultWindow.list.scrollTop = 0;
  }

  function renderAll() {
    if ($('app').classList.contains('managing')) { renderManager(); return; }
    renderGrid();
    if (popRequested) {
      if ($('popResults')) $('popResults').style.maxHeight = '';
      renderPop();
    }
  }

  // ── 交互 ──

  function hidePop(waiting) {
    // 历史异步返回前可能没有任何推荐。失焦或 Esc 后的迟到结果不能重新展开。
    searchRows.clear();
    resultWindow = null;
    activeOption = null;
    popRequested = waiting === true;
    sel = 0;
    hits = [];
    options = [];
    $('q').setAttribute('aria-expanded', 'false');
    $('q').removeAttribute('aria-activedescendant');
    $('pop').className = 'pop';
    $('pop').replaceChildren();
  }

  function setQuery(value) {
    query = value;
    $('shortcut').hidden = !!value;
    $('clearSearch').hidden = !value;
  }

  function closePop() {
    setQuery('');
    $('q').value = '';
    hidePop();
  }

  function openEntry(e) {
    send({ type: 'open', kind: e.kind, id: e.id });
  }

  function pick(idx) {
    if (idx < hits.length) {
      if (hits[idx].host) send({ type: 'recentWeb', key: hits[idx].key });
      else openEntry(hits[idx]);
      hidePop();
      return;
    }
    var q = query.trim();
    if (q) send({ type: 'webSearch', query: q });
    closePop();
  }

  function bind() {
    var input = $('q');
    function requestPop() {
      if (popRequested || document.activeElement !== input) return;
      popRequested = true;
      renderPop();
    }
    var composing = false;
    function setComposing(value) {
      composing = value;
      input.parentNode.classList.toggle('composing', value);
    }
    function applyQuery() {
      if (query === input.value && popRequested) return;
      setQuery(input.value);
      sel = 0;
      hits = [];
      options = [];
      if (document.activeElement === input) {
        popRequested = true;
        renderPop();
      }
    }
    // 部分输入法的方向键和 Enter 未标记 isComposing。候选确认前保留结果与滚动位置。
    input.addEventListener('compositionstart', function () { setComposing(true); });
    input.addEventListener('compositionend', function () {
      setComposing(false);
      if (query !== input.value) applyQuery();
    });
    input.addEventListener('input', function (ev) {
      if (!composing && !ev.isComposing) applyQuery();
    });
    $('clearSearch').addEventListener('mousedown', function (ev) { ev.preventDefault(); });
    $('clearSearch').addEventListener('click', function () {
      closePop();
      input.focus();
      requestPop();
    });
    input.addEventListener('focus', requestPop);
    input.addEventListener('click', requestPop);
    input.addEventListener('blur', function () {
      if (composing) setComposing(false);
      hidePop();
    });
    window.addEventListener('blur', function () { hidePop(); });
    window.addEventListener('resize', function () {
      fillCatalogView();
      if (!$('pop').classList.contains('open')) return;
      fitPopup();
      selectHit(sel);
    });
    input.addEventListener('keydown', function (ev) {
      if (composing || ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === 'Escape') {
        ev.preventDefault(); closePop(); return;
      }
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || (ev.key === 'Enter' && query.trim())) requestPop();
      if (!options.length) return;
      if ((ev.key === 'PageDown' || ev.key === 'PageUp') && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey) {
        ev.preventDefault();
        if (!hits.length) return;
        var list = $('popResults');
        var size = resultWindow ? resultWindow.step : options[0].offsetHeight;
        var count = Math.max(1, Math.floor(list.clientHeight / Math.max(1, size)));
        selectHit(Math.max(0, Math.min(options.length - 1, sel + (ev.key === 'PageDown' ? count : -count))));
      } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        var step = ev.key === 'ArrowDown' ? 1 : -1;
        selectHit((sel + step + options.length) % options.length);
      } else if (ev.key === 'Enter') {
        ev.preventDefault(); pick(sel);
      }
    });

    $('pop').addEventListener('mousedown', function (ev) {
      if (ev.target.closest && ev.target.closest('.pop-item')) ev.preventDefault();
    });
    $('pop').addEventListener('click', function (ev) {
      var item = ev.target.closest ? ev.target.closest('.pop-item') : null;
      if (item) pick(Number(item.getAttribute('data-pick')));
    });

    document.addEventListener('mousedown', function (ev) {
      var wrap = document.querySelector('.search-wrap');
      if (wrap && wrap.contains(ev.target)) return;
      if (popRequested) hidePop();
    });

    var grid = $('grid');
    $('view').addEventListener('scroll', fillCatalogView, {passive:true});
    grid.addEventListener('focus', function (ev) { fillEntry(ev.target, false); }, true);
    var press = null, holdTimer = 0, dragged = null;
    function cancelHold() {
      clearTimeout(holdTimer);
      holdTimer = 0;
      press = null;
    }
    function beginDrag() {
      var start = press;
      cancelHold();
      if (!start || !grid.contains(start.button)) return;
      dragged = start.button;
      send({ type: 'drag', key: start.button.getAttribute('data-key') });
    }
    grid.addEventListener('mousedown', function (ev) {
      if (ev.button !== 0) return;
      cancelHold();
      dragged = null;
      var btn = ev.target.closest ? ev.target.closest('.pcard') : null;
      if (!btn) return;
      press = {button: btn, x: ev.clientX, y: ev.clientY};
      holdTimer = setTimeout(beginDrag, 400);
    });
    document.addEventListener('mousemove', function (ev) {
      if (!press) return;
      if (!(ev.buttons & 1)) cancelHold();
      else if (Math.abs(ev.clientX - press.x) + Math.abs(ev.clientY - press.y) > 8) beginDrag();
    });
    document.addEventListener('mouseup', cancelHold);
    window.addEventListener('blur', cancelHold);
    grid.addEventListener('wheel', cancelHold);
    grid.addEventListener('dragstart', function (ev) {
      ev.preventDefault();
      beginDrag();
    });
    grid.addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('.pcard') : null;
      if (!btn || (ev.detail !== 0 && btn === dragged)) return;
      var e = findEntry(btn.getAttribute('data-key'));
      if (e) openEntry(e);
    });

    $('showHidden').addEventListener('click', function () { $('manageBtn').click(); });
    $('manageBtn').addEventListener('click', function () {
      closePop();
      $('app').classList.add('managing');
      renderManager();
      $('mgrDone').focus();
    });
    $('mgrDone').addEventListener('click', function () {
      if (mgrSort && mgrSort.isDragging()) mgrSort.finish();
      $('app').classList.remove('managing');
      renderAll();
      $('manageBtn').focus();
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
      if (!gridDirty) changedTiles.add(e);
      eye.closest('.mrow').classList.toggle('off', e.hidden);
      eye.title = eyeLabel(e);
      eye.setAttribute('aria-label', eye.title);
      eye.innerHTML = e.hidden ? ICON_EYE_OFF : ICON_EYE;
      updateCount();
      savePrefs();
    });

    var managerList = $('mgrList');
    managerList.addEventListener('scroll', fillCatalogView, {passive:true});
    managerList.addEventListener('focus', function (ev) {
      var row = ev.target;
      if (row.parentNode !== managerList || row.tabIndex !== 0) return;
      fillEntry(row, true);
      var eye = row.querySelector('.eye');
      if (eye) eye.focus();
    }, true);
    function moved(row, from, to) {
      var entry = entries.splice(from, 1)[0];
      entries.splice(to, 0, entry);
      if (!gridDirty) changedTiles.add(entry);
      savePrefs();
      row.classList.add('just-moved');
    }
    managerList.addEventListener('animationend', function (ev) {
      if (ev.animationName === 'mgr-settle') ev.target.classList.remove('just-moved');
    });
    managerList.addEventListener('keydown', function (ev) {
      if (!ev.altKey || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.isComposing ||
          (ev.key !== 'ArrowUp' && ev.key !== 'ArrowDown') || mgrSort.isDragging()) return;
      var row = ev.target.closest('.mrow');
      if (!row) return;
      ev.preventDefault();
      var from = Array.prototype.indexOf.call(managerList.children, row);
      var to = from + (ev.key === 'ArrowUp' ? -1 : 1);
      var other = managerList.children[to];
      if (!other) return;
      // 只挪邻行，正在操作的按钮留在原文档里，焦点和读屏上下文均可延续。
      managerList.insertBefore(other, to < from ? row.nextSibling : row);
      moved(row, from, to);
      var top = row.offsetTop, bottom = top + row.offsetHeight;
      if (top < managerList.scrollTop) managerList.scrollTop = top;
      else if (bottom > managerList.scrollTop + managerList.clientHeight)
        managerList.scrollTop = bottom - managerList.clientHeight;
    });

    mgrSort = window.WebDragSort.attach(managerList, {
      itemSelector: '.mrow',
      ignoreSelector: '[data-eye]',
      edgeScroll: true,
      uniformRows: true,
      onReorder: function (info) { moved(info.row, info.from, info.to); },
    });

    document.addEventListener('keydown', function (ev) {
      if ($('app').classList.contains('managing')) {
        if (ev.key === 'Escape' && !ev.isComposing) {
          ev.preventDefault();
          if (mgrSort && mgrSort.isDragging()) mgrSort.cancel();
          else $('mgrDone').click();
        }
        return;
      }
      if (composing || ev.isComposing || ev.keyCode === 229) return;
      if ((ev.ctrlKey || ev.metaKey) && String(ev.key || '').toLowerCase() === 'k') {
        ev.preventDefault();
        input.focus();
        input.select();
        requestPop();
      }
    });
  }

  bind();
})();
"""


def build_document(theme_css: str, dark: bool) -> str:
    """组装开始页文档（内联样式/脚本，主题变量由宿主注入）"""
    font_css = ""
    try:
        from ..utils.appearance import get_font_family_css

        font_css = get_font_family_css()
    except Exception:  # noqa: BLE001
        font_css = ""
    return (
        '<!DOCTYPE html>\n<html lang="zh-CN" data-theme="' + ("dark" if dark else "light") + '">\n<head>\n'
        '<meta charset="utf-8">\n'
        + _CSP + "\n"
        + '<style id="theme">' + theme_css + "</style>\n"
        + "<style>body{" + font_css + "}" + _START_CSS + DRAG_SORT_STYLE + "</style>\n"
        + "</head>\n<body>\n"
        + (_START_HTML.replace("Ctrl K", "⌘ K") if sys.platform == "darwin" else _START_HTML)
        + '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>\n'
        + "<script>" + DRAG_SORT_SCRIPT + "</script>\n"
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
        pluginDragRequested(kind, id, point)：按住插件卡后起拖
        pluginRequested(kind, id)：点击插件卡片或搜索选中的插件
        webSearchRequested(query)：网页搜索词或用户选中的历史网址
        prefsChanged(order, hidden)：管理视图改动排序/隐藏
        prefsResetRequested()：恢复默认
    """

    pluginRequested = pyqtSignal(str, str)
    pluginDragRequested = pyqtSignal(str, str, object)
    webSearchRequested = pyqtSignal(str)
    prefsChanged = pyqtSignal(list, list)
    prefsResetRequested = pyqtSignal()
    entriesRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._view = None
        self._channel = None
        self._bridge: _StartBridge | None = None
        self._ready = False
        self._entries: List[Dict[str, Any]] = []
        self._entries_pending = False
        self._recent_plugins: list[str] = []
        self._web_pages: list[dict[str, str]] = []
        self._history_request: object | None = None
        self._history_version = 0
        self._recent_dirty = False
        self._theme_css, self._dark = theme_snapshot()
        self._theme_dirty = self._entries_dirty = True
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

    def defer_entries_if_hidden(self) -> bool:
        """尚无文档的隐藏页只记一次失效。已有文档继续同步，保留原来的交互状态。"""
        if self._view is not None or self.isVisible():
            return False
        self._entries_pending = True
        return True

    def set_entries(self, entries: List[Dict[str, Any]]) -> None:
        """更新插件条目（顺序即网格/管理视图的显示顺序）"""
        self._entries_pending = False
        if self._entries == entries:
            return
        self._entries = [dict(e) for e in (entries or [])]
        self._entries_dirty = True
        self.refresh_data()

    def refresh_theme(self) -> None:
        """主题切换：重新取主题令牌并刷到页面（不重建文档）"""
        theme = theme_snapshot()
        if theme == (self._theme_css, self._dark):
            return
        self._theme_css, self._dark = theme
        self._theme_dirty = True
        self._schedule_push()

    # 面板切页/刷新沿用的通用协议名
    def refresh_data(self) -> None:
        if self.isVisible():
            keys = _recent_plugins()
            if keys != self._recent_plugins:
                self._recent_plugins = keys
                self._recent_dirty = True
            self._refresh_web_pages()
        self._schedule_push()

    def _refresh_web_pages(self) -> None:
        """浏览器按需异步提供历史。开始页本身不读取插件数据库。"""
        from ..ui_plugin_registry import UIPluginRegistry

        browser = UIPluginRegistry.get_instance().get_floating_cards().get("browser")
        load = (getattr(browser, "metadata", None) or {}).get("recent_web_pages")
        if not callable(load) or not any(e["key"] == "card:browser" and not e.get("hidden") for e in self._entries):
            self._history_request = None
            self._set_web_pages([])
            return
        if self._history_request is not None:
            return
        request = self._history_request = object()

        def received(rows):
            if self._history_request is request:
                self._history_request = None
                self._set_web_pages(_web_suggestions(rows))

        try:
            load(self, received)
        except Exception as exc:
            logger.warning(f"[WorkbenchStartPage] 读取浏览历史失败: {exc}")
            received([])

    def _set_web_pages(self, pages: list[dict[str, str]]) -> None:
        if self._web_pages == pages:
            return
        self._web_pages = pages
        self._history_version += 1
        self._recent_dirty = True
        self._schedule_push()

    # ── WebView 生命周期（懒创建：工作台没有展开过时不创建 Servo 视图）──

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._idle_release_timer.stop()
        if self._entries_pending:
            # 首次文档创建之前同步整批图标，避免显示空网格或闪烁。
            self.entriesRequested.emit()
        self._ensure_view()
        self.refresh_data()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        super().hideEvent(event)
        self._history_request = None
        self._set_web_pages([])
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

            from .plugin_webview import WebView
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
        if not (self._theme_dirty or self._entries_dirty or self._recent_dirty):
            return
        self._push_pending = True
        QTimer.singleShot(0, self._flush_push)

    def _flush_push(self) -> None:
        self._push_pending = False
        if not self._ready:
            return
        scripts = []
        if self._theme_dirty:
            scripts.append(f"window.__startApplyTheme({json.dumps(self._theme_css)}, {json.dumps(self._dark)});")
        if self._entries_dirty:
            state = json.dumps({"entries": self._entries}, ensure_ascii=False)
            scripts.append(f"window.__startApplyState({json.dumps(state)});")
        if self._recent_dirty:
            # 只传标题、站点与当前快照的键。完整 URL 不进入文档，也不接受 JS 自报的历史地址。
            pages = [
                {"key": f"web:{self._history_version}:{i}", "title": page["title"], "host": page["host"]}
                for i, page in enumerate(self._web_pages)
            ]
            scripts.append(f"window.__startApplyRecent({json.dumps(self._recent_plugins)}, {json.dumps(pages)});")
        self._theme_dirty = self._entries_dirty = self._recent_dirty = False
        self._run_js("".join(scripts))

    # ── JS 回调 ──

    def _on_bridge_ready(self) -> None:
        # 隐藏超时后创建的是全新文档，需要重新发送完整快照。
        self._theme_dirty = self._entries_dirty = True
        self._recent_dirty = bool(self._recent_plugins or self._web_pages)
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
        if kind == "drag":
            if not self.isVisible() or not QApplication.mouseButtons() & Qt.LeftButton:
                return
            key = data.get("key")
            entry = next((e for e in self._entries if e["key"] == key and not e.get("hidden")), None)
            if entry is not None:
                self.pluginDragRequested.emit(entry["kind"], entry["id"], QCursor.pos())
            return
        if kind == "open":
            entry_kind = str(data.get("kind") or "")
            entry_id = str(data.get("id") or "")
            if entry_kind and entry_id:
                self.pluginRequested.emit(entry_kind, entry_id)
        elif kind == "recentWeb":
            for i, page in enumerate(self._web_pages):
                if data.get("key") == f"web:{self._history_version}:{i}":
                    self.webSearchRequested.emit(page["url"])
                    break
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
        # 页面已就地更新。只接受当前完整清单的排列，图标、标题和操作目标仍由宿主提供。
        # 同步回传相同清单时 set_entries 可直接返回，保留键盘焦点和拖排后的行。
        if self._ready and not self._entries_dirty:
            by_key = {entry["key"]: entry for entry in self._entries}
            if len(order) == len(by_key) and set(order) == by_key.keys():
                excluded = set(hidden)
                browser = by_key.get("card:browser")
                self._entries = [dict(by_key[key], hidden=key in excluded) for key in order]
                if browser and bool(browser.get("hidden")) != ("card:browser" in excluded) and self.isVisible():
                    self._refresh_web_pages()
        self.prefsChanged.emit(order, hidden)

    def _on_reset_prefs(self) -> None:
        self.prefsResetRequested.emit()
