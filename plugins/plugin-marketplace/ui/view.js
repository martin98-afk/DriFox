/* 插件市场 Web 页面：浏览 / 市场源 / 代理 + 详情抽屉 */
'use strict';

const SORT_LABELS = { default: '默认排序', downloads: '下载量', name_asc: '名称 A-Z', name_desc: '名称 Z-A' };
const SORT_ORDER = ['default', 'downloads', 'name_asc', 'name_desc'];
const PLATFORM_LABELS = { windows: 'Windows', linux: 'Linux', darwin: 'macOS' };

let state = null;
let pluginMap = new Map();
let activeTab = 'browse';
let detailName = null;
let detailData = null;
let confirmName = null;
let drawerBusyNode = null;
let filterOpen = false;
let searchTimer = null;
let proxySig = '';
let cardMap = new Map();

/* ── 小工具 ─────────────────────────────────────────────── */

function stopProp(e) {
    if (e && e.stopPropagation) e.stopPropagation();
}

function toast(text, tone) {
    if (text) kit.toast(String(text), tone ? { tone: tone } : undefined);
}

function call(method, args) {
    return drifox.rpc(method, args || {}).then((res) => {
        if (res && res.ok === false && res.message) toast(res.message, 'danger');
        return res;
    }).catch((err) => {
        const msg = (err && err.message) || String(err);
        toast(msg, 'danger');
        return { ok: false, message: msg };
    });
}

function setView(fields) {
    return call('set_view', fields || {});
}

function clamp01(v) {
    const n = Number(v);
    if (!isFinite(n)) return 0;
    return Math.max(0, Math.min(1, n));
}

function formatCount(n) {
    if (typeof n !== 'number' || !isFinite(n) || n < 0) return '';
    if (n >= 10000) return (n / 1000).toFixed(0) + 'k';
    if (n >= 1000) return (n / 1000).toFixed(1) + 'k';
    return String(n);
}

function formatExact(n) {
    return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function busyLabel(p) {
    if (!p) return '处理中…';
    let text = p.progress_text || p.busy_text || '处理中…';
    if (p.progress != null && text.indexOf('%') < 0) {
        text += ' ' + Math.round(clamp01(p.progress) * 100) + '%';
    }
    return text;
}

function setBtnLabel(btn, text) {
    if (!btn) return;
    const span = btn.querySelector('span');
    if (span) span.textContent = text;
    else btn.textContent = text;
}

function iconBtn(iconName, title, onClick) {
    const b = kit.button('', { variant: 'ghost', icon: iconName, title: title, size: 'sm', onClick: onClick });
    b.classList.add('icon');
    return b;
}

/* ── 外壳与顶栏 ─────────────────────────────────────────── */

const updateAllBtn = kit.button('更新', {
    variant: 'ghost', size: 'sm', title: '一键更新待更新插件',
    onClick: () => onUpdateAll(),
});
updateAllBtn.classList.add('mk-upd');
const updateBadge = el('span', 'mk-bub', '0');
updateBadge.hidden = true;
updateAllBtn.appendChild(updateBadge);

const diagBtn = iconBtn('file', '导出插件诊断（复制给 AI 排查）', () => call('diagnostics'));
const refreshBtn = iconBtn('refresh', '刷新', () => call('refresh', { force: true }));

const app = shell.mount({
    title: '插件市场',
    search: {
        placeholder: '搜索插件',
        label: '搜索插件',
        onInput: (value) => onSearchInput(value),
    },
    actions: [updateAllBtn, diagBtn, refreshBtn],
    close: () => { drifox.rpc('close').catch(() => {}); },
    tabs: [
        { key: 'browse', label: '浏览' },
        { key: 'markets', label: '市场源' },
        { key: 'proxy', label: '代理' },
    ],
    tab: 'browse',
    onTab: (key) => onTabClick(key),
});

const summaryNode = el('span', 'mk-summary');
const headSlot = app.head.querySelector('.app-slot');
if (headSlot) headSlot.appendChild(summaryNode);

/* ── 浏览页 ─────────────────────────────────────────────── */

const browseView = el('div', 'mk-view');
const toolbar = el('div', 'mk-toolbar');
const segs = el('div', 'mk-segs');
const segNodes = {};
const segCounts = {};
const SEG_DEFS = [
    { key: 'featured', label: '精选' },
    { key: 'all', label: '全部' },
    { key: 'installed', label: '已安装' },
    { key: 'uninstalled', label: '未安装' },
    { key: 'updates', label: '待更新' },
];
for (const def of SEG_DEFS) {
    const btn = el('button', 'mk-seg');
    btn.type = 'button';
    btn.appendChild(el('span', '', def.label));
    if (def.key !== 'featured') {
        const n = el('span', def.key === 'updates' ? 'y' : 'n', '0');
        btn.appendChild(n);
        segCounts[def.key] = n;
    }
    btn.addEventListener('click', () => setView({ filter: def.key }));
    segNodes[def.key] = btn;
    segs.appendChild(btn);
}
toolbar.appendChild(segs);

const tools = el('div', 'mk-tools');
const reshuffleBtn = kit.button('换一组', {
    size: 'sm', variant: 'ghost', icon: 'refresh',
    onClick: () => call('reshuffle'),
});
const filterBtn = kit.button('筛选', {
    size: 'sm', variant: 'ghost', icon: 'filter',
    onClick: () => { filterOpen = !filterOpen; applyBrowse(); },
});
const sortBtn = kit.button('排序：默认排序', {
    size: 'sm', variant: 'ghost', icon: 'chevron',
    onClick: (e) => { stopProp(e); openSortMenu(); },
});
tools.append(reshuffleBtn, filterBtn, sortBtn);
toolbar.appendChild(tools);

const filterPanel = el('div', 'mk-filter-panel');
filterPanel.hidden = true;

const browseContent = el('div', 'mk-view');
browseContent.appendChild(kit.loading('正在加载…'));

browseView.append(toolbar, filterPanel, browseContent);

/* ── 市场源页 ───────────────────────────────────────────── */

const marketsView = el('div', 'mk-view');
const addBar = el('div', 'mk-addbar');
const addField = kit.field({ placeholder: 'owner/repo 或 URL，回车添加…' });
addField.input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); addSource(); }
});
const addBtn = kit.button('添加', { variant: 'primary', onClick: () => addSource() });
addBar.append(addField, addBtn);
const sourcesHost = el('div', 'mk-view');
marketsView.append(addBar, sourcesHost);

/* ── 代理页 ─────────────────────────────────────────────── */

const proxyForm = { enabled: false, mode: 'system', address: '', readonly: false, helpOpen: false };

const proxyView = el('div', 'mk-view');
const proxyCard = el('div', 'mk-pcard');

const prow = el('div', 'mk-prow');
const ptitle = el('div', '');
ptitle.appendChild(el('div', 'mk-pname', '下载代理'));
const psub = el('div', 'mk-psub', '当前：未启用');
ptitle.appendChild(psub);
prow.appendChild(ptitle);
const proxySwitch = kit.switch({
    checked: false, label: '启用下载代理',
    onChange: (next) => onProxyToggle(next),
});
prow.appendChild(proxySwitch);
proxyCard.appendChild(prow);
proxyCard.appendChild(el('div', 'mk-div'));

const form = el('div', 'mk-form');
const modeRow = el('div', 'mk-plrow');
modeRow.appendChild(el('span', 'mk-plabel', '模式'));
const modeBtn = kit.button('系统代理', {
    size: 'sm', icon: 'chevron', title: '选择代理模式',
    onClick: (e) => { stopProp(e); openModeMenu(); },
});
modeBtn.classList.add('mk-modebtn');
modeRow.appendChild(modeBtn);
form.appendChild(modeRow);

const addrRow = el('div', 'mk-plrow');
addrRow.appendChild(el('span', 'mk-plabel', '地址'));
const addrInput = el('input', 'mk-input');
addrInput.type = 'text';
addrInput.setAttribute('spellcheck', 'false');
addrInput.addEventListener('input', () => { proxyForm.address = addrInput.value; });
addrRow.appendChild(addrInput);
form.appendChild(addrRow);

const statusLine = el('div', 'mk-pstat');
statusLine.hidden = true;
form.appendChild(statusLine);

const fbtns = el('div', 'mk-fbtns');
const testBtn = kit.button('测试连接', { size: 'sm', variant: 'ghost', onClick: () => onProxyTest() });
const saveBtn = kit.button('保存', { size: 'sm', variant: 'primary', onClick: () => onProxySave() });
fbtns.append(testBtn, saveBtn);
form.appendChild(fbtns);
proxyCard.appendChild(form);
proxyCard.appendChild(el('div', 'mk-div'));

const helpBtn = el('button', 'mk-collapse-btn', '▸ 连接说明');
helpBtn.type = 'button';
helpBtn.addEventListener('click', () => { proxyForm.helpOpen = !proxyForm.helpOpen; applyHelp(); });
const helpText = el('div', 'mk-help');
helpText.hidden = true;
proxyCard.appendChild(helpBtn);
proxyCard.appendChild(helpText);

const recordsCard = el('div', 'mk-pcard');
const rhead = el('div', 'mk-prow');
rhead.appendChild(el('div', 'mk-pname', '下载与更新记录'));
const clearRecordsBtn = kit.button('清空', {
    size: 'sm', variant: 'ghost',
    onClick: () => call('clear_records'),
});
rhead.appendChild(clearRecordsBtn);
recordsCard.appendChild(rhead);
const recordsHost = el('div', '');
recordsCard.appendChild(recordsHost);
proxyView.append(proxyCard, recordsCard);

app.body.append(browseView, marketsView, proxyView);
marketsView.hidden = true;
proxyView.hidden = true;

/* ── 详情抽屉 ───────────────────────────────────────────── */

const backdrop = el('div', 'mk-backdrop');
const drawer = el('aside', 'mk-drawer');
drawer.setAttribute('role', 'dialog');
drawer.setAttribute('aria-modal', 'true');
document.body.append(backdrop, drawer);
backdrop.addEventListener('click', () => closeDetail());
document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !detailName) return;
    if (confirmName) { confirmName = null; renderDrawer(); return; }
    closeDetail();
});

function openDetail(name) {
    if (!state) return;
    const p = pluginMap.get(name);
    if (!p) return;
    const wasOpen = detailName !== null;
    detailName = name;
    detailData = null;
    confirmName = null;
    renderDrawer();
    if (!wasOpen) {
        void drawer.offsetWidth;
        backdrop.classList.add('open');
        drawer.classList.add('open');
    }
    fetchDetail(name);
}

function closeDetail() {
    detailName = null;
    detailData = null;
    confirmName = null;
    drawerBusyNode = null;
    backdrop.classList.remove('open');
    drawer.classList.remove('open');
}

function fetchDetail(name) {
    call('detail', { name: name }).then((res) => {
        if (detailName !== name) return;
        if (res && res.ok) {
            detailData = res;
            renderDrawer();
        }
    });
}

function iconNode(p, big) {
    const box = el('div', 'mk-ic' + (big ? ' big' : ''));
    if (p.icon) {
        const img = el('img');
        img.alt = '';
        img.src = p.icon;
        img.addEventListener('error', () => {
            img.remove();
            box.textContent = p.initial || (p.display || p.name || '?').slice(0, 1);
            box.style.background = p.color || 'rgba(128,128,128,.5)';
        });
        box.appendChild(img);
    } else {
        box.textContent = p.initial || (p.display || p.name || '?').slice(0, 1);
        box.style.background = p.color || 'rgba(128,128,128,.5)';
    }
    return box;
}

function linkBtn(text, url) {
    const b = el('button', 'mk-link', text);
    b.type = 'button';
    b.addEventListener('click', () => call('open_url', { url: url }));
    return b;
}

function addKv(kv, key, value, warn) {
    if (value === null || value === undefined || value === '') return;
    kv.appendChild(el('span', 'k', key));
    const v = el('span', 'v' + (warn ? ' warn' : ''));
    if (typeof value === 'string') v.textContent = value;
    else v.appendChild(value);
    kv.appendChild(v);
}

function tagChips(tags) {
    const wrap = el('span', '');
    (tags || []).forEach((t, i) => {
        if (i) wrap.appendChild(document.createTextNode(' '));
        wrap.appendChild(el('span', 'mk-tag', t));
    });
    return wrap;
}

function renderDrawer() {
    if (!detailName) return;
    const p = pluginMap.get(detailName);
    if (!p) { closeDetail(); return; }
    drawerBusyNode = null;
    drawer.textContent = '';

    /* 头部 */
    const head = el('div', 'mk-dhead');
    head.appendChild(iconNode(p, true));
    const idBox = el('div', 'mk-id');
    const nameEl = el('div', 'mk-name lg', p.display || p.name);
    nameEl.setAttribute('data-fit', '');
    idBox.appendChild(nameEl);
    if (p.author) idBox.appendChild(el('div', 'mk-author', p.author));
    head.appendChild(idBox);
    if (p.version) {
        let vcls = 'mk-ver';
        if (p.has_update) vcls += ' warn';
        else if (p.installed) vcls += ' ok';
        head.appendChild(el('span', vcls, 'v' + p.version));
    }
    head.appendChild(iconBtn('close', '关闭', () => closeDetail()));
    drawer.appendChild(head);

    /* 正文 */
    const body = el('div', 'mk-dbody');
    body.appendChild(el('div', 'mk-ddesc', p.description || '（暂无描述）'));

    body.appendChild(el('div', 'mk-dsec', '基本信息'));
    const kv = el('div', 'mk-kv');
    if (p.marketplace) addKv(kv, '来源市场', p.marketplace);
    if (p.author) {
        if (p.author_url) addKv(kv, '作者', linkBtn(p.author, p.author_url));
        else addKv(kv, '作者', p.author);
    }
    if (p.min_host_version) {
        addKv(kv, '需要 DriFox', 'v' + p.min_host_version + ' 及以上', !p.version_ok);
    }
    if (!p.version_ok) {
        addKv(kv, '当前版本过低', '当前 v' + (p.host_version || '?') + '，请先升级 DriFox', true);
    }
    if (p.platforms && p.platforms.length) {
        let platText = p.platforms.map((x) => PLATFORM_LABELS[x] || x).join(' / ');
        if (!p.platform_ok) {
            if (p.platform_reason) platText += '（' + p.platform_reason + '）';
            addKv(kv, '支持平台', platText, true);
        } else {
            addKv(kv, '支持平台', platText);
        }
    }
    if (p.license) addKv(kv, 'License', p.license);
    if (p.tags && p.tags.length) addKv(kv, '标签', tagChips(p.tags));
    if (p.downloads != null) addKv(kv, '下载量', formatExact(p.downloads) + ' 次下载');
    if (p.homepage) addKv(kv, '官网', linkBtn(p.homepage, p.homepage));
    if (!kv.childNodes.length) {
        kv.appendChild(el('span', 'k', '信息'));
        kv.appendChild(el('span', 'v', '该插件未提供更多信息'));
    }
    body.appendChild(kv);

    if (p.installed) {
        body.appendChild(el('div', 'mk-dsec', '组件内容'));
        if (!detailData) {
            body.appendChild(el('div', 'mk-sub', '加载中…'));
        } else if (!(detailData.contents || []).length) {
            body.appendChild(el('div', 'mk-sub', '该插件未声明可展示的组件'));
        } else {
            const ckv = el('div', 'mk-kv');
            for (const item of detailData.contents) {
                ckv.appendChild(el('span', 'k', item.label || ''));
                ckv.appendChild(el('span', 'v', item.value || ''));
            }
            body.appendChild(ckv);
        }
    }
    drawer.appendChild(body);

    /* 底部操作栏 */
    const foot = el('div', 'mk-dfoot');
    if (confirmName === p.name) {
        const wrap = el('div', 'mk-confirm');
        wrap.appendChild(el('span', '', '确定卸载「' + (p.display || p.name) + '」？'));
        wrap.appendChild(el('span', 'mk-grow'));
        wrap.appendChild(kit.button('取消', {
            size: 'sm', variant: 'ghost',
            onClick: () => { confirmName = null; renderDrawer(); },
        }));
        wrap.appendChild(kit.button('卸载', {
            size: 'sm', variant: 'danger',
            onClick: () => { confirmName = null; call('uninstall', { name: p.name }); renderDrawer(); },
        }));
        foot.appendChild(wrap);
        drawer.appendChild(foot);
        kit.fitAll(drawer);
        return;
    }

    const installed = !!p.installed;
    const status = p.status || '';
    const disabled = status === 'disabled' || status === 'builtin_disabled';
    if (installed) {
        foot.appendChild(kit.button('打开目录', {
            size: 'sm', variant: 'ghost',
            onClick: () => call('open_dir', { name: p.name }),
        }));
        if (status !== 'system') {
            if (disabled) {
                foot.appendChild(kit.button('启用', {
                    size: 'sm',
                    onClick: () => call('enable', { name: p.name }),
                }));
            } else {
                foot.appendChild(kit.button('禁用', {
                    size: 'sm',
                    onClick: () => call('disable', { name: p.name }),
                }));
            }
        }
        if (status !== 'system' && status !== 'builtin_enabled' && status !== 'builtin_disabled') {
            foot.appendChild(kit.button('卸载', {
                size: 'sm', variant: 'danger',
                onClick: () => { confirmName = p.name; renderDrawer(); },
            }));
        }
    }
    foot.appendChild(el('span', 'mk-grow'));

    if (installed && detailData && detailData.deps_missing > 0) {
        foot.appendChild(kit.button('安装依赖 (' + detailData.deps_missing + ')', {
            size: 'sm',
            onClick: () => call('install_deps', { name: p.name }),
        }));
    }

    if (p.busy) {
        if (p.cancellable) {
            foot.appendChild(kit.button('取消', {
                size: 'sm', variant: 'danger',
                onClick: () => call('cancel', { name: p.name }),
            }));
        }
        drawerBusyNode = el('span', 'mk-sub', busyLabel(p));
        foot.appendChild(drawerBusyNode);
    } else if (!p.plat_ok) {
        const b = kit.button(p.version_ok ? '当前平台不支持' : '版本过低', { size: 'sm', disabled: true });
        if (p.plat_reason) b.title = p.plat_reason;
        foot.appendChild(b);
    } else if (p.has_update) {
        foot.appendChild(kit.button('更新', {
            size: 'sm', variant: 'primary',
            onClick: () => call('update', { name: p.name }),
        }));
    } else if (!installed) {
        foot.appendChild(kit.button('安装', {
            size: 'sm', variant: 'primary',
            onClick: () => call('install', { name: p.name }),
        }));
    }
    drawer.appendChild(foot);
    kit.fitAll(drawer);
}

/* ── 浏览页渲染 ─────────────────────────────────────────── */

function emptyNode(iconName, title, desc, actionLabel, actionFn) {
    return kit.empty({
        icon: iconName,
        title: title,
        desc: desc,
        action: actionLabel ? kit.button(actionLabel, { size: 'sm', onClick: actionFn }) : null,
    });
}

function openSortMenu() {
    if (!state) return;
    const r = sortBtn.getBoundingClientRect();
    const items = SORT_ORDER.map((key) => ({
        label: SORT_LABELS[key],
        checked: (state.sort || 'default') === key,
        action: () => setView({ sort: key }),
    }));
    kit.menu(r.left, r.bottom + 2, items);
}

function chip(label, count, on, onClick) {
    const b = el('button', 'mk-chip' + (on ? ' on' : ''), count != null ? (label + ' ' + count) : label);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
}

function renderFilterPanel() {
    filterPanel.textContent = '';
    const sc = state.source_counts || {};
    const srcRow = el('div', 'mk-frow');
    srcRow.appendChild(el('span', 'mk-flabel', '来源'));
    srcRow.appendChild(chip('全部', state.source_total != null ? state.source_total : 0, !state.source_filter, () => {
        setView({ source_filter: '' });
    }));
    Object.keys(sc).sort((a, b) => (sc[b] || 0) - (sc[a] || 0)).forEach((name) => {
        srcRow.appendChild(chip(name, sc[name], state.source_filter === name, () => {
            setView({ source_filter: state.source_filter === name ? '' : name });
        }));
    });
    filterPanel.appendChild(srcRow);

    const tc = state.tag_counts || {};
    const tagNames = Object.keys(tc);
    if (tagNames.length) {
        const tagRow = el('div', 'mk-frow');
        tagRow.appendChild(el('span', 'mk-flabel', '类型'));
        const active = state.active_tags || [];
        tagNames.sort((a, b) => (tc[b] || 0) - (tc[a] || 0)).forEach((tag) => {
            const on = active.indexOf(tag) >= 0;
            tagRow.appendChild(chip(tag, tc[tag], on, () => {
                const next = active.slice();
                const i = next.indexOf(tag);
                if (i >= 0) next.splice(i, 1);
                else next.push(tag);
                setView({ active_tags: next });
            }));
        });
        const dirty = !!(state.query || active.length || state.source_filter || (state.sort && state.sort !== 'default'));
        if (dirty) {
            const clear = el('button', 'mk-clear', '清除筛选');
            clear.type = 'button';
            clear.addEventListener('click', clearFilters);
            tagRow.appendChild(clear);
        }
        filterPanel.appendChild(tagRow);
    }
}

function clearFilters() {
    if (!state) return;
    if (app.search) app.search.set('');
    setView({
        query: '',
        active_tags: [],
        source_filter: '',
        sort: 'default',
    });
}

function cardNode(p) {
    const card = el('div', 'mk-card');
    card.dataset.name = p.name;
    card.tabIndex = 0;
    card.setAttribute('role', 'button');
    card.setAttribute('aria-label', (p.display || p.name) + '，查看详情');
    card.addEventListener('click', () => openDetail(p.name));
    card.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            openDetail(p.name);
        }
    });
    const q = (state && state.query) || '';

    const top = el('div', 'mk-ctop');
    top.appendChild(iconNode(p, false));
    const idBox = el('div', 'mk-id');
    const nameEl = el('div', 'mk-name', p.display || p.name);
    nameEl.setAttribute('data-fit', '');
    if (q) nameEl.setAttribute('data-query', q);
    idBox.appendChild(nameEl);
    const metaParts = [];
    if (p.author) metaParts.push(p.author);
    if (p.version) metaParts.push('v' + p.version);
    if (metaParts.length) idBox.appendChild(el('div', 'mk-author', metaParts.join(' · ')));
    top.appendChild(idBox);
    if (p.downloads != null) top.appendChild(el('span', 'mk-dl', '↓ ' + formatCount(p.downloads)));
    card.appendChild(top);

    card.appendChild(el('div', 'mk-desc', p.description || '（暂无描述）'));

    const foot = el('div', 'mk-cfoot');
    (p.tags || []).slice(0, 2).forEach((t) => {
        const tag = el('span', 'mk-tag', t);
        tag.setAttribute('data-fit', '');
        if (q) tag.setAttribute('data-query', q);
        foot.appendChild(tag);
    });

    const status = p.status || '';
    const disabled = status === 'disabled' || status === 'builtin_disabled';
    if (status === 'system') foot.appendChild(el('span', 'mk-tag', '内置'));

    if (p.busy) {
        const busyNode = el('span', 'mk-sub', busyLabel(p));
        foot.appendChild(busyNode);
        if (p.cancellable) {
            const cancelBtn = kit.button('取消', {
                size: 'sm',
                onClick: (e) => { stopProp(e); call('cancel', { name: p.name }); },
            });
            cancelBtn.classList.add('mk-act');
            foot.appendChild(cancelBtn);
        }
        card.appendChild(foot);

        const progWrap = el('div', 'mk-prog');
        const progBar = el('i');
        if (p.progress != null) progBar.style.transform = 'scaleX(' + clamp01(p.progress) + ')';
        else progBar.className = 'indet';
        progWrap.appendChild(progBar);
        card.appendChild(progWrap);

        card._syncProgress = function (np) {
            if (busyNode) busyNode.textContent = busyLabel(np);
            if (progBar) {
                if (np && np.progress != null) {
                    progBar.className = '';
                    progBar.style.transform = 'scaleX(' + clamp01(np.progress) + ')';
                } else {
                    progBar.className = 'indet';
                }
            }
        };
    } else if (!p.plat_ok) {
        foot.appendChild(el('span', 'mk-ok off', p.version_ok ? '当前平台不支持' : '版本过低'));
        const b = kit.button('安装', { size: 'sm', disabled: true });
        if (p.plat_reason) b.title = p.plat_reason;
        b.classList.add('mk-act');
        foot.appendChild(b);
        card.appendChild(foot);
    } else if (p.has_update) {
        foot.appendChild(el('span', 'mk-ok', '可更新'));
        const b = kit.button('更新', {
            size: 'sm', variant: 'primary',
            onClick: (e) => { stopProp(e); call('update', { name: p.name }); },
        });
        b.classList.add('mk-act');
        foot.appendChild(b);
        card.appendChild(foot);
    } else if (p.installed) {
        foot.appendChild(el('span', disabled ? 'mk-ok off' : 'mk-ok', disabled ? '已禁用' : '✓ 已安装'));
        const folder = iconBtn('folder', '打开插件目录', (e) => {
            stopProp(e);
            call('open_dir', { name: p.name });
        });
        folder.classList.add('mk-act');
        foot.appendChild(folder);
        card.appendChild(foot);
    } else {
        const b = kit.button('安装', {
            size: 'sm',
            onClick: (e) => { stopProp(e); call('install', { name: p.name }); },
        });
        b.classList.add('mk-act');
        foot.appendChild(b);
        card.appendChild(foot);
    }
    return card;
}

function renderBrowseContent() {
    browseContent.textContent = '';
    cardMap = new Map();
    if (!state) return;
    const q = state.query || '';

    if (state.filter === 'featured') {
        if (!state.has_market_data) {
            if (state.loading) {
                browseContent.appendChild(kit.loading('正在加载市场数据…'));
            } else {
                browseContent.appendChild(emptyNode(
                    'star', '暂无可用插件', '在「市场源」里添加或刷新市场源。',
                    '去市场源', () => switchTab('markets'),
                ));
            }
            return;
        }
        const sections = state.explore || [];
        if (!sections.length) {
            browseContent.appendChild(emptyNode(
                'star', '暂无精选分组', '在「市场源」里添加或刷新市场源。',
                '去市场源', () => switchTab('markets'),
            ));
            return;
        }
        for (const sec of sections) {
            const names = sec.plugins || [];
            if (!names.length) continue;
            const head = el('div', 'mk-section-head');
            head.appendChild(el('span', 'mk-section-title', sec.title || ''));
            head.appendChild(el('span', 'mk-section-count', (sec.count || 0) + ' 个'));
            if (sec.tag) {
                const more = el('button', 'mk-more', '查看更多 →');
                more.type = 'button';
                more.addEventListener('click', () => onMore(sec.tag));
                head.appendChild(more);
            }
            browseContent.appendChild(head);
            const grid = el('div', 'mk-grid');
            for (const name of names) {
                const p = pluginMap.get(name);
                if (!p) continue;
                const card = cardNode(p);
                cardMap.set(p.name, card);
                grid.appendChild(card);
            }
            browseContent.appendChild(grid);
        }
        kit.fitAll(browseContent);
        return;
    }

    const matched = state.matched || [];
    if (!matched.length) {
        if (state.loading && !(state.plugins || []).length) {
            browseContent.appendChild(kit.loading('正在加载…'));
            return;
        }
        const dirty = !!(q || (state.active_tags || []).length || state.source_filter || (state.sort && state.sort !== 'default'));
        if (dirty) {
            browseContent.appendChild(emptyNode(
                'inbox', '没有匹配的插件', '试试调整搜索词或筛选条件。',
                '清除筛选', clearFilters,
            ));
        } else {
            browseContent.appendChild(emptyNode(
                'inbox', '暂无可用插件', '在「市场源」里添加或刷新市场源。',
                '去市场源', () => switchTab('markets'),
            ));
        }
        return;
    }
    const grid = el('div', 'mk-grid');
    for (const name of matched) {
        const p = pluginMap.get(name);
        if (!p) continue;
        const card = cardNode(p);
        cardMap.set(p.name, card);
        grid.appendChild(card);
    }
    browseContent.appendChild(grid);
    kit.fitAll(browseContent);
}

function onMore(tag) {
    if (app.search) app.search.set('');
    setView({ query: '', filter: 'all', active_tags: [tag], source_filter: '' });
}

function applyBrowse() {
    if (!state) return;
    const f = state.filter || 'featured';
    const counts = state.counts || {};
    const countMap = {
        all: counts.all || 0,
        installed: counts.installed || 0,
        uninstalled: counts.uninstalled || 0,
        updates: counts.updates || 0,
    };
    for (const key of Object.keys(segNodes)) {
        segNodes[key].classList.toggle('on', key === f);
    }
    for (const key of Object.keys(segCounts)) {
        const span = segCounts[key];
        const n = countMap[key] || 0;
        span.textContent = String(n);
        if (key === 'updates') span.className = n > 0 ? 'y' : 'n';
    }
    const featured = f === 'featured';
    const expanded = !featured && filterOpen;
    filterPanel.hidden = !expanded;
    if (expanded) renderFilterPanel();
    filterBtn.hidden = featured;
    sortBtn.hidden = featured;
    reshuffleBtn.hidden = !featured;
    const activeCount = (state.active_tags || []).length
        + (state.source_filter ? 1 : 0)
        + ((state.sort && state.sort !== 'default') ? 1 : 0);
    setBtnLabel(filterBtn, activeCount ? '筛选 (' + activeCount + ')' : '筛选');
    filterBtn.classList.toggle('on', expanded);
    setBtnLabel(sortBtn, '排序：' + (SORT_LABELS[state.sort] || '默认排序'));
    renderBrowseContent();
}

/* ── 市场源页渲染 ───────────────────────────────────────── */

function addSource() {
    const input = addField.input;
    const text = (input.value || '').trim();
    if (!text) return;
    call('add_source', { text: text }).then((res) => {
        if (res && res.ok) {
            input.value = '';
            const hint = addField.querySelector('.hint');
            if (hint) hint.hidden = false;
            if (res.message) toast(res.message, 'ok');
        }
    });
}

function sourceNode(src) {
    const row = el('div', 'mk-src');
    const main = el('div', 'mk-src-main');
    const line = el('div', 'mk-row-t');
    line.appendChild(el('span', 'mk-name', src.name || ''));
    if (src.builtin) line.appendChild(el('span', 'mk-tag', '内置'));
    const st = src.status;
    if (src.checking) {
        line.appendChild(el('span', 'mk-sub', '校验中…'));
    } else if (!st) {
        line.appendChild(el('span', 'mk-sub', '未拉取'));
    } else if (st.ok) {
        line.appendChild(kit.badge(st.from_cache ? '缓存' : '拉取成功', st.from_cache ? 'accent' : 'ok'));
        line.appendChild(el('span', 'mk-sub', (st.plugins || 0) + ' 个插件 · ' + (st.time_text || '—')));
    } else {
        line.appendChild(kit.badge('拉取失败', 'danger'));
        line.appendChild(el('span', 'mk-sub', st.time_text || '—'));
    }
    main.appendChild(line);
    if (src.source_text) {
        const url = el('div', 'mk-url', src.source_text);
        url.setAttribute('data-fit', '');
        url.title = src.source_text;
        main.appendChild(url);
    }
    if (st && !st.ok && st.error) {
        const err = el('div', 'mk-err', st.error);
        err.title = st.error;
        main.appendChild(err);
    }
    row.appendChild(main);

    const acts = el('div', 'mk-acts');
    const check = iconBtn('refresh', '重新拉取 ' + (src.name || ''), (e) => {
        stopProp(e);
        call('check_source', { name: src.name });
    });
    if (src.checking) check.disabled = true;
    acts.appendChild(check);
    if (src.link) {
        acts.appendChild(iconBtn('external', '打开 ' + src.link, (e) => {
            stopProp(e);
            call('open_url', { url: src.link });
        }));
    }
    if (!src.builtin) {
        const del = iconBtn('trash', '移除市场', (e) => {
            stopProp(e);
            call('remove_source', { name: src.name });
        });
        del.classList.add('danger');
        acts.appendChild(del);
    }
    row.appendChild(acts);
    return row;
}

function renderSources() {
    sourcesHost.textContent = '';
    const list = (state && state.sources) || [];
    if (!list.length) {
        sourcesHost.appendChild(kit.empty({
            icon: 'inbox',
            title: '还没有市场源',
            desc: '添加一个 GitHub 仓库或 marketplace.json 地址。',
        }));
        return;
    }
    for (const src of list) sourcesHost.appendChild(sourceNode(src));
    kit.fitAll(sourcesHost);
}

/* ── 代理页 ─────────────────────────────────────────────── */

function modeLabel(px, value) {
    const modes = (px && px.modes) || [];
    for (const m of modes) {
        if (m.value === value) return m.label;
    }
    return value || '系统代理';
}

function setProxyStatus(text, tone) {
    statusLine.textContent = text || '';
    statusLine.className = 'mk-pstat' + (tone ? ' ' + tone : '');
    statusLine.hidden = !text;
}

function applyHelp() {
    const px = state && state.proxy;
    helpText.textContent = (px && px.texts && px.texts[proxyForm.mode]) || '';
    helpText.hidden = !proxyForm.helpOpen;
    helpBtn.textContent = (proxyForm.helpOpen ? '▾ ' : '▸ ') + '连接说明';
}

function syncProxyFromState() {
    if (!state || !state.proxy) return;
    const px = state.proxy;
    const sig = JSON.stringify([px.enabled, px.mode, px.address, px.system_proxy]);
    if (sig === proxySig) {
        applyHelp();
        return;
    }
    proxySig = sig;
    proxyForm.enabled = !!px.enabled;
    proxyForm.mode = px.mode || 'system';
    proxyForm.address = px.address || '';
    proxyForm.readonly = proxyForm.mode === 'system';
    proxySwitch.setValue(proxyForm.enabled);
    psub.textContent = '当前：' + (proxyForm.enabled ? '已启用' : '未启用');
    addrInput.value = proxyForm.address;
    addrInput.readOnly = proxyForm.readonly;
    addrInput.placeholder = (px.placeholders && px.placeholders[proxyForm.mode]) || '';
    setBtnLabel(modeBtn, modeLabel(px, proxyForm.mode));
    applyHelp();
}

function openModeMenu() {
    if (!state || !state.proxy) return;
    const r = modeBtn.getBoundingClientRect();
    const modes = state.proxy.modes || [];
    kit.menu(r.left, r.bottom + 2, modes.map((m) => ({
        label: m.label,
        checked: proxyForm.mode === m.value,
        action: () => onProxyMode(m.value),
    })));
}

function onProxyMode(mode) {
    if (!state || !state.proxy) return;
    if (mode !== 'system' && proxyForm.mode === 'system' && proxyForm.address === (state.proxy.system_proxy || '')) {
        proxyForm.address = '';
        addrInput.value = '';
    }
    proxyForm.mode = mode;
    setBtnLabel(modeBtn, modeLabel(state.proxy, mode));
    drifox.rpc('proxy_mode', { mode: mode }).then((res) => {
        if (!res || res.ok === false) return;
        if (res.address !== null && res.address !== undefined) {
            proxyForm.address = res.address;
            addrInput.value = res.address;
        }
        proxyForm.readonly = !!res.readonly;
        addrInput.readOnly = !!res.readonly;
        addrInput.placeholder = (state.proxy.placeholders && state.proxy.placeholders[mode]) || '';
        applyHelp();
        if (res.message) setProxyStatus(res.message, 'warn');
        else setProxyStatus('', '');
    }).catch((err) => toast((err && err.message) || String(err), 'danger'));
}

function onProxyToggle(next) {
    call('proxy_toggle', {
        checked: next,
        mode: proxyForm.mode,
        address: proxyForm.address,
    }).then((res) => {
        if (!res || !res.ok) {
            proxySwitch.setValue(!!proxyForm.enabled);
            return;
        }
        proxyForm.enabled = next;
        psub.textContent = '当前：' + (next ? '已启用' : '未启用');
        if (res.message) setProxyStatus(res.message, 'ok');
    });
}

function onProxySave() {
    call('proxy_save', {
        enabled: !!proxyForm.enabled,
        mode: proxyForm.mode,
        address: proxyForm.address,
    }).then((res) => {
        if (res && res.ok && res.message) {
            toast(res.message, 'ok');
            setProxyStatus(res.message, 'ok');
        }
    });
}

function onProxyTest() {
    setProxyStatus('测试中…', '');
    call('proxy_test', { mode: proxyForm.mode, address: proxyForm.address });
}

function renderRecords() {
    recordsHost.textContent = '';
    const list = (state && state.records) || [];
    clearRecordsBtn.disabled = !list.length;
    if (!list.length) {
        const none = el('div', 'mk-sub', '暂无下载或更新记录');
        none.style.marginTop = '8px';
        recordsHost.appendChild(none);
        return;
    }
    list.forEach((rec, index) => {
        const row = el('div', 'mk-rec');
        row.appendChild(el('span', 'mk-dot ' + (rec.success ? 'ok' : 'danger')));
        row.appendChild(el('span', 'mk-rkind', rec.action === 'install' ? '安装' : '更新'));
        const nameEl = el('span', 'mk-rname', rec.display || rec.name || '');
        nameEl.setAttribute('data-fit', '');
        nameEl.title = rec.display || rec.name || '';
        row.appendChild(nameEl);
        if (!rec.success && rec.error) {
            const err = el('span', 'mk-rerr', rec.error);
            err.title = rec.error;
            row.appendChild(err);
        }
        row.appendChild(el('span', 'mk-rtime', rec.time_text || '—'));
        if (!rec.success && rec.retryable) {
            const b = kit.button('重试', {
                size: 'sm',
                onClick: (e) => { stopProp(e); call('retry_record', { index: index }); },
            });
            if (rec.active) b.disabled = true;
            row.appendChild(b);
        }
        recordsHost.appendChild(row);
    });
    kit.fitAll(recordsHost);
}

function applyProxy() {
    syncProxyFromState();
    renderRecords();
}

/* ── 标签页 / 搜索 / 全局状态 ───────────────────────────── */

function applyTab(tab) {
    activeTab = tab;
    browseView.hidden = tab !== 'browse';
    marketsView.hidden = tab !== 'markets';
    proxyView.hidden = tab !== 'proxy';
}

function switchTab(tab) {
    if (!state) return;
    applyTab(tab);
    if (app.setTab) app.setTab(tab);
    setView({ tab: tab });
}

function onTabClick(key) {
    activeTab = key;
    applyTab(key);
    setView({ tab: key });
}

function onSearchInput(value) {
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
        searchTimer = null;
        if (!state) return;
        if ((state.query || '') === value) return;
        setView({ query: value });
    }, 260);
}

function onUpdateAll() {
    call('update_all').then((res) => {
        if (res && res.ok && res.message) toast(res.message, 'ok');
    });
}

function applyProgress(pl) {
    if (!state || !pl || !pl.name) return;
    const p = pluginMap.get(pl.name);
    if (p) {
        p.busy = true;
        p.progress = pl.progress;
        if (pl.busy_text) p.busy_text = pl.busy_text;
        if (pl.progress_text) p.progress_text = pl.progress_text;
        p.cancellable = !!pl.cancellable;
    }
    const card = cardMap.get(pl.name);
    if (card && card._syncProgress) card._syncProgress(p || pl);
    if (detailName === pl.name && drawerBusyNode && p) {
        drawerBusyNode.textContent = busyLabel(p);
    }
}

function applyState() {
    if (!state) return;
    pluginMap = new Map();
    for (const p of state.plugins || []) pluginMap.set(p.name, p);

    const counts = state.counts || {};
    const total = counts.all || 0;
    const updates = state.update_count || 0;
    summaryNode.textContent = '';
    summaryNode.appendChild(document.createTextNode(total + ' 个插件 · '));
    summaryNode.appendChild(el('span', updates > 0 ? 'mk-warn' : '', updates + ' 个待更新'));

    updateAllBtn.hidden = updates <= 0;
    updateBadge.hidden = updates <= 0;
    updateBadge.textContent = String(updates);

    diagBtn.disabled = !!state.diagnostics_busy;
    diagBtn.classList.toggle('mk-spin', !!state.diagnostics_busy);
    refreshBtn.classList.toggle('mk-spin', !!state.loading);

    const q = state.query || '';
    if (app.search && app.search.input.value !== q && !searchTimer && document.activeElement !== app.search.input) {
        app.search.set(q);
    }

    if (state.tab && state.tab !== activeTab) {
        activeTab = state.tab;
        applyTab(activeTab);
        if (app.setTab) app.setTab(activeTab);
    }

    applyBrowse();
    renderSources();
    applyProxy();
    if (detailName) renderDrawer();
}

/* ── 事件订阅 ───────────────────────────────────────────── */

drifox.on('state', (snap) => {
    state = snap;
    applyState();
});
drifox.on('progress', (pl) => applyProgress(pl));
drifox.on('toast', (pl) => {
    if (pl && pl.text) toast(pl.text, pl.tone);
});
drifox.on('proxy_status', (pl) => {
    if (pl) setProxyStatus(pl.message || '', pl.ok ? 'ok' : 'danger');
});
drifox.on('detail', (pl) => {
    if (detailName && pl && pl.name === detailName) fetchDetail(detailName);
});
