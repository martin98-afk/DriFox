# -*- coding: utf-8 -*-
"""起始页工作台：搜索框 + 常用站点 + 最近访问。

为什么所有跳转都经 WebChannel 回调 Python：
Servo 宿主对非 remote 视图只放行「文档自身 URL」的导航
（native/servo-host/src/main.rs 的 request_navigation），页内 <a href>、
location.assign、element.click 触发的跨页导航一律被 deny。
实测：file 文档内 <a href="http://..."> 真实点击与脚本点击都不产生请求，
而 WebChannel 桥回调 Python 稳定可用，因此起始页只做展示与收集输入，
真正的导航由卡片调 view.setUrl 完成。

数据推送走 runJavaScript 注入，不重建文档 —— 重建会把用户已输入的搜索词清空。
"""

import json
import sys

from PyQt5.QtCore import QObject, pyqtSignal, pyqtSlot

from .theme import _hex_to_rgba

# 页面里注册的桥对象名（与注册到 QWebChannel 的 key 一致）
BRIDGE_NAME = "drifoxStart"

# 常用站点/最近访问的展示上限
MAX_TILES = 8
MAX_RECENT = 5


class StartPageBridge(QObject):
    """起始页 → Python 的单向通道：把用户想去的地址交给卡片。"""

    navigate_requested = pyqtSignal(str)

    @pyqtSlot(str)
    def go(self, text):
        text = (text or "").strip()
        if text:
            self.navigate_requested.emit(text)


def _host_of(url: str) -> str:
    """取 host 用于展示，兼容 file/about 等特殊地址。"""
    from urllib.parse import urlparse

    try:
        host = urlparse(url).netloc
    except Exception:
        host = ""
    return host[4:] if host.startswith("www.") else host


# 展示用标题的长度上限：历史里会存进带长 query 的 URL 片段，
# 不过滤会把一行撑成几百字符（实测出现过整条百度跳转链接）。
_TITLE_MAX = 80

# 内核错误页/空白页的通用标题：当作没有标题，回退到域名
_GENERIC_TITLES = ("error loading page", "网页加载失败", "about:blank")


def _title_of(item: dict, url: str) -> str:
    """取展示标题，异常值（URL 片段、超长串、跳转链接）回退到域名。"""
    raw = (item.get("title") or "").strip()
    host = _host_of(url)
    if not raw:
        return host or url
    suspicious = (
        len(raw) > _TITLE_MAX
        or "://" in raw
        or raw.startswith("http")
        or raw.count("&") > 3
        or raw.count("=") > 3
        or raw.lower() in _GENERIC_TITLES
    )
    return (host or raw) if suspicious else raw


def _payload(bookmarks, history) -> str:
    """组装注入脚本的 JSON：站点条目与最近访问。"""
    tiles = []
    seen = set()
    for item in bookmarks or []:
        url = (item.get("url") or "").strip()
        if not url or url in seen or not url.startswith(("http://", "https://")):
            continue
        seen.add(url)
        tiles.append({"url": url, "title": _title_of(item, url)})
        if len(tiles) >= MAX_TILES:
            break

    # 收藏为空时用历史里访问过的站点兜底，保证首屏不是空的
    if not tiles:
        for item in history or []:
            url = (item.get("url") or "").strip()
            if not url or url in seen or not url.startswith(("http://", "https://")):
                continue
            seen.add(url)
            tiles.append({"url": url, "title": _title_of(item, url)})
            if len(tiles) >= MAX_TILES:
                break

    recent = []
    seen_hosts = set()
    for item in history or []:
        url = (item.get("url") or "").strip()
        if not url or not url.startswith(("http://", "https://")):
            continue
        # 同一站点的不同页面标题往往相同，重复五行一模一样很吵；按站点只留最新一条
        host_key = _host_of(url) or url
        if host_key in seen_hosts:
            continue
        seen_hosts.add(host_key)
        recent.append(
            {
                "url": url,
                "title": _title_of(item, url),
                "host": _host_of(url),
            }
        )
        if len(recent) >= MAX_RECENT:
            break

    return json.dumps({"tiles": tiles, "recent": recent}, ensure_ascii=False)


def render_script(bookmarks, history) -> str:
    """推送数据到已渲染的起始页；页面未就绪或无该函数时静默忽略。"""
    return f"window.drifoxRender && window.drifoxRender({_payload(bookmarks, history)});"


def build_start_page_html(c: dict) -> str:
    """起始页 HTML：主题色以 CSS 变量注入，布局按工作台组织。"""
    ff = c["ff"].replace("'", "\\'")
    fs = c["fs"]
    accent = c["accent"]
    surface = c["surface"]
    raised = c["raised"]
    text = c["text"]
    secondary = c["secondary"]
    muted = c["muted"]
    border = c["border"]
    hover = c["hover"]
    focus = c["focus_border"]
    accent_soft = _hex_to_rgba(accent, 0.16)
    accent_line = _hex_to_rgba(accent, 0.38)
    # 快捷键提示按平台显示：mac 是 ⌘，其他是 Ctrl
    mod_key = "⌘" if sys.platform == "darwin" else "Ctrl"
    mod_sep = "" if sys.platform == "darwin" else "+"

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>新标签页</title>
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
<style>
:root {{
  --surface: {surface};
  --raised: {raised};
  --text: {text};
  --secondary: {secondary};
  --muted: {muted};
  --border: {border};
  --hover: {hover};
  --accent: {accent};
  --focus: {focus};
  --accent-soft: {accent_soft};
  --accent-line: {accent_line};
}}
html, body {{
  margin: 0; height: 100%;
  background: var(--surface); color: var(--text);
  font-family: '{ff}', 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', sans-serif;
  font-size: {fs}px;
  -webkit-font-smoothing: antialiased;
}}
body {{ display: flex; justify-content: center; overflow-y: auto; overflow-x: hidden; }}
.wb {{
  width: 100%; max-width: 520px; min-width: 0;
  padding: 7vh 32px 40px;
  box-sizing: border-box;
  display: flex; flex-direction: column; gap: 24px;
}}
.brand {{ font-size: {fs + 9}px; font-weight: 300; letter-spacing: .2px; }}
.brand b {{ font-weight: 600; color: var(--accent); }}

.search {{
  display: flex; align-items: center; gap: 10px;
  height: 46px; padding: 0 8px 0 14px;
  border-radius: 12px; border: 1px solid var(--border);
  background: var(--raised);
  transition: border-color .16s ease, box-shadow .16s ease;
}}
.search:focus-within {{
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}}
.search svg {{ flex: none; opacity: .55; }}
.search input {{
  flex: 1; min-width: 0; height: 100%;
  border: none; outline: none; background: transparent;
  color: var(--text); font-size: {max(12, fs)}px; font-family: inherit;
}}
.search input::placeholder {{ color: var(--muted); }}
.search .hint {{
  flex: none; font-size: {max(10, fs - 3)}px; color: var(--muted);
  border: 1px solid var(--border); border-radius: 5px;
  padding: 2px 7px; background: var(--surface);
}}

section {{ display: flex; flex-direction: column; gap: 10px; min-width: 0; }}
.label {{
  font-size: {max(10, fs - 3)}px; letter-spacing: .8px;
  color: var(--muted); text-transform: uppercase;
}}
/* minmax(0, 1fr)：1fr 的最小尺寸默认是 auto，会被 nowrap 的站点名撑开，
   进而撑破 .wb 产生横向滚动条。显式设为 0 才能正常收缩。 */
.tiles {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }}
/* 卡片拖窄时降列数：4 列在 <460px 会把站点名挤成省略号 */
@media (max-width: 460px) {{
  .tiles {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
}}
@media (max-width: 340px) {{
  .tiles {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
}}
.tile {{
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 8px; height: 84px; padding: 8px 6px; box-sizing: border-box;
  border-radius: 10px; border: 1px solid var(--border);
  background: var(--raised); color: var(--secondary);
  font-size: {max(10, fs - 2)}px; cursor: pointer;
  transition: border-color .14s ease, color .14s ease, background .14s ease;
}}
.tile:hover {{ border-color: var(--accent-line); color: var(--text); background: var(--hover); }}
.tile:focus-visible, .row:focus-visible {{
  outline: 2px solid var(--accent); outline-offset: 2px;
}}
.tile .name {{
  width: 100%; text-align: center; line-height: 1.35;
  overflow: hidden; display: -webkit-box;
  -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  word-break: break-word;
}}
.avatar {{
  width: 24px; height: 24px; border-radius: 7px; flex: none;
  display: flex; align-items: center; justify-content: center;
  font-size: 12px; font-weight: 700; color: #fff;
}}

.recent {{ display: flex; flex-direction: column; gap: 2px; min-width: 0; }}
.row {{
  display: flex; align-items: center; gap: 10px; min-width: 0;
  height: 32px; padding: 0 9px; border-radius: 8px;
  color: var(--secondary); cursor: pointer;
}}
.row:hover {{ background: var(--hover); color: var(--text); }}
.row .avatar {{ width: 17px; height: 17px; border-radius: 5px; font-size: 9px; }}
.row .title {{ flex: 1 1 auto; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }}
.row .host {{
  margin-left: auto; flex: 0 6 auto; min-width: 0; max-width: 38%;
  overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
  font-size: {max(10, fs - 3)}px; color: var(--muted);
}}
/* 窄宽度下域名整段让位，优先保证标题完整（宁可右侧被挤掉也不截断描述）*/
@media (max-width: 500px) {{
  .row .host {{ display: none; }}
}}

.empty {{
  color: var(--muted); font-size: {max(10, fs - 2)}px;
  padding: 10px 12px; border: 1px dashed var(--border); border-radius: 8px;
}}
.hints {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; color: var(--muted); font-size: {max(10, fs - 3)}px; }}
.hint-group {{ display: flex; align-items: center; gap: 5px; white-space: nowrap; }}
kbd {{
  font-family: inherit; font-size: {max(9, fs - 4)}px;
  border: 1px solid var(--border); border-radius: 5px;
  padding: 2px 6px; background: var(--raised); color: var(--secondary);
}}
@media (prefers-reduced-motion: reduce) {{
  * {{ transition: none !important; }}
}}
</style></head>
<body>
<div class="wb">
  <div class="brand">DriFox <b>浏览器</b></div>

  <div class="search">
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
      <circle cx="7" cy="7" r="4.6"/><path d="M10.4 10.4 L14 14" stroke-linecap="round"/>
    </svg>
    <input id="q" placeholder="搜索或输入网址" autocomplete="off" spellcheck="false">
    <span class="hint">Enter</span>
  </div>

  <section id="tiles-sec" style="display:none">
    <div class="label">常用</div>
    <div class="tiles" id="tiles"></div>
  </section>

  <section id="recent-sec" style="display:none">
    <div class="label">最近访问</div>
    <div class="recent" id="recent"></div>
  </section>

  <div class="hints">
    <span class="hint-group"><kbd>{mod_key}</kbd>{mod_sep}<kbd>L</kbd> 聚焦地址栏</span>
    <span class="hint-group"><kbd>{mod_key}</kbd>{mod_sep}<kbd>T</kbd> 新建标签</span>
  </div>
</div>
<script>
var bridge = null;
new QWebChannel(qt.webChannelTransport, function (channel) {{
  bridge = channel.objects.{BRIDGE_NAME};
}});

function go(text) {{
  if (bridge && text) bridge.go(text);
}}

var input = document.getElementById('q');
input.addEventListener('keydown', function (e) {{
  if (e.key === 'Enter') go(input.value);
  else if (e.key === 'Escape') input.blur();
}});

var PALETTE = ['#378ADD', '#1D9E75', '#D85A30', '#7F77DD', '#BA7517', '#639922', '#D4537E', '#185FA5'];
function colorFor(key) {{
  var hash = 0;
  for (var i = 0; i < key.length; i++) hash = (hash * 31 + key.charCodeAt(i)) | 0;
  return PALETTE[Math.abs(hash) % PALETTE.length];
}}

function avatar(url, title, size) {{
  var el = document.createElement('span');
  el.className = 'avatar';
  el.style.background = colorFor(url);
  var ch = (title || url || '?').trim().charAt(0).toUpperCase();
  el.textContent = ch || '?';
  return el;
}}

function makeTile(item) {{
  var el = document.createElement('div');
  el.className = 'tile';
  el.tabIndex = 0;
  el.setAttribute('role', 'button');
  el.appendChild(avatar(item.url, item.title));
  var name = document.createElement('span');
  name.className = 'name';
  name.textContent = item.title;
  el.appendChild(name);
  el.addEventListener('click', function () {{ go(item.url); }});
  el.addEventListener('keydown', function (e) {{
    if (e.key === 'Enter' || e.key === ' ') {{ e.preventDefault(); go(item.url); }}
  }});
  return el;
}}

function makeRow(item) {{
  var el = document.createElement('div');
  el.className = 'row';
  el.tabIndex = 0;
  el.setAttribute('role', 'button');
  el.appendChild(avatar(item.url, item.title));
  var title = document.createElement('span');
  title.className = 'title';
  title.textContent = item.title;
  el.appendChild(title);
  var host = document.createElement('span');
  host.className = 'host';
  host.textContent = item.host || '';
  el.appendChild(host);
  el.addEventListener('click', function () {{ go(item.url); }});
  el.addEventListener('keydown', function (e) {{
    if (e.key === 'Enter' || e.key === ' ') {{ e.preventDefault(); go(item.url); }}
  }});
  return el;
}}

window.drifoxRender = function (data) {{
  var tiles = document.getElementById('tiles');
  var tilesSec = document.getElementById('tiles-sec');
  tiles.textContent = '';
  var items = (data && data.tiles) || [];
  items.forEach(function (item) {{ tiles.appendChild(makeTile(item)); }});
  tilesSec.style.display = items.length ? 'flex' : 'none';

  var recent = document.getElementById('recent');
  var recentSec = document.getElementById('recent-sec');
  recent.textContent = '';
  var rows = (data && data.recent) || [];
  rows.forEach(function (item) {{ recent.appendChild(makeRow(item)); }});
  recentSec.style.display = rows.length ? 'flex' : 'none';
}};
</script>
</body></html>
"""
