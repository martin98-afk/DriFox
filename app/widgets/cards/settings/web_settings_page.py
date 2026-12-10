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
.radio[aria-checked="true"] { border-color: var(--accent); background: var(--selected); }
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

    const menu = el('ul', 'menu');
    menu.setAttribute('role', 'listbox');
    menu.hidden = true;

    const items = options.map((opt, idx) => {
        const li = el('li', null, opt.label);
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
    }

    function close(refocus) {
        if (menu.hidden) return;
        menu.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        document.removeEventListener('mousedown', onDocDown, true);
        if (refocus) btn.focus();
    }

    function onDocDown(e) {
        if (!wrap.contains(e.target)) close(false);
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

function makeAction(row) {
    const btn = el('button', 'action', row.label || '执行');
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
    const text = el('div', 'row-text');
    text.appendChild(title);
    if (row.desc) text.appendChild(el('div', 'row-desc', row.desc));
    wrap.appendChild(text);

    const ctrl = el('div', 'row-control');
    if (row.type === 'switch') ctrl.appendChild(makeSwitch(row, !!state.values[row.key], titleId));
    else if (row.type === 'select') ctrl.appendChild(makeSelect(row, state.values[row.key], titleId));
    else if (row.type === 'button') ctrl.appendChild(makeAction(row));
    wrap.appendChild(ctrl);
    return wrap;
}

function render() {
    const root = document.getElementById('root');
    root.textContent = '';
    rowSeq = 0;
    for (const section of state.sections) {
        const sec = el('section', 'section');
        if (section.title) sec.appendChild(el('h2', 'section-title', section.title));
        for (const row of section.rows) sec.appendChild(makeRow(row));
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
    """

    def __init__(self, view: QWidget, parent: QObject | None = None):
        super().__init__(parent)
        self._view = view

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        if event.type() != QEvent.Wheel:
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

        self.load()

    # ── 数据 ──────────────────────────────────────────────

    def snapshot(self) -> dict:
        return {"sections": self._schema.get("sections", []), "values": self._values_provider()}

    def apply_value(self, key: str, value: str) -> None:
        writer = self._writers.get(key)
        if writer is None:
            logger.warning(f"[WebSettings] 未注册的配置键: {key}")
            return
        try:
            writer(value)
        except Exception as e:  # noqa: BLE001 - 写配置失败不回滚 UI 里的开关会误导
            logger.warning(f"[WebSettings] 写入 {key} 失败: {e}")

    def run_action(self, action: str) -> None:
        handler = self._actions.get(action)
        if handler is None:
            logger.warning(f"[WebSettings] 未注册的动作: {action}")
            return
        try:
            handler()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WebSettings] 动作 {action} 失败: {e}")

    # ── 渲染 ──────────────────────────────────────────────

    def load(self) -> None:
        self._view.setHtml(_document(self._schema))
        self._transport.bind_document(self._view.url())

    def reload(self) -> None:
        """重载页面（结构变化后由宿主调用；主题刷新走 refresh_style）"""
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
