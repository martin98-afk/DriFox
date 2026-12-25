/* 项目树：仅列表投影参与排序、折叠和搜索，所有会话操作都用稳定 ID。 */
Object.assign(ICONS, {
    compose: '<path d="M8 2.5H4A2 2 0 0 0 2 4.5V12a2 2 0 0 0 2 2h7.5a2 2 0 0 0 2-2V8M11.5 2l2.5 2.5L8 10.5l-3 .5.5-3z"/>',
    folder: '<path d="M1.6 12.5V4a1 1 0 0 1 1-1H6l1.6 1.8h5.3a1 1 0 0 1 1 1V7M1.6 12.5l1.8-5.2h11.3l-1.8 5.2z"/>',
    folded: '<path d="M1.6 12V4a1 1 0 0 1 1-1H6l1.6 1.8h5.5a1 1 0 0 1 1 1V12a1 1 0 0 1-1 1H2.6a1 1 0 0 1-1-1Z"/>',
    sliders: '<path d="M2 4.5h6m4 0h2M2 11.5h2m4 0h6"/><circle cx="10" cy="4.5" r="2"/><circle cx="6" cy="11.5" r="2"/>',
    pin: '<path d="M9 1.5l5.5 5.6-2.2.5-2.5 2.5-.9 3.2-6.2-6.2 3.2-.9 2.5-2.5zM5.7 10.3l-4 4"/>',
    more: '<path d="M3 8h.1M8 8h.1M13 8h.1" stroke-width="2.4"/>',
    download: '<path d="M8 2v8L5 7m3 3 3-3M2 10v3h12v-3"/>',
    close: '<path d="M3 3l10 10M13 3 3 13"/>',
    team: '<circle cx="6" cy="5" r="2.5"/><path d="M1.5 13a4.5 4 0 0 1 9 0M11 3a2.5 2.5 0 0 1 0 5m1 1q2.5 1 2.5 4"/>',
    hourglass: '<path d="M4 2.5h8M4 13.5h8M5 2.5c0 3 3 3.6 3 5.5s-3 2.5-3 5.5M11 2.5c0 3-3 3.6-3 5.5s3 2.5 3 5.5"/>',
});

const root = document.getElementById('root');
const head = el('div', 'tree-head');
head.setAttribute('data-drifox-titlebar', '');
const host = el('div', 'tree-body');
const foot = el('div', 'tree-foot');
const state = {tab:'history', rows:[], projects:[], preferences:{}};
const expanded = new Map();
const teams = new Set();
const teamKey = row => JSON.stringify([row.project, row.team]);
let prefs = {};
let pendingPrefs = {};
let prefSeq = 0;
// 后台异步归档中的行：先从本地列表隐藏，完成后由 data 事件确认/清掉，
// 超时（失败或丢通知）自动回滚显示。
const archiving = new Set();
let archivingTimer = 0;
// 折叠/展开动画：收起时保留原行做高度收起（exiting），用户展开动作出现的新行
// 做高度展开（expanding，见 expandMotion）；普通新增行（新会话等）只做透明度入场
// （entering），不改几何——高度动画期间状态 patch 重建行会把高度打回 0
// （新会话行「折叠展开才刷出来」）。
let exitingProject = null;
let exitingSection = null;
let exitingRows = [];
let exitTimer = null;
let expandMotion = false;
let drawContext = '';
let query = '';
let contentHits = new Map();
let contentSearchSeq = 0;
let contentSearchTimer = 0;
let appliedQuery = null;
let visualRevision = 0;
let scrollTimer = null;
let stateRowById = new Map();
let stateMemberById = new Map();
// 状态补丁先到、对应行还没进 state.rows（新会话 / 切 tab 瞬间）时暂存，
// 下一次 apply(data) 重建索引后重放，避免 patch 静默丢失。
const pendingState = {rows:{}, members:{}, unreadRows:{}, unreadMembers:{}};
// 快捷切换在单独的列表中进行，退出时还原原树的折叠和滚动位置。
let searchTop = null;
let activeKey = '';
let statusFilter = '';
let contentStatus = '';
let contentRunning = false;
const statusNames = {'':'全部状态', unread:'未读', waiting:'等待回答', running:'运行中', error:'出错'};
const search = kit.search({placeholder:'搜索会话', label:'搜索会话', onInput: value => {
    if (!value && !state.embedded && !statusFilter) {
        closeSearch();
        search.focus();
        return;
    }
    if (searchTop === null) searchTop = host.scrollTop;
    resetSearch(value.trim().toLowerCase());
    const seq = contentSearchSeq;
    if (query.length >= 3 && state.tab !== 'archived') {
        contentStatus = '正在搜索正文…';
        contentSearchTimer = window.setTimeout(() => searchContent(seq), 260);
    }
    host.scrollTop = 0;
    draw();
}});
const projectOverview = control('项目纵览', 'folder', e => menu(e.currentTarget, overviewMenu()));
const closeButton = control('关闭', 'close', () => state.embedded ? closeSearch() : act('close'));
const filterButton = control('按会话状态筛选', 'filter', e => {
    menu(e.currentTarget, Object.entries(statusNames).map(([key,label]) => ({
        label, checked:statusFilter === key, action:() => setStatusFilter(key),
    })));
});
const searchInfo = el('div', 'search-info');
const clearStatus = control('清除状态筛选', null, () => setStatusFilter(''), 'clear-status');
const summary = el('span', 'search-summary');
summary.setAttribute('role', 'status');
searchInfo.append(clearStatus, summary);
searchInfo.hidden = true;
let renderedFootTab = null;
let renderedHintTab = null;
let lastEmbedded = null;
root.append(head, searchInfo, host, foot);
head.append(search, filterButton, projectOverview, closeButton);
head.style.display = 'none';

function setStatusFilter(value) {
    if (!state.embedded && !value && !query) return closeSearch();
    if (searchTop === null) searchTop = host.scrollTop;
    statusFilter = value;
    activeKey = '';
    host.scrollTop = 0;
    draw();
    search.focus();
}

function openSearch() {
    if (searchTop === null) {
        searchTop = host.scrollTop;
        host.scrollTop = 0;
    }
    head.style.display = '';
    draw();
    search.focus();
    search.input.select();
}

function closeSearch() {
    const top = searchTop;
    searchTop = null;
    statusFilter = '';
    resetSearch();
    search.input.blur();
    if (state.embedded) head.style.display = 'none';
    draw();
    if (top !== null) host.scrollTop = top;
}

drifox.on('open-search', openSearch);
search.input.addEventListener('keydown', e => {
    if (e.isComposing || e.keyCode === 229) {
        if (e.key === 'Escape') e.stopImmediatePropagation();
        return;
    }
    if (e.key === 'Escape' && (state.embedded || searchTop !== null)) {
        e.stopImmediatePropagation();
        e.preventDefault();
        closeSearch();
        return;
    }
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || searchTop === null) return;
    const step = e.key === 'ArrowDown' ? 1 : e.key === 'ArrowUp' ? -1 : 0;
    if (!step && e.key !== 'Enter') return;
    const index = list.items.findIndex(item => rowKey(item) === activeKey);
    if (index < 0) return;
    e.preventDefault();
    if (!step) {
        if (!e.repeat) openResult(list.items[index], search);
        return;
    }
    const next = Math.max(0, Math.min(list.items.length - 1, index + step));
    activeKey = rowKey(list.items[next]);
    revealResult(next);
    syncActiveResult();
}, true);

function revealResult(index) {
    const height = rowHeight();
    const top = index * height;
    if (top < host.scrollTop) host.scrollTop = top;
    else if (top + height > host.scrollTop + host.clientHeight) host.scrollTop = top + height - host.clientHeight;
}

function syncActiveResult() {
    const previous = host.querySelector('.key-active');
    if (previous && previous.dataset.key === activeKey) return;
    if (previous) previous.classList.remove('key-active');
    if (!activeKey) return;
    for (const node of host.querySelectorAll('.list-item')) {
        if (node.dataset.key === activeKey) {
            node.classList.add('key-active');
            break;
        }
    }
}

function resetSearch(next = '') {
    if (!next) search.set('');
    query = next;
    activeKey = '';
    contentStatus = '';
    contentHits.clear();
    // 空查询只取消后台任务，避免退出后仍持续扫描历史库。
    if (contentRunning) {
        contentRunning = false;
        drifox.rpc('search_content', {query:''}).catch(() => {});
    }
    ++contentSearchSeq;
    window.clearTimeout(contentSearchTimer);
}

function selectResult(item) {
    const hit = contentHits.get(item.session_id);
    act('select', {session_id:item.id, message_id:hit ? hit.message_id : ''});
}

function openResult(item, anchor) {
    if (item.kind === 'archived' || item.team) chatMenu(anchor, item);
    else selectResult(item);
}

const rowKey = item => item.kind + (item.zone ? ':' + item.zone : '') + ':' + item.id;

async function searchContent(seq, requestId) {
    if (seq !== contentSearchSeq) return;
    contentRunning = true;
    try {
        const result = await drifox.rpc('search_content', requestId ? {request_id:requestId} : {query});
        if (seq !== contentSearchSeq) return;
        if (!result.done) {
            contentSearchTimer = window.setTimeout(() => searchContent(seq, result.request_id), 140);
            return;
        }
        contentHits = new Map(result.results.map(item => [item.session_id, item]));
        contentStatus = result.failed ? '正文搜索失败' : '';
    } catch {
        if (seq !== contentSearchSeq) return;
        contentStatus = '正文搜索失败';
    }
    contentRunning = false;
    draw();
}

const list = kit.list(host, {
    key: rowKey,
    render: renderRow,
    equal: sameTreeItem,
    revision: () => visualRevision,
    virtualThreshold: 100,
    // 虚拟列表/尺寸变化自己 rAF 重排行（不经过 draw）→ 行重排后再同步覆盖层坐标
    onRender: () => scheduleRunStateOverlay(),
});
host.addEventListener('scroll', () => {
    if (slidingRow) stopCaptionSlide(slidingRow);
    host.classList.add('scrolling');
    // 滚动条脚本已监听 document scroll 事件并按 rAF 合并，无需再手动 dispatch
    window.clearTimeout(scrollTimer);
    scrollTimer = window.setTimeout(() => {
        host.classList.remove('scrolling');
        scrollTimer = null;
    }, 700);
    beginRunStateScroll();
}, {passive:true});

function control(label, glyph, action, cls = 'tool') {
    const b = el('button', cls);
    b.type = 'button';
    b.title = label;
    b.setAttribute('aria-label', label);
    if (glyph) b.append(icon(glyph, cls === 'tool' ? 16 : 18));
    if (cls !== 'tool') b.append(el('span', 'caption', label));
    b.onclick = action;
    return b;
}

function projectGlyph(folded) {
    const glyph = el('span', 'folder-glyph' + (folded ? ' folded' : ' open'));
    glyph.setAttribute('aria-hidden', 'true');
    return glyph;
}

function fit(text, cls, fade) {
    const span = el('span', cls, text);
    span.dataset.fit = '';
    span.dataset.query = query;
    // fade：不做二分截断加省略号，交给 CSS 右侧渐隐（hover 时滑动显示全文）
    if (fade) span.dataset.fade = '';
    return span;
}

// 会话/项目标题 hover 滑动：溢出时按超出量平移内层文本展示全文。
// Servo 无合成器，CSS transition 会逐帧整幅重绘；改为 JS 低帧步进（约 12fps），
// 每步只挪一小段，停下时也不持续耗帧。
// 节奏参数：约 36 步走完一趟、每步 80ms（原 22 步 × 70ms 速度过快读不全文字）。
const CAPTION_SLIDE_STEPS = 36;
const CAPTION_SLIDE_INTERVAL_MS = 80;
// 悬停后先静置一小段再滑动：鼠标快速划过列表时不该每行都闪一下（对齐 _ElidedLabel）
const CAPTION_SLIDE_START_DELAY_MS = 300;
let slidingRow = null;
function startCaptionSlide(row) {
    if (slidingRow) stopCaptionSlide(slidingRow);
    if (!state.motion || document.hidden || host.classList.contains('run-state-scrolling')) return;
    slidingRow = row;
    // 先等待悬停意图。快速划过只取消计时器，不读尺寸也不强制布局。
    const slide = {text: null, timer: null};
    row._slide = slide;
    const valid = () => row._slide === slide && row.isConnected && !document.hidden && state.motion;
    slide.timer = window.setTimeout(() => {
        if (!valid()) return stopCaptionSlide(row);
        const box = row.querySelector('.caption');
        const text = row.querySelector('.caption-text');
        if (!box || !text) return stopCaptionSlide(row);
        const overflow = text.scrollWidth - box.clientWidth;
        if (overflow <= 2) return stopCaptionSlide(row);
        slide.text = text;
        const step = Math.max(3, Math.ceil(overflow / CAPTION_SLIDE_STEPS));
        let pos = 0, dir = 1;
        const tick = () => {
            if (!valid() || !text.isConnected) return stopCaptionSlide(row);
            pos = Math.min(overflow, pos + dir * step);
            // 读完一趟回到标题开头，静置指针不再循环触发 Servo 整页重绘。
            if (pos <= 0) return stopCaptionSlide(row);
            text.style.transform = 'translateX(-' + pos + 'px)';
            if (pos === overflow) dir = -1;
            slide.timer = window.setTimeout(tick, pos === overflow ? 480 : CAPTION_SLIDE_INTERVAL_MS);
        };
        tick();
    }, CAPTION_SLIDE_START_DELAY_MS);
}

function stopCaptionSlide(row) {
    const slide = row._slide;
    if (!slide) return;
    if (slidingRow === row) slidingRow = null;
    window.clearTimeout(slide.timer);
    if (slide.text) slide.text.style.transform = '';
    row._slide = null;
}

document.addEventListener('visibilitychange', () => {
    if (document.hidden && slidingRow) stopCaptionSlide(slidingRow);
});

// 会话运行状态标识（参考 Codex）：运行中旋转环 / 等待回答橙点 / 出错红点
function stateBadge(state) {
    if (!state || state === 'idle') return null;
    const kind = state === 'question' ? 'waiting' : state === 'error' ? 'error' : 'running';
    const dot = el('span', 'run-state ' + kind);
    dot.setAttribute('aria-hidden', 'true');
    dot.title = kind === 'waiting' ? '等待回答' : kind === 'error' ? '出错' : '运行中';
    return dot;
}

// 运行状态归类：question→等待回答，error→出错，其他非空（streaming/thinking）→运行中
function stateKind(state) {
    if (!state || state === 'idle') return '';
    if (state === 'question') return 'waiting';
    if (state === 'error') return 'error';
    return 'running';
}

// 项目行状态摘要：按项目聚合其下会话的运行状态计数（state.rows 原始数据）。
// 团队行按成员各自状态计（成员是独立会话窗口），无成员时退回团队行自身状态；
// 置顶会话也算入所属项目，正在归档的（archiving）不计。
function projectStateCounts() {
    const out = new Map();
    for (const row of state.rows || []) {
        if (row.temp) continue; // 临时会话不属于任何项目
        if (archiving.has(row.id)) continue;
        let bucket = out.get(row.project);
        if (!bucket) {
            bucket = {running:0, waiting:0, error:0};
            out.set(row.project, bucket);
        }
        const members = row.team && row.members && row.members.length ? row.members : null;
        if (members) {
            let counted = 0;
            for (const member of members) {
                const kind = stateKind(member.state);
                if (kind) { bucket[kind] += 1; counted += 1; }
            }
            // 成员状态都为空但团队行自身有状态（如成员列表不含 leader）时按行状态计一次
            if (!counted) {
                const kind = stateKind(row.state);
                if (kind) bucket[kind] += 1;
            }
        } else {
            const kind = stateKind(row.state);
            if (kind) bucket[kind] += 1;
        }
    }
    return out;
}

function stateCountsTitle(item) {
    const parts = [];
    if (item.runCount > 0) parts.push(item.runCount + ' 运行中');
    if (item.waitCount > 0) parts.push(item.waitCount + ' 等待回答');
    if (item.errCount > 0) parts.push(item.errCount + ' 出错');
    return parts.join(' · ');
}

// 项目行状态摘要节点：按 运行→等待→报错 固定顺序显示 符号+数字，0 不显示，全 0 返回 null。
// 用独立类名（不挂 .run-state）：静态小号符号，避免被 Qt 覆盖层按 14px 帧重画。
function projectCountBadge(item) {
    const cells = [['running', item.runCount, '运行中'], ['waiting', item.waitCount, '等待回答'],
        ['error', item.errCount, '出错']];
    if (!cells.some(([, n]) => n > 0)) return null;
    const box = el('span', 'project-state-counts');
    box.title = stateCountsTitle(item);
    for (const [kind, n, label] of cells) {
        if (!(n > 0)) continue;
        const cell = el('span', 'state-count ' + kind);
        cell.title = n + ' 个会话' + label;
        cell.append(el('span', 'state-dot'), el('span', null, String(n)));
        box.append(cell);
    }
    return box;
}

function report(error) {
    kit.toast(error.message || String(error), {tone:'danger'});
}

function sameTreeItem(a, b) {
    if (a === b) return true;
    if (!a || !b) return false;
    let count = 0;
    for (const key in a) {
        count += 1;
        if (!Object.hasOwn(b, key)) return false;
        if (key === 'members') {
            const left = a.members || [];
            const right = b.members || [];
            if (left.length !== right.length || !left.every((m, i) => sameTreeItem(m, right[i]))) return false;
        } else if (!Object.is(a[key], b[key])) return false;
    }
    for (const key in b) {
        count -= 1;
    }
    return count === 0;
}

async function moveChat(item, project) {
    try {
        const result = await drifox.rpc('move', {session_id:item.id, project});
        if (!result.ok) throw new Error('移动会话失败，请刷新后重试');
        const filteredFrom = state.filter === item.project;
        const data = filteredFrom
            ? await drifox.rpc('filter_project', {value:project})
            : await drifox.rpc('data');
        apply(data);
    } catch (e) { report(e); }
}

async function act(method, args = {}, hideRowId = null) {
    try {
        const result = await drifox.rpc(method, args);
        if (!result.ok) throw new Error('操作未生效，请刷新后重试');
        if (method === 'select' && state.embedded && head.style.display !== 'none') closeSearch();
        if (method === 'new_pinned') {
            if (prefs.collapsed.includes('pins')) toggle('collapsed', 'pins');
            host.scrollTop = 0;
        }
        if (hideRowId) {
            archiving.add(hideRowId);
            window.clearTimeout(archivingTimer);
            archivingTimer = window.setTimeout(() => { archiving.clear(); draw(); }, 4000);
            draw();
        }
        if (method !== 'close') apply(await drifox.rpc('data'));
    } catch (e) { report(e); }
}

function projectAction(action, project) {
    return act('project', {action, project});
}

async function copyProjectPath(project) {
    try {
        const result = await drifox.rpc('project', {action:'copy_path', project});
        if (!result.ok || !result.path) throw new Error('未设置项目目录');
        kit.toast('已复制项目路径：' + result.path, {tone:'ok'});
    } catch (e) { report(e); }
}

function apply(data) {
    // Python 侧按 rev 标记可见数据变化；同一文档生命周期内 rev 单调递增。
    // 同 rev（重复刷新/回显）与更旧 rev（rpc 直接返回与 bridge 事件乱序时迟到）
    // 都整轮跳过——旧快照会把列表顺序/选中态冲回去（新建会话时偶发跳回旧序）。
    if (data && data.rev != null && state.rev != null && data.rev <= state.rev && state.rows) return;
    if (state.tab !== data.tab || state.windowId !== data.windowId || state.filter !== data.filter) {
        resetSearch();
        statusFilter = '';
        searchTop = null;
        if (data.embedded) head.style.display = 'none';
        host.scrollTop = 0;
        callbacks = [];
    }
    Object.assign(state, data);
    host.classList.toggle('motion', !!state.motion);
    if (!state.motion && slidingRow) stopCaptionSlide(slidingRow);
    if (archiving.size) {
        const present = new Set((state.rows || []).map(row => row.id));
        for (const id of Array.from(archiving)) {
            if (!present.has(id)) archiving.delete(id);
        }
    }
    stateRowById = new Map();
    stateMemberById = new Map();
    for (const row of state.rows || []) {
        stateRowById.set(row.id, row);
        for (const member of row.members || []) stateMemberById.set(member.id, member);
    }
    prefs = {pinned:[], folded:[], hidden:[], aliases:{}, sort:'recent', layout:'group', order:[], collapsed:[],
        pinSort:'recent', pinOrder:[], ...state.preferences, ...pendingPrefs};
    const embedded = !!state.embedded;
    if (lastEmbedded !== embedded) {
        lastEmbedded = embedded;
        head.style.display = embedded ? 'none' : '';
        closeButton.title = embedded ? '关闭搜索' : '关闭';
        closeButton.setAttribute('aria-label', closeButton.title);
        projectOverview.style.display = embedded ? 'none' : '';
        // 侧栏嵌入：头部不再作为窗口标题栏拖拽区（否则拖列表会变成拖主窗口）
        if (embedded) head.removeAttribute('data-drifox-titlebar');
        else head.setAttribute('data-drifox-titlebar', '');
    }
    const archive = state.tab === 'archived';
    filterButton.hidden = archive;
    if (renderedHintTab !== state.tab) {
        renderedHintTab = state.tab;
        search.querySelector('.hint').textContent = archive ? '搜索归档' : '搜索会话';
    }
    if (renderedFootTab !== state.tab) {
        foot.textContent = '';
        foot.append(control(archive ? '全部聊天' : '已归档', archive ? 'inbox' : 'archive',
            () => switchTab(archive ? 'history' : 'archived'), 'archive-link'));
        renderedFootTab = state.tab;
    }
    draw();
    flushPendingState();
}

function switchTab(tab) {
    drifox.rpc('switch_tab', {tab}).then(apply).catch(report);
}

function filterProject(value) {
    drifox.rpc('filter_project', {value}).then(apply).catch(report);
}

function change(values) {
    Object.assign(prefs, values);
    Object.assign(pendingPrefs, values);
    if ('layout' in values) {
        host.scrollTop = 0;
    }
    draw();
    const seq = ++prefSeq;
    drifox.rpc('preferences', {values:prefs}).then(result => {
        if (!result.ok) report('侧栏偏好未能保存');
        if (seq === prefSeq) { pendingPrefs = {}; prefSeq = 0; }
    }).catch(e => {
        report(e);
        if (seq === prefSeq) { pendingPrefs = {}; prefSeq = 0; }
    });
}

function toggle(key, value) {
    const items = new Set(prefs[key]);
    const added = !items.delete(value);
    if (added) items.add(value);
    const values = {[key]:Array.from(items)};
    // 项目顺序由 prefs.order 决定：置顶时直接挪到最前
    if (key === 'pinned' && added) {
        values.order = [value, ...(prefs.order || []).filter(p => p !== value)];
    }
    change(values);
}

function nameOf(project) {
    return Object.hasOwn(prefs.aliases, project) ? prefs.aliases[project] : project;
}

function matches(...fields) {
    return fields.some(field => field && field.toLowerCase().includes(query));
}

// 搜索结果按会话去重，团队成员可独立进入。标题优先，同一档保留原始时间顺序。
function searchRows() {
    const filtered = state.filter !== state.filterAll;
    const archive = state.tab === 'archived';
    const results = [];
    const seen = new Set();
    function add(row, parent) {
        if (statusFilter && !(statusFilter === 'unread' ? row.unread : stateKind(row.state) === statusFilter)) return;
        const project = parent.project;
        const name = parent.temp ? '临时会话' : nameOf(project);
        const member = row !== parent;
        const title = member ? row.name : row.title;
        const hit = contentHits.get(row.session_id);
        const desc = hit?.snippet || (member ? row.title : row.desc) || '';
        const text = title.toLowerCase();
        let rank = 0;
        if (query && text !== query) {
            if (text.startsWith(query)) rank = 1;
            else if (text.includes(query)) rank = 2;
            else if (hit || matches(desc, parent.branch)) rank = 3;
            else if (matches(project, name, parent.title)) rank = 4;
            else return;
        }
        if (seen.has(row.id)) return;
        seen.add(row.id);
        // 正文片段最多有 80 字前缀；窄侧栏优先露出实际匹配位置。
        const snippet = desc.replace(/\s+/g, ' ');
        const offset = query ? snippet.toLowerCase().indexOf(query) : -1;
        const preview = offset > 6 ? '…' + snippet.slice(offset - 5) : snippet;
        const context = [name, member ? parent.title : parent.branch].filter(Boolean).join(' · ');
        const detail = hit || offset >= 0 ? [preview, context] : [context, preview];
        results.push({...row, title, desc, project, rank, detail:detail.filter(Boolean).join(' · '),
            kind:archive ? 'archived' : member ? 'member' : 'history', flat:true, zone:'search'});
    }
    for (const row of state.rows) {
        if (archiving.has(row.id)) continue;
        if (filtered ? row.project !== state.filter : !archive && prefs.hidden.includes(row.project)) continue;
        if (row.team && row.members.length) {
            for (const member of row.members) add(member, row);
        } else add(row, row);
    }
    if (query) results.sort((a,b) => a.rank - b.rank);
    if (!results.some(item => rowKey(item) === activeKey)) activeKey = results.length ? rowKey(results[0]) : '';
    clearStatus.hidden = !statusFilter;
    clearStatus.firstChild.textContent = statusFilter ? statusNames[statusFilter] + ' ×' : '';
    filterButton.classList.toggle('filtered', !!statusFilter);
    const scope = filtered ? nameOf(state.filter) : query || statusFilter ? '' : archive ? '已归档' : '最近';
    const hint = results.length ? contentStatus || '↑↓ 选择  ↵ ' + (archive ? '操作' : '打开') : '';
    summary.textContent = [scope, results.length + ' 条', hint].filter(Boolean).join(' · ');
    if (!results.length) {
        const short = query && query.length < 3 && !archive;
        const message = short ? '输入至少 3 个字符可搜索正文' : '没有匹配的会话';
        results.push({id:'empty', kind:'empty', title:contentStatus || message});
    }
    return results;
}

function pushChatRows(result, rows) {
    for (const row of rows) {
        const opened = !!row.team && teams.has(teamKey(row));
        result.push({...row, kind:'history', unread:!!row.unread, opened, selected:row.selected && !opened});
        if (!opened) continue;
        for (const member of row.members) {
            result.push({...member, kind:'member', project:row.project, desc:member.title, title:member.name,
                state:member.state || '', unread:!!member.unread, zone:row.zone || ''});
        }
    }
}

const RECENT_LIMIT = 10;  // 最近分组默认显示条数
const RECENT_STEP = 10;  // 每次「展开更多」追加条数
let recentLimit = RECENT_LIMIT;

function sectionLabel(id, title, folded, extra) {
    return {id, kind:'label', title, section:true, folded, ...extra};
}

// 最近分组：按最后用户发言时间倒序（state.rows 顺序）取前 N 条，方便追踪刚聊过的会话；
// 临时会话（不落盘、不属于任何项目）排最前，只进本分组。默认显示 10 条，
// 超出部分由「展开更多」逐页追加。
function recentChatRows(rows) {
    const out = [];
    // 置顶区已展示的会话不再占用最近名额；折叠置顶区时仍可从最近进入。
    if (!prefs.collapsed.includes('pins')) rows = rows.filter(row => !row.pinned);
    const total = rows.length;
    const limit = Math.max(RECENT_LIMIT, recentLimit);
    const visible = rows.slice(0, limit);
    pushChatRows(out, visible.map(row => ({...row, flat:true, zone:'recent'})));
    if (total > RECENT_LIMIT) {
        out.push({id:'recent', zone:'recent', kind:'more', full: visible.length >= total, remaining:total-visible.length,
                  count: visible.length, step: RECENT_STEP});
    }
    return out;
}

function sortPins(rows) {
    if (prefs.pinSort !== 'manual') return rows;
    const order = new Map(prefs.pinOrder.map((id,i) => [id, i]));
    return rows.sort((a,b) => (order.get(a.id) ?? -1) - (order.get(b.id) ?? -1));
}

// 未发送的草稿只在置顶区提示，不计入历史、归档或搜索结果。
function pinnedChatRows(rows) {
    sortPins(rows);
    const result = [];
    if (state.pinnedDraft && !stateRowById.has(state.pinnedDraft)) {
        result.push({kind:'draft', id:state.pinnedDraft, title:'新建置顶会话'});
    }
    pushChatRows(result, rows.map(row => ({...row, flat:true, zone:'pins'})));
    return result;
}

function mergedRows() {
    const filtered = state.filter !== state.filterAll;
    const projects = filtered
        ? [state.filter]
        : state.projects.filter(p => !prefs.hidden.includes(p));
    const allowed = new Set(projects);
    const pins = [];
    const rest = [];
    const ordered = [];
    const tempRows = [];
    for (const row of state.rows) {
        if (row.temp) {
            // 临时会话不属于任何项目：只在「最近」分组显示（筛选某项目时不显示）
            if (filtered) continue;
            if (archiving.has(row.id)) continue;
            tempRows.push(row);
            continue;
        }
        if (!allowed.has(row.project)) continue;
        if (archiving.has(row.id)) continue;
        ordered.push(row);
        (row.pinned ? pins : rest).push(row);
    }
    if (prefs.sort === 'oldest') rest.reverse();
    if (prefs.sort === 'title') rest.sort((a,b) => a.title.localeCompare(b.title,'zh'));
    const folded = id => prefs.collapsed.includes(id);
    const pinRows = pinnedChatRows(pins);
    const recentRows = recentChatRows([...tempRows, ...ordered]);
    // 合并且按时间浏览时，最近列表下接更早的会话。切换排序或折叠最近后展示完整列表。
    const continuing = !folded('recent') && prefs.sort === 'recent';
    const recentIds = new Set(recentRows.filter(row => row.kind === 'history').map(row => row.id));
    const remaining = continuing ? rest.filter(row => !recentIds.has(row.id)) : rest;
    const restRows = [];
    pushChatRows(restRows, remaining.map(row => ({...row, flat:true})));
    const result = [];
    if (pinRows.length) {
        result.push(sectionLabel('pins', '置顶', folded('pins'), {canSort:pins.length > 1}));
        if (!folded('pins')) result.push(...pinRows);
        else if (exitingSection === 'pins') result.push(...exitingRows);
    }
    result.push(sectionLabel('recent', '最近', folded('recent')));
    if (!folded('recent')) result.push(...recentRows);
    else if (exitingSection === 'recent') result.push(...exitingRows);
    result.push(sectionLabel('projects', continuing ? '更早' : '全部会话', folded('projects'), {filter:state.filter}));
    if (!folded('projects')) {
        result.push(...restRows);
        if (continuing && !remaining.length && recentRows.length) {
            result.push({id:'end', kind:'empty', title:'没有更早的会话'});
        }
    } else if (exitingSection === 'projects') result.push(...exitingRows);
    if (!pinRows.length && !recentRows.length && !restRows.length) {
        result.push({id:'empty', kind:'empty', title: '通过筛选恢复项目，或点击 ＋ 新建会话'});
    }
    return result;
}

function treeRows() {
    if (prefs.layout === 'merged') return mergedRows();
    const filtered = state.filter !== state.filterAll;
    const projects = filtered ? [state.filter] : state.projects.filter(p => !prefs.hidden.includes(p));
    const groups = new Map(projects.map(name => [name, []]));
    const pins = [];
    const allowed = [];
    const tempRows = [];
    for (const row of state.rows) {
        if (row.temp) {
            // 临时会话不属于任何项目：只在「最近」分组显示（筛选某项目时不显示）
            if (filtered) continue;
            if (archiving.has(row.id)) continue;
            tempRows.push(row);
            continue;
        }
        if (!groups.has(row.project)) continue;
        if (archiving.has(row.id)) continue;
        allowed.push(row);
        (row.pinned ? pins : groups.get(row.project)).push(row);
    }
    const orderIndex = new Map((prefs.order || []).map((p,i) => [p,i]));
    projects.sort((a,b) => {
        const ia = orderIndex.has(a) ? orderIndex.get(a) : Infinity;
        const ib = orderIndex.has(b) ? orderIndex.get(b) : Infinity;
        return ia === ib ? 0 : ia - ib;
    });
    // 置顶区：置顶会话在前、置顶项目（含其会话）在后；项目区只放未置顶项目
    const countsByProject = projectStateCounts();
    const pinnedRows = pinnedChatRows(pins);
    for (const project of projects) {
        if (prefs.pinned.includes(project)) {
            pushProjectRows(pinnedRows, project, groups.get(project), countsByProject.get(project));
        }
    }
    const recentRows = recentChatRows([...tempRows, ...allowed]);
    const projectRows = [];
    for (const project of projects) {
        if (!prefs.pinned.includes(project)) {
            pushProjectRows(projectRows, project, groups.get(project), countsByProject.get(project));
        }
    }
    const folded = id => prefs.collapsed.includes(id);
    const result = [];
    if (pinnedRows.length) {
        result.push(sectionLabel('pins', '置顶', folded('pins'), {canSort:pins.length > 1}));
        if (!folded('pins')) result.push(...pinnedRows);
        else if (exitingSection === 'pins') result.push(...exitingRows);
    }
    result.push(sectionLabel('recent', '最近', folded('recent')));
    if (!folded('recent')) result.push(...recentRows);
    else if (exitingSection === 'recent') result.push(...exitingRows);
    result.push(sectionLabel('projects', '项目', folded('projects'), {filter:state.filter}));
    if (!folded('projects')) result.push(...projectRows);
    else if (exitingSection === 'projects') result.push(...exitingRows);
    if (!pinnedRows.length && !recentRows.length && !projectRows.length) {
        result.push({id:'empty', kind:'empty', title: '通过筛选恢复项目，或点击 ＋ 新建项目'});
    }
    return result;
}

function pushProjectRows(result, project, rows, counts) {
    const folded = prefs.folded.includes(project);
    result.push({id:project, kind:'project', folded, title:nameOf(project), pinned:prefs.pinned.includes(project),
        runCount: counts ? counts.running : 0, waitCount: counts ? counts.waiting : 0,
        errCount: counts ? counts.error : 0});
    if (folded) {
        if (exitingProject === project) result.push(...exitingRows);
        return;
    }
    if (prefs.sort === 'oldest') rows.reverse();
    if (prefs.sort === 'title') rows.sort((a,b) => a.title.localeCompare(b.title,'zh'));
    const limit = Math.max(4, expanded.get(project) || 4);
    const full = limit >= rows.length;
    const visible = rows.slice(0, limit);
    const current = rows.find(r => r.selected);
    if (current && !visible.includes(current)) visible[visible.length - 1] = current;
    pushChatRows(result, visible);
    if (rows.length > 4) result.push({id:project, kind:'more', full, count:visible.length,
        remaining:rows.length-visible.length});
}

let rowHeightRevision = -1;
let rowHeightPx = 32;
// 行高只在主题/字号变更（visualRevision 递增）时重算；每次 draw 读 getComputedStyle 会强制样式解析
function rowHeight() {
    const revision = visualRevision * 2 + Number(searchTop !== null);
    if (rowHeightRevision !== revision) {
        rowHeightRevision = revision;
        const font = parseFloat(getComputedStyle(root).fontSize);
        rowHeightPx = searchTop !== null ? Math.max(46, Math.round(font * 3.4)) : Math.max(32, Math.round(font * 1.72));
        host.style.setProperty('--row-height', rowHeightPx + 'px');
    }
    return rowHeightPx;
}

// ── 指针 hover 补偿 ───────────────────────────────
// 点击归档等操作移除行后，Servo 不随 DOM 变更重算 :hover 链：指针下的新行
// 不显示按钮（光标形状也停在旧元素上）。记下最后指针坐标，draw 后按坐标给
// 指针下的行补 .pointer-hover（CSS 与 :hover 同规则）；指针一动即清掉交还 :hover。
let pointerAt = null;
let pointerHoverRow = null;

function clearPointerHover() {
    if (!pointerHoverRow) return;
    pointerHoverRow.classList.remove('pointer-hover');
    pointerHoverRow = null;
}

function syncPointerHover() {
    if (!pointerAt) return;
    const hit = document.elementFromPoint(pointerAt.x, pointerAt.y);
    const row = hit && hit.closest ? hit.closest('.list-item') : null;
    const target = row && host.contains(row) ? row : null;
    if (target === pointerHoverRow && (!target || target.classList.contains('pointer-hover'))) return;
    clearPointerHover();
    if (!target) return;
    pointerHoverRow = target;
    target.classList.add('pointer-hover');
}

document.addEventListener('pointermove', e => {
    pointerAt = {x: e.clientX, y: e.clientY};
    clearPointerHover();
}, {passive: true});
document.addEventListener('pointerdown', e => {
    pointerAt = {x: e.clientX, y: e.clientY};
}, {passive: true});

function draw() {
    if (!prefs.hidden) return;
    const archive = state.tab === 'archived';
    const filtered = state.filter !== state.filterAll;
    const searching = searchTop !== null;
    searchInfo.hidden = !searching;
    if (!searching) filterButton.classList.remove('filtered');
    const activeIndex = searching && activeKey ? list.items.findIndex(item => rowKey(item) === activeKey) : -1;
    const rows = searching ? searchRows() : archive
        ? state.rows.filter(r => !filtered || r.project === state.filter)
            .map(r => ({...r, kind:'archived'}))
        : treeRows();
    if (archive && !searching) {
        rows.unshift({id:'archive', kind:'label', title:'已归档'});
        if (rows.length === 1) rows.push({id:'none', kind:'empty', title:'暂无归档会话'});
    }
    const height = rowHeight();
    // 投影对象复用：与上一轮同 key 且内容深相等的行直接沿用旧对象，让 kit.list 的
    // equal 走引用快路径（a===b），省掉每轮全量深比较与对象分配。
    const prevByKey = new Map();
    for (const it of list.items) prevByKey.set(rowKey(it), it);
    const reused = rows.map(item => {
        const prev = prevByKey.get(rowKey(item));
        return prev && prev.entering == null && prev.exiting == null && sameTreeItem(prev, item) ? prev : item;
    });
    // 展开/新增行做入场：已有行原地不动；切页签/筛选/搜索或首屏不播。
    // 高度展开只给用户折叠/展开动作（expandMotion），普通新增只做透明度淡入。
    const context = [state.tab, searching, query, statusFilter, state.filter, prefs.layout].join('\u0001');
    const animateEnter = state.motion && prevByKey.size > 0 && context === drawContext;
    drawContext = context;
    const expanding = expandMotion;
    expandMotion = false;
    const shown = animateEnter
        ? reused.map(item => (item.entering != null || item.exiting || prevByKey.has(rowKey(item))
            ? item : (expanding ? {...item, entering: true, expanding: true} : {...item, entering: true})))
        : reused;
    list.update(shown, height);
    if (searching) {
        // 异步正文命中或实时状态插入行时，跟随原来选中的会话，避免回车误开别的行。
        const index = shown.findIndex(item => rowKey(item) === activeKey);
        if (index >= 0 && activeIndex >= 0 && activeIndex !== index) revealResult(index);
        syncActiveResult();
    }
    // 高度过渡期间（展开/折叠 expanding/exiting）getBoundingClientRect 是中间帧，
    // 覆盖层若此刻取坐标会停在偏上处：先回退 Web 静态点，过渡结束再重报。
    if (!list.isVirtual() && shown.some(item => item.expanding || item.exiting)) beginRunStateAnimate();
    // 新渲染的节点在 fit() 创建时已带 data-query；只有查询词变化才需要扫全表重写
    if (appliedQuery !== query) {
        appliedQuery = query;
        for (const node of host.querySelectorAll('[data-fit]')) node.dataset.query = query;
        if (searching) scheduleFit(host);
    }
    syncPointerHover();
    scheduleRunStateOverlay();
}

// ── 运行状态圆点：动画交给 Qt 覆盖层播放预渲染帧（见 run_state_overlay.py）──
// Servo 无合成器：Web 内 CSS 动画每帧整幅重绘回读、steps 低频又只有 2.5~5 帧/秒。
// 这里只上报可见圆点的矩形（视口 CSS px = Qt 逻辑 px），动画在 Qt 侧 30fps 播放；
// 首次上报成功后加 html.run-state-overlay，把 Web 侧静态兜底圆点藏掉。
let runStateOverlayActive = false;
let runStateOverlaySig = '';
let runStateOverlayTimer = 0;
let runStateScrollTimer = 0;
let runStateScrollEpoch = 0;
let runStateAnimTimer = 0;
function runStateOverlayState() {
    // 可见范围取滚动容器 host：行被 overflow 裁掉时 getBoundingClientRect 仍会返回
    // host 外的位置，覆盖层是整页透明窗、不受 Web 裁剪，不裁剪就会画到页头/页脚上。
    const nodes = host.querySelectorAll('.run-state.running, .run-state.waiting');
    if (!nodes.length) return {items: []};
    const view = host.getBoundingClientRect();
    const items = [];
    for (const node of nodes) {
        const r = node.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        if (r.bottom <= view.top || r.top >= view.bottom
            || r.right <= view.left || r.left >= view.right) continue;
        items.push({
            kind: node.classList.contains('waiting') ? 'waiting' : 'running',
            x: Math.round(r.left * 100) / 100,
            y: Math.round(r.top * 100) / 100,
            w: Math.round(r.width * 100) / 100,
            h: Math.round(r.height * 100) / 100,
        });
    }
    return {
        items,
        clip: {
            x: Math.round(view.left * 100) / 100,
            y: Math.round(view.top * 100) / 100,
            w: Math.round(view.width * 100) / 100,
            h: Math.round(view.height * 100) / 100,
        },
    };
}
function runStateOverlaySigOf(payload) {
    return payload.items.length ? JSON.stringify(payload) : '[]';
}
// 行高度过渡期间（非虚拟列表的展开/折叠 expanding/exiting）：getBoundingClientRect
// 量到的是过渡中间帧，上报后覆盖层圆点会停在偏上处（动画结束无人重测）。过渡期间
// 回退 Web 静态点并清空覆盖层，动画结束后按最终布局重新上报。
const ROW_ANIM_MS = 260;  // 覆盖 CSS 160/140ms 动画 + 首帧布局延迟余量
function beginRunStateAnimate() {
    host.classList.add('run-state-animating');
    if (runStateOverlaySig !== '[]') {
        runStateOverlaySig = '[]';
        drifox.rpc('run_state_rects', {items: []}).catch(() => { runStateOverlaySig = ''; });
    }
    window.clearTimeout(runStateAnimTimer);
    runStateAnimTimer = window.setTimeout(() => {
        runStateAnimTimer = 0;
        host.classList.remove('run-state-animating');
        runStateOverlaySig = '';
        scheduleRunStateOverlay();
    }, ROW_ANIM_MS);
}
// 滚动期间状态圆点回退到 Web 静态点：Qt 覆盖层靠 JS 上报坐标，RPC 往返追不上
// Servo 的滚动帧（圆点会滑/掉队）；滚动中先让 CSS 静态点随内容走，停手 160ms
// 再上报新坐标并切回覆盖层动画。
function beginRunStateScroll() {
    runStateScrollEpoch += 1;
    if (!host.classList.contains('run-state-scrolling')) {
        host.classList.add('run-state-scrolling');
        if (runStateOverlaySig !== '[]') {
            runStateOverlaySig = '[]';
            drifox.rpc('run_state_rects', {items: []}).catch(() => { runStateOverlaySig = ''; });
        }
    }
    window.clearTimeout(runStateScrollTimer);
    runStateScrollTimer = window.setTimeout(() => {
        runStateScrollTimer = 0;
        endRunStateScroll();
    }, 160);
}
function endRunStateScroll() {
    if (!host.classList.contains('run-state-scrolling')) return;
    if (host.classList.contains('run-state-animating')) {
        // 高度过渡中坐标是中间帧：撤掉滚动标记即可（静态点样式仍由 animating 接管），
        // 由 beginRunStateAnimate 的结束定时器重新上报
        host.classList.remove('run-state-scrolling');
        return;
    }
    const epoch = runStateScrollEpoch;
    const payload = runStateOverlayState();
    if (!payload.items.length && runStateOverlaySig === '[]') {
        host.classList.remove('run-state-scrolling');
        return;
    }
    runStateOverlaySig = runStateOverlaySigOf(payload);
    const finish = () => {
        if (epoch === runStateScrollEpoch) host.classList.remove('run-state-scrolling');
    };
    drifox.rpc('run_state_rects', payload).then(finish).catch(() => {
        runStateOverlaySig = '';
        finish();
    });
}
function scheduleRunStateOverlay() {
    if (runStateOverlayTimer || host.classList.contains('run-state-scrolling')
        || host.classList.contains('run-state-animating')) return;
    runStateOverlayTimer = window.setTimeout(syncRunStateOverlay, 0);
}
function syncRunStateOverlay() {
    runStateOverlayTimer = 0;
    if (host.classList.contains('run-state-scrolling')
        || host.classList.contains('run-state-animating')) return;
    const payload = runStateOverlayState();
    const sig = runStateOverlaySigOf(payload);
    if (sig === runStateOverlaySig) return;
    runStateOverlaySig = sig;
    drifox.rpc('run_state_rects', payload).then(() => {
        if (runStateOverlayActive) return;
        runStateOverlayActive = true;
        document.documentElement.classList.add('run-state-overlay');
    }).catch(() => { runStateOverlaySig = ''; });
}
window.addEventListener('resize', scheduleRunStateOverlay);
// 鼠标移入/移出行时 .chat-actions/.time 显隐会把 .run-state 挤左/回右，不经过
// draw()；仅当悬停行真正变化时重算覆盖层坐标（pointerover 会在子元素间反复
// 冒泡，按 closest 行去重，避免每次移动都 getBoundingClientRect 强制回流）。
let overlayHoverRow = null;
host.addEventListener('pointerover', e => {
    const row = e.target && e.target.closest ? e.target.closest('.list-item') : null;
    if (row === overlayHoverRow) return;
    overlayHoverRow = row;
    scheduleRunStateOverlay();
}, {passive:true});
host.addEventListener('pointerleave', () => {
    pointerAt = null;
    clearPointerHover();
    if (overlayHoverRow === null) return;
    overlayHoverRow = null;
    scheduleRunStateOverlay();
}, {passive:true});
// 宿主（HistoryPage.showEvent）重新可见时调用：覆盖层可能在隐藏期丢过坐标，
// 而普通同步会被 runStateOverlaySig 短路拦下，这里清 sig 强制重报一次。
window.__drifoxResyncRunState = function () {
    runStateOverlaySig = '';
    if (!host.classList.contains('run-state-scrolling')) scheduleRunStateOverlay();
};

const formatMeta = meta => (meta || '').replace('分钟前','分').replace('小时前','时').replace('天前','天');

// 行结构键：这些字段变化会改变 DOM 结构（图标/按钮/类名），需整行重建；
// 其余字段（title/meta/state/selected/opened/members 数量）走增量更新。
function rowShape(item) {
    if (item.kind === 'member') return ['member', item.id, item.project || '', item.name || ''].join('|');
    return ['chat', item.kind, item.id, item.team || '', item.path || '', item.flat ? 1 : 0,
        item.pinned ? 1 : 0, item.project || '', item.temp ? 1 : 0].join('|');
}

function setUnread(b, parts, item) {
    const want = !!item.unread;
    if (parts.unread === want) return;
    parts.unread = want;
    if (parts.side) parts.side.classList.toggle('has-unread', want);
    if (parts.unreadDot) { parts.unreadDot.remove(); parts.unreadDot = null; }
    if (!want) return;
    const dot = el('span', 'unread-dot');
    dot.title = '未读';
    dot.setAttribute('aria-hidden', 'true');
    if (parts.side) parts.side.insertBefore(dot, parts.time);
    else if (parts.caption) b.insertBefore(dot, parts.caption);
    else b.append(dot);
    parts.unreadDot = dot;
}

function setRowState(node, b, parts, item) {
    if (parts.state !== item.state) {
        parts.state = item.state;
        if (parts.stateBadge) { parts.stateBadge.remove(); parts.stateBadge = null; }
        const badge = stateBadge(item.state);
        if (badge) {
            if (parts.side) parts.side.insertBefore(badge, parts.time);
            else b.append(badge);
            parts.stateBadge = badge;
        }
        // 运行中（有状态徽标）不显示右侧时间
        if (parts.side) {
            parts.side.classList.toggle('has-state', !!badge);
            parts.side.classList.toggle('state-error', item.state === 'error');
        }
    }
    const selected = !!item.selected;
    if (parts.selected !== selected) {
        parts.selected = selected;
        node.classList.toggle('current', selected);
        if (selected) b.setAttribute('aria-current', 'true');
        else b.removeAttribute('aria-current');
    }
    setUnread(b, parts, item);
}

function updateRow(node, item) {
    const parts = node._parts;
    if (!parts) return false;
    const b = parts.b;
    if (parts.kind === 'member') {
        const tip = [item.name, item.desc].filter(Boolean).join(' · ');
        if (b.title !== tip) b.title = tip;
        setRowState(node, b, parts, item);
        return true;
    }
    if (parts.detail && parts.detail.dataset.full !== item.detail) {
        parts.detail.textContent = item.detail;
        parts.detail.dataset.full = item.detail;
    }
    if (parts.title !== item.title) {
        b.setAttribute('aria-label', item.title);
        parts.title = item.title;
        parts.captionText.textContent = item.title;
        parts.captionText.dataset.full = item.title;
        parts.captionText._fitSig = '';
        if (node._slide) stopCaptionSlide(node);
    }
    const tip = [item.title, item.project, item.branch, item.desc].filter(Boolean).join(' · ');
    if (b.title !== tip) b.title = tip;
    const meta = formatMeta(item.meta);
    if (parts.time.textContent !== meta) parts.time.textContent = meta;
    setRowState(node, b, parts, item);
    if (item.team) {
        const opened = String(!!item.opened);
        if (b.getAttribute('aria-expanded') !== opened) b.setAttribute('aria-expanded', opened);
        const count = (item.members ? item.members.length : 0) + ' 人';
        if (parts.memberCount && parts.memberCount.textContent !== count) parts.memberCount.textContent = count;
    }
    return true;
}

function renderRow(node, item) {
    const prev = node._item;
    // entering 状态一致（都在进入态或都不是）时走增量更新：状态 patch 不重建正在
    // 淡入的行（重建会重播动画），只在 entering 翻转时全量重绘换 class。
    if (prev && node._parts && !item.exiting && !prev.exiting &&
        !!item.entering === !!prev.entering &&
        prev.kind === item.kind && rowShape(prev) === rowShape(item) && updateRow(node, item)) {
        return;
    }
    node.textContent = '';
    node._parts = null;
    node.oncontextmenu = null;
    node.onpointerdown = null;
    node.onmouseenter = null;
    node.onmouseleave = null;
    if (node._slide) stopCaptionSlide(node);
    delete node.dataset.project;
    delete node.dataset.pinId;
    node.className = 'list-item ' + (node.classList.contains('virtual') ? 'virtual ' : '') + item.kind +
        (item.entering ? ' entering' : '') + (item.expanding ? ' expanding' : '') +
        (item.exiting ? ' exiting' : '') + (item.zone === 'search' && rowKey(item) === activeKey ? ' key-active' : '');
    if (item.kind === 'label') {
        if (item.section) {
            const b = control(item.title, null, () => toggleSectionFold(item.id), 'section-toggle');
            b.setAttribute('aria-expanded', String(!item.folded));
            // 折叠箭头用 CSS 边框绘制（不用 SVG）：Servo 下 SVG 旋转/重绘偶发丢帧显示空白
            b.prepend(el('span', 'section-caret'));
            node.append(b);
        } else {
            node.append(el('span','grow',item.title));
        }
        if (item.id === 'pins') {
            if (item.canSort) {
                const actions = el('div', 'label-actions');
                actions.append(control('置顶排序', 'sliders', e => pinSortMenu(e.currentTarget)));
                node.append(actions);
            }
            node.append(control('新建置顶会话', 'compose', () => act('new_pinned')));
        } else if (item.id === 'recent') {
            const actions = el('div', 'label-actions');
            actions.append(control('最近会话选项','more',e => newMenu(e.currentTarget)),
                control('新建会话','compose',() => act('new_session')));
            node.append(actions);
        } else if (item.id === 'projects') {
            if (state.filter !== state.filterAll) {
                const reset = control(nameOf(state.filter), 'close', () => filterProject(state.filterAll), 'reset-filter');
                reset.title = '当前项目：' + nameOf(state.filter) + ' · 点击显示全部项目';
                reset.setAttribute('aria-label', reset.title);
                node.append(reset);
            }
            const actions = el('div', 'label-actions');
            actions.append(control('筛选与整理项目','sliders', e => settingsMenu(e.currentTarget)),
                prefs.layout === 'merged'
                    ? control('新建会话','plus',() => act('new_session'))
                    : control('新建项目','plus',() => projectAction('pick_folder')));
            node.append(actions);
        }
    } else if (item.kind === 'draft') {
        node.classList.add('current');
        node.append(control('取消草稿置顶','pin',() => act('cancel_draft_pin',{session_id:item.id})),
            el('span','grow','新对话'), el('span','draft-note','草稿'));
        node.title = '发送首条消息后自动置顶，点击图钉可取消';
    } else if (item.kind === 'empty') {
        node.append(el('span','empty-message',item.title));
    } else if (item.kind === 'more') {
        const label = item.full ? '收起显示' : '展开更多 · 还剩 ' + item.remaining + ' 条';
        node.append(control(label, null, () => {
            if (item.zone === 'recent') {
                recentLimit = item.full ? RECENT_LIMIT : item.count + (item.step || RECENT_STEP);
            } else if (item.full) expanded.delete(item.id);
            else expanded.set(item.id, item.count + 4);
            expandMotion = !item.full;
            draw();
        },'indent'));
    } else if (item.kind === 'project') {
        const p = item.id;
        const b = control(item.title,null,() => {
            toggleProjectFold(p);
        },'project-name');
        b.prepend(projectGlyph(item.folded));
        const countsTitle = stateCountsTitle(item);
        b.title = countsTitle ? p + ' · ' + countsTitle : p;
        // 项目标题与会话标题同款：右侧渐隐 + hover 来回滑动（不截断加省略号）
        const caption = b.querySelector('.caption');
        if (caption) {
            caption.textContent = '';
            caption.append(fit(item.title, 'caption-text', true));
        }
        b.setAttribute('aria-expanded',String(!item.folded));
        const more = control('更多项目操作','more',e => projectMenu(e.currentTarget,p));
        node.append(b);
        const summary = projectCountBadge(item);
        if (summary) node.append(summary);
        if (item.pinned) {
            const pin = control('取消置顶','pin',e => { e.stopPropagation(); toggle('pinned',p); });
            pin.classList.add('pin-toggle');
            node.append(pin);
        }
        node.append(more,control('新建会话','compose',() => act('new_session',{project:p})));
        node.onmouseenter = () => startCaptionSlide(node);
        node.onmouseleave = () => stopCaptionSlide(node);
        node.oncontextmenu = e => {e.preventDefault(); e.stopPropagation(); projectMenu({x:e.clientX, y:e.clientY}, p);};
        // 整行可拖拽重排（工具按钮除外），位移超过阈值才进入拖拽，否则仍是点击折叠
        node.dataset.project = p;
        node.onpointerdown = e => beginProjectDrag(e, p);
    } else if (item.kind === 'member' && item.zone !== 'search') {
        const b = control(item.name,null,() => {
            selectResult(item);
        },'member-row');
        b.title = [item.name,item.desc,item.session_id ? '' : '无历史会话，点击恢复团队并进入该成员'].filter(Boolean).join(' · ');
        b.lastChild.dataset.fit = '';
        b.lastChild.dataset.query = query;
        const memberState = stateBadge(item.state);
        if (memberState) b.insertBefore(memberState, b.querySelector('.caption'));
        if (item.selected) {
            node.classList.add('current');
            b.setAttribute('aria-current','true');
        }
        node.append(b);
        node._parts = {kind:'member', b, caption: b.querySelector('.caption'),
            stateBadge: memberState, state: item.state, selected: !!item.selected,
            unread: false, unreadDot: null};
        setUnread(b, node._parts, item);
    } else {
        renderChat(node,item);
    }
}

// 折叠/展开动画：收起时先把即将消失的行以 exiting 状态留在列表里播高度收起，
// 160ms 后再真正移除；展开（或新增）的行在 draw 里标 entering 播高度展开。
function collectExitingRows(startIndex, stop) {
    // 虚拟行不支持高度过渡，立即移除，避免折叠时停顿一整个动画时长。
    if (!state.motion || list.isVirtual()) return [];
    const rows = [];
    for (let i = startIndex; i < list.items.length; i += 1) {
        const row = list.items[i];
        if (stop(row)) break;
        rows.push({...row, entering: false, exiting: true});
    }
    return rows;
}

function startExitTimer() {
    if (exitTimer) window.clearTimeout(exitTimer);
    exitTimer = window.setTimeout(() => {
        exitingProject = null;
        exitingSection = null;
        exitingRows = [];
        exitTimer = null;
        draw();
    }, 160);
}

function toggleProjectFold(project) {
    if (exitTimer) { window.clearTimeout(exitTimer); exitTimer = null; }
    const isFolded = prefs.folded.includes(project);
    if (!isFolded) {
        const idx = list.items.findIndex(row => row.kind === 'project' && row.id === project);
        exitingSection = null;
        exitingRows = idx < 0 ? [] : collectExitingRows(idx + 1,
            row => row.kind === 'project' || row.kind === 'label');
        exitingProject = exitingRows.length ? project : null;
    } else {
        exitingProject = null;
        exitingSection = null;
        exitingRows = [];
        expandMotion = true;
    }
    toggle('folded', project);
    if (exitingProject) startExitTimer();
}

function toggleSectionFold(section) {
    if (exitTimer) { window.clearTimeout(exitTimer); exitTimer = null; }
    const isFolded = prefs.collapsed.includes(section);
    if (!isFolded) {
        const idx = list.items.findIndex(row => row.kind === 'label' && row.id === section);
        exitingProject = null;
        exitingRows = idx < 0 ? [] : collectExitingRows(idx + 1, row => row.kind === 'label');
        exitingSection = exitingRows.length ? section : null;
    } else {
        exitingProject = null;
        exitingSection = null;
        exitingRows = [];
        expandMotion = true;
    }
    toggle('collapsed', section);
    if (exitingSection) startExitTimer();
}

function chatActions(item) {
    const box = el('div', 'chat-actions');
    const add = (label, glyph, action, extra) => {
        const btn = el('button', 'row-action' + (extra ? ' ' + extra : ''));
        btn.type = 'button';
        btn.title = label;
        btn.setAttribute('aria-label', label);
        btn.append(icon(glyph, 15));
        btn.onclick = action;
        box.append(btn);
    };
    // 临时会话不落盘：没有置顶/移动项目等持久化操作，只提供「关闭」（丢弃窗口内存里的临时会话）
    if (item.temp) {
        add('关闭', 'close', () => act('close_temp', {session_id:item.id}, item.id), 'archive-action');
        return box;
    }
    if (item.kind === 'archived') {
        add('恢复会话', 'refresh', () => act('restore', {path:item.path}));
        add('彻底删除', 'trash', () => act('delete_archived', {path:item.path}));
    } else if (item.team) {
        add('恢复团队', 'refresh', () => act('team', {action:'restore', run_id:item.team}));
        add('归档团队', 'archive', () => act('team', {action:'archive', run_id:item.team}, item.id), 'archive-action');
    } else {
        add(item.pinned ? '取消置顶' : '置顶', 'pin',
            () => act('pin', {session_id:item.id, pinned:!item.pinned}));
        // 运行中（chat-side.has-state）只保留置顶按钮，归档按钮隐藏
        add('归档', 'archive', () => act('archive', {session_id:item.id}, item.id), 'archive-action');
    }
    return box;
}

function renderChat(node,item) {
    // 增量更新不重建节点：点击/右键时从 node._item 取最新数据（kit.list 渲染后回写）
    const current = () => node._item || item;
    const member = item.kind === 'member';
    const glyph = item.pinned ? 'pin' : item.team || member ? 'team' : item.temp ? 'hourglass' : null;
    const b = control(item.title, glyph, () => {
        const cur = current();
        if (cur.zone === 'search') return openResult(cur, b);
        if (cur.team) {
            const key = teamKey(cur);
            if (cur.opened) teams.delete(key);
            else teams.add(key);
            draw();
        } else if (cur.kind === 'archived') chatMenu(b, cur);
        else {
            selectResult(cur);
        }
    }, item.pinned || item.path || item.flat ? 'pick' : 'pick indent');
    b.title = [item.title,item.project,item.branch,item.desc].filter(Boolean).join(' · ');
    const caption = el('span', 'caption');
    const captionText = fit(item.title, 'caption-text', true);
    caption.append(captionText);
    let detail = null;
    if (item.zone === 'search') {
        const lines = el('span', 'result-lines');
        detail = fit(item.detail, 'result-detail', true);
        lines.append(caption, detail);
        b.replaceChild(lines, b.lastChild);
    } else b.replaceChild(caption, b.lastChild);
    if (item.selected) {
        node.classList.add('current');
        b.setAttribute('aria-current','true');
    }
    let memberCount = null;
    if (item.team) {
        b.classList.add('team');
        b.setAttribute('aria-expanded', String(item.opened));
        memberCount = el('span','member-count',item.members.length+' 人');
        b.append(memberCount, icon('chevron',12));
    }
    const side = el('div', 'chat-side');
    const runState = stateBadge(item.state);
    const time = el('span', 'time', formatMeta(item.meta));
    if (runState) {
        side.append(runState);
        side.classList.add('has-state');
        if (item.state === 'error') side.classList.add('state-error');
    }
    side.append(time);
    if (!member) side.append(chatActions(item));
    node.append(b, side);
    node._parts = {kind:'chat', b, caption, captionText, detail, side, stateBadge: runState, state: item.state,
        time, title: item.title, selected: !!item.selected, memberCount, unread: false, unreadDot: null};
    setUnread(b, node._parts, item);
    node.onmouseenter = () => startCaptionSlide(node);
    node.onmouseleave = () => stopCaptionSlide(node);
    if (item.zone === 'pins' && !item.exiting) {
        node.dataset.pinId = item.id;
        node.onpointerdown = e => beginProjectDrag(e, item.id, true);
    }
    if (member) return;
    node.oncontextmenu = e => {
        e.preventDefault();
        e.stopPropagation();
        chatMenu({x:e.clientX, y:e.clientY}, current());
    };
}

// ── 项目拖拽排序（类似 Codex：浮动行跟随指针 + 蓝色插入指示线）──
let projectDrag = null;
let suppressClick = false;

function cancelProjectDrag() {
    document.removeEventListener('pointermove', onProjectDragMove);
    document.removeEventListener('pointerup', onProjectDragEnd);
    document.removeEventListener('pointercancel', onProjectDragEnd);
    const drag = projectDrag;
    projectDrag = null;
    if (!drag) return;
    if (drag.ghost) drag.ghost.remove();
    if (drag.indicator) drag.indicator.remove();
    if (drag.node) drag.node.classList.remove('drag-source');
    releaseDragCapture(drag);
}

function releaseDragCapture(drag) {
    if (drag.pointerId == null) return;
    try { drag.node.releasePointerCapture(drag.pointerId); } catch (e) { /* 已释放 */ }
    drag.pointerId = null;
}

function beginProjectDrag(event, project, chat = false) {
    if (event.button !== 0) return;
    // 上一次拖拽没收尾（指针在页面外松开，pointerup 未送达）→ 先清理，否则状态卡死
    if (projectDrag) cancelProjectDrag();
    if (event.target && event.target.closest && event.target.closest('.tool, .chat-side')) return;
    projectDrag = {
        project, chat, node: event.currentTarget, pinned: prefs.pinned.includes(project),
        startX: event.clientX, startY: event.clientY,
        pointerId: event.pointerId == null ? null : event.pointerId,
        active: false, ghost: null, indicator: null, targetIndex: -1,
    };
    document.addEventListener('pointermove', onProjectDragMove);
    document.addEventListener('pointerup', onProjectDragEnd);
    document.addEventListener('pointercancel', onProjectDragEnd);
}

function projectRowNodes({pinned, chat}) {
    if (chat) return Array.from(host.querySelectorAll('[data-pin-id]'));
    return Array.from(host.querySelectorAll('.list-item.project'))
        .filter(node => prefs.pinned.includes(node.dataset.project) === pinned);
}

function activateProjectDrag(drag) {
    drag.active = true;
    // 指针捕获：拖出 webview 边界后仍能收到 pointermove/pointerup，拖拽不会悬空
    if (drag.pointerId != null) {
        try { drag.node.setPointerCapture(drag.pointerId); } catch (e) { /* 不支持则退回 document 监听 */ }
    }
    const rect = drag.node.getBoundingClientRect();
    drag.grabOffset = drag.startY - rect.top;
    const ghost = drag.node.cloneNode(true);
    ghost.classList.add('drag-ghost');
    ghost.style.width = rect.width + 'px';
    ghost.style.height = rect.height + 'px';
    ghost.style.left = rect.left + 'px';
    ghost.style.top = rect.top + 'px';
    document.body.appendChild(ghost);
    drag.ghost = ghost;
    drag.node.classList.add('drag-source');
    const indicator = el('div', 'drag-indicator');
    indicator.append(el('span', 'drag-dot'));
    document.body.appendChild(indicator);
    drag.indicator = indicator;
}

function updateProjectIndicator(drag, clientY) {
    const rows = projectRowNodes(drag);
    if (!rows.length) return;
    let index = rows.length;
    for (let i = 0; i < rows.length; i += 1) {
        const rect = rows[i].getBoundingClientRect();
        if (clientY < rect.top + rect.height / 2) { index = i; break; }
    }
    drag.targetIndex = index;
    const ref = index < rows.length ? rows[index] : rows[rows.length - 1];
    const rect = ref.getBoundingClientRect();
    const y = index < rows.length ? rect.top : rect.bottom;
    const hostRect = host.getBoundingClientRect();
    drag.indicator.style.top = (y - 1) + 'px';
    drag.indicator.style.left = (hostRect.left + 6) + 'px';
    drag.indicator.style.width = Math.max(0, hostRect.width - 12) + 'px';
    drag.indicator.style.display = 'block';
}

function onProjectDragMove(event) {
    const drag = projectDrag;
    if (!drag) return;
    if (!drag.active) {
        if (Math.abs(event.clientY - drag.startY) < 5 && Math.abs(event.clientX - drag.startX) < 5) return;
        activateProjectDrag(drag);
    }
    event.preventDefault();
    if (drag.ghost) drag.ghost.style.top = (event.clientY - drag.grabOffset) + 'px';
    updateProjectIndicator(drag, event.clientY);
}

function onProjectDragEnd(event) {
    document.removeEventListener('pointermove', onProjectDragMove);
    document.removeEventListener('pointerup', onProjectDragEnd);
    document.removeEventListener('pointercancel', onProjectDragEnd);
    const drag = projectDrag;
    projectDrag = null;
    if (!drag || !drag.active) return;
    releaseDragCapture(drag);
    // 拖拽结束后紧跟的 click 不能触发折叠/展开
    suppressClick = true;
    window.setTimeout(() => { suppressClick = false; }, 50);
    if (drag.ghost) drag.ghost.remove();
    if (drag.indicator) drag.indicator.remove();
    drag.node.classList.remove('drag-source');
    if (event.type === 'pointercancel' || drag.targetIndex < 0) return;
    const ids = projectRowNodes(drag).map(node => drag.chat ? node.dataset.pinId : node.dataset.project).filter(Boolean);
    const original = ids.slice();
    const from = ids.indexOf(drag.project);
    if (from < 0) return;
    ids.splice(from, 1);
    let to = drag.targetIndex;
    if (from < to) to -= 1;
    to = Math.max(0, Math.min(ids.length, to));
    if (from === to) return;
    ids.splice(to, 0, drag.project);
    if (drag.chat) {
        // 虚拟滚动或项目筛选下只替换可见槽位，保留其余置顶项的相对位置。
        const visible = new Set(original);
        let cursor = 0;
        const pinOrder = allPinnedIds().map(id => visible.has(id) ? ids[cursor++] : id);
        change({pinSort:'manual', pinOrder});
        return;
    }
    // 只重排同分区；另一分区的相对顺序保持不变
    const rest = (prefs.order || []).filter(p => !ids.includes(p));
    const order = drag.pinned ? [...ids, ...rest] : [...rest, ...ids];
    if (order.join('\n') === (prefs.order || []).join('\n')) return;
    change({order});
}

// 窗口失焦（拖拽中切走）→ 取消拖拽，避免残留状态让后续拖拽全部失效
window.addEventListener('blur', () => { if (projectDrag) cancelProjectDrag(); });

document.addEventListener('click', e => {
    if (!suppressClick) return;
    suppressClick = false;
    e.stopPropagation();
    e.preventDefault();
}, true);

// 操作回调保留在页面。Qt 负责跨越停靠区边界的弹出层、子菜单和键盘导航。
let menuId = 0;
let callbacks = [];
function menu(anchor, items) {
    const point = anchor && typeof anchor.getBoundingClientRect !== 'function';
    const box = point ? anchor : anchor.getBoundingClientRect();
    const x = point ? box.x : box.left;
    const y = point ? box.y : box.bottom;
    const id = ++menuId;
    callbacks = [];
    function describe(item) {
        if (item === '-') return null;
        const {label, icon, checked, danger, children, action} = item;
        if (children) return {label, icon, children: children.map(describe)};
        return {label, icon, checked, danger, index: callbacks.push(action) - 1};
    }
    drifox.rpc('menu', {id, x, y, width:window.innerWidth,
        items:items.map(describe)}).catch(report);
}

drifox.on('menu-choice', ({id,index}) => {
    if (id !== menuId) return;
    const action = callbacks[index];
    callbacks = [];
    if (action) action();
});

function settingsMenu(anchor) {
    const allClosed = state.projects.every(p => prefs.folded.includes(p));
    const sorting = [['recent','最近对话'],['oldest','最早对话'],['title','按标题']];
    menu(anchor,[
        {label:'筛选项目',icon:'folder',children:projectChoices()},
        {label:'排列方式',icon:'layout',children:layoutChoices()},
        {label:'聊天排序方式',icon:'sort',children:sorting.map(([key,label]) =>
            ({label,checked:key===prefs.sort,action:() => change({sort:key})}))},
        ...(prefs.layout === 'merged' ? [] : [{label:allClosed?'展开所有项目':'折叠所有项目',icon:'collapse',
            action:() => change({folded:allClosed?[]:state.projects.slice()})}]),
        ...(prefs.hidden.length ? [{label:'恢复隐藏的项目',icon:'refresh',
            children:prefs.hidden.map(p => ({label:nameOf(p),action:() => toggle('hidden',p)}))}] : []),
        '-',
        {label:'导入项目包…',icon:'download',action:() => projectAction('import_archive')},
        {label:'导入会话 JSON…',icon:'external',action:() => act('import_sessions')},
    ]);
}

function layoutChoices() {
    return [['group','分项目显示'],['merged','合并显示']].map(([key,label]) =>
        ({label,checked:(prefs.layout || 'group')===key,action:() => change({layout:key})}));
}

function allPinnedIds() {
    return sortPins(state.rows.filter(row => row.pinned)).map(row => row.id);
}

function pinSortMenu(anchor) {
    menu(anchor, [
        {label:'手动排序', checked:prefs.pinSort === 'manual',
            action:() => change({pinSort:'manual',pinOrder:allPinnedIds()})},
        {label:'最近更新', checked:prefs.pinSort === 'recent',action:() => change({pinSort:'recent'})},
    ]);
}

function markReadItems(project) {
    const ids = [];
    const scope = project ?? state.filter;
    for (const row of state.rows) {
        if (!row.unread || archiving.has(row.id)) continue;
        if (scope === state.filterAll ? prefs.hidden.includes(row.project) : row.project !== scope) continue;
        for (const entry of [row, ...row.members]) {
            if (entry.unread && entry.session_id) ids.push(entry.session_id);
        }
    }
    return ids.length ? [{label:'全部标为已读',action:() => act('mark_read',{session_ids:ids})},'-'] : [];
}

function newMenu(anchor) {
    menu(anchor,[
        ...markReadItems(),
        {label:'新建置顶会话',icon:'pin',action:() => act('new_pinned')},
        {label:'新建临时会话',icon:'hourglass',action:() => act('new_temp_session')},
    ]);
}

function overviewMenu() {
    return [
        {label:'排列方式',icon:'layout',children:layoutChoices()},'-',
        ...projectChoices(),
    ];
}

function projectChoices() {
    return [{label:'全部项目',checked:state.filter===state.filterAll,
        action:() => filterProject(state.filterAll)},'-', ...state.projects.map(p =>
        ({label:nameOf(p),checked:p===state.filter,action:() => filterProject(p)}))];
}

function projectMenu(anchor,p) {
    const pinned = prefs.pinned.includes(p);
    menu(anchor,[
        {label:pinned?'取消置顶':'置顶',icon:'pin',action:() => toggle('pinned',p)},
        ...markReadItems(p),
        {label:state.filter === p ? '显示全部项目' : '仅看此项目', icon:'filter',
            action:() => filterProject(state.filter === p ? state.filterAll : p)},
        {label:'编辑项目…',icon:'edit',action:() => projectAction('edit',p)},'-',
        {label:state.finder?'在 Finder 中显示':'打开项目目录',icon:'folder',action:() => projectAction('open_folder',p)},
        {label:'复制项目路径',icon:'copy',action:() => copyProjectPath(p)},
        {label:'导出项目包',icon:'external',action:() => projectAction('export_archive',p)},'-',
        {label:'归档聊天…',icon:'archive',action:() => projectAction('archive_chats',p)},'-',
        {label:'删除项目',icon:'trash',danger:true,action:() => projectAction('delete_project',p)},
    ]);
}

function chatMenu(anchor,item) {
    const sid = item.id;
    if (item.temp) {
        // 临时会话不落盘：无置顶/移动/归档，只能关闭（丢弃窗口内存里的会话）
        menu(anchor,[
            {label:'关闭',icon:'close',action:() => act('close_temp',{session_id:sid}, item.id)},
        ]);
    } else if (item.kind === 'archived') {
        menu(anchor,[
            {label:'恢复会话',icon:'refresh',action:() => act('restore',{path:item.path})},'-',
            {label:'彻底删除…',icon:'trash',danger:true,action:() => act('delete_archived',{path:item.path})},
        ]);
    } else if (item.team) {
        menu(anchor,[
            {label:'恢复整个团队',icon:'team',action:() => act('team',{action:'restore',run_id:item.team})},
            '-',
            {label:'归档整个团队',icon:'archive',action:() => act('team',{action:'archive',run_id:item.team}, item.id)},
        ]);
    } else {
        const targets = state.projects.filter(p => p!==item.project);
        menu(anchor,[
            {label:item.pinned?'取消置顶':'置顶',icon:'pin',action:() => act('pin',{session_id:sid,pinned:!item.pinned})},
            {label:'重命名会话…', icon:'edit', action:() => act('rename',{session_id:sid})},
            {label:item.unread?'标记为已读':'标记为未读',
                action:() => act('mark_read',{session_ids:[sid],read:!!item.unread})},
            ...(targets.length ? [{label:'移动到项目',icon:'folder',children:targets.map(p =>
                ({label:nameOf(p),action:() => moveChat(item,p)}))}] : []),'-',
            {label:'归档',icon:'archive',action:() => act('archive',{session_id:sid}, item.id)},
        ]);
    }
}

drifox.on('data',apply);
function hasPendingState() {
    return Object.keys(pendingState.rows).length > 0 || Object.keys(pendingState.members).length > 0
        || Object.keys(pendingState.unreadRows).length > 0 || Object.keys(pendingState.unreadMembers).length > 0;
}
function flushPendingState() {
    if (!hasPendingState()) return;
    const patch = {rows:{...pendingState.rows}, members:{...pendingState.members},
        unreadRows:{...pendingState.unreadRows}, unreadMembers:{...pendingState.unreadMembers}};
    for (const key in pendingState) pendingState[key] = {};
    applyStatePatch(patch);
}
// 运行状态/未读增量：Python 侧只推变化的行/成员。这里只替换受影响投影项，
// kit.list 增量 updateRow 就地改徽标/圆点，不重算 treeRows、不重建 DOM。
function applyStatePatch(payload) {
    if (!payload || state.tab !== 'history') return;
    const rowStates = payload.rows || {};
    const memberStates = payload.members || {};
    const unreadRows = payload.unreadRows || {};
    const unreadMembers = payload.unreadMembers || {};
    for (const id in rowStates) {
        const row = stateRowById.get(id);
        if (!row) { pendingState.rows[id] = rowStates[id]; continue; }
        delete pendingState.rows[id];
        if (row.state !== rowStates[id]) row.state = rowStates[id];
    }
    for (const id in memberStates) {
        const member = stateMemberById.get(id);
        if (!member) { pendingState.members[id] = memberStates[id]; continue; }
        delete pendingState.members[id];
        if (member.state !== memberStates[id]) member.state = memberStates[id];
    }
    for (const id in unreadRows) {
        const row = stateRowById.get(id);
        if (!row) { pendingState.unreadRows[id] = !!unreadRows[id]; continue; }
        delete pendingState.unreadRows[id];
        if (!!row.unread !== !!unreadRows[id]) row.unread = !!unreadRows[id];
    }
    for (const id in unreadMembers) {
        const member = stateMemberById.get(id);
        if (!member) { pendingState.unreadMembers[id] = !!unreadMembers[id]; continue; }
        delete pendingState.unreadMembers[id];
        if (!!member.unread !== !!unreadMembers[id]) member.unread = !!unreadMembers[id];
    }
    // 状态筛选会改变成员集合，普通模式仍只原位更新徽标。
    if (statusFilter) {
        draw();
        return;
    }
    const stateChanged = Object.keys(rowStates).length > 0 || Object.keys(memberStates).length > 0;
    const countsByProject = stateChanged ? projectStateCounts() : null;
    const items = list.items;
    let changed = false;
    const next = items.map(item => {
        if (item.kind === 'project') {
            if (!countsByProject) return item;
            const counts = countsByProject.get(item.id);
            const runCount = counts ? counts.running : 0;
            const waitCount = counts ? counts.waiting : 0;
            const errCount = counts ? counts.error : 0;
            if (runCount === item.runCount && waitCount === item.waitCount && errCount === item.errCount) {
                return item;
            }
            changed = true;
            return {...item, runCount, waitCount, errCount};
        }
        if (item.kind === 'label' || item.kind === 'more' || item.kind === 'empty') {
            return item;
        }
        if (item.kind === 'member') {
            const stateValue = Object.hasOwn(memberStates, item.id) ? memberStates[item.id] : item.state;
            const unread = Object.hasOwn(unreadMembers, item.id) ? !!unreadMembers[item.id] : !!item.unread;
            if (stateValue === item.state && unread === !!item.unread) return item;
            changed = true;
            return {...item, state: stateValue, unread};
        }
        const stateValue = Object.hasOwn(rowStates, item.id) ? rowStates[item.id] : item.state;
        const unread = Object.hasOwn(unreadRows, item.id) ? !!unreadRows[item.id] : !!item.unread;
        if (stateValue === item.state && unread === !!item.unread) return item;
        changed = true;
        return {...item, state: stateValue, unread};
    });
    if (!changed) return;
    list.update(next, rowHeight());
}
drifox.on('state', applyStatePatch);
drifox.on('load-error',message => {
    host.textContent = '';
    host.append(control(message+'，点击重试','refresh',() => drifox.rpc('data').then(apply).catch(report),'retry'));
});
drifox.on('project-panel',open => {
    if (!open) return;
    const rect = host.getBoundingClientRect();
    menu({x:rect.left + 10, y:rect.top + 6}, projectChoices());
});
drifox.on('reveal-project',p => {
    if (searchTop !== null) closeSearch();
    const collapsed = prefs.collapsed || [];
    const openSections = collapsed.filter(v => v !== 'pins' && v !== 'projects');
    if (prefs.folded.includes(p) || prefs.hidden.includes(p) || openSections.length !== collapsed.length) {
        change({folded:prefs.folded.filter(v=>v!==p),hidden:prefs.hidden.filter(v=>v!==p),collapsed:openSections});
    }
    const index = list.items.findIndex(r=>r.kind==='project' && r.id===p);
    if (index<0) return;
    if (list.isVirtual()) list.scrollToIndex(index);
    else host.children[index]?.scrollIntoView({block:'nearest'});
});
document.addEventListener('keydown',e => {
    if (e.key === '/' && !e.isComposing && !e.ctrlKey && !e.metaKey && !e.altKey && e.target!==search.input) {
        e.preventDefault();
        openSearch();
    }
});
function refreshChromeIcons() {
    for (const [button, glyph, size] of [
        [projectOverview, 'folder', 16],
        [closeButton, 'close', 16],
        [filterButton, 'filter', 16],
        [foot.firstElementChild, state.tab === 'archived' ? 'inbox' : 'archive', 18],
    ]) {
        const previous = button?.querySelector('svg');
        if (previous) button.replaceChild(icon(glyph, size), previous);
    }
    const searchIcon = search.querySelector('svg');
    if (searchIcon) searchIcon.setAttribute('stroke', themeColor('--text-secondary', '#b9b3c2'));
}

const theme = window.__applyTheme;
window.__applyTheme = css => {
    theme(css);
    visualRevision += 1;
    // rev 去重会让 apply 短路；换肤/字号变化必须清掉 rev 强制整表重算行高与图标
    state.rev = undefined;
    apply(state);
    refreshChromeIcons();
};
