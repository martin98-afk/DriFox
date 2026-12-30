# -*- coding: utf-8 -*-
"""组件库脚本：外壳、控件、虚拟列表、浮层、桥接客户端。

全局命名空间（页面脚本直接用，不需要 import）：

- ``drifox.rpc(method, args)`` → Promise
- ``drifox.on(event, fn)`` / ``drifox.off`` → 订阅 Python 侧 ``emit`` 的事件
- ``shell.mount(opts)`` → 统一 App 外壳（标题/搜索/关闭 + 标签导航 + 内容区）
- ``kit.*`` → 控件工厂（button / switch / search / tabs / chips / badge / list / …）

两条纪律：

- **列表超过阈值自动转虚拟滚动**，DOM 节点数恒定，与数据量无关。
- **文本省略走 JS**：Servo 不实现 ``text-overflow`` / ``line-clamp``，标了
  ``data-fit`` 的节点按实测宽度二分截断。
"""

NAME = "kit"

SCRIPT = r"""
'use strict';

/* ── 基础 ─────────────────────────────────────────── */
function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
}

const ICONS = {
    search: '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2L14 14"/>',
    close: '<path d="M4.5 4.5L15.5 15.5M15.5 4.5L4.5 15.5"/>',
    plus: '<path d="M8 3v10M3 8h10"/>',
    check: '<path d="M3.5 8.5l3 3 6-7"/>',
    chevron: '<path d="M6 3.5L10.5 8 6 12.5"/>',
    trash: '<path d="M3.5 4.5h9M6.5 4.5V3h3v1.5M5 4.5l.6 8h4.8l.6-8"/>',
    refresh: '<path d="M13 8a5 5 0 1 1-1.6-3.7M13 3v3h-3"/>',
    pin: '<path d="M9.5 2.5l4 4-1.5 1.5-.8 3.2-4.9-4.9 3.2-.8zM6.3 9.7L2.5 13.5"/>',
    folder: '<path d="M2.5 4.5h4l1.5 1.5h5.5v6.5h-11z"/>',
    'folder-plus': '<path d="M3.384 2.064Q2.568 2.232 1.956 2.82Q1.344 3.408 1.104 4.2Q1.032 4.44 1.032 4.8Q1.008 5.256 0.984 6.744L1.008 17.424Q1.032 18.48 1.056 18.624Q1.296 19.56 1.944 20.172Q2.592 20.784 3.504 20.952Q3.792 21 12 21Q20.208 21 20.496 20.952Q21.408 20.784 22.068 20.172Q22.728 19.56 22.944 18.624Q22.968 18.48 22.992 17.64V13.2Q23.016 7.992 22.992 7.704Q22.872 6.84 22.392 6.192Q21.768 5.376 20.736 5.088L20.496 5.016L11.856 4.992L11.688 4.92Q11.496 4.824 11.4 4.728Q11.304 4.632 10.824 3.912Q10.44 3.36 10.224 3.096Q10.008 2.832 9.792 2.664Q9.6 2.52 9.336 2.364Q9.072 2.208 8.88 2.16Q8.52 2.04 8.148 2.028Q7.776 2.016 5.952 2.016H3.96Q3.552 2.04 3.384 2.064ZM8.328 4.08Q8.52 4.176 8.628 4.296Q8.736 4.416 9.204 5.112Q9.672 5.808 9.96 6.096Q10.536 6.672 11.328 6.912L11.568 6.984H15.888Q20.208 7.008 20.304 7.044Q20.4 7.08 20.544 7.176Q20.688 7.272 20.76 7.344Q20.832 7.416 20.904 7.584L20.976 7.752V18.264L20.904 18.432Q20.712 18.792 20.352 18.936L20.184 18.984H3.816L3.648 18.936Q3.288 18.792 3.096 18.432L3.024 18.264V4.752L3.096 4.584Q3.192 4.368 3.384 4.212Q3.576 4.056 3.816 4.032Q3.984 4.008 6.048 4.008H8.136ZM11.76 9.024Q11.544 9.072 11.352 9.252Q11.16 9.432 11.064 9.648Q11.04 9.768 11.028 9.948Q11.016 10.128 11.016 10.896V12L8.736 12.024L8.568 12.096Q8.112 12.312 8.028 12.816Q7.944 13.32 8.28 13.68Q8.424 13.824 8.592 13.92L8.784 13.992L11.016 14.016V15.096Q11.016 15.792 11.016 16.008Q11.04 16.296 11.088 16.416Q11.136 16.536 11.28 16.68Q11.592 16.992 12 16.992Q12.408 16.992 12.72 16.68Q12.864 16.536 12.912 16.416Q12.96 16.296 12.984 16.008Q12.984 15.792 12.984 15.096V14.016L15.216 13.992L15.408 13.92Q15.768 13.728 15.912 13.368Q16.056 13.008 15.924 12.648Q15.792 12.288 15.432 12.096L15.264 12.024L12.984 12V10.896Q12.984 10.128 12.972 9.948Q12.96 9.768 12.936 9.648Q12.792 9.312 12.456 9.132Q12.12 8.952 11.76 9.024Z"/>', // AppIcon.FOLDER_ADD: icons/folder-plus.svg
    file: '<path d="M4 2.5h5l3 3v8H4zM9 2.5v3h3"/>',
    more: '<circle cx="4" cy="8" r="1"/><circle cx="8" cy="8" r="1"/><circle cx="12" cy="8" r="1"/>',
    external: '<path d="M9.5 3h3.5v3.5M13 3L7.5 8.5M12 9.5v3.5H3.5V4.5H7"/>',
    filter: '<path d="M2.5 3.5h11l-4.2 5v4l-2.6 1v-5z"/>',
    archive: '<path d="M2.5 3.5h11v2.5h-11zM3.5 6v6.5h9V6M6.5 8.5h3"/>',
    warn: '<path d="M8 2.5l6 10.5H2zM8 6.5v3.2M8 11.3v.2"/>',
    inbox: '<path d="M2.5 9.5l1.8-6h7.4l1.8 6v3.5h-11zM2.5 9.5h3.2l.8 1.5h3l.8-1.5h3.2"/>',
    clock: '<circle cx="8" cy="8" r="5.5"/><path d="M8 4.8V8l2.2 1.4"/>',
    copy: '<path d="M5.5 5.5h8v8h-8zM2.5 10.5v-8h8"/>',
    edit: '<path d="M11.5 2.5l2 2L6 12H4v-2zM10 4l2 2"/>',
    star: '<path d="M8 2.2l1.8 3.7 4 .5-2.9 2.8.7 4L8 11.3 4.4 13.2l.7-4L2.2 6.4l4-.5z"/>',
};
/* Servo 的 SVG 内 stroke 不跟随 CSS color（会落成近黑，深色主题下完全看不见），
   所以图标必须显式给具体色值。取主题变量解析后的实际颜色，跟着换肤走。
   解析结果按变量名缓存（getComputedStyle 每次都要样式解析，行重渲染时每行
   2~3 个图标；换肤时 __applyTheme 清空）。 */
const themeColorCache = {};
function themeColor(name, fallback) {
    if (Object.hasOwn(themeColorCache, name)) return themeColorCache[name];
    try {
        const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        const out = value || fallback;
        themeColorCache[name] = out;
        return out;
    } catch (e) {
        return fallback;
    }
}
/* 图标模板缓存：滚动时每帧新建行会创建 2~3 个 SVG，克隆模板比
   createElementNS + 逐个 setAttribute + innerHTML 便宜；换肤时清空。 */
const iconTemplates = new Map();
function icon(name, size, color, fallback) {
    const themeVar = /^--/.test(color || '') ? color : (color ? '' : '--text-secondary');
    const colorFallback = fallback || '#b9b3c2';
    const key = (name || '') + '|' + (size || 16) + '|' + (themeVar || color || '') + '|' + colorFallback;
    const cached = iconTemplates.get(key);
    if (cached) return cached.cloneNode(true);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('data-kit-icon', name || '');
    const filled = name === 'folder-plus';
    svg.setAttribute('viewBox', filled ? '0 0 24 24' : '0 0 16 16');
    svg.setAttribute('width', String(size || 16));
    svg.setAttribute('height', String(size || 16));
    const ink = themeVar ? themeColor(themeVar, colorFallback) : color;
    svg.setAttribute('fill', filled ? ink : 'none');
    svg.setAttribute('stroke', filled ? 'none' : ink);
    if (themeVar) {
        svg.setAttribute('data-kit-color', themeVar);
        svg.setAttribute('data-kit-fallback', colorFallback);
    }
    svg.setAttribute('stroke-width', '1.5');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.innerHTML = ICONS[name] || '';
    if (iconTemplates.size < 512) iconTemplates.set(key, svg);
    return svg.cloneNode(true);
}
/* Servo 不会因已渲染 SVG 的 stroke 变化而重绘（改属性/CSS 变量都只更新
   computed style）；换肤时按当前主题色重建克隆节点并替换以强制重绘。 */
function refreshIcons(root) {
    for (const svg of (root || document).querySelectorAll('svg[data-kit-color]')) {
        const parent = svg.parentNode;
        if (!parent) continue;
        const fresh = svg.cloneNode(true);
        fresh.setAttribute('stroke', themeColor(
            svg.getAttribute('data-kit-color'),
            svg.getAttribute('data-kit-fallback') || '#b9b3c2'
        ));
        parent.replaceChild(fresh, svg);
    }
}

/* ── 文本省略与高亮 ───────────────────────────────── */
/* Servo 不实现 text-overflow/line-clamp：按实际宽度二分截断，尾部补省略号 */
function highlightInto(node, text, query, append = null) {
    const q = (query || '').trim();
    const lower = text.toLowerCase();
    const lq = q.toLowerCase();
    let idx = q ? lower.indexOf(lq) : -1;
    // 仅标题命中时，摘要通常没有变化，保留原来的文本节点和排版。
    if (idx < 0 && !append) {
        if (node.firstElementChild || node.textContent !== text) node.textContent = text;
        return;
    }
    append ||= (start, end, marked) => {
        const part = text.slice(start, end);
        node.appendChild(marked ? el('mark', 'hl', part) : document.createTextNode(part));
    };
    node.textContent = '';
    let pos = 0;
    while (idx >= 0) {
        if (idx > pos) append(pos, idx, false);
        append(idx, idx + q.length, true);
        pos = idx + q.length;
        idx = lower.indexOf(lq, pos);
    }
    if (pos < text.length) append(pos, text.length, false);
}
// 同一批摘要使用相同字体。只在离屏画布量候选字符串，不用每个前缀都改一次真实行。
let summaryContext;
function fitSummary(full, width, ctx) {
    if (ctx.measureText(full).width <= width) return full;
    const chars = Array.from(full.slice(0, 480)).slice(0, 240);
    let lo = 0, hi = chars.length;
    while (lo < hi) {
        const mid = Math.ceil((lo + hi) / 2);
        const text = chars.slice(0, mid).join('').trimEnd() + '…';
        if (ctx.measureText(text).width <= width) lo = mid;
        else hi = mid - 1;
    }
    return chars.slice(0, lo).join('').trimEnd() + '…';
}
function fitText(node, query, width, ctx) {
    if (!node.hasAttribute('data-full')) node.setAttribute('data-full', node.textContent || '');
    const full = node.getAttribute('data-full') || '';
    const q = query != null ? query : node.getAttribute('data-query') || '';
    const fade = node.hasAttribute('data-fade');
    const w = width != null ? width : (fade ? 0 : node.clientWidth);
    // fade 节点不截断也不量宽度：文本/查询词没变就跳过（resize 时零 DOM 写入）
    const sig = full + '\u0001' + q + (fade ? '' : '\u0001' + w);
    if (node._fitSig === sig) return;
    node._fitSig = sig;
    node.setAttribute('data-query', q);
    if (fade) {
        // data-fade：不截断不加省略号，右侧由 CSS 渐隐遮罩处理（hover 时滑动显示全文）
        if (q) highlightInto(node, full, q);
        else if (node.firstElementChild || node.textContent !== full) node.textContent = full;
        return;
    }
    if (ctx && w > 0) {
        // 每行只存最后一次裁切。连续输入仅变更高亮时，无需再量一次摘要。
        let fit = node._summaryFit;
        if (!fit || fit.full !== full || fit.width !== w) {
            fit = node._summaryFit = {full, width: w, shown: fitSummary(full, w, ctx)};
        }
        highlightInto(node, fit.shown, q);
        return;
    }
    let text = full;
    let lead = '';
    if (q) {
        const idx = text.toLowerCase().indexOf(q.toLowerCase());
        if (idx > 36) { text = text.slice(idx - 12); lead = '…'; }
    }
    const shown = lead + text;
    node.textContent = shown;
    // 非 fade（普通数据列表）按实测宽度二分截断，尾部补省略号
    if (w > 0 && node.scrollWidth > w + 1) {
        let lo = 0;
        let hi = Math.min(shown.length, 240);
        while (lo < hi) {
            const mid = Math.ceil((lo + hi) / 2);
            node.textContent = shown.slice(0, mid).trimEnd() + '…';
            if (node.scrollWidth <= w + 1) lo = mid;
            else hi = mid - 1;
        }
        node.textContent = shown.slice(0, lo).trimEnd() + '…';
    }
    if (q) highlightInto(node, node.textContent, q);
}
function fitAll(root) {
    const nodes = (root || document).querySelectorAll('[data-fit]');
    // 先批量读宽度再逐个写：读写交替会让每个节点各触发一次强制布局
    const widths = new Array(nodes.length);
    for (let i = 0; i < nodes.length; i += 1) widths[i] = nodes[i].hasAttribute('data-fade') ? 0 : nodes[i].clientWidth;
    const summary = (root || document).querySelector('.result-detail');
    let ctx = null;
    if (summary) {
        if (summaryContext === undefined) {
            try { summaryContext = document.createElement('canvas').getContext('2d'); }
            catch (_) { summaryContext = null; }
        }
        const font = getComputedStyle(summary).font;
        if (font && summaryContext) {
            ctx = summaryContext;
            if (ctx.font !== font) ctx.font = font;
        }
    }
    for (let i = 0; i < nodes.length; i += 1) {
        fitText(nodes[i], undefined, widths[i], ctx && nodes[i].classList.contains('result-detail') ? ctx : null);
    }
}
let fitTimer = null;
function scheduleFit(root) {
    if (fitTimer) clearTimeout(fitTimer);
    fitTimer = setTimeout(() => fitAll(root), 90);
}

/* ── 桥接客户端 ───────────────────────────────────── */
let bridge = null;
const pendingCalls = [];
const handlers = new Map();

const drifox = {
    /** 调 Python 侧方法，返回 Promise。通道未就绪时排队，接上后统一发出。 */
    rpc(method, args) {
        return new Promise((resolve, reject) => {
            const run = () => {
                bridge.call(method, JSON.stringify(args || {}), (raw) => {
                    let res;
                    try { res = JSON.parse(raw); } catch (e) { reject(new Error('响应解析失败')); return; }
                    if (res && res.ok) resolve(res.value);
                    else reject(new Error((res && res.error) || '调用失败'));
                });
            };
            if (bridge) run(); else pendingCalls.push(run);
        });
    },
    /** 订阅事件；返回取消函数 */
    on(name, fn) {
        if (!handlers.has(name)) handlers.set(name, new Set());
        handlers.get(name).add(fn);
        return () => drifox.off(name, fn);
    },
    off(name, fn) {
        const set = handlers.get(name);
        if (set) set.delete(fn);
    },
    get connected() { return bridge !== null; },
};
window.drifox = drifox;

/* Python 侧批量下发的事件：[[name, payload], ...] */
window.__drifoxEvents = function (batch) {
    for (const entry of batch || []) {
        const set = handlers.get(entry[0]);
        if (!set) continue;
        for (const fn of Array.from(set)) {
            try { fn(entry[1]); } catch (e) { console.error('[webui] 事件处理失败 ' + entry[0] + ': ' + e); }
        }
    }
};

/* 主题/字号变更：只改写变量，不重建文档（不闪、不重启管道） */
window.__applyTheme = function (css) {
    const style = document.getElementById('theme');
    if (style) style.textContent = css;
    for (const key in themeColorCache) delete themeColorCache[key];
    iconTemplates.clear();
    for (const node of document.querySelectorAll('[data-fit]')) {
        delete node._fitSig;
        delete node._summaryFit;
    }
    refreshIcons(document);
    fitAll();
};

/* 宿主 setHtml 注入的握手函数。名字是硬编码契约：plugin_webview.setHtml 会在
   页面首段脚本前注入 `window.__drifoxConnectChannel`，并在文档加载完成后调用它。
   拿到 transport 后再建 QWebChannel —— 握手前 transport.send 还是内存队列，
   消息发不出去。 */
window.__drifoxConnectChannel = function (transport) {
    if (bridge) return;
    new QWebChannel(transport, function (channel) {
        bridge = channel.objects.webui;
        for (const run of pendingCalls.splice(0)) run();
        bridge.ready();
    });
};

/* ── 控件工厂 ─────────────────────────────────────── */
const kit = {};

kit.button = function (label, opts) {
    const o = opts || {};
    const node = el('button', 'btn' + (o.variant ? ' ' + o.variant : '') + (o.size === 'sm' ? ' sm' : ''));
    node.type = 'button';
    if (o.icon) node.appendChild(icon(o.icon, o.iconSize || 15));
    if (label) node.appendChild(el('span', '', label));
    if (o.title) { node.title = o.title; node.setAttribute('aria-label', o.title); }
    if (o.disabled) node.disabled = true;
    if (o.onClick) node.addEventListener('click', o.onClick);
    return node;
};

kit.switch = function (opts) {
    const o = opts || {};
    const node = el('button', 'switch');
    node.type = 'button';
    node.setAttribute('role', 'switch');
    const set = (value) => node.setAttribute('aria-checked', value ? 'true' : 'false');
    set(o.checked);
    if (o.label) node.setAttribute('aria-label', o.label);
    if (o.disabled) node.disabled = true;
    node.addEventListener('click', () => {
        const next = node.getAttribute('aria-checked') !== 'true';
        set(next);
        if (o.onChange) o.onChange(next);
    });
    node.setValue = set;
    return node;
};

kit.search = function (opts) {
    const o = opts || {};
    const node = el('div', 'search');
    const input = el('input');
    input.type = 'search';
    input.setAttribute('aria-label', o.label || '搜索');
    const hint = el('span', 'hint', o.placeholder || '搜索  /');
    hint.setAttribute('aria-hidden', 'true');
    const clear = el('button', 'clear', '×');
    clear.type = 'button';
    clear.title = '清空';
    clear.hidden = true;
    node.append(icon('search', 14), input, hint, clear);
    const sync = () => {
        hint.hidden = !!input.value;
        clear.hidden = !input.value;
    };
    // 候选阶段只更新输入框。取消组字时保留搜索结果、键盘目标和正文请求。
    let initial = null;
    let justFinished = null;
    const finish = () => {
        initial = null;
        justFinished = null;
        node.classList.remove('composing');
    };
    input.addEventListener('compositionstart', () => {
        initial = input.value;
        node.classList.add('composing');
    });
    input.addEventListener('compositionend', () => {
        if (initial === null) return;
        const changed = initial !== input.value;
        finish();
        justFinished = input.value;
        sync();
        if (changed && o.onInput) o.onInput(input.value);
    });
    input.addEventListener('input', e => {
        sync();
        if (initial !== null || e.isComposing) return;
        // 有些宿主会在取消组字后再发一次空 input，不能因此重置键盘位置。
        const duplicate = justFinished === input.value;
        justFinished = null;
        if (!duplicate && o.onInput) o.onInput(input.value);
    });
    input.addEventListener('keydown', (e) => {
        if (initial !== null || e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Escape' && input.value) {
            e.stopPropagation();
            finish();
            input.value = '';
            sync();
            if (o.onInput) o.onInput('');
        }
    });
    clear.addEventListener('click', () => {
        finish();
        input.value = '';
        sync();
        input.focus();
        if (o.onInput) o.onInput('');
    });
    if (o.value) { input.value = o.value; sync(); }
    node.focus = () => input.focus();
    node.input = input;
    node.set = (value) => { finish(); input.value = value || ''; sync(); };
    return node;
};

kit.field = function (opts) {
    const o = opts || {};
    const node = el('label', 'field');
    const input = el(o.multiline ? 'textarea' : 'input');
    if (!o.multiline) input.type = o.type || 'text';
    if (o.rows) input.rows = o.rows;
    if (o.value != null) input.value = o.value;
    const hint = el('span', 'hint', o.placeholder || '');
    hint.setAttribute('aria-hidden', 'true');
    node.append(input, hint);
    const sync = () => { hint.hidden = !!input.value; };
    input.addEventListener('input', () => { sync(); if (o.onInput) o.onInput(input.value); });
    sync();
    node.input = input;
    return node;
};

kit.tabs = function (items, opts) {
    const o = opts || {};
    const node = el('nav', 'app-nav');
    node.setAttribute('role', 'tablist');
    const buttons = new Map();
    const set = (value) => {
        for (const [key, btn] of buttons) btn.setAttribute('aria-pressed', String(key === value));
    };
    const build = (list) => {
        node.textContent = '';
        buttons.clear();
        for (const item of list || []) {
            const btn = el('button', 'tab');
            btn.type = 'button';
            btn.setAttribute('role', 'tab');
            btn.appendChild(el('span', '', item.label));
            if (item.count != null) btn.appendChild(el('span', 'count', String(item.count)));
            btn.addEventListener('click', () => { set(item.key); if (o.onChange) o.onChange(item.key); });
            buttons.set(item.key, btn);
            node.appendChild(btn);
        }
    };
    build(items);
    set(o.value);
    node.set = set;
    node.rebuild = (list, value) => { build(list); if (value != null) set(value); };
    node.setCount = (key, count) => {
        const btn = buttons.get(key);
        if (!btn) return;
        let tag = btn.querySelector('.count');
        if (count == null) {
            // 传 null/undefined = 不显示计数（切到归档页签时不展示历史条数）
            if (tag) tag.remove();
            return;
        }
        if (!tag) { tag = el('span', 'count'); btn.appendChild(tag); }
        tag.textContent = String(count);
    };
    return node;
};

kit.chips = function (items, opts) {
    const o = opts || {};
    const node = el('div', 'chips');
    const set = (value) => {
        for (const btn of node.querySelectorAll('.chip')) {
            btn.setAttribute('aria-pressed', String(btn.dataset.key === String(value)));
        }
    };
    for (const item of items || []) {
        const btn = el('button', 'chip', item.label);
        btn.type = 'button';
        btn.dataset.key = String(item.key);
        btn.addEventListener('click', () => { set(item.key); if (o.onChange) o.onChange(item.key); });
        node.appendChild(btn);
    }
    set(o.value);
    node.set = set;
    return node;
};

kit.badge = function (text, tone) {
    const node = el('span', 'badge', text);
    if (tone) node.dataset.tone = tone;
    return node;
};

kit.empty = function (opts) {
    const o = opts || {};
    const node = el('div', 'empty');
    node.appendChild(icon(o.icon || 'inbox', 34));
    node.appendChild(el('div', 'empty-title', o.title || '暂无内容'));
    if (o.desc) node.appendChild(el('div', 'empty-desc', o.desc));
    if (o.action) node.appendChild(o.action);
    return node;
};

kit.loading = function (text) {
    return el('div', 'loading', text || '正在读取…');
};

kit.skeleton = function (rows, height) {
    const node = el('div');
    const widths = [100, 84, 92, 70, 96];
    for (let i = 0; i < (rows || 5); i += 1) {
        const bar = el('div', 'skeleton');
        bar.style.height = (height || 16) + 'px';
        bar.style.width = widths[i % widths.length] + '%';
        node.appendChild(bar);
    }
    return node;
};

kit.avatar = function (opts) {
    const o = opts || {};
    const node = el('div', 'avatar' + (o.round ? ' round' : ''));
    if (o.src) {
        const img = el('img');
        img.src = o.src;
        img.alt = o.alt || '';
        node.appendChild(img);
    } else {
        node.textContent = (o.text || '?').slice(0, 2);
    }
    return node;
};

kit.progress = function (ratio) {
    const node = el('div', 'progress');
    const bar = el('i');
    node.appendChild(bar);
    const set = (value) => { bar.style.transform = 'scaleX(' + Math.max(0, Math.min(1, value || 0)) + ')'; };
    set(ratio);
    node.set = set;
    return node;
};

kit.pager = function (opts) {
    const o = opts || {};
    const node = el('div', 'pager');
    let page = o.page || 1;
    let pages = o.pages || 1;
    const info = el('span', 'pager-info');
    const go = (target) => {
        const wanted = Math.max(1, Math.min(pages, target));
        if (wanted === page) return;
        page = wanted;
        render();
        if (o.onChange) o.onChange(page);
    };
    const prev = kit.button('上一页', { size: 'sm', variant: 'ghost', onClick: () => go(page - 1) });
    const next = kit.button('下一页', { size: 'sm', variant: 'ghost', onClick: () => go(page + 1) });
    const render = () => {
        info.textContent = pages > 1 ? page + ' / ' + pages : '';
        prev.disabled = page <= 1;
        next.disabled = page >= pages;
    };
    node.append(prev, info, next);
    render();
    node.set = (p, total) => { page = p; pages = Math.max(1, total); render(); };
    return node;
};

/* ── 列表：keyed 增量 + 超阈值自动虚拟滚动 ──────────── */
/* DOM 节点数只与视口行数有关，与数据量无关。数据更新走 keyed 复用，不整页重绘。 */
kit.list = function (host, opts) {
    const o = opts || {};
    const threshold = o.virtualThreshold != null ? o.virtualThreshold : 200;
    let rowHeight = o.rowHeight || 50;
    const overscan = o.overscan != null ? o.overscan : 6;
    const keyOf = o.key || ((item) => (item.id != null ? item.id : item.key));
    let items = [];
    const nodes = new Map();
    let virtual = null;
    let spacer = null;
    let viewport = null;
    let scheduled = false;
    let fitDirty = false;
    let emptyNode = null;
    let adopted = false;
    let mountedStart = 0, mountedEnd = 0;
    let patchPending = false;

    function teardown() {
        for (const node of nodes.values()) node.remove();
        nodes.clear();
        if (spacer) spacer.remove();
        if (viewport) viewport.remove();
        if (emptyNode) emptyNode.remove();
        spacer = viewport = emptyNode = null;
        host.classList.remove('list-virtual');
        host.classList.add('list');
    }
    function setup(nextVirtual) {
        teardown();
        // 宿主可能被外部塞过首屏骨架屏；列表接管后这些节点不再归任何人管，
        // 不清就会永久留在列表下方（表现为一屏「光条」）。
        host.textContent = '';
        virtual = nextVirtual;
        if (virtual) {
            host.classList.remove('list');
            host.classList.add('list-virtual');
            spacer = el('div', 'spacer');
            viewport = el('div', 'viewport');
            host.append(spacer, viewport);
        }
        if (o.empty) {
            emptyNode = o.empty();
            emptyNode.hidden = true;
            host.appendChild(emptyNode);
        }
    }
    function range(scrolling, restoreTop) {
        if (!virtual) return [0, items.length];
        const height = host.clientHeight || 600;
        const top = Math.min(restoreTop ?? host.scrollTop, Math.max(0, items.length * rowHeight - height));
        const first = Math.floor(top / rowHeight);
        const last = Math.ceil((top + height) / rowHeight);
        // 小幅滚动先消耗预留行，距离边缘不足半个缓冲区时再补齐。
        const guard = Math.floor(overscan / 2);
        if (scrolling && (mountedStart === 0 || first >= mountedStart + guard) &&
            (mountedEnd === items.length || last <= mountedEnd - guard)) return null;
        return [Math.max(0, first - overscan), Math.min(items.length, last + overscan)];
    }
    function render(scrolling = false, restoreTop = null) {
        scheduled = false;
        // 自愈：外部若清空过宿主（如空态用 textContent='' 抹掉内容），
        // spacer/viewport 会一起被删。此时 virtual 标志仍是 true，不重建
        // 就永远回不到虚拟滚动 —— 表现为「上千行全部渲染、页面被拉长」。
        if (virtual && (!spacer || !viewport || !host.contains(spacer) || !host.contains(viewport))) {
            const keep = virtual;
            teardown();
            virtual = null;
            if (keep) setup(true);
            scrolling = false;
        }
        if (o.empty && (!emptyNode || !host.contains(emptyNode))) {
            emptyNode = o.empty();
            host.appendChild(emptyNode);
        }
        if (!items.length) {
            for (const node of nodes.values()) node.remove();
            nodes.clear();
            if (spacer) spacer.style.height = '0px';
            if (emptyNode) emptyNode.hidden = false;
            if (o.onRender) o.onRender();
            return;
        }
        const wantVirtual = items.length > (typeof threshold === 'function' ? threshold() : threshold);
        if (virtual !== wantVirtual) setup(wantVirtual);
        // 插件可能在挂载时往宿主 append 首屏占位（骨架屏）。首次渲染必须清掉，
        // 否则那些节点不归本组件管，会永久留在列表下方（一屏「光条」）。
        if (!adopted) {
            adopted = true;
            for (const child of Array.from(host.children)) {
                if (child === spacer || child === viewport || child === emptyNode) continue;
                child.remove();
            }
        }
        const nextRange = range(scrolling && !fitDirty, restoreTop);
        if (!nextRange) return;
        const [start, end] = nextRange;
        // 向下滚动时要把旧头部移到尾部。先摘掉可复用的离屏行，否则按正序
        // insertBefore 会逐一搬动仍在视口里的所有节点，还会打断其中的焦点。
        const rotateHead = scrolling && start > mountedStart && start < mountedEnd;
        mountedStart = start;
        mountedEnd = end;
        const wanted = new Map();
        for (let i = start; i < end; i += 1) wanted.set(String(keyOf(items[i])), i);
        // 只在本帧复用同结构的行。搜索换词时尽量保持节点在原位置，保留已建的按钮和图标。
        const spare = new Map();
        for (const [key, node] of nodes) {
            if (wanted.has(key)) continue;
            const kind = virtual && o.recycleKey && o.recycleKey(node._item, node, scrolling);
            if (kind) {
                if (!spare.has(kind)) spare.set(kind, []);
                spare.get(kind).push(node);
                if (rotateHead) node.remove();
            } else node.remove();
            nodes.delete(key);
        }
        for (const pool of spare.values()) pool.reverse();
        const ordered = [];
        let rendered = false;
        const revision = typeof o.revision === 'function' ? o.revision() : o.revision;
        for (const [key, index] of wanted) {
            let node = nodes.get(key);
            if (!node) {
                const kind = spare.size && o.recycleKey(items[index], null, scrolling);
                node = (kind && spare.get(kind)?.pop()) || el('div', 'list-item');
                node.dataset.key = key;
                nodes.set(key, node);
            }
            if (node._virtual !== !!virtual) {
                node._virtual = !!virtual;
                node.classList.toggle('virtual', !!virtual);
            }
            if (virtual) {
                if (node.style.height !== rowHeight + 'px') node.style.height = rowHeight + 'px';
                const tf = 'translateY(' + (index * rowHeight) + 'px)';
                if (node.style.transform !== tf) node.style.transform = tf;
            } else if (node.style.height || node.style.transform) {
                node.style.height = '';
                node.style.transform = '';
            }
            // 只重绘内容变化的行，维持图标节点和按钮状态，避免列表轻刷新时整栏闪动。
            const equal = typeof o.equal === 'function' ? o.equal(node._item, items[index]) : node._item === items[index];
            if (o.render && (node._item == null || !equal || node._renderRevision !== revision)) {
                o.render(node, items[index], index);
                rendered = true;
            }
            node._item = items[index];
            node._renderRevision = revision;
            ordered.push(node);
        }
        for (const pool of spare.values()) for (const node of pool) node.remove();
        const parent = virtual ? viewport : host;
        for (let i = 0; i < ordered.length; i += 1) {
            if (parent.children[i] !== ordered[i]) parent.insertBefore(ordered[i], parent.children[i] || null);
        }
        if (virtual && !scrolling) spacer.style.height = (items.length * rowHeight) + 'px';
        if (o.onRender) o.onRender();
        if (emptyNode) emptyNode.hidden = items.length > 0;
        if (rendered || fitDirty) {
            fitDirty = false;
            scheduleFit(parent);
        }
    }
    function schedule() {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => { if (scheduled) render(true); });
    }
    // 非虚拟模式滚动不改变可见集合，不需要重排（虚拟模式才按 range 增删行）
    host.addEventListener('scroll', () => { if (virtual) schedule(); }, { passive: true });
    if (window.ResizeObserver) {
        new ResizeObserver(() => { fitDirty = true; schedule(); }).observe(host);
    }

    return {
        node: host,
        update(next, height, restoreTop = null) {
            items = next || [];
            if (height) rowHeight = height;
            // 搜索结果可能短于原列表，先按目标位置挂载，再等占位高度更新后写入滚动值。
            render(false, restoreTop);
            if (restoreTop != null) host.scrollTop = restoreTop;
        },
        // 键和位置不变的单行更新。未挂载的虚拟行只改数据，滚入视口后才绘制。
        patch(index, item) {
            items[index] = item;
            const node = nodes.get(String(keyOf(item)));
            if (!node) return;
            o.render(node, item, index);
            node._item = item;
            if (o.onRender && !patchPending) {
                patchPending = true;
                Promise.resolve().then(() => { patchPending = false; o.onRender(); });
            }
        },
        get items() { return items; },
        scrollToIndex(index) {
            if (!virtual) return;
            host.scrollTop = Math.max(0, index * rowHeight - (host.clientHeight - rowHeight) / 2);
            // 跨屏定位后立即挂载目标。邻行仍在预留范围时，range 会跳过重排。
            render(true);
        },
        isVirtual() { return !!virtual; },
    };
};

/* ── 浮层：右键菜单 ───────────────────────────────── */
let openMenu = null;
function closeMenu() {
    if (!openMenu) return;
    const { node, restore } = openMenu;
    openMenu = null;
    node.remove();
    if (restore) restore();
}
kit.menu = function (x, y, items) {
    closeMenu();
    const node = el('ul', 'menu');
    node.setAttribute('role', 'menu');
    for (const item of items || []) {
        if (item === '-') { node.appendChild(el('hr')); continue; }
        const li = el('li');
        li.setAttribute('role', 'menuitem');
        if (item.icon) li.appendChild(icon(item.icon, 15));
        li.appendChild(el('span', '', item.label));
        if (item.kbd) li.appendChild(el('span', 'kbd', item.kbd));
        if (item.danger) li.className = 'danger';
        if (item.checked) li.setAttribute('aria-selected', 'true');
        if (item.disabled) { li.setAttribute('aria-disabled', 'true'); continue; }
        li.addEventListener('click', (e) => {
            e.stopPropagation();
            closeMenu();
            if (item.action) item.action();
        });
        node.appendChild(li);
    }
    document.body.appendChild(node);
    const box = node.getBoundingClientRect();
    const left = Math.max(4, Math.min(x, window.innerWidth - box.width - 4));
    const top = Math.max(4, Math.min(y, window.innerHeight - box.height - 4));
    node.style.left = left + 'px';
    node.style.top = top + 'px';
    const previous = document.activeElement;
    openMenu = { node, restore: () => { if (previous && previous.focus) previous.focus(); } };
    return node;
};
document.addEventListener('mousedown', (e) => {
    if (openMenu && !openMenu.node.contains(e.target)) closeMenu();
}, true);
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && openMenu) { e.stopPropagation(); closeMenu(); }
}, true);

/* ── 浮层：抽屉 ───────────────────────────────────── */
let openDrawer = null;
function closeDrawer() {
    if (!openDrawer) return;
    const { backdrop, node, onClose } = openDrawer;
    openDrawer = null;
    backdrop.remove();
    node.remove();
    if (onClose) onClose();
}
kit.drawer = function (opts) {
    const o = opts || {};
    closeDrawer();
    const backdrop = el('div', 'drawer-backdrop');
    const node = el('aside', 'drawer');
    node.setAttribute('role', 'dialog');
    node.setAttribute('aria-modal', 'true');
    const head = el('div', 'drawer-head');
    head.appendChild(el('div', 'drawer-title', o.title || ''));
    head.appendChild(kit.button('', { variant: 'ghost', icon: 'close', title: '关闭', onClick: closeDrawer }));
    const body = el('div', 'drawer-body');
    if (o.render) o.render(body);
    node.append(head, body);
    if (o.footer) {
        const foot = el('div', 'drawer-foot');
        for (const action of o.footer) foot.appendChild(action);
        node.appendChild(foot);
    }
    backdrop.addEventListener('mousedown', closeDrawer);
    document.body.append(backdrop, node);
    openDrawer = { backdrop, node, onClose: o.onClose };
    return { node, body, close: closeDrawer };
};
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && openDrawer) { e.stopPropagation(); closeDrawer(); }
}, true);

/* ── 浮层：Toast ──────────────────────────────────── */
let toastHost = null;
kit.toast = function (text, opts) {
    const o = opts || {};
    if (!toastHost) {
        toastHost = el('div', 'toasts');
        toastHost.setAttribute('aria-live', 'polite');
        document.body.appendChild(toastHost);
    }
    const node = el('div', 'toast', text);
    if (o.tone) node.dataset.tone = o.tone;
    toastHost.appendChild(node);
    setTimeout(() => {
        node.classList.add('leaving');
        setTimeout(() => node.remove(), 220);
    }, o.duration || 2200);
    return node;
};

/* ── 分栏拖拽 ─────────────────────────────────────── */
kit.grip = function (opts) {
    const o = opts || {};
    const node = el('div', 'grip');
    node.tabIndex = 0;
    node.setAttribute('role', 'separator');
    node.setAttribute('aria-label', o.label || '调整上下比例');
    node.setAttribute('aria-orientation', 'horizontal');
    const min = o.min != null ? o.min : 25;
    const max = o.max != null ? o.max : 75;
    let share = o.value != null ? o.value : 45;
    const apply = (value) => {
        share = Math.max(min, Math.min(max, Math.round(value)));
        if (o.target) o.target.style.setProperty('--share', share + '%');
        node.setAttribute('aria-valuenow', String(share));
        node.setAttribute('aria-valuemin', String(min));
        node.setAttribute('aria-valuemax', String(max));
        if (o.onChange) o.onChange(share);
    };
    node.addEventListener('keydown', (e) => {
        const map = { ArrowUp: share - 5, ArrowDown: share + 5, Home: min, End: max };
        if (e.key in map) { e.preventDefault(); apply(map[e.key]); }
    });
    const kind = window.PointerEvent ? 'pointer' : 'mouse';
    node.addEventListener(kind + 'down', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        node.focus();
        const start = e.clientY;
        const initial = share;
        const height = node.parentElement ? node.parentElement.clientHeight : 1;
        const move = (ev) => apply(initial + 100 * (ev.clientY - start) / height);
        const end = () => {
            window.removeEventListener(kind + 'move', move);
            for (const evt of [kind + 'up', 'pointercancel', 'blur']) window.removeEventListener(evt, end);
            if (o.onCommit) o.onCommit(share);
        };
        window.addEventListener(kind + 'move', move);
        for (const evt of [kind + 'up', 'pointercancel', 'blur']) window.addEventListener(evt, end);
    });
    apply(share);
    return node;
};

/* ── 外壳 ─────────────────────────────────────────── */
/* 每个插件页面同一个骨架：头部（菱形标题 + 搜索 + 动作 + 关闭）、标签导航、内容区 */
const shell = {
    mount(opts) {
        const o = opts || {};
        const root = document.getElementById('root');
        root.textContent = '';
        const app = el('div', 'app');
        const head = el('header', 'app-head');
        const title = el('h1', 'app-title', o.title || '');
        const slot = el('div', 'app-slot');
        const end = el('div', 'app-slot end');
        head.append(title, slot, end);
        let search = null;
        if (o.search) {
            search = kit.search(o.search);
            slot.appendChild(search);
        }
        for (const action of o.actions || []) end.appendChild(action);
        if (o.close) {
            end.appendChild(kit.button('', {
                variant: 'ghost', icon: 'close', title: o.closeLabel || '关闭', onClick: o.close,
            }));
        }
        app.appendChild(head);
        let nav = null;
        if (o.tabs && o.tabs.length) {
            nav = kit.tabs(o.tabs, { value: o.tab, onChange: o.onTab });
            app.appendChild(nav);
        }
        const body = el('main', 'app-body' + (o.flush ? ' flush' : '') + (o.panes ? ' panes' : ''));
        app.appendChild(body);
        root.appendChild(app);

        /* 全局快捷键：/ 聚焦搜索 */
        document.addEventListener('keydown', (e) => {
            if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
            const tag = (e.target && e.target.tagName) || '';
            if (tag === 'INPUT' || tag === 'TEXTAREA') return;
            if (!search) return;
            e.preventDefault();
            search.focus();
        });

        return {
            node: app,
            body,
            head,
            title,
            nav,
            search,
            setTitle(text) { title.textContent = text; },
            setTabs(list, value) { if (nav) nav.rebuild(list, value); },
            setTab(key) { if (nav) nav.set(key); },
            clear() { body.textContent = ''; return body; },
            toast: kit.toast,
            menu: kit.menu,
            drawer: kit.drawer,
        };
    },
};
window.kit = kit;
window.shell = shell;

/* hover 安全点：Servo 页在指针离开视口后不会收到 mouseleave，:hover 与标题
   滑动会卡在最后一行。宿主 ServoView.leaveEvent 把指针 move 到这里（1×1
   无样式命中元素），让渲染器刷新 hover 链并派发 mouseleave。 */
(() => {
    const safe = document.createElement('div');
    safe.id = 'dr-hover-safe';
    safe.setAttribute('aria-hidden', 'true');
    safe.style.cssText =
        'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;pointer-events:auto;'
        + 'z-index:2147483647;margin:0;padding:0;border:0;background:transparent;';
    if (document.body) document.body.appendChild(safe);
})();
"""
