# -*- coding: utf-8 -*-
"""Hooks 页渲染器：事件分组 + 标签行 + 开关/动作"""

NAME = "hooks"

STYLE = """/* Hooks 列表：事件分组 + 行内来源/类型标签、等宽命令、行尾开关与动作 */
.hook-add { flex: 0 0 auto; }
.hook-row { gap: 8px; }
.hook-tag {
    flex: 0 0 auto;
    padding: 1px 6px;
    border-radius: var(--r-xs);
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

"""

SCRIPT = """
// Hooks 列表更新器注册表：Python 侧推新数据后按 key 重渲染列表
const HOOK_RENDERERS = {};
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

    let groups = row.groups || [];
    let emptyText = row.empty || '暂无 Hooks';
    let totalText = row.total_text || '';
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
                : emptyText;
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
            : totalText || ('共 ' + total + ' 个 · 停用 ' + off + ' 个');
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

    HOOK_RENDERERS[row.key] = function (next) {
        groups = next.groups || [];
        if (next.empty) emptyText = next.empty;
        if (next.total_text != null) totalText = next.total_text;
        for (const group of groups) {
            for (const item of group.items || []) {
                if (item.checked !== undefined) state.values[item.key] = !!item.checked;
            }
        }
        render();
    };

    render();
    return box;
}

// Hooks 列表整体替换：增删改/热重载后只重渲染列表，不重建文档
window.__setHookList = function (key, row) {
    const update = HOOK_RENDERERS[key];
    if (update) update(row || {});
};

registerPage('hooks', function (row) {
    const wrap = el('div', 'row stacked plain');
    wrap.appendChild(makeHooks(row));
    return wrap;
});
"""
