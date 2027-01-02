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
let drawerProg = null;
let installConfirm = null;
let filterOpen = false;
let loadingMore = false;
let browseSig = '';
let searchTimer = null;
let submittedQuery = null;
let returnToSearch = false;
let proxySig = '';
const cardMap = new Map();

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
    // 清除筛选、查看更多等操作会直接设置搜索词，取消仍在等待的旧输入。
    if (fields && fields.query !== undefined && searchTimer) {
        clearTimeout(searchTimer);
        searchTimer = null;
    }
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
    if (p.queued) return '排队中…';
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

/* 进度块：文字 + 整行进度条 + 取消（详情抽屉底部复用） */
function progressBlock(p) {
    const wrap = el('div', 'mk-dprog');
    const top = el('div', 'mk-dprog-top');
    const text = el('span', 'mk-dprog-text', busyLabel(p));
    top.appendChild(text);
    const cancelBtn = kit.button('取消', {
        size: 'sm', variant: 'ghost',
        onClick: () => call('cancel', { name: p.name }),
    });
    top.appendChild(cancelBtn);
    wrap.appendChild(top);
    const track = el('div', 'mk-dprog-track');
    const bar = el('i');
    track.appendChild(bar);
    wrap.appendChild(track);
    const sync = (np) => {
        const cur = np || p;
        text.textContent = busyLabel(cur);
        cancelBtn.hidden = !cur.cancellable;
        if (cur.queued) {
            bar.className = '';
            bar.style.transform = 'scaleX(0)';
        } else if (cur.progress != null) {
            bar.className = '';
            bar.style.transform = 'scaleX(' + clamp01(cur.progress) + ')';
        } else {
            bar.className = 'indet';
            bar.style.transform = '';
        }
    };
    sync(p);
    return { node: wrap, sync: sync };
}

/* 顶栏图标用标准 24 网格路径（kit 的 16 网格旧图标在小尺寸下辨识度差） */
const MK_STD_ICONS = {
    file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
    refresh: '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
    close: '<path d="M18 6L6 18"/><path d="M6 6l12 12"/>',
};

function applyStdIcon(btn, name) {
    const svg = btn && btn.querySelector ? btn.querySelector('svg') : null;
    if (!svg || !MK_STD_ICONS[name]) return;
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('stroke-width', '2');
    svg.innerHTML = MK_STD_ICONS[name];
}

function iconBtn(iconName, title, onClick) {
    const b = kit.button('', { variant: 'ghost', icon: iconName, iconSize: 16, title: title, size: 'sm', onClick: onClick });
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
applyStdIcon(diagBtn, 'file');
const refreshBtn = iconBtn('refresh', '刷新', () => call('refresh', { force: true }));
applyStdIcon(refreshBtn, 'refresh');
const closeBtn = iconBtn('close', '关闭', () => { drifox.rpc('close').catch(() => {}); });
applyStdIcon(closeBtn, 'close');

const app = shell.mount({
    title: '插件市场',
    search: {
        placeholder: '搜索插件',
        label: '搜索插件',
        onInput: (value) => onSearchInput(value),
    },
    actions: [updateAllBtn, diagBtn, refreshBtn, closeBtn],
    tabs: [
        { key: 'browse', label: '浏览' },
        { key: 'markets', label: '市场源' },
        { key: 'proxy', label: '代理' },
    ],
    tab: 'browse',
    onTab: (key) => onTabClick(key),
});

/* 页签并入标题行（标题 / 页签胶囊 / 搜索 / 动作同一行），去掉独立导航行 */
if (app.nav) {
    app.head.classList.add('mk-head-merged');
    app.head.insertBefore(app.nav, app.head.querySelector('.app-slot'));
}

/* 按住标题行拖窗口：网页面盖住了窗口标题栏，把按下+移动转给宿主发起系统移动 */
(function installTitleDrag() {
    const head = app.head;
    if (!head) return;
    let down = false;
    let sx = 0;
    let sy = 0;
    let dragging = false;
    const interactive = (node) => {
        while (node && node !== head) {
            const tag = (node.tagName || '').toUpperCase();
            if (tag === 'BUTTON' || tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'A') return true;
            if (node.classList && node.classList.contains('btn')) return true;
            node = node.parentNode;
        }
        return false;
    };
    head.addEventListener('mousedown', (e) => {
        if (e.button !== 0 || interactive(e.target)) return;
        down = true;
        sx = e.clientX;
        sy = e.clientY;
        if (e.preventDefault) e.preventDefault();
    });
    document.addEventListener('mousemove', (e) => {
        if (!down) return;
        if (Math.abs(e.clientX - sx) + Math.abs(e.clientY - sy) < 4) return;
        down = false;
        dragging = true;
        call('drag_window', {});
    });
    document.addEventListener('mouseup', () => {
        down = false;
        if (!dragging) return;
        dragging = false;
        call('drag_window_end', {});
    });
})();

/* ── 浏览页 ─────────────────────────────────────────────── */

const browseView = el('div', 'mk-view mk-browse');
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
    onClick: () => toggleFilterDrawer(),
});
const sortBtn = kit.button('排序：默认排序', {
    size: 'sm', variant: 'ghost', icon: 'chevron',
    onClick: (e) => { stopProp(e); openSortMenu(); },
});
tools.append(reshuffleBtn, filterBtn, sortBtn);
toolbar.appendChild(tools);

const browseContent = el('div', 'mk-view mk-bscroll');
browseContent.appendChild(kit.loading('正在加载…'));

browseView.append(toolbar, browseContent);

/* ── 市场源页 ───────────────────────────────────────────── */

const marketsView = el('div', 'mk-view mk-scroll');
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

const proxyView = el('div', 'mk-view mk-proxy-view mk-scroll');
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
const testBtn = kit.button('测试连接', { onClick: () => onProxyTest() });
const saveBtn = kit.button('保存', { variant: 'primary', onClick: () => onProxySave() });
fbtns.append(testBtn, saveBtn);
form.appendChild(fbtns);
proxyCard.appendChild(form);
proxyCard.appendChild(el('div', 'mk-div'));

const helpBtn = el('button', 'mk-collapse-btn');
helpBtn.type = 'button';
helpBtn.appendChild(kit.icon('chevron', 12));
helpBtn.appendChild(el('span', '', '连接说明'));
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
const recordsHost = el('div', 'mk-recbody');
recordsCard.appendChild(recordsHost);
proxyView.append(proxyCard, recordsCard);

app.body.append(browseView, marketsView, proxyView);

browseContent.addEventListener('scroll', () => {
    if (!state || activeTab !== 'browse') return;
    if (filterOpen || detailName) return;
    if ((state.filter || 'featured') === 'featured') return;
    if (!state.has_more || loadingMore) return;
    if (browseContent.scrollTop + browseContent.clientHeight >= browseContent.scrollHeight - 420) loadMore();
});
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
    if (e.key !== 'Escape') return;
    if (installConfirm) {
        closeInstallConfirm();
        return;
    }
    if (detailName) {
        if (confirmName) { confirmName = null; renderDrawer(); return; }
        closeDetail();
        return;
    }
    if (filterOpen) closeFilterDrawer();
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
        app.body.classList.add('mk-locked');
    }
    fetchDetail(name);
}

function closeDetail() {
    detailName = null;
    detailData = null;
    confirmName = null;
    drawerProg = null;
    backdrop.classList.remove('open');
    drawer.classList.remove('open');
    if (!filterOpen) app.body.classList.remove('mk-locked');
    if (returnToSearch) app.search.focus();
    returnToSearch = false;
}

/* 安装前权限确认：居中模态，就地确认后直接开始安装，不再跳右侧抽屉 */
const confirmBackdrop = el('div', 'mk-backdrop mk-cfbackdrop');
const confirmModal = el('div', 'mk-cfmodal');
confirmModal.setAttribute('role', 'dialog');
confirmModal.setAttribute('aria-modal', 'true');
confirmModal.setAttribute('aria-label', '安装前权限审查');
document.body.append(confirmBackdrop, confirmModal);
confirmBackdrop.addEventListener('click', () => closeInstallConfirm());

const startPending = new Set();

function startInstall(p, operation = "install") {
    if (!p || !p.name) return;
    if (startPending.has(p.name)) return;
    startPending.add(p.name);
    markStarting(p.name, true);
    call(operation, { name: p.name }).then((res) => {
        startPending.delete(p.name);
        markStarting(p.name, false);
        if (!res) return;
        // auto_installing：清单未知时后台静默核实，结果零能力会直接入队（由 state 推入进度），
        // 核实后需要权限才发 install_review 弹窗，此处不弹「正在读取插件清单…」占位窗。
        if (res.ok && res.review_required && !res.auto_installing) {
            openInstallConfirm(p.name, res.review || {}, !!res.review_pending);
        }
    });
}

function markStarting(name, on) {
    const p = pluginMap.get(name);
    if (!p || p._checking_install === on) return;
    p._checking_install = on;
    applyBrowse();
    if (detailName === name) renderDrawer();
}

const pendingSilentReviews = [];

function openInstallConfirm(name, review, pending) {
    installConfirm = { name: name, review: review || {}, pending: !!pending || !!(review && review.pending) };
    renderInstallConfirm();
    void confirmModal.offsetWidth;
    confirmBackdrop.classList.add('open');
    confirmModal.classList.add('open');
    app.body.classList.add('mk-locked');
}

function closeInstallConfirm() {
    if (!installConfirm) return;
    const { review, submitted } = installConfirm;
    if (review.operation === 'update_all' && !submitted) {
        call('confirm_update_all', { ticket: review.ticket, cancel: true });
    }
    installConfirm = null;
    confirmBackdrop.classList.remove('open');
    confirmModal.classList.remove('open');
    if (!detailName && !filterOpen) app.body.classList.remove('mk-locked');
    if (pendingSilentReviews.length) {
        const next = pendingSilentReviews.shift();
        openInstallConfirm(next.name, next.review, false);
    }
}

function appendUpdateChanges(body, review) {
    if (review.pending) return;
    const changes = review.changes || [];
    const skipped = review.skipped || [];
    if (skipped.length) {
        body.appendChild(el('div', 'mk-cfsum mk-cfwarn', '无法核实权限，本次跳过：' + skipped.join('、')));
    }
    if (changes.length) {
        body.appendChild(el('div', 'mk-cfsum', '以下 ' + changes.length + ' 个插件申请新增权限或放宽限制，确认后将一并授权。'));
    }
    for (const change of changes) {
        const list = el('div', 'mk-cflist');
        const plugin = pluginMap.get(change.name);
        const display = plugin && plugin.display;
        const title = display && display !== change.name ? display + ' · ' + change.name : change.name;
        const heading = el('div', 'mk-cfrow');
        heading.appendChild(el('strong', 'mk-cftext', title));
        heading.appendChild(el('span', 'mk-author', (change.previous_version || '旧版') + ' → ' + change.version));
        list.appendChild(heading);
        for (const id of change.added) {
            const item = change.required.find(entry => entry.id === id);
            const row = el('div', 'mk-cfrow');
            const high = item && item.level === 'high';
            row.appendChild(el('span', 'mk-cflvl' + (high ? ' high' : ''), (item && item.level_label) || '变更'));
            const summary = item && item.summary;
            row.appendChild(el('span', 'mk-cftext', summary && summary !== id ? summary + ' · ' + id : id));
            list.appendChild(row);
        }
        body.appendChild(list);
    }
    if (review.total > changes.length) {
        body.appendChild(el('div', 'mk-cfsum', '无新增权限：' + (review.total - changes.length) + ' 个插件。'));
    }
}

function submitUpdateBatch() {
    const dialog = installConfirm;
    if (!dialog || dialog.submitted || dialog.pending) return;
    dialog.submitted = true;
    call('confirm_update_all', { ticket: dialog.review.ticket }).then((res) => {
        if (installConfirm === dialog) closeInstallConfirm();
        if (res && res.ok) toast(res.message, 'ok');
    });
}

function renderInstallConfirm() {
    if (!installConfirm) return;
    const name = installConfirm.name;
    const p = pluginMap.get(name) || { name: name };
    const review = installConfirm.review || {};
    const batch = review.operation === 'update_all';
    const updating = batch || review.operation === 'update';
    const verb = review.operation === 'local' ? '授权' : (updating ? '更新' : '安装');
    confirmModal.setAttribute('aria-label', verb + '前权限审查');
    confirmModal.textContent = '';

    const head = el('div', 'mk-cfhead');
    if (!batch) head.appendChild(iconNode(p, false));
    const idBox = el('div', 'mk-id');
    idBox.appendChild(el('div', 'mk-name', batch ? '批量更新权限确认' : (p.display || p.name || name)));
    const subtitle = batch ? (review.pending ? '正在核对权限' : '将更新 ' + review.total + ' 个插件') : verb + '前权限审查';
    idBox.appendChild(el('div', 'mk-author', subtitle));
    head.appendChild(idBox);
    head.appendChild(iconBtn('close', '取消' + verb, () => closeInstallConfirm()));
    confirmModal.appendChild(head);

    const pending = !!installConfirm.pending || !!review.pending;
    const body = el('div', 'mk-cfbody');
    if (pending) body.appendChild(el('div', 'mk-cfsum', '正在读取插件清单…'));
    if (batch) appendUpdateChanges(body, review);
    if (review.added && review.added.length) {
        body.appendChild(el('div', 'mk-cfsum mk-cfwarn', '本次新增权限或放宽限制 · ' + review.added.join('、')));
    }
    for (const line of (review.summary || [])) body.appendChild(el('div', 'mk-cfsum', line));
    const items = review.required || [];
    const hidden = (review.tokens || []).filter(id => !items.some(item => item.id === id));
    if (hidden.length) body.appendChild(el('div', 'mk-cfsum', '其他声明 · ' + hidden.join('、')));
    if (items.length) {
        const list = el('div', 'mk-cflist');
        for (const item of items) {
            const row = el('div', 'mk-cfrow');
            const level = String(item.level || '');
            row.appendChild(el('span', 'mk-cflvl' + (level === 'high' ? ' high' : ''), item.level_label || '能力'));
            row.appendChild(el('span', 'mk-cftext', item.summary || item.id || ''));
            list.appendChild(row);
        }
        body.appendChild(list);
    }
    const unknown = review.unknown || [];
    if (unknown.length) {
        body.appendChild(el('div', 'mk-cfsum mk-cfwarn', '未知能力声明：' + unknown.join('、')));
    }
    for (const dep of (review.dependencies || [])) {
        const ids = Array.from(new Set((dep.required || []).map(item => item.id).concat(dep.tokens || [], dep.unknown || [])));
        body.appendChild(el('div', 'mk-cfsum', '前置插件 ' + dep.name + ' ' + (dep.version || '')));
        body.appendChild(el('div', 'mk-cfsum mk-cfwarn', dep.summary.concat(ids).join(' · ')));
    }
    body.appendChild(el('div', 'mk-cfsum', '仅' + verb + '可信来源的插件。进程内代码可直接访问本机资源。'));
    confirmModal.appendChild(body);

    const foot = el('div', 'mk-cffoot');
    foot.appendChild(kit.button('取消', {
        size: 'sm', variant: 'ghost',
        onClick: () => closeInstallConfirm(),
    }));
    foot.appendChild(el('span', 'mk-grow'));
    const label = batch && !pending ? '确认更新 ' + review.total + ' 个插件' : '确认并' + verb;
    const okBtn = kit.button(label, {
        size: 'sm', variant: 'primary', disabled: pending || (batch && !review.total),
        onClick: () => {
            if (okBtn.disabled) return;
            okBtn.disabled = true;
            if (batch) return submitUpdateBatch();
            call('confirm_install', { name: name, ticket: review.ticket }).then((res) => {
                if (res && res.ok) closeInstallConfirm();
                else okBtn.disabled = false;
            });
        },
    });
    foot.appendChild(okBtn);
    confirmModal.appendChild(foot);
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
    drawerProg = null;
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
    if (p.frontends && p.frontends.length) addKv(kv, '支持前端', p.frontends.join(' / '));
    if (p.frontend_reason) addKv(kv, '当前前端', p.frontend_reason, p.frontend_ok === false);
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

    if (installed && detailData && detailData.managed && !p.busy) {
        foot.appendChild(kit.button('复核权限', {
            size: 'sm', onClick: () => startInstall(p, 'review_local'),
        }));
    }
    if (installed && detailData && detailData.deps_missing > 0) {
        foot.appendChild(kit.button('安装依赖 (' + detailData.deps_missing + ')', {
            size: 'sm',
            onClick: () => call('install_deps', { name: p.name }),
        }));
    }

    if (p.busy) {
        drawerProg = progressBlock(p);
        foot.insertBefore(drawerProg.node, foot.firstChild);
    } else if (!p.plat_ok) {
        const b = kit.button(!p.version_ok ? '版本过低' : p.platform_ok === false ? '当前平台不支持' : '当前前端不支持', { size: 'sm', disabled: true });
        if (p.plat_reason) b.title = p.plat_reason;
        foot.appendChild(b);
    } else if (p.has_update) {
        foot.appendChild(kit.button('更新', {
            size: 'sm', variant: 'primary',
            onClick: () => startInstall(p, 'update'),
        }));
    } else if (!installed) {
        const b = kit.button(p._checking_install ? '正在核实…' : '安装', {
            size: 'sm',
            variant: p._checking_install ? undefined : 'primary',
            disabled: !!p._checking_install,
            onClick: () => startInstall(p),
        });
        foot.appendChild(b);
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

/* ── 筛选抽屉（左侧） ───────────────────────────────────── */

const filterBackdrop = el('div', 'mk-backdrop mk-fbackdrop');
const filterDrawer = el('aside', 'mk-fdrawer');
filterDrawer.setAttribute('role', 'dialog');
filterDrawer.setAttribute('aria-modal', 'true');
filterDrawer.setAttribute('aria-label', '筛选');
document.body.append(filterBackdrop, filterDrawer);
filterBackdrop.addEventListener('click', () => closeFilterDrawer());

/* 出现次数太少的标签不进筛选列表（真实数据 631 种里 562 种只出现 1~2 次） */
const MIN_TAG_COUNT = 3;

function allTagKeys() {
    return Object.keys((state && state.tag_counts) || {});
}

function visibleTagKeys() {
    const counts = (state && state.tag_counts) || {};
    return Object.keys(counts)
        .filter((t) => (counts[t] || 0) >= MIN_TAG_COUNT)
        .sort((a, b) => (counts[b] || 0) - (counts[a] || 0));
}

/* 勾选状态（默认全选）：未开启过滤时视为全选；开启后勾选集即 active_*（全集含被隐藏的长尾标签） */
function filterSelectedTags() {
    if (!state) return new Set();
    const allTags = allTagKeys();
    if (!state.tags_filtered && !(state.active_tags || []).length) return new Set(allTags);
    const active = new Set(state.active_tags || []);
    return new Set(allTags.filter((t) => active.has(t)));
}

function filterSelectedSources() {
    if (!state) return new Set();
    const allSources = Object.keys(state.source_counts || {});
    if (state.source_filter) return new Set([state.source_filter]);
    if (!state.sources_filtered && !(state.active_sources || []).length) return new Set(allSources);
    const active = new Set(state.active_sources || []);
    return new Set(allSources.filter((s) => active.has(s)));
}

function applyTagSelection(allKeys, selected, filterKind) {
    if (filterKind === 'tag') {
        if (selected.size === allKeys.length) setView({ active_tags: [], tags_filtered: false });
        else setView({ active_tags: allKeys.filter((t) => selected.has(t)), tags_filtered: true });
    } else {
        if (selected.size === allKeys.length) setView({ active_sources: [], sources_filtered: false });
        else setView({ active_sources: allKeys.filter((s) => selected.has(s)), sources_filtered: true });
    }
}

function toggleTagFilter(tag) {
    if (!state) return;
    const allTags = allTagKeys();
    const sel = filterSelectedTags();
    if (sel.has(tag)) sel.delete(tag);
    else sel.add(tag);
    applyTagSelection(allTags, sel, 'tag');
}

function toggleSourceFilter(name) {
    if (!state) return;
    const allSources = Object.keys(state.source_counts || {});
    const sel = filterSelectedSources();
    if (sel.has(name)) sel.delete(name);
    else sel.add(name);
    applyTagSelection(allSources, sel, 'src');
}

function filterOptionRow(kind, key, keyLabel, count, checked, onToggle) {
    const row = el('button', 'mk-fopt' + (checked ? ' on' : ''));
    row.type = 'button';
    row.setAttribute('role', 'checkbox');
    row.setAttribute('aria-checked', String(!!checked));
    row.dataset.key = key;
    row.dataset.group = kind;
    const box = el('span', 'mk-fbox');
    if (checked) box.appendChild(icon('check', 10, '--switch-knob', '#ffffff'));
    row.appendChild(box);
    row.appendChild(el('span', 'mk-fname', keyLabel));
    row.appendChild(el('span', 'mk-fnum', String(count || 0)));
    row.addEventListener('click', onToggle);
    return row;
}

function filterGroupNode(title, kind, keys, counts, selected) {
    const sec = el('section', 'mk-fsec');
    const head = el('div', 'mk-fhead');
    head.appendChild(el('span', 'mk-ftitle', title));
    const onCount = keys.filter((k) => selected.has(k)).length;
    head.appendChild(el('span', 'mk-fcount', onCount + '/' + keys.length));
    const allOn = onCount === keys.length;
    const allBtn = el('button', 'mk-flink', allOn ? '取消全选' : '全选');
    allBtn.type = 'button';
    allBtn.dataset.key = '__all__';
    allBtn.dataset.group = kind;
    allBtn.addEventListener('click', () => {
        if (kind === 'tag') setView({ active_tags: [], tags_filtered: allOn });
        else setView({ active_sources: [], sources_filtered: allOn });
    });
    head.appendChild(allBtn);
    sec.appendChild(head);

    for (const key of keys) {
        sec.appendChild(filterOptionRow(kind, key, key, counts[key], selected.has(key), () => {
            if (kind === 'tag') toggleTagFilter(key);
            else toggleSourceFilter(key);
        }));
    }
    return sec;
}

let filterDrawerSig = '';

function filterDrawerViewSig() {
    if (!state) return '';
    return JSON.stringify([
        state.tab || '',
        state.filter || 'featured',
        state.query || '',
        state.active_tags || [],
        state.tags_filtered ? 1 : 0,
        state.source_filter || '',
        state.active_sources || [],
        state.sources_filtered ? 1 : 0,
        state.matched_total != null ? state.matched_total : -1,
        state.tag_counts || {},
        state.source_counts || {},
    ]);
}

function renderFilterDrawer(force) {
    if (!state) return;
    const sig = filterDrawerViewSig();
    if (!force && sig === filterDrawerSig && filterDrawer.childNodes.length) return;
    filterDrawerSig = sig;

    const ae = document.activeElement;
    const focusKey = (ae && ae.dataset && ae.dataset.key) || '';
    const focusGroup = (ae && ae.dataset && ae.dataset.group) || '';
    const prevBody = filterDrawer.querySelector('.mk-fdbody');
    const prevScroll = prevBody ? prevBody.scrollTop : 0;

    filterDrawer.textContent = '';

    const head = el('div', 'mk-fdhead');
    head.appendChild(el('span', 'mk-fdtitle', '筛选'));
    head.appendChild(kit.button('重置', { size: 'sm', variant: 'ghost', onClick: () => clearFilters() }));
    head.appendChild(iconBtn('close', '关闭筛选', () => closeFilterDrawer()));
    filterDrawer.appendChild(head);

    const body = el('div', 'mk-fdbody');
    const sourceCounts = state.source_counts || {};
    const tagCounts = state.tag_counts || {};
    const srcKeys = Object.keys(sourceCounts).sort((a, b) => (sourceCounts[b] || 0) - (sourceCounts[a] || 0));
    const tagKeys = visibleTagKeys();
    if (srcKeys.length) body.appendChild(filterGroupNode('来源', 'src', srcKeys, sourceCounts, filterSelectedSources()));
    if (tagKeys.length) body.appendChild(filterGroupNode('类型', 'tag', tagKeys, tagCounts, filterSelectedTags()));
    if (!srcKeys.length && !tagKeys.length) body.appendChild(el('div', 'mk-sub', '当前没有可筛选的来源或类型'));
    filterDrawer.appendChild(body);

    const foot = el('div', 'mk-fdfoot');
    const total = state.matched_total != null ? state.matched_total : 0;
    foot.appendChild(kit.button('查看 ' + total + ' 个结果', {
        size: 'sm', variant: 'primary',
        onClick: () => closeFilterDrawer(),
    }));
    filterDrawer.appendChild(foot);
    if (prevScroll > 0) body.scrollTop = prevScroll;

    kit.fitAll(filterDrawer);

    if (focusKey) {
        const nodes = Array.from(filterDrawer.querySelectorAll('.mk-fopt, .mk-flink'));
        for (const node of nodes) {
            if (node.dataset.key === focusKey && node.dataset.group === focusGroup) {
                node.focus();
                break;
            }
        }
    }
}

let filterAnimTimer = null;

function finishFilterAnim() {
    if (filterAnimTimer) { clearTimeout(filterAnimTimer); filterAnimTimer = null; }
    if (!filterDrawer.classList.contains('mk-animating')) return;
    const body = filterDrawer.querySelector('.mk-fdbody');
    const saved = body ? body.scrollTop : 0;
    filterDrawer.classList.remove('mk-animating');
    if (body && saved > 0) body.scrollTop = saved;
}

function openFilterDrawer(focusFirst) {
    if (!state) return;
    filterOpen = true;
    renderFilterDrawer(true);
    void filterDrawer.offsetWidth;
    filterBackdrop.classList.add('open');
    filterDrawer.classList.add('open');
    /* 展开动画（300ms）期间冻结滚动：期间滚轮/滚动条不会干扰动画 */
    filterDrawer.classList.add('mk-animating');
    if (filterAnimTimer) clearTimeout(filterAnimTimer);
    filterAnimTimer = setTimeout(finishFilterAnim, 320);
    app.body.classList.add('mk-locked');
    updateFilterButton();
    if (focusFirst !== false) {
        const first = filterDrawer.querySelector('.mk-fopt');
        if (first) first.focus();
    }
}

function closeFilterDrawer() {
    if (!filterOpen) return;
    filterOpen = false;
    finishFilterAnim();
    filterBackdrop.classList.remove('open');
    filterDrawer.classList.remove('open');
    if (!detailName) app.body.classList.remove('mk-locked');
    updateFilterButton();
    filterBtn.focus();
}

function toggleFilterDrawer() {
    if (filterOpen) closeFilterDrawer();
    else openFilterDrawer(true);
}

function updateFilterButton() {
    if (!state) return;
    let activeCount = 0;
    if (state.tags_filtered) {
        const visible = visibleTagKeys();
        const active = new Set(state.active_tags || []);
        activeCount += Math.max(0, visible.filter((t) => !active.has(t)).length);
    } else if ((state.active_tags || []).length) {
        activeCount += 1;
    }
    if (state.sources_filtered) {
        const allSources = Object.keys(state.source_counts || {});
        activeCount += Math.max(0, allSources.length - (state.active_sources || []).length);
    } else if ((state.active_sources || []).length || state.source_filter) {
        activeCount += 1;
    }
    setBtnLabel(filterBtn, activeCount ? '筛选 (' + activeCount + ')' : '筛选');
    filterBtn.classList.toggle('on', filterOpen || activeCount > 0);
}

function clearFilters() {
    if (!state) return;
    if (app.search) app.search.set('');
    setView({
        query: '',
        active_tags: [],
        tags_filtered: false,
        source_filter: '',
        active_sources: [],
        sources_filtered: false,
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
        // 内嵌安装、更新、打开目录等按钮使用自身的键盘激活行为。
        if (e.target !== card) return;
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
        let cancelBtn = null;
        if (p.cancellable) {
            cancelBtn = kit.button('取消', {
                size: 'sm',
                onClick: (e) => { stopProp(e); call('cancel', { name: p.name }); },
            });
            cancelBtn.classList.add('mk-act');
            foot.appendChild(cancelBtn);
        }
        card.appendChild(foot);

        const progWrap = el('div', 'mk-prog');
        const progBar = el('i');
        if (p.queued) {
            progBar.style.transform = 'scaleX(0)';
        } else if (p.progress != null) progBar.style.transform = 'scaleX(' + clamp01(p.progress) + ')';
        else progBar.className = 'indet';
        progWrap.appendChild(progBar);
        card.appendChild(progWrap);

        card._syncProgress = function (np) {
            if (busyNode) busyNode.textContent = busyLabel(np);
            if (cancelBtn) cancelBtn.style.display = np && np.cancellable ? '' : 'none';
            if (progBar) {
                if (np && np.queued) {
                    progBar.className = '';
                    progBar.style.transform = 'scaleX(0)';
                } else if (np && np.progress != null) {
                    progBar.className = '';
                    progBar.style.transform = 'scaleX(' + clamp01(np.progress) + ')';
                } else {
                    progBar.className = 'indet';
                    progBar.style.transform = '';
                }
            }
        };
    } else if (!p.plat_ok) {
        foot.appendChild(el('span', 'mk-ok off', !p.version_ok ? '版本过低' : p.platform_ok === false ? '当前平台不支持' : '当前前端不支持'));
        const b = kit.button('安装', { size: 'sm', disabled: true });
        if (p.plat_reason) b.title = p.plat_reason;
        b.classList.add('mk-act');
        foot.appendChild(b);
        card.appendChild(foot);
    } else if (p.has_update) {
        foot.appendChild(el('span', 'mk-ok', '可更新'));
        const b = kit.button('更新', {
            size: 'sm', variant: 'primary',
            onClick: (e) => { stopProp(e); startInstall(p, 'update'); },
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
        if (p.frontend_partial) foot.appendChild(el('span', 'mk-ok', '后端可用'));
        const checking = !!p._checking_install;
        const b = kit.button(checking ? '核实中…' : '安装', {
            size: 'sm',
            disabled: checking,
            onClick: (e) => {
                stopProp(e);
                startInstall(p);
            },
        });
        b.classList.add('mk-act');
        foot.appendChild(b);
        card.appendChild(foot);
    }
    return card;
}

// 翻页和图标回填都保留已有卡片及其键盘焦点。只对新建节点重新测量文字。
function syncGrid(grid, plugins) {
    const changed = [];
    let index = 0;
    for (const p of plugins) {
        if (!p) continue;
        const sig = JSON.stringify([
            state.query, p.name, p.display, p.author, p.version, p.downloads, p.description,
            (p.tags || []).slice(0, 2), p.status, p.busy, p.cancellable, p.plat_ok, p.version_ok,
            p.plat_reason, p.frontend_partial, p.frontend_reason, p.has_update, p.installed, p._checking_install, p.initial, p.color,
        ]);
        let card = grid.children[index++];
        if (!card || card._sig !== sig) {
            const node = cardNode(p);
            node._sig = sig;
            node._icon = p.icon;
            if (card) grid.replaceChild(node, card);
            else grid.appendChild(node);
            card = node;
            changed.push(card);
        } else {
            if (card._icon !== p.icon) {
                card.querySelector('.mk-ic').replaceWith(iconNode(p, false));
                card._icon = p.icon;
            }
            if (card._syncProgress) card._syncProgress(p);
        }
        // 多个精选分组可能同时展示同一个插件。
        if (!cardMap.has(p.name)) cardMap.set(p.name, []);
        cardMap.get(p.name).push(card);
    }
    while (grid.children.length > index) grid.lastElementChild.remove();
    for (const node of changed) kit.fitAll(node);
}

function renderBrowseContent() {
    cardMap.clear();
    if (!state) return;
    const q = state.query || '';
    const sections = state.explore || [];
    const pagePlugins = state.plugins || [];
    const total = state.matched_total != null ? state.matched_total : pagePlugins.length;
    const layout = state.filter === 'featured'
        ? (state.has_market_data && sections.length ? JSON.stringify(sections) : '')
        : (total && pagePlugins.length ? 'list' : '');
    const reuse = layout && layout === browseContent._layout;
    browseContent._layout = layout;
    if (!reuse) browseContent.textContent = '';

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
        if (!sections.length) {
            browseContent.appendChild(emptyNode(
                'star', '暂无精选分组', '在「市场源」里添加或刷新市场源。',
                '去市场源', () => switchTab('markets'),
            ));
            return;
        }
        const grids = reuse ? browseContent.querySelectorAll('.mk-grid') : null;
        let index = 0;
        for (const sec of sections) {
            const names = sec.plugins || [];
            if (!names.length) continue;
            const plugins = names.map(name => pluginMap.get(name));
            if (grids) {
                syncGrid(grids[index++], plugins);
                continue;
            }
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
            browseContent.appendChild(grid);
            syncGrid(grid, plugins);
        }
        return;
    }

    if (!total || !pagePlugins.length) {
        if (state.loading && !(state.matched || []).length) {
            browseContent.appendChild(kit.loading('正在加载…'));
            return;
        }
        const dirty = !!(q
            || state.tags_filtered
            || (state.active_tags || []).length
            || state.sources_filtered
            || (state.active_sources || []).length
            || state.source_filter);
        if (dirty) {
            browseContent.appendChild(emptyNode(
                'inbox', '没有匹配的插件', '试试调整搜索词或筛选条件。',
                '清除筛选', clearFilters,
            ));
        } else if (state.has_market_data && state.filter === 'updates') {
            browseContent.appendChild(emptyNode(
                'inbox', '暂无可用更新', '当前市场没有检测到新版本。',
                '查看已安装插件', () => setView({ filter: 'installed' }),
            ));
        } else if (state.has_market_data && ['installed', 'uninstalled'].includes(state.filter)) {
            const installed = state.filter === 'installed';
            browseContent.appendChild(emptyNode(
                'inbox', installed ? '还没有安装插件' : '当前列出的插件均已安装',
                '可以在全部插件中查看详情。', '浏览全部插件', () => setView({ filter: 'all' }),
            ));
        } else {
            browseContent.appendChild(emptyNode(
                'inbox', '暂无可用插件', '在「市场源」里添加或刷新市场源。',
                '去市场源', () => switchTab('markets'),
            ));
        }
        return;
    }
    const grid = reuse ? browseContent.firstElementChild : el('div', 'mk-grid');
    if (reuse) browseContent.lastElementChild.remove(); // 旧分页条
    else browseContent.appendChild(grid);
    syncGrid(grid, pagePlugins);

    const more = el('div', 'mk-pager');
    more.appendChild(el('span', 'mk-pager-text', '已显示 ' + pagePlugins.length + ' / ' + total + ' 个'));
    if (state.has_more) {
        const moreBtn = kit.button('加载更多', { size: 'sm', onClick: () => loadMore() });
        if (loadingMore) moreBtn.disabled = true;
        more.appendChild(moreBtn);
    }
    browseContent.appendChild(more);
}

function onMore(tag) {
    if (app.search) app.search.set('');
    setView({
        query: '',
        filter: 'all',
        active_tags: [tag],
        tags_filtered: true,
        source_filter: '',
        active_sources: [],
        sources_filtered: false,
    });
}

function browseViewSig() {
    if (!state) return '';
    return JSON.stringify([
        state.tab || '',
        state.filter || 'featured',
        state.query || '',
        state.sort || 'default',
        state.active_tags || [],
        state.tags_filtered ? 1 : 0,
        state.source_filter || '',
        state.active_sources || [],
        state.sources_filtered ? 1 : 0,
    ]);
}

function loadMore() {
    if (loadingMore || !state || !state.has_more) return;
    loadingMore = true;
    call('more').then(() => { loadingMore = false; });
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
        segNodes[key].setAttribute('aria-pressed', String(key === f));
    }
    for (const key of Object.keys(segCounts)) {
        const span = segCounts[key];
        const n = countMap[key] || 0;
        span.textContent = String(n);
        if (key === 'updates') span.className = n > 0 ? 'y' : 'n';
    }
    const featured = f === 'featured';
    if (featured && filterOpen) closeFilterDrawer();
    filterBtn.hidden = featured;
    sortBtn.hidden = featured;
    reshuffleBtn.hidden = !featured;
    updateFilterButton();
    setBtnLabel(sortBtn, '排序：' + (SORT_LABELS[state.sort] || '默认排序'));

    /* 筛选/搜索/排序变化时回到顶部；加载更多不重置滚动 */
    const sig = browseViewSig();
    if (browseSig && sig !== browseSig) browseContent.scrollTop = 0;
    if (sig !== browseSig) loadingMore = false;
    browseSig = sig;

    if (filterOpen) renderFilterDrawer();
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
    helpBtn.classList.toggle('open', !!proxyForm.helpOpen);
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
    const node = kit.menu(r.left, r.bottom + 2, modes.map((m) => ({
        label: m.label,
        checked: proxyForm.mode === m.value,
        action: () => onProxyMode(m.value),
    })));
    if (node && node.style) {
        node.classList.add('mk-menu');
        const w = Math.round(r.width);
        node.style.minWidth = w + 'px';
        node.style.width = w + 'px';
    }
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
                onClick: (e) => {
                    stopProp(e);
                    call('retry_record', { index: index }).then((res) => {
                        if (res && res.ok && res.review_required) {
                            openInstallConfirm(res.name, res.review || {}, !!res.review_pending);
                        }
                    });
                },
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
    if (tab !== 'browse' && filterOpen) closeFilterDrawer();
}

function switchTab(tab) {
    if (!state) return;
    applyTab(tab);
    if (app.setTab) app.setTab(tab);
    setView({ tab: tab });
}

function onTabClick(key) {
    submittedQuery = null;
    activeTab = key;
    applyTab(key);
    setView({ tab: key });
}

// 回车时按最新输入定位，不能借用防抖期间上一条查询的结果。
app.search.input.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229 || e.repeat) return;
    if (detailName || installConfirm || filterOpen) return;
    const query = app.search.input.value.trim();
    if (!query) return;
    e.preventDefault();
    submittedQuery = query;
    setView({ query, tab: 'browse' });
});

function showSubmittedResult() {
    if (!submittedQuery || state.query !== submittedQuery || activeTab !== 'browse') return;
    submittedQuery = null;
    if (document.activeElement !== app.search.input || detailName || installConfirm || filterOpen) return;
    const first = browseContent.querySelector('.mk-card');
    if (!first) return;
    first.focus();
    if (state.matched_total === 1) {
        returnToSearch = true;
        openDetail(first.dataset.name);
    }
}

function onSearchInput(value) {
    // Servo 连续键入时，已提交的同值 input 事件可能晚于 Enter 抵达。
    if (submittedQuery === value.trim()) return;
    submittedQuery = null;
    if (value.trim() && activeTab !== 'browse') switchTab('browse');
    if (searchTimer) clearTimeout(searchTimer);
    if (!value) {
        searchTimer = null;
        setView({ query: '' });
        return;
    }
    searchTimer = setTimeout(() => {
        searchTimer = null;
        if (!state) return;
        if ((state.query || '') === value) return;
        setView({ query: value });
    }, 260);
}

function onUpdateAll() {
    if (installConfirm || updateAllBtn.disabled) return;
    updateAllBtn.disabled = true;
    call('update_all').then((res) => {
        updateAllBtn.disabled = false;
        if (!res || !res.ok) return;
        if (res.review_required) openInstallConfirm('', res.review, res.review_pending);
        else toast(res.message, 'ok');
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
        p.queued = !!pl.queued;
    }
    for (const card of cardMap.get(pl.name) || []) {
        if (card._syncProgress) card._syncProgress(p || pl);
    }
    if (detailName === pl.name && drawerProg) drawerProg.sync(p || pl);
}

function applyState() {
    if (!state) return;
    pluginMap = new Map();
    for (const p of state.plugins || []) pluginMap.set(p.name, p);

    const updates = state.update_count || 0;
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

    if (activeTab === 'browse') applyBrowse();
    if (activeTab === 'markets') renderSources();
    if (activeTab === 'proxy') applyProxy();
    if (detailName) renderDrawer();
    showSubmittedResult();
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
drifox.on('install_review', (pl) => {
    if (!pl || !pl.review) return;
    if (!installConfirm) {
        if (pl.silent && pl.name && pl.review.operation === 'install') {
            openInstallConfirm(pl.name, pl.review, false);
        }
        return;
    }
    if (pl.name !== installConfirm.name) {
        if (pl.silent && pl.name && pl.review.operation === 'install') {
            pendingSilentReviews.push({ name: pl.name, review: pl.review });
        }
        return;
    }
    const review = pl.review || {};
    const batch = installConfirm.review.operation === 'update_all';
    if (batch && installConfirm.review.ticket !== review.ticket) return;
    installConfirm.review = review;
    installConfirm.pending = false;
    if (batch && !review.changes.length && !review.skipped.length) return submitUpdateBatch();
    renderInstallConfirm();
});
