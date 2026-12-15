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
let query = '';
let visualRevision = 0;
let exitingProject = null;
let exitingRows = [];
let exitTimer = null;
let scrollTimer = null;
const search = kit.search({placeholder:'搜索会话', label:'搜索会话', onInput: value => {
    query = value.trim().toLowerCase();
    host.scrollTop = 0;
    draw();
}});
const projectOverview = control('项目纵览', 'folder', e => menu(e.currentTarget, overviewMenu()));
const closeButton = control('关闭', 'close', () => act('close'));
let renderedFootTab = null;
root.append(head, host, foot);
head.append(search, projectOverview, closeButton);
const list = kit.list(host, {
    key: item => item.kind + ':' + item.id,
    render: renderRow,
    equal: sameTreeItem,
    revision: () => visualRevision,
    virtualThreshold: 100,
});
host.addEventListener('scroll', () => {
    host.classList.add('scrolling');
    document.dispatchEvent(new Event('drifox-scrollbar-refresh'));
    window.clearTimeout(scrollTimer);
    scrollTimer = window.setTimeout(() => {
        host.classList.remove('scrolling');
        document.dispatchEvent(new Event('drifox-scrollbar-refresh'));
        scrollTimer = null;
    }, 700);
}, {passive:true});

function control(label, glyph, action, cls = 'tool') {
    const b = el('button', cls);
    b.type = 'button';
    b.title = label;
    b.setAttribute('aria-label', label);
    if (glyph) b.append(icon(glyph, cls === 'tool' ? 17 : 18));
    if (cls !== 'tool') b.append(el('span', 'caption', label));
    b.onclick = action;
    return b;
}

function projectGlyph(folded) {
    const glyph = el('span', 'folder-glyph' + (folded ? ' folded' : ' open'));
    glyph.setAttribute('aria-hidden', 'true');
    return glyph;
}

function fit(text, cls) {
    const span = el('span', cls, text);
    span.dataset.fit = '';
    span.dataset.query = query;
    return span;
}

function report(error) {
    kit.toast(error.message || String(error), {tone:'danger'});
}

function sameTreeItem(a, b) {
    if (a === b) return true;
    if (!a || !b) return false;
    const aKeys = Object.keys(a);
    const bKeys = Object.keys(b);
    if (aKeys.length !== bKeys.length) return false;
    return aKeys.every(key => {
        if (!Object.hasOwn(b, key)) return false;
        if (key !== 'members') return Object.is(a[key], b[key]);
        const left = a.members || [];
        const right = b.members || [];
        return left.length === right.length && left.every((member, i) => sameTreeItem(member, right[i]));
    });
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

async function act(method, args = {}) {
    try {
        const result = await drifox.rpc(method, args);
        if (!result.ok) throw new Error('操作未生效，请刷新后重试');
        if (method !== 'close') apply(await drifox.rpc('data'));
    } catch (e) { report(e); }
}

function projectAction(action, project) {
    return act('project', {action, project});
}

function apply(data) {
    if (state.tab !== data.tab || state.windowId !== data.windowId || state.filter !== data.filter) {
        search.set('');
        query = '';
        host.scrollTop = 0;
        callbacks = [];
    }
    Object.assign(state, data);
    prefs = {pinned:[], folded:[], hidden:[], aliases:{}, sort:'recent', layout:'group', ...state.preferences};
    const archive = state.tab === 'archived';
    search.querySelector('.hint').textContent = archive ? '搜索归档' : '搜索会话';
    if (renderedFootTab !== state.tab) {
        foot.textContent = '';
        foot.append(control(archive ? '全部聊天' : '已归档', archive ? 'inbox' : 'archive',
            () => switchTab(archive ? 'history' : 'archived'), 'archive-link'));
        renderedFootTab = state.tab;
    }
    draw();
}

function switchTab(tab) {
    drifox.rpc('switch_tab', {tab}).then(apply).catch(report);
}

function filterProject(value) {
    drifox.rpc('filter_project', {value}).then(apply).catch(report);
}

function change(values) {
    Object.assign(prefs, values);
    if ('layout' in values) {
        if (exitTimer) window.clearTimeout(exitTimer);
        exitTimer = null;
        exitingProject = null;
        exitingRows = [];
        host.scrollTop = 0;
    }
    draw();
    drifox.rpc('preferences', {values:prefs}).then(result => {
        if (!result.ok) report('侧栏偏好未能保存');
    }).catch(report);
}

function toggle(key, value) {
    const items = new Set(prefs[key]);
    if (!items.delete(value)) items.add(value);
    change({[key]:Array.from(items)});
}

function nameOf(project) {
    return Object.hasOwn(prefs.aliases, project) ? prefs.aliases[project] : project;
}

function matches(...fields) {
    return fields.some(field => field && field.toLowerCase().includes(query));
}

function pushChatRows(result, rows) {
    for (const row of rows) {
        if (!row.team) {
            result.push(row);
            continue;
        }
        const opened = teams.has(teamKey(row)) || Boolean(query);
        result.push({...row, opened, selected:row.selected && !opened});
        if (opened) {
            for (const member of row.members) {
                result.push({...member, kind:'member', project:row.project, desc:member.title, title:member.name});
            }
        }
    }
}

function mergedRows() {
    const projects = state.filter !== state.filterAll
        ? [state.filter]
        : state.projects.filter(p => !prefs.hidden.includes(p));
    const allowed = new Set(projects);
    const pins = [];
    const rest = [];
    for (const row of state.rows) {
        if (!allowed.has(row.project)) continue;
        if (query && !matches(row.title, row.desc, row.project, nameOf(row.project), row.branch,
            ...row.members.flatMap(m => [m.name,m.title]))) continue;
        (row.pinned ? pins : rest).push(row);
    }
    if (prefs.sort === 'oldest') rest.reverse();
    if (prefs.sort === 'title') rest.sort((a,b) => a.title.localeCompare(b.title,'zh'));
    const result = [];
    if (pins.length) {
        result.push({id:'pins', kind:'label', title:'置顶'});
        pushChatRows(result, pins.map(row => ({...row, flat:true})));
    }
    result.push({id:'projects', kind:'label', title:'全部会话', filter:state.filter});
    pushChatRows(result, rest.map(row => ({...row, flat:true})));
    return result;
}

function treeRows() {
    if (prefs.layout === 'merged') return mergedRows();
    const filtered = state.filter !== state.filterAll;
    const projects = filtered ? [state.filter] : state.projects.filter(p => !prefs.hidden.includes(p));
    const groups = new Map(projects.map(name => [name, []]));
    const pins = [];
    for (const row of state.rows) {
        if (!groups.has(row.project)) continue;
        if (query && !matches(row.title, row.desc, row.project, nameOf(row.project), row.branch,
            ...row.members.flatMap(m => [m.name,m.title]))) continue;
        (row.pinned ? pins : groups.get(row.project)).push(row);
    }
    const result = [];
    if (pins.length) result.push({id:'pins', kind:'label', title:'置顶'}, ...pins);
    result.push({id:'projects', kind:'label', title:'项目', filter:state.filter});
    const order = new Map(prefs.pinned.map((p,i) => [p,i]));
    projects.sort((a,b) => (order.get(a) ?? Infinity) - (order.get(b) ?? Infinity));
    for (const project of projects) {
        const rows = groups.get(project);
        if (query && !rows.length && !matches(project, nameOf(project))) continue;
        const folded = prefs.folded.includes(project) && !query;
        result.push({id:project, kind:'project', folded, title:nameOf(project), pinned:prefs.pinned.includes(project)});
        if (folded) {
            if (exitingProject === project) result.push(...exitingRows);
            continue;
        }
        if (prefs.sort === 'oldest') rows.reverse();
        if (prefs.sort === 'title') rows.sort((a,b) => a.title.localeCompare(b.title,'zh'));
        const limit = query ? rows.length : Math.max(4, expanded.get(project) || 4);
        const full = limit >= rows.length;
        const visible = rows.slice(0, limit);
        const current = rows.find(r => r.selected);
        if (current && !visible.includes(current)) visible[visible.length - 1] = current;
        pushChatRows(result, visible);
        if (!query && rows.length > 4) result.push({id:project, kind:'more', full, count:visible.length});
    }
    if (query && result.length === 1) result.push({id:'empty', kind:'empty', title:'没有匹配的会话'});
    return result;
}

function draw() {
    if (!prefs.hidden) return;
    const archive = state.tab === 'archived';
    const filtered = state.filter !== state.filterAll;
    const rows = archive
        ? state.rows.filter(r => (!filtered || r.project === state.filter) && matches(r.title, r.desc))
        : treeRows();
    if (archive) rows.unshift({id:'archive', kind:'label', title:'已归档'});
    if (rows.length === 1) rows.push({id:'none',kind:'empty',title:query ? '没有匹配的会话' :
        archive ? '暂无归档会话' :
        prefs.layout === 'merged' ? '通过筛选恢复项目，或点击 ＋ 新建会话'
        : '通过筛选恢复项目，或点击 ＋ 新建项目'});
    const height = Math.max(32,Math.round(parseFloat(getComputedStyle(root).fontSize) * 2.38));
    host.style.setProperty('--row-height', height + 'px');
    const previousKeys = new Set(list.items.map(item => item.kind + ':' + item.id));
    list.update(rows.map(item => previousKeys.has(item.kind + ':' + item.id) ? item : {...item, entering:true}), height);
    for (const node of host.querySelectorAll('[data-fit]')) node.dataset.query = query;
}

function renderRow(node, item) {
    node.textContent = '';
    node.oncontextmenu = null;
    node.className = 'list-item ' + (node.classList.contains('virtual') ? 'virtual ' : '') +
        item.kind + (item.entering ? ' entering' : '') + (item.exiting ? ' exiting' : '');
    if (item.kind === 'label') {
        node.append(el('span','grow',item.title));
        if (item.id === 'projects') {
            if (state.filter !== state.filterAll) {
                node.append(control('全部项目','close',() => filterProject(state.filterAll),'reset-filter'));
            }
            node.append(control('筛选与整理项目','sliders', e => settingsMenu(e.currentTarget)),
                prefs.layout === 'merged'
                    ? control('新建会话','plus',() => act('new_session'))
                    : control('新建项目','plus',() => projectAction('pick_folder')));
        }
    } else if (item.kind === 'empty') {
        node.append(el('span','empty-message',item.title));
    } else if (item.kind === 'more') {
        node.append(control(item.full ? '收起显示' : '展开更多', null, () => {
            if (item.full) expanded.delete(item.id);
            else expanded.set(item.id, item.count + 4);
            draw();
        },'indent'));
    } else if (item.kind === 'project') {
        const p = item.id;
        const b = control(item.title,null,() => {
            if (query) { search.set(''); query = ''; }
            toggleProjectFold(p);
        },'project-name');
        b.prepend(projectGlyph(item.folded));
        b.title = p;
        // 置顶项目会在标题后追加 pin SVG，不能用 lastChild 作为可截断文本节点。
        const caption = b.querySelector('.caption');
        if (caption) caption.dataset.fit = '';
        b.setAttribute('aria-expanded',String(!item.folded));
        if (item.pinned) b.append(icon('pin',13));
        const more = control('更多项目操作','more',e => projectMenu(e.currentTarget,p));
        node.append(b,more,control('新建会话','compose',() => act('new_session',{project:p})));
        node.oncontextmenu = e => {e.preventDefault(); e.stopPropagation(); projectMenu({x:e.clientX, y:e.clientY}, p);};
    } else if (item.kind === 'member') {
        const b = control(item.name,null,() => act('select',{session_id:item.id}),'member-row');
        b.title = [item.name,item.desc].filter(Boolean).join(' · ');
        b.lastChild.dataset.fit = '';
        b.lastChild.dataset.query = query;
        if (item.selected) {
            node.classList.add('current');
            b.setAttribute('aria-current','true');
        }
        node.append(b);
    } else {
        renderChat(node,item);
    }
}

function toggleProjectFold(project) {
    if (exitTimer) window.clearTimeout(exitTimer);
    const isFolded = prefs.folded.includes(project);
    if (!isFolded) {
        const projectIndex = list.items.findIndex(row => row.kind === 'project' && row.id === project);
        exitingRows = [];
        for (let i = projectIndex + 1; i < list.items.length; i += 1) {
            const row = list.items[i];
    if (row.kind === 'project' || row.kind === 'label') break;
            exitingRows.push({...row, entering:false, exiting:true});
        }
        exitingProject = project;
    } else {
        exitingProject = null;
        exitingRows = [];
    }
    toggle('folded', project);
    if (!isFolded) {
        exitTimer = window.setTimeout(() => {
            exitingProject = null;
            exitingRows = [];
            exitTimer = null;
            draw();
        }, 150);
    }
}

function chatActions(item) {
    const box = el('div', 'chat-actions');
    const add = (label, glyph, action) => {
        const btn = el('button', 'row-action');
        btn.type = 'button';
        btn.title = label;
        btn.setAttribute('aria-label', label);
        btn.append(icon(glyph, 15));
        btn.onclick = action;
        box.append(btn);
    };
    if (item.path) {
        add('恢复会话', 'refresh', () => act('restore', {path:item.path}));
        add('彻底删除', 'trash', () => act('delete_archived', {path:item.path}));
    } else if (item.team) {
        add('恢复团队', 'refresh', () => act('team', {action:'restore', run_id:item.team}));
        add('归档团队', 'archive', () => act('team', {action:'archive', run_id:item.team}));
    } else {
        add(item.pinned ? '取消置顶' : '置顶', 'pin',
            () => act('pin', {session_id:item.id, pinned:!item.pinned}));
        add('归档', 'archive', () => act('archive', {session_id:item.id}));
    }
    return box;
}

function renderChat(node,item) {
    const b = control(item.title, item.pinned ? 'pin' : item.team ? 'team' : null, () => {
        if (item.team) {
            const key = teamKey(item);
            if (query) { search.set(''); query = ''; }
            if (item.opened) teams.delete(key);
            else teams.add(key);
            draw();
        } else if (item.path) chatMenu(b,item);
        else act('select',{session_id:item.id});
    }, item.pinned || item.path || item.flat ? 'pick' : 'pick indent');
    b.title = [item.title,item.project,item.branch,item.desc].filter(Boolean).join(' · ');
    b.replaceChild(fit(item.title,'caption'),b.lastChild);
    if (item.selected) {
        node.classList.add('current');
        b.setAttribute('aria-current','true');
    }
    if (item.team) {
        b.classList.add('team');
        b.setAttribute('aria-expanded', String(item.opened));
        b.append(el('span','member-count',item.members.length+' 人'), icon('chevron',12));
    }
    const side = el('div', 'chat-side');
    side.append(el('span', 'time', item.meta.replace('分钟前','分').replace('小时前','时').replace('天前','天')));
    side.append(chatActions(item));
    node.append(b, side);
    node.oncontextmenu = e => {e.preventDefault(); e.stopPropagation(); chatMenu({x:e.clientX, y:e.clientY}, item);};
}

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
        const {label, icon, checked, children, action} = item;
        if (children) return {label, icon, children: children.map(describe)};
        return {label, icon, checked, index: callbacks.push(action) - 1};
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
    const sorting = [['recent','最近更新'],['oldest','最早更新'],['title','按标题']];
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
        {label:'重命名项目…',icon:'edit',action:() => projectAction('alias',p)},'-',
        {label:state.finder?'在 Finder 中显示':'打开项目目录',icon:'folder',action:() => projectAction('open_folder',p)},
        {label:'导出项目包',icon:'external',action:() => projectAction('export_archive',p)},'-',
        {label:'归档聊天…',icon:'archive',action:() => projectAction('archive_chats',p)},'-',
        {label:prefs.hidden.includes(p)?'恢复到侧栏':'移出侧栏',icon:'close',action:() => {
            toggle('hidden',p);
            if (state.filter === p) filterProject(state.filterAll);
        }},
    ]);
}

function chatMenu(anchor,item) {
    const sid = item.id;
    if (item.path) {
        menu(anchor,[
            {label:'恢复会话',icon:'refresh',action:() => act('restore',{path:item.path})},'-',
            {label:'彻底删除…',icon:'trash',danger:true,action:() => act('delete_archived',{path:item.path})},
        ]);
    } else if (item.team) {
        menu(anchor,[
            {label:'恢复整个团队',icon:'team',action:() => act('team',{action:'restore',run_id:item.team})},
            '-',
            {label:'归档整个团队',icon:'archive',action:() => act('team',{action:'archive',run_id:item.team})},
        ]);
    } else {
        const targets = state.projects.filter(p => p!==item.project);
        menu(anchor,[
            {label:item.pinned?'取消置顶':'置顶',icon:'pin',action:() => act('pin',{session_id:sid,pinned:!item.pinned})},
            ...(targets.length ? [{label:'移动到项目',icon:'folder',children:targets.map(p =>
                ({label:nameOf(p),action:() => moveChat(item,p)}))}] : []),'-',
            {label:'归档',icon:'archive',action:() => act('archive',{session_id:sid})},
        ]);
    }
}

drifox.on('data',apply);
drifox.on('load-error',message => {
    host.textContent = '';
    host.append(control(message+'，点击重试','refresh',() => drifox.rpc('data').then(apply).catch(report),'retry'));
});
drifox.on('project-panel',open => {
    if (open) menu(head, projectChoices());
});
drifox.on('reveal-project',p => {
    if (prefs.folded.includes(p) || prefs.hidden.includes(p)) {
        change({folded:prefs.folded.filter(v=>v!==p),hidden:prefs.hidden.filter(v=>v!==p)});
    }
    const index = list.items.findIndex(r=>r.kind==='project' && r.id===p);
    if (index<0) return;
    if (list.isVirtual()) list.scrollToIndex(index);
    else host.children[index]?.scrollIntoView({block:'nearest'});
});
document.addEventListener('keydown',e => {
    if (e.key === '/' && e.target!==search.input) {
        e.preventDefault();
        search.focus();
    }
});
function refreshChromeIcons() {
    for (const [button, glyph, size] of [
        [projectOverview, 'folder', 17],
        [closeButton, 'close', 17],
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
    apply(state);
    refreshChromeIcons();
};
