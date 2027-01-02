/* Plugin Hub: compact plugin cards, search, a persistent create tile, stable keyed rows. */
const root = document.getElementById('root');
const head = el('div', 'hub-head');
head.setAttribute('data-drifox-titlebar', '');
const search = kit.search({placeholder:'搜索插件', label:'搜索插件', onInput: value => {
    query = value.trim().toLowerCase();
    body.scrollTop = grid.scrollTop = 0;
    render();
}});
const searchHint = search.querySelector('.hint');
const count = el('span', 'hub-count');
count.setAttribute('aria-live', 'polite');
search.append(el('kbd', 'hub-key', '/'));
const close = kit.button('', {variant:'ghost', icon:'close', title:'关闭插件扩展', size:'sm', onClick:() => call('close')});
const body = el('div', 'hub-body');
const grid = el('div', 'hub-grid');
const empty = el('div', 'hub-empty');
const emptyTitle = el('strong');
const emptyHint = el('span');
const reset = kit.button('查看全部', {variant:'ghost', onClick:() => search.querySelector('.clear').click()});
const market = kit.button('打开插件市场', {onClick:() => {
    const entry = marketEntry();
    if (entry) call('activate', {kind:entry.kind, key:entry.key, plugin:entry.plugin});
}});
reset.classList.add('hub-reset');
market.classList.add('hub-market');
const emptyActions = el('div', 'hub-empty-actions');
emptyActions.append(reset, market);
empty.append(emptyTitle, emptyHint, emptyActions);
empty.hidden = true;
body.append(grid, empty);
head.append(search, count, close);
root.append(head, body);
let entries = [];
let regularCount = 0;
// 停靠栏首帧可能只有几像素宽。Servo 恢复隐藏视图时媒体查询会滞后，
// 用同一份可见宽度决定分列、卡片动作和创作框，跨断点才改 class。
function syncWidth() {
    const w = window.innerWidth;
    const single = w <= 400;
    root.classList.toggle('one-column',single);
    root.classList.toggle('compact-tiles',w <= 286 || (!single && w <= 552));
    root.classList.toggle('compact-actions', w <= 321 || (!single && w <= 640));
    root.classList.toggle('small-art',w <= 299);
    root.classList.toggle('mini-art',w <= 253);
    root.classList.toggle('text-only',w <= 200);
    root.classList.toggle('compact-form',w <= 325);
    root.classList.toggle('wide-form',w >= 580);
    root.classList.toggle('two-choices',w <= 286);
    root.classList.toggle('vertical-choices',w <= 328 || (w >= 580 && w <= 710));
    return single ? 1 : 2;
}
let columns = syncWidth();
let query = '';
const list = kit.list(grid, {
    rowHeight: 70,
    key: row => row.id,
    equal: sameRow,
    render: renderRow,
    virtualThreshold: 80,
});

function sameTile(a, b) {
    return Boolean(a && b && a.id === b.id && a.key === b.key && a.title === b.title && a.plugin === b.plugin &&
        a.kind === b.kind && a.searchOnly === b.searchOnly && a.launcher === b.launcher && a.editable === b.editable && a.container === b.container && a.badge === b.badge && a.icon === b.icon &&
        (a.places || []).join('|') === (b.places || []).join('|'));
}
function sameRow(a, b) {
    return Boolean(a && b && a.tiles.length === b.tiles.length &&
        a.tiles.every((tile, i) => sameTile(tile, b.tiles[i]) && tile.pinned === b.tiles[i].pinned));
}
// 内置功能的常用叫法。第三方插件可通过清单描述和界面位置参与搜索。
const aliases = new Map([
    ['system-cleaner', '清缓存 清除缓存 清理缓存 清理垃圾 释放内存 磁盘空间'],
    ['plugin-marketplace', '插件商店 应用商店 安装插件 下载插件 更新插件'],
    ['system-browser', '上网 打开网页 浏览网页 网址'],
    ['assistant_hub', '新建助手 切换助手 人格 角色 记忆 子代理'],
    ['worktree-manager', 'git 分支 工作目录 worktree'],
    ['agent-trace', 'agent_trace 运行记录 执行过程 调用记录'],
]);
function marketEntry() {
    return entries.find(item => item.plugin === 'plugin-marketplace' && item.kind === 'card');
}
function tiles() {
    const create = {id:'create-plugin', create:true, title:'创建插件'};
    if (!query) return [create, ...entries.filter(item => !item.searchOnly)];
    const words = query.split(/\s+/);
    const matches = [];
    for (const item of entries) {
        const title = item.title.toLowerCase();
        const identity = [title, item.plugin].join(' ').toLowerCase();
        const details = [identity, aliases.get(item.plugin), item.kind, item.badge,
            placement(item), ...(item.places || []), item.description].join(' ').toLowerCase();
        if (!words.every(word => details.includes(word))) continue;
        // 清单描述也可能提及另一个插件。回车优先打开名称直接匹配的结果。
        const rank = title === query ? 0 : words.every(word => identity.includes(word)) ? 1 : 2;
        matches.push({item, rank});
    }
    matches.sort((a, b) => a.rank - b.rank);
    return [create, ...matches.map(match => match.item)];
}
function groupedRows(items) {
    // 创建入口独占首行，宽栏只把插件条目分成两列。
    const rows = [{id:'create', tiles:[items[0]]}];
    for (let i = 1; i < items.length; i += columns) {
        rows.push({id:'row-' + i, tiles:items.slice(i, i + columns)});
    }
    return rows;
}
function render() {
    dismissActions();
    const items = tiles();
    const shown = items.length - 1;
    searchHint.textContent = regularCount && window.innerWidth >= 310 ? `搜索 ${regularCount} 个插件` : '搜索插件';
    count.textContent = !query ? '' : regularCount === entries.length ? `${shown} / ${regularCount}` : `${shown} 项`;
    count.hidden = !query;
    count.title = regularCount === entries.length ? '匹配的插件 / 全部插件' : '搜索结果包含常驻的插件市场';
    if (!shown) {
        emptyTitle.textContent = query ? '没有找到匹配的插件' : '还没有安装额外插件';
        emptyHint.textContent = query ? '试试插件名称、用途或所在位置' : '可以从上方创建第一个插件';
        reset.hidden = !query;
        market.hidden = !marketEntry();
    }
    empty.hidden = shown > 0;
    list.update(groupedRows(items));
}
function toastError(error) { kit.toast(error.message || String(error), {tone:'danger'}); }
async function call(method, args = {}) {
    try {
        const result = await drifox.rpc(method, args);
        if (!result.ok) throw new Error(result.error || '操作未能完成');
    } catch (error) { toastError(error); }
}
function renderRow(node, row) {
    node.classList.remove('list-item');
    node.classList.add('hub-row');
    // 固定时保留命中的按钮和整行 DOM，鼠标静止也能连续操作。
    row.tiles.forEach((tile, i) => {
        const card = node.children[i];
        if (card && sameTile(card.tile, tile)) {
            if (card.tile.pinned !== tile.pinned) card.updatePin?.(tile.pinned);
            return;
        }
        const next = renderTile(tile);
        next.tile = tile;
        if (card) card.replaceWith(next);
        else node.append(next);
    });
    while (node.children.length > row.tiles.length) node.lastElementChild.remove();
}
// 悬停、右键和键盘共用同一组操作，方位顺序与侧栏原生菜单一致。
const positions = [
    ['bottom', '下方'], ['left', '左侧'], ['right', '右侧'], ['full', '替换聊天区'],
];
function placement(tile) {
    if (tile.kind === 'layout') return '直接改界面';
    if (tile.kind === 'plugin') return (tile.places || []).join(' · ') || '无界面入口';
    if (tile.launcher) return '新标签页';
    if (tile.kind === 'window' && !tile.container) return '独立窗口';
    if (tile.kind === 'sidebar' && !tile.container) return '点击执行';
    if (tile.container === 'full') return '聊天区';
    if (tile.container === 'top') return '上方';
    if (tile.container === 'completion') return '输入框上方';
    return positions.find(([key]) => key === tile.container)?.[1] || '选择位置';
}
function pinLabel(pinned) {
    return pinned ? {icon:'unpin', label:'取消固定', hint:'取消固定'} : {icon:'pin', label:'固定到常驻区', hint:'固定'};
}
function canAnnotate(tile) {
    return tile.editable && !tile.launcher && (tile.kind !== 'sidebar' || !!tile.container);
}
function entryActions(tile) {
    const {key, kind} = tile;
    if (kind === 'plugin' || kind === 'layout') return [];
    const actions = [];
    if (kind === 'card' || kind === 'window' || (kind === 'sidebar' && tile.container)) {
        for (const [container, label] of positions) {
            actions.push({
                icon:container, label:container === 'full' ? label : '移到' + label, checked:tile.container === container,
                dock:container, caption:container === 'full' ? '聊天区' : label,
                action:() => call('move', {key, kind, container}),
            });
        }
        actions.push({
            icon:'inbox', label:'移到输入框上方', checked:tile.container === 'completion',
            dock:'completion', caption:'输入框上方',
            action:() => call('move', {key, kind, container:'completion'}),
        });
        actions.push('-');
    }
    if (kind === 'card' || kind === 'window') {
        actions.push({
            icon:'external', label:'弹出', dock:'external', caption:'弹出',
            checked:kind === 'window' && !tile.container, action:() => call('popout', {key, kind}),
        });
    }
    if (tile.plugin) {
        actions.push({
            ...pinLabel(tile.pinned), pin:true,
            action:() => call('pin', {key, kind, pinned:!tile.pinned}),
        });
    }
    if (tile.editable) {
        if (canAnnotate(tile)) {
            actions.push({icon:'mark', label:'标注修改', action:() => call('annotate', {plugin:tile.plugin, key, kind})});
        }
        actions.push({icon:'edit', label:'让 AI 修改', menuOnly:true, action:() => studio.open(tile.plugin)});
    }
    return actions;
}

// 颜色以副标题位置文本为唯一键：副标题写什么位置，左图标框、右侧布局框和副标题文本就用同一类别色。
// 9 类位置各用一套辨识色，浅深色主题由 CSS color-mix 自动适配：副标题随 var(--text) 混色，深色下自然变亮。
const PLACE_TINTS = Object.freeze({
    '左侧':      '#2563eb',  // 左 · 蓝
    '右侧':      '#9333ea',  // 右 · 紫
    '上方':      '#e11d48',  // 上 · 玫红
    '下方':      '#f97316',  // 下 · 橙
    '聊天区':    '#06b6d4',  // 聊天区 · 青
    '输入框上方': '#eab308', // 输入框上方 · 琥珀黄
    '独立窗口':  '#10b981',  // 独立窗口 · 翠青绿
    '点击执行':  '#64748b',  // 点击执行 · 石板灰（区别于一切页面容器色）
    '新标签页':  '#d946ef',  // 新标签页 · 洋红
    '选择位置':  '#64748b',  // 兜底中性色
    '聊天区浮层': '#06b6d4', // 聊天区浮层 · 青
    '聊天区覆盖': '#06b6d4', // 聊天区覆盖 · 青
    '桌面覆盖':   '#8b5cf6', // 桌面覆盖 · 紫
    '桌面浮层':   '#8b5cf6', // 桌面浮层 · 紫
    '桌面':       '#64748b',
    '界面布局':   '#64748b',
    '无界面入口': '#64748b',
    '直接改界面': '#6366f1', // 直接改界面 · 靛蓝
});
function tileTint(tile) {
    const place = placement(tile);
    return PLACE_TINTS[place] || PLACE_TINTS[place.split(' · ')[0]] || PLACE_TINTS['左侧'];
}

// 位置入口停留后可直接选，点击则立即展开并保持。指针经过其他卡片时不弹菜单。
let dockDelay;
function dismissActions() {
    clearTimeout(dockDelay);
    closeMenu(false);
}
function dockButton(card, options, preview) {
    const button = kit.button('位置', {variant:'ghost', title:'选择显示位置'});
    button.classList.add('hub-dock');
    button.append(icon('chevron',12));
    button.tabIndex = -1;
    button.setAttribute('aria-haspopup','menu');
    button.setAttribute('aria-expanded','false');
    const order = ['left', 'full', 'right', 'bottom', 'completion', 'external'];
    const choices = options.filter(item => item.dock).sort((a,b) => order.indexOf(a.dock) - order.indexOf(b.dock));
    const items = choices.map(item => ({...item, label:item.caption}));
    let leaveDelay;
    function leave() {
        clearTimeout(dockDelay);
        clearTimeout(leaveDelay);
        leaveDelay = setTimeout(() => {
            if (openMenu?.trigger === button && openMenu.passive) closeMenu(false);
        }, 170);
    }
    function show(passive) {
        const rect = card.getBoundingClientRect();
        const menu = kit.menu(rect.left, rect.bottom + 4, items, button, {
            className:'hub-picker', passive, toggle:true,
            onClose:() => {
                clearTimeout(leaveDelay);
                card.classList.remove('choosing');
                preview(null);
            },
        });
        card.classList.add('choosing');
        menu.setAttribute('aria-label','选择显示位置');
        const above = rect.top - 8;
        const below = innerHeight - rect.bottom - 8;
        const up = below < menu.offsetHeight && above > below;
        // 不覆盖触发按钮，矮窗口里允许选单独立滚动。
        menu.style.maxHeight = Math.max(40, up ? above : below) + 'px';
        menu.style.top = Math.max(4, up ? rect.top - menu.offsetHeight - 4 : rect.bottom + 4) + 'px';
        menu.onmouseenter = () => clearTimeout(leaveDelay);
        menu.onmouseleave = () => { preview(null); leave(); };
        Array.from(menu.children).forEach((item, i) => {
            const option = choices[i];
            item.title = option.label;
            item.classList.add(option.icon === 'external' ? 'hub-popout' : 'hub-position');
            if (option.checked) item.classList.add('current');
            item.onmouseenter = item.onfocus = () => preview(option);
        });
    }
    button.onmouseenter = event => {
        clearTimeout(leaveDelay);
        clearTimeout(dockDelay);
        if (openMenu?.passive && openMenu.trigger !== button) closeMenu(false);
        if (event.buttons || openMenu) return;
        dockDelay = setTimeout(() => {
            if (button.isConnected && button.matches(':hover') && !openMenu) show(true);
        }, 260);
    };
    button.onmouseleave = leave;
    button.onclick = () => {
        clearTimeout(dockDelay);
        if (openMenu?.trigger !== button) show(false);
        else if (openMenu.passive) {
            openMenu.passive = false;
            openMenu.node.focus();
        } else closeMenu();
    };
    return button;
}

function appendActions(card, open, tile) {
    const options = entryActions(tile);
    if (!options.length) return;
    const controls = el('div', 'hub-actions');
    const hint = el('span', 'hub-intent');
    hint.setAttribute('aria-hidden', 'true');
    const home = tile.container || (tile.kind === 'window' ? 'external' : '');
    const diagram = el('span', 'hub-diagram');
    diagram.setAttribute('aria-hidden', 'true');
    diagram.append(el('span', 'hub-pane'));
    open.append(diagram);
    if (home) card.dataset.dock = home;
    function preview(option) {
        const dock = option?.dock || (option?.pin ? option.icon : home);
        if (dock) card.dataset.dock = dock;
        else delete card.dataset.dock;
        hint.textContent = option?.hint || option?.caption || option?.label || '';
        card.classList.toggle('previewing', !!option);
    }
    if (options.some(item => item.dock)) controls.append(dockButton(card, options, preview));
    for (const option of options) {
        if (option === '-' || option.dock || option.menuOnly) continue;
        const button = kit.button('', {variant:'ghost', title:option.label, onClick:option.action});
        // 每行只留一个 Tab 停靠点，方向键打开同一份菜单。
        button.tabIndex = -1;
        if (option.icon === 'mark') {
            button.classList.add('hub-annotate');
            button.append(icon('mark', 14), el('span', '', '标注'));
        } else if (option.pin) {
            button.classList.add('hub-pin-action');
            const rail = el('span', 'hub-pin-map');
            diagram.append(rail);
            const badge = kit.button('', {variant:'ghost', title:'取消固定', onClick:option.action});
            badge.classList.add('hub-pin');
            badge.tabIndex = -1;
            badge.append(icon('pin', 12, '#fff'));
            badge.onmouseover = () => preview(option);
            badge.onmouseleave = () => preview(null);
            card.updatePin = pinned => {
                tile.pinned = pinned;
                Object.assign(option, pinLabel(pinned));
                button.title = option.label;
                button.setAttribute('aria-label', option.label);
                button.classList.toggle('pinned', pinned);
                button.replaceChildren(icon(option.icon, 14), el('span', '', option.hint));
                rail.replaceChildren(icon(option.icon, 16, '--accent'));
                if (pinned) card.append(badge);
                else badge.remove();
                if (card.classList.contains('previewing') && ['pin','unpin'].includes(card.dataset.dock)) {
                    preview(button.matches(':hover') ? option : null);
                }
            };
            card.updatePin(tile.pinned);
        }
        button.onmouseenter = () => {
            if (openMenu?.passive) closeMenu(false);
            preview(option);
        };
        button.onmouseleave = () => preview(null);
        controls.append(button);
    }
    open.setAttribute('aria-haspopup', 'menu');
    open.setAttribute('aria-expanded', 'false');
    open.setAttribute('aria-keyshortcuts', 'ArrowRight Shift+F10');
    card.oncontextmenu = event => {
        event.preventDefault();
        event.stopPropagation();
        kit.menu(event.clientX, event.clientY, options, open);
    };
    card.onkeydown = event => {
        if (event.key === 'ArrowRight' || event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
            event.preventDefault();
            const rect = open.getBoundingClientRect();
            kit.menu(rect.left + 12, rect.bottom - 4, options, open);
        }
    };
    card.append(controls, hint);
}

// 创作入口的折纸狐狸与星轨。图案完全内联，插件名称等外部内容只走 textContent。
function foxArt() {
    const art = el('span', 'hub-art');
    art.setAttribute('aria-hidden', 'true');
    art.innerHTML = `<svg viewBox="0 0 154 64" width="154" height="64" fill="none">
        <g stroke="#b6dafe" stroke-width=".7" opacity=".48">
            <path d="M-5 55Q60 68 162 12"/><path d="M12 69C63 64 108 31 155 -2"/>
            <path d="M32 66Q85 59 164 30" stroke-dasharray="2 4"/>
        </g>
        <g fill="#e1f4ff">
            <circle cx="23" cy="24" r="1"/><circle cx="56" cy="7" r=".9"/>
            <circle cx="146" cy="44" r="1"/><circle cx="103" cy="56" r="1.2"/>
            <path d="M45 42l1 3 3 1-3 1-1 3-1-3-3-1 3-1zM123 7l.9 2.6 2.6.9-2.6.9L123 14l-.9-2.6-2.6-.9 2.6-.9z"/>
        </g>
        <path fill="#ffe998" d="M139 12l1.9 6.1L147 20l-6.1 1.9L139 28l-1.9-6.1L131 20l6.1-1.9z"/>
    </svg>
    <span class="hub-fox">
        <svg viewBox="0 0 154 64" width="154" height="64" fill="none">
            <path fill="#fb702d" d="M83 36 68 21 51 18 32 8 44 31 60 40 77 41Z"/>
            <path fill="#ffb951" d="m51 18 17 3 15 15-24-9z"/>
            <path fill="#d94225" d="m44 31 16 9 17 1-18-14z"/>
            <path fill="#fff3db" d="M32 8 51 18 59 27 48 24 44 31Z"/>
            <path fill="#f35a20" d="M75 33 99 23 111 33 94 43 78 44 59 54 68 41Z"/>
            <path fill="#fe9837" d="M75 33 99 23 89 39Z"/>
            <path fill="#ffc05e" d="M99 23 106 31 89 39Z"/>
            <path fill="#bf3e29" d="M68 41 83 36 78 44 59 54Z"/>
            <path fill="#f47b2d" d="m96 40 15-7 12 9-16-2-10 5Z"/>
            <path fill="#ffefd7" d="m96 40 8-11 11 4-9 7-9 5Z"/>
            <path fill="#ffac46" d="m99 26-3-16 13 9 10-8-1 13 11 5-18 9-11-6Z"/>
            <path fill="#ff7027" d="m96 10 13 9-7 8zm13 9 9 5-6 7-10-4Z"/>
            <path fill="#833333" d="m99 15 6 5-4 3zm15 4 3-4-.4 6Z"/>
            <path fill="#fffbeb" d="m102 27 10 4 6-7 11 5-18 9Z"/>
            <path fill="#211e34" d="m124 27 6 1-4 4z"/>
            <circle cx="114" cy="24.5" r="1.55" fill="#211e34"/>
        </svg>
    </span>`;
    return art;
}
function createTile() {
    const card = el('button', 'hub-card hub-create');
    card.type = 'button';
    card.title = '让 AI 帮你创建一个插件';
    // Servo 的 :hover 在子层有时直接跳到末帧，显式切换 class 才能看到完整过渡。
    card.onmouseover = () => card.classList.add('leap');
    card.onmouseout = () => card.classList.remove('leap');
    const art = foxArt();
    const plus = el('span', 'hub-create-icon');
    plus.append(icon('plus', 18, '#ffffff'));
    card.append(art, plus, el('span', 'hub-title', '创建插件'));
    card.onclick = () => studio.open('');
    return card;
}

function renderTile(tile) {
    if (tile.create) return createTile();
    const card = el('div', 'hub-card');
    card.style.setProperty('--tint', tileTint(tile));
    const place = placement(tile);
    card.dataset.place = place;
    const open = el('button', 'hub-open');
    open.type = 'button';
    open.title = tile.title;
    if (tile.kind === 'plugin') open.title += ' · ' + (place === '无界面入口' ? '没有独立界面入口' : place + '（仅展示，无独立入口）');
    else if (tile.kind === 'layout') open.title += ' · 直接改界面' + (tile.places && tile.places.length ? ' · ' + tile.places.join(' · ') : '') + (tile.key ? ' · 点击打开' : '');
    else if (tile.launcher) open.title += ' · 拖动新建标签页，移动已有网页请拖页面顶部的抓手';
    else if (tile.kind === 'sidebar' && !tile.container) open.title += ' · 仅执行操作，没有可移动的页面';
    open.setAttribute('aria-label', tile.title);
    let holdTimer = 0;
    let held = false;
    let startX = 0;
    let startY = 0;
    const cancelHold = () => { clearTimeout(holdTimer); holdTimer = 0; };
    function beginDrag() {
        cancelHold();
        if (!open.isConnected || held || tile.searchOnly || tile.kind === 'plugin' || tile.kind === 'layout') return;
        held = true;
        call('begin_drag', {key:tile.key, kind:tile.kind});
    }
    open.onmousedown = event => {
        if (event.button !== 0) return;
        cancelHold();
        held = false;
        startX = event.clientX;
        startY = event.clientY;
        holdTimer = setTimeout(beginDrag, 400);
    };
    open.onmousemove = event => {
        if (!(event.buttons & 1)) cancelHold();
        else if (holdTimer && Math.abs(event.clientX - startX) + Math.abs(event.clientY - startY) > 8) beginDrag();
    };
    open.ondragstart = event => {
        // 图片原生 DnD 会抢走鼠标，统一交给宿主停靠面板。
        event.preventDefault();
        if (holdTimer) beginDrag();
    };
    open.onmouseup = open.onmouseleave = open.onblur = open.onwheel = cancelHold;
    open.onclick = event => {
        if (held && event.detail !== 0) return;
        if (tile.kind === 'plugin' || (tile.kind === 'layout' && !tile.key)) {
            if (tile.badge) kit.toast(tile.title + ' ' + tile.badge + '，请在系统设置的「插件设置」中查看。');
            else kit.toast(place === '无界面入口' ? '此插件没有独立界面。' : '使用位置 · ' + place);
            return;
        }
        call('activate', {key:tile.key, kind:tile.kind, plugin:tile.plugin});
    };
    const image = el('span', 'hub-icon');
    if (tile.icon) {
        const img = el('img');
        img.src = tile.icon;
        img.alt = '';
        image.append(img);
    } else {
        image.textContent = tile.title.slice(0, 1) || '•';
    }
    const label = el('span', 'hub-label');
    const title = el('span', 'hub-title', tile.title);
    title.setAttribute('data-fit', '');
    const name = el('span', 'hub-name');
    name.append(title);
    if (tile.badge) name.append(el('span', 'hub-badge', tile.badge));
    label.append(name);
    if (place) {
        const subtitle = el('span', 'hub-place', place);
        subtitle.title = tile.kind === 'layout' && tile.places && tile.places.length ? tile.places.join(' · ') : place;
        label.append(subtitle);
    }
    open.append(image, label);
    card.append(open);
    if (!tile.searchOnly) appendActions(card, open, tile);
    return card;
}

// 搜索框回车直达首个命中，避开输入法确认候选词的回车。草稿/回收站页内部 Esc 自行收起。
document.addEventListener('keydown', event => {
    if (!studio.panel.hidden || openMenu || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.target && event.target.closest && event.target.closest('.draft-list')) return;
    if (root.classList.contains('browsing')) {
        if (event.key === 'Escape') { event.preventDefault(); library.close(); }
        return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === '/' && event.target !== search.input) {
        event.preventDefault();
        search.focus();
    } else if (event.target === search.input && (event.key === 'ArrowDown' || (query && event.key === 'Enter'))) {
        const first = grid.querySelector('.hub-open');
        if (!first) return;
        event.preventDefault();
        if (event.key === 'Enter') first.click();
        else first.focus();
    } else if (event.target.matches('.hub-open') && ['ArrowDown', 'ArrowUp', 'Escape'].includes(event.key)) {
        event.preventDefault();
        const buttons = Array.from(grid.querySelectorAll('.hub-open'));
        const next = buttons.indexOf(event.target) + (event.key === 'ArrowDown' ? 1 : -1);
        if (event.key === 'Escape' || next < 0) search.focus();
        else if (buttons[next]) {
            buttons[next].focus();
            buttons[next].scrollIntoView({block:'nearest'});
        }
    }
});

window.dismissHubInteraction = () => {
    dismissActions();
    document.activeElement?.blur();
};
window.addEventListener('blur', window.dismissHubInteraction);
window.addEventListener('resize', () => {
    dismissActions();
    const next = syncWidth();
    searchHint.textContent = regularCount && window.innerWidth >= 310 ? '搜索 '+regularCount+' 个插件' : '搜索插件';
    search.querySelector('.hub-key').hidden = window.innerWidth < 310;
    if (columns !== next) { columns = next; render(); }
});
body.addEventListener('scroll', dismissActions, true);

// 灵感位只展示制作进度。真正的插件由宿主挂在相邻 Qt 容器里，保留原生输入与焦点。
function makeGallery() {
    const track = el('section', 'track');
    track.hidden = true;
    root.insertBefore(track, body);
    const banner = el('button', 'track-banner');
    banner.type = 'button';
    const stars = el('span', 'track-stars');
    stars.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < 3; i++) stars.append(el('i', '', '★'));
    const status = el('span', 'grow');
    status.setAttribute('aria-live', 'polite');
    banner.append(stars, status, icon('chevron',14,'#fff'));
    track.append(banner);
    let data, launched;
    function launch(announced) {
        launched = data.signal;
        call('trial',{track_id:data.id,announced});
    }
    banner.onclick = async () => {
        try {
            const result = await drifox.rpc('open_recent');
            if (!result.ok) throw new Error(result.error);
            if (result.brief !== undefined) studio.revise(false,result.brief);
            else if (result.message) kit.toast(result.message);
        } catch(e) { toastError(e); }
    };
    return event => {
        if (data?.id !== event?.id) launched = '';
        data = event;
        track.hidden = !data;
        root.classList.toggle('creating', !!data?.progress && !data.version && !data.restored);
        if (!data) return;
        track.classList.toggle('waiting', data.waiting && !data.version);
        const level = data.installed || data.liked ? 3 : data.version ? 2 : 1;
        for (let i = 0; i < 3; i++) stars.children[i].classList.toggle('lit', i < level);
        const unfinished = data.restored && !data.version && !data.signal && !data.failed;
        status.textContent = unfinished ? '已找回 · 未提交' : data.signal ? '新版已送达' : data.waiting ?
            (data.progress ? [data.decision, data.progress].filter(Boolean).join(' · ') : data.version ? '等待新版' : data.started ? '已收到制作文件' : '待发送 · ' + data.brief) :
            data.failed ? '加载未完成' : data.live ? '实时预览' : data.installed ? data.plugin + ' · 已安装' :
            (data.alias || data.plugin) + ' · 第 ' + data.version + ' 版';
        if (data.interruption) status.textContent = data.interruption;
        banner.title = [data.brief, data.progress].filter(Boolean).join('\n');
        banner.setAttribute('aria-label', status.textContent);
        track.classList.toggle('making', !!data.progress && !data.version);
        // 草稿和插件列表本身就是返回目标，预览期间保留原列表、焦点和滚动位置。
        if (data.together && data.signal && data.signal !== launched && !data.deferred &&
            studio.panel.hidden && !root.classList.contains('browsing')) launch(true);
    };
}
const updateGallery = makeGallery();

// 制作页和插件列表共用同一个 Web 文档，切回时保留搜索词和滚动位置。
function makeStudio() {
    const panel = el('section', 'studio');
    panel.hidden = true;
    const back = kit.button('', {variant:'ghost', icon:'close', title:'收起创作框', onClick:leave});
    const other = kit.button('•••', {variant:'ghost', size:'sm', title:'更多创作选项',onClick:()=>{
        const rect = other.getBoundingClientRect();
        const actions = [{label:'工具、命令等其他插件', action:()=>submit(true)}];
        if (brief.value) actions.unshift({label:'清空这条想法', action:()=>{
            brief.value = '';
            drafts.delete(plugin);
            updateBrief();
            persist();
            brief.focus();
        }});
        kit.menu(rect.left,rect.bottom+3,actions,other);
    }});
    const scroller = el('div', 'studio-scroll');
    const form = el('div', 'studio-form');
    const idea = el('div', 'studio-idea');
    const target = kit.button('修改已有插件', {variant:'ghost', size:'sm', icon:'edit', onClick:pickTarget});
    target.classList.add('studio-target');
    target.setAttribute('aria-haspopup','menu');
    const label = el('label', '', '新插件');
    label.htmlFor = 'studio-brief';
    const brief = el('textarea');
    brief.id = 'studio-brief';
    brief.maxLength = 2000;
    brief.rows = 2;
    const layout = el('div', 'studio-layout');
    const diagram = el('div', 'studio-diagram');
    diagram.setAttribute('aria-hidden', 'true');
    diagram.innerHTML = '<div class="studio-screen"><i></i><i></i><i></i><div class="studio-sidebar"></div>' +
        '<div class="studio-chat"></div><div class="studio-message"></div><div class="studio-input"></div>' +
        '<div class="studio-pane"><b></b><i></i><i></i></div></div>';
    const diagramLabel = el('div','studio-legend');
    const reset = kit.button('保持原位', {size:'sm', variant:'ghost', onClick:() => select(plugin || revising ? 'keep' : 'auto')});
    const where = kit.button('显示位置', {variant:'ghost', size:'sm', onClick:() => {
        expandPosition(layout.hidden);
        if (!layout.hidden) revealChoices();
    }});
    where.classList.add('studio-where');
    where.append(icon('chevron',13,'--text-secondary'));
    function revealChoices() {
        requestAnimationFrame(() => {
            if (layout.hidden || panel.hidden) return;
            const bottom = layout.getBoundingClientRect().bottom + 8;
            const overflow = bottom - scroller.getBoundingClientRect().bottom;
            if (overflow > 0) scroller.scrollTop += Math.ceil(overflow);
        });
    }
    function expandPosition(expand) {
        layout.hidden = !expand;
        form.classList.toggle('expanded',expand);
        where.setAttribute('aria-expanded',String(expand));
    }
    expandPosition(false);
    const row = el('div','studio-row');
    row.append(el('strong','','默认位置'), el('span','studio-hint','布局示意'),reset);
    const choices = el('div', 'studio-choices');
    choices.setAttribute('role','group');
    choices.setAttribute('aria-label','显示位置');
    const footer = el('div', 'studio-footer');
    const submitBtn = kit.button('放入对话', {title:'先检查草稿，稍后发送', variant:'ghost', onClick:() => submit(false)});
    const start = kit.button('开始制作', {variant:'primary',title:'直接发送这条想法，保留聊天框已有内容', onClick:() => submit(false,true)});
    start.classList.add('studio-start');
    const error = el('span', 'studio-error');
    error.setAttribute('role','alert');
    footer.append(error, submitBtn, start);
    const desc = new Map([
        ['left', ['左侧栏', '适合随时查看的工具和列表']],
        ['right', ['工作台', '边聊边用，保留对话空间']],
        ['bottom', ['下方', '适合日志、终端和横向面板']],
        ['full', ['聊天区', '适合需要大画布的复杂操作']],
        ['completion', ['输入框上方', '跟随当前草稿，每个会话独立']],
        ['window', ['独立窗口', '在主窗口外单独使用']],
    ]);
    let position = 'auto', plugin = '', saving = false, draftTimer = 0;
    let targets = [], together = true, revising = false;
    const drafts = new Map();
    const mode = el('div', 'studio-mode');
    mode.setAttribute('role','group');
    mode.setAttribute('aria-label','制作方式');

    function changeMode(value) {
        together = value;
        update();
        persist();
    }
    const play = kit.button('一起做', {size:'sm', onClick:() => changeMode(true)});
    const auto = kit.button('交给 AI', {size:'sm', onClick:() => changeMode(false)});
    mode.append(play, auto);
    function state() { return {brief:brief.value, position, plugin, together, revising}; }
    function persist() {
        clearTimeout(draftTimer);
        if (!saving) drifox.rpc('draft', {...state(), active:!panel.hidden}).catch(toastError);
    }
    function updateBrief() {
        brief.style.height = 'auto';
        if (!panel.hidden && brief.value) brief.style.height = Math.min(150,brief.scrollHeight) + 'px';
        const missing = plugin && !targets.some(item => item.plugin === plugin);
        start.disabled = submitBtn.disabled = saving || !brief.value.trim() || !!missing;
        error.textContent = missing ? '插件已卸载，请换一个。' : '';
        for (const btn of feedback.children) {
            if (btn !== annotate) btn.setAttribute('aria-pressed',String(brief.value.includes(btn.title)));
        }
    }
    function update() {
        const item = targets.find(item => item.plugin === plugin);
        const editing = plugin || revising;
        start.querySelector('span').textContent = editing ? '发送修改' : '开始制作';
        feedback.hidden = !editing;
        if (plugin && !revising && entries.some(t => t.plugin === plugin && canAnnotate(t))) {
            if (!annotate.parentNode) feedback.prepend(annotate);
        } else annotate.remove();
        label.textContent = editing ? '改插件' : '创建插件';
        target.hidden = revising || (!plugin && !targets.length);
        target.querySelector('span').textContent = plugin ? (item?.title || plugin) + ' · 换一个' : innerWidth < 326 ? '改已有' : '修改已有插件';
        brief.placeholder = editing ? '哪里不顺手？希望改成什么样？' : '说说你的想法，回车开始制作…';
        const fallback = editing ? '保持原位' : '自动选位';
        where.querySelector('span').textContent = desc.get(position)?.[0] || fallback;
        reset.querySelector('span').textContent = fallback;
        reset.classList.toggle('on', !desc.has(position));
        diagram.hidden = !desc.has(position);
        diagram.dataset.dock = position;
        diagramLabel.textContent = desc.get(position)?.[1] || (editing ? '保持插件原有的入口和位置' : 'AI 会根据你的想法选择合适的位置');
        for (const btn of choices.children) btn.setAttribute('aria-pressed',String(btn.dataset.dock === position));
        play.setAttribute('aria-pressed',String(together));
        auto.setAttribute('aria-pressed',String(!together));
        mode.title = together ? 'AI 每次问一个问题，你来选，边做边试。' : 'AI 直接制作，完成后在灵感位试用。';
        updateBrief();
    }
    function select(value) {
        position = value;
        update();
        revealChoices();
        persist();
    }
    function pickTarget() {
        const rect = target.getBoundingClientRect();
        const actions = targets.map(t => ({label:t.title, checked:t.plugin === plugin, action:() => open(t.plugin)}));
        if (plugin) actions.unshift({label:'新建插件', icon:'plus', action:() => open('')}, '-');
        kit.menu(rect.left, rect.bottom + 3, actions, target);
    }
    let returnToDrafts = false;
    function revise(repair = false, initial = '', fromDrafts = false) {
        drafts.set(plugin, state());
        revising = true;
        plugin = '';
        position = 'keep';
        brief.value = repair === 'continue' ? '接着完成页面，让我能直接切换效果，保留已有内容。'
            : repair ? '修复这次加载错误，保留其余功能。' : initial;
        together = true;
        open(undefined, false);
        returnToDrafts = fromDrafts;
        brief.focus();
    }
    function open(value, focus = true) {
        returnToDrafts = false;
        if (value !== undefined && (value !== plugin || revising)) {
            revising = false;
            drafts.set(plugin, state());
            plugin = value;
            const cached = drafts.get(plugin);
            position = cached?.position || (plugin ? 'keep' : 'auto');
            brief.value = cached?.brief || '';
            together = cached?.together ?? together;
        }
        library.close();
        root.classList.add('writing');
        body.hidden = false;
        body.classList.add('composing');
        body.scrollTop = 0;
        panel.hidden = false;
        expandPosition(false);
        update();
        scroller.scrollTop = 0;
        if (focus) brief.focus();
        persist();
    }
    function leave() {
        panel.hidden = true;
        root.classList.remove('writing');
        body.classList.remove('composing');
        persist();
        if (!saving && document.activeElement !== search.input) {
            if (returnToDrafts) library.show('drafts');
            else grid.querySelector('.hub-create')?.focus();
        }
        returnToDrafts = false;
    }
    async function submit(generic, direct = false) {
        if (saving || (!generic && submitBtn.disabled)) return;
        clearTimeout(draftTimer);
        saving = true;
        start.disabled = submitBtn.disabled = other.disabled = back.disabled = true;
        error.textContent = '';
        try {
            const result = await drifox.rpc('create', generic ? {} : {...state(),direct});
            if (!result.ok) throw new Error(result.error || '写入失败，请重试。');
            if (!generic) {
                if (!revising) drafts.delete(plugin);
                revising = false;
                plugin = '';
                position = drafts.get('')?.position || 'auto';
                brief.value = drafts.get('')?.brief || '';
            }
            leave();
            if (result.track) updateGallery(result.track);
        } catch (e) {
            error.textContent = e.message || String(e);
        } finally {
            saving = false;
            start.disabled = submitBtn.disabled = !brief.value.trim();
            other.disabled = back.disabled = false;
        }
    }
    for (const [key,[name,hint]] of desc) {
        const glyph = {completion:'inbox',window:'external'}[key] || key;
        const btn = kit.button(name, {icon:glyph, size:'sm', title:hint, onClick:() => select(key)});
        btn.dataset.dock = key;
        choices.append(btn);
    }
    brief.oninput = () => {
        updateBrief();
        clearTimeout(draftTimer);
        draftTimer = setTimeout(persist, 160);
    };
    brief.onblur = persist;
    window.addEventListener('resize',()=>{ if (!panel.hidden) update(); });
    panel.onkeydown = e => {
        if (openMenu || e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Escape') { e.preventDefault(); leave(); }
        if (e.key === 'Enter' && !e.shiftKey && (e.target === brief || e.ctrlKey || e.metaKey)) { e.preventDefault(); submit(false,true); }
    };
    const feedback = el('div','studio-feedback');
    const annotate = kit.button('标注修改', {size:'sm',icon:'mark',onClick:() => {
        persist();
        call('annotate', {plugin});
    }});
    for (const [name,text] of [['更简洁','常用操作放在最前面，次要选项收起。'],['字大一点','放大文字和按钮，窄屏也能看全。'],['操作有反馈','操作后显示结果，失败时提示我下一步怎么做。']]) {
        feedback.append(kit.button(name, {size:'sm', title:text, onClick:() => {
            const next = brief.value.includes(text) ? brief.value.replace(text,'').trim() : (brief.value.trim() + ' ' + text).trim();
            if (next.length > brief.maxLength) return;
            brief.value = next;
            updateBrief();
            persist();
            brief.focus();
        }}));
    }
    const promptRow = el('div','studio-prompt');
    const tools = el('div','studio-tools');
    tools.append(mode,where);
    promptRow.append(foxArt(),label,target,other,back);
    idea.append(promptRow, brief, feedback, tools);
    layout.append(row, diagram, diagramLabel, choices);
    form.append(idea, layout);
    scroller.append(form);
    panel.append(scroller, footer);
    root.insertBefore(panel,body);
    drifox.on('studio-draft', draft => {
        revising = !!draft.revising;
        together = draft.together !== false;
        plugin = draft.plugin;
        position = draft.position;
        brief.value = draft.brief;
        if (draft.active) open(undefined, false);
    });
    return {panel, open, revise, leave, setTargets(items) { targets = items; if (!panel.hidden) update(); }};
}
const studio = makeStudio();
search.input.addEventListener('focus',()=>{ if (!studio.panel.hidden) studio.leave(); });

function makeLibrary() {
    const drawer = el('section','draft-list');
    drawer.hidden = true;
    let mode = ''; // '' | 'drafts' | 'trash'
    let returnFromTrial = false;

    const draftsBtn = kit.button('草稿', {size:'sm',variant:'ghost',title:'查看和继续制作草稿',onClick:() => toggleMode('drafts')});
    draftsBtn.classList.add('draft-toggle');
    const trashBtn = kit.button('回收站', {size:'sm',variant:'ghost',title:'查看和恢复回收站里的草稿',onClick:() => toggleMode('trash')});
    trashBtn.classList.add('draft-toggle','draft-trash-tab');
    head.insertBefore(trashBtn,close);
    head.insertBefore(draftsBtn,trashBtn);
    root.insertBefore(drawer,body);

    drifox.on('return-drafts', () => {
        // leave_requested 只在 trial.leave() 且 View 恢复显示时发出，直接回草稿列表
        if (returnFromTrial) {
            returnFromTrial = false;
            show('drafts');
        }
    });

    function syncTabs() {
        draftsBtn.setAttribute('aria-expanded', String(mode === 'drafts'));
        trashBtn.setAttribute('aria-expanded', String(mode === 'trash'));
        draftsBtn.setAttribute('aria-pressed', String(mode === 'drafts'));
        trashBtn.setAttribute('aria-pressed', String(mode === 'trash'));
    }
    function closeLibrary(restoreFocus = true) {
        const prev = mode;
        mode = '';
        drawer.hidden = true;
        drawer.textContent = '';
        body.hidden = false;
        root.classList.remove('browsing');
        syncTabs();
        if (restoreFocus) (prev === 'trash' ? trashBtn : draftsBtn).focus();
    }
    function closeDrawer(restoreFocus = false, userDriven = false) {
        if (userDriven) returnFromTrial = false;
        // 非用户主动的 closeLibrary(false)（如 blur 收起）保留草稿列表内容本身，便于恢复判断
        if (mode) closeLibrary(restoreFocus);
    }
    function toggleMode(next) {
        returnFromTrial = false;
        if (mode === next) closeLibrary(true);
        else show(next);
    }
    search.input.addEventListener('focus', () => { returnFromTrial = false; closeDrawer(false); });

    const prevDismiss = window.dismissHubInteraction;
    window.dismissHubInteraction = () => {
        if (prevDismiss) prevDismiss();
        closeDrawer(false);
    };

    drawer.addEventListener('keydown', e => {
        if (e.key !== 'Escape' || e.defaultPrevented) return;
        const openBox = Array.from(drawer.querySelectorAll('.draft-expand.open'))[0];
        e.preventDefault();
        e.stopPropagation();
        if (openBox) collapseExpand(openBox);
        else closeLibrary(true);
    });

    // 叠层提示：不使用原生 placeholder，规避 Servo 将它画成整块选中态的兼容问题
    function fieldWithHint(tag, hintText, ariaLabel, maxLen) {
        const wrap = el('span','draft-field');
        const input = el(tag,'draft-input');
        input.setAttribute('aria-label',ariaLabel);
        if (maxLen) input.maxLength = maxLen;
        if (tag === 'textarea') input.rows = 2;
        const hint = el('span','draft-field-hint' + (tag === 'textarea' ? ' multi' : ''),hintText);
        hint.setAttribute('aria-hidden','true');
        const syncHint = () => { hint.hidden = !!input.value; };
        input.addEventListener('input', syncHint);
        input.addEventListener('change', syncHint);
        wrap.append(input,hint);
        syncHint();
        return {wrap, input, syncHint};
    }
    function focusEnd(input) {
        input.focus({preventScroll:true});
        const len = input.value.length;
        try { input.setSelectionRange(len,len); } catch (_) {}
    }

    // 原地展开/收起动画（不离开草稿页、不重绘其它行）
    function expandRow(row, buildContent) {
        for (const ex of Array.from(row.querySelectorAll(':scope > .draft-expand'))) ex.remove();
        row.classList.add('editing','expanding');
        row.querySelector('.draft-item-info')?.classList.add('dimmed');
        const expand = el('div','draft-expand');
        const inner = el('div','draft-expand-inner');
        expand.append(inner);
        buildContent(inner, expand);
        row.append(expand);
        const fullH = inner.scrollHeight + 4;
        expand.style.maxHeight = '0px';
        expand.style.opacity = '0';
        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                expand.classList.add('open');
                expand.style.maxHeight = (fullH + 20) + 'px';
                expand.style.opacity = '1';
            });
        });
        setTimeout(() => { if (expand.isConnected && expand.classList.contains('open')) expand.style.maxHeight = 'none'; }, 260);
        return expand;
    }
    function collapseExpand(expand, afterRemove) {
        if (!expand || !expand.isConnected) return;
        const row = expand.closest('.draft-item');
        const h = expand.firstChild ? expand.firstChild.scrollHeight : expand.offsetHeight;
        expand.classList.remove('open');
        expand.style.maxHeight = (h + 12) + 'px';
        expand.style.opacity = '1';
        void expand.offsetHeight;
        expand.style.maxHeight = '0px';
        expand.style.opacity = '0';
        setTimeout(() => {
            expand.remove();
            if (row && row.isConnected && !row.querySelector(':scope > .draft-expand')) {
                row.classList.remove('editing','expanding');
                row.querySelector('.draft-item-info')?.classList.remove('dimmed');
                if (afterRemove) afterRemove();
            }
        }, 230);
    }

    function closeExpandNow(row) {
        if (!row) return;
        for (const ex of Array.from(row.querySelectorAll(':scope > .draft-expand'))) ex.remove();
        row.classList.remove('editing','expanding');
        row.querySelector('.draft-item-info')?.classList.remove('dimmed');
    }
    async function postManage(id,action,name='') {
        const result = await drifox.rpc('manage_draft',{track_id:id,action,name});
        if (!result.ok) throw new Error(result.error || '操作失败，请重试。');
        return result;
    }

    function refreshRowLabels(row,item) {
        row.title = ((item.brief || item.plugin) ? (item.brief || item.plugin) + '\n' : '') + '点开预览这个草稿';
        const t = row.querySelector('.draft-item-title');
        const m = row.querySelector('.draft-item-meta');
        if (t) t.textContent = preferredTitle(item);
        if (m) m.textContent = metaText(item);
        const more = row.querySelector('.draft-more');
        if (more) more.setAttribute('aria-label','更多操作：'+preferredTitle(item));
        const cta = row.querySelector('.draft-cta');
        if (cta) {
            cta.textContent = item.failed ? '修复' : (item.version || item.signal || item.live) ? '改一改' : '继续制作';
        }
    }

    // 改名：原地展开，不出现原生 placeholder 选中态；保存只改这一行文字
    function openRename(row,item) {
        let exRef = null;
        exRef = expandRow(row, (inner, ex) => {
            const field = fieldWithHint('input','给草稿起个名字（最多 48 字）','草稿名称',48);
            field.input.value = item.alias || '';
            field.syncHint();
            const bar = el('div','draft-inline-bar');
            const status = el('span','draft-inline-msg','Enter 保存 · Esc 取消');
            const finish = () => collapseExpand(ex, () => row.focus());
            const cancel = kit.button('取消', {size:'sm',variant:'ghost',onClick:ev => { ev.stopPropagation(); finish(); }});
            const save = kit.button('保存', {size:'sm',variant:'primary',onClick:ev => { ev.stopPropagation(); submit(); }});
            cancel.classList.add('draft-btn-text');
            save.classList.add('draft-btn-save');
            bar.append(status,cancel,save);
            inner.append(field.wrap,bar);

            const stopRow = ev => ev.stopPropagation();
            field.wrap.addEventListener('mousedown', stopRow);
            field.wrap.addEventListener('click', stopRow);
            bar.addEventListener('mousedown', stopRow);
            bar.addEventListener('click', stopRow);
            field.input.addEventListener('keydown', ev => {
                if (ev.isComposing || ev.keyCode === 229) return;
                ev.stopPropagation();
                if (ev.key === 'Enter') { ev.preventDefault(); submit(); }
                else if (ev.key === 'Escape') { ev.preventDefault(); finish(); }
            });
            setTimeout(() => { if (field.input.isConnected) focusEnd(field.input); }, 45);

            async function submit() {
                const val = field.input.value.trim();
                if (save.disabled) return;
                if (val === (item.alias || '')) { finish(); return; }
                if (val.length > 48) { status.textContent = '草稿名最多 48 个字'; status.classList.add('err'); return; }
                save.disabled = true;
                try {
                    await postManage(item.id,'rename',val);
                    item.alias = val;
                    refreshRowLabels(row,item);
                    collapseExpand(ex, () => row.focus());
                } catch (err) {
                    save.disabled = false;
                    status.textContent = err.message || String(err);
                    status.classList.add('err');
                }
            }
        });
        return exRef;
    }

    // 提示词输入：原地展开，确认后把提示词填进聊天输入框，不自动发送、不跳首页
    function openPromptInput(row,item) {
        expandRow(row, (inner, ex) => {
            const original = (item.brief || item.alias || item.plugin || '').trim();
            const field = fieldWithHint('textarea','说说想做成什么样，或想改哪里（如：能添加待办并勾选完成）…','修改想法提示词',1900);
            const bar = el('div','draft-inline-bar');
            const status = el('span','draft-inline-msg','填到底部输入框，确认后再发送');
            const finish = () => collapseExpand(ex, () => row.focus());
            const cancel = kit.button('收起', {size:'sm',variant:'ghost',onClick:ev => { ev.stopPropagation(); finish(); }});
            const fill = kit.button('填到输入框', {size:'sm',variant:'primary',onClick:ev => { ev.stopPropagation(); submitPrompt(); }});
            cancel.classList.add('draft-btn-text');
            fill.classList.add('draft-btn-save','draft-btn-fill');
            bar.append(status,cancel,fill);
            inner.append(field.wrap,bar);

            const stopRow = ev => ev.stopPropagation();
            field.wrap.addEventListener('mousedown', stopRow);
            field.wrap.addEventListener('click', stopRow);
            bar.addEventListener('mousedown', stopRow);
            bar.addEventListener('click', stopRow);
            field.input.addEventListener('keydown', ev => {
                ev.stopPropagation();
                if (ev.isComposing || ev.keyCode === 229) return;
                if (ev.key === 'Escape') { ev.preventDefault(); finish(); }
                else if (ev.key === 'Enter' && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); submitPrompt(); }
            });
            setTimeout(() => { if (field.input.isConnected) focusEnd(field.input); }, 45);

            async function submitPrompt() {
                const val = field.input.value.trim();
                if (fill.disabled) return;
                if (!val) { status.textContent = '先写一句你的想法或修改点'; status.classList.add('err'); focusEnd(field.input); return; }
                fill.disabled = true;
                status.textContent = '正在填入…';
                status.classList.remove('err');
                try {
                    const res = await drifox.rpc('fill_draft',{track_id:item.id, brief:original, text:val});
                    if (!res || !res.ok) throw new Error((res && res.error) || '填入失败，请确认已打开一个对话。');
                    if (!item.brief) item.brief = val.slice(0,60);
                    refreshRowLabels(row,item);
                    status.textContent = '已填入底部输入框 ✓';
                    setTimeout(() => { if (ex.isConnected) collapseExpand(ex); }, 560);
                } catch (err) {
                    fill.disabled = false;
                    status.textContent = err.message || String(err);
                    status.classList.add('err');
                }
            }
        });
    }

    function preferredTitle(item) {
        return item.alias || item.brief || item.plugin || '未命名草稿';
    }
    function describe(item) {
        if (item.failed) return '加载未完成 · 点「修复」处理';
        if (item.installed) return '已安装';
        const place = item.placement && !['保持原位','AI 自动选择','位置待定'].includes(item.placement) ? item.placement : '';
        if (item.version) return (place ? place + ' · ' : '') + '第 ' + item.version + ' 版';
        return place || (item.plugin ? '想法草图' : '待开工');
    }
    function metaText(item) {
        if (item.alias && item.brief) return item.brief.slice(0,28);
        return describe(item);
    }
    function dockCode(item) {
        return item.placement === '左侧栏' ? 'left' : item.placement === '右侧工作台' ? 'right' :
               item.placement === '下方停靠区' ? 'bottom' : 'full';
    }

    function buildDraftRow(item) {
        const row = el('div','draft-item');
        row.dataset.id = item.id;
        row.tabIndex = 0;

        const plot = el('span','draft-dock-ico');
        plot.dataset.dock = dockCode(item);
        plot.setAttribute('aria-hidden','true');
        plot.append(el('i',''));

        const titleBtn = el('button','draft-title');
        titleBtn.type = 'button';
        titleBtn.title = (item.brief && item.brief !== preferredTitle(item) ? item.brief + '\n' : '') + '点开预览或继续制作';
        titleBtn.append(el('span','draft-item-title',preferredTitle(item)),el('span','draft-item-meta',metaText(item)));
        titleBtn.onclick = e => { e.stopPropagation(); resume(item); };

        const info = el('div','draft-item-info');
        info.append(titleBtn);

        const hasVer = !!(item.version || item.signal || item.live);
        const promptBtn = kit.button(item.failed ? '修复' : hasVer ? '改一改' : '继续制作', {size:'sm',onClick:e => { e.stopPropagation(); openPromptInput(row,item); }});
        promptBtn.classList.add('draft-cta');
        promptBtn.title = '在草稿页展开输入框，填到聊天输入框';

        const more = kit.button('', {size:'sm',variant:'ghost',title:'更多操作',icon:'more'});
        more.classList.add('draft-more');
        more.setAttribute('aria-label','更多操作：'+preferredTitle(item));
        more.setAttribute('aria-expanded','false');
        more.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            if (row.classList.contains('editing')) closeExpandNow(row);
            if (openMenu && more.getAttribute('aria-expanded') === 'true') { closeMenu(false); return; }
            const rect = more.getBoundingClientRect();
            kit.menu(rect.right - 136, rect.bottom + 3, [
                {label:'改名',icon:'edit',action:() => openRename(row,item)},
                '-',
                {label:'移到回收站',icon:'trash',danger:true,action:() => deleteDraft(item)}
            ], more);
        };

        row.append(plot,info,promptBtn,more);
        row.onclick = e => {
            if (row.classList.contains('editing') || e.target.closest('button') || e.target.closest('.draft-expand')) return;
            resume(item);
        };
        row.onkeydown = e => {
            if (e.target !== row || row.classList.contains('editing')) return;
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); resume(item); }
        };
        return row;
    }

    async function deleteDraft(item) {
        try {
            await postManage(item.id,'delete');
            await show(mode === 'trash' ? 'trash' : 'drafts', mode === 'drafts' ? item.id : '');
        } catch (err) { toastError(err); }
    }

    function trashRow(item) {
        const row = el('div','draft-trash-row');
        row.dataset.id = item.id;
        function normalState() {
            row.textContent = '';
            const nameNode = el('span','draft-trash-name',item.name);
            nameNode.title = item.name;
            const restoreBtn = kit.button('恢复', {size:'sm',onClick:() => manageTrash(item.id,'restore')});
            restoreBtn.classList.add('draft-inline-btn');
            const eraseBtn = kit.button('彻底删除', {size:'sm',variant:'ghost',onClick:confirmState});
            eraseBtn.classList.add('draft-inline-btn','muted');
            row.append(nameNode,restoreBtn,eraseBtn);
        }
        function confirmState() {
            row.textContent = '';
            const q = el('span','draft-trash-name confirm','永久删除「'+item.name+'」？');
            q.title = '永久删除后不可恢复';
            const yes = kit.button('确认删除', {size:'sm',onClick:() => manageTrash(item.id,'erase')});
            yes.classList.add('draft-inline-btn','danger');
            const no = kit.button('取消', {size:'sm',variant:'ghost',onClick:() => { normalState(); row.querySelector('button:last-child')?.focus(); }});
            no.classList.add('draft-inline-btn','muted');
            row.append(q,yes,no);
        }
        normalState();
        return row;
    }

    async function manageTrash(id,action) {
        try {
            await postManage(id,action);
            await show('trash');
        } catch (e) { toastError(e); }
    }
    async function manageUndo(id) {
        try {
            await postManage(id,'restore');
            await show('drafts');
        } catch (e) { toastError(e); }
    }

    function sync(item) {
        if (mode !== 'drafts' || drawer.hidden || !item) return;
        const row = Array.from(drawer.querySelectorAll('.draft-item')).find(n => n.dataset.id === item.id);
        if (!row || row.classList.contains('editing')) return;
        const cached = lastDrafts.find(d => d.id === item.id);
        const merged = cached ? {...cached,...item,alias:item.alias || cached.alias} : item;
        refreshRowLabels(row,merged);
    }

    let lastDrafts = [];
    async function resume(item) {
        try {
            const result = await drifox.rpc('switch_project',{track_id:item.id});
            if (!result.ok) throw new Error('暂时无法打开，请刷新草稿');
            const t = result.track;
            if (t.version || t.failed || t.started || t.signal || t.live) {
                returnFromTrial = true;
                closeLibrary(false);
                updateGallery(t);
                await call('trial',{track_id:item.id});
            } else {
                closeLibrary(false);
                updateGallery(t);
                studio.revise(false,t.brief,true);
            }
        } catch(e) {
            returnFromTrial = false;
            toastError(e);
        }
    }

    async function show(which = 'drafts', undo = '') {
        try {
            if (!studio.panel.hidden) studio.leave();
            const {drafts,deleted} = await drifox.rpc('drafts');
            lastDrafts = drafts || [];
            mode = which;
            drawer.textContent = '';
            drawer.hidden = false;
            body.hidden = true;
            root.classList.add('browsing');
            syncTabs();

            const wrap = el('div','draft-page');
            const header = el('div','draft-page-head');
            const title = el('strong', '', mode === 'drafts' ? '我的草稿' : '回收站');
            const countEl = el('span', 'draft-count', mode === 'drafts' ? String(drafts.length) : String(deleted.length));
            title.append(countEl);
            header.append(title);
            wrap.append(header);

            if (mode === 'drafts') {
                if (undo) {
                    const tip = el('div','draft-undo');
                    const btn = kit.button('撤销', {size:'sm',variant:'ghost',onClick:()=>manageUndo(undo)});
                    btn.classList.add('draft-undo-btn');
                    tip.append(el('span','grow','已移到回收站'),btn);
                    wrap.append(tip);
                }
                if (!drafts.length) {
                    const empty = el('div','draft-empty');
                    empty.append(el('p','','还没有草稿'),el('span','','点「+ 创建插件」开始制作后，作品会自动保存在这里。'));
                    wrap.append(empty);
                }
                for (const item of drafts) wrap.append(buildDraftRow(item));
            } else {
                wrap.append(el('div','draft-trash-hint','这里只存放试制副本，不影响已安装的插件。'));
                if (!deleted.length) {
                    wrap.append(el('div','draft-empty simple','回收站是空的'));
                } else {
                    for (const item of deleted) wrap.append(trashRow(item));
                }
            }
            drawer.append(wrap);
            drawer.scrollTop = 0;
        } catch(e) { toastError(e); }
    }

    return {close:closeDrawer,show,closeLibrary,sync};
}
const library = makeLibrary();

drifox.on('entries', data => {
    columns = syncWidth();
    library.sync(data.track);
    updateGallery(data.track);
    const targets = data.targets || [];
    const editable = new Set(targets.map(item => item.plugin));
    entries = (data.entries || []).map(item => ({...item, editable:editable.has(item.plugin)}));
    regularCount = entries.filter(item => !item.searchOnly).length;
    studio.setTargets(targets);
    render();
});
drifox.on('load-error', message => { body.textContent = ''; body.append(el('div','hub-error',message)); });
