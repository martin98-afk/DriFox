# -*- coding: utf-8 -*-
"""插件组件、搜索索引和细项分页。"""

NAME = "plugins"
STYLE = ""

SCRIPT = """
function makePlugins(row) {
    const {box, summary, list, empty} = makeSearchList(row, '没有匹配的插件或组件', search, 220);
    const more = el('button', 'plugin-more');
    more.type = 'button';
    more.hidden = true;
    box.insertBefore(more, empty);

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

    function search(value) {
        keyword = value;
        const query = keyword.trim();
        limit = query ? searchPageSize : pageSize;
        if (query.length >= 2 && !index && !indexPending && bridge) {
            indexPending = true;
            bridge.pluginIndex(row.key, raw => {
                try {
                    index = JSON.parse(raw) || {};
                } catch (e) {
                    index = {};
                }
                indexPending = false;
                if (keyword.trim() && box.isConnected) render();
            });
        }
        render();
    }

    box.__refreshSummary = () => updateSummary(filter().length);

    box.__setChildren = (compKey, items) => {
        const comp = compByKey[compKey];
        if (!comp) return;
        loaded[compKey] = items || [];
        loading[compKey] = false;
        const row = list.querySelector('.plugin-row[data-key="' + compKey + '"]');
        const host = row ? row.nextElementSibling : null;
        if (host && host.classList.contains('plugin-items') && !host.hidden) {
            renderItems(comp, host, activeHits[compKey] || null);
            reportHeight();
        }
    };

    render();
    return box;
}

window.__setPluginChildren = function (compKey, items) {
    // 同页可能还有技能、Hooks 或 MCP 列表，按组件键交给持有该行的插件列表。
    for (const box of document.querySelectorAll('.plugins')) {
        box.__setChildren?.(compKey, items);
    }
};

registerListPage('plugins', makePlugins);
"""
