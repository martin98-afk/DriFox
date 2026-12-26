const heading = el('strong');
const total = el('span', 'muted');
const header = el('header');
header.append(heading, total);
const host = el('div', 'tasks');
document.getElementById('root').append(header, host);

function report(error) {
    kit.toast(error.message, {tone: 'danger'});
}

const list = kit.list(host, {
    rowHeight: 52,
    key: item => item.id,
    recycleKey: (item, node) => node && node.contains(document.activeElement) ? null : 'task',
    render(node, item) {
        if (!node.firstChild) {
            const button = el('button');
            button.type = 'button';
            // 节点可能已滚到另一条记录，不能闭包捕获首次渲染的 item。
            button.addEventListener('click', () => {
                drifox.rpc('toggle', {row_id: node.dataset.key}).catch(report);
            });
            button.append(el('span', 'mark'), el('span', 'title'));
            node.append(button);
        }
        const button = node.firstChild;
        button.setAttribute('aria-pressed', String(item.done));
        button.firstChild.textContent = item.done ? '✓' : '';
        button.lastChild.textContent = item.title;
        node.classList.toggle('selected', item.done);
    },
});

let rev = -1;
let indexes = new Map();
let recovering = false;
let missed = 0;
function snapshot(data) {
    if (data.rev < rev) return;
    heading.textContent = data.title;
    total.textContent = data.items.length + ' 项';
    indexes = new Map(data.items.map((row, i) => [row.id, i]));
    list.update(data.items);
    rev = data.rev;
}

async function recover(version) {
    // 同一批缺口共用一次请求。等待时若有更新的缺口，检查快照是否已覆盖。
    missed = Math.max(missed, version);
    if (recovering) return;
    recovering = true;
    try {
        await Promise.resolve();
        do {
            missed = 0;
            snapshot(await drifox.rpc('snapshot'));
        } while (missed > rev);
    } catch (error) {
        report(error);
    } finally {
        recovering = false;
    }
}

drifox.on('data', snapshot);
drifox.on('edits', patch => {
    if (patch.rev <= rev) return;
    if (patch.base !== rev) return recover(patch.rev);
    const changes = Object.entries(patch.rows);
    if (changes.some(([id, row]) => !indexes.has(id) || id !== row.id)) return recover(patch.rev);
    for (const [id, row] of changes) list.patch(indexes.get(id), row);
    rev = patch.rev;
});
