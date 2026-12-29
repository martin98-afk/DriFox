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
// 每个分区和项目都有自己的进度。相反方向从已显示的进度开始，所有行共享一拍。
const folds = new Map();
let foldFrame = 0;
// 「已归档 / 全部聊天」切换后下一轮 draw 对整个列表做一次高度裁切展开。
let pendingTabExpand = false;
let movingRows = [];
let query = '';
let contentHits = new Map();
// 仅在连续输入时复用大小写转换。按原始行弱引用，关闭搜索即释放，正文命中片段不入缓存。
let searchText = new WeakMap();
let contentSearchSeq = 0;
let contentSearchTimer = 0;
let appliedQuery = null;
let visualRevision = 0;
let scrollTimer = null;
let stateRowById = new Map();
let stateMemberById = new Map();
let selectedRow = null;
const memberOwners = new Map();
const projected = {history:new Map(), member:new Map(), project:new Map()};
let searchIndexPending = false;
const limitedProjects = new Map();
let projectCounts = new Map();
// 状态补丁先到、对应行还没进 state.rows（新会话 / 切 tab 瞬间）时暂存，
// 下一次 apply(data) 重建索引后重放，避免 patch 静默丢失。
const pendingState = {rows:{}, members:{}, unreadRows:{}, unreadMembers:{}};
// 快捷切换在单独的列表中进行，退出时还原原树的折叠和滚动位置。
let searchTop = null;
let treeWasVirtual = false;
let activeKey = '';
let activePosition = -1;

// 方向键连发时沿用上一行的位置。正文命中或状态推送重排行后按稳定键重新定位。
function resultIndex(rows) {
    if (!activeKey) return -1;
    const current = rows[activePosition];
    if (current && rowKey(current) === activeKey) return activePosition;
    return rows.findIndex(item => rowKey(item) === activeKey);
}
let statusFilter = '';
const SEARCH_PENDING = '正在搜索正文…';
const SEARCH_FAILED = '正文搜索失败';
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
    const term = value.trim().toLowerCase();
    // 大小写或首尾空格变化不打断正文搜索，也不把键盘光标送回首行。失败后允许重试。
    if (term && term === query && contentStatus !== SEARCH_FAILED) return;
    resetSearch(term);
    const seq = contentSearchSeq;
    if (query.length >= 3 && state.tab !== 'archived') {
        contentStatus = SEARCH_PENDING;
        contentSearchTimer = window.setTimeout(() => searchContent(seq), 260);
    }
    draw(null, 0);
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
const resultCount = el('span', 'result-count');
const resultContext = el('span', 'result-context');
const resultProgress = el('span', 'result-progress');
resultProgress.setAttribute('aria-hidden', 'true');
resultProgress.append(el('i'));
// 无结果时可见提示在虚拟列表里，状态区同步一份以便辅助技术读出变化。
const emptyStatus = el('span', 'empty-status');
summary.append(resultCount, resultContext, emptyStatus);
const shortcuts = el('span', 'search-shortcuts');
const enterLabel = el('span');
shortcuts.append(el('kbd', null, '↑↓'), '选择', el('kbd', null, '↵'), enterLabel);
searchInfo.append(clearStatus, summary, shortcuts, resultProgress);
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
    cancelDrag();
    clearSelection();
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
    draw(null, top);
}

// 侧栏搜索按钮切换：未打开则打开，已打开则收起（/、Esc 等路径改过状态后仍以当前态为准）。
drifox.on('open-search', () => {
    if (searchTop === null) openSearch();
    else closeSearch();
});
search.input.addEventListener('keydown', e => {
    if (e.isComposing || e.keyCode === 229 || search.classList.contains('composing')) {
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
    let step = e.key === 'ArrowDown' ? 1 : e.key === 'ArrowUp' ? -1 : 0;
    if (e.key === 'PageDown' || e.key === 'PageUp') {
        const rows = Math.max(1, Math.floor(host.clientHeight / rowHeight()));
        step = e.key === 'PageDown' ? rows : -rows;
    }
    if (!step && e.key !== 'Enter') return;
    const index = resultIndex(list.items);
    if (index < 0) return;
    e.preventDefault();
    if (!step) {
        if (!e.repeat) openResult(list.items[index], search);
        return;
    }
    const next = Math.max(0, Math.min(list.items.length - 1, index + step));
    if (next === index) return;
    activePosition = next;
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
    const total = activeKey ? list.items.length : 0;
    const position = total ? activePosition + 1 : 0;
    resultCount.textContent = total > 1 ? position + ' / ' + total : total + ' 条';
    resultProgress.hidden = total < 2;
    resultProgress.firstChild.style.transform = 'scaleX(' + (total ? position / total : 0) + ')';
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
    if (!next) {
        searchText = new WeakMap();
        search.set('');
    }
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

// 点击立即给出一次短反馈。实际选中态只跟随宿主，不提前改 aria-current。
let pressRow = null;
let pressTimer = 0;
function clearPress() {
    if (!pressRow) return;
    window.clearTimeout(pressTimer);
    pressRow.classList.remove('opening');
    pressRow = null;
}

function selectResult(item, node) {
    clearPress();
    if (node && node.isConnected) {
        pressRow = node;
        node.classList.add('opening');
        pressTimer = window.setTimeout(clearPress, 180);
    }
    const hit = contentHits.get(item.session_id);
    act('select', {session_id:item.id, message_id:hit ? hit.message_id : ''});
}

function openResult(item, anchor) {
    if (item.kind === 'archived' || item.team) chatMenu(anchor, item);
    else selectResult(item, anchor === search ? host.querySelector('.key-active') : anchor.closest('.list-item'));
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
        contentStatus = result.failed ? SEARCH_FAILED : '';
    } catch {
        if (seq !== contentSearchSeq) return;
        contentStatus = SEARCH_FAILED;
    }
    contentRunning = false;
    // 每次新查询已清除旧命中。正文没有补充结果时，只需更新提示，不再扫描和投影全部会话。
    if (contentHits.size) return draw();
    const empty = list.items[0]?.kind === 'empty';
    syncContentStatus(!empty);
    if (empty) list.patch(0, emptyResult());
}

const list = kit.list(host, {
    key: rowKey,
    recycleKey: chatRecycleKey,
    render: renderRow,
    equal: sameTreeItem,
    revision: () => visualRevision,
    // 输入时结果数量频繁跨过阈值。搜索始终只挂载可见行，保留视口和可复用的节点。
    // 「最近」默认收起 11 行。已虚拟化时留出两次分页的余量，避免反复销毁视口和焦点。
    virtualThreshold: () => searchTop !== null ? 0 : treeWasVirtual ? 80 : 100,
    // 虚拟列表/尺寸变化自己 rAF 重排行（不经过 draw）→ 行重排后再同步覆盖层坐标
    onRender: () => {
        scheduleResizeColumns();
        scheduleRunStateOverlay();
        if (marked.size) paintSelection();
    },
});
// 回弹不会改变 scrollTop。让覆盖层在整段位移中跟随行内状态点，回位后再测坐标。
let pulling = false;
host.addEventListener('drifox-elastic-start', () => {
    pulling = true;
    clearSessionPreview();
    clearPress();
    if (slidingRow) stopCaptionSlide(slidingRow);
    beginRunStateScroll();
});
host.addEventListener('drifox-elastic-end', () => {
    pulling = false;
    endRunStateScroll();
});
host.addEventListener('scroll', () => {
    clearSessionPreview();
    clearPress();
    if (slidingRow) stopCaptionSlide(slidingRow);
    host.classList.add('scrolling');
    scheduleResizeColumns();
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
// Servo 每次平移都可能重绘页面。按实际经过时间插值，单程最多 36 步，迟到的帧直接跳过。
const CAPTION_SLIDE_STEPS = 36;
// 悬停后先静置一小段再滑动：鼠标快速划过列表时不该每行都闪一下（对齐 _ElidedLabel）
const CAPTION_SLIDE_START_DELAY_MS = 300;
let slidingRow = null;
function startCaptionSlide(row) {
    if (slidingRow) stopCaptionSlide(slidingRow);
    if (!state.motion || document.hidden || host.classList.contains('run-state-scrolling')) return;
    slidingRow = row;
    // 先等待悬停意图。快速划过只取消计时器，不读尺寸也不强制布局。
    const slide = {box: null, text: null, timer: null};
    row._slide = slide;
    const valid = () => row.isConnected && !document.hidden && state.motion;
    slide.timer = window.setTimeout(() => {
        if (row._slide !== slide) return;
        if (!valid()) return stopCaptionSlide(row);
        const box = row.querySelector('.caption');
        const text = row.querySelector('.caption-text');
        if (!box || !text) return stopCaptionSlide(row);
        const overflow = text.scrollWidth - box.clientWidth;
        if (overflow <= 2) return stopCaptionSlide(row);
        slide.box = box;
        slide.text = text;
        const duration = Math.max(300, Math.min(2880, overflow * 24));
        const interval = Math.max(50, Math.ceil(duration / CAPTION_SLIDE_STEPS));
        let start = performance.now(), returning = false, previous = 0;
        const tick = () => {
            if (row._slide !== slide) return;
            if (!valid() || !text.isConnected) return stopCaptionSlide(row);
            const t = Math.max(0, Math.min(1, (performance.now() - start) / duration));
            // 两端轻缓起停，正文保持接近匀速。尺寸只在起步时读取一次。
            const progress = t + t * (1 - t) * (t - 0.5);
            const pos = Math.round(overflow * (returning ? 1 - progress : progress));
            if (returning && !pos) return stopCaptionSlide(row);
            if (pos !== previous) {
                if (!previous) box.dataset.slide = '';
                // 指示线占裁切盒的 1/4，水平行程为自身宽度的三倍。
                box.style.setProperty('--read-position', (300 * pos / overflow) + '%');
                text.style.transform = 'translateX(-' + pos + 'px)';
                previous = pos;
            }
            if (t === 1) {
                returning = true;
                start = performance.now() + 480;
            }
            slide.timer = window.setTimeout(tick, t === 1 ? 480 + interval : interval);
        };
        slide.timer = window.setTimeout(tick, interval);
    }, CAPTION_SLIDE_START_DELAY_MS);
}

function stopCaptionSlide(row) {
    const slide = row._slide;
    if (!slide) return;
    if (slidingRow === row) slidingRow = null;
    window.clearTimeout(slide.timer);
    if (slide.box) {
        slide.box.removeAttribute('data-slide');
        slide.box.style.removeProperty('--read-position');
    }
    if (slide.text) slide.text.style.transform = '';
    row._slide = null;
}

document.addEventListener('visibilitychange', () => {
    if (document.hidden && slidingRow) stopCaptionSlide(slidingRow);
});
function cancelCaptionSlide() {
    if (slidingRow) stopCaptionSlide(slidingRow);
}
window.addEventListener('resize', cancelCaptionSlide);
window.addEventListener('blur', cancelCaptionSlide);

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
function addRowCounts(bucket, row, delta) {
    // 团队成员优先，全部空闲时才采用团队自身状态，避免重复计数。
    let counted = false;
    if (row.team) {
        for (const member of row.members || []) {
            const kind = stateKind(member.state);
            if (kind) { bucket[kind] += delta; counted = true; }
        }
    }
    const kind = !counted && stateKind(row.state);
    if (kind) bucket[kind] += delta;
}

function projectStateCounts() {
    const out = new Map();
    for (const row of state.rows || []) {
        if (row.temp || archiving.has(row.id)) continue;
        let bucket = out.get(row.project);
        if (!bucket) {
            bucket = {running:0, waiting:0, error:0};
            out.set(row.project, bucket);
        }
        addRowCounts(bucket, row, 1);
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
function projectCountBadge(item, box = null) {
    const cells = [['running', item.runCount, '运行中'], ['waiting', item.waitCount, '等待回答'],
        ['error', item.errCount, '出错']];
    if (!cells.some(([, n]) => n > 0)) return null;
    if (!box) box = el('span', 'project-state-counts');
    box.title = stateCountsTitle(item);
    let used = 0;
    for (const [kind, n, label] of cells) {
        if (!(n > 0)) continue;
        let cell = box.children[used++];
        if (!cell) {
            cell = el('span');
            cell.append(el('span', 'state-dot'), el('span'));
            box.append(cell);
        }
        const title = n + ' 个会话' + label;
        if (cell.title === title) continue;
        cell.title = title;
        cell.className = 'state-count ' + kind;
        if (cell.lastChild.textContent !== String(n)) cell.lastChild.textContent = String(n);
    }
    while (box.children.length > used) box.lastChild.remove();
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

async function act(method, args = {}, hideRowId = null) {
    try {
        const result = await drifox.rpc(method, method === 'select' ? {...args, rev:state.rev ?? -1} : args);
        if (!result.ok && method === 'restore') {
            hintDestination('恢复失败 · 返回全部聊天', true);
            return;
        }
        if (!result.ok) throw new Error('操作未生效，请刷新后重试');
        if (method === 'select' && state.embedded && head.style.display !== 'none') closeSearch();
        const section = method === 'new_pinned' ? 'pins' : method === 'new_in_section' ? args.section : null;
        if (section && prefs.collapsed.includes(section)) toggle('collapsed', section);
        if (hideRowId) {
            archiving.add(hideRowId);
            window.clearTimeout(archivingTimer);
            archivingTimer = window.setTimeout(() => { archiving.clear(); draw(); }, 4000);
            draw();
        }
        if (method === 'select') {
            if (result.data) apply(result.data);
            if (result.delta) applyDelta(result.delta);
        } else if (method !== 'close' && method !== 'mark_read') apply(await drifox.rpc('data'));
        if (section) revealSection(section);
        if (method === 'restore' && state.tab === 'archived') hintDestination('返回全部聊天 · 已恢复');
        if (method === 'archive' && state.tab === 'history') hintDestination('查看已归档 · 可恢复');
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

function resetListContext(embedded) {
    cancelDrag();
    clearSelection();
    resetSearch();
    statusFilter = '';
    searchTop = null;
    treeWasVirtual = false;
    if (embedded) head.style.display = 'none';
    host.scrollTop = 0;
    callbacks = [];
}

function selectHistoryRow(id) {
    if (selectedRow) selectedRow.selected = false;
    selectedRow = stateRowById.get(id) || null;
    if (selectedRow) selectedRow.selected = true;
}

function indexHistoryRows(delta) {
    if (delta?.fronts) {
        // 前插只涉及普通行。沿用团队成员索引，避免为每次续聊重建整张表。
        for (const {drop, row} of delta.fronts) {
            if (drop && drop !== row.id) stateRowById.delete(drop);
            row.selected = false;
            stateRowById.set(row.id, row);
        }
        for (const [id, fields] of Object.entries(delta.edits || {})) {
            const row = stateRowById.get(id);
            if (row) Object.assign(row, fields);
        }
        selectHistoryRow(delta.id);
        return;
    }
    stateRowById = new Map();
    stateMemberById = new Map();
    selectedRow = null;
    memberOwners.clear();
    for (const row of state.rows || []) {
        stateRowById.set(row.id, row);
        if (row.selected) selectedRow = row;
        for (const member of row.members || []) {
            stateMemberById.set(member.id, member);
            memberOwners.set(member.id, row);
        }
    }
}

function apply(data, delta = null) {
    // Python 侧按 rev 标记可见数据变化；同一文档生命周期内 rev 单调递增。
    // 同 rev（重复刷新/回显）与更旧 rev（rpc 直接返回与 bridge 事件乱序时迟到）
    // 都整轮跳过——旧快照会把列表顺序/选中态冲回去（新建会话时偶发跳回旧序）。
    if (data && data.rev != null && state.rev != null && data.rev <= state.rev && state.rows) return;
    if (data.packed) {
        data.rows = data.rows.map(row => {
            if (!Array.isArray(row)) return row;
            const [id, title, desc, project, meta] = row;
            return {id, session_id:id, title, desc, project, branch:'', team:'', members:[],
                selected:false, pinned:false, state:'', unread:false, meta};
        });
        delete data.packed;
    }
    const tabChanged = state.rev != null && data.tab != null && state.tab !== data.tab;
    if (state.tab !== data.tab || state.windowId !== data.windowId || state.filter !== data.filter) {
        resetListContext(data.embedded);
    }
    Object.assign(state, data);
    titleOrders.clear();
    if (tabChanged) {
        // 换源时旧分组折叠动画不再适用于新列表，下一轮 draw 统一做整表展开。
        folds.clear();
        cancelTabCurtain();
        pendingTabExpand = true;
    }
    host.dataset.drifoxElastic = state.motion ? 'on' : 'off';
    host.classList.toggle('motion', !!state.motion);
    searchInfo.classList.toggle('motion', !!state.motion);
    search.classList.toggle('motion', !!state.motion);
    if (!state.motion && slidingRow) stopCaptionSlide(slidingRow);
    if (archiving.size) {
        const present = new Set((state.rows || []).map(row => row.id));
        for (const id of Array.from(archiving)) {
            if (!present.has(id)) archiving.delete(id);
        }
    }
    indexHistoryRows(delta);
    readPreferences();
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

// 复用可点击的页脚入口，不让提示浮层挡住它。连续操作只保留最新提示。
let destinationTimer;
function hintDestination(text, failed = false) {
    const link = foot.querySelector('.archive-link');
    const caption = link?.querySelector('.caption');
    if (!caption) return;
    clearTimeout(destinationTimer);
    caption.textContent = text;
    link.setAttribute('aria-label', text);
    link.classList.add('destination');
    link.classList.toggle('failed', failed);
    destinationTimer = window.setTimeout(() => {
        caption.textContent = link.title;
        link.setAttribute('aria-label', link.title);
        link.classList.remove('destination', 'failed');
    }, 4200);
}

function switchTab(tab) {
    drifox.rpc('switch_tab', {tab}).then(apply).catch(report);
}

function filterProject(value) {
    drifox.rpc('filter_project', {value}).then(apply).catch(report);
}

function readPreferences() {
    prefs = {pinned:[], folded:[], hidden:[], aliases:{}, sort:'recent', layout:'group', order:[], collapsed:[],
        pinSort:'recent', pinOrder:[], sections:[], sectionOrder:[], orders:{}, ...state.preferences, ...pendingPrefs};
}

function change(values) {
    Object.assign(prefs, values);
    Object.assign(pendingPrefs, values);
    if ('layout' in values) {
        host.scrollTop = 0;
    }
    draw();
    const seq = ++prefSeq;
    const patch = {...pendingPrefs};
    drifox.rpc('preferences', {values:patch}).then(result => {
        if (!result.ok) throw new Error('侧栏偏好未能保存');
        if (seq === prefSeq) Object.assign(state.preferences, patch);
    }).catch(e => {
        report(e);
        if (seq === prefSeq) {
            pendingPrefs = {};
            readPreferences();
            draw();
            drifox.rpc('data').then(apply).catch(report);
        }
    }).finally(() => { if (seq === prefSeq) pendingPrefs = {}; });
}

function toggle(key, value) {
    const items = new Set(prefs[key]);
    if (!items.delete(value)) items.add(value);
    change({[key]:Array.from(items)});
}

function nameOf(project) {
    return Object.hasOwn(prefs.aliases, project) ? prefs.aliases[project] : project;
}

// 摘要中定位命中文字、合并空白和生成项目路径，只对实际挂载的结果做。
function searchDetail(item) {
    const snippet = item.desc.replace(/\s+/g, ' ');
    const offset = item.term ? snippet.toLowerCase().indexOf(item.term) : -1;
    const preview = offset > 6 ? '…' + snippet.slice(offset - 5) : snippet;
    const context = [item.projectName, item.contextLabel].filter(Boolean).join(' · ');
    const parts = item.bodyHit || offset >= 0 ? [preview, context] : [context, preview];
    return parts.filter(Boolean).join(' · ');
}

function matchesStatus(row) {
    return statusFilter === 'unread' ? !!row.unread : stateKind(row.state) === statusFilter;
}

// 搜索结果按会话去重，团队成员可独立进入。同一档按时间顺序追加，不重新排序。
function searchRows() {
    const filtered = state.filter !== state.filterAll;
    const archive = state.tab === 'archived';
    // 每次输入只建立一次隐藏项目集合，指定项目与归档保持独立的可见范围。
    const hidden = !filtered && !archive && prefs.hidden.length ? new Set(prefs.hidden) : null;
    const groups = [[], [], [], [], []];
    const seen = new Set();
    const projects = new Map();
    let keepActive = false;
    function add(row, parent) {
        if (statusFilter && !matchesStatus(row)) return;
        const project = parent.project;
        let info = projects.get(project);
        if (!info) {
            const name = nameOf(project);
            info = {name, matched: !!query && (project.toLowerCase().includes(query) || name.toLowerCase().includes(query))};
            projects.set(project, info);
        }
        const member = row !== parent;
        const title = member ? row.name : row.title;
        const hit = contentHits.get(row.session_id);
        const desc = hit?.snippet || (member ? row.title : row.desc) || '';
        let rank = 0;
        if (query) {
            let cached = searchText.get(row);
            if (!cached || cached.title !== title) {
                cached = {title, lower:title.toLowerCase(), desc:null, preview:''};
                searchText.set(row, cached);
            }
            const pos = cached.lower.indexOf(query);
            if (pos === 0) rank = cached.lower === query ? 0 : 1;
            else if (pos > 0) rank = 2;
            else if (hit) rank = 3;
            else {
                if (cached.desc !== desc) {
                    cached.desc = desc;
                    cached.preview = desc.toLowerCase();
                }
                if (cached.preview.includes(query) || parent.branch?.toLowerCase().includes(query)) rank = 3;
                else if ((parent.temp ? '临时会话'.includes(query) || project.toLowerCase().includes(query) : info.matched)
                    || (member && parent.title.toLowerCase().includes(query))) rank = 4;
                else return;
            }
        }
        if (seen.has(row.id)) return;
        seen.add(row.id);
        // 普通会话使用固定字段快照，避免每个按键为数千行逐个枚举属性。
        // 团队成员、临时会话和归档保留各自的额外字段。
        const item = !member && !archive && !row.temp && !row.team ? {
            id:row.id, session_id:row.session_id, title, desc, project, branch:row.branch,
            team:row.team, members:row.members, selected:row.selected, pinned:row.pinned,
            state:row.state, unread:row.unread, meta:row.meta, rank, term:query, bodyHit:!!hit,
            projectName:info.name, contextLabel:parent.branch, kind:'history', flat:true, zone:'search',
        } : {...row, title, desc, project, rank, term:query, bodyHit:!!hit,
            projectName:parent.temp ? '临时会话' : info.name, contextLabel:member ? parent.title : parent.branch,
            kind:archive ? 'archived' : member ? 'member' : 'history', flat:true, zone:'search'};
        groups[rank].push(item);
        if (activeKey && !keepActive && rowKey(item) === activeKey) keepActive = true;
    }
    for (const row of state.rows) {
        if (archiving.has(row.id)) continue;
        if (filtered ? row.project !== state.filter : hidden?.has(row.project)) continue;
        if (row.team && row.members.length) {
            for (const member of row.members) add(member, row);
        } else add(row, row);
    }
    const results = query ? groups[0].concat(groups[1], groups[2], groups[3], groups[4]) : groups[0];
    if (!keepActive) {
        // 当前行因已读或状态变化离开筛选结果时，保留原位置；新关键词和切换筛选从首行开始。
        const index = activeKey && activePosition > 0 ? Math.min(activePosition, results.length - 1) : 0;
        activeKey = results.length ? rowKey(results[index]) : '';
    }
    clearStatus.hidden = !statusFilter;
    clearStatus.firstChild.textContent = statusFilter ? statusNames[statusFilter] + ' ×' : '';
    filterButton.classList.toggle('filtered', !!statusFilter);
    enterLabel.textContent = archive ? '操作' : '打开';
    syncContentStatus(!!results.length);
    if (!results.length) results.push(emptyResult());
    return results;
}

function syncContentStatus(found) {
    const scope = state.filter !== state.filterAll ? nameOf(state.filter)
        : query || statusFilter ? '' : state.tab === 'archived' ? '已归档' : '最近';
    resultContext.textContent = (found && contentStatus) || scope;
    const message = found ? '' : emptyResult().title;
    if (emptyStatus.textContent !== message) emptyStatus.textContent = message;
    shortcuts.hidden = !found || !!contentStatus || !!statusFilter;
    searchInfo.classList.toggle('pending', contentStatus === SEARCH_PENDING);
    searchInfo.classList.toggle('failed', contentStatus === SEARCH_FAILED);
}

function emptyResult() {
    const short = query && query.length < 3 && state.tab !== 'archived';
    const message = short ? '输入至少 3 个字符可搜索正文' : '没有匹配的会话';
    return {id:'empty', kind:'empty', title:contentStatus || message};
}

function pushChatRows(result, rows, flat = false, zone = '') {
    for (const row of rows) {
        const opened = !!row.team && teams.has(teamKey(row));
        const item = {...row, kind:'history', unread:!!row.unread, opened, selected:row.selected && !opened};
        if (flat) item.flat = true;
        if (zone) item.zone = zone;
        result.push(item);
        if (!opened) continue;
        for (const member of row.members) {
            result.push({...member, kind:'member', project:row.project, desc:member.title, title:member.name,
                state:member.state || '', unread:!!member.unread, zone});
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
    pushChatRows(out, visible, true, 'recent');
    if (total > RECENT_LIMIT) {
        out.push({id:'recent', zone:'recent', kind:'more', full: visible.length >= total, remaining:total-visible.length,
                  count: visible.length, step: RECENT_STEP});
    }
    return out;
}

// 会话沿用旧版 pinOrder 的稳定 ID。项目是整体，子行顺序另存，折叠和分页不改变插入位置。
const projectKey = name => 'project:' + name;
const entryKey = item => item.kind === 'project' ? projectKey(item.id) : item.id;
const isProjectKey = key => key.startsWith('project:');
const customSection = id => prefs.sections.find(section => section.id === id);
const containerKeys = new Map();
const placements = new Map();

function sectionIds(sections = prefs.sections) {
    const ids = ['pins', ...sections.map(s => s.id), 'recent', 'projects'];
    return [...new Set([...prefs.sectionOrder.filter(id => ids.includes(id)), ...ids])];
}

function orderedKeys(keys, order, missing = -1) {
    if (!order?.length) return keys;
    const rank = new Map(order.map((key, index) => [key, index]));
    return keys.sort((a,b) => (rank.get(a) ?? missing) - (rank.get(b) ?? missing));
}

// 折叠、分页和结束动画只改变可见行。复用同一批、相同原始顺序的标题排序，
// 各行仍引用当前模型，状态和选中变化无需重新排序。
const titleOrders = new Map();

function sortedChats(rows, container) {
    const order = prefs.orders[container];
    if (order) {
        const rank = new Map(order.map((key, index) => [key, index]));
        rows.sort((a,b) => (rank.get(a.id) ?? -1) - (rank.get(b.id) ?? -1));
    } else if (container !== 'recent' && !Object.hasOwn(prefs.orders, container)) {
        if (prefs.sort === 'oldest') rows.reverse();
        if (prefs.sort === 'title' && rows.length > 1) {
            const cached = titleOrders.get(container);
            if (cached && rows.length === cached.input.length && rows.every((row, i) => row === cached.input[i])) {
                rows = cached.sorted;
            } else {
                const input = rows.slice();
                rows.sort((a,b) => a.title.localeCompare(b.title,'zh'));
                titleOrders.set(container, {input, sorted:rows});
            }
        }
    }
    containerKeys.set(container, rows.map(row => row.id));
    return rows;
}

function treeRows() {
    const filtered = state.filter !== state.filterAll;
    const merged = prefs.layout === 'merged';
    const folded = id => prefs.collapsed.includes(id);
    const projects = filtered ? [state.filter] : state.projects.filter(p => !prefs.hidden.includes(p));
    orderedKeys(projects, prefs.order, Infinity);
    const groups = new Map(projects.map(name => [name, []]));
    const countsByProject = projectStateCounts();
    projectCounts = countsByProject;
    placements.clear();
    containerKeys.clear();
    for (const section of prefs.sections) {
        for (const key of section.items) placements.set(key, section.id);
    }
    for (const name of prefs.pinned) placements.set(projectKey(name), 'pins');
    const mixed = new Map(['pins', ...prefs.sections.map(s => s.id)].map(id => [id, []]));
    if (prefs.sort !== 'title') titleOrders.clear();
    const recent = [], temp = [];
    let rest = [];
    for (const row of state.rows) {
        if (archiving.has(row.id)) continue;
        if (row.temp) {
            if (!filtered) temp.push(row);
            continue;
        }
        if (row.pinned) placements.set(row.id, 'pins');
        if (!groups.has(row.project)) continue;
        const section = placements.get(row.id);
        if (section) {
            mixed.get(section).push(row.id);
            if (section === 'pins' && folded('pins')) recent.push(row);
            continue;
        }
        groups.get(row.project).push(row);
        recent.push(row);
        if (!placements.has(projectKey(row.project))) rest.push(row);
    }
    const home = [];
    for (const name of projects) {
        const key = projectKey(name);
        groups.set(name, sortedChats(groups.get(name), key));
        const section = placements.get(key);
        if (section) mixed.get(section).push(key);
        else home.push(key);
    }
    const result = [];
    const recentRows = recentChatRows([...temp, ...sortedChats(recent, 'recent')]);
    const continuing = merged && !folded('recent') && prefs.sort === 'recent';
    const recentIds = new Set(recentRows.filter(row => row.kind === 'history').map(row => row.id));
    if (merged) rest = sortedChats(rest, 'merged');
    containerKeys.set('projects', home);

    function addSection(id, title, rows, extra) {
        result.push(sectionLabel(id, title, folded(id), extra));
        const visible = folded(id) && !folds.has('section:' + id) ? [] : rows;
        for (const row of visible) {
            row.sectionId = id;
            result.push(row);
        }
    }
    function addProject(rows, key) {
        const project = key.slice(8);
        const start = rows.length;
        pushProjectRows(rows, project, groups.get(project), countsByProject.get(project));
        for (let i = start + 1; i < rows.length; i++) rows[i].foldProject = key;
    }
    for (const id of sectionIds()) {
        const rows = [];
        if (id === 'recent') {
            addSection(id, '最近', recentRows);
        } else if (id === 'projects') {
            if (folded(id) && !folds.has('section:' + id)) {
                addSection(id, !merged ? '项目' : continuing ? '更早' : '全部会话', rows, {filter:state.filter});
                continue;
            }
            if (merged) {
                const remaining = continuing ? rest.filter(row => !recentIds.has(row.id)) : rest;
                pushChatRows(rows, remaining, true);
                if (continuing && !remaining.length && recentRows.length) {
                    rows.push({id:'end', kind:'empty', title:'没有更早的会话'});
                }
            } else {
                for (const key of home) addProject(rows, key);
            }
            addSection(id, !merged ? '项目' : continuing ? '更早' : '全部会话', rows, {filter:state.filter});
        } else {
            const pins = id === 'pins';
            const section = customSection(id);
            const keys = mixed.get(id);
            if ((pins ? prefs.pinSort : section.sort) === 'manual') {
                orderedKeys(keys, pins ? prefs.pinOrder : section.items);
            }
            containerKeys.set(id, keys);
            for (const key of keys) {
                if (isProjectKey(key)) addProject(rows, key);
                else pushChatRows(rows, [stateRowById.get(key)], true, id);
            }
            if (!rows.length) {
                if (pins) continue;
                rows.push({kind:'empty', id, title:'将会话或项目拖到这里'});
            }
            addSection(id, pins ? '置顶' : section.name, rows, {canSort:keys.length > 1});
        }
    }
    if (!projects.length && !temp.length && !prefs.sections.length) {
        result.push({id:'empty', kind:'empty', title:'通过筛选恢复项目，或选择「新建对话」'});
    }
    return result;
}

function pushProjectRows(result, project, rows, counts) {
    const folded = prefs.folded.includes(project);
    // 置顶或移入分区的会话不在 rows 中，但仍有项目计数桶。
    result.push({id:project, kind:'project', folded, empty:!counts, title:nameOf(project), pinned:prefs.pinned.includes(project),
        runCount: counts ? counts.running : 0, waitCount: counts ? counts.waiting : 0,
        errCount: counts ? counts.error : 0});
    if (!rows.length || (folded && !folds.has(projectKey(project)))) return;
    const limit = Math.max(4, expanded.get(project) || 4);
    const full = limit >= rows.length;
    const visible = rows.slice(0, limit);
    if (!full) limitedProjects.set(project, new Set(visible.map(r => r.id)));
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

// 会话预览由 Qt 绘制，避免被 Web 视口裁切。快速扫过不读布局也不跨桥。
let previewRow = null;
let previewTimer = null;
function clearSessionPreview() {
    if (!previewRow) return;
    if (previewTimer !== null) window.clearTimeout(previewTimer);
    else drifox.rpc('session_preview', {}).catch(report);
    previewTimer = null;
    previewRow = null;
}
function showSessionPreview() {
    const node = previewRow;
    if (!node) return;
    if (!node.isConnected || document.hidden || drag) return clearSessionPreview();
    const item = node._item;
    const rect = node.getBoundingClientRect();
    const clip = host.getBoundingClientRect();
    const top = Math.round(Math.max(rect.top, clip.top));
    const bottom = Math.round(Math.min(rect.bottom, clip.bottom));
    if (bottom <= top) return clearSessionPreview();
    previewTimer = null;
    const row = {id:item.id, title:item.title, project:item.project, state:item.state,
        desc:item.desc || '', time:item.meta || '',
        role:item.kind === 'member' ? '团队成员' : item.team ? '团队' : item.kind === 'archived' ? '已归档' : ''};
    drifox.rpc('session_preview', {row, top, bottom}).catch(report);
}
function scheduleSessionPreview(node) {
    if (node === previewRow) return;
    clearSessionPreview();
    if (!node || drag || document.hidden) return;
    previewRow = node;
    previewTimer = window.setTimeout(showSessionPreview, 800);
}
document.addEventListener('pointerdown', clearSessionPreview, true);
document.addEventListener('keydown', clearSessionPreview, true);
document.addEventListener('visibilitychange', clearSessionPreview);
window.addEventListener('blur', clearSessionPreview);
window.addEventListener('resize', clearSessionPreview);

// ── 指针 hover 补偿 ───────────────────────────────
// 点击归档等操作移除行后，Servo 不随 DOM 变更重算 :hover 链：指针下的新行
// 不显示按钮（光标形状也停在旧元素上）。记下最后指针坐标，draw 后按坐标给
// 指针下的行补 .pointer-hover（CSS 与 :hover 同规则）；指针一动即清掉交还 :hover。
let pointerAt = null;
let pointerHoverRow = null;

function clearPointerHover() {
    if (!pointerHoverRow) return;
    if (pointerHoverRow.classList.contains('project')) syncToolbarLayout();
    else if (pointerHoverRow.querySelector('.chat-side')) scheduleResizeColumns(0);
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
    if (target.querySelector('.chat-side')) scheduleResizeColumns(0);
}

document.addEventListener('pointermove', e => {
    pointerAt = {x: e.clientX, y: e.clientY};
    clearPointerHover();
}, {passive: true});
document.addEventListener('pointerdown', e => {
    pointerAt = {x: e.clientX, y: e.clientY};
}, {passive: true});

function indexProjected(shown) {
    // 同一会话可同时出现在最近、项目或分区。按稳定 ID 记录所有投影位置。
    for (const lookup of Object.values(projected)) lookup.clear();
    shown.forEach((item, index) => {
        const lookup = projected[item.kind];
        if (!lookup) return;
        const positions = lookup.get(item.id);
        if (positions === undefined) lookup.set(item.id, index);
        else if (typeof positions === 'number') lookup.set(item.id, [positions, index]);
        else positions.push(index);
    });
}

function draw(more = null, restoreTop = null) {
    if (!prefs.hidden) return;
    if (pulling) document.dispatchEvent(new Event('drifox-elastic-cancel'));
    const archive = state.tab === 'archived';
    const filtered = state.filter !== state.filterAll;
    const searching = searchTop !== null;
    searchInfo.hidden = !searching;
    if (!searching) filterButton.classList.remove('filtered');
    const activeIndex = searching ? resultIndex(list.items) : -1;
    limitedProjects.clear();
    const rows = searching ? searchRows() : archive
        ? state.rows.filter(r => !filtered || r.project === state.filter)
            .map(r => ({...r, kind:'archived'}))
        : treeRows();
    if (archive && !searching) {
        rows.unshift({id:'archive', kind:'label', title:'已归档', filter:state.filter});
        if (rows.length === 1) {
            rows.push({id:'none', kind:'empty', title:filtered ? '此项目暂无归档会话' : '暂无归档会话'});
        }
    }
    const height = rowHeight();
    // 虚拟列表只比较已挂载节点，交给 kit.list 即可。
    const prevByKey = new Map();
    if (!searching && !list.isVirtual()) {
        for (const it of list.items) prevByKey.set(rowKey(it), it);
    }
    const shown = prevByKey.size ? rows.map(item => {
        const prev = prevByKey.get(rowKey(item));
        return prev && sameTreeItem(prev, item) ? prev : item;
    }) : rows;
    // 搜索每次按键都会换一份结果，只在收到状态补丁时才需要定位未挂载的行。
    searchIndexPending = searching;
    if (!searching) indexProjected(shown);
    // 按键筛选先归顶，与列表测量共用一次布局。关闭搜索时直接挂载原视口。
    if (restoreTop === 0) host.scrollTop = 0;
    list.update(shown, height, restoreTop || null);
    if (!searching) treeWasVirtual = list.isVirtual();
    if (pendingTabExpand) {
        pendingTabExpand = false;
        startTabExpand(shown, height);
    }
    if (more) animateMore(more, shown, prevByKey);
    if (previewRow && !previewRow.isConnected) clearSessionPreview();
    if (folds.size || movingRows.length) syncFoldRows();
    if (searching) {
        // 异步正文命中或实时状态插入行时，跟随原来选中的会话，避免回车误开别的行。
        const index = resultIndex(shown);
        activePosition = index;
        if (index >= 0 && activeIndex >= 0 && activeIndex !== index) revealResult(index);
        syncActiveResult();
    }
    // 高度过渡期间 getBoundingClientRect 是中间帧，
    // 覆盖层若此刻取坐标会停在偏上处：先回退 Web 静态点，过渡结束再重报。
    if (!list.isVirtual() && folds.size) beginRunStateAnimate();
    // 新渲染的节点在 fit() 创建时已带 data-query；只有查询词变化才需要扫全表重写
    if (appliedQuery !== query) {
        appliedQuery = query;
        for (const node of host.querySelectorAll('[data-fit]')) node.dataset.query = query;
        if (searching) scheduleFit(host);
    }
    syncPointerHover();
    scheduleResizeColumns(0);
    scheduleRunStateOverlay();
}

// 只在列表布局稳定后量可见行。宽度拖动期间复用距右缘的距离，不逐帧读 DOM 或发 RPC。
let resizeColumnsTimer = 0;
let resizeColumnsSig = '';
function scheduleResizeColumns(delay = 64) {
    window.clearTimeout(resizeColumnsTimer);
    resizeColumnsTimer = window.setTimeout(() => {
        const view = host.getBoundingClientRect();
        const rows = [];
        if (head.style.display !== 'none') {
            // 连同输入框的右圆角、清空按钮一起移动，分界落在输入框的右内边距。
            const field = search.getBoundingClientRect();
            const bar = head.getBoundingClientRect();
            const padding = parseFloat(getComputedStyle(search.input).paddingRight);
            const split = Math.max(field.left, field.right - padding + 1);
            rows.push([Math.round(bar.top), Math.round(bar.bottom), Math.round(window.innerWidth - split)]);
        }
        // 同一行可能有多个并列按钮（置顶图钉、更多、新建）。以最左的可见控件为界。
        const edges = new Map();
        for (const part of host.querySelectorAll(
            '.chat-side, .label-actions, .label > .tool, .reset-filter, .project > .tool, .project-state-counts, .draft-note'
        )) {
            const r = part.getBoundingClientRect();
            // 未悬停的普通会话没有按钮，右栏宽度为零。仍要保留行尾的空白和选中背景，
            // 否则整个列表没有状态点时，拖动分栏会把标题当作普通网页整体拉伸。
            if (!r.height || r.bottom <= view.top || r.top >= view.bottom) continue;
            if (!r.width && !part.classList.contains('chat-side')) continue;
            const row = part.parentElement;
            edges.set(row, Math.min(edges.get(row) ?? Infinity, r.left));
        }
        for (const [row, edge] of edges) {
            const r = row.getBoundingClientRect();
            const top = Math.round(Math.max(view.top, r.top));
            const bottom = Math.round(Math.min(view.bottom, r.bottom));
            const gap = row.classList.contains('label') || row.classList.contains('draft') ? 0 : 2;
            if (top < bottom) rows.push([top, bottom, Math.round(window.innerWidth - edge) + gap]);
        }
        const sig = JSON.stringify(rows);
        if (sig === resizeColumnsSig) return;
        resizeColumnsSig = sig;
        drifox.rpc('resize_columns', {rows}).catch(() => { resizeColumnsSig = ''; });
    }, delay);
}
function syncToolbarLayout() {
    scheduleResizeColumns(0);
    scheduleRunStateOverlay();
}
host.addEventListener('focusin', syncToolbarLayout);
host.addEventListener('focusout', syncToolbarLayout);

// ── 运行状态圆点：动画交给 Qt 覆盖层播放预渲染帧（见 run_state_overlay.py）──
// Servo 无合成器：Web 内 CSS 动画每帧整幅重绘回读、steps 低频又只有 2.5~5 帧/秒。
// 右栏只上报距右缘的距离，Qt 拖动时即时定位；成员行的圆点在标题左侧，仍按 x 定位。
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
    const nodes = host.querySelectorAll('.run-state.running, .run-state.waiting, .state-count.running .state-dot');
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
            ...(node.closest('.chat-side, .project-state-counts')
                ? {right: Math.round((window.innerWidth - r.right) * 100) / 100}
                : {x: Math.round(r.left * 100) / 100}),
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
            right: Math.round((window.innerWidth - view.right) * 100) / 100,
            h: Math.round(view.height * 100) / 100,
        },
    };
}
function runStateOverlaySigOf(payload) {
    return payload.items.length ? JSON.stringify(payload) : '[]';
}
// 非虚拟列表高度过渡期间：getBoundingClientRect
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
        scheduleResizeColumns();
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
    if (pulling || !host.classList.contains('run-state-scrolling')) return;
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
// 操作出现后标题会让位。只在切换行时重测分界，行内移动不重复测量。
let hoveredToolbarRow = null;
function trackHoveredToolbar(row) {
    if (row === hoveredToolbarRow) return;
    hoveredToolbarRow = row;
    syncToolbarLayout();
}
host.addEventListener('pointerover', e => {
    scheduleSessionPreview(e.buttons || e.target.closest?.('.chat-actions') ? null :
        e.target.closest?.('.list-item.history, .list-item.member, .list-item.archived'));
    trackHoveredToolbar(e.target.closest?.('.list-item.project, .list-item.label, .list-item.history, .list-item.archived') || null);
}, {passive:true});
host.addEventListener('pointerleave', () => {
    clearSessionPreview();
    pointerAt = null;
    clearPointerHover();
    trackHoveredToolbar(null);
}, {passive:true});
// 宿主（HistoryPage.showEvent）重新可见时调用：覆盖层可能在隐藏期丢过坐标，
// 而普通同步会被 runStateOverlaySig 短路拦下，这里清 sig 强制重报一次。
window.__drifoxResyncRunState = function () {
    runStateOverlaySig = '';
    if (!host.classList.contains('run-state-scrolling')) scheduleRunStateOverlay();
};

// 行结构键：这些字段变化会改变 DOM 结构（图标/按钮/类名），需整行重建；
// 其余字段（title/state/selected/opened/members 数量）走增量更新。
function rowShape(item) {
    if (item.kind === 'member') return ['member', item.id, item.project || '', item.name || ''].join('|');
    return ['chat', item.kind, item.id, item.team || '', item.path || '', item.flat ? 1 : 0,
        item.pinned ? 1 : 0, item.project || '', item.temp ? 1 : 0].join('|');
}

function setUnread(b, parts, item) {
    const want = !!item.unread;
    if (parts.unread === want) return;
    parts.unread = want;
    if (parts.unreadDot) { parts.unreadDot.remove(); parts.unreadDot = null; }
    if (!want) return;
    const dot = el('span', 'unread-dot');
    dot.title = '未读';
    dot.setAttribute('aria-hidden', 'true');
    if (parts.side) parts.side.append(dot);
    else if (parts.caption) b.insertBefore(dot, parts.caption);
    else b.append(dot);
    parts.unreadDot = dot;
}

function setRowState(node, b, parts, item) {
    // 思考和输出共用同一枚运行环，保留原节点及其位置。
    if (stateKind(parts.state) !== stateKind(item.state)) {
        parts.state = item.state;
        if (parts.stateBadge) { parts.stateBadge.remove(); parts.stateBadge = null; }
        const badge = stateBadge(item.state);
        if (badge) {
            if (parts.side) parts.side.append(badge);
            else b.insertBefore(badge, parts.caption);
            parts.stateBadge = badge;
        }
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

function memberDescription(item) {
    return [item.desc, item.session_id ? '' : '无历史会话，点击恢复团队并进入该成员'].filter(Boolean).join(' · ');
}

// 把默认的标题后缀移到裁切区域外。保留原始标题供搜索、读屏、重命名和拖拽使用。
function chatCaption(button, item) {
    const suffix = ' [分支]';
    const title = item.title || '';
    const tagged = item.kind !== 'member' && title.length > suffix.length && title.endsWith(suffix);
    button.classList.toggle('branch-caption', tagged);
    return tagged ? title.slice(0, -suffix.length) : title;
}

function updateRow(node, item) {
    const parts = node._parts;
    if (!parts) return false;
    const b = parts.b;
    if (parts.kind === 'member') {
        if (node._item.desc !== item.desc || node._item.session_id !== item.session_id)
            b.setAttribute('aria-description', memberDescription(item));
        setRowState(node, b, parts, item);
        return true;
    }
    if (parts.detail) {
        node.classList.toggle('key-active', rowKey(item) === activeKey);
        const detail = searchDetail(item);
        if (parts.detail.dataset.full !== detail) {
            parts.detail.textContent = detail;
            parts.detail.dataset.full = detail;
            parts.detail._fitSig = '';
        }
    }
    if (parts.title !== item.title) {
        b.setAttribute('aria-label', item.title);
        parts.title = item.title;
        const title = chatCaption(b, item);
        parts.captionText.textContent = title;
        parts.captionText.dataset.full = title;
        parts.captionText._fitSig = '';
        if (node._slide) stopCaptionSlide(node);
    }
    if (node._item.desc !== item.desc) b.setAttribute('aria-description', item.desc || '');
    setRowState(node, b, parts, item);
    if (item.team) {
        const opened = String(!!item.opened);
        if (b.getAttribute('aria-expanded') !== opened) b.setAttribute('aria-expanded', opened);
        const count = (item.members ? item.members.length : 0) + ' 人';
        if (parts.memberCount && parts.memberCount.textContent !== count) parts.memberCount.textContent = count;
    }
    return true;
}

function chatRecycleKey(item, node, scrolling) {
    if (!item || item.kind !== 'history' || item.pinned || item.team || item.temp || drag || marked.size) return '';
    const result = item.zone === 'search';
    if (!result && (!scrolling || query || isFoldingRow(item))) return '';
    if (node && (node._slide || node === pointerHoverRow || node.contains(document.activeElement)
        || node.matches(':hover, :active, .marked, .drop-inside, .drag-source'))) return '';
    if (node && (node === pressRow || node === previewRow)) return '';
    return result ? 'result' : item.flat ? 'flat' : 'indent';
}

function renderRow(node, item) {
    const prev = node._item;
    if (pressRow === node && prev && prev.id !== item.id) clearPress();
    if (node === previewRow && prev) {
        if (rowKey(prev) !== rowKey(item)) clearSessionPreview();
        else if (previewTimer === null && (prev.state !== item.state || prev.title !== item.title ||
            prev.project !== item.project || prev.desc !== item.desc || prev.meta !== item.meta)) {
            // kit.list 在 render 返回后才换绑 _item。
            window.queueMicrotask(showSessionPreview);
        }
    }
    // 滚动或搜索换词可让同一节点换 ID，按钮回调始终取节点当前绑定的会话。
    if (prev && prev.id !== item.id && node._parts && updateRow(node, item)) return;
    // 推送只改项目计数时不重建标题和按钮，否则会打断键盘焦点、标题滑动与折叠动效。
    if (prev && item.kind === 'project' &&
        (prev.runCount !== item.runCount || prev.waitCount !== item.waitCount || prev.errCount !== item.errCount) &&
        sameTreeItem({...prev, runCount:item.runCount, waitCount:item.waitCount, errCount:item.errCount}, item)) {
        const button = node.querySelector('.project-name');
        const current = node.querySelector('.project-state-counts');
        const badge = projectCountBadge(item, current);
        if (!badge) current?.remove();
        else if (!current) button.after(badge);
        button.title = badge ? item.id + ' · ' + badge.title : item.id;
        return;
    }
    // 折叠只改按钮状态，保留键盘焦点、拖拽命中和箭头的过渡起点。
    if (prev && (item.section || item.kind === 'project') && prev.folded !== item.folded &&
        sameTreeItem({...prev, folded:item.folded}, item)) {
        const button = node.querySelector(item.section ? '.section-toggle' : '.project-name');
        if (button) {
            button.setAttribute('aria-expanded', String(!item.folded));
            const glyph = button.querySelector('.folder-glyph');
            if (glyph) glyph.className = 'folder-glyph ' + (item.folded ? 'folded' : 'open');
            return;
        }
    }
    if (prev && node._parts &&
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
        (item.zone === 'search' && rowKey(item) === activeKey ? ' key-active' : '');
    if (item.kind === 'label') {
        if (item.section) {
            const b = control(item.title, null, () => toggleSectionFold(item.id), 'section-toggle');
            b.setAttribute('aria-expanded', String(!item.folded));
            // 折叠箭头用 CSS 边框绘制（不用 SVG）：Servo 下 SVG 旋转/重绘偶发丢帧显示空白
            b.prepend(el('span', 'section-caret'));
            node.append(b);
            node.onpointerdown = e => beginDrag(e, item);
            node.oncontextmenu = e => {
                e.preventDefault();
                e.stopPropagation();
                const at = {x:e.clientX, y:e.clientY};
                if (item.id === 'projects') settingsMenu(at);
                else if (item.id === 'recent') newMenu(at);
                else if (item.id === 'pins') pinSortMenu(at);
                else sectionMenu(at, item.id);
            };
        } else {
            node.append(el('span','grow',item.title));
        }
        if (item.filter && item.filter !== state.filterAll) {
            const reset = control(nameOf(item.filter), 'close', () => filterProject(state.filterAll), 'reset-filter');
            reset.title = '当前项目：' + nameOf(item.filter) + ' · 点击显示全部项目';
            reset.setAttribute('aria-label', reset.title);
            node.append(reset);
        }
        if (item.id === 'pins') {
            const actions = el('div', 'label-actions');
            if (item.canSort) {
                actions.append(control('置顶排序', 'sliders', e => pinSortMenu(e.currentTarget)));
            }
            actions.append(control('新建置顶会话', 'compose', () => act('new_pinned')));
            node.append(actions);
        } else if (item.id === 'recent') {
            const actions = el('div', 'label-actions');
            actions.append(control('最近会话选项','sliders',e => newMenu(e.currentTarget)),
                control('新建会话','compose',() => act('new_session')));
            node.append(actions);
        } else if (item.id === 'projects') {
            const actions = el('div', 'label-actions');
            actions.append(control('筛选与整理项目','sliders', e => settingsMenu(e.currentTarget)),
                prefs.layout === 'merged'
                    ? control('新建会话','plus',() => act('new_session'))
                    : control('新建项目','folder-plus',() => projectAction('pick_folder')));
            node.append(actions);
        } else if (item.section) {
            const actions = el('div', 'label-actions');
            actions.append(control('分区选项', 'sliders', e => sectionMenu(e.currentTarget, item.id)),
                control('在分区中新建会话', 'compose', () => act('new_in_section', {section:item.id})));
            node.append(actions);
        }
    } else if (item.kind === 'draft') {
        node.classList.add('current');
        const pin = item.sectionId === 'pins';
        node.append(control(pin ? '取消草稿置顶' : '从分区中移除', pin ? 'pin' : 'close',
            () => act(pin ? 'cancel_draft_pin' : 'clear_section_draft',{session_id:item.id})),
            el('span','grow','新对话'), el('span','draft-note','草稿'));
        node.title = pin ? '发送首条消息后自动置顶，点击图钉可取消' : '发送首条消息后加入分区';
    } else if (item.kind === 'empty') {
        node.append(el('span','empty-message',item.title));
    } else if (item.kind === 'more') {
        const label = item.full ? '收起显示' : '展开更多 · 还剩 ' + item.remaining + ' 条';
        node.append(control(label, null, () => {
            if (item.zone === 'recent') {
                recentLimit = item.full ? RECENT_LIMIT : item.count + (item.step || RECENT_STEP);
            } else if (item.full) expanded.delete(item.id);
            else expanded.set(item.id, item.count + 4);
            draw(item);
        },'indent'));
    } else if (item.kind === 'project') {
        const p = item.id;
        const b = control(item.title,null,() => {
            toggleProjectFold(p);
        },'project-name');
        b.prepend(projectGlyph(item.folded));
        if (item.empty) {
            b.classList.add('empty-project');
            b.setAttribute('aria-description', '暂无会话');
        }
        const countsTitle = item.empty ? '暂无会话' : stateCountsTitle(item);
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
            const pin = control('取消置顶','pin',e => { e.stopPropagation(); togglePin({kind:'project',id:p}); });
            pin.classList.add('pin-toggle');
            node.append(pin);
        }
        node.append(more,control('新建会话','compose',() => act('new_session',{project:p})));
        node.onmouseenter = () => startCaptionSlide(node);
        node.onmouseleave = () => stopCaptionSlide(node);
        node.oncontextmenu = e => {e.preventDefault(); e.stopPropagation(); projectMenu({x:e.clientX, y:e.clientY}, p);};
        // 整行可拖拽重排（工具按钮除外），位移超过阈值才进入拖拽，否则仍是点击折叠
        node.dataset.project = p;
        node.onpointerdown = e => beginDrag(e, node._item);
    } else if (item.kind === 'member' && item.zone !== 'search') {
        const b = control(item.name,null,() => {
            selectResult(item, node);
        },'member-row');
        b.removeAttribute('title');
        b.setAttribute('aria-description', memberDescription(item));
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

// 最近和各项目的分页独立；仅用户点「展开更多」带来的新行参与，普通刷新不触发。
function moreKey(item) {
    return item.zone === 'recent' ? 'more:recent' : 'more:' + item.foldProject;
}

function animateMore(more, shown, prevByKey) {
    const key = moreKey(more);
    const previous = folds.get(key);
    folds.delete(key);
    if (more.full || !state.motion || document.hidden || !prevByKey.size || list.isVirtual()) return;
    const keys = new Set();
    let visible = 0;
    for (const item of shown) {
        if (moreKey(item) !== key || item.kind === 'more') continue;
        const id = rowKey(item);
        if (previous?.keys.has(id)) visible += previous.value;
        else if (prevByKey.has(id)) continue;
        keys.add(id);
    }
    if (!keys.size) return;
    const from = visible / keys.size;
    folds.set(key, {keys, from, to:1, value:from, start:performance.now(), duration:160});
    if (!foldFrame) foldFrame = requestAnimationFrame(stepFolds);
}

function pageMotion(item) {
    const motion = folds.get(moreKey(item));
    return motion?.keys.has(rowKey(item)) ? motion : null;
}

// 切换「已归档 / 全部聊天」整份列表换源：只裁切可见窗口内的行数，让展开动画的
// 时长全部落在看得见的顶部，避免被列表总行数摊薄成一瞬。不做透明度淡入。
// 虚拟列表行按固定 index 定位，不能改行高，改为对列表视口整体做向下揭示。
let tabCurtainFrame = 0;
let tabCurtainView = null;

function cancelTabCurtain() {
    if (tabCurtainFrame) cancelAnimationFrame(tabCurtainFrame);
    tabCurtainFrame = 0;
    if (tabCurtainView) {
        tabCurtainView.style.height = '';
        tabCurtainView.style.overflow = '';
        tabCurtainView = null;
    }
}

function startTabExpand(shown, height) {
    if (!state.motion || document.hidden || !shown.length) return;
    if (list.isVirtual()) {
        cancelTabCurtain();
        const viewport = host.querySelector('.viewport');
        if (!viewport || !viewport.firstElementChild) return;
        const target = Math.max(1, Math.min(host.clientHeight, shown.length * height));
        const duration = 180;
        const started = performance.now();
        tabCurtainView = viewport;
        viewport.style.overflow = 'hidden';
        viewport.style.height = '0px';
        beginRunStateAnimate();
        const step = now => {
            const t = Math.max(0, Math.min(1, (now - started) / duration));
            if (t >= 1 || !state.motion || document.hidden || !viewport.isConnected) {
                if (tabCurtainView === viewport) cancelTabCurtain();
                return;
            }
            viewport.style.height = Math.round(target * (1 - (1 - t) ** 2)) + 'px';
            tabCurtainFrame = requestAnimationFrame(step);
        };
        tabCurtainFrame = requestAnimationFrame(step);
        return;
    }
    const count = Math.max(1, Math.ceil(host.clientHeight / Math.max(1, height)) + 1);
    const keys = new Set(shown.slice(0, count).map(rowKey));
    folds.set('tab', {keys, from:0, to:1, value:0, start:performance.now(), duration:200});
    if (!foldFrame) foldFrame = requestAnimationFrame(stepFolds);
}

function tabMotion(item) {
    const motion = folds.get('tab');
    return motion?.keys.has(rowKey(item)) ? motion : null;
}

// 按整组可见行数从上往下分配，只裁切边界行，不把每行都压扁。
function clipFoldRows(level) {
    const remaining = new Map();
    for (const row of movingRows) {
        const motion = row[level];
        if (motion) remaining.set(motion, (remaining.get(motion) || 0) + row.units);
    }
    for (const [motion, total] of remaining) remaining.set(motion, total * motion.value);
    for (const row of movingRows) {
        const motion = row[level];
        if (!motion) continue;
        const available = remaining.get(motion);
        row.units = Math.min(row.units, available);
        remaining.set(motion, available - row.units);
    }
}

function paintFoldRows() {
    for (const row of movingRows) row.units = 1;
    // 外层按内层裁切后的实际占位计算，允许分页、项目和分区同时开合。
    clipFoldRows('page');
    clipFoldRows('project');
    clipFoldRows('section');
    clipFoldRows('tab');
    // 仅裁切边界附近的行在变化。避免每帧重写整组的 CSS 变量。
    for (const row of movingRows) {
        const height = rowHeightPx * row.units;
        if (row.height === height) continue;
        row.height = height;
        row.node.style.setProperty('--fold-height', height + 'px');
    }
}

function syncFoldRows() {
    for (const {node} of movingRows) {
        node.removeAttribute('data-folding');
        node.style.removeProperty('--fold-height');
    }
    movingRows = [];
    if (!folds.size || list.isVirtual()) return;
    for (const node of host.querySelectorAll('.list-item')) {
        const item = node._item;
        if (!item) continue;
        const section = folds.get('section:' + item.sectionId);
        const project = folds.get(item.foldProject);
        const page = pageMotion(item);
        const tab = tabMotion(item);
        if (!section && !project && !page && !tab) continue;
        node.setAttribute('data-folding', '');
        movingRows.push({node, section, project, page, tab});
    }
    paintFoldRows();
}

function stepFolds(now) {
    foldFrame = 0;
    let finished = false, collapsed = false;
    for (const [key, motion] of folds) {
        const t = Math.max(0, Math.min(1, (now - motion.start) / motion.duration));
        motion.value = motion.to + (motion.from - motion.to) * (1 - t) ** 2;
        if (t === 1 || !state.motion || document.hidden || list.isVirtual()) {
            folds.delete(key);
            finished = true;
            if (motion.to === 0) collapsed = true;
        }
    }
    // 收起完成才需要从列表移除子行。展开、翻页和切换归档在起始帧已经提交全部行。
    if (collapsed) draw();
    else if (finished) {
        syncFoldRows();
        syncPointerHover();
    } else paintFoldRows();
    if (folds.size) foldFrame = requestAnimationFrame(stepFolds);
}

function toggleFold(field, id, key) {
    // 键盘折叠会移除拖动源或命中行，先取消待提交的拖动帧。
    cancelDrag();
    // 虚拟列表按固定行高计算窗口，直接切换可见集合，滚动时不临时装载整组。
    if (state.motion && !list.isVirtual() && !document.hidden) {
        const to = Number(prefs[field].includes(id));
        const from = folds.get(key)?.value ?? 1 - to;
        folds.set(key, {from, to, value:from, start:performance.now(),
            duration:Math.max(1, 150 * Math.abs(to - from))});
        if (!foldFrame) foldFrame = requestAnimationFrame(stepFolds);
    } else {
        folds.delete(key);
    }
    const focused = document.activeElement;
    toggle(field, id);
    // 整个分区开合可能切换虚拟/普通列表。只把焦点交还被重建的原开关。
    const selector = field === 'folded' ? '.project-name' : '.section-toggle';
    if (!focused || focused.isConnected || !focused.matches(selector) ||
        focused.closest('.list-item')?._item.id !== id) return;
    for (const button of host.querySelectorAll(selector)) {
        if (button.closest('.list-item')._item.id === id) {
            button.focus({preventScroll:true});
            break;
        }
    }
}

function toggleProjectFold(project) {
    toggleFold('folded', project, projectKey(project));
}

function toggleSectionFold(section) {
    toggleFold('collapsed', section, 'section:' + section);
}

function chatActions(item, current) {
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
            () => togglePin(current()));
        // 运行中（chat-side.has-state）只保留置顶按钮，归档按钮隐藏
        add('归档', 'archive', () => {
            const id = current().id;
            act('archive', {session_id:id}, id);
        }, 'archive-action');
    }
    return box;
}

function renderChat(node,item) {
    // 增量更新不重建节点：点击/右键时从 node._item 取最新数据（kit.list 渲染后回写）
    const current = () => node._item || item;
    const member = item.kind === 'member';
    const glyph = item.pinned ? 'pin' : item.team || member ? 'team' : item.temp ? 'hourglass' : null;
    const b = control(item.title, glyph, e => {
        const cur = current();
        if (canDragChat(cur) && selectForDrag(e, cur)) return;
        if (cur.zone === 'search') return openResult(cur, b);
        if (cur.team) {
            const key = teamKey(cur);
            if (cur.opened) teams.delete(key);
            else teams.add(key);
            draw();
        } else if (cur.kind === 'archived') chatMenu(b, cur);
        else {
            selectResult(cur, node);
        }
    }, item.pinned || item.path || item.flat ? 'pick' : 'pick indent');
    b.removeAttribute('title');
    b.setAttribute('aria-description', item.desc || '');
    const caption = el('span', 'caption');
    const captionText = fit(chatCaption(b, item), 'caption-text', true);
    caption.append(captionText);
    let detail = null;
    if (item.zone === 'search') {
        const lines = el('span', 'result-lines');
        detail = fit(searchDetail(item), 'result-detail', false);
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
    if (runState) {
        side.append(runState);
        side.classList.add('has-state');
        if (item.state === 'error') side.classList.add('state-error');
    }
    if (!member) side.append(chatActions(item, current));
    node.append(b, side);
    node._parts = {kind:'chat', b, caption, captionText, detail, side, stateBadge: runState, state: item.state,
        title: item.title, selected: !!item.selected, memberCount, unread: false, unreadDot: null};
    setUnread(b, node._parts, item);
    node.onmouseenter = () => startCaptionSlide(node);
    node.onmouseleave = () => stopCaptionSlide(node);
    if (item.zone === 'pins') node.dataset.pinId = item.id;
    if (canDragChat(item)) node.onpointerdown = e => beginDrag(e, current());
    if (member) return;
    node.oncontextmenu = e => {
        e.preventDefault();
        e.stopPropagation();
        chatMenu({x:e.clientX, y:e.clientY}, current());
    };
}

// 顺序依据完整模型计算。投影中不可见的项目、归档会话和分页外的条目保留原槽位。
function completeOrder(container, saved) {
    saved = saved || [];
    const visible = containerKeys.get(container) || [];
    const set = new Set(visible);
    const merged = [];
    let index = 0;
    for (const key of saved) {
        if (!set.has(key)) merged.push(key);
        else if (index < visible.length) merged.push(visible[index++]);
    }
    return merged.concat(visible.slice(index));
}

function insertKeys(order, keys, before) {
    const moving = new Set(keys);
    const index = before == null ? order.length : order.indexOf(before);
    const keep = k => !moving.has(k);
    if (index < 0) return order;
    return [...order.slice(0,index).filter(keep), ...keys, ...order.slice(index).filter(keep)];
}

function revealSection(id) {
    const index = list.items.findIndex(r => r.kind === 'label' && r.id === id);
    if (index < 0) return;
    if (list.isVirtual()) list.scrollToIndex(index);
    else host.children[index]?.scrollIntoView({block:'nearest'});
}

function togglePin(item) {
    const pinned = placements.get(entryKey(item)) === 'pins';
    return placeItems(dragItems(item), pinned ? null : 'pins');
}

let placing = false;
async function placeItems(items, dest, before, created) {
    if (placing || !items.length) return;
    const project = items[0].kind === 'project';
    const keys = items.map(entryKey);
    const moving = new Set(keys);
    const sections = created ? [...prefs.sections, created] : prefs.sections;
    const custom = sections.find(s => s.id === dest);
    const into = dest && isProjectKey(dest) ? dest.slice(8) : '';
    const manual = before !== undefined;
    const values = {};
    if (project && dest && !custom && dest !== 'pins' && dest !== 'projects') return;
    if (created) values.sectionOrder = insertKeys(sectionIds(), [created.id], 'recent');
    const strip = list => list.filter(k => !moving.has(k));
    const ordered = saved => {
        const all = completeOrder(dest, saved);
        return insertKeys(all, keys, manual ? before : all[0]);
    };
    if (custom || keys.some(k => customSection(placements.get(k)))) {
        values.sections = sections.map(s => {
            if (s.id !== dest) return {...s, items:strip(s.items)};
            return {...s, items:ordered(s.items), sort:manual ? 'manual' : s.sort};
        });
    }
    if (project) {
        const name = items[0].id;
        values.pinned = prefs.pinned.filter(p => p !== name);
        if (dest === 'pins') values.pinned.unshift(name);
        if (dest === 'projects') values.order = ordered(prefs.order.map(projectKey)).map(k => k.slice(8));
    }
    if (dest === 'pins') {
        values.pinOrder = ordered(prefs.pinOrder);
        if (manual) values.pinSort = 'manual';
    } else if (prefs.pinOrder.some(k => moving.has(k))) values.pinOrder = strip(prefs.pinOrder);
    if (into || dest === 'recent' || dest === 'merged') {
        const orders = {...prefs.orders};
        if (into) {
            for (const item of items) {
                const from = projectKey(item.project);
                if (from !== dest && orders[from]) orders[from] = strip(orders[from]);
            }
            values.folded = prefs.folded.filter(p => p !== into);
            values.hidden = prefs.hidden.filter(p => p !== into);
        }
        if (manual || orders[dest]) orders[dest] = ordered(orders[dest]);
        values.orders = orders;
    }
    if (into && manual) {
        const needed = values.orders[dest].indexOf(keys[keys.length-1]) + 1;
        if (needed > Math.max(4,expanded.get(into) || 4)) expanded.set(into, needed);
    }
    if (dest === 'recent' && manual) {
        recentLimit = Math.max(recentLimit, values.orders.recent.indexOf(keys[keys.length-1]) + 1);
    }
    const section = into ? placements.get(dest) || 'projects' : dest === 'merged' ? 'projects' : dest;
    if (section) values.collapsed = prefs.collapsed.filter(v => v !== section);
    if (project) {
        change(values);
    } else {
        placing = true;
        try {
            const result = await drifox.rpc('place', {session_ids:keys, pinned:dest === 'pins', project:into, values});
            apply(await drifox.rpc('data'));
            if (!result.ok) throw new Error('移动会话失败，请检查当前列表');
        } catch (e) { report(e); return; }
        finally { placing = false; }
    }
    clearSelection();
    if (created) revealSection(created.id);
}

function createSectionItem(items = [], before = 'recent') {
    return {label:'新建分区…',icon:'plus',action:() => editSection(null, items, before)};
}

async function editSection(section, items, before) {
    try {
        const {id, name} = await drifox.rpc('section_name', {name:section?.name || ''});
        if (!name) return;
        if (section) return change({sections:prefs.sections.map(s => s.id === section.id ? {...s,name} : s)});
        const created = {id, name, items:[], sort:'manual'};
        if (items.length) return placeItems(items, id, undefined, created);
        change({sections:[...prefs.sections, created], sectionOrder:insertKeys(sectionIds(), [id], before)});
        revealSection(id);
    } catch (e) { report(e); }
}

function placementItems(item) {
    const source = placements.get(entryKey(item));
    const items = dragItems(item);
    const targets = sectionIds().map(customSection).filter(s => s && s.id !== source);
    const children = targets.map(s => ({label:s.name, icon:'layout', action:() => placeItems(items,s.id)}));
    if (children.length) children.push('-');
    children.push(createSectionItem(items));
    const result = [{label:'移至分区',icon:'layout',children}];
    if (customSection(source)) result.push({label:'从分区中移除',action:() => placeItems(items,null)});
    return result;
}

function orderChoices(id) {
    const section = customSection(id);
    const manual = section ? section.sort === 'manual' : !!prefs.orders[id];
    function set(enabled) {
        if (section) {
            change({sections:prefs.sections.map(s => s.id !== id ? s :
                {...s, sort:enabled ? 'manual' : 'recent', items:completeOrder(id,s.items)})});
        } else {
            const orders = {...prefs.orders};
            if (enabled) orders[id] = completeOrder(id, orders[id]);
            else orders[id] = null;
            change({orders});
        }
    }
    return [{label:'手动排序', checked:manual, action:() => set(true)},
        {label:'最近更新', checked:!manual, action:() => set(false)}];
}

function sectionMenu(anchor, id) {
    const section = customSection(id);
    if (!section) return;
    menu(anchor, [
        {label:'编辑分区…',icon:'edit',action:() => editSection(section)},
        {label:'排序方式',icon:'sort',children:orderChoices(id)},
        ...markReadItems(null, id),
        {label:'归档聊天…',icon:'archive',action:() => act('archive_section',{section:id})},
        '-',
        createSectionItem([], id),
        {label:'移除分区',action:() => {
            if (state.sectionDraft?.section === id) act('clear_section_draft',{session_id:state.sectionDraft.id});
            change({sections:prefs.sections.filter(s => s.id !== id),
                sectionOrder:sectionIds().filter(v => v !== id), collapsed:prefs.collapsed.filter(v => v !== id)});
        }},
    ]);
}

const marked = new Set();
let selectionAnchor = '';
function isFoldingRow(row) {
    return folds.has('section:' + row.sectionId) || folds.has(row.foldProject) || !!pageMotion(row);
}
function canDragChat(row) {
    return row.kind === 'history' && !row.team && !row.temp && !isFoldingRow(row) && row.zone !== 'search';
}
function paintSelection() {
    for (const node of host.querySelectorAll('.history')) {
        node.classList.toggle('marked', !!node._item && marked.has(rowKey(node._item)));
    }
}
function clearSelection() {
    if (marked.size) { marked.clear(); paintSelection(); }
    selectionAnchor = '';
}
function selectForDrag(e, row) {
    const key = rowKey(row);
    if (e.shiftKey && selectionAnchor) {
        const start = list.items.findIndex(r => rowKey(r) === selectionAnchor);
        const end = list.items.findIndex(r => rowKey(r) === key);
        if (start >= 0) {
            marked.clear();
            for (const r of list.items.slice(Math.min(start,end), Math.max(start,end)+1)) {
                if (canDragChat(r)) marked.add(rowKey(r));
            }
            paintSelection();
            return true;
        }
    }
    if (!e.metaKey && !e.ctrlKey && !e.shiftKey) {
        clearSelection();
        selectionAnchor = key;
        return false;
    }
    selectionAnchor = key;
    if (!marked.delete(key)) marked.add(key);
    paintSelection();
    return true;
}

function dragItems(item) {
    if (!marked.has(rowKey(item))) return [item];
    const byId = new Map();
    for (const r of list.items) {
        if (canDragChat(r) && marked.has(rowKey(r))) byId.set(r.id, r);
    }
    return Array.from(byId.values());
}

// 抓取稳定的列表宿主。虚拟滚动过程中原行可能已经被回收。
let drag = null;
let suppressClick = false;
function beginDrag(e, item) {
    if (e.button !== 0 || isFoldingRow(item) || searchTop !== null || placing ||
        e.target.closest('.tool, .chat-side, .reset-filter, .label-actions')) return;
    cancelDrag();
    suppressClick = false;
    drag = {item, node:e.currentTarget, pointer:e.pointerId, startX:e.clientX, startY:e.clientY,
        x:e.clientX, y:e.clientY, items:dragItems(item)};
    document.addEventListener('pointermove', dragMove);
    document.addEventListener('pointerup', dragEnd);
    document.addEventListener('pointercancel', cancelDrag);
}

function cancelDrag() {
    const d = drag;
    if (!d) return;
    drag = null;
    document.removeEventListener('pointermove', dragMove);
    document.removeEventListener('pointerup', dragEnd);
    document.removeEventListener('pointercancel', cancelDrag);
    if (!d.ghost) return;
    suppressClick = true;
    window.setTimeout(() => { suppressClick = false; }, 100);
    if (d.frame != null) cancelAnimationFrame(d.frame);
    d.ghost.remove();
    d.indicator.remove();
    d.target?.classList.remove('drop-inside');
    d.node.classList.remove('drag-source');
    host.classList.remove('dragging');
    try { host.releasePointerCapture(d.pointer); } catch { /* 已释放 */ }
}

function dragMove(e) {
    const d = drag;
    if (!d || e.pointerId !== d.pointer) return;
    d.x = e.clientX;
    d.y = e.clientY;
    if (!d.ghost) {
        if (Math.hypot(d.x-d.startX, d.y-d.startY) < 6) return;
        try { host.setPointerCapture(d.pointer); } catch { /* 旧版宿主使用 document 事件 */ }
        if (slidingRow) stopCaptionSlide(slidingRow);
        host.classList.add('dragging');
        d.node.classList.add('drag-source');
        d.ghost = el('div', 'drag-ghost');
        d.ghost.append(el('span','caption', d.item.title));
        if (d.items.length > 1) d.ghost.append(el('span','drag-count',String(d.items.length)));
        d.indicator = el('div', 'drag-indicator');
        d.indicator.append(el('span', 'drag-dot'));
    }
    e.preventDefault();
    scheduleDrag(d);
}

// 同一帧只测最后一个指针位置。边缘滚动共用这次调度，换向或离开边缘时不沿用旧速度。
function scheduleDrag(d) {
    if (d.frame != null) return;
    d.frame = requestAnimationFrame(() => {
        d.frame = null;
        if (drag === d) updateDrag(d);
    });
}

// 子行共享父项目的分区槽位。分区或项目重排时插入线跨过下属的所有行。
function dropAt(d, row, offset, icon, top, height) {
    const source = d.item;
    const project = source.kind === 'project';
    const label = source.kind === 'label';
    const section = row.kind === 'label' ? row.id : row.sectionId;
    if (!section || isFoldingRow(row)) return null;
    const after = offset >= height / 2;
    const y = top + (after ? height : 0);
    function block(test) {
        const index = list.items.indexOf(row);
        let start = index, end = index+1;
        while (start > 0 && test(list.items[start-1])) start--;
        while (end < list.items.length && test(list.items[end])) end++;
        // 标题下半区可直接移至整个块之后，也能在下一块的上半区插入。
        const header = label ? row.kind === 'label' : row.kind === 'project';
        const below = header ? after : index-start+offset/height >= (end-start)/2;
        return {after:below, y:top + ((below ? end : start)-index)*height};
    }
    function around(dest, key, edge) {
        const keys = containerKeys.get(dest) || [];
        const at = keys.indexOf(key);
        if (at < 0) return null;
        return {dest, before:edge.after ? keys[at+1] ?? null : key, y:edge.y};
    }
    if (label) {
        const edge = block(r => (r.sectionId || r.id) === section);
        const ids = sectionIds();
        return {dest:'sections', before:edge.after ? ids[ids.indexOf(section)+1] ?? null : section, y:edge.y};
    }
    if (project && (section === 'recent' || (section === 'projects' && prefs.layout === 'merged'))) return null;
    if (row.kind === 'label' || row.kind === 'empty' || row.kind === 'draft') {
        if (!project && section === 'projects') {
            if (prefs.layout === 'merged') return {dest:'merged'};
            return d.items.some(r => placements.has(r.id)) ? {dest:null} : null;
        }
        return {dest:section};
    }
    if (row.kind === 'member' || row.temp) return null;
    const parent = row.kind === 'project' ? row.id : row.kind === 'more' && !row.zone ? row.id :
        row.kind === 'history' && !row.flat ? row.project : '';
    if (parent) {
        const key = projectKey(parent);
        if (!project && row.kind === 'project' && (icon || (offset >= 10 && offset < height-10))) {
            return {dest:key};
        }
        if (project || (row.kind === 'project' && section !== 'projects')) {
            const edge = block(r => r.sectionId === section && (
                (r.kind === 'project' || r.kind === 'more') ? r.id === parent : !r.flat && r.project === parent));
            return around(section, key, edge);
        }
        if (row.kind === 'project') {
            if (!after) return null;
            return {dest:key, before:containerKeys.get(key)?.[0] ?? null, y};
        }
        if (row.kind === 'more') return {dest:key, before:containerKeys.get(key)?.[row.count] ?? null, y:top};
        return around(key, row.id, {after, y});
    }
    if (row.kind === 'more') return {dest:'recent', before:containerKeys.get('recent')?.[row.count] ?? null, y:top};
    return around(section === 'projects' ? 'merged' : section, row.id, {after, y});
}

// 先读命中位置，再更新浮层，避免 elementFromPoint 强制提交刚修改的浮层布局。
function locateDrop(d, box, scroll = false) {
    if (d.x < box.left || d.x >= box.right || d.y < box.top || d.y >= box.bottom) return null;
    if (scroll) {
        const margin = Math.max(16, box.height*.03);
        const speed = d.y < box.top+margin ? -4 : d.y >= box.bottom-margin ? 4 : 0;
        if (speed) {
            const prev = host.scrollTop;
            host.scrollTop = prev + speed;
            if (prev !== host.scrollTop) scheduleDrag(d);
        }
    }
    if (d.item.kind !== 'label' && !host.scrollTop && d.y < box.top+12 &&
        !list.items.some(r => r.kind === 'label' && r.id === 'pins')) {
        return {dest:'pins', y:box.top+2, pinHint:true};
    }
    const hit = document.elementFromPoint(d.x,d.y);
    const node = hit?.closest('.list-item');
    const row = node?._item;
    if (!row) {
        const last = list.items[list.items.length-1];
        const y = box.top+list.items.length*rowHeight()-host.scrollTop;
        if (!last || !host.lastElementChild || d.y < y) return null;
        const dest = d.item.kind === 'label' ? 'sections' : last.sectionId || last.id;
        if (dest === 'projects' && d.item.kind !== 'project') return null;
        if (dest === 'recent' && d.item.kind === 'project') return null;
        return {dest,before:null,y};
    }
    const rect = node.getBoundingClientRect();
    const drop = dropAt(d, row, d.y-rect.top, !!hit.closest('.folder-glyph'), rect.top, rect.height);
    if (drop && drop.y == null) drop.target = node;
    return drop;
}

function updateDrag(d) {
    const box = host.getBoundingClientRect();
    const drop = locateDrop(d, box, true);
    const height = rowHeight();
    const x = Math.max(box.left+4, Math.min(d.x+10, box.right-160));
    let y = d.y+height+14 < box.bottom ? d.y+12 : d.y-height-12;
    if (drop && drop.y != null) {
        const gap = drop.y >= d.y ? d.y-42 : d.y+12;
        if (gap > box.top && gap+30 < box.bottom) y = gap;
        const left = isProjectKey(drop.dest) ? 26 : 8;
        const top = Math.max(box.top+1, Math.min(box.bottom-1,drop.y))-1;
        Object.assign(d.indicator.style, {display:'block', width:(box.width-left-14)+'px',
            transform:'translate('+(box.left+left)+'px,'+top+'px)'});
    } else d.indicator.style.display = 'none';
    if (d.target !== drop?.target) {
        d.target?.classList.remove('drop-inside');
        d.target = drop?.target;
        d.target?.classList.add('drop-inside');
    }
    d.ghost.style.transform = 'translate('+x+'px,'+y+'px)';
    if (!d.ghost.isConnected) document.body.append(d.ghost, d.indicator);
    // Servo 不会自动画省略号。首次显示和置顶提示切换时量一次，拖动中不按帧重排标题。
    const caption = drop?.pinHint ? '置顶 · ' + d.item.title : d.item.title;
    if (d.caption !== caption) {
        d.caption = caption;
        const label = d.ghost.firstChild;
        label.textContent = caption;
        const width = label.clientWidth;
        if (width && label.scrollWidth > width) {
            if (d.ctx === undefined) {
                try { d.ctx = document.createElement('canvas').getContext('2d'); }
                catch (_) { d.ctx = null; }
            }
            if (d.ctx) {
                d.ctx.font = getComputedStyle(label).font;
                label.textContent = fitSummary(caption, width, d.ctx);
            }
        }
    }
}

function dragEnd(e) {
    const d = drag;
    if (!d || d.pointer !== e.pointerId) return;
    if (d.ghost) {
        d.x = e.clientX;
        d.y = e.clientY;
        // 松手可能早于下一帧或在另一个项目上，按最终坐标提交，不再滚动。
        d.drop = locateDrop(d, host.getBoundingClientRect());
    }
    cancelDrag();
    if (!d.drop) return;
    const {dest,before} = d.drop;
    if (dest === 'sections') {
        const ids = sectionIds();
        const sectionOrder = insertKeys(ids, [d.item.id], before);
        if (sectionOrder.some((v,i) => v !== ids[i])) change({sectionOrder});
        return;
    }
    const currentRows = new Set(list.items.map(rowKey));
    if (d.items.some(item => !currentRows.has(rowKey(item)))) return;
    const keys = d.items.map(entryKey);
    const current = containerKeys.get(dest) || [];
    if (dest && keys.every(k => current.includes(k)) && (before === undefined ||
        insertKeys(current,keys,before).every((v,i) => v === current[i]))) return;
    clearSelection();
    placeItems(d.items, dest, before);
}

host.addEventListener('lostpointercapture', e => { if (e.target === host) cancelDrag(); });
window.addEventListener('blur', cancelDrag);
window.addEventListener('pagehide', cancelDrag);
document.addEventListener('visibilitychange', () => { if (document.hidden) cancelDrag(); });
document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && (drag || marked.size)) {
        e.preventDefault();
        e.stopImmediatePropagation();
        cancelDrag();
        clearSelection();
    }
}, true);
document.addEventListener('pointerdown', () => { suppressClick = false; }, true);
document.addEventListener('click', e => {
    // 仅拦截拖动松手产生的指针点击，键盘激活和无障碍点击的 detail 为 0。
    if (!suppressClick || e.detail === 0) return;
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
        createSectionItem([], 'projects'),
        {label:'筛选项目',icon:'folder',children:projectChoices()},
        {label:'排列方式',icon:'layout',children:layoutChoices()},
        {label:'聊天排序方式',icon:'sort',children:sorting.map(([key,label]) =>
            ({label,checked:key===prefs.sort,action:() => change({sort:key, orders:prefs.orders.recent ? {recent:prefs.orders.recent} : {}})}))},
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

function pinSortMenu(anchor) {
    menu(anchor, [
        createSectionItem([], 'pins'),
        {label:'手动排序', checked:prefs.pinSort === 'manual',
            action:() => change({pinSort:'manual',pinOrder:completeOrder('pins', prefs.pinOrder)})},
        {label:'最近更新', checked:prefs.pinSort === 'recent',action:() => change({pinSort:'recent'})},
    ]);
}

function markReadItems(project, section) {
    const ids = [];
    const scope = project ?? state.filter;
    for (const row of state.rows) {
        if (!row.unread || archiving.has(row.id)) continue;
        if (section && (placements.get(row.id) || placements.get(projectKey(row.project))) !== section) continue;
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
        createSectionItem(),
        {label:'聊天排序方式', icon:'sort', children:orderChoices('recent')},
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
    const reads = markReadItems(p);
    menu(anchor,[
        {label:pinned?'取消置顶项目':'置顶项目',icon:pinned?'unpin':'pin',action:() => togglePin({kind:'project',id:p})},
        {label:'本地项目设置',icon:'setting',action:() => projectAction('edit',p)},'-',
        ...placementItems({kind:'project',id:p}),
        ...reads,
        ...(reads.length ? [] : ['-']),
        {label:state.finder?'在 Finder 中显示':'打开项目目录',icon:'folder',action:() => projectAction('open_folder',p)},'-',
        {label:'更多操作',icon:'more-horizontal',children:[
            {label:'复制项目路径',icon:'copy',action:() => copyProjectPath(p)},
            {label:'导出项目包',icon:'external',action:() => projectAction('export_archive',p)},'-',
            {label:'归档聊天',icon:'archive',action:() => projectAction('archive_chats',p)},
            {label:'移除项目',icon:'close',danger:true,action:() => projectAction('delete_project',p)},
        ]},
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
        const targets = state.projects.filter(p => p !== item.project || placements.has(item.id));
        menu(anchor,[
            {label:item.pinned?'取消置顶':'置顶',icon:'pin',action:() => togglePin(item)},
            {label:'重命名会话…', icon:'edit', action:() => act('rename',{session_id:sid})},
            {label:item.unread?'标记为已读':'标记为未读',
                action:() => act('mark_read',{session_ids:[sid],read:!!item.unread})},
            ...placementItems(item),
            ...(targets.length ? [{label:'移动到项目',icon:'folder',children:targets.map(p =>
                ({label:nameOf(p),action:() => placeItems(dragItems(item), projectKey(p))}))}] : []),'-',
            {label:'归档',icon:'archive',action:() => act('archive',{session_id:sid}, item.id)},
        ]);
    }
}

// 键不变时只触碰受影响的位置。项目分组会把选中项提到分页末尾，此时需要重新投影。
function patchProjected(kind, id, fields) {
    if (searchIndexPending) {
        indexProjected(list.items);
        searchIndexPending = false;
    }
    const indexes = projected[kind].get(id);
    if (indexes === undefined) return;
    for (const i of typeof indexes === 'number' ? [indexes] : indexes) {
        const item = list.items[i];
        if (Object.keys(fields).every(k => fields[k] === item[k])) continue;
        list.patch(i, {...item, ...fields});
    }
}

function applyDelta(delta) {
    if (state.tab !== 'history' || (state.rev != null && delta.rev <= state.rev)) return;
    if (delta.reload || state.rev == null || delta.base > state.rev) {
        // 文档重建或桥接消息有缺口，先恢复完整模型。
        drifox.rpc('data').then(apply).catch(report);
        return;
    }
    if (delta.fronts) {
        // 在副本上依次回放同一拍的续聊和新建。文档已换过列表时直接取权威快照。
        const rows = state.rows.slice();
        for (const {remove, drop, row} of delta.fronts) {
            const old = drop && rows[remove];
            const mismatch = drop ? old?.id !== drop : remove !== rows.length;
            if (mismatch || old?.team || old?.members?.length || row.team || row.members?.length
                || (drop !== row.id && stateRowById.has(row.id)) || stateRowById.size !== state.rows.length) {
                drifox.rpc('data').then(apply).catch(report);
                return;
            }
            if (drop) rows.splice(remove, 1);
            rows.unshift(row);
        }
        apply({...state, rows, rev:delta.rev, windowId:delta.windowId}, delta);
        return;
    }
    let regroup = false;
    for (const [id, fields] of Object.entries(delta.edits || {})) {
        const row = stateRowById.get(id);
        if (!row) continue;
        if (searchTop !== null || (prefs.sort === 'title' && 'title' in fields)) regroup = true;
        if ('title' in fields) {
            titleOrders.delete(projectKey(row.project));
            titleOrders.delete('merged');
        }
        Object.assign(row, fields);
        if (!regroup) patchProjected('history', id, fields);
    }
    const previous = selectedRow;
    selectHistoryRow(delta.id);
    state.rev = delta.rev;
    if (state.windowId !== delta.windowId) {
        // 与切换窗口的完整快照保持相同的搜索、拖拽和滚动语义。
        resetListContext(state.embedded);
        state.windowId = delta.windowId;
        draw();
        return;
    }
    if (regroup) { draw(); return; }
    if (previous === selectedRow) return;
    const outside = row => row && limitedProjects.get(row.project)?.has(row.id) === false;
    if (outside(previous) || outside(selectedRow)) {
        draw();
        return;
    }
    if (previous) patchProjected('history', previous.id, {selected:false});
    if (selectedRow) patchProjected('history', selectedRow.id,
        {selected:!selectedRow.team || !teams.has(teamKey(selectedRow))});
}
drifox.on('delta', applyDelta);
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
    const affected = new Set();
    let regroup = false;
    function updateStatus(item, key, value) {
        // 未读与运行状态是独立条件。只在进出当前筛选集合时才需要重排。
        const check = statusFilter && !regroup;
        const matched = check && matchesStatus(item);
        item[key] = value;
        if (check && matched !== matchesStatus(item)) regroup = true;
    }
    function beforeChange(row) {
        if (!row || row.temp || archiving.has(row.id) || affected.has(row) || searchTop !== null) return;
        const bucket = projectCounts.get(row.project);
        if (!bucket) return;
        affected.add(row);
        addRowCounts(bucket, row, -1);
    }
    for (const id in rowStates) {
        const row = stateRowById.get(id);
        if (!row) { pendingState.rows[id] = rowStates[id]; continue; }
        delete pendingState.rows[id];
        if (row.state !== rowStates[id]) {
            beforeChange(row);
            updateStatus(row, 'state', rowStates[id]);
        }
    }
    for (const id in memberStates) {
        const member = stateMemberById.get(id);
        if (!member) { pendingState.members[id] = memberStates[id]; continue; }
        delete pendingState.members[id];
        if (member.state !== memberStates[id]) {
            beforeChange(memberOwners.get(id));
            updateStatus(member, 'state', memberStates[id]);
        }
    }
    for (const id in unreadRows) {
        const row = stateRowById.get(id);
        if (!row) { pendingState.unreadRows[id] = !!unreadRows[id]; continue; }
        delete pendingState.unreadRows[id];
        if (!!row.unread !== !!unreadRows[id]) updateStatus(row, 'unread', !!unreadRows[id]);
    }
    for (const id in unreadMembers) {
        const member = stateMemberById.get(id);
        if (!member) { pendingState.unreadMembers[id] = !!unreadMembers[id]; continue; }
        delete pendingState.unreadMembers[id];
        if (!!member.unread !== !!unreadMembers[id]) updateStatus(member, 'unread', !!unreadMembers[id]);
    }
    if (regroup) {
        draw();
        return;
    }
    const projects = new Set();
    for (const row of affected) {
        addRowCounts(projectCounts.get(row.project), row, 1);
        projects.add(row.project);
    }
    for (const name of projects) {
        const counts = projectCounts.get(name);
        patchProjected('project', name, {runCount:counts.running, waitCount:counts.waiting, errCount:counts.error});
    }
    for (const id of new Set([...Object.keys(rowStates), ...Object.keys(unreadRows)])) {
        const row = stateRowById.get(id);
        if (row) patchProjected('history', id, {state:row.state, unread:!!row.unread});
    }
    for (const id of new Set([...Object.keys(memberStates), ...Object.keys(unreadMembers)])) {
        const member = stateMemberById.get(id);
        if (member) patchProjected('member', id, {state:member.state, unread:!!member.unread});
    }
    if (folds.size || movingRows.length) syncFoldRows();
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
    const openSections = collapsed.filter(v => v !== (placements.get(projectKey(p)) || 'projects'));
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
    const data = {...state};
    state.rev = undefined;
    apply(data);
    refreshChromeIcons();
};
