# -*- coding: utf-8 -*-
"""设置页的 Servo 渲染区块（设置页 Web 化试点）。

页面用 schema 声明，`_document()` 生成 HTML；配置读写与动作经 QWebChannel
（复用 `LocalDocumentTransport`）回 Python。迁一张设置页只需要写 schema，
不碰 HTML 拼装。

schema 形状::

    {
        "sections": [
            {"title": "分区标题", "rows": [
                {"type": "switch", "key": "auto_check_update",
                 "title": "自动检查更新", "desc": "启动时自动检测新版本"},
                {"type": "button", "action": "check_update",
                 "title": "手动检查更新", "desc": "点击按钮检查新版本", "label": "检查"},
            ]},
        ]
    }

宿主约定：区块自身高度跟随内容（JS 回报 -> setFixedHeight），
外层滚动交给 SystemCardFrame 的 ScrollArea。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from PyQt5.QtCore import QEvent, QObject, Qt, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QAbstractScrollArea, QVBoxLayout, QWidget
from loguru import logger

from app.utils.scroll_tuning import scroll_wheel_to
from app.utils.web_channel_client import web_channel_script
from app.widgets.servo_channel import LocalDocumentTransport
from app.widgets.servo_view import ServoView, chat_servo_owner

_CSP = (
    "<meta http-equiv=\"Content-Security-Policy\" content=\""
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none';\">"
)


def _css_surface() -> str:
    """卡片内容区实底色（与 SystemCardFrame._apply_content_surface 同源）

    页面本体透明（共享宿主只接受透明文档），这个色只用于需要与背景形成
    对比的控件（如开启态开关的滑块）。
    """
    from app.utils.design_tokens import Colors, opaque_surface_color

    try:
        color = opaque_surface_color(
            fg=Colors.CARD_BG.format(alpha=255), alpha=230, backdrop=Colors.CONTENT_BG
        )
        return color.name()
    except Exception as e:  # noqa: BLE001 - 取色失败退主题面板色，不至于黑屏
        logger.warning(f"[WebSettings] 内容区取色失败: {e}")
        return "#212126"


def _theme_css() -> str:
    """当前主题 -> :root 变量（键名与主题 colors 段一致）"""
    from app.utils.design_tokens import BorderRadius, current_theme

    theme = current_theme()
    pairs = (
        ("--surface", _css_surface()),
        ("--panel", theme.get("card_bg_solid", "rgba(33,33,38,250)")),
        ("--border", theme.get("border", "#3d3d3d")),
        ("--border-strong", theme.get("border_accent", "#f59e0b")),
        ("--text", theme.get("text_primary", "#ffffff")),
        ("--text-secondary", theme.get("text_secondary", "rgba(255,255,255,.5)")),
        ("--text-muted", theme.get("text_muted", "rgba(255,255,255,.35)")),
        ("--accent", theme.get("accent", "#f59e0b")),
        ("--switch-knob", _knob_color()),
        ("--chevron", _CHEVRON),
        ("--hover", theme.get("hover_bg", "rgba(255,255,255,.08)")),
        ("--selected", theme.get("selected_bg", "rgba(255,255,255,.14)")),
    )
    body = "; ".join(f"{k}: {v}" for k, v in pairs)
    return f":root {{ {body}; {BorderRadius.CSS_VARS} }}"


def _knob_color() -> str:
    """开关滑块色：accent 很亮（如纯白主题）时用深色滑块，否则白色

    轨道跟 accent 走，滑块必须和轨道拉开明度差，否则整个开关糊成一块。
    """
    from app.utils.design_tokens import current_theme

    accent = str(current_theme().get("accent", "#f59e0b")).strip().lstrip("#")
    if len(accent) == 3:
        accent = "".join(c * 2 for c in accent)
    try:
        r, g, b = int(accent[0:2], 16), int(accent[2:4], 16), int(accent[4:6], 16)
    except (ValueError, IndexError):
        return "#ffffff"
    return "#1b1c20" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 200 else "#ffffff"


def _font_css() -> str:
    """用户字号/字体 -> body 对齐 QWidget 的文字基准"""
    from app.utils.design_tokens import scale_font_size
    from app.utils.utils import get_font_family_css

    return f"body {{ {get_font_family_css()} font-size: {scale_font_size(13)}px; }}"


_STYLE = """
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
    /* 共享宿主只接受透明文档：底色由 QWidget 父层提供 */
    background: transparent;
    color: var(--text);
    -webkit-font-smoothing: antialiased;
    touch-action: manipulation;
    -webkit-tap-highlight-color: transparent;
}
#root { padding: 2px 14px 10px; }

/* 层级只靠字重、字号、字距与留白，不加渐变与厚阴影 */
.section + .section { margin-top: 20px; }
/* 可折叠分组：名单这类长列表默认收起，标题带条数与箭头 */
.section-toggle {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 0 2px 10px;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    text-align: left;
    cursor: pointer;
}
.section-toggle .section-title { margin: 0; padding: 0; flex: 1; }
.section-count {
    font-size: .82em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.section-chevron {
    flex: 0 0 auto;
    width: 7px;
    height: 7px;
    border: solid var(--text-muted);
    border-width: 0 1.6px 1.6px 0;
    transform: rotate(45deg);
    transition: transform .18s cubic-bezier(.33, 1, .68, 1);
    margin-bottom: 3px;
}
.section-toggle[aria-expanded="false"] .section-chevron { transform: rotate(-45deg); }
.section-toggle:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: 6px; }
.section-title {
    font-size: .78em;
    font-weight: 700;
    letter-spacing: .1em;
    text-transform: uppercase;
    color: var(--text-muted);
    margin: 0 0 10px;
    padding: 0 2px;
    text-wrap: balance;
}

.row {
    display: flex;
    align-items: center;
    gap: 16px;
    min-height: 56px;
    padding: 10px 14px;
    border: 1px solid var(--border);
    border-radius: 10px;
    transition:
        background .18s cubic-bezier(.33, 1, .68, 1),
        border-color .18s cubic-bezier(.33, 1, .68, 1),
        transform .18s cubic-bezier(.33, 1, .68, 1);
}
.row + .row { margin-top: 8px; }
.row:hover {
    background: var(--hover);
    border-color: var(--border-strong);
    transform: translateY(-1px);
}
.row-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.row-title { font-size: 1em; font-weight: 500; color: var(--text); }
.row-desc {
    font-size: .9em;
    line-height: 1.35;
    color: var(--text-secondary);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
}
.row-control { flex: 0 0 auto; display: flex; align-items: center; gap: 8px; }

/* 路径行：标题/按钮一行，描述与路径各占一行，避免长路径把描述挤成窄条 */
.row.stacked { flex-direction: column; align-items: stretch; gap: 8px; }
.row.stacked .row-head { display: flex; align-items: center; gap: 12px; }
.row.stacked .row-head .row-text { flex-direction: row; align-items: center; }
.row.stacked .row-desc { max-width: 62ch; }
/* 内含单选组的行不再套一层边框，避免双层卡片 */
.row.plain { border: 0; padding: 0; background: transparent; }
.row.plain:hover { background: transparent; transform: none; }
.row.plain .row-head { padding: 0 2px; }
.row.plain .row-desc { padding: 0 2px; }

/* 开关：真 button，键盘可达；轨道跟 accent，滑块明度自动反向 */
.switch {
    position: relative;
    width: 44px;
    height: 26px;
    padding: 0;
    border: 0;
    border-radius: 13px;
    background: rgba(128, 128, 128, .35);
    cursor: pointer;
    flex: 0 0 auto;
    transition: background .22s cubic-bezier(.33, 1, .68, 1);
}
.switch::after {
    content: "";
    position: absolute;
    top: 3px;
    left: 3px;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    background: var(--switch-knob);
    box-shadow: 0 1px 2px rgba(0, 0, 0, .25);
    transition: transform .24s cubic-bezier(.34, 1.4, .64, 1);
}
.switch[aria-checked="true"] { background: var(--accent); }
.switch[aria-checked="true"]::after { transform: translateX(18px); }
.switch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

.action {
    min-height: 32px;
    padding: 0 16px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .95em;
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
    transition:
        background .16s cubic-bezier(.33, 1, .68, 1),
        border-color .16s cubic-bezier(.33, 1, .68, 1),
        transform .16s cubic-bezier(.33, 1, .68, 1);
}
.action:hover { background: var(--hover); border-color: var(--border-strong); transform: translateY(-1px); }
.action:active { transform: translateY(0) scale(.98); }
.action:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.action[disabled] { opacity: .45; cursor: default; transform: none; }
/* 危险动作（清空备份这类不可撤销的操作）单独上色 */
.action.danger { border-color: rgba(255, 96, 96, .45); color: var(--danger, #ff7b7b); }
.action.danger:hover { background: rgba(255, 96, 96, .12); border-color: rgba(255, 96, 96, .7); }
.action.small { min-height: 28px; padding: 0 12px; font-size: .9em; }

/* 下拉：不用原生 select（Servo 里弹的是系统菜单，无法样式化） */
.dropdown { position: relative; }
.select {
    -webkit-appearance: none;
    appearance: none;
    min-height: 32px;
    min-width: 128px;
    padding: 0 30px 0 12px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background-color: transparent;
    color: var(--text);
    font: inherit;
    font-size: .95em;
    text-align: left;
    cursor: pointer;
    background-image: var(--chevron);
    background-repeat: no-repeat;
    background-position: right 10px center;
    transition: border-color .16s cubic-bezier(.33, 1, .68, 1), background-color .16s cubic-bezier(.33, 1, .68, 1);
}
.select:hover { border-color: var(--border-strong); background-color: var(--hover); }
.select:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.select[aria-expanded="true"] { border-color: var(--border-strong); background-color: var(--hover); }

.menu {
    position: absolute;
    right: 0;
    z-index: 30;
    min-width: 100%;
    max-height: 280px;
    overflow-y: auto;
    overscroll-behavior: contain;
    margin: 0;
    padding: 5px;
    list-style: none;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--panel);
    box-shadow: 0 10px 28px rgba(0, 0, 0, .3);
}
.menu.up { bottom: calc(100% + 6px); }
.menu.down { top: calc(100% + 6px); }
.menu[hidden] { display: none; }
.menu li {
    padding: 7px 10px;
    border-radius: 6px;
    font-size: .95em;
    color: var(--text);
    cursor: pointer;
    white-space: nowrap;
}
.menu li:hover, .menu li.active { background: var(--hover); }
.menu li[aria-selected="true"] { color: var(--accent); font-weight: 600; }
/* 字体项用字体自己渲染，选之前就能看出字形 */
.menu li.font-item { font-size: 1.05em; padding: 7px 10px; }

/* 树形列表：插件 → 组件 → 细项，用缩进和字重分层，不套多层边框 */
.tree { display: flex; flex-direction: column; gap: 2px; }
.tree-node {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 10px;
    border-radius: 6px;
    transition: background .15s cubic-bezier(.33, 1, .68, 1);
}
.tree-node:hover { background: var(--hover); }
.tree-node.has-children { cursor: pointer; }
.tree-chevron {
    flex: 0 0 auto;
    width: 7px;
    height: 7px;
    border: solid var(--text-muted);
    border-width: 0 1.6px 1.6px 0;
    transform: rotate(-45deg);
    transition: transform .16s cubic-bezier(.33, 1, .68, 1);
}
.tree-node[aria-expanded="true"] .tree-chevron { transform: rotate(45deg); }
.tree-spacer { flex: 0 0 auto; width: 7px; }
.tree-label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .95em;
}
.tree-meta {
    flex: 0 0 auto;
    font-size: .8em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.tree-children {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin-left: 16px;
    padding-left: 10px;
    border-left: 1px solid var(--border);
}
.tree-children[hidden] { display: none; }
.tree-node.root .tree-label { font-weight: 600; }
.tree-node.root { padding-top: 9px; padding-bottom: 9px; }

/* 条目列表：白名单/黑名单这类「可增删的字符串集合」 */
.entries { display: flex; flex-direction: column; gap: 4px; }
.entry {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px 6px 10px;
    border-radius: 6px;
    background: var(--hover);
}
.entry-text {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .9em;
}
.entry-del {
    flex: 0 0 auto;
    padding: 2px 8px;
    border: 0;
    border-radius: 4px;
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: .84em;
    cursor: pointer;
    transition: color .15s, background .15s;
}
.entry-del:hover { color: var(--danger, #ff7b7b); background: var(--selected); }
.entry-empty { padding: 4px 2px; font-size: .88em; color: var(--text-muted); }

/* 数字输入 */
.number { display: flex; align-items: center; gap: 6px; }
.number input {
    width: 96px;
    height: 30px;
    padding: 0 8px;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .92em;
    text-align: right;
    font-variant-numeric: tabular-nums;
}
.number input:hover { border-color: var(--border-strong); }
.number input:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.number-unit { font-size: .88em; color: var(--text-secondary); }

/* 状态徽章：一眼看出某项是开还是关 */
.badge-row {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px 14px;
    border: 1px solid var(--border);
    border-radius: 10px;
}
.badge-label { flex: 1; min-width: 0; font-size: .95em; }
.badge {
    flex: 0 0 auto;
    padding: 3px 11px;
    border-radius: 999px;
    font-size: .82em;
    font-weight: 600;
    letter-spacing: .02em;
}
.badge-ok { background: rgba(95, 209, 140, .16); color: #5fd18c; }
.badge-warn { background: rgba(245, 158, 11, .18); color: #f0a52a; }
/* 关闭态必须中性灰：用主题色会在绿/蓝主题下被误读成「正常」 */
.badge-off { background: rgba(128, 128, 128, .2); color: var(--text-secondary); }

/* 只读状态行 */
.status {
    font-size: .86em;
    line-height: 1.5;
    color: var(--text-secondary);
    white-space: pre-wrap;
    word-break: break-word;
}
.status.mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: .82em;
    padding: 8px 10px;
    border-radius: 8px;
    background: var(--hover);
}

/* 紧凑列表：播放列表这类「同质多条」不该一首一张卡片 */
.list {
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
}
.list-item {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 9px 14px;
    transition: background .16s cubic-bezier(.33, 1, .68, 1);
}
.list-item + .list-item { border-top: 1px solid var(--border); }
.list-item:hover { background: var(--hover); }
.list-index {
    flex: 0 0 auto;
    width: 22px;
    font-size: .86em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.list-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .95em;
}
.list-item[data-playing="true"] .list-name { color: var(--accent); font-weight: 600; }
.list-item[data-playing="true"] .list-index { color: var(--accent); }
.list-mark {
    flex: 0 0 auto;
    width: 0;
    height: 0;
    border-left: 6px solid var(--accent);
    border-top: 4px solid transparent;
    border-bottom: 4px solid transparent;
    opacity: 0;
}
.list-item[data-playing="true"] .list-mark { opacity: 1; }
.list-badge {
    flex: 0 0 auto;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: .78em;
    font-weight: 600;
}
.list-badge-ok { background: rgba(95, 209, 140, .16); color: #5fd18c; }
.list-badge-warn { background: rgba(245, 158, 11, .18); color: #f0a52a; }
.list-badge-off { background: rgba(128, 128, 128, .2); color: var(--text-secondary); }
.list-actions { flex: 0 0 auto; display: flex; gap: 6px; }

/* 刻度条：连续档位（字号）一眼看到全部可选值，点击直达 */
.ticks {
    position: relative;
    display: flex;
    align-items: flex-start;
    padding: 10px 6px 2px;
}
.ticks::before {
    content: "";
    position: absolute;
    left: 14px;
    right: 14px;
    top: 16px;
    height: 1px;
    background: var(--border-strong);
}
.tick {
    position: relative;
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 7px;
    padding: 0;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
}
.tick::before {
    content: "";
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--text-muted);
    transition: background .16s cubic-bezier(.33, 1, .68, 1), transform .16s cubic-bezier(.33, 1, .68, 1);
}
.tick:hover::before { background: var(--text-secondary); transform: scale(1.3); }
.tick:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: 6px; }
.tick[aria-checked="true"]::before {
    background: var(--accent);
    box-shadow: 0 0 0 3px var(--surface, var(--panel)), 0 0 0 5px var(--accent);
    transform: scale(1.2);
}
.tick-label {
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
    line-height: 1.1;
    transition:
        color .16s cubic-bezier(.33, 1, .68, 1),
        transform .18s cubic-bezier(.34, 1.4, .64, 1);
}
.tick:hover .tick-label { color: var(--text-secondary); transform: translateY(-1px); }
.tick[aria-checked="true"] .tick-label { color: var(--text); font-weight: 700; }
/* 负档位（更小字号）整体压灰，让「往右变大」有方向感 */
.tick[data-side="neg"] .tick-label { opacity: .85; }
.tick[data-side="neg"]:hover .tick-label { opacity: 1; }
.ticks-hint { margin-top: 8px; font-size: .86em; color: var(--text-muted); }

/* 单选组：整卡可点，选中态用 accent 描边 + 实心圆点 */
.radio-group { display: flex; flex-direction: column; gap: 6px; }
.radio {
    display: flex;
    align-items: flex-start;
    gap: 12px;
    padding: 10px 14px;
    border: 1px solid var(--border);
    border-radius: 10px;
    cursor: pointer;
    transition:
        background .18s cubic-bezier(.33, 1, .68, 1),
        border-color .18s cubic-bezier(.33, 1, .68, 1);
}
.radio:hover { background: var(--hover); border-color: var(--border-strong); }
.radio[aria-checked="true"] { border-color: var(--accent); background: transparent; }
.radio:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.radio-dot {
    position: relative;
    width: 16px;
    height: 16px;
    margin-top: 2px;
    flex: 0 0 auto;
    border: 1.5px solid var(--border-strong);
    border-radius: 50%;
    transition: border-color .18s cubic-bezier(.33, 1, .68, 1);
}
.radio[aria-checked="true"] .radio-dot { border-color: var(--accent); }
.radio[aria-checked="true"] .radio-dot::after {
    content: "";
    position: absolute;
    inset: 3px;
    border-radius: 50%;
    background: var(--accent);
}
.radio-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.radio-title { font-size: 1em; font-weight: 500; color: var(--text); }
.radio-desc { font-size: .9em; color: var(--text-secondary); }
.radio[aria-checked="false"] .field { display: none; }

.field { display: flex; gap: 8px; margin-top: 8px; }
.input {
    flex: 1;
    min-width: 0;
    height: 32px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .92em;
    transition: border-color .16s cubic-bezier(.33, 1, .68, 1);
}
.input::placeholder { color: var(--text-muted); }
.input:hover { border-color: var(--border-strong); }
.input:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

/* 分段控件：三选一这类短选项压成一行，别占三张卡片的纵向空间 */
.segmented {
    display: inline-flex;
    gap: 2px;
    padding: 3px;
    border-radius: 9px;
    background: var(--hover);
}
.segmented button {
    padding: 6px 14px;
    border: 0;
    border-radius: 7px;
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .92em;
    cursor: pointer;
    white-space: nowrap;
    transition:
        background .16s cubic-bezier(.33, 1, .68, 1),
        color .16s cubic-bezier(.33, 1, .68, 1);
}
.segmented button:hover { color: var(--text); }
.segmented button[aria-checked="true"] {
    background: var(--panel);
    color: var(--text);
    box-shadow: 0 1px 2px rgba(0, 0, 0, .22);
}
.segmented button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* 主题色块墙：有预览图就用图，没有才退回渐变底 */
.swatch-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(132px, 1fr));
    gap: 10px;
}
.swatch {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 10px 10px 13px;
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: transparent;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
    transition:
        border-color .18s cubic-bezier(.33, 1, .68, 1),
        background .18s cubic-bezier(.33, 1, .68, 1);
}
.swatch:hover { border-color: var(--border-strong); background: var(--hover); }
.swatch[aria-checked="true"] { border-color: var(--accent); background: transparent; }
.swatch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.swatch-preview {
    position: relative;
    display: flex;
    align-items: flex-end;
    gap: 4px;
    height: 72px;
    padding: 6px;
    border-radius: 6px;
    border: 1px solid rgba(128, 128, 128, .22);
    background-size: cover;
    background-position: center;
}
.swatch-dot { width: 9px; height: 9px; border-radius: 50%; }
.swatch-dot + .swatch-dot { margin-left: -3px; }
.swatch-label { font-size: .9em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 卡片底部主题色条：与原主题卡一致，扫一眼就能区分风格 */
/* 动态 / 音乐角标：形状区分，不挤占名称 */
.swatch-mark {
    position: absolute;
    top: 6px;
    right: 6px;
    width: 8px;
    height: 8px;
    background: rgba(255, 255, 255, .9);
    box-shadow: 0 1px 2px rgba(0, 0, 0, .35);
}
.swatch-mark + .swatch-mark { right: 18px; }
.swatch-mark-video { border-radius: 2px; }
.swatch-mark-music { border-radius: 50%; }

.swatch-bar {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 3px;
}

/* 滑块：字号这类连续档位 */
.range-row { display: flex; align-items: center; gap: 12px; }
.range {
    -webkit-appearance: none;
    appearance: none;
    width: 176px;
    height: 4px;
    border-radius: 2px;
    background: var(--border);
    cursor: pointer;
}
.range::-webkit-slider-thumb {
    -webkit-appearance: none;
    appearance: none;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: var(--accent);
    border: 2px solid var(--surface, transparent);
    box-shadow: 0 1px 3px rgba(0, 0, 0, .3);
}
.range:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; }
.range-value {
    min-width: 46px;
    text-align: right;
    font-variant-numeric: tabular-nums;
    color: var(--text-secondary);
    font-size: .92em;
}

/* 路径：单行尾省略，全文走 title */
.path {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    padding: 6px 10px;
    border-radius: 6px;
    background: var(--hover);
    font-size: .88em;
    color: var(--text-secondary);
}

@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
        transition-duration: .01ms !important;
        animation-duration: .01ms !important;
    }
    .row:hover, .action:hover { transform: none; }
}
"""

_CHEVRON = (
    "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' "
    "viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' fill='none' stroke='%23888' stroke-width='1.4' "
    "stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E\")"
)

_BODY = (
    "<main id=\"root\"></main>"
    "<script>" + web_channel_script() + "</script>"
    "<script>"
    """
const state = { sections: [], values: {} };
let bridge = null;

function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
}

function makeSwitch(row, value, labelId) {
    const box = el('button', 'switch');
    box.type = 'button';
    box.dataset.key = row.key;
    box.setAttribute('role', 'switch');
    box.setAttribute('aria-checked', value ? 'true' : 'false');
    box.setAttribute('aria-labelledby', labelId);
    box.addEventListener('click', () => {
        const next = box.getAttribute('aria-checked') !== 'true';
        box.setAttribute('aria-checked', next ? 'true' : 'false');
        state.values[row.key] = next;
        bridge && bridge.setValue(row.key, next ? 'true' : 'false');
    });
    return box;
}

function makeSelect(row, value, labelId) {
    const options = row.options || [];
    const wrap = el('div', 'dropdown');
    wrap.dataset.key = row.key;

    const btn = el('button', 'select');
    btn.type = 'button';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-labelledby', labelId);
    const current = options.find(o => o.value === value) || options[0];
    btn.textContent = current ? current.label : '';
    if (row.font && current && current.value) btn.style.fontFamily = "'" + current.value + "'";

    const menu = el('ul', 'menu');
    menu.setAttribute('role', 'listbox');
    menu.hidden = true;

    const items = options.map((opt, idx) => {
        const li = el('li', row.font ? 'font-item' : null, opt.label);
        if (row.font && opt.value) li.style.fontFamily = "'" + opt.value + "'";
        li.setAttribute('role', 'option');
        li.dataset.value = opt.value;
        li.setAttribute('aria-selected', opt.value === value ? 'true' : 'false');
        li.tabIndex = -1;
        li.addEventListener('click', () => pick(opt));
        li.addEventListener('keydown', (e) => {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                const next = items[(idx + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length];
                next.focus();
            } else if (e.key === 'Escape') {
                e.preventDefault();
                close(true);
            }
        });
        menu.appendChild(li);
        return li;
    });

    function pick(opt) {
        state.values[row.key] = opt.value;
        btn.textContent = opt.label;
        btn.style.fontFamily = row.font && opt.value ? "'" + opt.value + "'" : '';
        for (const li of items) {
            li.setAttribute('aria-selected', li.dataset.value === opt.value ? 'true' : 'false');
        }
        close(true);
        bridge && bridge.setValue(row.key, opt.value);
    }

    function open() {
        // 菜单是绝对定位，超出 ServoView 边界会被裁；空间不足就朝下弹
        menu.hidden = false;
        const rect = btn.getBoundingClientRect();
        menu.classList.toggle('up', rect.top > menu.offsetHeight + 12);
        menu.classList.toggle('down', rect.top <= menu.offsetHeight + 12);
        btn.setAttribute('aria-expanded', 'true');
        const sel = items.find(li => li.getAttribute('aria-selected') === 'true') || items[0];
        if (sel) sel.focus();
        document.addEventListener('mousedown', onDocDown, true);
        bridge && bridge.setMenuOpen(true);
    }

    function close(refocus) {
        if (menu.hidden) return;
        menu.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        document.removeEventListener('mousedown', onDocDown, true);
        bridge && bridge.setMenuOpen(false);
        if (refocus) btn.focus();
    }

    function onDocDown(e) {
        // 原生滚动条不在 DOM 树里，e.target 会落到 document 上；只按 contains
        // 判断会把「点滚动条」当成点外面，菜单当场关掉。补一层矩形命中。
        if (wrap.contains(e.target)) return;
        const rect = menu.getBoundingClientRect();
        const inside =
            e.clientX >= rect.left && e.clientX <= rect.right &&
            e.clientY >= rect.top && e.clientY <= rect.bottom;
        if (!inside) close(false);
    }

    btn.addEventListener('click', () => (menu.hidden ? open() : close(true)));
    btn.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            open();
        }
    });

    wrap.appendChild(btn);
    wrap.appendChild(menu);
    return wrap;
}

function makeRadioGroup(row, labelId) {
    const group = el('div', 'radio-group');
    group.dataset.key = row.key;
    group.setAttribute('role', 'radiogroup');
    group.setAttribute('aria-labelledby', labelId);
    const current = state.values[row.key];

    const items = [];
    const select = (value) => {
        state.values[row.key] = value;
        for (const it of items) {
            it.setAttribute('aria-checked', it.dataset.value === value ? 'true' : 'false');
        }
        reportHeight();
        bridge && bridge.setValue(row.key, value);
    };

    for (const opt of row.options || []) {
        const item = el('div', 'radio');
        item.dataset.value = opt.value;
        item.setAttribute('role', 'radio');
        item.setAttribute('aria-checked', opt.value === current ? 'true' : 'false');
        item.tabIndex = 0;
        item.appendChild(el('span', 'radio-dot'));

        const body = el('div', 'radio-body');
        body.appendChild(el('div', 'radio-title', opt.title || ''));
        if (opt.desc) body.appendChild(el('div', 'radio-desc', opt.desc));

        if (opt.input) {
            const field = el('div', 'field');
            const input = el('input', 'input');
            input.type = 'text';
            input.spellcheck = false;
            input.placeholder = opt.input.placeholder || '';
            input.value = state.values[opt.input.key] || '';
            input.dataset.key = opt.input.key;
            const commit = () => bridge && bridge.setValue(opt.input.key, input.value.trim());
            input.addEventListener('change', commit);
            input.addEventListener('blur', commit);
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
            });
            field.appendChild(input);
            if (opt.input.button) {
                const b = el('button', 'action small', opt.input.button.label);
                b.type = 'button';
                b.dataset.action = opt.input.button.action;
                b.addEventListener('click', () => bridge && bridge.invoke(opt.input.button.action));
                field.appendChild(b);
            }
            body.appendChild(field);
        }
        item.appendChild(body);

        item.addEventListener('click', (e) => {
            if (e.target.closest('input, button')) return;
            if (opt.value !== state.values[row.key]) select(opt.value);
        });
        item.addEventListener('keydown', (e) => {
            if (e.key === ' ' || e.key === 'Enter') {
                e.preventDefault();
                if (opt.value !== state.values[row.key]) select(opt.value);
            }
        });
        items.push(item);
        group.appendChild(item);
    }
    return group;
}

function makeSegmented(row, labelId) {
    const box = el('div', 'segmented');
    box.dataset.key = row.key;
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-labelledby', labelId);
    const current = state.values[row.key];
    const items = [];
    for (const opt of row.options || []) {
        const btn = el('button', null, opt.label);
        btn.type = 'button';
        btn.dataset.value = opt.value;
        btn.setAttribute('role', 'radio');
        btn.setAttribute('aria-checked', opt.value === current ? 'true' : 'false');
        btn.addEventListener('click', () => {
            state.values[row.key] = opt.value;
            for (const it of items) {
                it.setAttribute('aria-checked', it.dataset.value === opt.value ? 'true' : 'false');
            }
            bridge && bridge.setValue(row.key, opt.value);
        });
        items.push(btn);
        box.appendChild(btn);
    }
    return box;
}

function makeSwatchGroup(row, labelId) {
    const grid = el('div', 'swatch-grid');
    grid.dataset.key = row.key;
    grid.setAttribute('role', 'radiogroup');
    grid.setAttribute('aria-labelledby', labelId);
    const current = state.values[row.key];
    const items = [];
    const select = (value) => {
        state.values[row.key] = value;
        for (const it of items) {
            it.setAttribute('aria-checked', it.dataset.value === value ? 'true' : 'false');
        }
        bridge && bridge.setValue(row.key, value);
    };
    for (const opt of row.options || []) {
        const btn = el('button', 'swatch');
        btn.type = 'button';
        btn.dataset.value = opt.value;
        btn.setAttribute('role', 'radio');
        btn.setAttribute('aria-checked', opt.value === current ? 'true' : 'false');
        const preview = el('span', 'swatch-preview');
        if (opt.image) {
            preview.style.backgroundImage = 'url(' + JSON.stringify(opt.image) + ')';
        } else if (opt.bg) {
            preview.style.background = opt.bg;
        }
        for (const color of opt.dots || []) {
            const dot = el('span', 'swatch-dot');
            dot.style.background = color;
            preview.appendChild(dot);
        }
        for (const badge of opt.badges || []) {
            const mark = el('span', 'swatch-mark swatch-mark-' + badge);
            mark.title = badge === 'video' ? '动态背景' : '自带音乐';
            preview.appendChild(mark);
        }
        btn.appendChild(preview);
        const label = el('span', 'swatch-label', opt.label || opt.value);
        label.title = opt.label || opt.value;
        btn.appendChild(label);
        const bar = el('span', 'swatch-bar');
        bar.style.background = (opt.dots && opt.dots[0]) || 'transparent';
        btn.appendChild(bar);
        btn.title = opt.label || opt.value;
        btn.addEventListener('click', () => select(opt.value));
        items.push(btn);
        grid.appendChild(btn);
    }
    return grid;
}

function makeRange(row, value, labelId) {
    const box = el('div', 'range-row');
    const input = el('input', 'range');
    input.type = 'range';
    input.min = row.min;
    input.max = row.max;
    input.step = row.step || 1;
    input.value = value;
    input.dataset.key = row.key;
    input.setAttribute('aria-labelledby', labelId);
    const fmt = (v) => (row.base != null ? row.base + Number(v) + (row.unit || '') : String(v));
    const out = el('span', 'range-value', fmt(value));
    input.addEventListener('input', () => { out.textContent = fmt(input.value); });
    input.addEventListener('change', () => {
        state.values[row.key] = input.value;
        bridge && bridge.setValue(row.key, String(input.value));
    });
    box.appendChild(input);
    box.appendChild(out);
    return box;
}

function makeBadge(row) {
    const wrap = el('div', 'badge-row');
    wrap.dataset.row = row.key || '';
    wrap.appendChild(el('span', 'badge-label', row.label || ''));
    const badge = el('span', 'badge badge-' + (row.tone || 'off'), row.text || '');
    badge.dataset.badge = row.key || '';
    wrap.appendChild(badge);
    return wrap;
}

function makeTreeNodes(items, depth) {
    const frag = document.createDocumentFragment();
    for (const item of items) {
        const hasChildren = (item.children && item.children.length) || item.lazy;
        const node = el('div', 'tree-node' + (hasChildren ? ' has-children' : '') + (depth === 0 ? ' root' : ''));
        node.dataset.value = item.key;
        if (hasChildren) node.setAttribute('aria-expanded', 'false');
        node.appendChild(hasChildren ? el('span', 'tree-chevron') : el('span', 'tree-spacer'));
        const label = el('span', 'tree-label', item.label || '');
        label.title = item.detail || item.label || '';
        node.appendChild(label);
        if (item.badge) {
            node.appendChild(el('span', 'list-badge list-badge-' + (item.tone || 'off'), item.badge));
        }
        if (item.meta) node.appendChild(el('span', 'tree-meta', item.meta));
        if (item.switch !== false) {
            node.appendChild(makeSwitch({ key: item.key }, !!state.values[item.key], ''));
        }

        const children = el('div', 'tree-children');
        children.hidden = true;
        if (item.children && item.children.length) {
            children.appendChild(makeTreeNodes(item.children, depth + 1));
        }
        frag.appendChild(node);
        frag.appendChild(children);

        if (hasChildren) {
            node.addEventListener('click', (e) => {
                if (e.target.closest('.switch')) return;
                const open = node.getAttribute('aria-expanded') === 'true';
                node.setAttribute('aria-expanded', open ? 'false' : 'true');
                children.hidden = open;
                if (!open && item.lazy && !children.dataset.loaded) {
                    children.dataset.loaded = '1';
                    bridge && bridge.invoke('tree:' + item.key);
                }
                reportHeight();
            });
        }
    }
    return frag;
}

function makeTree(row) {
    const box = el('div', 'tree');
    box.dataset.key = row.key;
    box.appendChild(makeTreeNodes(row.items || [], 0));
    return box;
}

function makeEntries(row, labelId) {
    const box = el('div', 'entries');
    box.dataset.key = row.key;

    const commit = (list) => {
        state.values[row.key] = list;
        bridge && bridge.setValue(row.key, JSON.stringify(list));
        render();
    };

    const list = Array.isArray(state.values[row.key]) ? state.values[row.key].slice() : [];
    if (!list.length) {
        box.appendChild(el('div', 'entry-empty', row.empty || '暂无条目'));
    }
    list.forEach((value, index) => {
        const line = el('div', 'entry');
        const text = el('span', 'entry-text', value);
        text.title = value;
        line.appendChild(text);
        const del = el('button', 'entry-del', '删除');
        del.type = 'button';
        del.setAttribute('aria-label', '删除 ' + value);
        del.addEventListener('click', () => {
            const next = list.slice();
            next.splice(index, 1);
            commit(next);
        });
        line.appendChild(del);
        box.appendChild(line);
    });

    const field = el('div', 'field');
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.placeholder || '输入后回车添加';
    input.setAttribute('aria-labelledby', labelId);
    const add = () => {
        const value = input.value.trim();
        if (!value || list.includes(value)) return;
        const next = list.slice();
        next.push(value);
        commit(next);
    };
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); add(); }
    });
    const btn = el('button', 'action small', '添加');
    btn.type = 'button';
    btn.addEventListener('click', add);
    field.appendChild(input);
    field.appendChild(btn);
    box.appendChild(field);
    return box;
}

function makeNumber(row, value, labelId) {
    const box = el('div', 'number');
    const input = el('input');
    input.type = 'number';
    input.dataset.key = row.key;
    input.min = row.min != null ? row.min : 0;
    input.max = row.max != null ? row.max : 999999;
    input.step = row.step || 1;
    input.value = value != null ? value : (row.min || 0);
    input.setAttribute('aria-labelledby', labelId);
    const commit = () => {
        state.values[row.key] = input.value;
        bridge && bridge.setValue(row.key, String(input.value));
    };
    input.addEventListener('change', commit);
    input.addEventListener('blur', commit);
    box.appendChild(input);
    if (row.unit) box.appendChild(el('span', 'number-unit', row.unit));
    return box;
}

function makeList(row, labelId) {
    const box = el('div', 'list');
    box.dataset.key = row.key;
    const items = [];
    for (const [index, item] of (row.items || []).entries()) {
        const line = el('div', 'list-item');
        line.dataset.value = item.key;
        line.dataset.playing = item.playing ? 'true' : 'false';
        const checked = !!state.values[item.key];
        line.appendChild(el('span', 'list-mark'));
        line.appendChild(el('span', 'list-index', String(index + 1).padStart(2, '0')));
        const name = el('span', 'list-name', item.label || '');
        name.title = item.detail || item.label || '';
        line.appendChild(name);
        if (item.badge) {
            line.appendChild(
                el('span', 'list-badge list-badge-' + (item.tone || 'off'), item.badge)
            );
        }
        if (item.actions && item.actions.length) {
            const group = el('div', 'list-actions');
            for (const act of item.actions) {
                const btn = el('button', act.danger ? 'action small danger' : 'action small', act.label);
                btn.type = 'button';
                btn.addEventListener('click', () => bridge && bridge.invoke(act.action));
                group.appendChild(btn);
            }
            line.appendChild(group);
        } else if (item.switch !== false) {
            line.appendChild(makeSwitch({ key: item.key }, checked, labelId));
        }
        items.push(line);
        box.appendChild(line);
    }
    return box;
}

function makeTicks(row, value, labelId) {
    const box = el('div', 'ticks');
    box.dataset.key = row.key;
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-labelledby', labelId);
    const items = [];
    for (let v = row.min; v <= row.max; v += (row.step || 1)) {
        const btn = el('button', 'tick');
        btn.type = 'button';
        btn.dataset.value = String(v);
        btn.setAttribute('role', 'radio');
        btn.setAttribute('aria-checked', String(v) === String(value) ? 'true' : 'false');
        btn.setAttribute('aria-label', (row.base != null ? row.base + v : v) + (row.unit || ''));
        if (v < 0) btn.dataset.side = 'neg';
        const label = el('span', 'tick-label', v > 0 ? '+' + v : String(v));
        // 标签直接画出该档位的实际字号：预览即所得，不用挨个点过去看
        if (row.base != null) {
            const px = (row.base + v) * 0.82;
            label.style.fontSize = Math.max(8, Math.min(px, 20)).toFixed(1) + 'px';
        }
        btn.appendChild(label);
        btn.addEventListener('click', () => {
            state.values[row.key] = String(v);
            for (const it of items) {
                it.setAttribute('aria-checked', it.dataset.value === String(v) ? 'true' : 'false');
            }
            bridge && bridge.setValue(row.key, String(v));
        });
        items.push(btn);
        box.appendChild(btn);
    }
    return box;
}

function makeAction(row) {
    const btn = el('button', row.danger ? 'action danger' : 'action', row.label || '执行');
    btn.type = 'button';
    btn.addEventListener('click', () => {
        btn.disabled = true;
        bridge && bridge.invoke(row.action);
        setTimeout(() => { btn.disabled = false; }, 600);
    });
    return btn;
}

let rowSeq = 0;

function makeRow(row) {
    const titleId = 'row-t-' + (++rowSeq);
    const title = el('div', 'row-title', row.title || '');
    title.id = titleId;

    if (row.type === 'path') {
        // 堆叠：标题与按钮一行，描述、路径各占整行
        const wrap = el('div', 'row stacked');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        const ctrl = el('div', 'row-control');
        for (const btn of row.buttons || []) {
            const b = el('button', 'action small', btn.label);
            b.type = 'button';
            b.addEventListener('click', () => bridge && bridge.invoke(btn.action));
            ctrl.appendChild(b);
        }
        head.appendChild(ctrl);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        const value = state.values[row.key] || '';
        const path = el('div', 'path', value);
        path.dataset.key = row.key;
        path.title = value;
        wrap.appendChild(path);
        return wrap;
    }

    if (row.type === 'swatch') {
        const wrap = el('div', 'row stacked plain');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeSwatchGroup(row, titleId));
        return wrap;
    }

    if (row.type === 'tree') {
        const wrap = el('div', 'row stacked plain');
        if (row.title) {
            const head = el('div', 'row-head');
            const text = el('div', 'row-text');
            text.appendChild(title);
            head.appendChild(text);
            wrap.appendChild(head);
        }
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeTree(row));
        return wrap;
    }

    if (row.type === 'entries') {
        const wrap = el('div', 'row stacked');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeEntries(row, titleId));
        return wrap;
    }

    if (row.type === 'badge') {
        return makeBadge(row);
    }

    if (row.type === 'status') {
        const wrap = el('div', 'row stacked plain');
        const node = el('div', row.mono ? 'status mono' : 'status', state.values[row.key] || row.text || '');
        node.dataset.status = row.key || '';
        wrap.appendChild(node);
        wrap.dataset.row = row.key || '';
        return wrap;
    }

    if (row.type === 'list') {
        const wrap = el('div', 'row stacked plain');
        // 标题为空时不占位：列表紧跟上一个控件，避免多出一段空白
        if (row.title) {
            const head = el('div', 'row-head');
            const text = el('div', 'row-text');
            text.appendChild(title);
            head.appendChild(text);
            wrap.appendChild(head);
        }
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeList(row, titleId));
        return wrap;
    }

    if (row.type === 'ticks') {
        const wrap = el('div', 'row stacked plain');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeTicks(row, state.values[row.key], titleId));
        if (row.hint) wrap.appendChild(el('div', 'ticks-hint', row.hint));
        return wrap;
    }

    if (row.type === 'radio') {
        // 单选组自带标题与说明，整行垂直排布
        const wrap = el('div', 'row stacked plain');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeRadioGroup(row, titleId));
        return wrap;
    }

    const wrap = el('div', 'row');
    if (row.key) wrap.dataset.row = row.key;
    const text = el('div', 'row-text');
    text.appendChild(title);
    if (row.desc) text.appendChild(el('div', 'row-desc', row.desc));
    wrap.appendChild(text);

    const ctrl = el('div', 'row-control');
    if (row.type === 'switch') ctrl.appendChild(makeSwitch(row, !!state.values[row.key], titleId));
    else if (row.type === 'select') ctrl.appendChild(makeSelect(row, state.values[row.key], titleId));
    else if (row.type === 'button') ctrl.appendChild(makeAction(row));
    else if (row.type === 'range') ctrl.appendChild(makeRange(row, state.values[row.key], titleId));
    else if (row.type === 'number') ctrl.appendChild(makeNumber(row, state.values[row.key], titleId));
    else if (row.type === 'segmented') ctrl.appendChild(makeSegmented(row, titleId));
    wrap.appendChild(ctrl);
    return wrap;
}

function render() {
    const root = document.getElementById('root');
    root.textContent = '';
    rowSeq = 0;
    for (const section of state.sections) {
        const sec = el('section', 'section');
        const body = el('div', 'section-body');
        for (const row of section.rows) body.appendChild(makeRow(row));

        if (section.collapsed) {
            // 长名单默认收起：标题就是开关，右侧带条数
            const toggle = el('button', 'section-toggle');
            toggle.type = 'button';
            const expanded = section.expanded === true;
            toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
            toggle.appendChild(el('h2', 'section-title', section.title || ''));
            if (section.count != null) {
                toggle.appendChild(el('span', 'section-count', String(section.count)));
            }
            toggle.appendChild(el('span', 'section-chevron'));
            body.hidden = !expanded;
            toggle.addEventListener('click', () => {
                const open = toggle.getAttribute('aria-expanded') === 'true';
                toggle.setAttribute('aria-expanded', open ? 'false' : 'true');
                body.hidden = open;
                reportHeight();
            });
            sec.appendChild(toggle);
        } else if (section.title) {
            sec.appendChild(el('h2', 'section-title', section.title));
        }
        sec.appendChild(body);
        root.appendChild(sec);
    }
    reportHeight();
}

// 内容高度回报：宿主据此 setFixedHeight，滚动交给外层 ScrollArea
let lastHeight = 0;
function reportHeight() {
    if (!bridge) return;
    const h = Math.ceil(document.getElementById('root').getBoundingClientRect().height);
    if (h > 0 && h !== lastHeight) {
        lastHeight = h;
        bridge.reportHeight(h);
    }
}

window.connectSettings = function (transport) {
    if (bridge) return;
    new QWebChannel(transport, function (channel) {
        bridge = channel.objects.settings;
        bridge.state(function (raw) {
            try {
                const parsed = JSON.parse(raw);
                state.sections = parsed.sections || [];
                state.values = parsed.values || {};
            } catch (e) { return; }
            render();
        });
    });
};
if (window.qt && qt.webChannelTransport) window.connectSettings(qt.webChannelTransport);
// 主题/字号变更：只改写变量，不重建文档（不闪、不重启管道）
window.__applyTheme = function (css) {
    document.getElementById('theme').textContent = css;
    reportHeight();
};
// 行说明文字：播放中等瞬时状态
// 树形列表：懒加载的子节点回填
window.__setChildren = function (key, children) {
    const node = document.querySelector('.tree-node[data-value="' + key + '"]');
    if (!node) return;
    const box = node.nextElementSibling;
    if (!box || !box.classList.contains('tree-children')) return;
    box.textContent = '';
    box.appendChild(makeTreeNodes(children || [], 1));
    box.dataset.loaded = '1';
    reportHeight();
};
// 状态文本：环境参数这类只读内容刷新
window.__setStatus = function (key, text) {
    const node = document.querySelector('[data-status="' + key + '"]');
    if (node) node.textContent = text;
};
// 状态徽章：开关联动时改文案与色调
window.__setBadge = function (key, text, tone) {
    const badge = document.querySelector('[data-badge="' + key + '"]');
    if (!badge) return;
    badge.textContent = text;
    badge.className = 'badge badge-' + (tone || 'off');
};
// 播放列表：切换「正在播放」高亮（不写配置）
window.__setListPlaying = function (listKey, index) {
    const list = document.querySelector('[data-key="' + listKey + '"]');
    if (!list) return;
    const items = list.querySelectorAll('.list-item');
    for (let i = 0; i < items.length; i += 1) {
        items[i].dataset.playing = i === index ? 'true' : 'false';
    }
};
window.__setRowDesc = function (key, desc) {
    const node = document.querySelector('[data-row="' + key + '"] .row-desc');
    if (node) {
        node.textContent = desc;
    }
};
// 动作按钮状态：长任务（连通性测试）期间禁用并改文案
window.__setActionState = function (action, busy, label) {
    const btn = document.querySelector('[data-action="' + action + '"]');
    if (!btn) return;
    btn.disabled = !!busy;
    if (label) btn.textContent = label;
};
// 权威值回推：配置写入失败/被回滚时，让界面跟着回到真实状态
window.__setValue = function (key, value) {
    state.values[key] = value;
    const node = document.querySelector('[data-key="' + key + '"]');
    if (!node) return;
    if (node.classList.contains('switch')) {
        node.setAttribute('aria-checked', value ? 'true' : 'false');
    } else if (node.classList.contains('dropdown')) {
        const btn = node.querySelector('.select');
        const target = Array.from(node.querySelectorAll('.menu li')).find(li => li.dataset.value === value);
        if (btn && target) btn.textContent = target.textContent;
        for (const li of node.querySelectorAll('.menu li')) {
            li.setAttribute('aria-selected', li.dataset.value === value ? 'true' : 'false');
        }
    } else if (node.classList.contains('radio-group')) {
        for (const it of node.querySelectorAll('.radio')) {
            it.setAttribute('aria-checked', it.dataset.value === value ? 'true' : 'false');
        }
    } else if (node.classList.contains('ticks')) {
        for (const it of node.querySelectorAll('.tick')) {
            it.setAttribute('aria-checked', it.dataset.value === String(value) ? 'true' : 'false');
        }
    } else if (node.classList.contains('segmented')) {
        for (const it of node.querySelectorAll('button')) {
            it.setAttribute('aria-checked', it.dataset.value === value ? 'true' : 'false');
        }
    } else if (node.classList.contains('swatch-grid')) {
        for (const it of node.querySelectorAll('.swatch')) {
            it.setAttribute('aria-checked', it.dataset.value === value ? 'true' : 'false');
        }
    } else if (node.tagName === 'INPUT' && node.type === 'number') {
        node.value = value;
    } else if (node.tagName === 'INPUT' && node.type === 'range') {
        node.value = value;
        node.dispatchEvent(new Event('input'));
    } else if (node.classList.contains('path')) {
        node.textContent = value || '';
        node.title = value || '';
    } else if (node.classList.contains('input')) {
        node.value = value || '';
    }
    reportHeight();
};
new ResizeObserver(reportHeight).observe(document.body);
"""
    + "</script>"
)


def _is_dark() -> bool:
    """当前生效深浅（决定 color-scheme，原生 select/滚动条跟着走）"""
    from app.utils.config import Settings

    try:
        return not bool(Settings.get_instance().ui_light_mode.value)
    except Exception:  # noqa: BLE001 - 配置未就绪时按深色兜底
        return True


def _document(schema: dict) -> str:
    scheme = "dark" if _is_dark() else "light"
    return (
        "<!DOCTYPE html><html style=\"color-scheme:" + scheme + "\"><head>"
        + _CSP
        + '<meta charset="utf-8">'
        + '<style id="theme">'
        + _theme_css()
        + "\n"
        + _font_css()
        + "</style>"
        + "<style>"
        + _STYLE
        + "</style></head><body>"
        + _BODY
        + "</body></html>"
    )


class _WheelForwarder(QObject):
    """把 ServoView 上的滚轮/触摸板事件转给外层滚动区。

    Web 区块高度贴合内容，页面自身永远不可滚；不转发的话 wheel 被
    ServoView accept，外层 ScrollArea 的接管器收不到，整页只剩滚轮能用、
    触摸板滑不动（实测：更新页因为下方还有 QWidget 卡片所以正常）。

    例外：下拉菜单展开时滚轮一律留给页面。转给外层会触发 QScrollArea
    滚动 + ServoView 重绘，Servo 侧弹出层被重置，菜单直接消失。
    """

    def __init__(self, view: QWidget, page: "SettingsWebPage"):
        super().__init__(view)
        self._view = view
        self._page = page

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if event.type() != QEvent.Wheel:
            return False
        if self._page.menu_open:
            return False
        area = self._outer_area()
        if area is None:
            return False
        return scroll_wheel_to(area, event)

    def _outer_area(self) -> QAbstractScrollArea | None:
        widget = self._view.parentWidget()
        while widget is not None:
            if isinstance(widget, QAbstractScrollArea):
                return widget
            widget = widget.parentWidget()
        return None


class SettingsPageBridge(QObject):
    """JS -> Python 通道：读状态、写配置、触发动作、回报高度"""

    def __init__(self, page: "SettingsWebPage"):
        super().__init__(page)
        self._page = page

    @pyqtSlot(result=str)
    def state(self) -> str:
        try:
            return json.dumps(self._page.snapshot(), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001 - JS 侧按空状态兜底
            logger.warning(f"[WebSettings] 状态序列化失败: {e}")
            return "{}"

    @pyqtSlot(str, str)
    def setValue(self, key: str, value: str) -> None:
        self._page.apply_value(key, value)

    @pyqtSlot(str)
    def invoke(self, action: str) -> None:
        self._page.run_action(action)

    @pyqtSlot(int)
    def reportHeight(self, height: int) -> None:
        self._page.commit_height(height)

    @pyqtSlot(bool)
    def setMenuOpen(self, opened: bool) -> None:
        """下拉展开时 wheel 一律留给页面，不转给外层

        转给外层会让 QScrollArea 滚动、ServoView 重绘，Servo 的弹出层随之
        被重置，表现为「滚一下下拉就没了」。菜单开着时页面不滚是可接受的。
        """
        self._page.menu_open = bool(opened)


class SettingsWebPage(QWidget):
    """一张设置页的 Servo 渲染区块。

    schema 提供静态结构，``values_provider`` 返回当前配置快照，
    ``writers`` 把 key 映射到写配置回调，``actions`` 映射动作名到回调。
    """

    _CHANNEL_OBJECT = "settings"
    _CONNECT_FUNCTION = "connectSettings"

    def __init__(
        self,
        schema: dict,
        *,
        values_provider: Callable[[], dict[str, Any]],
        writers: dict[str, Callable[[str], None]],
        actions: dict[str, Callable[[], None]] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._schema = schema
        self._values_provider = values_provider
        self._writers = writers
        self._actions = actions or {}
        self._committed_height = 0
        self.menu_open = False
        self._loading = False
        self._pending_load = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 复用全应用共享的 Servo 宿主（与聊天正文同一个进程），不再为设置页
        # 单开进程。chat_servo_owner 在 DRIFOX_SHARED_SERVO=0 时返回 None，
        # 此时 ServoView 自动退回独立进程。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._view = ServoView(self, transparent=True, chat_owner=chat_servo_owner(self))
        layout.addWidget(self._view, 1)
        self._wheel_forwarder = _WheelForwarder(self._view, self)
        self._view.installEventFilter(self._wheel_forwarder)

        self._channel = QWebChannel(self)
        self._bridge = SettingsPageBridge(self)
        self._channel.registerObject(self._CHANNEL_OBJECT, self._bridge)
        self._transport = LocalDocumentTransport(self._view, self._channel, self._CONNECT_FUNCTION)
        self._view.loadFinished.connect(self._on_load_finished)

        self.load()

    # ── 数据 ──────────────────────────────────────────────

    def snapshot(self) -> dict:
        return {"sections": self._schema.get("sections", []), "values": self._values_provider()}

    def apply_value(self, key: str, value: str) -> None:
        """写入配置；``"*"`` 是通配入口，用于 ``前缀:参数`` 这类动态键"""
        writer = self._writers.get(key)
        if writer is None:
            writer = self._writers.get("*")
            if writer is None:
                logger.warning(f"[WebSettings] 未注册的配置键: {key}")
                return
            try:
                writer(key, value)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[WebSettings] 写入 {key} 失败: {e}")
            return
        try:
            writer(value)
        except Exception as e:  # noqa: BLE001 - 写配置失败不回滚 UI 里的开关会误导
            logger.warning(f"[WebSettings] 写入 {key} 失败: {e}")

    def run_action(self, action: str) -> None:
        """执行动作；``"*"`` 是通配入口，用于 ``prefix:参数`` 这类动态动作名"""
        handler = self._actions.get(action)
        if handler is None:
            handler = self._actions.get("*")
            if handler is None:
                logger.warning(f"[WebSettings] 未注册的动作: {action}")
                return
            try:
                handler(action)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[WebSettings] 动作 {action} 失败: {e}")
            return
        try:
            handler()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 动作 {action} 失败: {e}")

    # ── 渲染 ──────────────────────────────────────────────

    def load(self) -> None:
        """加载文档；加载中再调用则排队，等当前文档落地后再发

        ServoView.setHtml 会先删上一份临时文档再挂新的。同一帧连发两次
        （切主题时配置信号与显式重建各来一次），第一份文档在 Servo 读完
        之前就被删掉，页面直接报 "Opening file failed"。
        """
        if self._loading:
            self._pending_load = True
            return
        self._loading = True
        self._view.setHtml(_document(self._schema))
        self._transport.bind_document(self._view.url())

    def _on_load_finished(self, ok: bool) -> None:
        self._loading = False
        if self._pending_load:
            self._pending_load = False
            self.load()

    def reload(self) -> None:
        """重载页面（结构变化后由宿主调用；主题刷新走 refresh_style）"""
        self.load()

    def set_writers(self, writers: dict) -> None:
        """替换写入表（曲目/选项数量随 schema 变化时同步）"""
        self._writers = writers

    def set_schema(self, schema: dict) -> None:
        """整体替换 schema 并重载（结构本身变了：分区增减、行数变化）"""
        self._schema = schema
        self.load()

    def set_options(self, key: str, options: list) -> None:
        """替换某个下拉/色块组的选项并重载（主题集随深浅变化时用）

        schema 是构建期快照，选项变了只能重建文档；这条路径低频（切深浅
        模式、装插件主题），80ms 级的重载成本可以接受。
        """
        changed = False
        for section in self._schema.get("sections", []):
            for row in section.get("rows", []):
                if row.get("key") == key:
                    row["options"] = options
                    changed = True
        if changed:
            self.load()

    def refresh_style(self) -> None:
        """主题/字号变更：只推送新的 CSS 变量，不重建文档

        setHtml 会换临时文件、重启解析并闪一帧；变量改写的成本只有一次
        runJavaScript，视觉上与 QWidget 卡片的刷新同时完成。
        """
        css = json.dumps(_theme_css() + "\n" + _font_css())
        self._view.runJavaScript(f"window.__applyTheme && window.__applyTheme({css})")

    def push_value(self, key: str, value: Any) -> None:
        """把某个键的权威值推回页面（写配置失败或开关被回滚时用）

        界面上的开关在点击瞬间就翻过去了，配置侧若拒绝（平台不支持、UAC
        取消），必须把它拉回来，否则用户以为改成功了。
        """
        self._view.runJavaScript(
            f"window.__setValue && window.__setValue({json.dumps(key)}, {json.dumps(value)})"
        )

    def set_children(self, key: str, children: list) -> None:
        """回填树节点的懒加载子项"""
        self._view.runJavaScript(
            "window.__setChildren && window.__setChildren("
            f"{json.dumps(key)}, {json.dumps(children, ensure_ascii=False)})"
        )

    def set_status(self, key: str, text: str) -> None:
        """更新只读状态文本"""
        self._view.runJavaScript(
            f"window.__setStatus && window.__setStatus({json.dumps(key)}, {json.dumps(text)})"
        )

    def set_badge(self, key: str, text: str, tone: str = "off") -> None:
        """更新状态徽章（开关联动时用）"""
        self._view.runJavaScript(
            "window.__setBadge && window.__setBadge("
            f"{json.dumps(key)}, {json.dumps(text)}, {json.dumps(tone)})"
        )

    def set_list_playing(self, list_key: str, index: int) -> None:
        """把紧凑列表里第 index 项标成「正在播放」"""
        self._view.runJavaScript(
            f"window.__setListPlaying && window.__setListPlaying({json.dumps(list_key)}, {int(index)})"
        )

    def set_row_desc(self, key: str, desc: str) -> None:
        """更新某一行的说明文字（播放中等瞬时状态，不写配置）"""
        self._view.runJavaScript(
            f"window.__setRowDesc && window.__setRowDesc({json.dumps(key)}, {json.dumps(desc)})"
        )

    def set_action_state(self, action: str, busy: bool, label: str = "") -> None:
        """切换某个动作按钮的忙碌态（长任务期间禁用并改文案）"""
        self._view.runJavaScript(
            "window.__setActionState && window.__setActionState("
            f"{json.dumps(action)}, {'true' if busy else 'false'}, {json.dumps(label)})"
        )

    def commit_height(self, height: int) -> None:
        height = max(0, int(height))
        if height == self._committed_height:
            return
        self._committed_height = height
        self.setFixedHeight(height)
