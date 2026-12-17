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
        a.kind === b.kind && a.badge === b.badge && a.pinned === b.pinned && a.icon === b.icon);
}
function sameRow(a, b) {
    return Boolean(a && b && a.tiles.length === b.tiles.length &&
        a.tiles.every((tile, index) => sameTile(tile, b.tiles[index])));
}
function tiles() {
    const visible = entries.filter(item => !query || `${item.title} ${item.plugin} ${item.kind}`.toLowerCase().includes(query));
    return [{id:'create-plugin', create:true, title:'创建插件'}, ...visible].map(item => ({
        id:item.id || item.key,
        create:Boolean(item.create),
        key:item.key,
        kind:item.kind,
        plugin:item.plugin,
        title:item.title,
        badge:item.badge,
        pinned:item.pinned,
        icon:item.icon,
    }));
}
function groupedRows(items) {
    const rows = [];
    for (let i = 0; i < items.length; i += 2) {
        rows.push({id:'row-' + i, tiles:items.slice(i, i + 2)});
    }
    return rows;
}
function render() {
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
        if (method !== 'close' && method !== 'activate' && method !== 'create') load();
    } catch (error) { toastError(error); }
}
function load() {
    drifox.rpc('entries').then(data => {
        entries = data.entries || [];
        render();
    }).catch(toastError);
}
function renderRow(node, row) {
    node.textContent = '';
    node.className = 'hub-row';
    for (const tile of row.tiles) node.append(renderTile(tile));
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
    card.setAttribute('role', 'button');
    card.tabIndex = 0;
    card.title = tile.title;
    const image = el('span', 'hub-icon');
    if (tile.icon) {
        const img = el('img');
        img.src = tile.icon;
        img.alt = '';
        image.append(img);
    } else {
        image.textContent = tile.title.slice(0, 1) || '•';
    }
    const title = el('span', 'hub-title', tile.title);
    card.append(image, title);
    if (tile.badge) card.append(el('span', 'hub-badge', tile.badge));
    if (tile.pinned) card.append(el('span', 'hub-pin', '固定'));
    const more = kit.button('', {variant:'ghost', icon:'more', size:'sm', title:'更多操作'});
    more.classList.add('hub-more');
    more.onclick = event => {
        event.stopPropagation();
        const rect = more.getBoundingClientRect();
        const options = [];
        if (tile.kind === 'card') {
            options.push(...[
                ['移到下方', 'bottom'], ['移到左侧', 'left'],
                ['移到右侧', 'right'], ['替换聊天区', 'full'],
            ].map(([label, container]) => ({label, action:() => call('move', {key:tile.key, container})})), '-');
        }
        if (tile.plugin) options.push({label:tile.pinned?'取消固定':'固定到常驻区', action:() => call('pin', {key:tile.key, pinned:!tile.pinned})});
        kit.menu(rect.left, rect.bottom, options);
    };
    card.append(more);
    card.onclick = () => call('activate', {key:tile.key});
    card.onkeydown = event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); call('activate', {key:tile.key}); }
    };
    return card;
}

drifox.on('entries', data => { entries = data.entries || []; render(); });
drifox.on('load-error', message => { body.textContent = ''; body.append(el('div','hub-error',message)); });
load();
