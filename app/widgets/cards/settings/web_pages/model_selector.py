"""选模卡片的本地文档。只接收展示数据，选择操作以当前快照中的行号回传。"""

from app.utils.web_channel_client import web_channel_script
from app.widgets.cards.settings.web_settings_page import _CSP, _font_css, _is_dark, _theme_css


def theme() -> str:
    palette = (
        "--paper:var(--surface);--band:var(--sunken);--line:var(--border);--ink:var(--text);"
        "--muted:var(--text-secondary);--blue:var(--accent);--picked:var(--selected);--over:var(--hover);"
        "--field:var(--sunken);--stroke:var(--border);color-scheme:dark"
        if _is_dark() else
        "--paper:#fff;--band:#f1f6fc;--line:#dfe9f5;--ink:#192e48;--muted:#4f647e;"
        "--blue:#154fc5;--picked:#e4efff;--over:#f0f5fc;--field:#fff;--stroke:#becfe4;color-scheme:light"
    )
    return _theme_css() + _font_css() + ":root{" + palette + "}"


def document() -> str:
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        + _CSP
        + '<style id="theme">' + theme() + '</style><style>' + _CSS + '</style></head>'
        + _BODY + '<script>' + web_channel_script() + '</script><script>' + _SCRIPT + '</script></body></html>'
    )


_CSS = """
* { box-sizing:border-box }
[hidden] { display:none !important }
html,body { height:100%; margin:0; overflow:hidden }
body { display:flex; flex-direction:column; color:var(--ink); background:var(--paper); line-height:1.42;
  --cost:5.35em; --features:18em; --pad:12px; --indent:2.9em; --tail:30px; border-radius:10px }
button,input { font:inherit; color:inherit; background:transparent; padding:0; border:0; min-width:0 }
button { cursor:pointer; border-radius:8px }
button:focus-visible,.pointed { outline:2px solid var(--blue); outline-offset:-2px }
button:hover { background:var(--over) }
svg { flex:none; width:1.25em; height:1.25em; pointer-events:none }
header, footer, label, .group, .model, .name, .caps, .badge, #title, #pinned, .action,
#keys,.tick,.info,#clear,#close,.arrow { display:flex; align-items:center; min-width:0 }
header,footer { flex:none }
header { padding:0 var(--pad); height:3.72em; border-bottom:1px solid var(--line) }
#title,#pinned,.name { flex:1 1 0; text-align:left }
#title { padding-left:8px; font-size:1.22em; font-weight:650; white-space:nowrap }
#count,.count { font-weight:500; color:var(--muted); margin-left:8px; font-size:.86em }
#count { font-size:.73em; padding:1px 7px; background:var(--band); border-radius:8px }
#unit { font-size:.88em; margin:0 8px; color:var(--muted); white-space:nowrap }
#list { min-height:0; flex:1; overflow-y:auto; overflow-x:hidden; padding:0 }
.group,#pinned { gap:.58em; font-weight:600; min-height:2.9em; padding:4px 0 4px 1.35em }
.group { background:var(--band); width:100%; border-radius:0 }
.group:hover,#pinned:hover { color:var(--blue); background:var(--picked) }
.group img,#pinned img { width:1.44em; height:1.44em; object-fit:contain }
.group b,#pinned b { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font-weight:600 }
.arrow { font-size:.83em; color:var(--muted) }
[aria-expanded=false] .arrow { transform:rotate(-90deg) }
#pinned { padding-left:6px; color:var(--blue) }
.count { margin-left:0 }
.rows { padding:3px 6px }
.model { width:100%; min-height:2.62em; padding:4px calc(var(--pad) - 6px); text-align:left }
.model[aria-selected=true] { background:var(--picked); color:var(--blue) }
.model[aria-selected=true] .name { font-weight:650 }
.model[aria-selected=true] .price,.model[aria-selected=true] .badge { color:var(--blue) }
.name { padding-right:5px; font-size:1.08em; overflow-wrap:anywhere }
.name .text { min-width:0; overflow-wrap:anywhere; word-break:break-word }
.tick,.info,#clear,#close { justify-content:center; flex:none; color:var(--muted) }
.tick { width:var(--indent); color:var(--blue) }
.price { flex:none; width:var(--cost); text-align:right; font-variant-numeric:tabular-nums;
  color:var(--muted); overflow-wrap:anywhere; font-size:.98em }
.caps { flex:none; width:var(--features); padding-left:2.1em; color:var(--muted) }
.badge { flex:none; width:5.55em; gap:.34em; font-size:.88em; white-space:nowrap }
.badge:nth-child(3) { flex:1 }
.info,#close { width:var(--tail) }
.info .help { display:flex; cursor:help }
.info .help:hover { color:var(--blue) }
#close,#clear { height:30px }
#clear { width:24px }
#empty { text-align:center; padding:24px 4px; color:var(--muted) }
footer { border-top:1px solid var(--line); background:var(--band); padding:12px 14px; gap:8px }
.action,label { height:2.8em; border:1px solid var(--stroke); border-radius:8px; padding:0 .88em;
  gap:.48em; background:var(--field) }
.action { flex:none; white-space:nowrap; font-weight:500 }
.action:hover { background:var(--picked); color:var(--blue) }
.action em { font-style:normal }
label { flex:1; min-width:0; padding-right:6px; color:var(--muted) }
label:focus-within { border-color:var(--blue); box-shadow:0 0 0 3px rgba(49,104,219,.13); color:var(--blue) }
input { flex:1; outline:none; width:100%; height:100%; color:var(--ink) }
input::placeholder { color:var(--muted) }
#keys { font-size:.86em; color:var(--muted); white-space:nowrap; margin-left:4px; gap:5px }
kbd { font:inherit; background:var(--field); padding:1px 5px; border:1px solid var(--stroke); border-radius:4px }
#tip { position:absolute; z-index:2; border-radius:8px; background:var(--paper); border:1px solid var(--stroke);
  pointer-events:none; max-width:90%; white-space:pre-wrap; overflow-wrap:anywhere; padding:8px 12px }
.tight { --cost:4.62em; --features:15.8em; --indent:2.1em; --pad:9px; --tail:24px }
.tight #keys,.small #unit { display:none }
.compact #unit { font-size:0 }
.compact #unit::after { content:'$/M'; font-size:12px }
.tight .caps { padding-left:1.1em }
.tight .badge { width:5.28em; font-size:.85em }
.tight .name { font-size:1em }
.tight .price { font-size:.91em }
.tight footer { padding:9px; gap:7px }
.tight .action { font-size:.94em; padding:0 .72em }
.compact { --features:12.85em; --cost:3.92em; --indent:1.6em; --tail:1.35em }
.compact .badge { width:5em; font-size:.77em }
.compact .caps { padding-left:.75em }
.compact .price { font-size:.82em }
.compact .name { font-size:.88em }
.compact .model { min-height:2.34em }
.compact .group { min-height:2.55em; padding-left:.84em }
.compact .action,.compact label { font-size:.93em }
.small { --features:6.5em }
.small .badge span { display:none }
.small .badge { width:2.2em }
.small .action { padding:0 .48em }
.small .action em { display:none }
.narrow .model { flex-wrap:wrap; padding:5px 0 }
.narrow .name { flex:0 0 100% }
.narrow .model .price { width:auto; margin-left:6px; font-size:.85em }
.narrow .model .price::before { content:attr(data-label); color:var(--muted); margin-right:3px }
.narrow .model .caps { margin-left:auto; width:5.4em; padding-left:0 }
.narrow header .price,.narrow header .caps,.narrow .action svg { display:none }
.narrow footer { gap:5px; padding:6px }
.narrow label { padding-left:6px }
@media(max-height:165px) { header { height:2.3em } footer { padding:3px } .action,label { height:2.25em } }
"""

_BODY = """<body>
<header>
  <div id="title">选择模型<span id="count"></span></div>
  <button id="pinned" hidden></button><span id="unit">美元 / 百万 Token</span>
  <span class="price">输入</span><span class="price">输出</span><span class="price">缓存读</span>
  <span class="caps">模型能力</span><button id="close" aria-label="关闭"></button>
</header>
<main id="list" aria-label="模型列表"></main>
<footer>
  <button class="action" id="edit" aria-label="编辑当前供应商"><span>编辑<em>供应商</em></span></button>
  <button class="action" id="add" aria-label="新建供应商"><span>新建<em>供应商</em></span></button>
  <label><input id="search" autocomplete="off" placeholder="搜索模型或供应商" aria-label="搜索模型或供应商" aria-controls="list">
    <button id="clear" aria-label="清空搜索" hidden></button></label>
  <span id="keys"><kbd>↑ ↓</kbd>移动<kbd>↵</kbd>选择<kbd>Esc</kbd>关闭</span>
</footer><div id="tip" role="tooltip" hidden></div>"""

_SCRIPT = r"""
const byId = id => document.getElementById(id);
const list = byId('list'), input = byId('search'), pinned = byId('pinned'), tip = byId('tip');
let api, version, groups = [], visible = [], active = null, selected = null, stuck = null;
// 只从静态路径构建图标，避免依赖系统字体中的特殊字符。
const paths = {
  close:'M6 6l12 12M18 6L6 18', plus:'M12 4v16M4 12h16', down:'M5 9l7 7 7-7', check:'M4 12l5 5L20 6',
  edit:'M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7M11 13l-1 4 4-1 8-9-3-3z',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  info:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 11v5M12 7.5v.4',
  think:'M8 5.5h8a6.5 6.5 0 0 1 0 13H8a6.5 6.5 0 0 1 0-13M18.3 12a2.4 2.4 0 1 1-4.8 0 2.4 2.4 0 0 1 4.8 0',
  level:'M5 19v-5M11 19V9M17 19V4',
  image:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M3 17l5-5 4 4 4-6 5 6M9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0'
};
function icon(node, key) {
  const color = {level:'#8564d6',image:'#188c86'}[key] || 'currentColor';
  node.insertAdjacentHTML('afterbegin', `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="${color}"
    stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[key]}"/></svg>`);
}
icon(byId('edit'),'edit'); icon(byId('add'),'plus'); icon(input.parentNode,'search');
icon(byId('clear'),'close'); icon(byId('close'),'close');
function add(parent, tag, cls, text) {
  const node = document.createElement(tag);
  node.className = cls;
  if (text != null) node.textContent = text;
  parent.appendChild(node);
  return node;
}
function layout() {
  const width = document.body.clientWidth / parseFloat(getComputedStyle(document.body).fontSize);
  // 字号放大时先缩列间距，再收起图例，最后才允许换行。
  document.body.classList.toggle('tight', width < 65);
  document.body.classList.toggle('compact', width < 51);
  document.body.classList.toggle('small', width < 36);
  document.body.classList.toggle('narrow', width < 27);
  syncHeader();
}
// 根据原分组标题的几何位置判断，半高越界才切换。保留原行高度，避免滚动跳动。
function syncHeader() {
  tip.hidden = true;
  const edge = list.getBoundingClientRect().top;
  let current = null;
  for (const group of groups) {
    if (group.section.hidden) continue;
    const rect = group.head.getBoundingClientRect();
    if (rect.top + rect.height / 2 > edge) break;
    current = group;
  }
  if (current === stuck) return;
  if (stuck) stuck.head.style.visibility = '';
  stuck = current;
  pinned.hidden = !current;
  byId('title').hidden = !!current;
  if (current) {
    current.head.style.visibility = 'hidden';
    pinned.replaceChildren(...Array.from(current.head.children, n => n.cloneNode(true)));
    pinned.setAttribute('aria-expanded', String(!current.body.hidden));
  }
}
function point(row) {
  if (active) active.classList.remove('pointed');
  active = row;
  if (row) {
    row.classList.add('pointed');
    input.setAttribute('aria-activedescendant', row.id);
    const bounds = list.getBoundingClientRect(), rect = row.getBoundingClientRect();
    if (rect.top < bounds.top) list.scrollTop -= bounds.top - rect.top;
    else if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom;
  } else input.removeAttribute('aria-activedescendant');
}
function filter(reset) {
  const query = input.value.trim().toLowerCase();
  byId('clear').hidden = !input.value;
  visible = [];
  let total = 0;
  for (const g of groups) {
    if (reset) g.body.hidden = false;
    g.head.setAttribute('aria-expanded', String(!g.body.hidden));
    const all = g.name.includes(query);
    let count = 0;
    for (const row of g.rows) {
      row.hidden = !all && !row.key.includes(query);
      if (!row.hidden) {
        count++;
        if (!g.body.hidden) visible.push(row);
      }
    }
    g.section.hidden = !count;
    g.count.textContent = count;
    total += count;
  }
  byId('count').textContent = total;
  byId('empty').hidden = total > 0;
  if (reset) list.scrollTop = 0;
  point(query && reset ? visible[0] : null);
  syncHeader();
}
function fold(group) {
  if (!group) return;
  if (group === stuck) list.scrollTop += group.head.getBoundingClientRect().top - list.getBoundingClientRect().top;
  group.body.hidden = !group.body.hidden;
  filter(false);
}
function build(provider) {
  const section = add(list, 'section', 'provider');
  const head = add(section, 'button', 'group'), arrow = add(head, 'span', 'arrow');
  icon(arrow,'down');
  if (provider.icon) { const img = add(head, 'img', ''); img.alt = ''; img.src = provider.icon; }
  add(head, 'b', '', provider.name);
  const count = add(head, 'span', 'count'), body = add(section, 'div', 'rows');
  const g = {section,head,count,body,name:provider.name.toLowerCase(),rows:[]};
  head.onclick = () => fold(g);
  for (const m of provider.models) {
    const row = add(body, 'button', 'model');
    row.id = 'row-' + m.id;
    row.tabIndex = -1;
    row.key = m.name.toLowerCase();
    row.setAttribute('aria-selected', String(m.selected));
    row.onclick = () => api.choose(version, m.id);
    if (m.selected) selected = row;
    const name = add(row, 'span', 'name');
    const tick = add(name, 'span', 'tick');
    if (m.selected) icon(tick,'check');
    add(name, 'span', 'text', m.name);
    m.prices.forEach((price,i) => {
      add(row, 'span', 'price', price).dataset.label = ['入','出','读'][i];
    });
    const caps = add(row, 'span', 'caps');
    ['思考','强度','多模态'].forEach((text,i) => {
      const badge = add(caps, 'span', 'badge');
      if (!m.flags[i]) return;
      icon(badge, ['think','level','image'][i]);
      add(badge, 'span', '', text);
      badge.setAttribute('aria-label', text);
    });
    const info = add(row, 'span', 'info');
    if (m.note) {
      const help = add(info, 'span', 'help');
      icon(help, 'info');
      help.dataset.tip = m.tip;
    }
    g.rows.push(row);
  }
  return g;
}
window.renderPicker = function(revision, providers, reset) {
  if (reset) input.value = '';
  if (providers) {
    selected = null;
    list.replaceChildren();
    groups = providers.map(build);
    add(list,'div','', '未找到匹配的模型').id = 'empty';
    version = revision;
  }
  layout();
  filter(reset || !!providers);
  if (reset) {
    input.focus();
    if (selected) {
      const pos = selected.getBoundingClientRect(), area = list.getBoundingClientRect();
      list.scrollTop = Math.round(list.scrollTop + pos.top - area.top - (area.height - pos.height) / 2);
      syncHeader();
    }
  }
};
input.oninput = () => filter(true);
byId('clear').onclick = () => {input.value = ''; filter(true); input.focus()};
byId('close').onclick = () => api.dismiss();
byId('edit').onclick = () => api.edit();
byId('add').onclick = () => api.create();
pinned.onclick = () => fold(stuck);
list.onscroll = syncHeader;
window.onresize = layout;
list.onmouseover = e => {
  const help = e.target.closest('.help');
  if (!help) { tip.hidden = true; return; }
  const box = help.getBoundingClientRect();
  tip.textContent = help.dataset.tip;
  tip.hidden = false;
  tip.style.left = Math.max(4, box.right - tip.offsetWidth) + 'px';
  tip.style.top = (box.bottom + tip.offsetHeight < list.getBoundingClientRect().bottom ? box.bottom : Math.max(0, box.top - tip.offsetHeight)) + 'px';
};
list.onmouseout = () => { tip.hidden = true };
document.onkeydown = e => {
  if (e.isComposing || !api) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    if (input.value) byId('clear').click(); else api.dismiss();
  } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    if (!visible.length) return;
    input.focus();
    const i = visible.indexOf(active || selected), step = e.key === 'ArrowDown' ? 1 : -1;
    point(visible[i < 0 ? (step > 0 ? 0 : visible.length - 1) : (i + step + visible.length) % visible.length]);
  } else if (e.key === 'Enter' && e.target === input && active) {
    e.preventDefault(); active.click();
  } else if (e.key === '/' && e.target !== input) {
    e.preventDefault(); input.focus();
  }
};
window.connectPicker = transport => new QWebChannel(transport, channel => {
  api = channel.objects.picker;
  api.ready();
});
"""
