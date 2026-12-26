/* Plugin Hub: compact plugin cards, search, a persistent create tile, stable keyed rows. */
const root = document.getElementById('root');
const head = el('div', 'hub-head');
head.setAttribute('data-drifox-titlebar', '');
const search = kit.search({placeholder:'搜索插件', label:'搜索插件', onInput: value => {
    query = value.trim().toLowerCase();
    render();
}});
const count = el('span', 'hub-count');
const close = kit.button('', {variant:'ghost', icon:'close', title:'关闭插件扩展', size:'sm', onClick:() => call('close')});
const body = el('div', 'hub-body');
const grid = el('div', 'hub-grid');
const empty = el('div', 'hub-empty', '没有匹配的插件');
empty.hidden = true;
body.append(grid, empty);
head.append(search, count, close);
root.append(head, body);
let entries = [];
let columns = window.innerWidth <= 400 ? 1 : 2;
let query = '';
const list = kit.list(grid, {
    rowHeight: 64,
    key: row => row.id,
    equal: sameRow,
    render: renderRow,
    virtualThreshold: 80,
});

function sameTile(a, b) {
    return Boolean(a && b && a.id === b.id && a.title === b.title && a.plugin === b.plugin &&
        a.kind === b.kind && a.container === b.container && a.badge === b.badge && a.pinned === b.pinned && a.icon === b.icon);
}
function sameRow(a, b) {
    return Boolean(a && b && a.tiles.length === b.tiles.length &&
        a.tiles.every((tile, index) => sameTile(tile, b.tiles[index])));
}
function tiles() {
    const visible = entries.filter(item => !query || `${item.title} ${item.plugin} ${item.kind}`.toLowerCase().includes(query));
    return [{id:'create-plugin', create:true, title:'创建插件'}, ...visible];
}
function groupedRows(items) {
    const rows = [];
    for (let i = 0; i < items.length; i += columns) {
        rows.push({id:'row-' + i, tiles:items.slice(i, i + columns)});
    }
    return rows;
}
function render() {
    closeMenu(false);
    const items = tiles();
    const shown = items.length - 1;
    count.textContent = query ? `${shown} / ${entries.length}` : String(entries.length);
    count.hidden = entries.length === 0;
    empty.textContent = entries.length === 0 ? '还没有安装额外插件' : '没有找到匹配的插件';
    empty.hidden = shown > 0;
    list.update(groupedRows(items));
}
function toastError(error) { kit.toast(error.message || String(error), {tone:'danger'}); }
async function call(method, args = {}) {
    try {
        const result = await drifox.rpc(method, args);
        if (!result.ok) throw new Error('操作未能完成');
    } catch (error) { toastError(error); }
}
function renderRow(node, row) {
    node.textContent = '';
    node.classList.remove('list-item');
    node.classList.add('hub-row');
    for (const tile of row.tiles) node.append(renderTile(tile));
}
// 悬停按钮、右键菜单和更多按钮使用同一份操作，位置与侧栏原生菜单一致。
const positions = [
    ['bottom', '下方'], ['left', '左侧'], ['right', '右侧'], ['full', '替换聊天区'],
];
function placement(tile) {
    if (tile.kind === 'window') return '独立窗口';
    if (tile.kind !== 'card') return '';
    if (tile.container === 'top') return '上方';
    return positions.find(([key]) => key === tile.container)?.[1] || '选择位置';
}
function entryActions(tile) {
    const {key, kind} = tile;
    const actions = [];
    if (kind === 'card') {
        for (const [container, label] of positions) {
            actions.push({
                icon:container, label:container === 'full' ? label : '移到' + label, checked:tile.container === container,
                action:() => call('move', {key, container}),
            });
        }
        actions.push('-');
    }
    if (kind === 'card' || kind === 'window') {
        actions.push({icon:'external', label:'弹出', action:() => call('popout', {key, kind})});
    }
    if (tile.plugin) {
        actions.push({
            icon:'pin', label:tile.pinned ? '取消固定' : '固定到常驻区',
            action:() => call('pin', {key, kind, pinned:!tile.pinned}),
        });
    }
    return actions;
}

function appendActions(card, tile) {
    const options = entryActions(tile);
    if (!options.length) return;
    const controls = el('div', 'hub-actions');
    for (const option of options) {
        if (option === '-' || option.icon === 'pin') continue;
        const button = kit.button('', {
            variant:'ghost', icon:option.icon, title:option.label, onClick:option.action,
        });
        button.tabIndex = -1; // 键盘从「更多」统一访问，避免每行多出五个 Tab 停靠点。
        button.classList.add(option.icon === 'external' ? 'hub-popout' : 'hub-position');
        if (option.checked) button.classList.add('current');
        controls.append(button);
    }
    const more = kit.button('', {variant:'ghost', icon:'more', title:'更多操作'});
    more.classList.add('hub-more');
    more.setAttribute('aria-label', tile.title + '的更多操作');
    more.setAttribute('aria-haspopup', 'menu');
    more.setAttribute('aria-expanded', 'false');
    function showMenu() {
        const rect = more.getBoundingClientRect();
        kit.menu(rect.left, rect.bottom, options, more);
    }
    more.onclick = () => {
        if (openMenu?.trigger === more) closeMenu(false);
        else showMenu();
    };
    card.oncontextmenu = event => {
        event.preventDefault();
        event.stopPropagation();
        kit.menu(event.clientX, event.clientY, options, more);
    };
    card.onkeydown = event => {
        if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
            event.preventDefault();
            showMenu();
        }
    };
    if (controls.childElementCount) card.append(controls);
    card.append(more);
}

function renderTile(tile) {
    if (tile.create) {
        const card = el('button', 'hub-card hub-create');
        card.type = 'button';
        card.append(el('span', 'hub-create-icon', '+'), el('span', 'hub-title', '创建插件'));
        card.title = '让 AI 帮你创建一个插件';
        card.onclick = () => call('create');
        return card;
    }
    const card = el('div', 'hub-card');
    const open = el('button', 'hub-open');
    open.type = 'button';
    open.title = tile.title;
    open.setAttribute('aria-label', tile.title);
    open.onclick = () => call('activate', {key:tile.key, kind:tile.kind});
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
    if (tile.pinned) name.append(el('span', 'hub-pin', '固定'));
    label.append(name);
    const place = placement(tile);
    if (place) label.append(el('span', 'hub-place', place));
    open.append(image, label);
    card.append(open);
    appendActions(card, tile);
    return card;
}

// Qt 侧空白区点击、切页和窗口切换都可从这里结束交互，不清空搜索词。
window.dismissHubInteraction = () => {
    closeMenu(false);
    document.activeElement?.blur();
};
window.addEventListener('blur', window.dismissHubInteraction);
window.addEventListener('resize', () => {
    closeMenu(false);
    const next = window.innerWidth <= 400 ? 1 : 2;
    if (columns !== next) { columns = next; render(); }
});
body.addEventListener('scroll', () => closeMenu(false), true);
drifox.on('entries', data => { entries = data.entries || []; render(); });
drifox.on('load-error', message => { body.textContent = ''; body.append(el('div','hub-error',message)); });
