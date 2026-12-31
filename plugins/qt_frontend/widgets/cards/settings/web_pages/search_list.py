"""插件组件、技能、Hooks 和 MCP 列表共用的搜索栏和分组过滤。"""

# 只有插件与技能页在窄屏隐藏摘要，Hooks 和 MCP 单页保留原有样式。
COMPACT_STYLE = """
@media (max-width: 720px) {
    .plugins-summary { display: none; }
    .plugin-item-name { flex-basis: 120px; }
}
"""

SCRIPT = """
function makeSearchList(row, emptyLabel, onSearch, delay = 150) {
    const box = el('div', 'plugins');
    box.dataset.key = row.key;
    const toolbar = el('div', 'plugins-toolbar');
    const search = el('div', 'plugins-search');
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.search_placeholder || '搜索';
    input.setAttribute('aria-label', input.placeholder);
    search.appendChild(input);
    const clear = el('button', 'plugins-clear');
    clear.type = 'button';
    clear.setAttribute('aria-label', '清空搜索');
    clear.hidden = true;
    search.appendChild(clear);
    toolbar.appendChild(search);
    const summary = el('div', 'plugins-summary', row.summary || '');
    toolbar.appendChild(summary);
    box.appendChild(toolbar);

    const list = el('div', 'plugins-list');
    box.appendChild(list);
    const empty = el('div', 'plugins-empty', row.empty || emptyLabel);
    empty.hidden = true;
    box.appendChild(empty);

    let timer;
    input.addEventListener('input', () => {
        clear.hidden = !input.value;
        clearTimeout(timer);
        timer = setTimeout(() => {
            if (box.isConnected) onSearch(input.value);
        }, delay);
    });
    const reset = () => {
        // 清空后立即恢复第一页，待执行的旧搜索不能再重建刚展开的条目。
        clearTimeout(timer);
        input.value = '';
        clear.hidden = true;
        input.__syncHint?.();
        onSearch('');
    };
    input.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || !input.value) return;
        event.preventDefault();
        reset();
    });
    clear.addEventListener('click', () => {
        reset();
        input.focus();
    });
    return {box, toolbar, summary, list, empty};
}

function filterListGroups(groups, keyword, {matchGroup, itemText} = {}) {
    const q = keyword.trim().toLowerCase();
    if (!q) return groups.map(group => ({group, items: group.items || []}));
    const matches = text => (text || '').toLowerCase().includes(q);
    const out = [];
    for (const group of groups) {
        const all = group.items || [];
        const hit = matches(group.label) || matchGroup?.(group, matches);
        const items = hit ? all : all.filter(item => matches(itemText ? itemText(item) : item.search));
        if (items.length) out.push({group, items});
    }
    return out;
}

function registerListPage(type, makeList) {
    registerPage(type, row => {
        const wrap = el('div', 'row stacked plain');
        wrap.appendChild(makeList(row));
        return wrap;
    });
}
"""
