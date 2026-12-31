"""差异审阅交互。脚本嵌入本地文档，避免额外的静态资源请求。"""

REVIEW_CONTROLS = r"""
<script>

(function() {
    'use strict';
    const files = window._dm;
    if (!files.length) return;
    const $ = (selector, root = document) => root.querySelector(selector);
    const all = (selector, root = document) => Array.from(root.querySelectorAll(selector));
    const scroll = $('.diff-scroll'), bar = $('.view-bar'), nav = $('.change-nav');
    const picker = $('.path-picker'), tree = $('.tree-list'), options = $('.options');
    const rail = $('.rail'), marks = $('.rail-marks'), find = $('.find-bar'), query = $('input', find);
    const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
    const items = all('.tree-item', tree);
    let active, bridge, channel, noticeTimer, font = 14, lineHeight = 25;
    let hits = [], hit = -1, searchTimer, match, drag, pendingScroll = false;
    const history = [], foldThreshold = 8;
    function notice(text) {
        const node = $('.notice');
        node.textContent = text;
        node.hidden = false;
        clearTimeout(noticeTimer);
        noticeTimer = setTimeout(() => node.hidden = true, 2800);
    }

    // 每个版本的行号独立建索引。两种布局、评论、折叠和搜索共享代码文本和坐标。
    function model(index) {
        const file = files[index];
        if (file.rows) return file;
        const block = document.getElementById(file.id);
        const data = document.getElementById('ld-' + file.id);
        const lines = data ? JSON.parse(data.textContent) : Array.from(block.firstElementChild.children, row => {
            if (row.classList.contains('hh')) return '@@';
            const sign = {added:'+', deleted:'-', context:' '}[row.dataset.type];
            return sign + row.lastElementChild.textContent;
        });
        const unified = [], split = [], changes = [], old = new Map(), newer = new Map();
        let a = 1, b = 1, delta = 0, contextLines = 0, canFold = false;
        function cell(i, side) {
            const n = data ? (side === 'old' ? a++ : b++) :
                Number(block.firstElementChild.children[i].children[side === 'old' ? 0 : 1].textContent);
            const c = {n, side, text:lines[i].slice(1), source:i};
            if (n) (side === 'old' ? old : newer).set(n, c);
            return c;
        }
        function add(list, left, right, type, change) {
            const layout = list === unified ? 'unified' : 'split';
            const row = {left, right, type, change, visible:list.length};
            list.push(row);
            if (left) left[layout] = row;
            if (right) right[layout] = row;
            if (change && !change[layout]) change[layout] = row;
        }
        for (let i=0; i<lines.length;) {
            const text = lines[i];
            if (text.startsWith('@@')) {
                contextLines = 0;
                const m = text.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)/);
                if (m) { a = Number(m[1]); b = Number(m[2]); }
                add(unified, null, null, 'header');
                add(split, null, null, 'header');
                i++;
            } else if (text[0] === '-' || text[0] === '+') {
                contextLines = 0;
                const change = {id:changes.length, old:[], new:[], delta};
                changes.push(change);
                while (i<lines.length && lines[i][0] === '-') {
                    const c = cell(i++, 'old');
                    change.old.push(c);
                    add(unified, c, null, 'deleted', change);
                }
                while (i<lines.length && lines[i][0] === '+') {
                    const c = cell(i++, 'new');
                    change.new.push(c);
                    add(unified, null, c, 'added', change);
                }
                delta += change.new.length - change.old.length;
                for (let j=0; j<Math.max(change.old.length,change.new.length); j++) {
                    const l = change.old[j], r = change.new[j];
                    add(split, l, r, !l ? 'added' : !r ? 'deleted' : 'modified', change);
                }
            } else {
                if (++contextLines>=foldThreshold) canFold = true;
                const l = cell(i, 'old'), r = cell(i, 'new');
                if (data && !text.startsWith(' ')) {
                    old.delete(l.n); newer.delete(r.n);
                    a--; b--; l.n = r.n = 0; l.text = r.text = text;
                }
                add(unified, l, r, 'context');
                add(split, l, r, 'context');
                i++;
            }
        }
        Object.assign(file, {index, block, rows:{unified,split}, changes, old, newer, dynamic:!!data, canFold, views:{}});
        if (!file.notes) {
            Object.assign(file, {current:-1, notes:new Map(), folds:new Map(), undone:new Set()});
        } else {
            const point = p => p && unified[p.source][p.side==='old' ? 'left' : 'right'];
            file.anchor.point = point(file.anchor.point);
            file.currentPoint = point(file.currentPoint);
            file.last = point(file.last);
        }
        return file;
    }
    function rowHtml(row, lang, pairs) {
        if (row.type === 'header') return window._cv === 'split' ?
            '<div class="ds-pair hh" data-type="hunk-header"></div>' : '<div class="du-row hh" data-type="hunk-header"></div>';
        const l = row.left, r = row.right;
        const highlight = text => hlTok(text,lang);
        function code(c) {
            if (!c) return '';
            const pair = c.split;
            if (pair.type!=='modified') return highlight(c.text);
            let part = pairs.get(pair);
            if (!part) {
                part = wd(pair.left.text, pair.right.text, highlight);
                pairs.set(pair,part);
            }
            return c===pair.left ? part.o : part.n;
        }
        if (window._cv === 'unified') return uRow(l?.n,r?.n,code(r || l),row.type);
        const kind = {modified:'mod',deleted:'del',added:'add',context:'ctx'}[row.type];
        const left = code(l);
        return sPair(kind,l?.n,r?.n,left,row.type==='context' ? left : code(r),row.type);
    }
    function visibleRows(file, layout) {
        const rows = file.rows[layout];
        if (!file.canFold) return rows;
        const visible = [];
        for (let i=0; i<rows.length;) {
            if (rows[i].type !== 'context') { visible.push(rows[i++]); continue; }
            const start = i;
            while (i < rows.length && rows[i].type === 'context') i++;
            const end = i, size = end - start;
            if (size < foldThreshold) { visible.push(...rows.slice(start,end)); continue; }
            const key = rows[start].right.source;
            if (!file.folds.has(key)) file.folds.set(key, {
                head:start && rows[start-1].type !== 'header' ? 3 : 0,
                tail:end < rows.length && rows[end].type !== 'header' ? 3 : 0
            });
            const fold = file.folds.get(key);
            const from = start + fold.head, to = end - fold.tail;
            for (let j=start; j<end; j++) {
                const row = rows[j];
                row.fold = fold;
                row.visible = -1;
                if (file.expanded || fold.open || j<from || j>=to) visible.push(row);
                else if (j === from) visible.push({type:'fold', fold, count:to-from, left:row.left, right:row.right});
            }
        }
        visible.forEach((row,i) => row.visible = i);
        return visible;
    }
    function foldNode(row) {
        const node = document.createElement('div');
        node.className = 'fold-btn';
        node.innerHTML = '<button title="从上方展开十行" aria-label="从上方展开十行">10</button><button>展开 ' + row.count +
            ' 行未更改代码</button><button title="从下方展开十行" aria-label="从下方展开十行">10</button>';
        if (row.count<=10) { node.firstElementChild.hidden = true; node.lastElementChild.hidden = true; }
        all('button',node).forEach((btn,i) => btn.onclick = () => {
            const anchor = remember();
            if (i===1) row.fold.open = true;
            else row.fold[i===0 ? 'head' : 'tail'] += 10;
            rebuild(anchor);
        });
        return node;
    }
    function prepareView(file) {
        const layout = window._cv;
        let view = file.views[layout];
        if (!view) {
            let group = $('[data-view="'+layout+'"]',file.block);
            if (!group) {
                group = document.createElement('div');
                group.className = 'diff-' + layout;
                group.dataset.view = layout;
                file.block.appendChild(group);
            }
            view = file.views[layout] = {group, mounted:new Map(), nodes:new Map()};
            if (!file.dynamic) {
                const rows = file.rows[layout];
                Array.from(group.children).forEach((el,i) => view.nodes.set(rows[i],el));
            }
        }
        if (!view.list) {
            view.list = visibleRows(file,layout);
            view.virtual = file.dynamic && view.list.length > 120 && !file.complete;
        }
        for (const group of file.block.children) group.style.display = group === view.group ? '' : 'none';
        file.view = view;
        return view;
    }
    function bindRow(el, row) {
        el._row = row;
        if (!bridge?.appendDraft || el._bound || row.type === 'fold' || row.type === 'header') return;
        el._bound = true;
        all('.du-num, .ds-num',el).forEach((cell,i) => {
            const point = i ? row.right : row.left;
            if (!point?.n) return;
            cell._point = point;
            cell.classList.add('line-action');
            cell.tabIndex = 0;
            cell.setAttribute('role','button');
            cell.title = label(point,point) + ' · 点击评论，拖动或按 Shift 选多行';
            cell.setAttribute('aria-label',cell.title);
        });
    }
    function paintRow(el,row) {
        el.classList.toggle('current-line', active.currentPoint?.[window._cv] === row);
        el.classList.toggle('hit', !!match && match[window._cv] === row);
        const range = active.range;
        const point = range && (range.start.side === 'old' ? row.left : row.right);
        el.classList.toggle('selected-line', !!point && point.n>=range.start.n && point.n<=range.end.n);
        el.classList.toggle('undone', !!row.change && active.undone.has(row.change.id));
    }
    function repaint() {
        active.view.mounted.forEach((el,row) => paintRow(el,row));
    }
    // 长差异仅挂载可视行及上下缓冲。保持重叠节点，包括其上的编辑框和原生文本选择。
    function render(center) {
        const view = active.view, {group,list,virtual,mounted} = view;
        if (!virtual && view.initialized) return;
        const height = Math.max(1,Math.ceil(scroll.clientHeight/lineHeight));
        // 换行和评论会改变实际行高。滚动时优先用视口内的行作锚点，跨屏拖动才按占位高度估算。
        let first = center === undefined ? Math.floor(scroll.scrollTop/lineHeight) : center - Math.floor(height/2);
        let pin, top;
        if (virtual && center === undefined && mounted.size) {
            const rect = scroll.getBoundingClientRect();
            const hit = document.elementFromPoint(rect.left+rect.width/2,rect.top+9);
            const el = hit?.closest('.du-row,.ds-pair,.fold-btn,.review-note');
            pin = el?._anchor || el;
            if (pin?._row && mounted.get(pin._row)===pin) {
                first = pin._row.visible;
                top = pin.getBoundingClientRect().top;
            } else {
                pin = null;
                const last = mounted.get(list[view.hi-1]);
                if (last) {
                    const gap = rect.top - last.getBoundingClientRect().bottom;
                    if (gap>=0) first = view.hi + Math.floor(gap/lineHeight);
                }
            }
            if ((view.lo===0 || first>=view.lo+5) && (view.hi===list.length || first+height<=view.hi-5)) return;
        }
        const lo = virtual ? clamp(first-14,0,Math.max(0,list.length-height-14)) : 0;
        const hi = virtual ? Math.min(list.length, first+height+15) : list.length;
        if (lo === view.lo && hi === view.hi) return;
        view.lo = lo; view.hi = hi;
        const rows = list.slice(lo,hi), remain = new Set(rows);
        for (const [row,el] of mounted) {
            if (!remain.has(row)) { el.remove(); mounted.delete(row); }
        }
        if (!view.initialized) {
            group.textContent = '';
            view.initialized = true;
        }
        // 用行数表达占位，缩放时缓存文件和未显示的布局也会一起更新。
        const above = Math.max(0,lo-(list[0]?.type==='header' ? 1 : 0));
        group.style.paddingTop = 'calc('+above+' * var(--lh))';
        group.style.paddingBottom = 'calc('+(list.length-hi)+' * var(--lh))';
        const missing = rows.filter(row => row.type !== 'fold' && !mounted.has(row) && !view.nodes.has(row));
        if (missing.length) {
            // 词级高亮只在同一批次的两侧共享，避免浏览完整个文件后仍保留每行 HTML。
            const batch = document.createElement('div'), pairs = new Map(), lang = active.block.dataset.lang;
            batch.innerHTML = missing.map(row => rowHtml(row,lang,pairs)).join('');
            for (const row of missing) {
                const el = batch.firstElementChild;
                el.remove();
                view.nodes.set(row, el);
            }
        }
        let next = null;
        for (let i=rows.length-1;i>=0;i--) {
            const row = rows[i];
            let el = mounted.get(row);
            if (!el) {
                el = row.type === 'fold' ? foldNode(row) : view.nodes.get(row);
                if (virtual) view.nodes.delete(row);
                bindRow(el,row);
                group.insertBefore(el,next);
                mounted.set(row,el);
            }
            paintRow(el,row);
            next = el;
        }
        if (!list.length) group.textContent = '此文件没有可显示的文本差异';
        placeNotes();
        if (pin && pin.isConnected) scroll.scrollTop += pin.getBoundingClientRect().top-top;
    }
    function placeNotes() {
        const {mounted,group} = active.view;
        for (const {form,end} of active.notes.values()) {
            const el = mounted.get(end[window._cv]);
            if (el && (form.parentNode !== group || form._anchor !== el)) { el.after(form); form._anchor = el; }
            if (!el && form.parentNode === group) { form.remove(); form._anchor = null; }
        }
    }
    function remember() {
        const rect = scroll.getBoundingClientRect();
        const top = rect.top + rect.height/2;
        const node = document.elementFromPoint(rect.left+rect.width/2,top)?.closest('.du-row,.ds-pair');
        if (node?._row && active.view.mounted.has(node._row) && (node._row.left || node._row.right)) {
            return {top:scroll.scrollTop,point:node._row.right || node._row.left,offset:node.getBoundingClientRect().top-top};
        }
        let best, distance = Infinity;
        for (const [row,el] of active.view.mounted) {
            if (!row.left && !row.right) continue;
            const offset = el.getBoundingClientRect().top - top;
            if (Math.abs(offset)<distance) {
                distance = Math.abs(offset);
                best = {point:row.right || row.left,offset};
            }
        }
        return {top:scroll.scrollTop, ...best};
    }
    function reveal(point,offset=0) {
        const row = point?.[window._cv];
        if (!row) return;
        if (row.visible < 0 && row.fold) {
            row.fold.open = true;
            rebuild();
        }
        render(row.visible);
        placeNotes();
        const el = active.view.mounted.get(row);
        if (!el) return;
        const rect = scroll.getBoundingClientRect();
        scroll.scrollTop += el.getBoundingClientRect().top - rect.top - rect.height/2 - offset;
    }
    function restore(anchor) {
        const row = anchor?.point?.[window._cv];
        if (row && row.visible >= 0 && anchor.top > 0) reveal(anchor.point,anchor.offset);
        else {
            render(0);
            scroll.scrollTop = anchor?.top || 0;
            if (active.view.virtual) render();
        }
        updateRail();
    }
    function rebuild(anchor) {
        for (const view of Object.values(active.views)) {
            view.list = null;
            if (active.dynamic && !active.complete) view.nodes.clear();
            view.mounted.clear();
            view.initialized = false;
            view.lo = view.hi = -1;
        }
        prepareView(active);
        restore(anchor);
        drawRail();
    }


    function updateRail() {
        const height = Math.max(1,scroll.scrollHeight);
        const thumb = $('i',rail);
        thumb.hidden = height<=scroll.clientHeight;
        thumb.style.height = Math.min(100,100*scroll.clientHeight/height)+'%';
        thumb.style.top = (100*scroll.scrollTop/height)+'%';
    }
    function rowAtContentY(y) {
        const view = active.view, list = view.list;
        if (!list.length) return null;
        const sr = scroll.getBoundingClientRect();
        let top = Infinity, bottom = -Infinity, best = null, distance = Infinity;
        for (const [row, el] of view.mounted) {
            const r = el.getBoundingClientRect();
            const a = r.top-sr.top+scroll.scrollTop, b = r.bottom-sr.top+scroll.scrollTop;
            top = Math.min(top, a); bottom = Math.max(bottom, b);
            if (y >= a && y < b) return row;
            const d = y < a ? a-y : y > b ? y-b : 0;
            if (d < distance) { distance = d; best = row; }
        }
        if (!view.virtual || (view.mounted.size && y >= top && y <= bottom)) return best;
        const lo = view.lo ?? 0, hi = view.hi ?? 0;
        const index = y < top
            ? lo - Math.ceil((top-y)/lineHeight)
            : hi + Math.floor((y-bottom)/lineHeight);
        return list[clamp(index, 0, list.length-1)];
    }
    function drawRail() {
        // 按改动行在正文中的真实纵向位置映射到轨道，与滚动条滑块共用 scrollHeight 坐标。
        const pixels = Math.max(1, rail.clientHeight);
        const height = Math.max(1, scroll.scrollHeight);
        const scale = Math.min(1, pixels/height);
        active.view.railHeight = height;
        const spans = [], layout = window._cv, {group, mounted, list, lo} = active.view;
        const offset = scroll.scrollTop - scroll.getBoundingClientRect().top;
        const bounds = group.getBoundingClientRect();
        // 行按文档顺序排列。可见行直接取边界，未挂载的行位于上下占位区，位置与 render 的 padding 一致。
        function edge(row, bottom) {
            const node = mounted.get(row);
            if (node) return node.getBoundingClientRect()[bottom ? 'bottom' : 'top'] + offset;
            const i = row.visible + (bottom ? 1 : 0);
            if (row.visible < lo) return bounds.top + offset + (i - (list[0].type==='header' ? 1 : 0))*lineHeight;
            return bounds.bottom + offset - (list.length-i)*lineHeight;
        }
        function addSpan(change, kind, cells, from=0, to=cells.length) {
            if (from>=to) return;
            const top = edge(cells[from][layout], false), bottom = edge(cells[to-1][layout], true);
            const start = clamp(Math.floor(top*scale), 0, Math.max(0, pixels-3));
            const end = Math.min(pixels, Math.max(start+3, Math.ceil(bottom*scale)));
            const last = spans[spans.length-1];
            if (last && last.start===start && last.end===end) {
                if (kind!==last.kind) last.kind = 'mod';
                if (change.id===active.current) last.change = change;
                return;
            }
            spans.push({start, end, kind, change});
        }
        for (const change of active.changes) {
            if (layout === 'split') {
                const paired = Math.min(change.old.length, change.new.length);
                addSpan(change, 'mod', change.old, 0, paired);
                addSpan(change, 'del', change.old, paired);
                addSpan(change, 'add', change.new, paired);
            } else {
                addSpan(change, 'del', change.old);
                addSpan(change, 'add', change.new);
            }
        }
        marks.innerHTML = spans.map(({start, end, kind, change}) => {
            const first = change.new[0] || change.old[0];
            return '<button tabindex="-1" data-change="'+change.id+'" class="'+kind+
                (change.id===active.current ? ' current' : '')+'" style="top:'+100*start/pixels+
                '%;height:'+100*(end-start)/pixels+'%" title="'+label(first,first)+
                '  +'+change.new.length+' −'+change.old.length+'"></button>';
        }).join('');
        updateRail();
    }
    rail.onclick = e => {
        const rect = rail.getBoundingClientRect();
        const pixels = Math.max(1, rect.height);
        const height = Math.max(1, scroll.scrollHeight);
        const scale = Math.min(1, pixels/height);
        const y = clamp((e.clientY-rect.top)/scale, 0, height);
        const row = rowAtContentY(y);
        if (e.target.dataset.change !== undefined) {
            const id = Number(e.target.dataset.change);
            if (row?.change?.id!==id || e.target.offsetHeight<=6) { go(id); return; }
            active.current = id;
            active.currentPoint = row.right || row.left;
            repaint(); updateNav(); drawRail();
        }
        if (row && row.type!=='fold' && (row.right || row.left)) reveal(row.right || row.left);
        else scroll.scrollTop = y - scroll.clientHeight/2;
    };
    scroll.addEventListener('scroll', () => {
        if (pendingScroll) return;
        pendingScroll = true;
        requestAnimationFrame(() => {
            pendingScroll = false;
            if (active.view.virtual) render();
            // 换行或评论进出视口会改变文档高度，轨道标记需与滑块一起重新定位。
            if (active.view.railHeight!==scroll.scrollHeight) drawRail();
            else updateRail();
        });
    });
    function updateNav() {
        const {current,changes} = active;
        $('output',nav).textContent = (current<0 ? '' : (current+1)+'/')+changes.length;
        $('.prev',nav).disabled = current<=0;
        $('.next',nav).disabled = current+1>=changes.length;
    }
    function go(index) {
        const change = active.changes[index];
        if (!change) return;
        active.current = index;
        const row = change[window._cv];
        active.currentPoint = row.right || row.left;
        reveal(active.currentPoint);
        repaint(); updateNav(); drawRail();
    }
    $('.prev',nav).onclick = () => go(active.current-1);
    $('.next',nav).onclick = () => go(active.current+1);
    function layout(name) {
        if (name === window._cv) return;
        const anchor = remember();
        window._cv = name;
        for (const btn of all('.view-tgl button')) {
            const on = btn.id === 'btn-'+name;
            btn.classList.toggle('active',on);
            btn.setAttribute('aria-pressed',String(on));
        }
        prepareView(active);
        restore(anchor);
        placeNotes(); repaint(); drawRail();
    }
    $('#btn-split').onclick = () => layout('split');
    $('#btn-unified').onclick = () => layout('unified');
    // Servo 的原生 select 会转交宿主弹窗。两个选项菜单都在文档内使用视口坐标定位。
    const choiceMenu = document.createElement('div');
    choiceMenu.id = 'review-choice-menu';
    choiceMenu.className = 'choice-menu';
    choiceMenu.hidden = true;
    choiceMenu.setAttribute('role','menu');
    document.body.appendChild(choiceMenu);
    let trigger = null;
    function closeChoice(focus=false) {
        if (!trigger) return;
        const origin = trigger;
        trigger = null;
        choiceMenu.hidden = true;
        origin.setAttribute('aria-expanded','false');
        if (focus) origin.focus();
    }
    function positionChoice() {
        if (!trigger) return;
        const rect = trigger.getBoundingClientRect();
        if (!rect.width || !rect.height) { closeChoice(); return; }
        const gap = 4, edge = 6;
        const below = window.innerHeight - rect.bottom - gap - edge;
        const above = rect.top - gap - edge;
        choiceMenu.style.maxHeight = Math.max(0,Math.max(below,above))+'px';
        const height = choiceMenu.offsetHeight;
        const x = clamp(rect.right-choiceMenu.offsetWidth,edge,window.innerWidth-choiceMenu.offsetWidth-edge);
        choiceMenu.style.left = Math.round(x)+'px';
        choiceMenu.style.top = Math.round(below>=height || below>=above ? rect.bottom+gap : Math.max(edge,rect.top-height-gap))+'px';
    }
    function choice(button,labels,onChange) {
        button.setAttribute('aria-controls',choiceMenu.id);
        button.setAttribute('aria-haspopup','menu');
        button.setAttribute('aria-expanded','false');
        let index = 0;
        function open() {
            closeChoice();
            trigger = button;
            button.setAttribute('aria-expanded','true');
            choiceMenu.setAttribute('aria-label',button.title);
            choiceMenu.textContent = '';
            labels.forEach((text,i) => {
                const option = document.createElement('button');
                option.type = 'button';
                option.tabIndex = -1;
                option.textContent = text;
                option.setAttribute('role','menuitemradio');
                option.setAttribute('aria-checked',String(i===index));
                option.onclick = () => {
                    closeChoice(true);
                    button.textContent = text;
                    if (index!==i) { index = i; onChange(i); }
                };
                choiceMenu.appendChild(option);
            });
            choiceMenu.hidden = false;
            positionChoice();
            choiceMenu.children[index].focus();
        }
        button.onclick = () => trigger===button ? closeChoice(true) : open();
        button.onkeydown = e => {
            if (e.key==='ArrowDown' || e.key==='ArrowUp') {
                e.preventDefault(); e.stopPropagation(); open();
            }
        };
    }
    choiceMenu.onkeydown = e => {
        const items = Array.from(choiceMenu.children);
        const i = items.indexOf(e.target);
        if (e.key==='Tab') { closeChoice(true); return; }
        e.stopPropagation();
        e.preventDefault();
        if (e.key==='Escape') closeChoice(true);
        if (e.key==='Enter' || e.key===' ') e.target.click();
        if (e.key==='Home') items[0].focus();
        if (e.key==='End') items[items.length-1].focus();
        if (e.key==='ArrowDown') items[(i+1)%items.length].focus();
        if (e.key==='ArrowUp') items[(i+items.length-1)%items.length].focus();
    };
    choiceMenu.onclick = e => e.stopPropagation();
    document.addEventListener('focusin', e => {
        if (trigger && e.target!==trigger && !choiceMenu.contains(e.target)) closeChoice();
    });
    document.addEventListener('click', e => {
        if (trigger && e.target!==trigger && !choiceMenu.contains(e.target)) closeChoice();
    },true);
    window.addEventListener('resize',positionChoice);
    window.addEventListener('blur',()=>closeChoice());
    const filter = $('.file-tools input'), todo = $('.progress input');
    let scope = 0;
    choice($('.scope-choice'), ['当前文件','全部文件','新增行','删除行'], i => { scope = i; search(); });
    const checked = new Set();
    function progress() {
        const done = checked.has(active.index);
        $('.counts').setAttribute('aria-pressed',String(done));
        $('.counts').title = $('.reviewed').textContent = done ? '取消已审阅' : '标记已审阅';
        $('.progress span').textContent = '已审阅 '+checked.size+' / '+files.length;
        const value = filter.value.trim().toLowerCase();
        let count = 0;
        items.forEach((item,i) => {
            item.hidden = (todo.checked && checked.has(i)) || !files[i].path.toLowerCase().includes(value);
            if (!item.hidden) count++;
            item.classList.toggle('done',checked.has(i));
        });
        $('.no-results').hidden = count>0;
    }
    choice($('.sort-choice'), ['原顺序','修改量','文件名','目录'], index => {
        const sorted = files.map((f,i) => ({path:f.path, additions:f.additions, deletions:f.deletions, index:i, name:f.path.split(/[\\/]/).pop()}));
        const compare = [(a,b)=>a.index-b.index,(a,b)=>b.additions+b.deletions-a.additions-a.deletions,
            (a,b)=>a.name.localeCompare(b.name),(a,b)=>a.path.localeCompare(b.path)];
        sorted.sort(compare[index]).forEach(f => tree.appendChild(items[f.index]));
    });
    filter.oninput = todo.onchange = progress;
    $('.counts').onclick = $('.reviewed').onclick = () => {
        if (checked.has(active.index)) checked.delete(active.index);
        else checked.add(active.index);
        progress();
    };
    function setMenu(on) {
        options.hidden = !on;
        $('.more').setAttribute('aria-expanded',String(on));
        if (on) {
            $('.earlier').disabled = active.index === 0;
            $('.later').disabled = active.index === files.length-1;
            $('.expand').textContent = active.expanded ? '折叠未更改代码' : '展开全部上下文';
            $('.complete').hidden = active.rows.unified.length<=120;
            $('.complete').textContent = active.complete ? '按视口加载' : '显示完整文件差异';
        }
    }
    function setPicker(on) {
        document.body.classList.toggle('picker-open',on);
        picker.setAttribute('aria-expanded',String(on));
        if (on) { filter.focus(); filter.select(); }
    }
    $('.more').onclick = () => setMenu(options.hidden);
    picker.onclick = () => setPicker(!document.body.classList.contains('picker-open'));
    document.addEventListener('click', e => {
        if (!e.target.closest('.file-menu,.path-picker')) setPicker(false);
        if (!e.target.closest('.more,.zoom')) setMenu(false);
    });
    function select(index, fromSearch=false) {
        if (!files[index]) return;
        drag = null;
        setPicker(false);
        if (active && index === active.index) return;
        if (active) {
            active.anchor = remember();
            active.block.hidden = true;
            items[active.index].classList.remove('active');
            if (!fromSearch && !find.hidden) closeFind();
        }
        active = model(index);
        active.block.hidden = false;
        items[index].classList.add('active');
        const parts = active.path.replace(/\\/g,'/').split('/');
        const name = parts.pop();
        $('.path-file').textContent = name;
        picker.classList.toggle('short-name',name.length<=16);
        $('.path-parent bdi').textContent = parts.length ? parts.join(' / ')+' /' : '';
        picker.title = active.path+' · 选择文件';
        $('.counts span:first-child').textContent = '+'+active.additions;
        $('.counts span:last-child').textContent = '−'+active.deletions;
        prepareView(active);
        restore(active.anchor);
        placeNotes(); updateNav(); progress(); drawRail(); repaint();
        // 仅缓存最近三个文件的动态 DOM。编辑表单独立保存，重访时按行号挂回。
        if (history.includes(index)) history.splice(history.indexOf(index),1);
        history.push(index);
        if (history.length>3) {
            const cold = files[history.shift()];
            if (cold.dynamic) {
                for (const {form} of cold.notes.values()) { form.remove(); form._anchor = null; }
                cold.block.textContent = '';
                cold.views = {};
                cold.view = null;
                // 评论回调需要保留原始行对象。其余冷文件只保存位置和审阅状态，重访时从补丁重建。
                if (!cold.notes.size) {
                    const ref = p => p && {source:p.source, side:p.side};
                    cold.anchor.point = ref(cold.anchor.point);
                    cold.currentPoint = ref(cold.currentPoint);
                    cold.last = ref(cold.last);
                    cold.rows = cold.changes = cold.old = cold.newer = null;
                }
            }
        }
    }
    tree.onclick = e => {
        const item = e.target.closest('.tree-item');
        if (item) {
            e.preventDefault();
            select(Number(item.dataset.target.slice(5)));
            if (!e.detail) picker.focus();
        }
    };
    $('.earlier').onclick = () => select(active.index-1);
    $('.later').onclick = () => select(active.index+1);
    $('.expand').onclick = () => {
        const anchor = remember();
        active.expanded = !active.expanded;
        active.folds.clear();
        // 收起上下文时，已写评论所在行应继续可见。
        if (!active.expanded) {
            visibleRows(active,window._cv);
            for (const {end} of active.notes.values()) {
                const fold = end[window._cv].fold;
                if (fold) fold.open = true;
            }
        }
        rebuild(anchor);
    };
    $('.complete').onclick = () => {
        const anchor = remember();
        active.complete = !active.complete;
        rebuild(anchor);
    };
    $('.wrap').onclick = e => {
        const anchor = remember();
        e.target.textContent = scroll.classList.toggle('no-wrap') ? '开启自动换行' : '关闭自动换行';
        restore(anchor);
        drawRail();
    };
    function zoom(value) {
        const anchor = remember();
        font = clamp(value,10,26);
        lineHeight = font+11;
        scroll.style.setProperty('--fs',font+'px');
        scroll.style.setProperty('--lh',lineHeight+'px');
        $('.zoom button:nth-child(2)').textContent = font+' px';
        restore(anchor);
        drawRail();
    }
    all('.zoom button').forEach((btn,i) => btn.onclick = () => zoom([font-1,14,font+1][i]));
    window.addEventListener('resize', () => {
        if (active) { if (active.view.virtual) render(); drawRail(); }
    });

    // 搜索以补丁行号为准，包含折叠区及尚未创建 DOM 的文件。
    function showFind(jump) {
        find.hidden = false;
        if (jump) {
            query.value = ':';
            search();
        } else if (query.value) search();
        query.placeholder = jump ? '跳转到行' : '搜索差异';
        query.focus();
        if (!jump) query.select();
        else query.setSelectionRange(1,1);
        drawRail();
    }
    function closeFind() {
        closeChoice();
        clearTimeout(searchTimer);
        find.hidden = true;
        hits = []; match = null; hit = -1;
        $('output',find).textContent = '';
        repaint(); drawRail();
    }
    function visit(i) {
        if (!hits.length) return;
        hit = (i+hits.length)%hits.length;
        const [index,source] = hits[hit];
        const row = model(index).rows.unified[source];
        all('.hit',scroll).forEach(el => el.classList.remove('hit'));
        match = row.right || row.left;
        select(index,true);
        reveal(match);
        repaint();
        $('output',find).textContent = (hit+1)+'/'+hits.length;
    }
    function search() {
        clearTimeout(searchTimer);
        searchTimer = null;
        hits = []; match = null; hit = -1;
        const value = query.value, mode = scope;
        const exact = $('.case').getAttribute('aria-pressed') === 'true';
        const needle = exact ? value : value.toLowerCase();
        const line = /^:(-?)(\d+)$/.exec(value);
        if (line) {
            const point = (line[1] ? active.old : active.newer).get(Number(line[2]));
            if (point) hits.push([active.index,point.source]);
        } else if (needle && value !== ':') {
            const matches = (text,start=0) => (exact ? text : text.toLowerCase()).includes(needle,start);
            for (let i=0;i<files.length;i++) {
                if (mode!==1 && i!==active.index) continue;
                // 单栏行与原始补丁一一对应。未打开的文件只扫描行文本，命中并跳转时才创建两种布局。
                const data = !files[i].rows && document.getElementById('ld-' + files[i].id);
                if (data) {
                    const lines = JSON.parse(data.textContent);
                    for (let j=0;j<lines.length;j++) {
                        const text = lines[j];
                        if (!text.startsWith('@@') && matches(text, '+- '.includes(text[0]) ? 1 : 0)) hits.push([i,j]);
                    }
                    continue;
                }
                for (const row of model(i).rows.unified) {
                    if (mode===2 && row.type!=='added' || mode===3 && row.type!=='deleted') continue;
                    const p = row.right || row.left;
                    if (p && matches(p.text)) hits.push([i,p.source]);
                }
            }
        }
        if (hits.length) visit(0);
        else {
            $('output',find).textContent = !value ? '' : line ? '未包含此行' : '0';
            repaint();
        }
    }
    $('.find',options).onclick = () => showFind(false);
    $('.jump').onclick = () => showFind(true);
    $('.close-find').onclick = closeFind;
    function advance(step) {
        if (searchTimer || !hits.length) search();
        else visit(hit+step);
    }
    $('.forward').onclick = () => advance(1);
    $('.back',find).onclick = () => advance(-1);
    $('.case').onclick = e => {
        e.target.setAttribute('aria-pressed',String(e.target.getAttribute('aria-pressed')!=='true'));
        search();
    };
    query.oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(search,120); };
    query.onkeydown = e => {
        if (e.key==='Enter' && !e.isComposing) {
            e.preventDefault();
            advance(e.shiftKey ? -1 : 1);
        }
    };


    function label(start,end) {
        return (start.side==='old' ? '旧版' : '新版')+'第 '+start.n+(start.n===end.n?'':'–'+end.n)+' 行';
    }
    function rangeFor(a,b) {
        if (!a || !b || a.side!==b.side) return;
        const [start,end] = a.n<=b.n ? [a,b] : [b,a];
        const map = start.side==='old' ? active.old : active.newer;
        const lines = [];
        for (let n=start.n;n<=end.n;n++) {
            const c = map.get(n);
            if (!c) { notice('所选范围包含补丁未提供的行，请分段选择'); return; }
            lines.push(c.text);
        }
        return {start,end,lines};
    }
    function note(a,b) {
        const range = rangeFor(a,b);
        if (!range) return;
        const {start,end,lines} = range, file = active;
        const key = [start.side,start.n,end.n].join('/');
        const existing = file.notes.get(key);
        if (existing && $('textarea',existing.form)) { $('textarea',existing.form).focus(); return; }
        const previous = file.range;
        if (previous && !previous.input.value && !previous.input.disabled) previous.cancel();
        file.range = range;
        const form = document.createElement('form');
        form.className = 'review-note';
        form.dataset.side = start.side;
        form.innerHTML = '<strong></strong><div class="range-tools"></div>'+
            '<textarea aria-label="行评论" placeholder="写下修改建议，或选择上方操作…"></textarea>'+
            '<div class="note-actions"><span class="note-status" role="status"></span>'+
            '<button type="button">取消</button><button type="submit" disabled>加入对话草稿</button></div>';
        const title = '审阅 '+file.path+'（'+label(start,end)+'）';
        const tools = $('.range-tools',form), input = $('textarea',form), status = $('.note-status',form);
        const submit = $('[type=submit]',form), cancel = $('[type=button]',form);
        $('strong',form).textContent = label(start,end);
        function action(name,fn) {
            const button = document.createElement('button');
            button.type = 'button'; button.textContent = name;
            button.onclick = fn;
            tools.appendChild(button);
            return button;
        }
        function remove() {
            if (file.range===range) file.range = null;
            file.notes.delete(key);
            form.remove(); repaint(); drawRail();
        }
        Object.assign(range,{form,input,cancel:remove});
        file.notes.set(key,range);
        action('复制代码', () => { bridge.copyText(lines.join('\n')); notice('已复制代码'); });
        action('引用', () => send(input.value.trim()));
        for (const [name,text] of [['解释','请解释这段代码和修改意图。'],['检查','请检查这段代码的正确性、边界条件和潜在风险。'],
            ['重写','请在保持现有接口和行为的前提下重新实现这段代码。'],['补测试','请为这段代码补充正常情况和边界情况的测试。']]) {
            action(name, () => { input.value = text+(input.value?'\n'+input.value:''); input.oninput(); input.focus(); });
        }
        const change = start.unified.change;
        if (change && change===end.unified.change) {
            action('复制改动块', () => {
                const a = change.old[0]?.n ?? change.new[0].n-change.delta-1;
                const b = change.new[0]?.n ?? change.old[0].n+change.delta-1;
                const hunk = '@@ -'+a+','+change.old.length+' +'+b+','+change.new.length+' @@';
                bridge.copyText([hunk,...change.old.map(c=>'-'+c.text),...change.new.map(c=>'+'+c.text)].join('\n')+'\n');
                notice('已复制此处差异');
            });
        }
        if (change && change===end.unified.change && file.reversible) {
            const undo = action(file.undone.has(change.id)?'重新应用此处':'撤销此处', () => {
                undo.disabled = true;
                const revert = !file.undone.has(change.id);
                bridge.toggleChange(file.path,change.id,revert,error => {
                    undo.disabled = false;
                    if (error) {status.textContent = error; return;}
                    if (revert) file.undone.add(change.id); else file.undone.delete(change.id);
                    for (const {form,start} of file.notes.values()) {
                        const button = $('.revert',form);
                        if (button && start.unified.change===change) button.textContent = revert?'重新应用此处':'撤销此处';
                    }
                    status.textContent = revert?'已撤销此改动块，当前显示回合快照':'已重新应用';
                    repaint();
                });
            });
            undo.className = 'revert';
            undo.title = '作用于整个连续改动块，需确认后写入磁盘';
        }
        cancel.onclick = remove;
        input.oninput = () => submit.disabled = !input.value.trim();
        input.onkeydown = e => {
            if (e.isComposing) return;
            if (e.key==='Escape') { e.stopPropagation(); remove(); }
            if (e.key==='Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submit.click(); }
        };
        function send(body) {
            if (input.disabled) return;
            submit.disabled = cancel.disabled = input.disabled = true;
            const text = title+'\n'+lines.map(line=>'> '+line).join('\n')+(body?'\n'+body:'');
            bridge.appendDraft(title,text,error => {
                if (error) {
                    status.textContent = error; input.disabled = cancel.disabled = false; input.oninput(); return;
                }
                if (file.range===range) file.range = null;
                file.notes.delete(key);
                file.notes.set(Symbol(),range);
                $('strong',form).textContent = label(start,end)+' · 已加入引用';
                const p = document.createElement('p');
                p.className = 'note-body'; p.textContent = body;
                input.replaceWith(p); tools.remove(); $('.note-actions',form).remove();
                repaint(); drawRail();
            });
        }
        form.onsubmit = e => { e.preventDefault(); if (!submit.disabled) send(input.value.trim()); };
        placeNotes(); repaint(); drawRail(); input.focus();
    }
    scroll.addEventListener('mousedown', e => {
        if (e.button!==0 || !e.target._point) return;
        drag = e.target._point;
        e.preventDefault();
    });
    scroll.addEventListener('mouseover', e => {
        const point = e.target._point;
        if (!drag || !point || point.side!==drag.side || !(e.buttons&1)) return;
        for (const [row,el] of active.view.mounted) {
            const p = drag.side==='old' ? row.left : row.right;
            el.classList.toggle('selected-line',!!p && p.n>=Math.min(drag.n,point.n) && p.n<=Math.max(drag.n,point.n));
        }
    });
    document.addEventListener('mouseup', e => {
        const start = drag, end = e.target._point;
        drag = null;
        if (!start) return;
        repaint();
        if (end && start!==end && start.side===end.side) {
            active.last = start;
            note(start,end);
        }
    });
    scroll.addEventListener('click', e => {
        const point = e.target._point;
        if (!point) return;
        const start = e.shiftKey && active.last?.side===point.side ? active.last : point;
        active.last = start;
        note(start,point);
    });
    scroll.addEventListener('keydown', e => {
        if (e.target._point && ['Enter',' '].includes(e.key)) { e.preventDefault(); e.target.click(); }
    });
    document.addEventListener('keydown', e => {
        if (e.isComposing || !e.key) return;
        const key = e.key.toLowerCase(), mod = e.metaKey || e.ctrlKey;
        if (key==='escape') {
            if (trigger) closeChoice(true);
            else if (document.body.classList.contains('picker-open')) { setPicker(false); picker.focus(); }
            else if (!options.hidden) { setMenu(false); $('.more').focus(); }
            else closeFind();
            return;
        }
        if (trigger || e.target.closest('textarea,input,[contenteditable=true]')) return;
        if (mod && (key==='f' || key==='g')) showFind(key==='g');
        else if (mod && ['+','=','-','0'].includes(key)) zoom(key==='0'?14:font+(key==='-'?-1:1));
        else if (e.altKey && ['arrowup','arrowdown'].includes(key)) select(active.index+(key==='arrowup'?-1:1));
        else if (!mod && !e.altKey && ['j','k'].includes(key)) go(Math.max(0,active.current+(key==='j'?1:-1)));
        else return;
        e.preventDefault();
    });
    select(0);
    function bindReview(connection) {
        bridge = connection.objects.review;
        $('.open-source').onclick = () => bridge.openFile(active.path);
        $('.copy-path').onclick = $('.copy-menu').onclick = () => { bridge.copyText(active.path); notice('已复制文件路径'); };
        if (!bridge.appendDraft) return;
        const paths = new Set(bridge.reversibleFiles || []);
        for (const file of files) file.reversible = paths.has(file.path);
        active.view.mounted.forEach((el,row)=>bindRow(el,row));
    }
    window.connectDiffReview = transport => {
        if (!channel) channel = new QWebChannel(transport,bindReview);
    };
    if (window.qt && qt.webChannelTransport) window.connectDiffReview(qt.webChannelTransport);
})();
</script>
"""
