"""选模卡片的本地文档。只接收展示数据，选择操作以当前快照中的行号回传。"""

from app.utils.web_channel_client import web_channel_script
from app.widgets.cards.settings.web_settings_page import _CSP, _font_css, _is_dark, _theme_css


def _card_font_px() -> int:
    """卡片基准字号：跟随用户字号但封顶 18px、保底 13px。

    完全跟随（13 + delta）在 +7 时单行会膨胀到 52px；压到 12px 又太小。
    在两者之间取一档：接近正文可读性，行高仍按 2.05 倍固定，不再跟着膨胀。
    """
    from app.utils.design_tokens import scale_font_size

    try:
        return max(13, min(18, scale_font_size(12)))
    except Exception:  # noqa: BLE001 - 配置未就绪按 13 兜底
        return 13


def theme() -> str:
    palette = (
        "--paper:var(--surface);--band:var(--sunken);--line:var(--border);--ink:var(--text);"
        "--muted:var(--text-secondary);--blue:var(--accent);--picked:var(--selected);--over:var(--hover);"
        "--field:var(--sunken);--stroke:var(--border);color-scheme:dark"
        if _is_dark() else
        "--paper:#fff;--band:#f1f6fc;--line:#dfe9f5;--ink:#192e48;--muted:#4f647e;"
        "--blue:#154fc5;--picked:#e4efff;--over:#f0f5fc;--field:#fff;--stroke:#becfe4;color-scheme:light"
    )
    # 追加在 _font_css 之后：同选择器后写生效，只影响本卡片
    return _theme_css() + _font_css() + f"body{{font-size:{_card_font_px()}px}}" + ":root{" + palette + "}"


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
html,body { height:100%; margin:0; overflow:hidden; background:transparent }
/* body 背景会传播到根 canvas 且不被 border-radius 裁剪，四角就露白直角。
   这里让 canvas 保持透明，面板交给圆角伪元素画。 */
body::before { content:''; position:fixed; inset:0; z-index:-1; background:var(--paper); border-radius:10px }
body { display:flex; flex-direction:column; color:var(--ink); line-height:1.3;
  --cost:48px; --features:96px; --pad:14px; --indent:20px; --tail:32px }
button,input { font:inherit; color:inherit; background:transparent; padding:0; border:0; min-width:0 }
button { cursor:pointer; border-radius:8px }
button:focus-visible,.pointed { outline:2px solid var(--blue); outline-offset:-2px }
button:hover { background:var(--over) }
svg { flex:none; width:1.25em; height:1.25em; pointer-events:none }
header, footer, label, .group, .model, .name, .caps, .badge, #title, #pinned, .action,
#keys,.tick,.info,#clear,#close,.arrow { display:flex; align-items:center; min-width:0 }
header,footer { flex:none }
header { display:grid; align-items:center; height:2.6em; border-bottom:1px solid var(--line);
  grid-template-columns:minmax(0,1fr) repeat(3,var(--cost)) var(--features) var(--tail);
  padding:0 var(--pad) }
#title,#pinned { grid-column:1; display:flex; align-items:center; gap:6px; font-size:1.05em;
  font-weight:650; white-space:nowrap; overflow:hidden; padding-left:2px; text-align:left }
#count,.count { font-weight:500; color:var(--muted); margin-left:8px; font-size:.86em }
#count { font-size:.73em; padding:1px 7px; background:var(--band); border-radius:8px }
#unit { margin-left:auto; padding-right:6px; font-size:.78em; color:var(--muted); white-space:nowrap }
#list { min-height:0; flex:0 0 auto; max-height:368px; overflow-y:auto; overflow-x:hidden; padding:0 }
.group,#pinned { gap:6px; font-weight:600; min-height:2.3em; padding:2px 0 2px var(--pad) }
.group { background:var(--band); width:100%; border-radius:0; position:sticky; top:0; z-index:2 }
.group:hover,#pinned:hover { color:var(--blue); background:var(--picked) }
.group img,#pinned img { width:24px; height:24px; object-fit:contain; border-radius:5px; padding:3px; background:rgba(108,77,252,.1) }
.group b,#pinned b { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font-weight:600 }
.arrow { font-size:.83em; color:var(--muted) }
[aria-expanded=false] .arrow { transform:rotate(-90deg) }
#pinned { padding-left:6px; color:var(--blue) }
.count { margin-left:0 }
.rows { padding:2px 0 4px }
.model { width:100%; min-height:2.1em; padding:0 var(--pad); text-align:left;
  display:grid; align-items:center;
  grid-template-columns:minmax(0,1fr) repeat(3,var(--cost)) var(--features) var(--tail) }
.model[aria-selected=true] { background:var(--picked); color:var(--blue) }
.model[aria-selected=true] .name { font-weight:650 }
.model[aria-selected=true] .price,.model[aria-selected=true] .badge { color:var(--blue) }
.name { padding-right:6px; font-size:1em; overflow:hidden; white-space:nowrap }
.name .text { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.tick,.info,#clear,#close { justify-content:center; flex:none; color:var(--muted) }
.tick { width:var(--indent); color:var(--blue) }
.price { flex:none; width:var(--cost); text-align:right; font-variant-numeric:tabular-nums;
  color:var(--muted); overflow-wrap:anywhere; font-size:.875em; padding-left:2px }
.caps { flex:none; width:var(--features); padding:0 6px; color:var(--muted); gap:6px; justify-content:flex-end }
.badge { flex:none; gap:0; white-space:nowrap; justify-content:flex-start }
.badge span { display:none }
.badge svg { width:1.15em; height:1.15em }
header > .price,header > .caps { font-size:.79em; color:var(--muted); width:auto; text-align:right; white-space:nowrap; overflow-wrap:normal }
header > .caps { text-align:right; padding-right:6px }
.info,#close { width:var(--tail) }
.info .help { display:flex; cursor:help }
.info .help:hover { color:var(--blue) }
#close,#clear { height:22px }
#close svg { width:11px; height:11px }
#clear { width:22px }
#empty { text-align:center; padding:24px 4px; color:var(--muted) }
footer { border-top:1px solid var(--line); background:var(--band); padding:8px var(--pad); gap:6px }
.action,label { height:2.1em; border:1px solid var(--stroke); border-radius:7px; padding:0 7px;
  gap:5px; background:var(--field); font-size:.92em }
.action { flex:none; white-space:nowrap; font-weight:500 }
.action:hover { background:var(--picked); color:var(--blue) }
.action em { font-style:normal }
label { flex:1; min-width:0; padding-right:6px; color:var(--muted) }
label:focus-within { border-color:var(--blue); box-shadow:0 0 0 3px rgba(49,104,219,.13); color:var(--blue) }
input { flex:1; outline:none; width:100%; height:100%; color:var(--ink) }
input::placeholder { color:var(--muted) }
#keys { display:none; font-size:.86em; color:var(--muted); white-space:nowrap; margin-left:4px; gap:5px }
kbd { font:inherit; background:var(--field); padding:1px 5px; border:1px solid var(--stroke); border-radius:4px }
#tip { position:absolute; z-index:2; border-radius:8px; background:var(--paper); border:1px solid var(--stroke);
  pointer-events:none; max-width:90%; white-space:pre-wrap; overflow-wrap:anywhere; padding:8px 12px }
.tight { --cost:44px; --features:76px; --pad:11px; --tail:28px }
.tight #keys,.small #unit { display:none }
.tight .action { padding:0 6px }
.compact { --cost:40px; --features:70px; --indent:18px; --tail:26px }
.compact #unit { display:none }
.small { --features:auto }
.small .action em { display:none }
.narrow { --cost:30px; --features:0px }
.narrow .caps,.narrow header > .caps { display:none }
@media(max-height:150px) { header { height:2.2em } footer { padding:3px } .action,label { height:1.8em } }
"""

_BODY = """<body>
<header>
  <div id="title">选择模型<span id="count"></span><span id="unit">$/M</span></div>
  <button id="pinned" hidden></button>
  <span class="price">输入</span><span class="price">输出</span><span class="price">缓存读</span>
  <span class="caps">能力</span><button id="close" aria-label="关闭"></button>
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
  think:['M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z',
    'M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z',
    'M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4',
    'M12 5v13', 'M9.2 9.4c.7.3 1.2.9 1.3 1.7', 'M14.8 9.4c-.7.3-1.2.9-1.3 1.7'],
  level:'M5 19v-5M11 19V9M17 19V4',
  image:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M3 17l5-5 4 4 4-6 5 6M9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0'
};
function icon(node, key) {
  const color = {level:'#8564d6',image:'#188c86'}[key] || 'currentColor';
  // 大脑褶皱多，普通线宽在 20px 下会糊成两个圈，单独加粗
  const weight = key === 'think' ? 2.3 : 1.9;
  const shape = [].concat(paths[key]).map(d => `<path d="${d}"/>`).join('');
  node.insertAdjacentHTML('afterbegin', `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="${color}"
    stroke-width="${weight}" stroke-linecap="round" stroke-linejoin="round">${shape}</svg>`);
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
// 量 header + list + footer 的实际高度上报 Qt，卡片按此收缩（列表自带 max-height）。
let reportedH = 0;
// 滚动条出现/消失会让行内容区变窄，表头按同一宽度补偿，列头才与数字对齐。
function syncColumns() {
  const pad = parseFloat(getComputedStyle(document.body).getPropertyValue('--pad')) || 12;
  const scrollbar = list.offsetWidth - list.clientWidth;
  document.querySelector('header').style.paddingRight = (pad + scrollbar) + 'px';
}
function reportHeight() {
  syncColumns();
  const h = Math.ceil(document.querySelector('header').offsetHeight
    + list.offsetHeight + document.querySelector('footer').offsetHeight + 2);
  if (h === reportedH) return;
  reportedH = h;
  if (api) api.height(h);
}
function layout() {
  const width = document.body.clientWidth;
  // 按像素判定：em 会随字号漂移，16px 时曾把 482 宽误判成窄档，价格列被压掉。
  document.body.classList.toggle('tight', width < 420);
  document.body.classList.toggle('compact', width < 360);
  document.body.classList.toggle('small', width < 300);
  document.body.classList.toggle('narrow', width < 240);
  syncHeader();
  reportHeight();
}
// 分组头用 position:sticky 自己吸顶，标题栏固定显示「选择模型」。
// 原「克隆分组头去替换标题」隐藏了原分组头，Servo 下折叠箭头会整块消失。
function syncHeader() {
  tip.hidden = true;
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
  reportHeight();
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
      if (!m.flags[i]) return;
      const badge = add(caps, 'span', 'badge ' + ['think','level','image'][i]);
      icon(badge, ['think','level','image'][i]);
      add(badge, 'span', '', text);
      badge.setAttribute('aria-label', text);
      badge.title = text;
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
  reportHeight();
});
"""
