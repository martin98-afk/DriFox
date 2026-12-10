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

宿主约定：区块自身高度跟随内容（JS 回报 -> setFixedHeight），外层滚动交给
SystemCardFrame 的 ScrollArea。内容高度超过 Servo 单帧纹理/面积上限时
（外观页主题墙实测 17019px），区块压回一屏并改为区块内滚动，避免
WebRender 创建超大表面直接 panic。
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, pyqtSlot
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
        # 细项区底色：深色主题用微亮、浅色主题用微暗，都是「下沉一层」的语义
        ("--sunken", "rgba(255, 255, 255, .035)" if _is_dark() else "rgba(0, 0, 0, .03)"),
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
.section-desc {
    margin: -4px 0 12px;
    padding: 0 2px;
    font-size: .86em;
    line-height: 1.4;
    color: var(--text-muted);
}
/* 整页主区块（工具/智能体/上下文）：标题承担 Qt 卡片头的层级 */
.section-hero .section-title {
    font-size: .92em;
    font-weight: 600;
    letter-spacing: .02em;
    text-transform: none;
    color: var(--text);
    margin-bottom: 4px;
}
.section-hero .section-desc { margin: 0 0 14px; font-size: .9em; }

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

/* 插件组件列表：工具 / 智能体 / 上下文。分组卡片 + 行内开关，层级靠留白与细线 */
.plugins { display: flex; flex-direction: column; gap: 12px; }
.plugins-toolbar { display: flex; align-items: center; gap: 12px; }
.plugins-search {
    position: relative;
    flex: 1;
    min-width: 220px;
    display: flex;
    align-items: center;
}
.plugins-search svg {
    position: absolute;
    left: 11px;
    top: 50%;
    width: 14px;
    height: 14px;
    margin-top: -7px;
    color: var(--text-muted);
    pointer-events: none;
}
.plugins-search .input { flex: 1; width: 100%; height: 34px; padding-left: 32px; padding-right: 30px; }
.plugins-clear {
    position: absolute;
    right: 7px;
    top: 50%;
    width: 18px;
    height: 18px;
    margin-top: -9px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: .95em;
    line-height: 1;
    cursor: pointer;
}
.plugins-clear:hover { color: var(--text); background: var(--selected); }
.plugins-clear:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.plugins-clear[hidden] { display: none; }
.plugins-summary {
    flex: 0 0 auto;
    font-size: .82em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}
.plugins-list { display: flex; flex-direction: column; gap: 10px; }
.plugin-group {
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: 10px;
}
.plugin-head {
    display: flex;
    flex-direction: column;
    gap: 3px;
    padding: 11px 14px 10px;
}
.plugin-head-main { display: flex; align-items: center; gap: 8px; min-width: 0; }
.plugin-name {
    flex: 0 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .96em;
    font-weight: 600;
    color: var(--text);
}
.plugin-count {
    flex: 0 0 auto;
    font-size: .78em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.plugin-desc {
    width: 100%;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    font-size: .82em;
    color: var(--text-muted);
}
.plugin-rows { border-top: 1px solid var(--border); }
.plugin-row {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 46px;
    padding: 8px 14px;
    transition: background .15s cubic-bezier(.33, 1, .68, 1);
}
.plugin-row + .plugin-row { border-top: 1px solid var(--border); }
.plugin-row.has-items { cursor: pointer; }
.plugin-row:hover { background: var(--hover); }
.plugin-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; border-radius: 6px; }
.plugin-chevron {
    flex: 0 0 auto;
    width: 7px;
    height: 7px;
    border: solid var(--text-muted);
    border-width: 0 1.6px 1.6px 0;
    transform: rotate(-45deg);
    transition: transform .16s cubic-bezier(.33, 1, .68, 1);
}
.plugin-row[aria-expanded="true"] .plugin-chevron { transform: rotate(45deg); }
.plugin-spacer { flex: 0 0 auto; width: 7px; }
.plugin-row-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.plugin-row-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .93em;
    color: var(--text);
}
.plugin-row-meta {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .8em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.plugin-note { font-size: .8em; color: var(--text-muted); }
.plugin-items {
    border-top: 1px solid var(--border);
    background: var(--sunken, rgba(0, 0, 0, .035));
}
.plugin-items[hidden] { display: none; }
.plugin-item {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 38px;
    padding: 6px 14px 6px 40px;
}
.plugin-item + .plugin-item { border-top: 1px solid var(--border); }
.plugin-item-name {
    flex: 0 1 180px;
    min-width: 90px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .9em;
    color: var(--text);
}
/* 技能行：名称固定列宽，描述吃剩余宽度（对齐 Qt 版的表格式列表） */
.skill-name {
    flex: 0 0 200px;
    min-width: 120px;
    overflow: hidden;
    white-space: nowrap;
    font-size: .9em;
    color: var(--text);
}
.plugin-item-desc {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .82em;
    color: var(--text-muted);
}
.plugin-loading { padding: 9px 14px 9px 40px; font-size: .82em; color: var(--text-muted); }
.plugin-more {
    width: 100%;
    min-height: 34px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .88em;
    cursor: pointer;
    transition: background .16s cubic-bezier(.33, 1, .68, 1), color .16s cubic-bezier(.33, 1, .68, 1);
}
.plugin-more:hover { background: var(--hover); color: var(--text); }
.plugin-more:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.plugin-more[hidden] { display: none; }
.plugins-empty { padding: 30px 0; text-align: center; font-size: .9em; color: var(--text-muted); }
.plugins-empty[hidden] { display: none; }

/* Hooks 列表：事件分组 + 行内来源/类型标签、等宽命令、行尾开关与动作 */
.hook-add { flex: 0 0 auto; }
.hook-row { gap: 8px; }
.hook-tag {
    flex: 0 0 auto;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: .72em;
    font-weight: 600;
    line-height: 1.5;
    color: #fff;
    white-space: nowrap;
}
.hook-tag-user { background: #2ecc71; }
.hook-tag-plugin { background: #e74c3c; }
.hook-tag-skill { background: #3498db; }
.hook-tag-command { background: #4CAF50; }
.hook-tag-python { background: #2196F3; }
.hook-tag-http { background: #FF9800; }
.hook-tag-prompt { background: #9C27B0; }
.hook-tag-matcher { background: #8E44AD; }
.hook-tag-win { background: #FF8C00; }
.hook-source { max-width: 104px; overflow: hidden; white-space: nowrap; }
.hook-cmd {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    font-family: ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: .86em;
    color: var(--text);
}
.hook-actions { flex: 0 0 auto; display: flex; gap: 6px; }
.hook-actions .action.small { min-height: 26px; padding: 0 10px; }
.hook-actions .action.danger[disabled] {
    color: var(--text-muted);
    border-color: var(--border);
    background: transparent;
}

/* MCP 列表：两行结构（名称/状态/动作 + 描述），凭证行按需追加 */
.mcp-global-label { flex: 0 0 auto; font-size: .82em; color: var(--text-muted); }
.mcp-row {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 8px 14px;
    transition: background .15s cubic-bezier(.33, 1, .68, 1);
}
.mcp-row + .mcp-row { border-top: 1px solid var(--border); }
.mcp-row:hover { background: var(--hover); }
.mcp-main { display: flex; align-items: center; gap: 8px; min-height: 30px; }
.mcp-icon { flex: 0 0 auto; width: 22px; height: 22px; border-radius: 4px; }
.mcp-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.mcp-title-line { display: flex; align-items: center; gap: 8px; min-width: 0; }
.mcp-name {
    overflow: hidden;
    white-space: nowrap;
    font-size: .93em;
    font-weight: 600;
    color: var(--text);
}
.mcp-badge { flex: 0 0 auto; }
.mcp-desc {
    overflow: hidden;
    white-space: nowrap;
    font-size: .8em;
    color: var(--text-muted);
}
.mcp-tokens {
    flex: 0 0 auto;
    font-size: .78em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.mcp-auth { min-height: 26px; padding: 0 10px; }
.mcp-cred { display: flex; align-items: center; gap: 8px; padding-left: 30px; }
.mcp-cred-label { flex: 0 0 auto; font-size: .8em; color: var(--text-secondary); }
.mcp-cred-input { flex: 1; height: 28px; font-size: .84em; }

/* 供应商列表：图标/首字母块 + 名称/模型数 + 状态点 + 默认选中左边条 */
.provider-group-head { padding: 8px 14px 4px; }
.provider-group-anchor {
    flex: 0 0 auto;
    width: 3px;
    height: 12px;
    border-radius: 1px;
}
.provider-row {
    display: flex;
    align-items: center;
    gap: 12px;
    min-height: 52px;
    padding: 7px 14px;
    border-left: 3px solid transparent;
    cursor: pointer;
    transition: background .15s cubic-bezier(.33, 1, .68, 1);
}
.provider-row + .provider-row { border-top: 1px solid var(--border); }
.provider-row:hover { background: var(--hover); }
.provider-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; border-radius: 6px; }
.provider-row[data-default="true"] { border-left-color: var(--accent); }
.provider-avatar,
.provider-avatar-img {
    flex: 0 0 auto;
    width: 30px;
    height: 30px;
    border-radius: 6px;
}
.provider-avatar {
    display: flex;
    align-items: center;
    justify-content: center;
    color: #fff;
    font-size: .78em;
    font-weight: 700;
}
.provider-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.provider-title-line { display: flex; align-items: center; gap: 8px; min-width: 0; }
.provider-name {
    overflow: hidden;
    white-space: nowrap;
    font-size: .93em;
    font-weight: 500;
    color: var(--text);
}
.provider-desc {
    overflow: hidden;
    white-space: nowrap;
    font-size: .8em;
    color: var(--text-muted);
}
.provider-dot { flex: 0 0 auto; width: 8px; height: 8px; border-radius: 50%; }
.provider-actions { flex: 0 0 auto; display: flex; gap: 6px; }
.provider-actions .action.small { min-height: 26px; padding: 0 10px; }

/* 表单输入行：标题固定、输入框吃剩余宽度 */
.input-control { flex: 1; min-width: 0; }
.input-control .input { width: 100%; height: 32px; }
.input-control .input.mono { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: .86em; }

/* 模型列表：工具条 + 批量操作 + 行（名称/元信息/能力/删除/开关）+ 候选区 */
.models { display: flex; flex-direction: column; gap: 10px; }
.models-toolbar { display: flex; align-items: center; gap: 10px; }
.models-toggle[data-active="true"] { border-color: var(--accent); color: var(--accent); }
.models-sort { flex: 0 0 auto; height: 32px; }
.models-batch { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.models-add-input { flex: 1; min-width: 180px; height: 32px; }
.models-list {
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
}
.model-row {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 44px;
    padding: 6px 12px;
    transition: background .15s cubic-bezier(.33, 1, .68, 1);
}
.model-row + .model-row { border-top: 1px solid var(--border); }
.model-row:hover { background: var(--hover); }
.model-row[data-selected="true"] { background: var(--selected); }
.model-row[data-enabled="false"] .model-name { color: var(--text-muted); }
.model-check {
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    border: 1.5px solid var(--border-strong);
    border-radius: 4px;
    cursor: pointer;
}
.model-row[data-selected="true"] .model-check {
    background: var(--accent);
    border-color: var(--accent);
}
.model-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.model-name {
    overflow: hidden;
    white-space: nowrap;
    font-size: .9em;
    font-weight: 600;
    color: var(--text);
}
.model-meta {
    overflow: hidden;
    white-space: nowrap;
    font-size: .78em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.models-candidates { border-top: 1px dashed var(--border); padding-top: 8px; }
.models-cand-head {
    width: 100%;
    min-height: 30px;
    border: 0;
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .84em;
    text-align: left;
    cursor: pointer;
}
.models-cand-head:hover { color: var(--text); }
.models-cand-body { display: flex; flex-wrap: wrap; gap: 6px; padding: 6px 0; }
.models-cand-body[hidden] { display: none; }
.models-cand-chip {
    padding: 3px 9px;
    border: 1px solid var(--border);
    border-radius: 12px;
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .8em;
    cursor: pointer;
}
.models-cand-chip:hover { border-color: var(--accent); color: var(--accent); }
mark.hl {
    padding: 0 1px;
    border-radius: 2px;
    background: var(--selected);
    color: var(--text);
}

/* 技能详情：行内展开，避免弹层在长网页里定位 */
.skill-detail {
    padding: 12px 16px 14px 40px;
    border-top: 1px solid var(--border);
    background: var(--sunken);
}
.skill-detail[hidden] { display: none; }
.skill-detail-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.skill-detail-label { font-size: .8em; font-weight: 600; color: var(--text-muted); }
.skill-detail-path {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    font-family: 'JetBrains Mono', ui-monospace, monospace;
    font-size: .78em;
    color: var(--text-muted);
}
.skill-md { font-size: .9em; line-height: 1.7; color: var(--text); }
.skill-md h1, .skill-md h2, .skill-md h3, .skill-md h4 {
    margin: 14px 0 6px;
    font-weight: 600;
    line-height: 1.3;
}
.skill-md h1 { font-size: 1.15em; }
.skill-md h2 { font-size: 1.05em; }
.skill-md h3 { font-size: .98em; }
.skill-md h4 { font-size: .94em; }
.skill-md p { margin: 6px 0; }
.skill-md ul, .skill-md ol { margin: 6px 0; padding-left: 20px; }
.skill-md li { margin: 2px 0; }
.skill-md code {
    padding: 1px 4px;
    border-radius: 3px;
    background: var(--hover);
    font-family: 'JetBrains Mono', ui-monospace, monospace;
    font-size: .85em;
}
.skill-md pre {
    margin: 8px 0;
    padding: 8px 10px;
    overflow-x: auto;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--hover);
}
.skill-md pre code { padding: 0; background: none; }
.skill-md table { width: 100%; border-collapse: collapse; font-size: .85em; }
.skill-md th, .skill-md td { padding: 4px 8px; border: 1px solid var(--border); text-align: left; }
.skill-md blockquote {
    margin: 8px 0;
    padding: 2px 10px;
    border-left: 2px solid var(--accent);
    color: var(--text-secondary);
}
.skill-md a { color: var(--accent); text-decoration: underline; }
.skill-detail-body {
    display: flex;
    gap: 12px;
    height: 520px;
    margin-top: 8px;
}
.skill-tree {
    flex: 0 0 220px;
    min-width: 0;
    overflow: auto;
    padding: 6px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--hover);
}
.skill-tree-row {
    display: flex;
    align-items: center;
    gap: 5px;
    padding: 4px 6px;
    border-radius: 5px;
    color: var(--text-secondary);
    font-size: .82em;
    white-space: nowrap;
    cursor: pointer;
}
.skill-tree-row:hover { background: var(--selected); color: var(--text); }
.skill-tree-row[aria-selected="true"] { background: var(--selected); color: var(--text); }
.skill-tree-row.dir { color: var(--text); font-weight: 600; }
.skill-tree-chevron {
    flex: 0 0 auto;
    width: 6px;
    height: 6px;
    border: solid var(--text-muted);
    border-width: 0 1.4px 1.4px 0;
    transform: rotate(-45deg);
    transition: transform .15s;
}
.skill-tree-row[aria-expanded="true"] .skill-tree-chevron { transform: rotate(45deg); }
.skill-tree-spacer { flex: 0 0 auto; width: 6px; }
.skill-tree-name { overflow: hidden; text-overflow: ellipsis; }
.skill-tree-children[hidden] { display: none; }
.skill-preview {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: 8px;
}
.skill-preview-head {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    color: var(--text-muted);
    font-size: .8em;
}
.skill-preview-path {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    font-family: 'JetBrains Mono', ui-monospace, monospace;
}
.skill-preview-body { flex: 1; overflow: auto; padding: 10px 12px; }
.skill-preview-text {
    margin: 0;
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--text-secondary);
    font-family: 'JetBrains Mono', ui-monospace, monospace;
    font-size: .82em;
    line-height: 1.55;
    white-space: pre-wrap;
    word-break: break-word;
}
.skill-preview-image {
    display: block;
    max-width: 100%;
    max-height: 100%;
    margin: auto;
    object-fit: contain;
}
.skill-detail-loading { padding: 4px 0; font-size: .84em; color: var(--text-muted); }
@media (max-width: 760px) {
    .skill-detail-body { flex-direction: column; height: auto; }
    .skill-tree { flex: 0 0 auto; max-height: 200px; }
    .skill-preview { height: 360px; }
}
@media (max-width: 720px) {
    .plugins-summary { display: none; }
    .plugin-item-name { flex-basis: 120px; }
}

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

// 搜索词高亮：把命中片段包进 <mark>，其余保持纯文本
function highlightInto(node, text, query) {
    node.textContent = '';
    const q = (query || '').trim();
    if (!q) {
        node.textContent = text;
        return;
    }
    const lower = text.toLowerCase();
    const lq = q.toLowerCase();
    let pos = 0;
    let found = false;
    while (pos <= text.length) {
        const idx = lower.indexOf(lq, pos);
        if (idx < 0) {
            if (pos < text.length) node.appendChild(document.createTextNode(text.slice(pos)));
            break;
        }
        if (idx > pos) node.appendChild(document.createTextNode(text.slice(pos, idx)));
        const mark = document.createElement('mark');
        mark.className = 'hl';
        mark.textContent = text.slice(idx, idx + q.length);
        node.appendChild(mark);
        pos = idx + q.length;
        found = true;
    }
    if (!found) node.textContent = text;
}

// 对已渲染的 HTML（技能详情）做文本节点级高亮，不破坏标签结构
function highlightTextNodes(root, query) {
    const q = (query || '').trim();
    if (!q) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    const lq = q.toLowerCase();
    for (const node of nodes) {
        const text = node.nodeValue || '';
        const lower = text.toLowerCase();
        let idx = lower.indexOf(lq);
        if (idx < 0) continue;
        const frag = document.createDocumentFragment();
        let pos = 0;
        while (idx >= 0) {
            if (idx > pos) frag.appendChild(document.createTextNode(text.slice(pos, idx)));
            const mark = document.createElement('mark');
            mark.className = 'hl';
            mark.textContent = text.slice(idx, idx + q.length);
            frag.appendChild(mark);
            pos = idx + q.length;
            idx = lower.indexOf(lq, pos);
        }
        if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
        node.parentNode.replaceChild(frag, node);
    }
}

// Servo 不实现 text-overflow/line-clamp：按实际宽度二分截断，尾部补省略号。
// 搜索态下若命中位置太靠后，把窗口挪到命中处附近，保证高亮可见。
function fitTextWithQuery(node, full, query, suffix) {
    const q = (query || '').trim();
    node.setAttribute('data-full', full || '');
    node.setAttribute('data-query', q);
    let text = full || '';
    let lead = '';
    if (q) {
        const idx = text.toLowerCase().indexOf(q.toLowerCase());
        if (idx > 36) {
            text = text.slice(idx - 12);
            lead = '…';
        }
    }
    const shown = lead + text;
    node.textContent = shown;
    if (node.clientWidth > 0 && node.scrollWidth > node.clientWidth + 1) {
        let lo = 0;
        let hi = Math.min(shown.length, 240);
        while (lo < hi) {
            const mid = Math.ceil((lo + hi) / 2);
            node.textContent = shown.slice(0, mid).trimEnd() + suffix;
            if (node.scrollWidth <= node.clientWidth + 1) lo = mid;
            else hi = mid - 1;
        }
        node.textContent = shown.slice(0, lo).trimEnd() + suffix;
    }
    highlightInto(node, node.textContent, q);
}

function fitAll(root) {
    if (!root) return;
    for (const node of root.querySelectorAll('[data-fit]')) {
        fitTextWithQuery(
            node,
            node.getAttribute('data-full') || node.textContent || '',
            node.getAttribute('data-query') || '',
            '…'
        );
    }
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

const SEARCH_ICON =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" ' +
    'stroke-linecap="round"><circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2L14 14"/></svg>';

function makePlugins(row) {
    const box = el('div', 'plugins');
    box.dataset.key = row.key;

    const toolbar = el('div', 'plugins-toolbar');
    const search = el('div', 'plugins-search');
    search.innerHTML = SEARCH_ICON;
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear', '×');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary');
    toolbar.appendChild(summary);
    box.appendChild(toolbar);

    const list = el('div', 'plugins-list');
    box.appendChild(list);
    const more = el('button', 'plugin-more');
    more.type = 'button';
    more.hidden = true;
    box.appendChild(more);
    const empty = el('div', 'plugins-empty', row.empty || '没有匹配的插件或组件');
    empty.hidden = true;
    box.appendChild(empty);

    const groups = row.items || [];
    const pageSize = row.page_size || 40;
    const searchPageSize = row.search_page_size || 120;
    const expanded = {};   // compKey -> bool（用户或搜索展开）
    const loaded = {};     // compKey -> 细项数组
    const loading = {};    // compKey -> 请求中
    const compByKey = {};  // compKey -> 组件定义
    const activeHits = {}; // compKey -> 搜索命中的细项 id 数组
    let keyword = '';
    let limit = pageSize;
    let index = null;      // 细项搜索索引（首次搜索时按需构建）
    let indexPending = false;
    let searchTimer = null;

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const stats = () => {
        let total = 0;
        let off = 0;
        let tokens = 0;
        for (const group of groups) {
            for (const comp of group.components || []) {
                total += 1;
                if (state.values[comp.key] === false) off += 1;
                else tokens += comp.tokens || 0;
            }
        }
        return { total, off, tokens };
    };

    const updateSummary = (matched) => {
        const s = stats();
        if (!s.total) {
            summary.textContent = '暂无组件';
            return;
        }
        let text = '共 ' + s.total + ' 个 · 停用 ' + s.off + ' 个';
        if (s.tokens) text += ' · 启用中 ≈' + s.tokens.toLocaleString() + ' tokens';
        if (keyword.trim()) text += ' · 匹配 ' + matched + ' 个插件';
        summary.textContent = text;
    };

    const filter = () => {
        const q = keyword.trim().toLowerCase();
        if (!q) return groups.map(group => ({ group, comps: group.components || [], hits: null }));
        const out = [];
        for (const group of groups) {
            if (matches(group.label, q) || matches(group.detail, q)) {
                out.push({ group, comps: group.components || [], hits: null });
                continue;
            }
            const comps = [];
            const hits = {};
            for (const comp of group.components || []) {
                if (matches(comp.label, q) || matches(comp.search, q)) {
                    comps.push(comp);
                    continue;
                }
                const source =
                    (index && index[group.label] && index[group.label][comp.component]) || null;
                if (!source) continue;
                const ids = source
                    .filter(it => matches(it.id + ' ' + it.label, q))
                    .map(it => it.id);
                if (ids.length) {
                    comps.push(comp);
                    hits[comp.key] = ids;
                }
            }
            if (comps.length) out.push({ group, comps, hits });
        }
        return out;
    };

    const ensureItems = (comp) => {
        if (loaded[comp.key] || loading[comp.key]) return;
        loading[comp.key] = true;
        if (!bridge) {
            loading[comp.key] = false;
            loaded[comp.key] = [];
            return;
        }
        bridge.invoke('tree:' + comp.key);
        setTimeout(() => {
            if (!loading[comp.key]) return;
            loading[comp.key] = false;
            const row = list.querySelector('.plugin-row[data-key="' + comp.key + '"]');
            const host = row ? row.nextElementSibling : null;
            if (host && !host.hidden) host.textContent = '加载失败，收起后重试';
        }, 4000);
    };

    const renderItems = (comp, host, hits) => {
        host.textContent = '';
        const items = loaded[comp.key];
        if (!items) {
            host.appendChild(el('div', 'plugin-loading', '正在加载…'));
            return;
        }
        const shown = hits ? items.filter(it => hits.includes(it.id)) : items;
        if (!shown.length) {
            host.appendChild(
                el('div', 'plugin-loading', hits ? '没有匹配的条目' : '该组件没有可单独配置的条目')
            );
            return;
        }
        for (const item of shown) {
            const line = el('div', 'plugin-item');
            line.dataset.key = item.key;
            const name = el('span', 'plugin-item-name', item.label || '');
            name.title = item.label || '';
            name.setAttribute('data-fit', '');
            name.setAttribute('data-full', item.label || '');
            name.setAttribute('data-query', keyword);
            line.appendChild(name);
            const desc = el('span', 'plugin-item-desc', item.detail || '');
            desc.title = item.detail || '';
            desc.setAttribute('data-fit', '');
            desc.setAttribute('data-full', item.detail || '');
            desc.setAttribute('data-query', keyword);
            line.appendChild(desc);
            const sw = makeSwitch({ key: item.key }, !!item.checked, '');
            // 组件整类关着时打开细项 → 连带开启组件，否则「开了没反应」
            sw.addEventListener('click', () => {
                if (sw.getAttribute('aria-checked') !== 'true') return;
                if (state.values[comp.key] !== false) return;
                state.values[comp.key] = true;
                const compSwitch = list.querySelector(
                    '.plugin-row[data-key="' + comp.key + '"] .switch'
                );
                if (compSwitch) compSwitch.setAttribute('aria-checked', 'true');
                updateSummary(filter().length);
            });
            line.appendChild(sw);
            host.appendChild(line);
        }
        fitAll(host);
    };

    const makeGroup = (entry) => {
        const group = entry.group;
        const section = el('section', 'plugin-group');
        section.dataset.key = group.key;

        const head = el('div', 'plugin-head');
        const headMain = el('div', 'plugin-head-main');
        const name = el('span', 'plugin-name', group.label || '');
        name.title = group.label || '';
        name.setAttribute('data-fit', '');
        name.setAttribute('data-full', group.label || '');
        name.setAttribute('data-query', keyword);
        headMain.appendChild(name);
        if (group.badge) {
            headMain.appendChild(
                el('span', 'list-badge list-badge-' + (group.tone || 'off'), group.badge)
            );
        }
        headMain.appendChild(
            el('span', 'plugin-count', (group.components || []).length + ' 个组件')
        );
        head.appendChild(headMain);
        if (group.detail) {
            const desc = el('div', 'plugin-desc', group.detail);
            desc.title = group.detail;
            desc.setAttribute('data-fit', '');
            desc.setAttribute('data-full', group.detail);
            desc.setAttribute('data-query', keyword);
            head.appendChild(desc);
        }
        section.appendChild(head);

        const rows = el('div', 'plugin-rows');
        for (const comp of entry.comps) {
            const hits = entry.hits && entry.hits[comp.key];
            compByKey[comp.key] = comp;
            if (hits) activeHits[comp.key] = hits;
            else delete activeHits[comp.key];
            const host = el('div', 'plugin-items');
            const open = !!expanded[comp.key] || !!hits;
            if (open) expanded[comp.key] = true;
            host.hidden = !open;

            const row = el('div', 'plugin-row' + (comp.items_supported ? ' has-items' : ''));
            row.dataset.key = comp.key;
            row.setAttribute('aria-expanded', open ? 'true' : 'false');
            if (comp.items_supported) row.tabIndex = 0;
            row.appendChild(
                comp.items_supported ? el('span', 'plugin-chevron') : el('span', 'plugin-spacer')
            );

            const text = el('div', 'plugin-row-text');
            const rowName = el('span', 'plugin-row-name', comp.label || '');
            rowName.setAttribute('data-fit', '');
            rowName.setAttribute('data-full', comp.label || '');
            rowName.setAttribute('data-query', keyword);
            text.appendChild(rowName);
            if (comp.meta) {
                const meta = el('div', 'plugin-row-meta', comp.meta);
                meta.setAttribute('data-fit', '');
                meta.setAttribute('data-full', comp.meta);
                meta.setAttribute('data-query', keyword);
                text.appendChild(meta);
            }
            row.appendChild(text);

            if (comp.note) {
                const note = el('span', 'plugin-note', comp.note);
                note.title = comp.note_tip || comp.note;
                row.appendChild(note);
            } else {
                const sw = makeSwitch({ key: comp.key }, state.values[comp.key] !== false, '');
                sw.addEventListener('click', () => updateSummary(filter().length));
                row.appendChild(sw);
            }

            rows.appendChild(row);
            rows.appendChild(host);

            if (comp.items_supported) {
                const toggle = () => {
                    const next = row.getAttribute('aria-expanded') !== 'true';
                    row.setAttribute('aria-expanded', next ? 'true' : 'false');
                    expanded[comp.key] = next;
                    host.hidden = !next;
                    if (next) {
                        ensureItems(comp);
                        renderItems(comp, host, hits);
                    }
                    reportHeight();
                };
                row.addEventListener('click', (e) => {
                    if (e.target.closest('.switch')) return;
                    toggle();
                });
                row.addEventListener('keydown', (e) => {
                    if (e.key !== 'Enter' && e.key !== ' ') return;
                    e.preventDefault();
                    toggle();
                });
                if (open) {
                    ensureItems(comp);
                    renderItems(comp, host, hits);
                }
            }
        }
        section.appendChild(rows);
        return section;
    };

    const render = () => {
        const visible = filter();
        list.textContent = '';
        for (const key of Object.keys(activeHits)) delete activeHits[key];
        for (const entry of visible.slice(0, limit)) list.appendChild(makeGroup(entry));
        fitAll(list);
        empty.hidden = visible.length !== 0;
        more.hidden = visible.length <= limit;
        if (!more.hidden) {
            more.textContent = '显示更多（还有 ' + (visible.length - limit) + ' 个插件）';
        }
        updateSummary(visible.length);
        reportHeight();
    };

    more.addEventListener('click', () => {
        limit += pageSize;
        render();
    });

    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (searchTimer) clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            keyword = input.value;
            limit = keyword.trim() ? searchPageSize : pageSize;
            if (keyword.trim().length >= 2 && !index && !indexPending) {
                indexPending = true;
                if (bridge) {
                    bridge.pluginIndex(row.key, function (raw) {
                        try {
                            index = JSON.parse(raw) || {};
                        } catch (e) {
                            index = {};
                        }
                        indexPending = false;
                        render();
                    });
                } else {
                    indexPending = false;
                    index = {};
                }
            }
            render();
        }, 220);
    });
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        resetSearch();
    });
    const resetSearch = () => {
        input.value = '';
        clear.hidden = true;
        keyword = '';
        limit = pageSize;
        render();
    };
    clear.addEventListener('click', () => {
        resetSearch();
        input.focus();
    });

    box.__refreshSummary = () => updateSummary(filter().length);

    box.__setChildren = (compKey, items) => {
        loaded[compKey] = items || [];
        loading[compKey] = false;
        const comp = compByKey[compKey];
        const row = list.querySelector('.plugin-row[data-key="' + compKey + '"]');
        const host = row ? row.nextElementSibling : null;
        if (comp && host && host.classList.contains('plugin-items') && !host.hidden) {
            renderItems(comp, host, activeHits[compKey] || null);
            reportHeight();
        }
    };

    render();
    return box;
}

function makeGroups(row) {
    const box = el('div', 'plugins');
    box.dataset.key = row.key;

    const toolbar = el('div', 'plugins-toolbar');
    const search = el('div', 'plugins-search');
    search.innerHTML = SEARCH_ICON;
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear', '×');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary');
    toolbar.appendChild(summary);
    box.appendChild(toolbar);

    const list = el('div', 'plugins-list');
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || '没有匹配的技能');
    empty.hidden = true;
    box.appendChild(empty);

    const groups = row.groups || [];
    const detailEnabled = row.detail !== false;
    let keyword = '';
    let timer = null;
    let openDetail = null;

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const formatSize = (n) => {
        if (!n) return '0 B';
        if (n < 1024) return n + ' B';
        if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
        return (n / 1024 / 1024).toFixed(1) + ' MB';
    };

    const closeDetail = () => {
        if (!openDetail) return;
        openDetail.host.hidden = true;
        openDetail.line.setAttribute('aria-expanded', 'false');
        openDetail = null;
    };

    const renderDetail = (host, item, data) => {
        host.textContent = '';
        if (!data || data.error) {
            host.appendChild(el('div', 'skill-detail-loading', (data && data.error) || '读取失败'));
            reportHeight();
            return;
        }
        const head = el('div', 'skill-detail-head');
        head.appendChild(el('span', 'skill-detail-label', '技能详情'));
        const path = el('span', 'skill-detail-path', data.path || '');
        path.title = data.path || '';
        head.appendChild(path);
        host.appendChild(head);

        const body = el('div', 'skill-detail-body');
        const tree = el('div', 'skill-tree');
        const preview = el('div', 'skill-preview');
        const previewHead = el('div', 'skill-preview-head');
        const previewPath = el('span', 'skill-preview-path', '');
        const previewSize = el('span', null, '');
        previewHead.appendChild(previewPath);
        previewHead.appendChild(previewSize);
        const previewBody = el('div', 'skill-preview-body');
        preview.appendChild(previewHead);
        preview.appendChild(previewBody);
        body.appendChild(tree);
        body.appendChild(preview);
        host.appendChild(body);

        const files = data.files || [];
        const skillMd = data.skill_md || 'SKILL.md';
        const skillFile = files.find(f => f.path === skillMd);
        let selectedRow = null;

        const bindLinks = (root) => {
            for (const a of root.querySelectorAll('a')) {
                const href = a.getAttribute('href') || '';
                a.addEventListener('click', (e) => {
                    e.preventDefault();
                    if (!href || href.startsWith('#')) return;
                    if (/^(https?:|mailto:)/i.test(href)) {
                        if (bridge) bridge.invoke('skill:open:' + href);
                        return;
                    }
                    const rel = href.replace(/^\\.\\//, '');
                    const target = [...tree.querySelectorAll('.skill-tree-row[title]')].find(
                        r => r.title === rel || r.title.endsWith('/' + rel)
                    );
                    if (target) target.click();
                });
            }
        };

        const showPreview = (rel, payload) => {
            previewPath.textContent = rel;
            previewPath.title = rel;
            previewSize.textContent =
                payload && payload.size != null ? formatSize(payload.size) : '';
            previewBody.textContent = '';
            if (!payload) {
                previewBody.appendChild(el('div', 'skill-detail-loading', '读取失败'));
            } else if (payload.error) {
                previewBody.appendChild(el('div', 'skill-detail-loading', payload.error));
            } else if (payload.image) {
                const img = el('img', 'skill-preview-image');
                img.src = payload.image;
                img.alt = rel;
                previewBody.appendChild(img);
            } else if (payload.html) {
                const md = el('div', 'skill-md');
                md.innerHTML = payload.html;
                previewBody.appendChild(md);
                bindLinks(md);
                highlightTextNodes(md, keyword);
            } else if (payload.binary) {
                previewBody.appendChild(
                    el('div', 'skill-detail-loading', '二进制文件，不在设置页预览')
                );
            } else if (payload.truncated) {
                previewBody.appendChild(
                    el('div', 'skill-detail-loading', '文件超过 256KB，不在设置页预览')
                );
            } else {
                previewBody.appendChild(
                    el('pre', 'skill-preview-text', payload.text || '（空文件）')
                );
                highlightTextNodes(previewBody, keyword);
            }
            reportHeight();
        };

        const selectFile = (rel, rowEl) => {
            if (selectedRow) selectedRow.setAttribute('aria-selected', 'false');
            selectedRow = rowEl;
            if (rowEl) rowEl.setAttribute('aria-selected', 'true');
            if (rel === skillMd) {
                showPreview(rel, { html: data.html, size: skillFile ? skillFile.size : 0 });
                return;
            }
            showPreview(rel, null);
            if (!bridge) return;
            bridge.detailFile(row.key, item.label, rel, function (raw) {
                let payload = {};
                try {
                    payload = JSON.parse(raw) || {};
                } catch (e) {
                    payload = { error: '读取失败' };
                }
                showPreview(rel, payload);
            });
        };

        const root = { dirs: new Map(), files: [] };
        for (const file of files) {
            const parts = (file.path || '').split('/');
            let node = root;
            for (let i = 0; i < parts.length - 1; i += 1) {
                if (!node.dirs.has(parts[i])) {
                    node.dirs.set(parts[i], { dirs: new Map(), files: [] });
                }
                node = node.dirs.get(parts[i]);
            }
            node.files.push({ name: parts[parts.length - 1], path: file.path, size: file.size });
        }

        let defaultRow = null;
        const renderTree = (node, container, depth) => {
            const dirNames = [...node.dirs.keys()].sort((a, b) => a.localeCompare(b));
            for (const name of dirNames) {
                const row = el('div', 'skill-tree-row dir');
                row.style.paddingLeft = 6 + depth * 12 + 'px';
                row.setAttribute('aria-expanded', 'true');
                row.appendChild(el('span', 'skill-tree-chevron'));
                row.appendChild(el('span', 'skill-tree-name', name));
                const children = el('div', 'skill-tree-children');
                container.appendChild(row);
                container.appendChild(children);
                renderTree(node.dirs.get(name), children, depth + 1);
                row.addEventListener('click', () => {
                    const open = row.getAttribute('aria-expanded') === 'true';
                    row.setAttribute('aria-expanded', open ? 'false' : 'true');
                    children.hidden = open;
                    reportHeight();
                });
            }
            const fileNodes = node.files.slice().sort((a, b) => a.name.localeCompare(b.name));
            for (const file of fileNodes) {
                const row = el('div', 'skill-tree-row');
                row.style.paddingLeft = 6 + depth * 12 + 'px';
                row.appendChild(el('span', 'skill-tree-spacer'));
                row.appendChild(el('span', 'skill-tree-name', file.name));
                row.title = file.path;
                container.appendChild(row);
                row.addEventListener('click', () => selectFile(file.path, row));
                if (file.path === skillMd) defaultRow = row;
            }
        };
        renderTree(root, tree, 0);
        if (defaultRow) {
            selectFile(skillMd, defaultRow);
            const top =
                defaultRow.getBoundingClientRect().top -
                tree.getBoundingClientRect().top +
                tree.scrollTop;
            tree.scrollTop = Math.max(0, top - 6);
        } else {
            showPreview(skillMd, { html: data.html, size: 0 });
        }
        reportHeight();
    };

    const toggleDetail = (item, line, host) => {
        if (openDetail && openDetail.line === line) {
            closeDetail();
            reportHeight();
            return;
        }
        closeDetail();
        line.setAttribute('aria-expanded', 'true');
        host.hidden = false;
        openDetail = { line, host };
        if (!host.dataset.loaded) {
            host.dataset.loaded = '1';
            host.appendChild(el('div', 'skill-detail-loading', '正在读取技能详情…'));
            if (bridge) {
                bridge.detail(row.key, item.label, function (raw) {
                    let data = {};
                    try {
                        data = JSON.parse(raw) || {};
                    } catch (e) {
                        data = { error: '读取失败' };
                    }
                    renderDetail(host, item, data);
                });
            } else {
                renderDetail(host, item, { error: '详情不可用' });
            }
        }
        reportHeight();
    };

    const filter = () => {
        const q = keyword.trim().toLowerCase();
        if (!q) return groups.map(group => ({ group, items: group.items || [] }));
        const out = [];
        for (const group of groups) {
            const hitGroup = matches(group.label, q);
            const items = hitGroup
                ? group.items || []
                : (group.items || []).filter(it => matches(it.label + ' ' + (it.detail || ''), q));
            if (items.length) out.push({ group, items });
        }
        return out;
    };

    const render = () => {
        openDetail = null;
        const visible = filter();
        list.textContent = '';
        let count = 0;
        for (const entry of visible) {
            const group = entry.group;
            const section = el('section', 'plugin-group');
            section.dataset.key = group.key;

            const head = el('div', 'plugin-head');
            const headMain = el('div', 'plugin-head-main');
            const name = el('span', 'plugin-name', group.label || '');
            name.title = group.label || '';
            name.setAttribute('data-fit', '');
            name.setAttribute('data-full', group.label || '');
            name.setAttribute('data-query', keyword);
            headMain.appendChild(name);
            if (group.badge) {
                headMain.appendChild(
                    el('span', 'list-badge list-badge-' + (group.tone || 'off'), group.badge)
                );
            }
            headMain.appendChild(
                el('span', 'plugin-count', entry.items.length + ' 个技能')
            );
            head.appendChild(headMain);
            section.appendChild(head);

            const rows = el('div', 'plugin-rows');
            for (const item of entry.items) {
                count += 1;
                const line = el(
                    'div',
                    'plugin-row' + (detailEnabled ? ' has-items' : '')
                );
                line.dataset.key = item.key;
                if (detailEnabled) {
                    line.setAttribute('aria-expanded', 'false');
                    line.tabIndex = 0;
                }
                line.appendChild(
                    detailEnabled ? el('span', 'plugin-chevron') : el('span', 'plugin-spacer')
                );
                const nameEl = el('span', 'skill-name', item.label || '');
                nameEl.title = item.label || '';
                nameEl.setAttribute('data-fit', '');
                nameEl.setAttribute('data-full', item.label || '');
                nameEl.setAttribute('data-query', keyword);
                line.appendChild(nameEl);
                const desc = el('span', 'plugin-item-desc', item.detail || '');
                desc.title = item.detail || '';
                desc.setAttribute('data-fit', '');
                desc.setAttribute('data-full', item.detail || '');
                desc.setAttribute('data-query', keyword);
                line.appendChild(desc);
                const checked =
                    state.values[item.key] !== undefined
                        ? !!state.values[item.key]
                        : !!item.checked;
                line.appendChild(makeSwitch({ key: item.key }, checked, ''));
                rows.appendChild(line);

                if (detailEnabled) {
                    const host = el('div', 'skill-detail');
                    host.hidden = true;
                    rows.appendChild(host);
                    const toggle = () => toggleDetail(item, line, host);
                    line.addEventListener('click', (e) => {
                        if (e.target.closest('.switch')) return;
                        toggle();
                    });
                    line.addEventListener('keydown', (e) => {
                        if (e.key !== 'Enter' && e.key !== ' ') return;
                        e.preventDefault();
                        toggle();
                    });
                }
            }
            section.appendChild(rows);
            list.appendChild(section);
        }
        empty.hidden = visible.length !== 0;
        if (!visible.length) {
            empty.textContent = keyword.trim()
                ? '未找到匹配「' + keyword.trim() + '」的技能'
                : row.empty || '没有匹配的技能';
        }
        summary.textContent = keyword.trim()
            ? '匹配 ' + count + ' 个技能'
            : row.total_text || '';
        fitAll(list);
        reportHeight();
    };

    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => {
            keyword = input.value;
            render();
        }, 150);
    });
    const reset = () => {
        input.value = '';
        clear.hidden = true;
        keyword = '';
        render();
    };
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        reset();
    });
    clear.addEventListener('click', () => {
        reset();
        input.focus();
    });

    render();
    return box;
}

function makeHooks(row) {
    const box = el('div', 'plugins');
    box.dataset.key = row.key;

    const toolbar = el('div', 'plugins-toolbar');
    const search = el('div', 'plugins-search');
    search.innerHTML = SEARCH_ICON;
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear', '×');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary');
    toolbar.appendChild(summary);
    if (row.add_action) {
        const add = el('button', 'action small hook-add', row.add_label || '添加');
        add.type = 'button';
        add.addEventListener('click', () => bridge && bridge.invoke(row.add_action));
        toolbar.appendChild(add);
    }
    box.appendChild(toolbar);

    const list = el('div', 'plugins-list');
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || '暂无 Hooks');
    empty.hidden = true;
    box.appendChild(empty);

    const groups = row.groups || [];
    let keyword = '';
    let timer = null;

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const filter = () => {
        const q = keyword.trim().toLowerCase();
        if (!q) return groups.map(group => ({ group, items: group.items || [] }));
        const out = [];
        for (const group of groups) {
            const hitGroup =
                matches(group.label, q) || matches(group.badge, q) || matches(group.key, q);
            const items = hitGroup
                ? group.items || []
                : (group.items || []).filter(it => matches(it.search, q));
            if (items.length) out.push({ group, items });
        }
        return out;
    };

    const isOff = (item) =>
        state.values[item.key] !== undefined ? !state.values[item.key] : item.checked === false;

    const render = () => {
        const visible = filter();
        list.textContent = '';
        let count = 0;
        for (const entry of visible) {
            const group = entry.group;
            const section = el('section', 'plugin-group');
            section.dataset.key = group.key;

            const head = el('div', 'plugin-head');
            const headMain = el('div', 'plugin-head-main');
            const name = el('span', 'plugin-name', group.label || '');
            name.title = group.label || '';
            headMain.appendChild(name);
            if (group.badge) {
                headMain.appendChild(el('span', 'list-badge list-badge-off', group.badge));
            }
            headMain.appendChild(el('span', 'plugin-count', entry.items.length + ' 个'));
            head.appendChild(headMain);
            section.appendChild(head);

            const rows = el('div', 'plugin-rows');
            for (const item of entry.items) {
                count += 1;
                const line = el('div', 'plugin-row hook-row');
                line.dataset.key = item.key;
                for (const tag of item.tags || []) {
                    const node = el('span', 'hook-tag hook-tag-' + (tag.tone || 'off'), tag.text);
                    node.title = tag.title || tag.text;
                    if (tag.wide) node.classList.add('hook-source');
                    line.appendChild(node);
                }
                const cmd = el('span', 'hook-cmd');
                cmd.setAttribute('data-fit', '');
                cmd.setAttribute('data-full', item.label || '');
                cmd.setAttribute('data-query', keyword);
                cmd.title = item.label || '';
                line.appendChild(cmd);
                if (item.switch !== false) {
                    const checked =
                        state.values[item.key] !== undefined
                            ? !!state.values[item.key]
                            : item.checked !== false;
                    line.appendChild(makeSwitch({ key: item.key }, checked, ''));
                }
                if (item.actions && item.actions.length) {
                    const actions = el('div', 'hook-actions');
                    for (const act of item.actions) {
                        const btn = el(
                            'button',
                            act.danger ? 'action small danger' : 'action small',
                            act.label
                        );
                        btn.type = 'button';
                        if (act.disabled) {
                            btn.disabled = true;
                            btn.title = act.hint || '';
                        } else {
                            btn.addEventListener('click', () => bridge && bridge.invoke(act.action));
                        }
                        actions.appendChild(btn);
                    }
                    line.appendChild(actions);
                }
                rows.appendChild(line);
            }
            section.appendChild(rows);
            list.appendChild(section);
        }
        empty.hidden = visible.length !== 0;
        if (!visible.length) {
            empty.textContent = keyword.trim()
                ? '未找到匹配「' + keyword.trim() + '」的 Hook'
                : row.empty || '暂无 Hooks';
        }
        let total = 0;
        let off = 0;
        for (const group of groups) {
            for (const item of group.items || []) {
                total += 1;
                if (isOff(item)) off += 1;
            }
        }
        summary.textContent = keyword.trim()
            ? '匹配 ' + count + ' 个'
            : row.total_text || ('共 ' + total + ' 个 · 停用 ' + off + ' 个');
        fitAll(list);
        reportHeight();
    };

    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => {
            keyword = input.value;
            render();
        }, 150);
    });
    const reset = () => {
        input.value = '';
        clear.hidden = true;
        keyword = '';
        render();
    };
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        reset();
    });
    clear.addEventListener('click', () => {
        reset();
        input.focus();
    });

    render();
    return box;
}

function makeMcp(row) {
    const box = el('div', 'plugins');
    box.dataset.key = row.key;

    const toolbar = el('div', 'plugins-toolbar');
    const search = el('div', 'plugins-search');
    search.innerHTML = SEARCH_ICON;
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear', '×');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary', row.summary || '');
    summary.setAttribute('data-mcp-summary', '');
    toolbar.appendChild(summary);
    if (row.global_key) {
        toolbar.appendChild(el('span', 'mcp-global-label', row.global_label || 'MCP 总开关'));
        toolbar.appendChild(
            makeSwitch({ key: row.global_key }, !!state.values[row.global_key], '')
        );
    }
    if (row.add_action) {
        const add = el('button', 'action small', row.add_label || '添加');
        add.type = 'button';
        add.addEventListener('click', () => bridge && bridge.invoke(row.add_action));
        toolbar.appendChild(add);
    }
    box.appendChild(toolbar);

    const list = el('div', 'plugins-list');
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || '暂无 MCP 服务器');
    empty.hidden = true;
    box.appendChild(empty);

    const groups = row.groups || [];
    let keyword = '';
    let timer = null;

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const filter = () => {
        const q = keyword.trim().toLowerCase();
        if (!q) return groups.map(group => ({ group, items: group.items || [] }));
        const out = [];
        for (const group of groups) {
            const hitGroup = matches(group.label, q);
            const items = hitGroup
                ? group.items || []
                : (group.items || []).filter(it => matches(it.search, q));
            if (items.length) out.push({ group, items });
        }
        return out;
    };

    const render = () => {
        const visible = filter();
        list.textContent = '';
        let count = 0;
        for (const entry of visible) {
            const group = entry.group;
            const section = el('section', 'plugin-group');
            section.dataset.key = group.key;

            const head = el('div', 'plugin-head');
            const headMain = el('div', 'plugin-head-main');
            const name = el('span', 'plugin-name', group.label || '');
            headMain.appendChild(name);
            headMain.appendChild(el('span', 'plugin-count', entry.items.length + ' 个'));
            head.appendChild(headMain);
            section.appendChild(head);

            const rows = el('div', 'plugin-rows');
            for (const item of entry.items) {
                count += 1;
                const line = el('div', 'mcp-row');
                line.dataset.key = item.key;

                const main = el('div', 'mcp-main');
                if (item.icon) {
                    const img = el('img', 'mcp-icon');
                    img.src = item.icon;
                    img.alt = '';
                    main.appendChild(img);
                }
                const text = el('div', 'mcp-text');
                const titleLine = el('div', 'mcp-title-line');
                const nameEl = el('span', 'mcp-name');
                nameEl.setAttribute('data-fit', '');
                nameEl.setAttribute('data-full', item.name || '');
                nameEl.setAttribute('data-query', keyword);
                nameEl.title = item.name || '';
                titleLine.appendChild(nameEl);
                const badge = el(
                    'span',
                    'list-badge list-badge-' + (item.tone || 'off') + ' mcp-badge',
                    item.badge || ''
                );
                badge.setAttribute('data-mcp-state', item.name || '');
                titleLine.appendChild(badge);
                text.appendChild(titleLine);
                const desc = el('div', 'mcp-desc');
                desc.setAttribute('data-fit', '');
                desc.setAttribute('data-full', item.desc || '');
                desc.setAttribute('data-query', keyword);
                desc.title = item.desc || '';
                text.appendChild(desc);
                main.appendChild(text);

                const tokens = el('span', 'mcp-tokens', item.tokens || '');
                tokens.setAttribute('data-mcp-tokens', item.name || '');
                main.appendChild(tokens);

                if (item.auth) {
                    const auth = el('button', 'action small mcp-auth', item.auth.label || '授权');
                    auth.type = 'button';
                    auth.dataset.action = item.auth.action || '';
                    auth.dataset.mcpAuth = item.name || '';
                    if (item.auth.danger) auth.classList.add('danger');
                    auth.addEventListener('click', () => {
                        if (auth.dataset.action) bridge && bridge.invoke(auth.dataset.action);
                    });
                    main.appendChild(auth);
                }

                if (item.switch !== false) {
                    const checked =
                        state.values[item.key] !== undefined
                            ? !!state.values[item.key]
                            : item.checked !== false;
                    main.appendChild(makeSwitch({ key: item.key }, checked, ''));
                }

                if (item.editable) {
                    const edit = el('button', 'action small', '编辑');
                    edit.type = 'button';
                    edit.addEventListener('click', () => bridge && bridge.invoke('mcp:edit:' + item.name));
                    main.appendChild(edit);
                    const del = el('button', 'action small danger', '删除');
                    del.type = 'button';
                    del.addEventListener('click', () => bridge && bridge.invoke('mcp:delete:' + item.name));
                    main.appendChild(del);
                }
                line.appendChild(main);

                if (item.cred) {
                    const cred = el('div', 'mcp-cred');
                    cred.appendChild(el('span', 'mcp-cred-label', item.cred.label || 'Key'));
                    const field = el('input', 'input mcp-cred-input');
                    field.type = 'password';
                    field.placeholder = item.cred.placeholder || '粘贴 Key 后自动保存';
                    field.value = item.cred.value || '';
                    field.dataset.key = 'mcp_cred:' + item.name;
                    const commit = () => bridge && bridge.setValue(field.dataset.key, field.value);
                    field.addEventListener('change', commit);
                    field.addEventListener('blur', commit);
                    cred.appendChild(field);
                    if (item.cred.get_url) {
                        const get = el('button', 'action small', '获取 Key');
                        get.type = 'button';
                        get.title = item.cred.get_url;
                        get.addEventListener('click', () =>
                            bridge && bridge.invoke('mcp:getkey:' + item.name)
                        );
                        cred.appendChild(get);
                    }
                    line.appendChild(cred);
                }
                rows.appendChild(line);
            }
            section.appendChild(rows);
            list.appendChild(section);
        }
        empty.hidden = visible.length !== 0;
        if (!visible.length) {
            empty.textContent = keyword.trim()
                ? '未找到匹配「' + keyword.trim() + '」的服务器'
                : row.empty || '暂无 MCP 服务器';
        }
        fitAll(list);
        reportHeight();
    };

    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => {
            keyword = input.value;
            render();
        }, 150);
    });
    const reset = () => {
        input.value = '';
        clear.hidden = true;
        keyword = '';
        render();
    };
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        reset();
    });
    clear.addEventListener('click', () => {
        reset();
        input.focus();
    });

    render();
    return box;
}

function makeProviders(row) {
    const box = el('div', 'plugins');
    box.dataset.key = row.key;

    const toolbar = el('div', 'plugins-toolbar');
    const search = el('div', 'plugins-search');
    search.innerHTML = SEARCH_ICON;
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索供应商 / 模型';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear', '×');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary', row.summary || '');
    toolbar.appendChild(summary);
    if (row.add_action) {
        const add = el('button', 'action small', row.add_label || '添加');
        add.type = 'button';
        add.addEventListener('click', () => bridge && bridge.invoke(row.add_action));
        toolbar.appendChild(add);
    }
    box.appendChild(toolbar);

    const list = el('div', 'plugins-list');
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || '暂无供应商');
    empty.hidden = true;
    box.appendChild(empty);

    const groups = row.groups || [];
    let keyword = '';
    let timer = null;

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const filter = () => {
        const q = keyword.trim().toLowerCase();
        if (!q) return groups.map(group => ({ group, items: group.items || [] }));
        const out = [];
        for (const group of groups) {
            const items = (group.items || []).filter(it => matches(it.search, q));
            if (items.length) out.push({ group, items });
        }
        return out;
    };

    const render = () => {
        const visible = filter();
        list.textContent = '';
        let count = 0;
        for (const entry of visible) {
            const group = entry.group;
            const section = el('section', 'plugin-group');
            section.dataset.key = group.key;

            const head = el('div', 'plugin-head provider-group-head');
            const headMain = el('div', 'plugin-head-main');
            const anchor = el('span', 'provider-group-anchor');
            anchor.style.background = group.color || 'var(--text-muted)';
            headMain.appendChild(anchor);
            headMain.appendChild(el('span', 'plugin-name', group.label || ''));
            head.appendChild(headMain);
            section.appendChild(head);

            const rows = el('div', 'plugin-rows');
            for (const item of entry.items) {
                count += 1;
                const line = el('div', 'provider-row');
                line.dataset.key = item.key;
                line.dataset.provider = item.id || '';
                line.dataset.default = item.default ? 'true' : 'false';
                line.tabIndex = 0;

                if (item.icon) {
                    const img = el('img', 'provider-avatar-img');
                    img.src = item.icon;
                    img.alt = '';
                    line.appendChild(img);
                } else {
                    const avatar = el('span', 'provider-avatar', item.letter || '?');
                    avatar.style.background = item.color || '#0078d4';
                    line.appendChild(avatar);
                }

                const text = el('div', 'provider-text');
                const titleLine = el('div', 'provider-title-line');
                const name = el('span', 'provider-name');
                name.setAttribute('data-fit', '');
                name.setAttribute('data-full', item.name || '');
                name.setAttribute('data-query', keyword);
                name.title = item.name || '';
                titleLine.appendChild(name);
                if (item.default) {
                    titleLine.appendChild(el('span', 'list-badge list-badge-ok', '默认'));
                }
                text.appendChild(titleLine);
                if (item.desc) {
                    const desc = el('div', 'provider-desc', item.desc);
                    desc.title = item.desc;
                    text.appendChild(desc);
                }
                line.appendChild(text);

                if (item.dot) {
                    const dot = el('span', 'provider-dot');
                    dot.style.background = item.dot;
                    dot.title = item.dot_title || '';
                    line.appendChild(dot);
                }

                const actions = el('div', 'provider-actions');
                const edit = el('button', 'action small', '编辑');
                edit.type = 'button';
                edit.addEventListener('click', (e) => {
                    e.stopPropagation();
                    bridge && bridge.invoke('provider:edit:' + item.id);
                });
                actions.appendChild(edit);
                const del = el('button', 'action small danger', '删除');
                del.type = 'button';
                del.addEventListener('click', (e) => {
                    e.stopPropagation();
                    bridge && bridge.invoke('provider:delete:' + item.id);
                });
                actions.appendChild(del);
                line.appendChild(actions);

                const select = () => bridge && bridge.invoke('provider:select:' + item.id);
                line.addEventListener('click', select);
                line.addEventListener('keydown', (e) => {
                    if (e.key !== 'Enter' && e.key !== ' ') return;
                    e.preventDefault();
                    select();
                });
                rows.appendChild(line);
            }
            section.appendChild(rows);
            list.appendChild(section);
        }
        empty.hidden = visible.length !== 0;
        if (!visible.length) {
            empty.textContent = keyword.trim()
                ? '未找到匹配「' + keyword.trim() + '」的供应商'
                : row.empty || '暂无供应商';
        }
        if (row.total_text) summary.textContent = row.total_text;
        fitAll(list);
        reportHeight();
    };

    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => {
            keyword = input.value;
            render();
        }, 150);
    });
    const reset = () => {
        input.value = '';
        clear.hidden = true;
        keyword = '';
        render();
    };
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        reset();
    });
    clear.addEventListener('click', () => {
        reset();
        input.focus();
    });

    render();
    return box;
}

function makeInput(row) {
    const wrap = el('div', 'row');
    const text = el('div', 'row-text');
    text.appendChild(el('div', 'row-title', row.title || ''));
    if (row.desc) text.appendChild(el('div', 'row-desc', row.desc));
    wrap.appendChild(text);

    const ctrl = el('div', 'row-control input-control');
    const input = el('input', 'input');
    input.type = row.password ? 'password' : 'text';
    input.placeholder = row.placeholder || '';
    input.value = state.values[row.key] != null ? state.values[row.key] : '';
    input.dataset.key = row.key;
    if (row.readonly) input.disabled = true;
    if (row.mono) input.classList.add('mono');
    const commit = () => bridge && bridge.setValue(row.key, input.value);
    input.addEventListener('change', commit);
    input.addEventListener('blur', commit);
    ctrl.appendChild(input);
    for (const btn of row.buttons || []) {
        const b = el('button', btn.danger ? 'action small danger' : 'action small', btn.label);
        b.type = 'button';
        b.addEventListener('click', () => bridge && bridge.invoke(btn.action));
        ctrl.appendChild(b);
    }
    wrap.appendChild(ctrl);
    return wrap;
}

function makeModels(row) {
    const box = el('div', 'models');
    box.dataset.key = row.key;

    let items = (row.items || []).slice();
    let keyword = '';
    let onlyEnabled = false;
    let sortKey = '';
    let sortDesc = false;
    let timer = null;

    const toolbar = el('div', 'models-toolbar');
    const search = el('div', 'plugins-search');
    search.innerHTML = SEARCH_ICON;
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索模型';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear', '×');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);

    const only = el('button', 'action small models-toggle', '仅启用');
    only.type = 'button';
    only.dataset.active = 'false';
    only.addEventListener('click', () => {
        onlyEnabled = !onlyEnabled;
        only.dataset.active = onlyEnabled ? 'true' : 'false';
        render();
    });
    toolbar.appendChild(only);

    const sortSel = el('select', 'select models-sort');
    for (const opt of row.sort_options || []) {
        const o = el('option', null, opt.label || opt.value);
        o.value = opt.value;
        sortSel.appendChild(o);
    }
    sortSel.addEventListener('change', () => {
        if (sortKey === sortSel.value) sortDesc = !sortDesc;
        else {
            sortKey = sortSel.value;
            sortDesc = false;
        }
        render();
    });
    toolbar.appendChild(sortSel);

    const summary = el('div', 'plugins-summary');
    toolbar.appendChild(summary);
    box.appendChild(toolbar);

    const batch = el('div', 'models-batch');
    for (const b of row.batch_actions || []) {
        const btn = el('button', b.danger ? 'action small danger' : 'action small', b.label);
        btn.type = 'button';
        btn.addEventListener('click', () => {
            const names = [...box.querySelectorAll('.model-row[data-selected="true"]')].map(
                r => r.dataset.model
            );
            if (!names.length) return;
            bridge && bridge.invoke(b.action + ':' + JSON.stringify(names));
        });
        batch.appendChild(btn);
    }
    if (row.add_action) {
        const addInput = el('input', 'input models-add-input');
        addInput.type = 'text';
        addInput.placeholder = row.add_placeholder || '输入模型名，回车添加';
        const doAdd = () => {
            const value = addInput.value.trim();
            if (!value) return;
            addInput.value = '';
            bridge && bridge.invoke(row.add_action + ':' + value);
        };
        addInput.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter') return;
            e.preventDefault();
            doAdd();
        });
        batch.appendChild(addInput);
        const addBtn = el('button', 'action small', '添加');
        addBtn.type = 'button';
        addBtn.addEventListener('click', doAdd);
        batch.appendChild(addBtn);
    }
    box.appendChild(batch);

    const list = el('div', 'models-list');
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || '暂无模型');
    empty.hidden = true;
    box.appendChild(empty);

    const candidates = el('div', 'models-candidates');
    const candHead = el('button', 'models-cand-head', '候选模型（' + (row.candidates || []).length + '）');
    candHead.type = 'button';
    candHead.setAttribute('aria-expanded', 'false');
    const candBody = el('div', 'models-cand-body');
    candBody.hidden = true;
    candHead.addEventListener('click', () => {
        const open = candHead.getAttribute('aria-expanded') === 'true';
        candHead.setAttribute('aria-expanded', open ? 'false' : 'true');
        candBody.hidden = open;
        reportHeight();
    });
    for (const cand of row.candidates || []) {
        const chip = el('button', 'models-cand-chip', cand.name);
        chip.type = 'button';
        chip.title = cand.reason || '';
        chip.addEventListener('click', () =>
            bridge && bridge.invoke('pe:model:restore:' + cand.name)
        );
        candBody.appendChild(chip);
    }
    candidates.appendChild(candHead);
    candidates.appendChild(candBody);
    box.appendChild(candidates);

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const visible = () => {
        const q = keyword.trim().toLowerCase();
        let out = items;
        if (q) out = out.filter(it => matches(it.name, q));
        if (onlyEnabled) out = out.filter(it => it.enabled);
        if (sortKey === 'name') {
            out = out.slice().sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
        } else if (sortKey) {
            const price = (it) => {
                const v = it.cost && it.cost[sortKey];
                return typeof v === 'number' && v >= 0 ? v : null;
            };
            out = out.slice().sort((a, b) => {
                const pa = price(a);
                const pb = price(b);
                if (pa == null && pb == null) return 0;
                if (pa == null) return 1;
                if (pb == null) return -1;
                return pa - pb;
            });
        }
        if (sortDesc) out = out.slice().reverse();
        return out;
    };

    const render = () => {
        const rows = visible();
        list.textContent = '';
        for (const item of rows) {
            const line = el('div', 'model-row');
            line.dataset.model = item.name;
            line.dataset.enabled = item.enabled ? 'true' : 'false';
            line.dataset.selected = 'false';

            const check = el('span', 'model-check');
            check.addEventListener('click', (e) => {
                e.stopPropagation();
                const next = line.dataset.selected !== 'true';
                line.dataset.selected = next ? 'true' : 'false';
            });
            line.appendChild(check);

            const text = el('div', 'model-text');
            const name = el('div', 'model-name');
            name.setAttribute('data-fit', '');
            name.setAttribute('data-full', item.name);
            name.setAttribute('data-query', keyword);
            name.title = item.name;
            text.appendChild(name);
            if (item.meta) text.appendChild(el('div', 'model-meta', item.meta));
            line.appendChild(text);

            if (item.dup) line.appendChild(el('span', 'list-badge list-badge-warn', '重复'));

            if (item.caps_action) {
                const caps = el('button', 'action small', '能力');
                caps.type = 'button';
                caps.addEventListener('click', (e) => {
                    e.stopPropagation();
                    bridge && bridge.invoke(item.caps_action);
                });
                line.appendChild(caps);
            }

            const del = el('button', 'action small danger', '删除');
            del.type = 'button';
            del.addEventListener('click', (e) => {
                e.stopPropagation();
                bridge && bridge.invoke('pe:model:delete:' + item.name);
            });
            line.appendChild(del);

            line.appendChild(
                makeSwitch({ key: 'pe:model_on:' + item.name }, item.enabled, '')
            );
            list.appendChild(line);
        }
        empty.hidden = rows.length !== 0;
        if (!rows.length) {
            empty.textContent = keyword.trim()
                ? '未找到匹配「' + keyword.trim() + '」的模型'
                : row.empty || '暂无模型';
        }
        const off = items.filter(it => !it.enabled).length;
        summary.textContent =
            (row.total_text_prefix || '共 ') +
            items.length +
            ' 个 · 停用 ' +
            off +
            ' 个' +
            (keyword.trim() || onlyEnabled ? ' · 显示 ' + rows.length + ' 个' : '');
        fitAll(list);
        reportHeight();
    };

    box.__setItems = (next) => {
        items = (next || []).slice();
        render();
    };

    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => {
            keyword = input.value;
            render();
        }, 150);
    });
    const reset = () => {
        input.value = '';
        clear.hidden = true;
        keyword = '';
        render();
    };
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        reset();
    });
    clear.addEventListener('click', () => {
        reset();
        input.focus();
    });

    render();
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

    if (row.type === 'plugins') {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makePlugins(row));
        return wrap;
    }

    if (row.type === 'groups') {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makeGroups(row));
        return wrap;
    }

    if (row.type === 'hooks') {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makeHooks(row));
        return wrap;
    }

    if (row.type === 'mcp') {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makeMcp(row));
        return wrap;
    }

    if (row.type === 'providers') {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makeProviders(row));
        return wrap;
    }

    if (row.type === 'input') {
        return makeInput(row);
    }

    if (row.type === 'models') {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makeModels(row));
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
        if ((section.rows || []).some(r => r.type === 'plugins')) sec.classList.add('section-hero');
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
        if (section.desc) sec.appendChild(el('div', 'section-desc', section.desc));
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
    fitAll(document.getElementById('root'));
    reportHeight();
};
// 插件组件列表：懒加载的细项回填
window.__setPluginChildren = function (compKey, items) {
    const box = document.querySelector('.plugins');
    if (box && box.__setChildren) box.__setChildren(compKey, items || []);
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
// MCP 连接状态：按服务器名就地改徽章（3s 轮询，不重建列表）
window.__setMcpState = function (name, text, tone) {
    const node = document.querySelector('[data-mcp-state="' + name + '"]');
    if (!node) return;
    node.textContent = text || '';
    node.className = 'list-badge list-badge-' + (tone || 'off') + ' mcp-badge';
    reportHeight();
};
// 批量版：[[name, text, tone], ...] 一次调用更新所有行
window.__setMcpStates = function (items) {
    for (const it of items || []) window.__setMcpState(it[0], it[1], it[2]);
};
// MCP 行内 token 占用
window.__setMcpTokens = function (name, text) {
    const node = document.querySelector('[data-mcp-tokens="' + name + '"]');
    if (node) node.textContent = text || '';
};
window.__setMcpTokensMap = function (counts) {
    for (const name of Object.keys(counts || {})) window.__setMcpTokens(name, counts[name]);
};
// MCP 授权按钮：文案/动作/配色三态切换（授权 → 中止 → 解绑）
window.__setMcpAuth = function (name, label, action, danger) {
    const btn = document.querySelector('[data-mcp-auth="' + name + '"]');
    if (!btn) return;
    btn.textContent = label || '';
    btn.dataset.action = action || '';
    btn.classList.toggle('danger', !!danger);
};
// MCP 摘要（服务器计数 + token 占用）
window.__setMcpSummary = function (text) {
    const node = document.querySelector('[data-mcp-summary]');
    if (node) node.textContent = text || '';
};
// 内滚位置：scroll 时上报（切走重建后恢复），resume 时按记录回滚
let scrollReportTimer = null;
window.addEventListener('scroll', () => {
    if (scrollReportTimer) return;
    scrollReportTimer = setTimeout(() => {
        scrollReportTimer = null;
        bridge && bridge.setScrollTop(Math.round(window.scrollY || 0));
    }, 200);
}, { passive: true });
window.__restoreScroll = function (y) {
    window.scrollTo(0, y || 0);
};
// 供应商默认项切换：只改行高亮与「默认」徽章，不重建列表
window.__setProviderDefault = function (configId) {
    for (const row of document.querySelectorAll('.provider-row')) {
        const isDefault = row.dataset.provider === configId;
        row.dataset.default = isDefault ? 'true' : 'false';
        const titleLine = row.querySelector('.provider-title-line');
        if (!titleLine) continue;
        const badge = titleLine.querySelector('.list-badge');
        if (isDefault && !badge) {
            titleLine.appendChild(el('span', 'list-badge list-badge-ok', '默认'));
        } else if (!isDefault && badge) {
            badge.remove();
        }
    }
    reportHeight();
};
// 模型列表：Python 侧状态变更后回推完整列表（不重建文档）
window.__setModels = function (items) {
    const box = document.querySelector('.models');
    if (box && box.__setItems) box.__setItems(items || []);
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
window.__setValues = function (values) {
    for (const key of Object.keys(values || {})) window.__setValue(key, values[key]);
};
// 权威值回推：配置写入失败/被回滚时，让界面跟着回到真实状态
window.__setValue = function (key, value) {
    state.values[key] = value;
    const node = document.querySelector('[data-key="' + key + '"]');
    if (!node) return;
    if (node.classList.contains('switch')) {
        node.setAttribute('aria-checked', value ? 'true' : 'false');
        let parent = node.parentElement;
        while (parent && !parent.classList.contains('plugins')) parent = parent.parentElement;
        if (parent && parent.__refreshSummary) parent.__refreshSummary();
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
// 宽度变化后重新做文本省略（Servo 无 text-overflow，需按新宽度重算）
let refitTimer = null;
new ResizeObserver(() => {
    reportHeight();
    if (refitTimer) clearTimeout(refitTimer);
    refitTimer = setTimeout(() => fitAll(document.getElementById('root')), 120);
}).observe(document.body);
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


def _committed_height_for(content: int, cap: int, viewport: int) -> tuple[int, bool]:
    """内容高度 → (提交高度, 是否改为区块内滚动)

    超过 Servo 单帧纹理上限时必须把视图压回一屏，让网页自己滚；
    否则 WebRender 创建超大表面会直接 panic。
    """
    if content > cap:
        return max(320, int(viewport) - 4), True
    return int(content), False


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
        # 超长页面改为区块内滚动时置 False：wheel 留给 Servo 自己滚文档
        self.enabled = True

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if not self.enabled or event.type() != QEvent.Wheel:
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

    @pyqtSlot(str, result=str)
    def pluginIndex(self, key: str) -> str:
        """细项搜索索引：首次搜索时按需构建（全量枚举约 400ms，不能进首屏）"""
        try:
            return json.dumps(self._page.index_payload(key), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001 - 索引失败退化为只搜插件/组件名
            logger.warning(f"[WebSettings] 搜索索引构建失败: {e}")
            return "{}"

    @pyqtSlot(str, str, result=str)
    def detail(self, key: str, name: str) -> str:
        """技能等条目的详情（HTML + 文件清单）"""
        try:
            return json.dumps(self._page.detail_payload(key, name), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 读取详情失败 {key}:{name}: {e}")
            return json.dumps({"error": "读取失败"}, ensure_ascii=False)

    @pyqtSlot(str, str, str, result=str)
    def detailFile(self, key: str, name: str, rel: str) -> str:
        """详情内单个文件内容"""
        try:
            return json.dumps(self._page.file_payload(key, name, rel), ensure_ascii=False)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 读取文件失败 {key}:{name}:{rel}: {e}")
            return json.dumps({"error": "读取失败"}, ensure_ascii=False)


    @pyqtSlot(int)
    def reportHeight(self, height: int) -> None:
        self._page.commit_height(height)

    @pyqtSlot(int)
    def setScrollTop(self, y: int) -> None:
        """内滚页面持续上报 scrollTop（切走重建后据此恢复）"""
        self._page._inner_scroll_top = max(0, int(y))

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
    _VIEW_RETENTION_MS = 8000

    def __init__(
        self,
        schema: dict,
        *,
        values_provider: Callable[[], dict[str, Any]],
        writers: dict[str, Callable[[str], None]],
        actions: dict[str, Callable[[], None]] | None = None,
        index_providers: dict[str, Callable[[], Any]] | None = None,
        detail_providers: dict[str, Callable[[str], Any]] | None = None,
        file_providers: dict[str, Callable[[str, str], Any]] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._schema = schema
        self._values_provider = values_provider
        self._writers = writers
        self._actions = actions or {}
        self._index_providers = index_providers or {}
        self._detail_providers = detail_providers or {}
        self._file_providers = file_providers or {}
        self._committed_height = 0
        self._content_height = 0
        self._inner_scroll = False
        self._applying_height = False
        self._hooked_viewport = None
        self.menu_open = False
        self._loading = False
        self._pending_load = False
        # 切走后短暂保留 view：快速返回可复用，超时后销毁以回收资源
        self._suspended = False
        # resume 占位：切回时先保持上次高度，避免首帧（空文档）把布局抽扁
        self._placeholder_height = 0
        self._resume_until = 0.0
        self._watched_scroll_area: QAbstractScrollArea | None = None
        self._suspend_timer = QTimer(self)
        self._suspend_timer.setSingleShot(True)
        self._suspend_timer.setInterval(self._VIEW_RETENTION_MS)
        self._suspend_timer.timeout.connect(self._suspend_view)
        # 滚动位置：切走时记住，切回重建后恢复（外层滚动条 + 内滚 scrollTop）
        self._saved_scroll = 0
        self._saved_inner_scroll = 0
        self._inner_scroll_top = 0
        self._scroll_restore = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout

        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._create_view()
        self.load()

    def _create_view(self) -> None:
        """建 Servo view + 通道（首次构造与 resume 共用）"""
        # 复用全应用共享的 Servo 宿主（与聊天正文同一个进程），不再为设置页
        # 单开进程。chat_servo_owner 在 DRIFOX_SHARED_SERVO=0 时返回 None，
        # 此时 ServoView 自动退回独立进程。
        self._view = ServoView(self, transparent=True, chat_owner=chat_servo_owner(self))
        self._layout.addWidget(self._view, 1)
        self._wheel_forwarder = _WheelForwarder(self._view, self)
        self._view.installEventFilter(self._wheel_forwarder)

        self._channel = QWebChannel(self)
        self._bridge = SettingsPageBridge(self)
        self._channel.registerObject(self._CHANNEL_OBJECT, self._bridge)
        self._transport = LocalDocumentTransport(self._view, self._channel, self._CONNECT_FUNCTION)
        self._view.loadFinished.connect(self._on_load_finished)

    def _suspend_view(self) -> None:
        """保留期结束后销毁 Servo view，只留 schema 与回调

        实测每个网页子页常驻 20~100MB（servo 宿主专用工作集），切走不回收；
        设置页有 12 个子页，全逛一遍可吃掉 500MB+。切页时卸掉 view，
        回来 resume 重建（约 300ms）。
        """
        if self._suspended or self._view is None:
            return
        self._suspend_timer.stop()
        self._suspended = True
        self._loading = False
        self._pending_load = False
        self._placeholder_height = self._committed_height
        self._committed_height = 0
        self._content_height = 0
        # 记住滚动位置：外层滚动条现取；内滚 scrollTop 由 JS scroll 事件持续上报
        area = self._outer_area()
        if area is not None:
            self._saved_scroll = area.verticalScrollBar().value()
        self._saved_inner_scroll = self._inner_scroll_top
        view = self._view
        self._view = None
        self._transport = None
        self._bridge = None
        self._channel = None
        self._wheel_forwarder = None
        try:
            view.setParent(None)
            view.deleteLater()
        except RuntimeError:
            pass
        self.setFixedHeight(0)

    def _resume_view(self) -> None:
        """切回：重建 view 并重载当前 schema"""
        self._suspend_timer.stop()
        if not self._suspended:
            self._sync_render_visibility()
            return
        self._suspended = False
        self._resume_until = time.monotonic() + 1.0
        self._inner_scroll_top = 0
        self._scroll_restore = self._saved_scroll
        if self._placeholder_height:
            self.setFixedHeight(self._placeholder_height)
        self._create_view()
        self.load()
        self._sync_render_visibility()

    def _watch_scroll_area(self) -> None:
        area = self._outer_area()
        if area is self._watched_scroll_area:
            return
        previous = self._watched_scroll_area
        if previous is not None:
            previous.verticalScrollBar().valueChanged.disconnect(self._sync_render_visibility)
        self._watched_scroll_area = area
        if area is not None:
            area.verticalScrollBar().valueChanged.connect(self._sync_render_visibility)

    def _sync_render_visibility(self, *_args) -> None:
        """暂停视口外设置页的帧更新，进入视口后恢复。"""
        view = self._view
        if view is None or self._suspended:
            return
        area = self._watched_scroll_area
        visible = self.isVisible()
        if visible and area is not None:
            viewport = area.viewport()
            page_rect = QRect(self.mapTo(viewport, QPoint(0, 0)), self.size())
            visible = page_rect.intersects(viewport.rect())
        view.setFramesPaused(not visible)

    def _run_js(self, script: str) -> None:
        """执行页面脚本（view 已销毁时静默跳过）"""
        view = self._view
        if view is None:
            return
        try:
            view.runJavaScript(script)
        except RuntimeError:
            pass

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
        if self._view is None:
            return
        self._loading = True
        self._view.setHtml(_document(self._schema))
        self._transport.bind_document(self._view.url())

    def _on_load_finished(self, ok: bool) -> None:
        self._loading = False
        if self._saved_inner_scroll and self._view is not None:
            # 内滚页面：重建后恢复到切走时的 scrollTop
            self._run_js(f"window.__restoreScroll && window.__restoreScroll({int(self._saved_inner_scroll)})")
            self._saved_inner_scroll = 0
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
        self._run_js(f"window.__applyTheme && window.__applyTheme({css})")

    def push_value(self, key: str, value: Any) -> None:
        """把某个键的权威值推回页面（写配置失败或开关被回滚时用）

        界面上的开关在点击瞬间就翻过去了，配置侧若拒绝（平台不支持、UAC
        取消），必须把它拉回来，否则用户以为改成功了。
        """
        self._run_js(
            f"window.__setValue && window.__setValue({json.dumps(key)}, {json.dumps(value)})"
        )

    def push_values(self, values: dict) -> None:
        """批量回推权威值（云同步/多窗口状态对齐）"""
        self._run_js(
            f"window.__setValues && window.__setValues({json.dumps(values, ensure_ascii=False)})"
        )

    def index_payload(self, key: str) -> Any:
        """按行键构建搜索索引（懒调用，结果由 JS 侧缓存）"""
        provider = self._index_providers.get(key)
        return provider() if provider is not None else {}

    def detail_payload(self, key: str, name: str) -> Any:
        """按行键取条目详情（技能内容 + 文件清单）"""
        provider = self._detail_providers.get(key)
        return provider(name) if provider is not None else {}

    def file_payload(self, key: str, name: str, rel: str) -> Any:
        """按行键取详情内单个文件内容"""
        provider = self._file_providers.get(key)
        return provider(name, rel) if provider is not None else {}

    def set_children(self, key: str, children: list) -> None:
        """回填插件组件列表的懒加载细项"""
        self._run_js(
            "window.__setPluginChildren && window.__setPluginChildren("
            f"{json.dumps(key)}, {json.dumps(children, ensure_ascii=False)})"
        )

    def set_status(self, key: str, text: str) -> None:
        """更新只读状态文本"""
        self._run_js(
            f"window.__setStatus && window.__setStatus({json.dumps(key)}, {json.dumps(text)})"
        )

    def set_badge(self, key: str, text: str, tone: str = "off") -> None:
        """更新状态徽章（开关联动时用）"""
        self._run_js(
            "window.__setBadge && window.__setBadge("
            f"{json.dumps(key)}, {json.dumps(text)}, {json.dumps(tone)})"
        )

    def call_js(self, function: str, *args: Any) -> None:
        """调用页面上的全局函数（增量更新专用，参数按 JSON 序列化）"""
        payload = json.dumps(list(args), ensure_ascii=False)
        self._run_js(f"window.{function} && window.{function}.apply(null, {payload})")

    def set_list_playing(self, list_key: str, index: int) -> None:
        """把紧凑列表里第 index 项标成「正在播放」"""
        self._run_js(
            f"window.__setListPlaying && window.__setListPlaying({json.dumps(list_key)}, {int(index)})"
        )

    def set_row_desc(self, key: str, desc: str) -> None:
        """更新某一行的说明文字（播放中等瞬时状态，不写配置）"""
        self._run_js(
            f"window.__setRowDesc && window.__setRowDesc({json.dumps(key)}, {json.dumps(desc)})"
        )

    def set_action_state(self, action: str, busy: bool, label: str = "") -> None:
        """切换某个动作按钮的忙碌态（长任务期间禁用并改文案）"""
        self._run_js(
            "window.__setActionState && window.__setActionState("
            f"{json.dumps(action)}, {'true' if busy else 'false'}, {json.dumps(label)})"
        )

    def commit_height(self, height: int) -> None:
        """内容高度回报：不超 Servo 单帧纹理上限，超出则改为区块内滚动

        外观页这类超长页面（主题墙）实测可达 17019px，超过 WebRender
        16384px 的物理纹理上限会直接把宿主 panic 成错误页。
        """
        content = max(0, int(height))
        if (
            self._placeholder_height
            and content < self._placeholder_height
            and time.monotonic() < self._resume_until
        ):
            # resume 首帧（空文档）报小高度：保持占位，等完整内容高度
            return
        if content == self._content_height:
            return
        self._content_height = content
        self._apply_height()

    def _outer_area(self) -> QAbstractScrollArea | None:
        widget = self.parentWidget()
        while widget is not None:
            if isinstance(widget, QAbstractScrollArea):
                return widget
            widget = widget.parentWidget()
        return None

    def _height_cap(self) -> int:
        """当前宽度/缩放下的逻辑高度上限（物理纹理 + 单帧面积）"""
        try:
            from app.widgets.card_viewers import CodeWebViewer

            try:
                dpr = float(self.devicePixelRatioF()) or 1.0
            except Exception:  # noqa: BLE001
                dpr = 1.0
            return CodeWebViewer.surface_height_limit(max(1, self.width()), dpr)
        except Exception:  # noqa: BLE001 - 取不到上限时给个保守值
            return 12000

    def _apply_height(self) -> None:
        if self._content_height <= 0 or self._applying_height:
            return
        cap = self._height_cap()
        inner = self._content_height > cap
        viewport = 0
        if inner:
            area = self._outer_area()
            if area is not None:
                # 扣掉网页区块在页内的顶部偏移（页标题/边距）：让区块正好填满
                # 剩余视口，外层不必再为它多出一段滚动条
                container = area.widget()
                top = self.mapTo(container, QPoint(0, 0)).y() if container is not None else 0
                viewport = max(320, area.viewport().height() - max(0, top))
            else:
                viewport = 640
        target, inner = _committed_height_for(self._content_height, cap, viewport)
        self._inner_scroll = inner
        if self._wheel_forwarder is not None:
            self._wheel_forwarder.enabled = not inner
        if target == self._committed_height:
            return
        self._applying_height = True
        try:
            self._committed_height = target
            self.setFixedHeight(target)
        finally:
            self._applying_height = False
        QTimer.singleShot(0, self._sync_render_visibility)
        if self._scroll_restore is not None:
            # 高度已恢复：把外层滚动条拉回切走时的位置
            area = self._outer_area()
            if area is not None:
                area.verticalScrollBar().setValue(self._scroll_restore)
            self._scroll_restore = None

    def _hook_viewport(self) -> None:
        """盯住外层滚动区视口高度：内滚模式下区块要跟着视口变高"""
        area = self._outer_area()
        if area is None:
            return
        viewport = area.viewport()
        if viewport is self._hooked_viewport:
            self._apply_height()
            return
        if self._hooked_viewport is not None:
            try:
                self._hooked_viewport.removeEventFilter(self)
            except Exception:  # noqa: BLE001
                pass
        self._hooked_viewport = viewport
        viewport.installEventFilter(self)
        self._apply_height()

    def showEvent(self, event):  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._watch_scroll_area()
        self._resume_view()
        self._hook_viewport()

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        super().hideEvent(event)
        self._sync_render_visibility()
        if not self._suspended:
            self._suspend_timer.start()

    def resizeEvent(self, event):  # noqa: N802 - Qt 回调
        super().resizeEvent(event)
        self._apply_height()

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if obj is self._hooked_viewport and event.type() == QEvent.Resize:
            self._apply_height()
            self._sync_render_visibility()
        elif obj is self._hooked_viewport and event.type() in (QEvent.Show, QEvent.Hide):
            self._sync_render_visibility()
        return super().eventFilter(obj, event)
