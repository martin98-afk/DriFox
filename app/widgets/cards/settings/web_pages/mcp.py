# -*- coding: utf-8 -*-
"""MCP 页渲染器：两行结构 + 凭证行 + 状态/授权增量更新"""

NAME = "mcp"

STYLE = """/* MCP 列表：两行结构（名称/状态/动作 + 描述），凭证行按需追加 */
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
.mcp-icon { flex: 0 0 auto; width: 22px; height: 22px; border-radius: var(--r-xs); }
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

"""

SCRIPT = """
// MCP 列表更新器注册表：Python 侧推新数据后按 key 重渲染列表
const MCP_RENDERERS = {};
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

    let groups = row.groups || [];
    let emptyText = row.empty || '暂无 MCP 服务器';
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
                : emptyText;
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

    MCP_RENDERERS[row.key] = function (next) {
        groups = next.groups || [];
        if (next.empty) emptyText = next.empty;
        if (next.summary != null) summary.textContent = next.summary;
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

// MCP 列表整体替换：删除/编辑/热重载后只重渲染列表，不重建文档
window.__setMcpList = function (key, row) {
    const update = MCP_RENDERERS[key];
    if (update) update(row || {});
};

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

registerPage('mcp', function (row) {
    const wrap = el('div', 'row stacked plain');
    wrap.appendChild(makeMcp(row));
    return wrap;
});
"""
