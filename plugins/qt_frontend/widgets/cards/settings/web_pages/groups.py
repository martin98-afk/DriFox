# -*- coding: utf-8 -*-
"""技能分组、详情和文件预览。"""

NAME = "groups"

STYLE = """/* 技能详情：行内展开，避免弹层在长网页里定位 */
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
    border-radius: var(--r-xs);
    background: var(--hover);
    font-family: 'JetBrains Mono', ui-monospace, monospace;
    font-size: .85em;
}
.skill-md pre {
    margin: 8px 0;
    padding: 8px 10px;
    overflow-x: auto;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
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
    border-radius: var(--r-md);
    background: var(--hover);
}
.skill-tree-row {
    display: flex;
    align-items: center;
    gap: 5px;
    padding: 4px 6px;
    border-radius: var(--r-sm);
    color: var(--text-secondary);
    font-size: .82em;
    white-space: nowrap;
    cursor: pointer;
}
.skill-tree-row:hover { background: var(--selected); color: var(--text); }
.skill-tree-row[aria-selected="true"] { background: var(--selected); color: var(--text); }
.skill-tree-row.dir { color: var(--text); font-weight: 600; }
.skill-tree-spacer { flex: 0 0 auto; width: 14px; }
.skill-tree-name { overflow: hidden; text-overflow: ellipsis; }
.skill-tree-children[hidden] { display: none; }
.skill-preview {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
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
"""

SCRIPT = """
function makeGroups(row) {
    let keyword = '';
    const {box, summary, list, empty} = makeSearchList(row, '没有匹配的技能', value => {
        keyword = value;
        render();
    });
    const groups = row.groups || [];
    const detailEnabled = row.detail !== false;
    let openDetail = null;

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

    const render = () => {
        openDetail = null;
        const visible = filterListGroups(groups, keyword, {
            itemText: item => item.label + ' ' + (item.detail || '')
        });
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

    render();
    return box;
}

registerListPage('groups', makeGroups);
"""
