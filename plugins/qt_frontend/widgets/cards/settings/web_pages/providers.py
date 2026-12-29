# -*- coding: utf-8 -*-
"""供应商页（统一一页式）：模型缓存栏 + 列表/供应商墙/编辑表单在同一 Web 文档内切换。"""

NAME = "providers"

STYLE = """/* 供应商统一页：列表 / 供应商墙 / 表单共用同一搜索框与网格 */
.providers-app { display: flex; flex-direction: column; gap: 12px; }
.providers-app .pr-guide { margin: 0; }
.pr-empty { overflow-wrap: anywhere; }
.provider-model-link { color: var(--accent); }
.provider-row[data-default="true"] .provider-use { display: none; }
@media (max-width: 620px) {
    .provider-row.filtered { flex-wrap: wrap; }
    .provider-row.filtered .provider-text { flex-basis: 110px; }
    .provider-row.filtered .provider-actions { margin-left: auto; }
}

/* 顶部模型缓存栏：对齐 codefox 首行刷新模型缓存 */
.pr-catalog {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 38px;
    padding: 6px 10px 6px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md, 10px);
    background: var(--sunken);
}
.pr-catalog-left { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: .82em; color: var(--text-secondary); }
.pr-catalog-label { font-weight: 600; color: var(--text); white-space: nowrap; }
.pr-catalog-meta { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.pr-catalog-sep { color: var(--text-muted); }
.pr-catalog-dot { flex: 0 0 auto; width: 7px; height: 7px; border-radius: 50%; background: var(--text-muted); }
.pr-catalog-dot[data-status="ok"] { background: #54824a; box-shadow: 0 0 0 3px rgba(84, 130, 74, .13); }
.pr-catalog-dot[data-status="off"] { background: var(--text-muted); box-shadow: none; }
.pr-catalog-dot[data-status="loading"] { background: var(--accent); animation: prPulse 1.1s ease-in-out infinite; }
@keyframes prPulse { 50% { opacity: .35; } }
.pr-catalog-refresh { flex: 0 0 auto; display: inline-flex; align-items: center; gap: 5px; }

.pr-catalog-refresh[disabled] { opacity: .55; }
.pr-methods { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; min-height: 38px; }
.pr-methods[hidden], .pr-catalog[hidden] { display: none; }
.pr-methods button {
    background: transparent; padding: 6px 12px; border: 0; border-radius: var(--r-sm);
    font: inherit; font-size: .9em; color: var(--text-secondary); cursor: pointer;
}
.pr-methods button:hover { background: var(--hover); color: var(--text); }
.pr-methods button[aria-pressed=true] {
    color: var(--accent); background: color-mix(in srgb, var(--accent) 10%, transparent); font-weight: 600;
}
.pr-methods button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }

/* 工具栏：搜索框在列表/供应商墙间保持同一位置 */
.pr-toolbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.pr-toolbar > .action { margin-left: auto; display: inline-flex; align-items: center; justify-content: center; gap: 5px; }
.pr-toolbar > .action[hidden], .pr-toolbar[hidden] { display: none; }
.pr-toolbar > .pr-custom:not([hidden]) + .action { margin-left: 0; }
@media (max-width: 570px) {
    .pr-toolbar .pr-search { flex: 1 1 100%; min-width: 0; max-width: none; }
    .pr-toolbar .pr-summary { margin-right: auto; }
}
.pr-empty .action { display: block; margin: 12px auto 0; color: var(--accent); }
.pr-search { position: relative; flex: 1 1 190px; min-width: 190px; max-width: 360px; }
.pr-search .input { width: 100%; flex: none; height: 34px; padding-left: 32px; padding-right: 30px; border-radius: var(--r-sm); }
.pr-summary { flex: 0 0 auto; font-size: .8em; color: var(--text-muted); white-space: nowrap; }
.pr-primary {
    border-color: var(--accent) !important;
    background: var(--accent) !important;
    color: var(--switch-knob, #fff) !important;
    font-weight: 600;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 5px;
    white-space: nowrap;
}
.pr-toolbar .pr-primary::before, .pr-catalog-refresh::before, .pr-back-btn::before, .pr-return::before {
    content: ""; flex: none; width: 15px; height: 15px;
    background: var(--primary-add-icon) center/contain no-repeat;
}
.pr-primary:hover { filter: brightness(.95); transform: none; }
.pr-spacer { flex: 1; }

.pr-views { display: flex; flex-direction: column; gap: 12px; }
.pr-view[hidden] { display: none; }

/* 供应商列表 */
.provider-group { display: flex; flex-direction: column; gap: 8px; }
.provider-group + .provider-group { margin-top: 4px; }
.provider-group-head { padding: 2px 2px 0; }
.provider-group-anchor {
    flex: 0 0 auto;
    width: 3px;
    height: 12px;
    border-radius: 2px;
}
.pr-list-rows { display: flex; flex-direction: column; gap: 7px; }
.provider-row {
    display: flex;
    align-items: center;
    gap: 9px;
    min-height: 54px;
    padding: 8px 12px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
    cursor: pointer;
    transition: border-color .15s, background .15s;
}
.provider-row:hover { background: var(--hover); border-color: var(--border-strong); }
.provider-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.provider-row[data-default="true"] {
    border-left: 3px solid var(--accent);
    padding-left: 10px;
    background: var(--selected);
}
.provider-drag-handle {
    flex: 0 0 auto;
    width: 18px;
    height: 26px;
    margin-left: -3px;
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
.provider-drag-handle:hover { background: var(--hover); color: var(--text); }
.provider-drag-handle:active { cursor: grabbing; }
.provider-drag-handle:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.pr-avatar,
.pr-avatar-img {
    flex: 0 0 auto;
    width: 30px;
    height: 30px;
    border-radius: var(--r-sm);
}
.pr-avatar {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: #fff;
    font-size: .74em;
    font-weight: 700;
}
.pr-avatar.is-custom {
    background: transparent !important;
    border: 1px dashed var(--border-strong);
    color: var(--text-secondary);
}
.pr-avatar-img { object-fit: contain; background: var(--hover); padding: 3px; }
.provider-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.provider-title-line { display: flex; align-items: center; gap: 7px; min-width: 0; }
.provider-name {
    overflow: hidden;
    white-space: nowrap;
    font-size: .93em;
    font-weight: 600;
    color: var(--text);
}
.provider-desc {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .78em;
    color: var(--text-muted);
}
.provider-dot { flex: 0 0 auto; width: 8px; height: 8px; border-radius: 50%; }
.provider-actions { flex: 0 0 auto; display: flex; gap: 5px; }
.provider-actions .action.small { min-height: 26px; padding: 0 9px; font-size: .76em; }
.provider-actions .action.danger { color: var(--danger); border-color: transparent; background: transparent; }
.provider-actions .action.danger:hover { border-color: var(--danger); }
.pr-empty {
    padding: 26px 14px;
    border: 1px dashed var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
    color: var(--text-muted);
    font-size: .84em;
    text-align: center;
}

/* 供应商卡片墙：搜索框不变，内容换为可过滤的模板网格 */
.pr-wall-group { display: flex; flex-direction: column; gap: 8px; }
.pr-wall-group + .pr-wall-group { margin-top: 4px; }
.pr-wall-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.pr-wall-tile {
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 9px;
    min-height: 54px;
    padding: 9px 11px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
    color: var(--text);
    text-align: left;
    font: inherit;
    cursor: pointer;
    transition: border-color .16s ease-out, background-color .16s ease-out, transform .12s ease-out;
}
@media (max-width: 600px) { .pr-wall-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 420px) { .pr-wall-grid { grid-template-columns: minmax(0, 1fr); } }
.pr-wall-tile:hover, .pr-wall-tile:focus-visible { border-color: var(--accent); background: var(--hover); }
@media (prefers-reduced-motion: no-preference) {
    .pr-wall-tile:active { transform: scale(.985); }
}
.pr-wall-tile:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.pr-wall-tile.is-custom { border-style: dashed; background: transparent; }
.pr-wall-tile .pr-avatar,
.pr-wall-tile .pr-avatar-img { width: 28px; height: 28px; border-radius: var(--r-sm); }
.pr-wall-copy { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.pr-wall-name { font-size: .94em; font-weight: 600; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pr-wall-cap { font-size: .81em; color: var(--text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* 表单视图：头 + 分区，全部随外层页面滚动 */
.pr-form { display: flex; flex-direction: column; gap: 12px; }
.pr-form-head { display: flex; align-items: center; gap: 9px; }
/* 跳到模型后仍能直接保存或返回。表单与长清单各留一行，避免两个工具栏重叠。 */
@media (min-height: 400px) {
    .pr-form { --form-head-h: max(42px, 2.8em); }
    .pr-form-head {
        position: sticky; top: 0; z-index: 4; min-height: var(--form-head-h);
        background: var(--surface); border-bottom: 1px solid var(--border);
    }
    .pr-form .models-toolbar.pinned { top: var(--form-head-h); }
    .pr-form .models, .pr-form .pe-field, .pr-form .model-row { scroll-margin-top: var(--form-head-h); }
}
.pr-form-title {
    flex: 1; min-width: 0; margin: 0;
    font-size: 1.18em; font-weight: 650; color: var(--text);
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.pr-form-actions { flex: 0 0 auto; display: flex; align-items: center; gap: 8px; }
.pr-back-btn {
    display: inline-flex; align-items: center; gap: 4px;
    height: 30px; padding: 0 10px 0 7px;
    border: 1px solid var(--border); border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-secondary);
    font: inherit; font-size: .86em; cursor: pointer;
    white-space: nowrap;
}
.pr-catalog-refresh::before { background-image: var(--df-icon-refresh); }
.pr-return { display: inline-flex; align-items: center; gap: 5px; }
.pr-back-btn::before, .pr-return::before { background-image: var(--df-icon-right); transform: rotate(180deg); }
.pr-back-btn:hover { background: var(--hover); color: var(--text); border-color: var(--border-strong); }
.pr-back-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.pr-form-section { display: flex; flex-direction: column; gap: 8px; }
.pr-form-section[hidden] { display: none; }
.pr-section-head {
    display: flex; align-items: center; gap: 7px;
    margin: 0 2px; font-size: .88em; font-weight: 650; color: var(--text);
}
.pr-section-head::before {
    content: ""; width: 3px; height: 12px; border-radius: 2px;
    background: var(--accent); opacity: .85;
}
.pr-form-card {
    display: flex; flex-direction: column;
    padding: 2px 14px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
}
.pr-form-card .pe-field:last-child { border-bottom: 0; }
details.pr-form-section > summary {
    list-style: none; cursor: pointer; display: flex; align-items: center; gap: 7px;
    margin: 0 2px; font-size: .88em; font-weight: 650; color: var(--text);
}
details.pr-form-section > summary::-webkit-details-marker { display: none; }
details.pr-form-section > summary::before {
    content: ""; width: 3px; height: 12px; border-radius: 2px;
    background: var(--accent); opacity: .85;
}
details.pr-form-section > summary::after {
    content: ""; margin-left: auto; width: 15px; height: 15px; opacity: .7;
    background: var(--df-icon-down) center/contain no-repeat;
}
details.pr-form-section[open] > summary::after { transform: rotate(180deg); }
details.pr-form-section > .pr-form-card,
details.pr-form-section > .models { margin-top: 8px; }
"""

SCRIPT = r"""
// 供应商统一页：模型缓存栏 + 搜索工具栏 + 列表/供应商墙/表单三视图（同一文档内切换）
const PR_GRIP_HTML = '<span class="wds-grip" aria-hidden="true"></span>';


const PROVIDER_RENDERERS = {};
function prAvatar(item) {
    if (item && item.icon) {
        const img = el('img', 'pr-avatar-img');
        img.src = item.icon;
        img.alt = '';
        return img;
    }
    const av = el('span', 'pr-avatar', (item && item.letter) || '?');
    if (item && item.custom) {
        av.classList.add('is-custom');
    } else {
        av.style.background = (item && item.color) || '#5b7d8f';
    }
    return av;
}

function makeProviders(row) {
    const app = el('div', 'providers-app');
    app.dataset.key = row.key || '';

    let groups = (row.groups || []).slice();
    let wallGroups = (row.wall_groups || []).slice();
    let catalog = Object.assign({ label: '模型缓存', meta: '', dot: 'off', busy: false }, row.catalog || {});
    let emptyText = row.empty || '暂无供应商';
    let totalText = row.total_text || '';
    let view = 'list';
    let keyword = '';
    let timer = null;

    const matches = (text, q) => (text || '').toLowerCase().includes(q);

    const guide = el('div', 'section-desc pr-guide');
    app.appendChild(guide);

    // ── 第一行：模型缓存 + 手动刷新 ────────────────────────────────
    const catalogBar = el('div', 'pr-catalog');
    const catalogLeft = el('div', 'pr-catalog-left');
    const catalogDot = el('span', 'pr-catalog-dot');
    const catalogLabel = el('span', 'pr-catalog-label', catalog.label || '模型缓存');
    const catalogSep = el('span', 'pr-catalog-sep', '·');
    const catalogMeta = el('span', 'pr-catalog-meta', '');
    catalogLeft.appendChild(catalogDot);
    catalogLeft.appendChild(catalogLabel);
    catalogLeft.appendChild(catalogSep);
    catalogLeft.appendChild(catalogMeta);
    const catalogBtn = el('button', 'action small pr-catalog-refresh', '刷新模型缓存');
    catalogBtn.type = 'button';
    catalogBtn.dataset.setting = 'catalog_refresh';
    catalogBtn.innerHTML = '<span>刷新模型缓存</span>';
    catalogBtn.addEventListener('click', () => {
        if (catalogBtn.disabled) return;
        if (bridge) bridge.invoke('provider:refresh_catalog');
    });
    catalogBar.appendChild(catalogLeft);
    catalogBar.appendChild(catalogBtn);
    app.appendChild(catalogBar);

    // 与模板分组共用 key。只展示当前注册表中实际存在的类别。
    const methods = el('div', 'pr-methods');
    methods.setAttribute('role', 'group');
    methods.setAttribute('aria-label', '筛选供应商模板');
    app.appendChild(methods);
    const methodNames = new Map([
        ['OAuth', '账号登录'], ['API', 'API Key'], ['Coding Plan', '编程套餐'], ['本地', '本地模型']
    ]);
    let method = '';
    function syncMethods() {
        const choices = [['', '全部']];
        for (const [key, label] of methodNames) {
            if (wallGroups.some(group => group.key === key && group.items?.length)) choices.push([key, label]);
        }
        if (!choices.some(([key]) => key === method)) method = '';
        methods.replaceChildren();
        for (const [key, label] of choices) {
            const button = el('button', '', label);
            button.type = 'button';
            button.dataset.method = key;
            button.setAttribute('aria-pressed', String(method === key));
            button.onclick = () => {
                if (method === key) return;
                method = key;
                for (const other of methods.children) {
                    other.setAttribute('aria-pressed', String(other === button));
                }
                clearTimeout(timer);
                keyword = input.value;
                renderWall();
            };
            methods.appendChild(button);
        }
        methods.hidden = view !== 'wall' || choices.length < 2;
    }

    function renderCatalog() {
        catalogDot.dataset.status = catalog.busy ? 'loading' : (catalog.dot || 'off');
        catalogLabel.textContent = catalog.label || '模型缓存';
        catalogMeta.textContent = catalog.busy ? (catalog.meta || '正在刷新模型缓存…') : (catalog.meta || '尚未同步模型目录');
        catalogSep.hidden = !catalogMeta.textContent;
        catalogBtn.disabled = !!catalog.busy;
        const label = catalogBtn.querySelector('span');
        if (label) label.textContent = catalog.busy ? '刷新中…' : '刷新模型缓存';
    }

    // ── 搜索工具栏：位置在列表/供应商墙间不变 ──────────────────────
    const toolbar = el('div', 'plugins-toolbar pr-toolbar');
    const search = el('div', 'plugins-search pr-search');
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索供应商 / 模型';
    input.setAttribute('aria-label', row.search_placeholder || '搜索供应商');
    search.appendChild(input);
    search.dataset.setting = 'provider_search';
    const clear = el('button', 'plugins-clear');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary pr-summary', '');
    toolbar.appendChild(summary);
    const customBtn = el('button', 'action small pr-custom', '自定义供应商');
    customBtn.type = 'button';
    customBtn.dataset.setting = 'add_custom';
    customBtn.title = '填写自己的 API 地址和模型名称';
    customBtn.hidden = true;
    customBtn.addEventListener('click', () => {
        if (bridge) bridge.invoke('provider:add_custom');
    });
    toolbar.appendChild(customBtn);
    const actionBtn = el('button', 'action small pr-primary', row.add_label || '添加供应商');
    actionBtn.type = 'button';
    actionBtn.dataset.setting = 'add_provider';
    toolbar.appendChild(actionBtn);
    app.appendChild(toolbar);

    // ── 三视图容器：列表 / 供应商墙 / 表单 ────────────────────────
    const views = el('div', 'pr-views');
    const listRoot = el('div', 'pr-view pr-view-list');
    const wallRoot = el('div', 'pr-view pr-view-wall');
    wallRoot.hidden = true;
    const formRoot = el('div', 'pr-view pr-view-form');
    formRoot.hidden = true;
    views.appendChild(listRoot);
    views.appendChild(wallRoot);
    views.appendChild(formRoot);
    app.appendChild(views);

    // 同一文档内分别记住列表和模板搜索，返回时不必重新输入。
    const searches = { list: '', wall: '' };
    function restoreSearch(placeholder, aria) {
        keyword = searches[view];
        input.value = keyword;
        // Servo 的输入提示已经由独立文字层接管，切页时不能再叠加原生占位符。
        const hint = search.querySelector('.field-hint');
        if (hint) {
            hint.textContent = placeholder;
            input.__syncHint();
        } else input.placeholder = placeholder;
        input.setAttribute('aria-label', aria || placeholder);
        clear.hidden = !keyword;
    }

    function moveProviderLocal(groupKey, name, target, before) {
        const grp = groups.find((g) => g.key === groupKey);
        if (!grp) return;
        const items = grp.items || [];
        const from = items.findIndex((it) => it.id === name);
        if (from < 0) return;
        const moved = items.splice(from, 1)[0];
        const targetIdx = items.findIndex((it) => it.id === target);
        if (targetIdx < 0) {
            items.splice(from, 0, moved);
            return;
        }
        items.splice(before ? targetIdx : targetIdx + 1, 0, moved);
        renderList();
    }

    function attachGroupSorter(rowsBox, group) {
        if (!window.WebDragSort || !window.WebDragSort.attach) return;
        window.WebDragSort.attach(rowsBox, {
            itemSelector: '.provider-row',
            handleSelector: '.provider-drag-handle',
            onReorder: function (info) {
                const row = info.row;
                const name = (row && row.dataset && row.dataset.provider) || '';
                if (!name) return;
                const order = info.order || [];
                const idx = order.indexOf(row);
                const nextRow = idx >= 0 ? order[idx + 1] : null;
                const prevRow = idx >= 0 ? order[idx - 1] : null;
                let target = '';
                let before = true;
                if (nextRow && nextRow.dataset && nextRow.dataset.provider) {
                    target = nextRow.dataset.provider;
                    before = true;
                } else if (prevRow && prevRow.dataset && prevRow.dataset.provider) {
                    target = prevRow.dataset.provider;
                    before = false;
                }
                if (!target) return;
                if (bridge) {
                    bridge.invoke('provider:move:' + JSON.stringify({
                        name: name,
                        target: target,
                        before: before,
                        group: group.key || '',
                    }));
                    return;
                }
                moveProviderLocal(group.key || '', name, target, before);
            },
        });
    }

    function matchProvider(item, words) {
        const terms = words.filter(word => !matches(item.search || item.name, word));
        if (!terms.length) return item;
        // 所有剩余关键词必须落在同一个模型上，避免把两个模型拼成一次匹配。
        const hits = (item.search_models || []).filter(([name]) => terms.every(word => matches(name, word)));
        if (!hits.length) return null;
        const [name, enabled] = hits[0];
        const more = hits.length > 1 ? ' 等 ' + hits.length + ' 个模型' : '';
        return {...item, desc: name + (enabled ? '' : '（未启用）') + more,
            modelQuery: hits.length === 1 ? name : terms.join(' ')};
    }

    function renderList() {
        const q = keyword.trim().toLowerCase();
        const words = q.split(/\s+/);
        listRoot.textContent = '';
        let matched = 0;
        const total = groups.reduce((n, g) => n + ((g.items || []).length), 0);
        guide.textContent = total ? '点击供应商可设为默认。要切换当前对话的模型，请点击输入框下方的模型名称。'
            : '先添加供应商，再回到对话选择模型。';
        for (const group of groups) {
            const rows = group.items || [];
            const items = q ? rows.map(item => matchProvider(item, words)).filter(Boolean) : rows;
            if (q && !items.length) continue;
            matched += items.length;
            const section = el('section', 'plugin-group provider-group');
            section.dataset.key = group.key || '';
            const head = el('div', 'plugin-head provider-group-head');
            const headMain = el('div', 'plugin-head-main');
            const anchor = el('span', 'provider-group-anchor');
            anchor.style.background = group.color || 'var(--text-muted)';
            headMain.appendChild(anchor);
            headMain.appendChild(el('span', 'plugin-name', (group.label || '') + '（' + items.length + '）'));
            head.appendChild(headMain);
            section.appendChild(head);
            const rowsBox = el('div', 'pr-list-rows');
            for (const item of items) {
                const line = el('div', q ? 'provider-row filtered' : 'provider-row');
                line.dataset.key = item.key || '';
                line.dataset.provider = item.id || '';
                line.dataset.default = item.default ? 'true' : 'false';
                line.tabIndex = 0;
                const dragHandle = el('button', 'provider-drag-handle');
                dragHandle.type = 'button';
                dragHandle.title = '拖动排序';
                dragHandle.setAttribute('aria-label', '拖动排序 ' + (item.name || ''));
                dragHandle.innerHTML = (window.WebDragSort && window.WebDragSort.gripHtml) || PR_GRIP_HTML;
                dragHandle.addEventListener('click', (e) => e.stopPropagation());
                line.appendChild(dragHandle);
                line.appendChild(prAvatar(item));
                const text = el('div', 'provider-text');
                const titleLine = el('div', 'provider-title-line');
                const name = el('span', 'provider-name');
                name.setAttribute('data-fit', '');
                name.setAttribute('data-full', item.name || '');
                name.setAttribute('data-query', q);
                name.title = item.name || '';
                name.textContent = item.name || '';
                titleLine.appendChild(name);
                if (item.default) titleLine.appendChild(el('span', 'list-badge list-badge-ok', '默认'));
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
                const edit = el('button', 'action small', item.modelQuery ? '管理模型' : '编辑');
                if (item.modelQuery) edit.classList.add('provider-model-link');
                edit.setAttribute('aria-label', edit.textContent + ' · ' + item.name);
                edit.type = 'button';
                edit.addEventListener('click', (e) => {
                    e.stopPropagation();
                    if (!bridge) return;
                    if (item.modelQuery) bridge.invoke('provider:models:' + JSON.stringify([item.id, item.modelQuery]));
                    else bridge.invoke('provider:edit:' + (item.id || ''));
                });
                actions.appendChild(edit);
                if (q) {
                    const use = el('button', 'action small provider-use', '设为默认');
                    use.type = 'button';
                    use.setAttribute('aria-label', '将 ' + item.name + ' 设为默认供应商');
                    use.addEventListener('click', (e) => {
                        e.stopPropagation();
                        if (bridge && input.value === keyword) bridge.invoke('provider:select:' + item.id);
                    });
                    actions.appendChild(use);
                }
                const del = el('button', 'action small danger', '删除');
                del.type = 'button';
                del.addEventListener('click', (e) => {
                    e.stopPropagation();
                    if (bridge) bridge.invoke('provider:delete:' + (item.id || ''));
                });
                actions.appendChild(del);
                line.appendChild(actions);
                // 搜索用于查找配置，不能在打开匹配模型时意外改写默认供应商。
                const select = () => {
                    if (input.value !== keyword) return;
                    if (q) edit.click();
                    else if (bridge) bridge.invoke('provider:select:' + (item.id || ''));
                };
                line.addEventListener('click', select);
                line.addEventListener('keydown', (e) => {
                    if (e.target !== line || (e.key !== 'Enter' && e.key !== ' ')) return;
                    e.preventDefault();
                    select();
                });
                rowsBox.appendChild(line);
            }
            section.appendChild(rowsBox);
            listRoot.appendChild(section);
            attachGroupSorter(rowsBox, group);
        }
        if (q) {
            guide.textContent = !matched ? '这里只搜索已保存的供应商和模型。新供应商可以从模板中添加。'
                : matched === 1 ? '按回车或点击结果即可编辑。' : '点击结果可编辑配置。按回车可选中第一项。';
            summary.textContent = '共 ' + total + ' 个供应商 · 匹配 ' + matched;
        } else {
            summary.textContent = totalText || ('共 ' + total + ' 个供应商');
        }
        if (!listRoot.children.length) {
            const empty = el('div', 'pr-empty', q
                ? '没有找到匹配「' + keyword.trim() + '」的供应商'
                : emptyText);
            if (q) {
                const find = el('button', 'action small', '在供应商模板中搜索');
                find.type = 'button';
                find.onclick = () => {
                    searches.wall = input.value.trim();
                    method = '';
                    actionBtn.click();
                };
                empty.appendChild(find);
            } else if (total === 0) {
                const add = el('button', 'action small', row.add_label || '添加供应商');
                add.type = 'button';
                add.addEventListener('click', () => actionBtn.click());
                empty.appendChild(add);
            }
            listRoot.appendChild(empty);
        }
        fitAll(listRoot);
        reportHeight();
    }

    function renderWall() {
        const q = keyword.trim().toLowerCase();
        wallRoot.textContent = '';
        // 已加载的模板至少有自定义入口。扫描仍在后台运行时保留搜索与返回操作。
        if (!wallGroups.length) {
            summary.textContent = '';
            const pending = el('div', 'pr-empty', '正在加载供应商模板…');
            pending.setAttribute('role', 'status');
            wallRoot.appendChild(pending);
            reportHeight();
            return;
        }
        let matched = 0;
        const source = method ? wallGroups.filter(group => group.key === method) : wallGroups;
        const total = source.reduce((n, g) => n + (g.items || []).length, 0);
        const words = q.replace(/api\s*key/g, 'api key').split(/\s+/);
        for (const group of source) {
            const items = (group.items || []).filter(it => {
                const terms = [it.name, it.caption, group.label, methodNames.get(group.key),
                    it.custom ? '自定义 API 地址 Base URL OpenAI 兼容 本地模型' : ''].join(' ');
                return words.every(word => matches(terms, word));
            });
            if (!items.length) continue;
            matched += items.length;
            const section = el('section', 'pr-wall-group');
            section.dataset.key = group.key || '';
            const head = el('div', 'plugin-head provider-group-head');
            const headMain = el('div', 'plugin-head-main');
            const anchor = el('span', 'provider-group-anchor');
            anchor.style.background = group.color || 'var(--text-muted)';
            headMain.appendChild(anchor);
            headMain.appendChild(el('span', 'plugin-name', (group.label || '') + '（' + items.length + '）'));
            head.appendChild(headMain);
            section.appendChild(head);
            const grid = el('div', 'pr-wall-grid');
            for (const item of items) {
                const tile = el('button', 'pr-wall-tile' + (item.custom ? ' is-custom' : ''));
                tile.type = 'button';
                tile.dataset.name = item.name || '';
                tile.title = [item.name, item.caption].filter(Boolean).join(' · ');
                tile.appendChild(prAvatar(item));
                const copy = el('span', 'pr-wall-copy');
                for (const [cls, value] of [['pr-wall-name', item.name], ['pr-wall-cap', item.caption]]) {
                    if (!value) continue;
                    const line = el('span', cls, value);
                    line.setAttribute('data-fit', '');
                    if (q) line.setAttribute('data-query', keyword.trim());
                    copy.appendChild(line);
                }
                tile.appendChild(copy);
                tile.addEventListener('click', () => {
                    if (!bridge) return;
                    if (item.custom) customBtn.click();
                    else bridge.invoke('provider:wall_pick:' + (item.raw_name || item.name || ''));
                });
                grid.appendChild(tile);
            }
            section.appendChild(grid);
            wallRoot.appendChild(section);
        }
        summary.textContent = q
            ? '匹配 ' + matched + ' / ' + total + ' 个供应商模板'
            : (total + ' 个供应商模板');
        if (!wallRoot.children.length) {
            const empty = el('div', 'pr-empty', '没有匹配的供应商模板');
            const reset = el('button', 'action small', method ? '在全部模板中搜索' : '清空搜索');
            reset.type = 'button';
            reset.onclick = () => {
                if (method) methods.firstElementChild.click();
                else clear.click();
                input.focus();
            };
            empty.appendChild(reset);
            wallRoot.appendChild(empty);
        }
        fitAll(wallRoot);
        reportHeight();
    }

    function renderFormSection(section, onAvailability) {
        const rows = section.rows || [];
        const inputRows = rows.filter((r) => r.type !== 'models');
        const modelRows = rows.filter((r) => r.type === 'models');
        let sec;
        let host;
        if (section.collapsed) {
            sec = el('details', 'pr-form-section');
            const summaryEl = el('summary', null, section.title || '');
            sec.appendChild(summaryEl);
            host = el('div', 'pr-form-card');
            sec.appendChild(host);
        } else {
            sec = el('section', 'pr-form-section');
            if (section.title) sec.appendChild(el('div', 'pr-section-head', section.title));
            host = el('div', 'pr-form-card');
            sec.appendChild(host);
        }
        for (const r of inputRows) {
            if (r.type === 'input') {
                host.appendChild(makeInput(r));
            } else if (typeof makeRow === 'function') {
                host.appendChild(makeRow(r));
            }
        }
        if (!inputRows.length) host.hidden = true;
        for (const mrow of modelRows) {
            sec.appendChild(makeModels(mrow, onAvailability));
        }
        return sec;
    }

    function renderForm(payload) {
        const data = payload || {};
        formRoot.textContent = '';
        formRoot.appendChild(el('div', 'pr-form'));
        const form = formRoot.firstChild;
        state.values = Object.assign({}, data.values || {});
        const head = el('div', 'pr-form-head');
        const title = el('h2', 'pr-form-title', data.title || '');
        const actions = el('div', 'pr-form-actions');
        const back = el('button', 'pr-back-btn');
        back.type = 'button';
        back.textContent = data.back_label || (data.back_to === 'wall' ? '返回模板列表' : '返回供应商');
        back.addEventListener('click', () => { if (bridge) bridge.invoke('provider:inline_back'); });
        const save = el('button', 'action small pr-primary pr-form-save', '保存');
        save.type = 'button';
        save.title = '保存当前配置 (Ctrl / ⌘ + S)';
        save.setAttribute('aria-keyshortcuts', 'Control+S Meta+S');
        form.addEventListener('keydown', e => {
            if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.isComposing || e.keyCode === 229) return;
            if (e.key?.toLowerCase() !== 's') return;
            e.preventDefault();
            if (!e.repeat) save.click();
        });
        let addBeforeSave = null;
        save.addEventListener('click', () => {
            if (!bridge) return;
            if (addBeforeSave) addBeforeSave();
            bridge.invoke('provider:inline_save');
        });
        actions.appendChild(back);
        actions.appendChild(save);
        head.appendChild(title);
        head.appendChild(actions);
        form.appendChild(head);
        const notice = el('div', 'section-desc pr-guide');
        notice.setAttribute('role', 'status');
        notice.hidden = true;
        form.appendChild(notice);
        const onAvailability = (enabled, total, pendingAdd) => {
            addBeforeSave = pendingAdd;
            notice.hidden = enabled > 0 || !!pendingAdd;
            save.textContent = pendingAdd ? '添加并保存' : enabled ? '保存' : '仅保存配置';
            notice.textContent = enabled ? '' : total
                ? '所有模型都已停用。打开需要的模型开关后即可使用。'
                : '还没有模型。填写连接信息后，点击「获取模型列表」或手动添加模型。';
        };
        for (const section of data.sections || []) {
            form.appendChild(renderFormSection(section, onAvailability));
        }
        if (typeof enhanceHints === 'function') enhanceHints(formRoot);
        fitAll(formRoot);
        reportHeight();
    }

    function applyView(next, opts) {
        const target = next === 'wall' || next === 'form' ? next : 'list';
        if (view !== 'form') searches[view] = input.value;
        if (timer) { clearTimeout(timer); timer = null; }
        view = target;
        guide.hidden = target === 'form';
        catalogBar.hidden = target === 'wall';
        syncMethods();
        listRoot.hidden = target !== 'list';
        wallRoot.hidden = target !== 'wall';
        formRoot.hidden = target !== 'form';
        toolbar.hidden = target === 'form';
        customBtn.hidden = target !== 'wall';
        if (target === 'wall') {
            guide.textContent = '选择接入方式和供应商。使用自己的 API 地址时，选「自定义供应商」。';
            actionBtn.textContent = '返回列表';
            actionBtn.classList.add('pr-return');
            actionBtn.classList.remove('pr-primary');
            restoreSearch('搜索供应商模板', '搜索供应商模板');
            renderWall();
        } else if (target === 'list') {
            actionBtn.textContent = row.add_label || '添加供应商';
            actionBtn.classList.remove('pr-return');
            actionBtn.classList.add('pr-primary');
            restoreSearch(row.search_placeholder || '搜索供应商 / 模型', '搜索供应商');
            renderList();
        } else {
            reportHeight();
        }
        if (opts && opts.focusSearch && target !== 'form') {
            try { input.focus(); } catch (e) { /* 忽略聚焦失败 */ }
        }
    }

    actionBtn.addEventListener('click', () => {
        if (!bridge) return;
        if (view === 'wall') bridge.invoke('provider:back_list');
        else if (view === 'list') bridge.invoke(row.add_action || 'provider:add');
    });
    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => {
            keyword = input.value;
            if (view === 'wall') renderWall();
            else if (view === 'list') renderList();
        }, 120);
    });
    input.addEventListener('keydown', (e) => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter' && input.value.trim() && !e.ctrlKey && !e.metaKey && !e.altKey) {
            e.preventDefault();
            if (e.repeat) return;
            // 快速输入后按本次文字匹配，避免打开上一次的结果。
            clearTimeout(timer);
            keyword = input.value;
            if (view === 'wall') renderWall();
            else renderList();
            const hits = view === 'wall' ? wallRoot.querySelectorAll('.pr-wall-tile')
                : listRoot.querySelectorAll('.provider-row');
            if (hits.length === 1) hits[0].click();
            else if (hits.length > 1) hits[0].focus();
            return;
        }
        if (e.key !== 'Escape' || !input.value) return;
        e.preventDefault();
        e.stopPropagation();
        clear.click();
    });
    clear.addEventListener('click', () => {
        clearTimeout(timer);
        input.value = '';
        if (input.__syncHint) input.__syncHint();
        clear.hidden = true;
        keyword = '';
        if (view === 'wall') renderWall();
        else if (view === 'list') renderList();
        input.focus();
    });

    app.__setView = applyView;
    app.__syncDefault = id => {
        for (const group of groups) {
            for (const item of group.items || []) item.default = item.id === id;
        }
    };
    app.__setForm = renderForm;
    app.__setCatalog = function (next) {
        catalog = Object.assign({}, catalog, next || {});
        renderCatalog();
        reportHeight();
    };
    app.__refreshSummary = function () {
        if (view === 'wall') renderWall();
        else if (view === 'list') renderList();
    };

    PROVIDER_RENDERERS[row.key] = function (next) {
        next = next || {};
        groups = (next.groups || []).slice();
        if (next.wall_groups) {
            wallGroups = next.wall_groups.slice();
            syncMethods();
        }
        if (next.empty) emptyText = next.empty;
        if (next.total_text != null) totalText = next.total_text;
        if (next.search_placeholder) row.search_placeholder = next.search_placeholder;
        if (next.catalog) {
            catalog = Object.assign({}, catalog, next.catalog);
            renderCatalog();
        }
        // 表单编辑中：只更新数据底稿与缓存栏，绝不重建当前表单 DOM
        if (view === 'wall') renderWall();
        else if (view === 'list') renderList();
    };

    renderCatalog();
    applyView('list');
    if (window.__pendingProviderView) {
        const pendingView = window.__pendingProviderView;
        window.__pendingProviderView = null;
        applyView(pendingView);
    }
    if (window.__pendingProviderForm) {
        const pendingForm = window.__pendingProviderForm;
        window.__pendingProviderForm = null;
        renderForm(pendingForm);
        applyView('form');
    }
    return app;
}

// 供应商列表整体替换：删除/同步/刷新后只重渲染数据，不重建文档
window.__setProviderList = function (key, row) {
    const update = PROVIDER_RENDERERS[key];
    if (update) update(row || {});
};

window.__setProviderDefault = function (configId) {
    document.querySelector('.providers-app')?.__syncDefault(configId);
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

window.__setProviderCatalog = function (catalog) {
    const app = document.querySelector('.providers-app');
    if (app && app.__setCatalog) app.__setCatalog(catalog || {});
};

window.__setProviderView = function (next) {
    const app = document.querySelector('.providers-app');
    if (app && app.__setView) app.__setView(next || 'list');
    else window.__pendingProviderView = next || 'list';
};

window.__setProviderForm = function (payload) {
    const app = document.querySelector('.providers-app');
    if (app && app.__setForm) {
        app.__setForm(payload || {});
        app.__setView('form');
    } else {
        window.__pendingProviderForm = payload || {};
    }
};

registerPage('providers', function (row) {
    const wrap = el('div', 'row stacked plain');
    wrap.appendChild(makeProviders(row));
    return wrap;
});
"""
