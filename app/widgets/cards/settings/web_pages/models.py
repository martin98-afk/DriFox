# -*- coding: utf-8 -*-
"""模型区组件（服务商编辑页）：服务模型 / 已绑定模型双栏 + 行内高级参数。

对齐 codefox 的单页供应商配置：
- 左栏「该服务的模型」= 服务商返回/已知模型，勾选即绑定；顶部支持全选/获取列表/搜索；
- 右栏「模型配置」= 已绑定模型（顺序即绑定/保存顺序），启停、移除、按住六点柄拖动排序；
- 每行可展开「高级」：上下文 / 最大输出 / 支持思考 / 思考参数 / 思考强度 /
  默认思考强度 / 支持图片 / 接口入口，写回 DriFox 现有模型能力声明（LLM.ModelOverrides）。
"""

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
.pe-field .input { flex: 1; height: 32px; font-size: .88em; }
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

/* 双栏模型区：左选服务模型、右管已绑定模型（对齐 codefox） */
.models { display: flex; flex-direction: column; gap: 10px; }
.mw-panes { display: flex; gap: 10px; align-items: stretch; }
.mw-pane {
    flex: 1 1 0;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 7px;
    padding: 8px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
}
.mw-pane-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-height: 26px; }
.mw-title {
    margin: 0;
    font-size: .84em;
    font-weight: 600;
    color: var(--text);
    white-space: nowrap;
}
.mw-count {
    display: inline-block;
    margin-left: 4px;
    padding: 0 6px;
    border-radius: var(--r-pill);
    background: var(--hover);
    color: var(--text-muted);
    font-size: .72em;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    line-height: 1.6;
}
.mw-head-actions { margin-left: auto; display: flex; align-items: center; gap: 6px; min-width: 0; }
.mw-discovery {
    font-size: .72em;
    color: var(--text-muted);
    line-height: 1.35;
    overflow: hidden;
    min-width: 0;
    max-width: 190px;
}
.mw-discovery[data-status="error"] { color: var(--danger); }
.mw-discovery[data-status="loading"] { color: var(--accent); }
.mw-reload.action.small { min-height: 26px; padding: 0 9px; font-size: .78em; flex: 0 0 auto; }
.mw-search {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 0 8px;
    height: 30px;
    border: 1px solid transparent;
    border-radius: var(--r-sm);
    background: var(--hover);
    color: var(--text-muted);
}
.mw-search:focus-within { border-color: var(--border-strong); background: var(--selected); }
.mw-search-icon { display: flex; align-items: center; flex: 0 0 auto; opacity: .65; }
.mw-search-icon svg { width: 13px; height: 13px; }
.mw-search .input {
    flex: 1;
    min-width: 0;
    height: 26px;
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .82em;
    outline: none;
}
.mw-search .hint-wrap { flex: 1; min-width: 0; display: flex; align-items: center; }
.mw-search .field-hint { left: 2px; right: 2px; font-size: .82em; }
.mw-add-row .field-hint { left: 9px; right: 9px; font-size: .84em; }
.mw-search-clear {
    flex: 0 0 auto;
    width: 18px;
    height: 18px;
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
.mw-search-clear:hover { background: var(--hover); color: var(--text); }
.mw-list-head {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 0 6px 3px;
    font-size: .72em;
    color: var(--text-muted);
}
.mw-list-head .mw-head-label { flex: 1; min-width: 0; }
.mw-list-head .mw-head-meta { flex: 0 0 auto; }
.mw-list-head[hidden] { display: none; }
.mw-list {
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex: 1 1 auto;
    min-height: 40px;
    padding: 1px;
}
/* 搜索过滤时双栏整体锁定高度，列表不再 flex 撑满：空态提示紧跟结果，余量留底部 */
.mw-panes.is-searching .mw-list { flex: 0 0 auto; }
.mw-empty {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 56px;
    padding: 12px 10px;
    border-radius: var(--r-sm);
    background: var(--hover);
    color: var(--text-muted);
    font-size: .78em;
    line-height: 1.45;
    text-align: center;
}
.mw-empty[hidden] { display: none; }
.mw-empty.is-error { color: var(--danger); }

/* 勾选框：Servo 原生 checkbox 样式不可控，用 button 角色 checkbox */
.mw-check {
    position: relative;
    flex: 0 0 auto;
    width: 15px;
    height: 15px;
    padding: 0;
    border: 1.5px solid var(--border-strong);
    border-radius: var(--r-xs);
    background: transparent;
    cursor: pointer;
}
.mw-check[data-checked="true"], .mw-check[aria-checked="true"] {
    background: var(--accent);
    border-color: var(--accent);
}
.mw-check[data-checked="true"]::after, .mw-check[aria-checked="true"]::after {
    content: "";
    position: absolute;
    left: 4px;
    top: 1px;
    width: 4px;
    height: 8px;
    border: solid var(--switch-knob);
    border-width: 0 1.8px 1.8px 0;
    transform: rotate(45deg);
}
.mw-check[data-checked="mixed"]::after {
    content: "";
    position: absolute;
    left: 2px;
    right: 2px;
    top: 5px;
    height: 2px;
    border-radius: 1px;
    background: var(--accent);
}
.mw-check:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

/* 左栏：服务模型候选行 */
.mw-avail-row {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 32px;
    padding: 4px 6px;
    border-radius: var(--r-sm);
    cursor: pointer;
}
.mw-avail-row:hover { background: var(--hover); }
.mw-avail-row[data-bound="true"] { background: var(--selected); }
.mw-avail-copy { flex: 1; min-width: 0; display: flex; align-items: baseline; gap: 8px; }
.mw-model-id {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    font-size: .86em;
    font-weight: 500;
    color: var(--text);
}
.mw-row-meta {
    flex: 0 0 auto;
    max-width: 48%;
    overflow: hidden;
    white-space: nowrap;
    font-size: .72em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}

/* 右栏：已绑定模型 */
.mw-add-row { display: flex; align-items: center; gap: 6px; }
.mw-add-row[hidden] { display: none; }
.mw-add-input { flex: 1; min-width: 0; height: 30px; font-size: .84em; }
.mw-add-row .action.small { min-height: 30px; padding: 0 11px; font-size: .8em; }
.mw-pane-head .action.small { min-height: 26px; padding: 0 9px; font-size: .78em; }
.mw-chosen-row {
    border-radius: var(--r-md);
    background: var(--sunken);
    border: 1px solid var(--border);
    transition: border-color .15s, background .15s;
}
.mw-chosen-head {
    display: flex;
    align-items: center;
    gap: 5px;
    padding: 5px 6px;
}
.mw-drag-handle {
    flex: 0 0 auto;
    width: 18px;
    height: 26px;
    padding: 0;
    border: 0;
    border-radius: var(--r-xs);
    background: transparent;
    color: var(--text-secondary);
    cursor: grab;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    touch-action: none;
    opacity: 1;
}
.mw-drag-handle:hover { background: var(--selected); color: var(--text); }
.mw-drag-handle:active { cursor: grabbing; }
.mw-chosen-copy { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.mw-chosen-name-line { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
.mw-chosen-name-line .mw-model-id { font-weight: 600; }
.mw-badges { display: flex; flex-wrap: wrap; gap: 4px; }
.mw-badges[hidden] { display: none; }
.model-badge {
    padding: 0 5px;
    border-radius: var(--r-xs);
    background: var(--selected);
    color: var(--text-secondary);
    font-size: .7em;
    line-height: 1.65;
    white-space: nowrap;
}
.model-badge-think { background: rgba(243, 156, 18, .16); color: #d68910; }
.model-badge-effort { background: rgba(155, 89, 182, .16); color: #8e44ad; }
.model-badge-vision { background: rgba(0, 120, 212, .14); color: #0078d4; }
.mw-adv-toggle {
    flex: 0 0 auto;
    min-height: 22px;
    padding: 0 7px;
    border: 1px solid transparent;
    border-radius: var(--r-pill);
    background: var(--selected);
    color: var(--text-muted);
    font: inherit;
    font-size: .7em;
    cursor: pointer;
}
.mw-adv-toggle:hover, .mw-adv-toggle[aria-expanded="true"] {
    color: var(--text);
    border-color: var(--border);
}
.mw-adv-toggle:focus-visible, .mw-drag-handle:focus-visible, .mw-icon-btn:focus-visible, .mw-adv-chip:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
}
.mw-icon-btn {
    flex: 0 0 auto;
    width: 22px;
    height: 22px;
    padding: 0;
    border: 0;
    border-radius: var(--r-xs);
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: 1.05em;
    line-height: 1;
    cursor: pointer;
}
.mw-icon-btn:hover { background: var(--selected); color: var(--text); }
.mw-remove:hover { color: var(--danger); }

/* 行内高级参数：与 codefox 模型高级面板同结构 */
.mw-adv {
    display: flex;
    flex-direction: column;
    padding: 2px 8px 8px;
    font-size: .82em;
}
.mw-adv[hidden] { display: none; }
.mw-adv-section {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 10px;
    padding: 8px 0;
    min-width: 0;
}
.mw-adv-section + .mw-adv-section { border-top: 1px solid var(--border); }
.mw-adv-section:last-child { padding-bottom: 2px; }
.mw-adv-heading { flex: 0 0 100%; color: var(--text); font-size: .82em; font-weight: 600; }
.mw-adv-field { flex: 1 1 calc(50% - 5px); min-width: 150px; display: flex; flex-direction: column; gap: 4px; position: relative; }
.mw-adv-label { display: flex; align-items: flex-start; gap: 6px; flex-wrap: wrap; min-height: 2.4em; line-height: 1.2; color: var(--text-secondary); font-size: .86em; }
.mw-auto-hint { color: var(--text-muted); font-size: .82em; }
.mw-adv-input-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mw-adv-input {
    flex: 0 0 auto;
    width: 130px;
    max-width: 100%;
    min-width: 70px;
    height: 28px;
    padding: 0 8px;
    font-size: .9em;
}
.mw-adv-input-row .mw-adv-input { flex: 0 1 130px; width: auto; }
.mw-adv-input-row .mw-adv-input.mw-effort-input {
    flex: 1 1 170px;
    height: auto;
    min-height: 28px;
    padding: 4px 8px;
    line-height: 1.35;
    resize: none;
    overflow: hidden;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;
}
.mw-effort-mirror {
    position: absolute;
    left: 0;
    right: 0;
    top: 0;
    visibility: hidden;
    pointer-events: none;
    box-sizing: border-box;
    border: 1px solid transparent;
    padding: 4px 8px;
    font: inherit;
    font-size: .9em;
    line-height: 1.35;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;
}
.mw-adv-select-host { min-width: 0; }
.mw-adv .dropdown { flex: 0 0 auto; width: 190px; max-width: 100%; min-width: 110px; }
.mw-adv .dropdown .select { width: 100%; min-height: 28px; padding: 0 26px 0 8px; font-size: .86em; }
.mw-adv .dropdown .menu { max-height: 190px; font-size: .86em; }
.mw-chips { display: flex; flex-wrap: wrap; gap: 4px; }
.mw-adv-chip {
    min-height: 22px;
    padding: 0 6px;
    border: 1px solid var(--border);
    border-radius: var(--r-pill);
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: .72em;
    cursor: pointer;
}
.mw-adv-chip:hover { color: var(--text); border-color: var(--border-strong); }
.mw-adv-chip[data-active="true"] {
    border-color: var(--accent);
    color: var(--accent);
    background: var(--selected);
}
@media (max-width: 760px) {
    .mw-panes { flex-direction: column; }
    .mw-discovery { max-width: 130px; }

}
mark.hl {
    padding: 0 1px;
    border-radius: 2px;
    background: var(--selected);
    color: var(--text);
}
"""

SCRIPT = r"""
const MW_CTX_PRESETS = [
    { label: "200k", tokens: 200000 },
    { label: "400k", tokens: 400000 },
    { label: "1M", tokens: 1000000 },
    { label: "1Mi", tokens: 1048576 },
    { label: "1.05M", tokens: 1050000 },
];
const MW_GRIP_HTML = '<span class="wds-grip" aria-hidden="true"></span>';
const MW_MAX_PRESETS = [
    { label: "8Ki", tokens: 8192 },
    { label: "64k", tokens: 64000 },
    { label: "64Ki", tokens: 65536 },
    { label: "128k", tokens: 128000 },
    { label: "384Ki", tokens: 393216 },
];
const MW_EFFORT_OFF = new Set(["none", "no_think", "nothink", "off", "disabled"]);

function mwParseEffortLevels(raw) {
    return String(raw == null ? "" : raw)
        .replace(/[，、；;\r\n]+/g, ",")
        .replace(/\//g, ",")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
}

function mwEffortKey(level) {
    return String(level == null ? "" : level).trim().toLowerCase();
}

function mwUniqueEfforts(list) {
    const seen = new Set();
    const out = [];
    for (const item of list || []) {
        const text = String(item == null ? "" : item).trim();
        const key = mwEffortKey(text);
        if (!text || seen.has(key)) continue;
        seen.add(key);
        out.push(text);
    }
    return out;
}


function mwLocalSelect(options, value, onChange, ariaLabel) {
    const wrap = el("div", "dropdown");
    const btn = el("button", "select");
    btn.type = "button";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    if (ariaLabel) btn.setAttribute("aria-label", ariaLabel);
    const current = options.find((o) => o.value === value) || options[0];
    btn.textContent = current ? current.label : "";
    const menu = el("ul", "menu");
    menu.setAttribute("role", "listbox");
    menu.hidden = true;

    const items = options.map((opt) => {
        const li = el("li", null, opt.label);
        li.setAttribute("role", "option");
        li.dataset.value = opt.value;
        li.setAttribute("aria-selected", opt.value === value ? "true" : "false");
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

    function pick(opt) {
        btn.textContent = opt.label;
        for (const li of items) {
            li.setAttribute("aria-selected", li.dataset.value === opt.value ? "true" : "false");
        }
        close(true);
        onChange(opt.value);
    }
    function open() {
        menu.hidden = false;
        btn.setAttribute("aria-expanded", "true");
        const sel = items.find((li) => li.getAttribute("aria-selected") === "true") || items[0];
        if (sel) sel.focus();
        document.addEventListener("mousedown", onDocDown, true);
        if (bridge && bridge.setMenuOpen) bridge.setMenuOpen(true);
    }
    function close(refocus) {
        if (menu.hidden) return;
        menu.hidden = true;
        btn.setAttribute("aria-expanded", "false");
        document.removeEventListener("mousedown", onDocDown, true);
        if (bridge && bridge.setMenuOpen) bridge.setMenuOpen(false);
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
        }
    });
    wrap.appendChild(btn);
    wrap.appendChild(menu);
    return wrap;
}

function mwRenderBadges(container, badges) {
    container.textContent = "";
    for (const b of badges || []) {
        const label = typeof b === "string" ? b : (b && b.text) || "";
        const tone = typeof b === "string" ? "" : (b && b.tone) || "";
        if (!label) continue;
        container.appendChild(el("span", "model-badge" + (tone ? " model-badge-" + tone : ""), label));
    }
    container.hidden = !container.childNodes.length;
}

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
    function open() {
        menu.hidden = false;
        // 菜单是绝对定位，超出 ServoView 边界会被裁；空间不足就朝上弹
        const rect = btn.getBoundingClientRect();
        menu.classList.toggle("up", rect.top > menu.offsetHeight + 12);
        menu.classList.toggle("down", rect.top <= menu.offsetHeight + 12);
        btn.setAttribute("aria-expanded", "true");
        syncSelected();
        const sel = items.find((li) => li.getAttribute("aria-selected") === "true") || items[0];
        if (sel) sel.focus();
        document.addEventListener("mousedown", onDocDown, true);
        bridge && bridge.setMenuOpen(true);
    }
    function close(refocus) {
        if (menu.hidden) return;
        menu.hidden = true;
        btn.setAttribute("aria-expanded", "false");
        document.removeEventListener("mousedown", onDocDown, true);
        bridge && bridge.setMenuOpen(false);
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
        "div",
        "pe-field" +
            (row.toggle ? " pe-field-toggle" : "") +
            (row.toggles ? " pe-field-toolbar" : "")
    );
    wrap.appendChild(el("span", "pe-label", row.title || ""));
    if (row.icon) {
        const img = el("img", "pe-icon");
        img.src = row.icon;
        img.alt = "";
        wrap.appendChild(img);
    }
    const value = el("div", "pe-value");
    if (row.options) {
        value.appendChild(
            makeSelect({ key: row.key, options: row.options }, state.values[row.key], "")
        );
    } else if (row.toggles) {
        for (const t of row.toggles) {
            const group = el("span", "pe-toggle-group");
            group.appendChild(el("span", "pe-toggle-label", t.label || ""));
            group.appendChild(makeSwitch({ key: t.key }, !!state.values[t.key], ""));
            value.appendChild(group);
        }
    } else if (row.toggle) {
        value.appendChild(makeSwitch({ key: row.key }, !!state.values[row.key], ""));
    } else if (row.plain) {
        value.appendChild(el("span", "pe-readonly", state.values[row.key] || ""));
    } else {
        const input = el("input", "input");
        input.type = row.password ? "password" : "text";
        input.placeholder = row.placeholder || "";
        input.value = state.values[row.key] != null ? state.values[row.key] : "";
        input.dataset.key = row.key;
        if (row.readonly) input.disabled = true;
        if (row.mono) input.classList.add("mono");
        const commit = () => bridge && bridge.setValue(row.key, input.value);
        input.addEventListener("change", commit);
        input.addEventListener("blur", commit);
        if (row.suggestions && row.suggestions.length) {
            value.appendChild(makeSuggestCombo(row, input, commit));
        } else {
            value.appendChild(input);
        }
    }
    for (const btn of row.buttons || []) {
        const b = el("button", btn.danger ? "action small danger" : "action small", btn.label);
        b.type = "button";
        b.dataset.action = btn.action || "";
        b.addEventListener("click", () => bridge && bridge.invoke(btn.action));
        value.appendChild(b);
    }
    wrap.appendChild(value);
    return wrap;
}

function makeModels(row) {
    const box = el("div", "models");
    box.dataset.key = row.key || "";

    let chosen = (row.items || []).slice();
    let available = (row.available || []).slice();
    let discovery = Object.assign({ status: "idle", text: "", error: "" }, row.discovery || {});
    let qAvailable = "";
    let qChosen = "";
    let searchHeightLock = 0;
    let visibleAvailable = [];
    const expanded = new Set();
    const pendingTimers = {};
    const rowRefs = {};

    const matches = (item, q) => !q || String(item.name || "").toLowerCase().includes(q);

    function chosenNameSet() {
        return new Set(chosen.map((it) => it.name));
    }
    function availableNameSet() {
        return new Set(available.map((it) => it.name));
    }
    function flushAllAdv() {
        for (const name of Object.keys(pendingTimers)) {
            clearTimeout(pendingTimers[name]);
            delete pendingTimers[name];
            const item = chosen.find((it) => it.name === name);
            if (item) sendAdv(item);
        }
    }
    function parsePositiveInt(raw) {
        if (raw === "" || raw == null) return null;
        const text = String(raw).replace(/[, _]/g, "").trim();
        if (!text) return null;
        const n = Number(text);
        return Number.isFinite(n) && n > 0 ? Math.floor(n) : null;
    }
    function buildAdvPayload(item) {
        const adv = item.adv || {};
        const effortPinned =
            adv.effort_pinned === undefined
                ? mwParseEffortLevels(adv.effort).length > 0
                : adv.effort_pinned === true;
        return {
            name: item.name,
            // 未手动固定的上下文/最大输出跟随目录：回传 null 清除声明，不把默认值误写成固定值
            context: adv.context_pinned === true ? parsePositiveInt(adv.context) : null,
            max_output: adv.max_output_pinned === true ? parsePositiveInt(adv.max_output) : null,
            vision: adv.vision === true || adv.vision === false ? adv.vision : null,
            thinking: adv.thinking === true || adv.thinking === false ? adv.thinking : null,
            thinking_param: adv.thinking_param || "",
            effort: effortPinned ? String(adv.effort == null ? "" : adv.effort) : "",
            default_effort: String(adv.default_effort == null ? "" : adv.default_effort),
            protocol: adv.protocol || "",
        };
    }
    function sendAdv(item) {
        if (!bridge) return;
        bridge.invoke("pe:model:adv:" + JSON.stringify(buildAdvPayload(item)));
    }
    function queueAdv(item, immediate) {
        const key = item.name;
        if (pendingTimers[key]) {
            clearTimeout(pendingTimers[key]);
            delete pendingTimers[key];
        }
        if (immediate) {
            sendAdv(item);
            return;
        }
        pendingTimers[key] = setTimeout(() => {
            delete pendingTimers[key];
            sendAdv(item);
        }, 450);
    }

    // ── 顶栏/搜索/添加等稳定 DOM ────────────────────────────────
    const panes = el("div", "mw-panes");

    // 搜索过滤会让列表变短，整页高度缩水后宿主 setFixedHeight 会把外层
    // QScrollArea 的滚动条值钳到新上限（清空搜索也不回填，滚轮位置被重置）。
    // 过滤期间给双栏区加 min-height 锁住整页高度；is-searching 让列表不再
    // flex 撑满，命中行与「没有匹配」提示仍贴在搜索框下方，余量留在栏底。
    function syncSearchHeightLock() {
        const searching = !!(qAvailable.trim() || qChosen.trim());
        if (searching) {
            if (!searchHeightLock) {
                const h = Math.ceil(panes.getBoundingClientRect().height);
                if (h > 0) {
                    searchHeightLock = h;
                    panes.style.minHeight = h + "px";
                }
            }
            if (searchHeightLock) panes.classList.add("is-searching");
        } else if (searchHeightLock) {
            searchHeightLock = 0;
            panes.style.minHeight = "";
            panes.classList.remove("is-searching");
        }
    }

    // 左：服务模型
    const leftPane = el("section", "mw-pane mw-available");
    const leftHead = el("div", "mw-pane-head");
    const leftTitle = el("h4", "mw-title", "该服务的模型");
    const leftCount = el("span", "mw-count", "0");
    leftTitle.appendChild(leftCount);
    leftHead.appendChild(leftTitle);
    const leftActions = el("div", "mw-head-actions");
    const discoveryEl = el("span", "mw-discovery", "");
    leftActions.appendChild(discoveryEl);
    const reloadBtn = el("button", "action small mw-reload", "获取列表");
    reloadBtn.type = "button";
    reloadBtn.addEventListener("click", () => {
        flushAllAdv();
        if (bridge) bridge.invoke("pe:fetch");
    });
    leftActions.appendChild(reloadBtn);
    leftHead.appendChild(leftActions);
    leftPane.appendChild(leftHead);

    const leftSearch = el("div", "mw-search");
    const leftSearchIcon = el("span", "mw-search-icon");
    leftSearchIcon.innerHTML = SEARCH_ICON;
    leftSearch.appendChild(leftSearchIcon);
    const leftSearchInput = el("input", "input");
    leftSearchInput.type = "text";
    leftSearchInput.spellcheck = false;
    leftSearchInput.placeholder = row.available_search_placeholder || "搜索服务模型";
    leftSearchInput.setAttribute("aria-label", row.available_search_placeholder || "搜索服务模型");
    const leftClear = el("button", "mw-search-clear", "×");
    leftClear.type = "button";
    leftClear.setAttribute("aria-label", "清空搜索");
    leftClear.hidden = true;
    leftSearch.appendChild(leftSearchInput);
    leftSearch.appendChild(leftClear);
    leftPane.appendChild(leftSearch);

    const availHead = el("div", "mw-list-head");
    const availAllCheck = el("button", "mw-check");
    availAllCheck.type = "button";
    availAllCheck.setAttribute("role", "checkbox");
    availAllCheck.dataset.checked = "false";
    availAllCheck.setAttribute("aria-label", "全选服务模型");
    availAllCheck.addEventListener("click", () => {
        const names = visibleAvailable.map((it) => it.name);
        if (!names.length) return;
        const boundSet = chosenNameSet();
        const allBound = names.every((n) => boundSet.has(n));
        flushAllAdv();
        if (bridge) {
            bridge.invoke("pe:model:batchbind:" + JSON.stringify({ names, bind: !allBound }));
        } else {
            if (allBound) {
                const drop = new Set(names);
                chosen = chosen.filter((it) => !drop.has(it.name));
            } else {
                for (const it of visibleAvailable) {
                    if (!chosen.some((c) => c.name === it.name)) chosen.push(Object.assign({}, it));
                }
            }
            render();
        }
    });
    availHead.appendChild(availAllCheck);
    availHead.appendChild(el("span", "mw-head-label", "模型"));
    availHead.appendChild(el("span", "mw-head-meta", "上下文 / 输出"));
    leftPane.appendChild(availHead);

    const availList = el("div", "mw-list mw-available-list");
    leftPane.appendChild(availList);
    const availEmpty = el("div", "mw-empty");
    leftPane.appendChild(availEmpty);

    let availTimer = null;
    leftSearchInput.addEventListener("input", () => {
        leftClear.hidden = !leftSearchInput.value;
        if (availTimer) clearTimeout(availTimer);
        availTimer = setTimeout(() => {
            qAvailable = leftSearchInput.value;
            renderAvailable();
        }, 120);
    });
    leftSearchInput.addEventListener("keydown", (e) => {
        if (e.key !== "Escape" || !leftSearchInput.value) return;
        e.preventDefault();
        leftSearchInput.value = "";
        leftClear.hidden = true;
        qAvailable = "";
        renderAvailable();
    });
    leftClear.addEventListener("click", () => {
        leftSearchInput.value = "";
        leftClear.hidden = true;
        qAvailable = "";
        renderAvailable();
        leftSearchInput.focus();
    });

    // 右：已绑定模型
    const rightPane = el("section", "mw-pane mw-chosen");
    const rightHead = el("div", "mw-pane-head");
    const rightTitle = el("h4", "mw-title", "模型配置");
    const rightCount = el("span", "mw-count", "0");
    rightTitle.appendChild(rightCount);
    rightHead.appendChild(rightTitle);
    const rightActions = el("div", "mw-head-actions");
    const addToggle = el("button", "action small", "+ 添加");
    addToggle.type = "button";
    addToggle.addEventListener("click", () => {
        addRow.hidden = !addRow.hidden;
        if (!addRow.hidden) addInput.focus();
        reportHeight();
    });
    rightActions.appendChild(addToggle);
    rightHead.appendChild(rightActions);
    rightPane.appendChild(rightHead);

    const rightSearch = el("div", "mw-search");
    const rightSearchIcon = el("span", "mw-search-icon");
    rightSearchIcon.innerHTML = SEARCH_ICON;
    rightSearch.appendChild(rightSearchIcon);
    const rightSearchInput = el("input", "input");
    rightSearchInput.type = "text";
    rightSearchInput.spellcheck = false;
    rightSearchInput.placeholder = row.search_placeholder || "搜索已绑定模型";
    rightSearchInput.setAttribute("aria-label", row.search_placeholder || "搜索已绑定模型");
    const rightClear = el("button", "mw-search-clear", "×");
    rightClear.type = "button";
    rightClear.setAttribute("aria-label", "清空搜索");
    rightClear.hidden = true;
    rightSearch.appendChild(rightSearchInput);
    rightSearch.appendChild(rightClear);
    rightPane.appendChild(rightSearch);

    const addRow = el("div", "mw-add-row");
    addRow.hidden = true;
    const addInput = el("input", "input mw-add-input");
    addInput.type = "text";
    addInput.spellcheck = false;
    addInput.placeholder = row.add_placeholder || "输入模型 ID 添加";
    addInput.setAttribute("aria-label", row.add_placeholder || "添加模型");
    const addBtn = el("button", "action small", "添加");
    addBtn.type = "button";
    const doAddCustom = () => {
        const value = addInput.value.trim();
        if (!value) return;
        flushAllAdv();
        addInput.value = "";
        if (bridge) {
            bridge.invoke((row.add_action || "pe:model:add") + ":" + value);
        } else {
            for (const name of value.split(/[,，]+/).map((s) => s.trim()).filter(Boolean)) {
                if (!chosen.some((c) => c.name === name)) {
                    chosen.push({ name, meta: "", badges: [], adv: {} });
                }
            }
            render();
        }
    };
    addInput.addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        doAddCustom();
    });
    addBtn.addEventListener("click", doAddCustom);
    addRow.appendChild(addInput);
    addRow.appendChild(addBtn);
    rightPane.appendChild(addRow);

    const chosenList = el("div", "mw-list mw-chosen-list");
    rightPane.appendChild(chosenList);
    const chosenEmpty = el("div", "mw-empty");
    rightPane.appendChild(chosenEmpty);

    let chosenTimer = null;
    rightSearchInput.addEventListener("input", () => {
        rightClear.hidden = !rightSearchInput.value;
        if (chosenTimer) clearTimeout(chosenTimer);
        chosenTimer = setTimeout(() => {
            qChosen = rightSearchInput.value;
            renderChosen();
        }, 120);
    });
    rightSearchInput.addEventListener("keydown", (e) => {
        if (e.key !== "Escape" || !rightSearchInput.value) return;
        e.preventDefault();
        rightSearchInput.value = "";
        rightClear.hidden = true;
        qChosen = "";
        renderChosen();
    });
    rightClear.addEventListener("click", () => {
        rightSearchInput.value = "";
        rightClear.hidden = true;
        qChosen = "";
        renderChosen();
        rightSearchInput.focus();
    });

    panes.appendChild(leftPane);
    panes.appendChild(rightPane);
    box.appendChild(panes);

    function toggleBind(name) {
        if (bridge) {
            bridge.invoke("pe:model:bind:" + JSON.stringify(name));
            return;
        }
        const idx = chosen.findIndex((it) => it.name === name);
        if (idx >= 0) {
            chosen.splice(idx, 1);
        } else {
            const src = available.find((it) => it.name === name) || { name };
            chosen.push(Object.assign({ meta: "", badges: [], adv: {} }, src));
        }
        render();
    }
    function sendRemove(name) {
        if (bridge) {
            bridge.invoke("pe:model:remove:" + JSON.stringify(name));
            return;
        }
        chosen = chosen.filter((it) => it.name !== name);
        render();
    }
    // 系统级拖拽排序：与工作台起始页共用浮起/占位槽/FLIP 补位视觉
    if (window.WebDragSort && window.WebDragSort.attach) {
        window.WebDragSort.attach(chosenList, {
            itemSelector: ".mw-chosen-row",
            handleSelector: ".mw-drag-handle",
            onReorder: function (info) {
                const row = info.row;
                const name = (row && row.dataset && row.dataset.model) || "";
                if (!name) return;
                const order = info.order || [];
                const idx = order.indexOf(row);
                const nextRow = idx >= 0 ? order[idx + 1] : null;
                const prevRow = idx >= 0 ? order[idx - 1] : null;
                let target = "";
                let before = true;
                if (nextRow && nextRow.dataset && nextRow.dataset.model) {
                    target = nextRow.dataset.model;
                    before = true;
                } else if (prevRow && prevRow.dataset && prevRow.dataset.model) {
                    target = prevRow.dataset.model;
                    before = false;
                }
                flushAllAdv();
                if (bridge) {
                    bridge.invoke("pe:model:move:" + JSON.stringify({ name: name, target: target, before: before }));
                    return;
                }
                const from = chosen.findIndex((it) => it.name === name);
                if (from < 0) return;
                const moved = chosen.splice(from, 1)[0];
                if (target) {
                    const targetIdx = chosen.findIndex((it) => it.name === target);
                    if (targetIdx >= 0) chosen.splice(before ? targetIdx : targetIdx + 1, 0, moved);
                    else chosen.push(moved);
                } else {
                    chosen.push(moved);
                }
                render();
            },
        });
    }


    function buildAdvBody(item) {
        const adv = item.adv || (item.adv = {});
        const auto = adv.auto || {};
        const body = el("div", "mw-adv");

        function fieldWrap(labelText, autoText) {
            const field = el("div", "mw-adv-field");
            const label = el("div", "mw-adv-label");
            label.appendChild(el("span", null, labelText));
            if (autoText) label.appendChild(el("span", "mw-auto-hint", "自动：" + autoText));
            field.appendChild(label);
            return field;
        }
        function triSelect(labelText, autoText, key) {
            const field = fieldWrap(labelText, autoText);
            const value = adv[key] === true ? "true" : (adv[key] === false ? "false" : "");
            const sel = mwLocalSelect(
                [
                    { value: "", label: "自动" },
                    { value: "true", label: "是" },
                    { value: "false", label: "否" },
                ],
                value,
                (next) => {
                    adv[key] = next === "" ? null : next === "true";
                    queueAdv(item, true);
                },
                labelText
            );
            field.appendChild(sel);
            return field;
        }
        function limitField(labelText, autoText, key, presets) {
            const field = el("div", "mw-adv-field");
            const label = el("div", "mw-adv-label");
            label.appendChild(el("span", null, labelText));
            const hint = el("span", "mw-auto-hint", "");
            label.appendChild(hint);
            field.appendChild(label);
            const row = el("div", "mw-adv-input-row");
            const input = el("input", "input mw-adv-input");
            input.type = "text";
            input.inputMode = "numeric";
            input.spellcheck = false;
            input.setAttribute("aria-label", labelText);
            input.value = adv[key] != null && adv[key] !== "" ? String(adv[key]) : "";
            const pinsKey = key === "context" ? "context_pinned" : "max_output_pinned";
            if (adv[pinsKey] === undefined) adv[pinsKey] = false;
            const autoRaw = key === "context" ? (auto.context_raw != null ? auto.context_raw : "") : (auto.max_output_raw != null ? auto.max_output_raw : "");
            const updateHint = () => {
                const cat = auto[key];
                hint.textContent = (adv[pinsKey] ? "自定义" : "跟随目录") + (cat ? " · " + cat : "");
            };
            const chips = el("div", "mw-chips");
            const chipBtns = [];
            const syncChips = () => {
                const current = adv[key] != null && adv[key] !== "" ? String(adv[key]).trim() : "";
                for (const chip of chipBtns) {
                    chip.dataset.active = chip.dataset.tokens === current ? "true" : "false";
                }
            };
            for (const preset of presets) {
                const chip = el("button", "mw-adv-chip", preset.label);
                chip.type = "button";
                chip.dataset.tokens = String(preset.tokens);
                chip.title = String(preset.tokens) + " tokens";
                chip.addEventListener("click", () => {
                    adv[key] = preset.tokens;
                    adv[pinsKey] = true;
                    input.value = String(preset.tokens);
                    updateHint();
                    syncChips();
                    queueAdv(item, true);
                });
                chipBtns.push(chip);
                chips.appendChild(chip);
            }
            input.addEventListener("input", () => {
                adv[key] = input.value;
                adv[pinsKey] = input.value.trim() !== "";
                updateHint();
                syncChips();
                queueAdv(item);
            });
            input.addEventListener("change", () => {
                const text = input.value.trim();
                if (!text && autoRaw !== "" && autoRaw != null) {
                    adv[key] = autoRaw;
                    adv[pinsKey] = false;
                    input.value = String(autoRaw);
                } else {
                    adv[key] = text;
                    adv[pinsKey] = text !== "";
                }
                updateHint();
                syncChips();
                queueAdv(item, true);
            });
            updateHint();
            syncChips();
            row.appendChild(input);
            row.appendChild(chips);
            field.appendChild(row);
            return field;
        }

        // 1) 上下文窗口 / 最大输出（对应声明_上下文长度 / 声明_最大输出）
        const limitsSection = el("section", "mw-adv-section");
        limitsSection.appendChild(el("div", "mw-adv-heading", "上下文与输出"));
        limitsSection.appendChild(limitField("上下文窗口", auto.context || "未知", "context", MW_CTX_PRESETS));
        limitsSection.appendChild(limitField("最大输出", auto.max_output || "未知", "max_output", MW_MAX_PRESETS));
        body.appendChild(limitsSection);

        // 2) 思考（支持思考 / 思考参数 / 思考强度）
        const thinkSection = el("section", "mw-adv-section");
        thinkSection.appendChild(el("div", "mw-adv-heading", "思考"));
        thinkSection.appendChild(triSelect("支持思考", auto.thinking || "未知", "thinking"));
        const paramField = fieldWrap("思考参数", auto.thinking_param || "未知");
        paramField.appendChild(
            mwLocalSelect(
                [
                    { value: "", label: "自动" },
                    { value: "thinking", label: "thinking" },
                    { value: "thinking_budget", label: "thinking_budget" },
                    { value: "reasoning_effort", label: "reasoning_effort" },
                ],
                adv.thinking_param || "",
                (next) => {
                    adv.thinking_param = next;
                    queueAdv(item, true);
                },
                "思考参数"
            )
        );
        thinkSection.appendChild(paramField);
        if (adv.effort_pinned === undefined) {
            adv.effort_pinned = mwParseEffortLevels(adv.effort).length > 0;
        }
        if (adv.default_effort == null) adv.default_effort = "";
        const autoEffortValues = mwUniqueEfforts(
            auto.effort_values && auto.effort_values.length
                ? auto.effort_values
                : auto.effort && auto.effort !== "未知"
                  ? mwParseEffortLevels(auto.effort)
                  : []
        );
        const autoEffortText = autoEffortValues.join("/");

        const effortField = el("div", "mw-adv-field");
        const effortLabel = el("div", "mw-adv-label");
        effortLabel.appendChild(el("span", null, "思考强度"));
        const effortHint = el("span", "mw-auto-hint", "");
        effortLabel.appendChild(effortHint);
        effortField.appendChild(effortLabel);
        const effortRow = el("div", "mw-adv-input-row");
        const effortInput = el("textarea", "input mw-adv-input mw-effort-input");
        effortInput.rows = 1;
        effortInput.spellcheck = false;
        effortInput.setAttribute("wrap", "soft");
        effortInput.title = "声明该模型支持的思考强度档位（/ 或逗号分隔）；留空跟随目录";
        effortInput.setAttribute("aria-label", "思考强度");
        effortInput.value = adv.effort_pinned ? String(adv.effort || "") : autoEffortText;
        effortRow.appendChild(effortInput);
        effortField.appendChild(effortRow);
        const effortMirror = el("div", "mw-effort-mirror");
        effortMirror.setAttribute("aria-hidden", "true");
        effortField.appendChild(effortMirror);
        const autoGrowEffort = () => {
            let text = effortInput.value;
            if (!text) text = " ";
            if (text.endsWith("\n")) text += " ";
            effortMirror.textContent = text;
            const h = Math.max(28, Math.ceil(effortMirror.offsetHeight));
            effortInput.style.height = h + "px";
        };
        effortInput.__autoGrow = autoGrowEffort;

        const defaultEffortField = el("div", "mw-adv-field");
        const defaultEffortLabel = el("div", "mw-adv-label");
        defaultEffortLabel.appendChild(el("span", null, "默认思考强度"));
        const defaultEffortHint = el("span", "mw-auto-hint", "");
        defaultEffortLabel.appendChild(defaultEffortHint);
        defaultEffortField.appendChild(defaultEffortLabel);
        const defaultEffortHost = el("div", "mw-adv-select-host");
        defaultEffortField.appendChild(defaultEffortHost);

        const declaredEffortLevels = () =>
            adv.effort_pinned === true ? mwParseEffortLevels(adv.effort) : [];
        const effectiveEffortLevels = () => {
            const declared = declaredEffortLevels();
            return declared.length ? declared : autoEffortValues.slice();
        };
        const autoDefaultEffort = () => {
            if (auto.default_effort_fixed) {
                return String(auto.default_effort || "");
            }
            if (adv.thinking === false) return "";
            const declared = declaredEffortLevels();
            if (declared.length) {
                const nonOff = declared.find((v) => !MW_EFFORT_OFF.has(mwEffortKey(v)));
                return nonOff || declared[0];
            }
            if (adv.thinking === true) return "";
            if (auto.default_effort) return String(auto.default_effort);
            const levels = autoEffortValues;
            if (levels.length) {
                const nonOff = levels.find((v) => !MW_EFFORT_OFF.has(mwEffortKey(v)));
                return nonOff || levels[0];
            }
            const tp = String(adv.thinking_param || auto.thinking_param || "");
            return tp === "reasoning_effort" ? "medium" : "";
        };
        const updateDefaultEffortHint = () => {
            if (String(adv.default_effort || "")) {
                defaultEffortHint.textContent = "自定义";
            } else {
                const autoVal = autoDefaultEffort();
                defaultEffortHint.textContent = "自动" + (autoVal ? "：" + autoVal : "");
            }
        };
        const renderDefaultEffortSelect = () => {
            const levels = mwUniqueEfforts(effectiveEffortLevels());
            const current = String(adv.default_effort || "");
            const options = [{ value: "", label: "自动" }];
            const seen = new Set([""]);
            for (const level of levels) {
                options.push({ value: level, label: level });
                seen.add(mwEffortKey(level));
            }
            if (current && !seen.has(mwEffortKey(current))) {
                options.push({ value: current, label: current });
            }
            const matched = current
                ? options.find((o) => o.value && mwEffortKey(o.value) === mwEffortKey(current))
                : null;
            const selected = matched ? matched.value : current;
            defaultEffortHost.textContent = "";
            defaultEffortHost.appendChild(
                mwLocalSelect(
                    options,
                    selected,
                    (next) => {
                        adv.default_effort = next;
                        updateDefaultEffortHint();
                        queueAdv(item, true);
                    },
                    "默认思考强度"
                )
            );
        };
        const syncEffortUI = (committed) => {
            if (adv.effort_pinned === true && !mwParseEffortLevels(adv.effort).length) {
                adv.effort_pinned = false;
            }
            if (committed && adv.default_effort) {
                const levels = effectiveEffortLevels();
                const key = mwEffortKey(adv.default_effort);
                if (levels.length && !levels.some((v) => mwEffortKey(v) === key)) {
                    adv.default_effort = "";
                }
            }
            const pinned = adv.effort_pinned === true;
            effortHint.textContent = pinned ? "自定义" : "跟随目录";
            renderDefaultEffortSelect();
            updateDefaultEffortHint();
            autoGrowEffort();
        };
        effortInput.addEventListener("keydown", (e) => {
            if (e.key === "Enter") {
                e.preventDefault();
                effortInput.blur();
            }
        });
        effortInput.addEventListener("input", () => {
            adv.effort = effortInput.value;
            adv.effort_pinned = mwParseEffortLevels(effortInput.value).length > 0;
            syncEffortUI(false);
            queueAdv(item);
        });
        effortInput.addEventListener("change", () => {
            const levels = mwUniqueEfforts(mwParseEffortLevels(effortInput.value));
            const autoKeys = autoEffortValues.map(mwEffortKey).sort().join(",");
            const nextKeys = levels.map(mwEffortKey).sort().join(",");
            if (!levels.length || (autoEffortValues.length && nextKeys === autoKeys)) {
                adv.effort = "";
                adv.effort_pinned = false;
                effortInput.value = autoEffortText;
            } else {
                adv.effort = levels.join("/");
                adv.effort_pinned = true;
                effortInput.value = adv.effort;
            }
            syncEffortUI(true);
            queueAdv(item, true);
        });
        syncEffortUI(false);
        setTimeout(autoGrowEffort, 0);
        thinkSection.appendChild(effortField);
        thinkSection.appendChild(defaultEffortField);
        body.appendChild(thinkSection);

        // 3) 能力与接口入口（支持图片 / 接口入口）
        const capSection = el("section", "mw-adv-section");
        capSection.appendChild(el("div", "mw-adv-heading", "能力与接口"));
        capSection.appendChild(triSelect("支持图片输入", auto.vision || "未知", "vision"));
        const protoField = fieldWrap("接口入口", "自动");
        const protoOptions = (adv.protocol_options && adv.protocol_options.length
            ? adv.protocol_options
            : [["", "自动"]]
        ).map((pair) => ({ value: pair[0], label: pair[1] }));
        protoField.appendChild(
            mwLocalSelect(
                protoOptions,
                adv.protocol || "",
                (next) => {
                    adv.protocol = next;
                    queueAdv(item, true);
                },
                "接口入口"
            )
        );
        capSection.appendChild(protoField);
        body.appendChild(capSection);
        return body;
    }

    function renderDiscovery() {
        discoveryEl.textContent = discovery.text || "";
        discoveryEl.dataset.status = discovery.status || "idle";
        const loading = discovery.status === "loading";
        reloadBtn.disabled = loading;
        reloadBtn.textContent = loading ? "获取中…" : "获取列表";
    }

    function renderAvailable() {
        syncSearchHeightLock();
        const bound = chosenNameSet();
        const q = qAvailable.trim().toLowerCase();
        visibleAvailable = available.filter((it) => matches(it, q));
        leftCount.textContent = String(available.length);
        availList.textContent = "";
        availHead.hidden = visibleAvailable.length === 0;
        if (visibleAvailable.length) {
            const boundVisible = visibleAvailable.filter((it) => bound.has(it.name)).length;
            const state = boundVisible === visibleAvailable.length
                ? "true"
                : (boundVisible > 0 ? "mixed" : "false");
            availAllCheck.dataset.checked = state;
            availAllCheck.setAttribute("aria-checked", state === "true" ? "true" : "false");
            availAllCheck.setAttribute("aria-label", state === "true" ? "取消全选服务模型" : "全选服务模型");
        }
        for (const item of visibleAvailable) {
            const isBound = bound.has(item.name);
            const line = el("div", "mw-avail-row");
            line.dataset.model = item.name;
            line.dataset.bound = isBound ? "true" : "false";
            if (item.custom) line.dataset.custom = "true";
            const check = el("button", "mw-check");
            check.type = "button";
            check.setAttribute("role", "checkbox");
            check.setAttribute("aria-checked", isBound ? "true" : "false");
            check.setAttribute("aria-label", (isBound ? "取消绑定 " : "绑定 ") + item.name);
            if (isBound) check.dataset.checked = "true";
            check.addEventListener("click", (e) => {
                e.stopPropagation();
                flushAllAdv();
                toggleBind(item.name);
            });
            line.appendChild(check);

            const copy = el("div", "mw-avail-copy");
            const name = el("span", "mw-model-id");
            name.setAttribute("data-fit", "");
            name.setAttribute("data-full", item.name);
            name.setAttribute("data-query", q);
            name.title = item.name;
            name.textContent = item.name;
            copy.appendChild(name);
            if (item.meta) {
                const meta = el("span", "mw-row-meta", item.meta);
                meta.title = item.meta;
                copy.appendChild(meta);
            }
            line.appendChild(copy);
            line.addEventListener("click", (e) => {
                if (e.target && e.target.closest && e.target.closest("button")) return;
                flushAllAdv();
                toggleBind(item.name);
            });
            availList.appendChild(line);
        }
        availEmpty.hidden = visibleAvailable.length > 0;
        availEmpty.classList.remove("is-error");
        if (!visibleAvailable.length) {
            if (q) {
                availEmpty.textContent = "没有匹配的模型";
            } else if (discovery.status === "loading") {
                availEmpty.textContent = "正在获取模型列表…";
            } else if (discovery.status === "error") {
                availEmpty.classList.add("is-error");
                availEmpty.textContent = discovery.error
                    ? "获取失败：" + discovery.error
                    : (discovery.text || "无法获取模型列表，可手动添加");
            } else {
                availEmpty.textContent = row.available_empty || "暂无服务模型，填写地址后自动获取";
            }
        }
        fitAll(availList);
        reportHeight();
    }

    function renderChosen() {
        syncSearchHeightLock();
        Object.keys(rowRefs).forEach((k) => delete rowRefs[k]);
        const q = qChosen.trim().toLowerCase();
        const visible = chosen.filter((it) => matches(it, q));
        rightCount.textContent = String(chosen.length);
        chosenList.textContent = "";
        const availNames = availableNameSet();
        const customAvail = new Set(
            available.filter((it) => it && it.custom).map((it) => it.name)
        );

        visible.forEach((item) => {
            const line = el("div", "mw-chosen-row");
            line.dataset.model = item.name;

            const head = el("div", "mw-chosen-head");
            const dragHandle = el("button", "mw-drag-handle");
            dragHandle.type = "button";
            dragHandle.title = "拖动排序";
            dragHandle.innerHTML = (window.WebDragSort && window.WebDragSort.gripHtml) || MW_GRIP_HTML;
            dragHandle.setAttribute("aria-label", "拖动排序 " + item.name);
            head.appendChild(dragHandle);

            const copy = el("div", "mw-chosen-copy");
            const nameLine = el("div", "mw-chosen-name-line");
            const name = el("span", "mw-model-id");
            name.setAttribute("data-fit", "");
            name.setAttribute("data-full", item.name);
            name.setAttribute("data-query", q);
            name.title = item.name;
            name.textContent = item.name;
            nameLine.appendChild(name);
            if (customAvail.has(item.name) || !availNames.has(item.name)) {
                nameLine.appendChild(el("span", "model-badge", "自定义"));
            }
            const meta = el("span", "mw-row-meta", item.meta || "");
            meta.title = item.meta || "";
            nameLine.appendChild(meta);
            copy.appendChild(nameLine);
            const badges = el("div", "mw-badges");
            mwRenderBadges(badges, item.badges || []);
            copy.appendChild(badges);
            head.appendChild(copy);
            rowRefs[item.name] = { meta, badges };

            const advBtn = el("button", "mw-adv-toggle", "高级");
            advBtn.type = "button";
            advBtn.setAttribute("aria-expanded", expanded.has(item.name) ? "true" : "false");
            advBtn.title = "展开/收起模型高级参数";
            advBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                if (expanded.has(item.name)) expanded.delete(item.name);
                else expanded.add(item.name);
                renderChosen();
            });
            head.appendChild(advBtn);

            const remove = el("button", "mw-icon-btn mw-remove", "×");
            remove.type = "button";
            remove.title = "移除模型";
            remove.setAttribute("aria-label", "移除 " + item.name);
            remove.addEventListener("click", (e) => {
                e.stopPropagation();
                flushAllAdv();
                sendRemove(item.name);
            });
            head.appendChild(remove);

            line.appendChild(head);
            if (expanded.has(item.name)) {
                line.appendChild(buildAdvBody(item));
            }
            chosenList.appendChild(line);
        });

        chosenEmpty.hidden = visible.length > 0;
        if (!visible.length) {
            chosenEmpty.textContent = chosen.length > 0
                ? "没有匹配的已绑定模型"
                : (row.empty || "尚未绑定模型，从左侧勾选或手动添加");
        }
        fitAll(chosenList);
        reportHeight();
    }

    function render() {
        renderDiscovery();
        renderAvailable();
        renderChosen();
        reportHeight();
    }

    box.__setWorkspace = function (items, avail, nextDiscovery) {
        flushAllAdv();
        chosen = (items || []).slice();
        available = (avail || []).slice();
        discovery = Object.assign({ status: "idle", text: "", error: "" }, nextDiscovery || {});
        // 清理已解绑模型的展开态，避免复用旧 name 时状态串扰
        const names = chosenNameSet();
        for (const name of Array.from(expanded)) {
            if (!names.has(name)) expanded.delete(name);
        }
        render();
    };
    box.__flushAdv = function () {
        flushAllAdv();
    };
    box.__setItems = function (items) {
        flushAllAdv();
        chosen = (items || []).slice();
        render();
    };
    box.__setModelMeta = function (name, meta, badges) {
        const item = chosen.find((it) => it.name === name);
        if (item) {
            item.meta = meta || "";
            item.badges = (badges || []).slice();
        }
        const ref = rowRefs[name];
        if (!ref) return;
        ref.meta.textContent = meta || "";
        ref.meta.title = meta || "";
        mwRenderBadges(ref.badges, badges || []);
    };

    render();
    if (window.__pendingModelWorkspace) {
        const pending = window.__pendingModelWorkspace;
        window.__pendingModelWorkspace = null;
        box.__setWorkspace(pending[0], pending[1], pending[2]);
    }
    return box;
}

window.addEventListener("resize", () => {
    document.querySelectorAll(".mw-effort-input").forEach((node) => {
        if (node && typeof node.__autoGrow === "function") node.__autoGrow();
    });
});
window.__setModelWorkspace = function (items, available, discovery) {
    const box = document.querySelector(".models");
    if (box && box.__setWorkspace) {
        box.__setWorkspace(items || [], available || [], discovery || {});
    } else {
        // 文档刚加载、初始渲染尚未完成：缓存最新一次推送，组件挂载后立即消费
        window.__pendingModelWorkspace = [items || [], available || [], discovery || {}];
    }
};
window.__setModelMeta = function (name, meta, badges) {
    const box = document.querySelector(".models");
    if (box && box.__setModelMeta) {
        box.__setModelMeta(name, meta, badges || []);
    }
};
// 保存前把所有防抖中的高级参数立即落盘，再回执 Python 继续保存供应商
window.__flushModelAdv = function (token) {
    const box = document.querySelector(".models");
    if (box && box.__flushAdv) box.__flushAdv();
    if (bridge) bridge.invoke("pe:model:adv_flushed:" + String(token || ""));
};

// 登录按钮：忙时改「中止」但保持可点（用户可随时退出，不等超时）
window.__setLoginState = function (busy) {
    const btn = document.querySelector('[data-action="pe:login"], [data-action="pe:abort"]');
    if (!btn) return;
    btn.textContent = busy ? "中止" : "登录";
    btn.dataset.action = busy ? "pe:abort" : "pe:login";
    btn.disabled = false;
};

registerPage("input", function (row) {
    return makeInput(row);
});
registerPage("models", function (row) {
    const wrap = el("div", "row stacked plain");
    wrap.appendChild(makeModels(row));
    return wrap;
});
"""
