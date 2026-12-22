# -*- coding: utf-8 -*-
"""供应商列表渲染器：分组 + 图标/首字母 + 状态点 + 默认高亮"""

NAME = "providers"

STYLE = """/* 供应商列表：图标/首字母块 + 名称/模型数 + 状态点 + 默认选中左边条 */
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

"""

SCRIPT = """
// 供应商列表更新器注册表：Python 侧推新数据后按 key 重渲染列表
const PROVIDER_RENDERERS = {};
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

    let groups = row.groups || [];
    let emptyText = row.empty || '暂无供应商';
    let totalText = row.total_text || '';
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
                : emptyText;
        }
        if (totalText) summary.textContent = totalText;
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

    PROVIDER_RENDERERS[row.key] = function (next) {
        groups = next.groups || [];
        if (next.empty) emptyText = next.empty;
        if (next.total_text != null) totalText = next.total_text;
        render();
    };

    render();
    return box;
}

// 供应商列表整体替换：删除/同步后只重渲染列表，不重建文档
window.__setProviderList = function (key, row) {
    const update = PROVIDER_RENDERERS[key];
    if (update) update(row || {});
};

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

registerPage('providers', function (row) {
    const wrap = el('div', 'row stacked plain');
    wrap.appendChild(makeProviders(row));
    return wrap;
});
"""
