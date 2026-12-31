# -*- coding: utf-8 -*-
"""表单输入行与模型列表渲染器（服务商编辑页）"""

NAME = "models"

STYLE = """/* 服务商编辑表单：紧凑字段行（标签右对齐 + 输入框），对齐 Qt 版密度 */
.pe-field {
    display: flex;
    align-items: center;
    gap: 12px;
    min-height: 40px;
    padding: 4px 2px;
    border-bottom: 1px solid var(--border);
}
.pe-field:last-child { border-bottom: 0; }
.pe-field .pe-label {
    flex: 0 0 88px;
    text-align: right;
    font-size: .86em;
    color: var(--text-secondary);
    white-space: nowrap;
}
.pe-field .pe-value { flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; }
.pe-field .input { flex: 1; min-width: 0; height: 32px; font-size: .88em; }
.pe-field .input.mono { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: .84em; }
.pe-field .pe-icon { flex: 0 0 auto; width: 22px; height: 22px; border-radius: var(--r-xs); }
.pe-field .pe-readonly { font-size: .9em; color: var(--text); }
.pe-field .action.small { min-height: 30px; padding: 0 12px; }
.pe-field .switch { flex: 0 0 auto; }
.pe-field .dropdown { flex: 0 1 260px; min-width: 0; }
.pe-field .dropdown .select { width: 100%; }
/* 可编辑下拉：输入框 + 预设端点菜单（API URL 这类既允许手填又有多端点的字段） */
.pe-field .pe-combo { position: relative; flex: 1; min-width: 0; display: flex; align-items: center; }
.pe-field .pe-combo .input { width: 100%; padding-right: 30px; }
.pe-field .pe-combo-btn {
    position: absolute;
    right: 1px;
    top: 1px;
    height: 30px;
    width: 28px;
    padding: 0;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    cursor: pointer;
}
.pe-field .pe-combo-btn::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 6px;
    height: 6px;
    border-right: 1.6px solid var(--text-secondary);
    border-bottom: 1.6px solid var(--text-secondary);
    transform: translate(-50%, -70%) rotate(45deg);
}
.pe-field .pe-combo-btn:hover { background: var(--hover); }
.pe-field .pe-combo-btn[aria-expanded="true"]::after { transform: translate(-50%, -30%) rotate(225deg); }
.pe-field .pe-combo .field-hint { right: 32px; }
.pe-combo-menu { left: 0; right: auto; max-width: 100%; }
.pe-combo-menu li { white-space: normal; word-break: break-word; line-height: 1.35; }
.pe-field-toggle .pe-value { justify-content: flex-end; }
.pe-field-toolbar .pe-toggle-group:first-child { margin-left: auto; }
.pe-toggle-group { display: flex; align-items: center; gap: 6px; }
.pe-toggle-label { font-size: .84em; color: var(--text-secondary); white-space: nowrap; }
.pe-field .pe-toggle-group + .pe-toggle-group { margin-left: 8px; }
.pe-field-toolbar .pe-toggle-group:last-of-type { margin-right: 8px; }
/* 窄窗保留两个开关与操作按钮，按可用宽度换行。 */
.pe-field-toolbar .pe-value { flex-wrap: wrap; justify-content: flex-end; }
@media (max-width: 540px) {
    .pe-field-toolbar { flex-direction: column; align-items: stretch; gap: 6px; padding-block: 8px; }
    .pe-field-toolbar .pe-label { flex: auto; text-align: left; }
    .pe-field-toolbar .pe-value { flex: auto; justify-content: space-between; }
    .pe-field-toolbar .pe-toggle-group:first-child,
    .pe-field-toolbar .pe-toggle-group + .pe-toggle-group { margin: 0; }
}
.pe-select { flex: 0 1 260px; height: 32px; }
.pe-section-head {
    font-size: .8em;
    font-weight: 600;
    color: var(--text-secondary);
    border-bottom: 1px solid var(--border);
    padding: 12px 2px 5px;
    margin: 2px 0 6px;
}
.section-pe { margin-top: 10px; }
.section-pe .section-title {
    font-size: .8em;
    font-weight: 600;
    color: var(--text-secondary);
    letter-spacing: 0;
    text-transform: none;
    border-bottom: 1px solid var(--border);
    padding: 12px 2px 5px;
    margin: 0 0 6px;
}

/* 模型列表：工具条 + 批量操作 + 表头 + 行（名称/价格 + 上下文/能力）+ 候选区 */
.models { display: flex; flex-direction: column; gap: 10px; }
.models-toolbar { display: flex; align-items: center; gap: 8px; }
.models-toolbar .plugins-search { min-width: 0; }
@media (min-height: 320px) {
    .models-toolbar.pinned {
        position: sticky;
        top: 0;
        z-index: 3;
        padding-block: 6px;
        background: var(--surface);
        border-bottom: 1px solid var(--border);
    }
}
.models-toolbar > .action { flex: 0 0 auto; }
.models-toolbar .models-top[hidden] { display: none; }
.models-toolbar .models-top:not([hidden]) {
    display: flex; align-items: center; justify-content: center;
    width: 28px; height: 28px; padding: 0;
    animation: model-batch var(--hover-ms) ease-out;
}
.models-top::before {
    content: ""; width: 8px; height: 8px;
    border-left: 1.6px solid currentColor; border-top: 1.6px solid currentColor;
    transform: translateY(2px) rotate(45deg);
}
.models-status { display: flex; align-items: center; min-width: 0; min-height: 28px; }
.models-status .plugins-summary { display: block; color: var(--text-secondary); }
.models-status .plugins-summary[hidden] { display: none; }
.models-toggle[data-active="true"] { border-color: var(--accent); color: var(--accent); }
.model-head .sortable {
    cursor: pointer; user-select: none; white-space: nowrap; border-radius: var(--r-xs);
    transition: color var(--hover-ms) ease-out;
}
.model-head .sortable::after {
    content: ""; display: inline-block; width: 6px; height: 6px; margin-left: 6px;
    border: solid currentColor; border-width: 1.5px 1.5px 0 0;
    opacity: 0; transform: translateY(1px) rotate(-45deg);
    transition: transform var(--hover-ms) ease-out, opacity var(--press-ms) ease-out;
}
/* 价格列保持右对齐，箭头不占用数字列的宽度。 */
.model-head .model-price { position: relative; }
.model-head .model-price::after { position: absolute; left: 3px; top: calc(50% - 3px); margin: 0; }
.model-head .sortable:hover::after, .model-head .sortable:focus-visible::after { opacity: .55; }
.model-head .sortable[data-order]::after { opacity: 1; }
.model-head .sortable[data-order=desc]::after { transform: translateY(-2px) rotate(135deg); }
.models [tabindex]:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.model-head .sortable:hover { color: var(--text-secondary); }
.model-head .sortable[data-sort-active="true"] { color: var(--accent); }
.models .plugins-empty { overflow-wrap: anywhere; }
.models .models-add-row:not([hidden]) ~ .plugins-empty .model-add-suggestion { display: none; }
.models .plugins-empty .action { display: block; margin: 10px auto 0; color: var(--accent); }
.models-add-row { display: flex; align-items: center; gap: 8px; }
.models-add-row[hidden] { display: none; }
.models-add-input { flex: 1; min-width: 180px; height: 32px; }
.models-batch-bar { display: flex; align-items: center; gap: 6px; min-width: 0; white-space: nowrap; }
.models-batch-bar[hidden] { display: none; }
.models-batch-count { font-size: .88em; color: var(--accent); font-variant-numeric: tabular-nums; margin-right: auto; }
.models-batch-bar .action.small { padding: 0 8px; }
@media (max-width: 720px) {
    .models-toolbar { flex-wrap: wrap; row-gap: 4px; }
    .models-status { order: 1; flex: 0 0 100%; overflow-x: auto; }
    .models-batch-bar { flex: 1; }
}
@media (max-width: 430px) {
    .models-batch-bar { gap: 4px; }
    .models-toolbar .action.small { padding: 0 6px; font-size: .84em; }
    .models-batch-count { font-size: .82em; }
}
.models-list {
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
}
.model-head {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 12px;
    border-bottom: 1px solid var(--border);
    background: var(--hover);
    font-size: .86em;
    color: var(--text-secondary);
}
.model-head .model-head-name { flex: 1; min-width: 0; }
.model-head-check {
    position: relative;
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    border: 1.5px solid var(--border-strong);
    border-radius: 4px;
    cursor: pointer;
}
.model-head-check[data-checked="true"] {
    background: var(--accent);
    border-color: var(--accent);
}
/* 半选：部分行已选，点一下变全选 */
.model-head-check[data-checked="mixed"] {
    background: var(--accent);
    border-color: var(--accent);
}
.model-head-check[data-checked="mixed"]::after {
    content: "";
    position: absolute;
    left: 2px;
    right: 2px;
    top: 50%;
    height: 2px;
    margin-top: -1px;
    border-radius: 1px;
    background: var(--switch-knob);
}
/* 与行尾开关同宽，表头「状态」才能真正压在开关上方 */
.model-head-tail { flex: 0 0 var(--switch-w); text-align: center; }
.model-row {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 48px;
    padding: 5px 12px;
    cursor: pointer;
}
/* 全选只更新颜色。仅交互中的行创建过渡，避免整张表同时逐帧重绘。 */
.model-row:hover, .model-row:focus-within { transition: background-color var(--hover-ms) ease-out; }
.model-row + .model-row { border-top: 1px solid var(--border); }
.model-row:hover, .model-row:focus-within { background: var(--hover); }
.models-list.windowed .model-row { min-height: var(--row-step); }
.model-row:focus-within { position: relative; }
.model-row:focus-within::before {
    content: ""; position: absolute; left: 0; width: 3px; height: 1.15em;
    top: calc(50% - .575em); border-radius: 2px; background: var(--accent);
    animation: model-focus var(--hover-ms) ease-out;
}
@keyframes model-focus { from { opacity: .4; transform: scaleY(.5); } to { opacity: 1; transform: scaleY(1); } }
.models-status .plugins-summary { font-variant-numeric: tabular-nums; }
.models-batch-bar:not([hidden]) { animation: model-batch var(--hover-ms) ease-out; }
@keyframes model-batch { from { opacity: .5; transform: translateY(2px); } to { opacity: 1; transform: none; } }
.model-row[data-selected="true"] { background: var(--selected); }
.model-row[data-enabled="false"] .model-name { color: var(--text-secondary); }
.model-row[data-selected="true"] .model-name { color: var(--text); }
.model-check {
    position: relative;
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    border: 1.5px solid var(--border-strong);
    border-radius: 4px;
    cursor: pointer;
}
.model-check, .model-head-check {
    border-color: var(--text-muted);
}
.model-check:focus-visible, .model-row:hover .model-check, .model-head-check {
    transition: background-color var(--hover-ms) ease-out, border-color var(--hover-ms) ease-out;
}
.model-check:active, .model-head-check:active { background: var(--selected); }
.model-row[data-selected="true"] .model-check {
    background: var(--accent);
    border-color: var(--accent);
}
.model-row:hover .model-check { border-color: var(--accent); }
.model-head-check[data-checked="true"]::after,
.model-row[data-selected="true"] .model-check::after {
    content: "";
    position: absolute;
    top: 1px;
    left: 3px;
    width: 4px;
    height: 7px;
    border: solid var(--switch-knob);
    border-width: 0 2px 2px 0;
    transform: rotate(45deg);
}
.model-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.model-line { display: flex; align-items: center; gap: 8px; min-width: 0; }
.model-line .model-name { flex: 1; min-width: 0; }
.model-line .model-meta { flex: 0 0 auto; }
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
    font-size: .76em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.model-badges { display: flex; gap: 4px; }
.model-badge {
    padding: 0 5px;
    border-radius: 4px;
    background: var(--selected);
    color: var(--text-secondary);
    font-size: .72em;
    line-height: 1.6;
    white-space: nowrap;
}
.model-badge-think { background: rgba(243, 156, 18, .16); color: #844205; }
.model-badge-effort { background: rgba(155, 89, 182, .16); color: #6b2889; }
.model-badge-vision { background: rgba(0, 120, 212, .14); color: #034c8c; }
[data-scheme=dark] .model-badge-think { color: #ffd285; }
[data-scheme=dark] .model-badge-effort { color: #e4b7ff; }
[data-scheme=dark] .model-badge-vision { color: #96d4ff; }
.model-prices { flex: 0 0 auto; display: flex; }
.model-price {
    width: 62px;
    text-align: right;
    font-size: .78em;
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}
[data-scheme=dark] .model-meta, [data-scheme=dark] .model-caps { color: var(--text-secondary); }
@media (max-width: 620px) {
    .model-head .model-prices, .model-head-tail { display: none; }
    .model-row { align-items: flex-start; padding: 8px; }
    .models-list.windowed .model-row { align-items: center; }
    .models-list.windowed .model-check { margin-top: 0; }
    .model-head { padding-inline: 8px; }
    .model-check { margin-top: 4px; }
    .model-row .model-text { flex: 1 1 0; }
    .model-line + .model-line { flex-wrap: wrap; gap: 4px; }
    .model-line .model-meta { max-width: 100%; }
    .model-badges { flex-wrap: wrap; }
    .model-line:first-child { flex-wrap: wrap; }
    .model-line:first-child .model-name { flex: 1 1 100%; }
    .model-row .model-prices {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        width: 100%;
        gap: 4px;
        margin-top: 3px;
    }
    .model-row .model-price {
        width: auto;
        text-align: left;
        font-size: .72em;
        white-space: normal;
    }
    .model-row .model-price::before {
        content: attr(data-label) ' ';
        color: var(--text-secondary);
    }
}
.model-head .model-price { color: var(--text-secondary); font-size: .94em; }
.model-caps {
    flex: 0 0 auto;
    width: 24px;
    height: 24px;
    padding: 0;
    border: 0;
    border-radius: 4px;
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: .95em;
    cursor: pointer;
}
.model-caps:hover { color: var(--accent); background: var(--hover); }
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
.models-cand-head::before {
    content: ''; display: inline-block; width: 6px; height: 6px; margin: 0 10px 1px 3px;
    border-right: 1.5px solid currentColor; border-bottom: 1.5px solid currentColor;
    transform: rotate(-45deg); transition: transform var(--hover-ms) ease-out;
}
.models-cand-head[aria-expanded=true]::before { transform: rotate(45deg); }
.models-cand-head:hover { color: var(--text); background: var(--hover); border-radius: var(--r-sm); }
.models-cand-head:focus-visible, .models-cand-chip:focus-visible {
    outline: 2px solid var(--accent); outline-offset: -2px;
}
.models-cand-nav { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin: 4px 0; }
.models-cand-nav[hidden] { display: none; }
.models-cand-nav .hint-wrap { flex: 1 1 128px; }
.models-cand-nav .input { height: 30px; font-size: .86em; }
.models-cand-controls { display: flex; align-items: center; gap: 4px; margin-left: auto; }
.models-cand-controls span {
    min-width: 64px; text-align: center; font-size: .82em; font-variant-numeric: tabular-nums;
    color: var(--text-secondary);
}
.models-cand-controls button {
    border: 0; background: transparent; color: var(--text); border-radius: var(--r-sm);
    width: 30px; height: 30px; cursor: pointer; transition: background-color var(--hover-ms) ease-out;
}
.models-cand-controls button::before {
    content: ''; display: inline-block; width: 6px; height: 6px;
    border-top: 1.5px solid currentColor; border-right: 1.5px solid currentColor;
    transform: translateX(1px) rotate(-135deg);
}
.models-cand-controls button:last-child::before { transform: translateX(-1px) rotate(45deg); }
.models-cand-controls button:disabled { opacity: .35; cursor: default; }
.models-cand-controls button:enabled:hover { background: var(--hover); color: var(--accent); }
.models-cand-controls button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.models-cand-body { display: flex; flex-wrap: wrap; gap: 6px; padding: 6px 0; }
.models-cand-body[hidden] { display: none; }
.models-cand-chip {
    max-width: 100%; overflow-wrap: anywhere;
    transition: background-color var(--hover-ms) ease-out, border-color var(--hover-ms) ease-out;
    padding: 3px 9px;
    border: 1px solid var(--border);
    border-radius: 12px;
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .8em;
    cursor: pointer;
}
.models-cand-chip:hover { border-color: var(--accent); color: var(--accent); background: var(--selected); }
mark.hl {
    /* 匹配标记不挤占已量好的文字宽度。 */
    padding: 0;
    border-radius: 2px;
    background: var(--selected);
    color: var(--text);
}

"""

SCRIPT = """
// 输入框 + 预设下拉：可直接手输任意值，也可从菜单里点选预设端点。
// 菜单沿用 base 的 .menu 样式，mousedown 关闭按 wrap/矩形双判（滚动条不在 DOM 里）。
function makeSuggestCombo(row, input, commit) {
    const options = (row.suggestions || [])
        .map((s) => (typeof s === "string" ? { value: s, label: s } : s))
        .filter((o) => o && o.value);
    const wrap = el("div", "pe-combo");
    const btn = el("button", "pe-combo-btn");
    btn.type = "button";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    btn.setAttribute("aria-label", row.title || "预设选项");
    const menu = el("ul", "menu pe-combo-menu");
    menu.setAttribute("role", "listbox");
    menu.hidden = true;

    const items = options.map((opt) => {
        const li = el("li", null, opt.label || opt.value);
        li.setAttribute("role", "option");
        li.dataset.value = opt.value;
        li.tabIndex = -1;
        li.addEventListener("click", () => pick(opt));
        li.addEventListener("keydown", (e) => {
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                const idx = items.indexOf(li);
                const next = items[(idx + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length];
                next.focus();
            } else if (e.key === "Escape") {
                e.preventDefault();
                close(true);
            }
        });
        menu.appendChild(li);
        return li;
    });

    function syncSelected() {
        for (const li of items) {
            li.setAttribute("aria-selected", li.dataset.value === input.value ? "true" : "false");
        }
    }
    function pick(opt) {
        input.value = opt.value;
        state.values[row.key] = opt.value;
        close(true);
        commit();
    }
    let placement = null;
    function open() {
        if (placement) { placement.cleanup(); placement = null; }
        menu.hidden = false;
        // 共享外层滚动区可见区间定向与限高；无该桥接口时退回 window 视口
        if (window.placeMenuInVisibleSpace) {
            placement = window.placeMenuInVisibleSpace(btn, menu, { maxHeight: 280, gap: 5 });
        } else {
            const rect = btn.getBoundingClientRect();
            const up = window.innerHeight - rect.bottom < Math.min(280, menu.offsetHeight || 220);
            menu.classList.toggle("up", up);
            menu.classList.toggle("down", !up);
        }
        btn.setAttribute("aria-expanded", "true");
        syncSelected();
        const sel = items.find((li) => li.getAttribute("aria-selected") === "true") || items[0];
        if (sel) sel.focus();
        document.addEventListener("mousedown", onDocDown, true);
        bridge && bridge.setMenuOpen && bridge.setMenuOpen(true);
    }
    function close(refocus) {
        if (placement) { placement.cleanup(); placement = null; }
        if (menu.hidden) return;
        menu.hidden = true;
        btn.setAttribute("aria-expanded", "false");
        document.removeEventListener("mousedown", onDocDown, true);
        bridge && bridge.setMenuOpen && bridge.setMenuOpen(false);
        if (refocus) btn.focus();
    }
    function onDocDown(e) {
        if (wrap.contains(e.target)) return;
        const rect = menu.getBoundingClientRect();
        const inside =
            e.clientX >= rect.left && e.clientX <= rect.right &&
            e.clientY >= rect.top && e.clientY <= rect.bottom;
        if (!inside) close(false);
    }
    btn.addEventListener("click", () => (menu.hidden ? open() : close(true)));
    btn.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            open();
        } else if (e.key === "Escape") {
            close(true);
        }
    });
    input.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown") {
            e.preventDefault();
            open();
        }
    });
    wrap.appendChild(input);
    wrap.appendChild(btn);
    wrap.appendChild(menu);
    return wrap;
}

function makeInput(row) {
    const wrap = el(
        'div',
        'pe-field' +
            (row.toggle ? ' pe-field-toggle' : '') +
            (row.toggles ? ' pe-field-toolbar' : '')
    );
    if (row.key && !row.toggles) wrap.dataset.setting = row.key;
    wrap.appendChild(el('span', 'pe-label', row.title || ''));
    if (row.icon) {
        const img = el('img', 'pe-icon');
        img.src = row.icon;
        img.alt = '';
        wrap.appendChild(img);
    }
    const value = el('div', 'pe-value');
    if (row.options) {
        value.appendChild(
            makeSelect({ key: row.key, options: row.options }, state.values[row.key], '')
        );
    } else if (row.toggles) {
        for (const t of row.toggles) {
            const group = el('span', 'pe-toggle-group');
            group.dataset.setting = t.key;
            group.appendChild(el('span', 'pe-toggle-label', t.label || ''));
            group.appendChild(makeSwitch({ key: t.key }, !!state.values[t.key], ''));
            value.appendChild(group);
        }
    } else if (row.toggle) {
        value.appendChild(makeSwitch({ key: row.key }, !!state.values[row.key], ''));
    } else if (row.plain) {
        value.appendChild(el('span', 'pe-readonly', state.values[row.key] || ''));
    } else {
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
        if (row.suggestions && row.suggestions.length) {
            value.appendChild(makeSuggestCombo(row, input, commit));
        } else {
            value.appendChild(input);
        }
    }
    for (const btn of row.buttons || []) {
        const b = el('button', btn.danger ? 'action small danger' : 'action small', btn.label);
        b.type = 'button';
        b.dataset.action = btn.action || '';
        if (btn.action) b.dataset.setting = btn.action;
        b.addEventListener('click', () => bridge && bridge.invoke(btn.action));
        value.appendChild(b);
    }
    wrap.appendChild(value);
    return wrap;
}

// 全页共用滚动监听。重载服务商后不保留旧列表与回调。
function syncModelWindows() {
    for (const list of document.querySelectorAll('.models-list.windowed')) list.syncWindow();
}
window.addEventListener('scroll', syncModelWindows, {passive: true});
window.addEventListener('resize', syncModelWindows);

function makeModels(row, onAvailability) {
    const box = el('div', 'models');
    box.dataset.key = row.key;

    let items = (row.items || []).map(item => ({...item}));
    // 缓存以条目为键，保留同名的不同实例。
    const windowLimit = 160;
    const rowCache = new WeakMap();
    let results = [];
    let keyword = '';
    let onlyEnabled = false;
    let sortKey = '';
    let sortDesc = false;
    let timer = null;
    let anchorModel = null;
    let selectStamp = 0;

    const toolbar = el('div', 'models-toolbar');
    // 搜索和添加都从清单开头操作。直接勾选、改开关时保持原阅读位置。
    function revealStart() {
        if (items.length > windowLimit && box.getBoundingClientRect().top < 0)
            box.scrollIntoView({block:'start'});
    }
    const search = el('div', 'plugins-search');
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    if (row.key === 'pe_models') search.dataset.setting = 'pe:model:search';
    input.placeholder = row.search_placeholder || '搜索模型';
    input.setAttribute('aria-label', row.search_placeholder || '搜索');
    search.appendChild(input);
    const clear = el('button', 'plugins-clear');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);

    const only = el('button', 'action small models-toggle', '仅启用');
    only.type = 'button';
    only.dataset.active = 'false';
    only.setAttribute('aria-pressed', 'false');
    only.addEventListener('click', () => {
        onlyEnabled = !onlyEnabled;
        only.dataset.active = onlyEnabled ? 'true' : 'false';
        only.setAttribute('aria-pressed', only.dataset.active);
        revealStart();
        render();
    });
    toolbar.appendChild(only);

    const summary = el('div', 'plugins-summary');
    // 同一位置切换统计和批量操作，首选、清空时表头和列表不跳动。
    const status = el('div', 'models-status');
    status.appendChild(summary);
    toolbar.insertBefore(status, only);
    let addRow = null;
    let pendingAdd = null;
    if (row.add_action) {
        const addToggle = el('button', 'action small', '+ 添加');
        addToggle.type = 'button';
        addToggle.addEventListener('click', () => {
            if (!addRow) return;
            addRow.hidden = !addRow.hidden;
            addRow.syncPending();
            if (!addRow.hidden) {
                revealStart();
                addRow.querySelector('input').focus();
            }
            reportHeight();
        });
        toolbar.appendChild(addToggle);
    }
    const toTop = el('button', 'action small models-top');
    toTop.type = 'button';
    toTop.title = '回到表单顶部';
    toTop.setAttribute('aria-label', toTop.title);
    toTop.hidden = true;
    toTop.addEventListener('click', () => window.scrollTo(0, 0));
    toolbar.appendChild(toTop);
    box.appendChild(toolbar);

    if (row.add_action) {
        addRow = el('div', 'models-add-row');
        addRow.hidden = true;
        const addInput = el('input', 'input models-add-input');
        addInput.type = 'text';
        addInput.dataset.setting = row.add_action;
        addInput.placeholder = row.add_placeholder || '输入模型名，回车添加';
        const doAdd = () => {
            const value = addInput.value.trim();
            if (!value) return;
            addInput.value = '';
            addRow.syncPending();
            if (addInput.__syncHint) addInput.__syncHint();
            if (keyword && !matchesQuery(value)) box.__search('');
            bridge && bridge.invoke(row.add_action + ':' + value);
        };
        // 仅提交用户实际输入的名称，搜不到时自动带入的关键词不算新增。
        let edited = false;
        addRow.syncPending = () => {
            if (!addInput.value) edited = false;
            // 收起时舍弃自动带入的旧搜索词，保留用户手动编辑的草稿。
            if (addRow.hidden && !edited && addInput.value) {
                addInput.value = '';
                if (addInput.__syncHint) addInput.__syncHint();
            }
            const next = edited && !addRow.hidden && addInput.value.trim() ? doAdd : null;
            if (pendingAdd === next) return;
            pendingAdd = next;
            updateSummary();
        };
        addInput.addEventListener('input', () => {
            edited = true;
            addRow.syncPending();
        });
        addInput.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
                e.preventDefault();
                e.stopPropagation();
                addRow.hidden = true;
                addRow.syncPending();
                input.focus();
                reportHeight();
                return;
            }
            if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229 || e.repeat) return;
            e.preventDefault();
            doAdd();
        });
        addRow.appendChild(addInput);
        const addBtn = el('button', 'action small', '添加');
        addBtn.type = 'button';
        addBtn.addEventListener('click', doAdd);
        addRow.appendChild(addBtn);
        box.appendChild(addRow);
    }

    const batchBar = el('div', 'models-batch-bar');
    batchBar.hidden = true;
    const batchCount = el('span', 'models-batch-count', '');
    batchBar.appendChild(batchCount);
    for (const b of row.batch_actions || []) {
        const btn = el('button', b.danger ? 'action small danger' : 'action small', b.label);
        btn.type = 'button';
        btn.addEventListener('click', () => {
            const names = results.filter(item => selection.has(item)).map(item => item.name);
            if (!names.length) return;
            bridge && bridge.invoke(b.action + ':' + JSON.stringify(names));
        });
        batchBar.appendChild(btn);
    }
    // 选择属于数据项，滚出视口不丢失。重名模型独立选择，提交时按完整筛选结果排序。
    const selection = new Set();
    const setSelected = (item, value) => {
        if (selection.has(item) === value) return;
        if (value) selection.add(item);
        else selection.delete(item);
        const line = rowCache.get(item)?.line;
        if (!line) return;
        line.dataset.selected = String(value);
        line.firstElementChild.setAttribute('aria-checked', String(value));
    };
    const clearSel = el('button', 'action small', '清除');
    clearSel.type = 'button';
    const clearSelection = () => {
        for (const item of selection) setSelected(item, false);
        anchorModel = null;
    };
    clearSel.addEventListener('click', () => {
        clearSelection();
        updateBatchBar();
    });
    batchBar.appendChild(clearSel);
    status.appendChild(batchBar);

    const updateBatchBar = () => {
        const selected = selection.size;
        const total = results.length;
        summary.hidden = selected !== 0;
        batchBar.hidden = selected === 0;
        batchCount.textContent = selected ? '已选 ' + selected + ' 项' : '';
        const headCheck = list.querySelector('.model-head-check');
        if (headCheck) {
            // 三态：全选 / 半选 / 未选。点一下全选或全清（反选）
            const checked = total > 0 && selected === total ? 'true' : (selected > 0 ? 'mixed' : 'false');
            headCheck.dataset.checked = checked;
            headCheck.setAttribute('aria-checked', checked);
        }
    };

    const list = el('div', 'models-list');
    list.addEventListener('keydown', e => {
        if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
        if (e.target.matches('.model-check')) {
            if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                input.focus();
                toolbar.scrollIntoView({block:'nearest'});
                return;
            }
            const index = results.indexOf(e.target.parentNode.modelItem);
            const next = {ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: results.length - 1};
            if (e.key === 'PageDown' || e.key === 'PageUp') {
                const height = window.innerHeight - (items.length > windowLimit ? toolbar.offsetHeight : 0);
                const page = Math.max(1, Math.floor(height / e.target.parentNode.offsetHeight) - 1);
                next[e.key] = index + (e.key === 'PageDown' ? page : -page);
            }
            if (Object.hasOwn(next, e.key)) {
                e.preventDefault();
                focusRow(next[e.key]);
                return;
            }
        }
        if (!e.target.matches('.sortable, .model-check, .model-head-check')) return;
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        if (e.repeat) return;
        if (e.target.matches('.model-check')) selectModelRow(e.target.parentNode, e);
        else e.target.click();
    });
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || '暂无模型');
    empty.hidden = true;
    box.appendChild(empty);

    const candidates = el('div', 'models-candidates');
    const candHead = el('button', 'models-cand-head');
    candHead.type = 'button';
    candHead.setAttribute('aria-expanded', 'false');
    const candBody = el('div', 'models-cand-body');
    candBody.hidden = true;
    // 候选来自平台全量目录。只挂当前页，筛选仍覆盖全部候选，不影响上方已启用的模型。
    const pageSize = 48;
    let choices = [], page = 0;
    const nav = el('div', 'models-cand-nav');
    nav.hidden = true;
    const find = el('input', 'input');
    find.type = 'text';
    find.placeholder = '筛选候选模型';
    find.spellcheck = false;
    find.setAttribute('aria-label', '筛选候选模型');
    const controls = el('div', 'models-cand-controls');
    const count = el('span');
    count.setAttribute('aria-live', 'polite');
    const prev = el('button'), next = el('button');
    prev.type = next.type = 'button';
    prev.title = '上一页';
    next.title = '下一页';
    prev.setAttribute('aria-label', '上一页候选模型');
    next.setAttribute('aria-label', '下一页候选模型');
    controls.append(prev, count, next);
    nav.append(find, controls);

    const syncChoices = () => {
        nav.hidden = choices.length <= pageSize;
        if (nav.hidden) find.value = '';
        if (find.__syncHint) find.__syncHint();
        const q = find.value.trim().toLowerCase();
        const results = q ? choices.filter(it => it.name.toLowerCase().includes(q)) : choices;
        const pages = Math.ceil(results.length / pageSize);
        page = Math.max(0, Math.min(page, pages - 1));
        prev.disabled = page === 0;
        next.disabled = page + 1 >= pages;
        count.textContent = pages ? (page + 1) + ' / ' + pages : '未找到';
        count.title = '匹配 ' + results.length + ' 项';
        const shown = results.slice(page * pageSize, (page + 1) * pageSize);
        const keep = new Map(Array.from(candBody.children, node => [node.textContent, node]));
        const wanted = new Set(shown.map(c => c.name));
        for (const [name, node] of keep) if (!wanted.has(name)) node.remove();
        let cursor = candBody.firstElementChild;
        for (const cand of shown) {
            let chip = keep.get(cand.name);
            if (!chip) {
                chip = el('button', 'models-cand-chip', cand.name);
                chip.type = 'button';
            }
            if (chip.title !== (cand.reason || '')) chip.title = cand.reason || '';
            if (chip === cursor) cursor = cursor.nextSibling;
            else candBody.insertBefore(chip, cursor);
        }
    };
    const updateChoices = next => {
        choices = next;
        candHead.textContent = '候选模型（' + choices.length + '）';
        if (candBody.hidden) candBody.textContent = '';
        else syncChoices();
    };
    const turnPage = value => {
        page = value;
        syncChoices();
        reportHeight();
    };
    prev.addEventListener('click', () => turnPage(page - 1));
    next.addEventListener('click', () => turnPage(page + 1));
    find.addEventListener('input', () => turnPage(0));
    find.addEventListener('keydown', e => {
        if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
        if (e.key === 'Escape' && find.value) {
            find.value = '';
            turnPage(0);
        } else if (e.key === 'Enter' || e.key === 'ArrowDown') {
            candBody.firstElementChild?.focus();
        } else if (e.key === 'PageDown' || e.key === 'PageUp') {
            turnPage(page + (e.key === 'PageDown' ? 1 : -1));
        } else return;
        e.preventDefault();
        e.stopPropagation();
    });
    updateChoices(row.candidates || []);
    candHead.addEventListener('click', () => {
        const open = candHead.getAttribute('aria-expanded') === 'true';
        if (open) nav.hidden = true;
        else syncChoices();
        candHead.setAttribute('aria-expanded', open ? 'false' : 'true');
        candBody.hidden = open;
        reportHeight();
    });
    candBody.addEventListener('click', e => {
        const chip = e.target.closest('.models-cand-chip');
        if (chip && bridge) bridge.invoke('pe:model:restore:' + chip.textContent);
    });
    candidates.appendChild(candHead);
    candidates.appendChild(nav);
    candidates.appendChild(candBody);
    box.appendChild(candidates);

    const searchTerms = () => keyword.trim().toLowerCase().split(/\\s+/);
    const matchesQuery = (name, terms = searchTerms()) => {
        const lower = name.toLowerCase();
        return terms.every(term => lower.includes(term));
    };
    const matchingModels = () => {
        if (!keyword.trim()) return items;
        const terms = searchTerms();
        return items.filter(it => matchesQuery(it.name, terms));
    };

    const visible = () => {
        let out = matchingModels();
        if (onlyEnabled) out = out.filter(it => it.enabled);
        if (sortKey) {
            const value = (it) => {
                if (sortKey === 'name') return it.name.toLowerCase();
                if (sortKey === 'enabled') return it.enabled ? 1 : 0;
                const v = it.cost && it.cost[sortKey];
                return typeof v === 'number' && v >= 0 ? v : null;
            };
            out = out.slice().sort((a, b) => {
                const va = value(a);
                const vb = value(b);
                // 空值始终排最后，不随升降序翻转
                if (va == null && vb == null) return 0;
                if (va == null) return 1;
                if (vb == null) return -1;
                const r = typeof va === 'string' ? va.localeCompare(vb) : va - vb;
                return sortDesc ? -r : r;
            });
        }
        return out;
    };

    // 行选择：普通点击即切换勾选（非互斥）；Shift 从上次点击行起范围勾选
    const selectModelRow = (line, e) => {
        selectStamp = Date.now();
        if (line.parentNode !== list) return;
        const item = line.modelItem;
        if (e && e.shiftKey && anchorModel) {
            const idx = results.indexOf(item);
            const anchorIdx = results.indexOf(anchorModel);
            if (idx >= 0 && anchorIdx >= 0) {
                const lo = Math.min(anchorIdx, idx);
                const hi = Math.max(anchorIdx, idx);
                for (let i = lo; i <= hi; i++) setSelected(results[i], true);
                updateBatchBar();
                return;
            }
        }
        setSelected(item, !selection.has(item));
        anchorModel = item;
        updateBatchBar();
    };

    const updateSummary = () => {
        const off = items.filter(it => !it.enabled).length;
        if (onAvailability) onAvailability(items.length - off, items.length, pendingAdd);
        summary.textContent =
            (row.total_text_prefix || '共 ') +
            items.length +
            ' 个 · 停用 ' +
            off +
            ' 个' +
            (keyword.trim() || onlyEnabled ? ' · 显示 ' + results.length + ' 个' : '');
    };

    const columns = new Map();
    let head = null, attached = [];
    const render = ({keepSelection = false, reorderOnly = false} = {}) => {
        results = visible();
        const rows = results;
        if (!keepSelection) {
            clearSelection();
        } else if (onlyEnabled) {
            for (const item of selection) if (!item.enabled) setSelected(item, false);
            if (!anchorModel?.enabled) anchorModel = null;
        }
        if (!head && rows.length) {
            head = el('div', 'model-head');
            const headCheck = el('span', 'model-head-check');
            headCheck.tabIndex = 0;
            headCheck.setAttribute('role', 'checkbox');
            headCheck.setAttribute('aria-label', '全选可见模型');
            headCheck.dataset.checked = 'false';
            headCheck.addEventListener('click', () => {
                // 已全选则全部取消；半选或未选则全选（普通点击已自带非互斥勾选，不再切换）
                const next = headCheck.dataset.checked !== 'true';
                anchorModel = null;
                for (const item of results) setSelected(item, next);
                updateBatchBar();
            });
            head.appendChild(headCheck);
            // 点表头列排序（升序 ↔ 降序），不再另开排序下拉
            const headCell = (label, key, cls) => {
                const node = el('span', cls, label);
                node.classList.add('sortable');
                columns.set(key, node);
                node.tabIndex = 0;
                node.setAttribute('role', 'button');
                node.title = '点击排序';
                node.addEventListener('click', () => {
                    if (sortKey === key) sortDesc = !sortDesc;
                    else {
                        sortKey = key;
                        sortDesc = false;
                    }
                    render({reorderOnly: true});
                });
                return node;
            };
            head.appendChild(headCell('模型', 'name', 'model-head-name'));
            // 价格列包进 .model-prices：与行内同一容器（无 gap），否则列宽逐列偏移
            const headPrices = el('div', 'model-prices');
            headPrices.appendChild(headCell('输入', 'input', 'model-price'));
            headPrices.appendChild(headCell('输出', 'output', 'model-price'));
            headPrices.appendChild(headCell('缓存读', 'cache_read', 'model-price'));
            headPrices.appendChild(headCell('缓存写', 'cache_write', 'model-price'));
            head.appendChild(headPrices);
            head.appendChild(headCell('状态', 'enabled', 'model-head-tail'));
        }
        if (head) {
            if (!rows.length) head.remove();
            else if (!head.parentNode) list.appendChild(head);
        }
        for (const [key, cell] of columns) {
            const active = sortKey === key;
            if (cell.dataset.sortActive !== String(active)) cell.dataset.sortActive = String(active);
            const order = active ? (sortDesc ? '，当前降序' : '，当前升序') : '';
            cell.setAttribute('aria-label', '按' + cell.textContent + '排序' + order);
            if (active) cell.dataset.order = sortDesc ? 'desc' : 'asc';
            else if (cell.dataset.order) delete cell.dataset.order;
        }
        toolbar.classList.toggle('pinned', items.length > windowLimit);
        list.classList.toggle('windowed', rows.length > windowLimit);
        const changed = mountRows(true);
        // 小列表排序无需重复测宽。长列表的窗口里可能出现从未绘制过的模型。
        if (reorderOnly) {
            if (changed) fitAll(list);
            updateBatchBar();
            return;
        }
        empty.hidden = rows.length !== 0;
        if (!rows.length) {
            const hidden = onlyEnabled && matchingModels().length;
            empty.textContent = hidden ? '符合条件的模型尚未启用。' : keyword.trim()
                ? '未找到匹配「' + keyword.trim() + '」的模型' : row.empty || '暂无模型';
            if (hidden || addRow) {
                const action = el('button', 'action small', hidden ? '显示停用的模型' : '手动添加模型');
                action.type = 'button';
                if (!hidden) action.classList.add('model-add-suggestion');
                action.addEventListener('click', () => {
                    if (hidden) {
                        only.click();
                        input.focus();
                        return;
                    }
                    const field = addRow.querySelector('input');
                    if (!field.value) field.value = keyword.trim();
                    if (field.__syncHint) field.__syncHint();
                    addRow.hidden = false;
                    addRow.syncPending();
                    field.focus();
                    field.select();
                    reportHeight();
                });
                empty.appendChild(action);
            }
        }
        updateSummary();
        fitAll(list);
        updateBatchBar();
        reportHeight();
    };

    // 仍使用整页滚动条。上下空白保留完整行程，小清单沿用自然行高。
    let first = 0, step = 0;
    function mountRows(force, target) {
        const windowed = results.length > windowLimit;
        let start = 0, end = results.length;
        if (windowed) {
            if (!force && (window.innerWidth <= 1 || !list.offsetWidth)) return false;
            const font = parseFloat(getComputedStyle(list).fontSize) || 16;
            const stride = window.innerWidth <= 620 ? Math.max(100, Math.ceil(font * 7.1)) :
                Math.max(56, Math.ceil(font * 3.2 + 12));
            const offset = head.isConnected ? -head.getBoundingClientRect().bottom : 0;
            const top = target ?? Math.floor(offset / stride);
            const count = Math.ceil(window.innerHeight / stride) + 1;
            const pad = Math.max(6, Math.ceil(count / 2));
            if (!force && stride === step && top >= first + 2 && top + count <= first + attached.length - 2)
                return false;
            start = Math.min(Math.max(0, top - pad), Math.max(0, end - count - pad * 2));
            end = Math.min(end, start + count + pad * 2);
            if (!force && first === start && end - start === attached.length && step === stride) return false;
            step = stride;
            list.style.setProperty('--row-step', step + 'px');
        }
        // 跨屏定位后可一步回到保存区，首屏不额外占用搜索栏宽度。
        toTop.hidden = start === 0;
        first = start;
        if (head) head.style.marginBottom = start ? (start * step) + 'px' : '';
        list.style.paddingBottom = end < results.length ? ((results.length - end) * step) + 'px' : '';
        const rows = results.slice(start, end);
        const wanted = new Set(rows);
        for (const item of attached) {
            if (wanted.has(item)) continue;
            rowCache.get(item).line.remove();
            if (items.length > windowLimit) rowCache.delete(item);
        }
        attached = rows;
        let added = false;
        let cursor = head && head.nextSibling;
        for (const item of rows) {
            const cached = rowCache.get(item);
            if (cached) {
                if (cached.name.getAttribute('data-query') !== keyword) {
                    cached.name.setAttribute('data-query', keyword);
                }
                if (cursor === cached.line) cursor = cursor.nextSibling;
                else if (cached.line.parentNode === list && typeof list.moveBefore === 'function') {
                    // 同一列表排序时保留开关的焦点和状态。
                    list.moveBefore(cached.line, cursor);
                } else list.insertBefore(cached.line, cursor);
                continue;
            }
            added = true;
            const line = el('div', 'model-row');
            line.modelItem = item;
            line.dataset.model = item.name;
            line.dataset.enabled = item.enabled ? 'true' : 'false';
            line.dataset.selected = String(selection.has(item));

            line.addEventListener('click', (e) => {
                // 行内开关/能力按钮各自处理，不触发选中
                const target = e.target;
                if (target && target.closest && target.closest('button, input, textarea, select, a')) return;
                selectModelRow(line, e);
            });
            line.addEventListener('mousedown', (e) => {
                // Shift/Ctrl 点击时不让浏览器拉出文本选区
                if (e.shiftKey || e.ctrlKey || e.metaKey) e.preventDefault();
            });
            line.addEventListener('contextmenu', (e) => {
                // macOS 上 Ctrl+点击走 contextmenu 而非 click：同样切换勾选
                if (!e.ctrlKey) return;
                e.preventDefault();
                if (Date.now() - selectStamp < 400) return;
                selectModelRow(line, e);
            });
            const check = el('span', 'model-check');
            check.tabIndex = 0;
            check.setAttribute('role', 'checkbox');
            check.setAttribute('aria-label', '选择 ' + item.name);
            check.setAttribute('aria-checked', String(selection.has(item)));
            line.appendChild(check);

            const text = el('div', 'model-text');
            const line1 = el('div', 'model-line');
            const name = el('div', 'model-name');
            name.setAttribute('data-fit', '');
            name.setAttribute('data-full', item.name);
            name.setAttribute('data-query', keyword);
            name.title = item.name;
            line1.appendChild(name);
            const prices = el('div', 'model-prices');
            const priceLabels = {
                input: '输入', output: '输出', cache_read: '缓存读', cache_write: '缓存写',
            };
            for (const key of ['input', 'output', 'cache_read', 'cache_write']) {
                const price = el('span', 'model-price', (item.prices && item.prices[key]) || '-');
                price.dataset.label = priceLabels[key];
                prices.appendChild(price);
            }
            line1.appendChild(prices);
            text.appendChild(line1);

            const line2 = el('div', 'model-line');
            if (item.meta) line2.appendChild(el('span', 'model-meta', item.meta));
            if (item.badges && item.badges.length) {
                const badges = el('div', 'model-badges');
                for (const b of item.badges) {
                    const tone = typeof b === 'string' ? '' : b.tone || '';
                    const label = typeof b === 'string' ? b : b.text || '';
                    badges.appendChild(
                        el('span', 'model-badge' + (tone ? ' model-badge-' + tone : ''), label)
                    );
                }
                line2.appendChild(badges);
            }
            if (item.caps_action) {
                const caps = el('button', 'model-caps', '✎');
                caps.type = 'button';
                caps.title = '编辑能力声明';
                caps.setAttribute('aria-label', '编辑 ' + item.name + ' 的能力声明');
                caps.addEventListener('click', (e) => {
                    e.stopPropagation();
                    bridge && bridge.invoke(item.caps_action);
                });
                line2.appendChild(caps);
            }
            if (line2.childNodes.length) text.appendChild(line2);
            line.appendChild(text);

            if (item.dup) line.appendChild(el('span', 'list-badge list-badge-warn', '重复'));

            const control = makeSwitch({ key: 'pe:model_on:' + item.name }, item.enabled, '');
            control.setAttribute('aria-label', '启用 ' + item.name);
            // makeSwitch 已更新配置。同步筛选所读的数据，避免一排序就把开关恢复成旧值。
            control.addEventListener('click', () => {
                item.enabled = control.getAttribute('aria-checked') === 'true';
                line.dataset.enabled = String(item.enabled);
                if (onlyEnabled || sortKey === 'enabled') render({keepSelection: true});
                else updateSummary();
            });
            line.appendChild(control);
            rowCache.set(item, {line, name, control});
            list.insertBefore(line, cursor);
        }
        return added;
    }

    list.syncWindow = () => {
        if (mountRows(false)) fitAll(list);
    };
    new ResizeObserver(() => {
        if (results.length > windowLimit && list.isConnected) list.syncWindow();
    }).observe(box);

    function focusRow(index) {
        const pos = Math.min(Math.max(0, index), results.length - 1);
        if (pos < 0) return;
        if ((pos < first || pos >= first + attached.length) && mountRows(true, pos)) fitAll(list);
        const line = rowCache.get(results[pos]).line;
        line.firstElementChild.focus();
        line.scrollIntoView({block:'nearest'});
        if (items.length > windowLimit) {
            const overlap = toolbar.getBoundingClientRect().bottom - line.getBoundingClientRect().top;
            if (overlap > 0) window.scrollBy(0, -overlap);
        }
    }

    function updateEnabled(item, enabled) {
        if (item.enabled === enabled) return;
        item.enabled = enabled;
        state.values['pe:model_on:' + item.name] = enabled;
        const cached = rowCache.get(item);
        if (!cached) return;
        cached.line.dataset.enabled = String(enabled);
        cached.control.setAttribute('aria-checked', String(enabled));
    }
    function refreshStates() {
        // 仅开关改变且不影响可见顺序时，沿用已排版的文字与当前焦点。
        if (onlyEnabled || sortKey === 'enabled') return render();
        clearSelection();
        updateSummary();
        updateBatchBar();
    }
    box.__setStates = (names, enabled) => {
        const targets = new Set(names);
        for (const item of items) if (targets.has(item.name)) updateEnabled(item, enabled);
        refreshStates();
    };
    box.__setItems = (next, nextChoices) => {
        // 仅开关变化时原位更新。价格、能力或操作变化仍重建对应行。
        const previous = new Map();
        for (let i = items.length - 1; i >= 0; --i) {
            const item = items[i];
            if (!previous.has(item.name)) previous.set(item.name, []);
            previous.get(item.name).push(item);
        }
        const before = items;
        items = (next || []).map(item => {
            const old = previous.get(item.name)?.pop();
            // 开关由页面修改，不能让调用方复用的数组提前改掉上次的值。
            if (!old || JSON.stringify({...old, enabled: item.enabled}) !== JSON.stringify(item)) return {...item};
            updateEnabled(old, item.enabled);
            return old;
        });
        if (!nextChoices && items.length === before.length && items.every((item, i) => item === before[i]))
            return refreshStates();
        if (nextChoices) updateChoices(nextChoices);
        render();
    };

    const applySearch = () => {
        timer = null;
        keyword = input.value;
        revealStart();
        render();
    };
    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(applySearch, 16);
    });
    box.__search = query => {
        if (timer) clearTimeout(timer);
        input.value = query;
        if (input.__syncHint) input.__syncHint();
        clear.hidden = !query;
        applySearch();
    };
    input.addEventListener('keydown', (e) => {
        if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
        if (e.key === 'ArrowDown' || e.key === 'Enter') {
            if (timer) {
                clearTimeout(timer);
                applySearch();
            }
            e.preventDefault();
            focusRow(0);
        } else if (e.key === 'Escape' && input.value) {
            e.preventDefault();
            e.stopPropagation();
            box.__search('');
        }
    });
    clear.addEventListener('click', () => {
        box.__search('');
        input.focus();
    });

    render();
    return box;
}

window.__filterProviderModels = function (query) {
    document.querySelector('.models[data-key="pe_models"]')?.__search(query);
};

window.__setModelStates = function (names, enabled) {
    const box = document.querySelector('.models[data-key="pe_models"]');
    if (box) box.__setStates(names, enabled);
};
window.__setModels = function (items, candidates) {
    const box = document.querySelector('.models');
    if (box && box.__setItems) box.__setItems(items || [], candidates);
};
// 登录按钮：忙时改「中止」但保持可点（用户可随时退出，不等超时）
window.__setLoginState = function (busy) {
    const btn = document.querySelector('[data-action="pe:login"], [data-action="pe:abort"]');
    if (!btn) return;
    btn.textContent = busy ? '中止' : '登录';
    btn.dataset.action = busy ? 'pe:abort' : 'pe:login';
    btn.disabled = false;
};

registerPage('input', function (row) {
    return makeInput(row);
});
registerPage('models', function (row) {
    const wrap = el('div', 'row stacked plain');
    wrap.appendChild(makeModels(row));
    return wrap;
});
"""
