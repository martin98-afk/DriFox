/* 桌面侧栏和远程页面共用的会话树投影。只读数据，不依赖 WebChannel 或 DOM。 */
const state = {tab:'history', rows:[], projects:[], preferences:{}};
const expanded = new Map();
const teams = new Set();
const teamKey = row => JSON.stringify([row.project, row.team]);
let prefs = {};
let pendingPrefs = {};
const archiving = new Set();
const folds = new Map();
let stateRowById = new Map();
const limitedProjects = new Map();
let projectCounts = new Map();
const sectionCounts = new Map();
const rowSections = new Map();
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


function readPreferences() {
    prefs = {pinned:[], folded:[], hidden:[], aliases:{}, sort:'recent', layout:'group', order:[], collapsed:[],
        pinSort:'recent', pinOrder:[], sections:[], sectionOrder:[], orders:{}, ...state.preferences, ...pendingPrefs};
}


function nameOf(project) {
    return Object.hasOwn(prefs.aliases, project) ? prefs.aliases[project] : project;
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
    // 本轮投影共用偏好索引。筛选单个项目时保留显式指定的隐藏项目。
    const hidden = new Set(prefs.hidden);
    const foldedProjects = new Set(prefs.folded);
    const pinnedProjects = new Set(prefs.pinned);
    const projects = filtered ? [state.filter]
        : hidden.size ? state.projects.filter(p => !hidden.has(p)) : state.projects.slice();
    orderedKeys(projects, prefs.order, Infinity);
    const groups = new Map(projects.map(name => [name, []]));
    const countsByProject = projectStateCounts();
    projectCounts = countsByProject;
    sectionCounts.clear();
    rowSections.clear();
    placements.clear();
    containerKeys.clear();
    for (const section of prefs.sections) {
        for (const key of section.items) placements.set(key, section.id);
    }
    for (const name of pinnedProjects) placements.set(projectKey(name), 'pins');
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
    // 置顶区已展示的会话不再占用最近名额；折叠置顶区时仍可从最近进入。
    const orderedRecent = [...temp, ...sortedChats(recent, 'recent')];
    const recentCandidates = folded('pins') ? orderedRecent : orderedRecent.filter(row => !row.pinned);
    const recentRows = recentChatRows(recentCandidates);
    const continuing = merged && !folded('recent') && prefs.sort === 'recent';
    const recentIds = new Set(recentRows.filter(row => row.kind === 'history').map(row => row.id));
    if (merged) rest = sortedChats(rest, 'merged');
    containerKeys.set('projects', home);

    // 统计归属用未分页的源行，不能累加项目徽章（它包含已移到别处分区的会话）。
    function countSectionRow(id, row) {
        let ids = rowSections.get(row);
        if (!ids) rowSections.set(row, ids = []);
        ids.push(id);
        let bucket = sectionCounts.get(id);
        if (!bucket) sectionCounts.set(id, bucket = {running:0, waiting:0, error:0});
        addRowCounts(bucket, row, 1);
    }
    function addSection(id, title, rows, extra) {
        const counts = sectionCounts.get(id);
        result.push(sectionLabel(id, title, folded(id), {
            runCount:counts?.running || 0, waitCount:counts?.waiting || 0, errCount:counts?.error || 0, ...extra,
        }));
        const visible = folded(id) && !folds.has('section:' + id) ? [] : rows;
        for (const row of visible) {
            row.sectionId = id;
            result.push(row);
        }
    }
    function pushProjectRows(result, project, rows, counts) {
        const folded = foldedProjects.has(project);
        // 置顶或移入分区的会话不在 rows 中，但仍有项目计数桶。
        result.push({id:project, kind:'project', folded, empty:!counts, title:nameOf(project),
            pinned:pinnedProjects.has(project),
            runCount: counts ? counts.running : 0, waitCount: counts ? counts.waiting : 0,
            errCount: counts ? counts.error : 0});
        if (!rows.length || (folded && !folds.has(projectKey(project)))) return;
        const limit = Math.max(4, expanded.get(project) || 4);
        const full = limit >= rows.length;
        const visible = full ? rows : rows.slice(0, limit);
        if (!full) {
            limitedProjects.set(project, new Set(visible.map(r => r.id)));
            const current = rows.find(r => r.selected);
            if (current && !visible.includes(current)) visible[visible.length - 1] = current;
        }
        pushChatRows(result, visible);
        if (rows.length > 4) result.push({id:project, kind:'more', full, count:visible.length,
            remaining:rows.length-visible.length});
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
            for (const row of recentCandidates) countSectionRow(id, row);
            addSection(id, '最近', recentRows);
        } else if (id === 'projects') {
            const show = !folded(id) || folds.has('section:' + id);
            if (merged) {
                const remaining = continuing ? rest.filter(row => !recentIds.has(row.id)) : rest;
                for (const row of remaining) countSectionRow(id, row);
                if (show) {
                    pushChatRows(rows, remaining, true);
                    if (continuing && !remaining.length && recentRows.length) {
                        rows.push({id:'end', kind:'empty', title:'没有更早的会话'});
                    }
                }
            } else {
                for (const key of home) {
                    for (const row of groups.get(key.slice(8))) countSectionRow(id, row);
                    if (show) addProject(rows, key);
                }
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
                if (isProjectKey(key)) {
                    for (const row of groups.get(key.slice(8))) countSectionRow(id, row);
                    addProject(rows, key);
                } else {
                    const row = stateRowById.get(key);
                    countSectionRow(id, row);
                    pushChatRows(rows, [row], true, id);
                }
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
