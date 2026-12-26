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
  --cost:54px; --features:96px; --pad:14px; --indent:20px; --tail:32px }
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
.group,#pinned { gap:6px; font-weight:600; min-height:2.3em; padding:2px var(--pad) }
/* 分组行右侧的供应商编辑入口：只对当前分组生效，不抢折叠点击 */
.gedit { display:flex; align-items:center; justify-content:center; flex:none;
  width:32px; height:32px; margin-left:auto; border-radius:9px; color:var(--muted) }
.gedit:hover { background:var(--over); color:var(--blue) }
.gedit svg { width:18px; height:18px }
.group { width:100%; border-radius:0; position:sticky; top:0; z-index:2;
  /* --band 深色下是半透明的，单铺会透出下面滚动的模型行；先用纸色打底再叠 band */
  background-color:var(--paper); background-image:linear-gradient(var(--band),var(--band)) }
.group:hover,#pinned:hover { color:var(--blue); background:var(--picked) }
.group img,#pinned img { width:24px; height:24px; object-fit:contain; border-radius:5px; padding:3px; background:rgba(108,77,252,.1) }
.group .picon,#pinned .picon { width:24px; height:24px; flex:none; border-radius:5px; display:flex;
  align-items:center; justify-content:center; font-size:.72em; font-weight:650;
  background:rgba(108,77,252,.14); color:#7c6cf0 }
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
.model .price.missing { opacity:.58; }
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
#empty { text-align:center; padding:16px 4px; color:var(--muted) }
#empty button { display:block; margin:6px auto 0; padding:4px 10px; color:var(--blue) }
/* margin-top:auto：列表为空或内容比卡片矮时，footer 贴到卡片底部，
   而不是紧跟 header 悬在中间 */
footer { border-top:1px solid var(--line); background:var(--band); padding:8px var(--pad);
  gap:6px; margin-top:auto }
.action, footer > label { height:2.1em; border:1px solid var(--stroke); border-radius:7px; padding:0 7px;
  gap:5px; background:var(--field); font-size:.92em }
.action { flex:none; width:2.1em; padding:0; justify-content:center; font-weight:500 }
.action span { display:none }
.action:hover { background:var(--picked); color:var(--blue) }
footer > label { flex:1; min-width:0; padding-right:6px; color:var(--muted) }
footer > label:focus-within { border-color:var(--blue); box-shadow:0 0 0 3px rgba(49,104,219,.13); color:var(--blue) }
input { flex:1; outline:none; width:100%; height:100%; color:var(--ink) }
input::placeholder { color:var(--muted) }
#keys { display:none; font-size:.86em; color:var(--muted); white-space:nowrap; margin-left:4px; gap:5px }
kbd { font:inherit; background:var(--field); padding:1px 5px; border:1px solid var(--stroke); border-radius:4px }
#tip { position:absolute; z-index:2; border-radius:8px; background:var(--paper); border:1px solid var(--stroke);
  pointer-events:none; max-width:90%; white-space:pre-wrap; overflow-wrap:anywhere; padding:8px 12px }
.tight { --cost:50px; --features:76px; --pad:11px; --tail:28px }
.tight #keys,.small #unit { display:none }
.tight .action { padding:0 6px }
.compact { --cost:46px; --features:70px; --indent:18px; --tail:26px }
.compact #unit { display:none }
.small { --features:auto }
.small .action em { display:none }
.narrow { --cost:30px; --features:0px }
.narrow .caps,.narrow header > .caps { display:none }
@media(max-height:150px) { header { height:2.2em } footer { padding:3px } .action, footer > label { height:1.8em } }
/* ── 二级页：模型参数 ─────────────────────────────────────────────
   与列表页同一套变量与密度：字段行 2.3em、分组标题 .78em，
   不另起一套视觉，切页时字号和间距不跳。 */
/* 二级页盖在列表之上：列表只淡出+左移，不移除 DOM，切换才有过渡可看。
   注意容器 id 必须是 #ppage——叫 #params 会和 footer 那个 id="params"
   的按钮撞车，把它 flex:1 拉成整条。 */
body { position:relative }
body > header, body > footer, #list { transition:opacity .16s ease-out, transform .16s ease-out }
body.in-params > header,
body.in-params > footer,
body.in-params > #list { opacity:0; transform:translateX(-16px); pointer-events:none }
#ppage { position:absolute; inset:0; z-index:2; display:flex; flex-direction:column;
  background:var(--paper); border-radius:10px; overflow:hidden;
  transition:opacity .18s ease-out, transform .18s ease-out }
#ppage[hidden] { display:none }
#ppage.enter { opacity:0; transform:translateX(20px); pointer-events:none }
#phead { flex:none; display:flex; align-items:center; gap:6px; height:2.6em;
  padding:0 10px 0 var(--pad); border-bottom:1px solid var(--line) }
#ptitle { flex:1; min-width:0; display:flex; align-items:baseline; gap:8px; overflow:hidden }
#ptitle b { font-size:1.02em; font-weight:650; white-space:nowrap }
#psub { min-width:0; font-size:.84em; color:var(--muted);
  overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
#pclose { width:1.7em; height:1.7em; justify-content:center; flex:none; color:var(--muted) }
#pclose svg { width:1em; height:1em }
#pclose:hover { color:var(--blue); background:var(--over) }
#pback { gap:4px }
#pback svg { width:1em; height:1em }
#pbody { flex:1; min-height:0; overflow-y:auto; padding:10px var(--pad) 6px }
.pgroup { font-size:.78em; font-weight:650; color:var(--muted); letter-spacing:.04em;
  margin:10px 0 3px; padding-left:1px }
.pgroup:first-child { margin-top:0 }
.pfield { display:flex; align-items:center; gap:10px; min-height:2.3em }
.pfield > label { flex:none; width:6.8em; font-size:.94em; color:var(--ink);
  overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.pfield input[type=text], .pfield input[type=password], .pfield input[type=number], .pfield select {
  flex:1; min-width:0; height:2em; padding:0 8px; border:1px solid var(--stroke);
  border-radius:7px; background:var(--field); color:var(--ink); font:inherit; font-size:.94em;
  outline:none; transition:border-color .12s, box-shadow .12s }
.pfield input:focus, .pfield select:focus {
  border-color:var(--blue); box-shadow:0 0 0 3px rgba(49,104,219,.13) }
.pfield input[type=number] { -moz-appearance:textfield }
.pfield input[type=number]::-webkit-outer-spin-button,
.pfield input[type=number]::-webkit-inner-spin-button { -webkit-appearance:none; margin:0 }
.pfield select { appearance:none; padding-right:22px; width:100% }
.pselect { flex:1; min-width:0; position:relative; display:flex }
.pselect::after { content:''; position:absolute; right:9px; top:50%; width:5px; height:5px;
  border-right:1.6px solid var(--muted); border-bottom:1.6px solid var(--muted);
  transform:translateY(-70%) rotate(45deg); pointer-events:none }
.pchoose { flex:1; width:100%; height:2em; padding:0 24px 0 8px; border:1px solid var(--stroke);
  border-radius:7px; background:var(--field); color:var(--ink); font:inherit; font-size:.94em;
  text-align:left; cursor:pointer; position:relative; overflow:hidden; white-space:nowrap;
  text-overflow:ellipsis; transition:border-color .12s, box-shadow .12s }
.pchoose:focus, .pchoose[aria-expanded="true"] { border-color:var(--blue);
  box-shadow:0 0 0 3px rgba(49,104,219,.13) }
.pchoose::after { content:''; position:absolute; right:9px; top:50%; width:5px; height:5px;
  border-right:1.6px solid var(--muted); border-bottom:1.6px solid var(--muted);
  transform:translateY(-70%) rotate(45deg); pointer-events:none }
.pinput { flex:1; min-width:0; display:flex }
.pcombo { flex:1; min-width:0; position:relative; display:flex; align-items:center }
.pcombo input { padding-right:26px }
.pcaret { position:absolute; right:2px; top:50%; transform:translateY(-50%); width:20px; height:20px;
  display:flex; align-items:center; justify-content:center; border:0; background:transparent;
  border-radius:5px; color:var(--muted); cursor:pointer; padding:0 }
.pcaret:hover { background:var(--over); color:var(--blue) }
.pcaret svg { width:12px; height:12px; transition:transform .14s }
.pcaret[aria-expanded="true"] svg { transform:rotate(180deg) }
.pmenu { position:absolute; left:0; right:0; top:calc(100% + 4px); z-index:3;
  background:var(--paper); border:1px solid var(--stroke); border-radius:8px; padding:4px;
  box-shadow:0 10px 26px rgba(25,46,72,.16); max-height:210px; overflow-y:auto }
.pmenu[hidden] { display:none }
.pmenu button { display:flex; align-items:center; justify-content:space-between; width:100%;
  height:1.95em; padding:0 8px; border:0; border-radius:5px; background:transparent;
  color:var(--ink); font:inherit; font-size:.94em; cursor:pointer; text-align:left }
.pmenu button:hover, .pmenu button.on { background:var(--picked); color:var(--blue) }
.pmenu em { font-style:normal; font-size:.9em; color:var(--muted); font-variant-numeric:tabular-nums }
.pswitch { flex:none; width:2.25em; height:1.28em; border-radius:.64em; background:var(--stroke);
  position:relative; cursor:pointer; transition:background .15s; border:0; padding:0 }
.pswitch::after { content:''; position:absolute; top:.14em; left:.14em; width:1em; height:1em;
  border-radius:50%; background:#fff; box-shadow:0 1px 2px rgba(16,32,54,.28);
  transition:transform .15s ease-out }
.pswitch[aria-checked=true] { background:var(--blue) }
.pswitch[aria-checked=true]::after { transform:translateX(.97em) }
.pswitch:focus-visible { outline:2px solid var(--blue); outline-offset:2px }
.prange { flex:1; min-width:0; display:flex; align-items:center; gap:9px }
.prange input[type=range] { flex:1; min-width:0; -webkit-appearance:none; appearance:none;
  height:.3em; border-radius:.15em; background:var(--line); outline:none }
.prange input[type=range]::-webkit-slider-thumb { -webkit-appearance:none; width:1em; height:1em;
  border-radius:50%; background:var(--blue); border:2px solid var(--field);
  box-shadow:0 1px 3px rgba(21,79,197,.35); cursor:pointer }
.prange input[type=range]:focus-visible { box-shadow:0 0 0 3px rgba(49,104,219,.13) }
.prange b { flex:none; width:2.7em; text-align:right; font-size:.9em; font-weight:500; color:var(--muted) }
#pfoot { flex:none; display:flex; align-items:center; gap:8px; padding:8px var(--pad);
  border-top:1px solid var(--line); background:var(--band) }
#phint { flex:1; min-width:0; font-size:.82em; color:var(--muted); text-align:right;
  overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.textbtn { flex:none; display:inline-flex; align-items:center; justify-content:center;
  height:2.1em; padding:0 9px; border:1px solid var(--stroke);
  border-radius:7px; background:var(--field); color:var(--ink); font:inherit;
  font-size:.9em; font-weight:500 }
.textbtn:hover { background:var(--picked); color:var(--blue) }
"""

_BODY = """<body>
<header>
  <div id="title">选择模型<span id="count"></span><span id="unit">$/M</span></div>
  <button id="pinned" hidden></button>
  <span class="price">输入</span><span class="price">输出</span><span class="price">缓存读</span>
  <span class="caps">能力</span>
  <button id="close" aria-label="关闭"></button>
</header>
<main id="list" aria-label="模型列表"></main>
<footer>
  <button class="action" id="add" aria-label="新建供应商" title="新建供应商"><span>新建<em>供应商</em></span></button>
  <button class="action" id="params" aria-label="模型参数" title="模型参数"><span>模型<em>参数</em></span></button>
  <label><input id="search" autocomplete="off" placeholder="搜索模型或供应商" aria-label="搜索模型或供应商" aria-controls="list">
    <button id="clear" aria-label="清空搜索" hidden></button></label>
  <span id="keys"><kbd>↑ ↓</kbd>移动<kbd>↵</kbd>选择<kbd>Esc</kbd>关闭</span>
</footer><div id="tip" role="tooltip" hidden></div>
<section id="ppage" hidden aria-label="模型参数">
  <header id="phead">
    <div id="ptitle"><b>模型参数</b><span id="psub"></span></div>
    <button id="pclose" aria-label="关闭" title="关闭"></button>
  </header>
  <main id="pbody"></main>
  <footer id="pfoot"><button id="pback" class="textbtn" aria-label="返回模型列表" title="返回模型列表">返回</button><span id="phint">改动自动保存</span></footer>
</section>"""

_SCRIPT = r"""
const byId = id => document.getElementById(id);
const list = byId('list'), input = byId('search'), pinned = byId('pinned'), tip = byId('tip');
let api, version, groups = [], visible = [], active = null, selected = null, stuck = null;
// 只从静态路径构建图标，避免依赖系统字体中的特殊字符。
const paths = {
  close:'M6 6l12 12M18 6L6 18', plus:'M12 4v16M4 12h16', down:'M5 9l7 7 7-7', check:'M4 12l5 5L20 6',
  edit:'M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7M11 13l-1 4 4-1 8-9-3-3z',
  sliders:'M21 4h-7M10 4H3M21 12h-9M8 12H3M21 20h-5M12 20H3M14 2v4M8 10v4M16 18v4',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  info:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 11v5M12 7.5v.4',
  think:['M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z',
    'M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z',
    'M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4',
    'M12 5v13', 'M9.2 9.4c.7.3 1.2.9 1.3 1.7', 'M14.8 9.4c-.7.3-1.2.9-1.3 1.7'],
  level:'M5 19v-5M11 19V9M17 19V4',
  back:'M15 5l-7 7 7 7',
  image:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M3 17l5-5 4 4 4-6 5 6M9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0'
};
function icon(node, key) {
  // SVG 内 stroke 不跟随 CSS color（Servo 下会落成近黑，深色主题整个看不见），
  // 所以这里一个都不能留给 currentColor；浅深色共用一套中性灰，两边都能读
  const color = {
    think:'#8b93a1', level:'#8564d6', image:'#188c86',
    check:'#3b82f6', info:'#8b93a1', close:'#8b93a1',
    edit:'#8b93a1', plus:'#8b93a1', sliders:'#8b93a1',
    back:'#8b93a1', down:'#8b93a1', search:'#8b93a1'
  }[key] || '#8b93a1';
  // 大脑褶皱多，普通线宽在 20px 下会糊成两个圈，单独加粗
  const weight = key === 'think' ? 2.3 : 1.9;
  const shape = [].concat(paths[key]).map(d => `<path d="${d}"/>`).join('');
  node.insertAdjacentHTML('afterbegin', `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="${color}"
    stroke-width="${weight}" stroke-linecap="round" stroke-linejoin="round">${shape}</svg>`);
}
icon(byId('add'),'plus'); icon(byId('params'),'sliders'); icon(input.parentNode,'search');
icon(byId('clear'),'close'); icon(byId('close'),'close');
icon(byId('pback'),'back'); icon(byId('pclose'),'close');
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
  // 暂停帧时 Servo 将视口缩到 1×1，此时紧凑样式量出的高度不能留给下次展开。
  if (version == null || window.innerWidth <= 1 || window.innerHeight <= 1) return;
  syncColumns();
  const listH = document.querySelector('body > header').offsetHeight
    + list.offsetHeight + document.querySelector('body > footer').offsetHeight + 2;
  let h = listH;
  if (!byId('ppage').hidden) {
    // pbody 是 flex:1，scrollHeight 会被撑到容器高；累加子元素才是真实内容高。
    // 取 max 是刻意的：切到参数页只允许变高不允许变矮，否则同一张卡片
    // 会在翻页时明显缩一下，看着像内容丢了。
    const body = byId('pbody');
    const inner = Array.prototype.reduce.call(body.children, (a, e) => a + e.offsetHeight, 0) + 16;
    h = Math.max(listH, byId('phead').offsetHeight + inner + byId('pfoot').offsetHeight + 2);
  }
  h = Math.ceil(h);
  if (h === reportedH) return;
  reportedH = h;
  if (api) api.height(h);
}
function layout(measure = true) {
  const width = document.body.clientWidth;
  // 按像素判定：em 会随字号漂移，16px 时曾把 482 宽误判成窄档，价格列被压掉。
  document.body.classList.toggle('tight', width < 420);
  document.body.classList.toggle('compact', width < 360);
  document.body.classList.toggle('small', width < 300);
  document.body.classList.toggle('narrow', width < 240);
  syncHeader();
  if (measure) reportHeight();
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
function providerInitial(name) {
  const text = String(name || '').trim();
  if (!text) return '?';
  // 去掉括号里的补充说明，避免「阿里云 (DashScope)」取成「阿」以外的噪声
  return text.charAt(0).toUpperCase();
}
function build(provider) {
  const section = add(list, 'section', 'provider');
  const head = add(section, 'button', 'group'), arrow = add(head, 'span', 'arrow');
  icon(arrow,'down');
  if (provider.icon) {
    const img = add(head, 'img', ''); img.alt = ''; img.src = provider.icon;
  } else {
    // 自定义供应商没有注册图标：空着会让分组行左边缺一块，和已知供应商错位
    add(head, 'span', 'picon', providerInitial(provider.name));
  }
  add(head, 'b', '', provider.name);
  const count = add(head, 'span', 'count'), body = add(section, 'div', 'rows');
  // 编辑入口跟着供应商走：放在该组折叠标题行右端，点它只打开这家的配置，
  // 不触发整行的折叠（stopPropagation）。
  const edit = add(head, 'span', 'gedit');
  edit.setAttribute('role', 'button');
  edit.tabIndex = -1;
  edit.title = '编辑供应商';
  edit.setAttribute('aria-label', '编辑供应商 ' + provider.name);
  icon(edit, 'edit');
  edit.onclick = e => { e.stopPropagation(); api.edit(provider.name); };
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
      add(row, 'span', price === '—' ? 'price missing' : 'price', price).dataset.label = ['入','出','读'][i];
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
window.renderPicker = function(revision, providers, reset, emptyProvider) {
  if (reset) input.value = '';
  if (providers) {
    selected = null;
    list.replaceChildren();
    groups = providers.map(build);
    const empty = add(list, 'div', '');
    empty.id = 'empty';
    if (groups.length) {
      empty.textContent = '未找到匹配的模型';
      add(empty, 'button', '', '清空搜索').onclick = () => byId('clear').click();
    } else if (emptyProvider) {
      empty.textContent = '暂无可用的聊天模型';
      add(empty, 'button', '', '配置供应商').onclick = () => api.edit(emptyProvider);
    } else {
      empty.textContent = '添加供应商后即可选择聊天模型';
      add(empty, 'button', '', '添加供应商').onclick = () => api.create();
    }
    version = revision;
  }
  // 先恢复搜索和折叠状态，再让 filter 一次性上报本次展开的最终高度。
  if (reset) reportedH = 0;
  layout(false);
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
byId('add').onclick = () => api.create();
byId('params').onclick = () => api.params();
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
// ── 二级页：模型参数（字段描述由 Qt 下发，这里负责画、回传与切页动画） ──
const ppage = byId('ppage'), pbody = byId('pbody'), psub = byId('psub');
let pvalues = {}, ppushTimer = 0, pcloseTimer = 0;

function pnum(text) {
  const s = String(text).trim().replace(/[,\s_]/g, '');
  const m = s.match(/^(\d+(?:\.\d+)?)\s*([kKmM]?)$/);
  if (!m) return null;
  let v = parseFloat(m[1]);
  const unit = m[2].toLowerCase();
  if (unit === 'k') v *= 1024;
  if (unit === 'm') v *= 1024 * 1024;
  v = Math.round(v);
  return v > 0 ? v : null;
}
function pfmt(n) { return Number(n).toLocaleString('en-US'); }
function ppush() {
  if (ppushTimer) clearTimeout(ppushTimer);
  ppushTimer = setTimeout(() => {
    ppushTimer = 0;
    if (api) api.paramsChanged(JSON.stringify(pvalues));
  }, 220);
}
function pset(key, value) { pvalues[key] = value; ppush(); }
function pcloseMenus(except) {
  Array.prototype.forEach.call(document.querySelectorAll('.pmenu'), m => {
    if (m === except || m.hidden) return;
    m.hidden = true;
    const host = m.parentNode;
    const btn = host.querySelector('.pcaret, .pchoose');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  });
}
function pscrollToOn(menu) {
  const on = menu.querySelector('button.on');
  if (!on) return;
  // 当前档位可能滚出可视区，展开时先把它带到眼前
  menu.scrollTop = Math.max(0, on.offsetTop - menu.clientHeight / 2 + on.offsetHeight / 2);
}
function pmark(menu, inp) {
  const v = pnum(inp.value);
  Array.prototype.forEach.call(menu.querySelectorAll('button'), b => {
    b.className = (v && Number(b.getAttribute('data-v')) === v) ? 'on' : '';
  });
}
function placePmenu(anchor, menu) {
  const gap = 4, limit = 210, pad = 6;
  const bodyRect = pbody ? pbody.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
  const topBound = Math.max(0, bodyRect.top) + pad;
  const botBound = Math.min(window.innerHeight || 600, bodyRect.bottom) - pad;
  const r = anchor.getBoundingClientRect();
  const host = menu.offsetParent || menu.parentElement;
  const hr = host ? host.getBoundingClientRect() : r;
  const above = r.top - topBound - gap;
  const below = botBound - r.bottom - gap;
  const need = Math.min(limit, menu.scrollHeight || menu.offsetHeight || 120);
  const up = below < need && (above >= need || above > below);
  menu.style.maxHeight = Math.max(60, Math.min(limit, up ? above : below)) + 'px';
  if (up) {
    menu.style.top = 'auto';
    menu.style.bottom = Math.round((host ? hr.bottom : r.top) - r.top + gap) + 'px';
  } else {
    menu.style.bottom = 'auto';
    menu.style.top = Math.round((host ? (r.bottom - hr.top) : r.height) + gap) + 'px';
  }
}
function presetLabel(v) {
  // 整百万先说 M：1000000 按 1024 除会变成 976.5625K
  if (v >= 1000000 && v % 1000000 === 0) return (v / 1000000) + 'M';
  if (v >= 1048576 && v % 1048576 === 0) return (v / 1048576) + 'M';
  if (v % 1024 === 0) return (v / 1024) + 'K';
  if (v >= 1000) return (v / 1000) + 'K';
  return String(v);
}
function pfield(f) {
  const row = document.createElement('div');
  row.className = 'pfield';
  const lab = document.createElement('label');
  lab.textContent = f.label;
  lab.htmlFor = 'pf_' + f.key;
  row.appendChild(lab);

  if (f.type === 'switch') {
    const sw = document.createElement('button');
    sw.className = 'pswitch'; sw.id = lab.htmlFor;
    sw.setAttribute('role', 'switch');
    sw.setAttribute('aria-checked', f.value ? 'true' : 'false');
    sw.onclick = () => {
      const on = sw.getAttribute('aria-checked') !== 'true';
      sw.setAttribute('aria-checked', on ? 'true' : 'false');
      pset(f.key, on);
    };
    row.appendChild(sw);
    return row;
  }
  if (f.type === 'range') {
    const box = document.createElement('span');
    box.className = 'prange';
    const r = document.createElement('input');
    r.type = 'range'; r.id = lab.htmlFor;
    r.min = f.min; r.max = f.max; r.step = f.step; r.value = f.value;
    const out = document.createElement('b');
    const show = v => (f['float'] ? Number(v).toFixed(2) : String(Math.round(Number(v))));
    out.textContent = show(f.value);
    r.oninput = () => {
      out.textContent = show(r.value);
      pset(f.key, f['float'] ? Number(r.value) : Math.round(Number(r.value)));
    };
    box.appendChild(r); box.appendChild(out);
    row.appendChild(box);
    return row;
  }
  if (f.type === 'select') {
    // 不用原生 <select>：Servo 会为它弹系统级弹出层，和卡片视觉完全脱节
    const wrap = document.createElement('span');
    wrap.className = 'pcombo';
    const cur = document.createElement('button');
    cur.type = 'button';
    cur.className = 'pchoose';
    cur.id = lab.htmlFor;
    cur.textContent = f.value || '';
    cur.setAttribute('aria-expanded', 'false');
    const menu = document.createElement('div');
    menu.className = 'pmenu';
    menu.hidden = true;
    (f.options || []).forEach(o => {
      const item = document.createElement('button');
      item.type = 'button';
      item.textContent = o;
      item.setAttribute('data-v', o);
      if (o === f.value) item.className = 'on';
      item.onclick = () => {
        cur.textContent = o;
        // 选中后要把 .on 挪过去，否则下次展开高亮的还是旧值
        Array.prototype.forEach.call(menu.querySelectorAll('button'), b => { b.className = ''; });
        item.className = 'on';
        pset(f.key, o);
        menu.hidden = true;
        cur.setAttribute('aria-expanded', 'false');
      };
      menu.appendChild(item);
    });
    cur.onclick = e => {
      e.stopPropagation();
      const open = menu.hidden;
      pcloseMenus(menu);
      menu.hidden = !open;
      cur.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open) { placePmenu(cur, menu); pscrollToOn(menu); }
    };
    wrap.appendChild(cur);
    wrap.appendChild(menu);
    row.appendChild(wrap);
    return row;
  }

  const hasPresets = !!(f.presets && f.presets.length);
  const box = document.createElement('span');
  box.className = hasPresets ? 'pcombo' : 'pinput';
  const inp = document.createElement('input');
  inp.id = lab.htmlFor;
  inp.type = f.type === 'password' ? 'password' : 'text';
  inp.value = f.value == null ? '' : f.value;
  inp.placeholder = f.placeholder || '';
  inp.spellcheck = false;
  if (f.type === 'int') inp.inputMode = 'numeric';
  inp.oninput = () => pset(f.key, inp.value);
  box.appendChild(inp);

  if (hasPresets) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'pcaret';
    btn.setAttribute('aria-label', '常见取值');
    btn.setAttribute('aria-expanded', 'false');
    btn.innerHTML = '<svg viewBox="0 0 24 24"><path d="M6 9l6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    const menu = document.createElement('div');
    menu.className = 'pmenu';
    menu.hidden = true;
    f.presets.forEach(v => {
      const item = document.createElement('button');
      item.type = 'button';
      item.setAttribute('data-v', v);
      item.innerHTML = '<span>' + presetLabel(v) + '</span><em>' + pfmt(v) + '</em>';
      item.onclick = () => {
        inp.value = pfmt(v);
        pset(f.key, String(v));
        menu.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        pmark(menu, inp);
      };
      menu.appendChild(item);
    });
    btn.onclick = e => {
      e.stopPropagation();
      const open = menu.hidden;
      pcloseMenus(menu);
      menu.hidden = !open;
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open) { placePmenu(btn, menu); pmark(menu, inp); pscrollToOn(menu); }
    };
    // 支持 "128K" / "1M" 简写，失焦换算成数字
    inp.onblur = () => {
      if (f.type !== 'int') return;
      const v = pnum(inp.value);
      if (v) { inp.value = pfmt(v); pset(f.key, String(v)); }
    };
    box.appendChild(btn);
    box.appendChild(menu);
  }
  row.appendChild(box);
  return row;
}

function toggleParams(open) {
  if (open) {
    if (pcloseTimer) { clearTimeout(pcloseTimer); pcloseTimer = 0; }
    ppage.hidden = false;
    ppage.classList.add('enter');
    document.body.classList.add('in-params');
    // 上一次的滚动位置会留着，顶部字段被裁掉会像换了一张卡
    pbody.scrollTop = 0;
    // 双帧：先让 enter 态落到画面上，再摘类，过渡才会真的跑
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!ppage.hidden) ppage.classList.remove('enter');
      layout();
    }));
    layout();
    return;
  }
  ppage.classList.add('enter');
  document.body.classList.remove('in-params');
  if (pcloseTimer) clearTimeout(pcloseTimer);
  pcloseTimer = setTimeout(() => {
    pcloseTimer = 0;
    ppage.hidden = true;
    ppage.classList.remove('enter');
    layout();
  }, 190);
  layout();
}
window.renderParams = payload => {
  pvalues = {};
  pbody.innerHTML = '';
  psub.textContent = payload.subtitle || '';
  (payload.groups || []).forEach(g => {
    const head = document.createElement('div');
    head.className = 'pgroup';
    head.textContent = g.name;
    pbody.appendChild(head);
    (g.fields || []).forEach(f => {
      pvalues[f.key] = f.value;
      pbody.appendChild(pfield(f));
    });
  });
  toggleParams(true);
};
window.showList = () => toggleParams(false);
byId('pback').onclick = () => { toggleParams(false); if (api) api.paramsBack(); };
byId('pclose').onclick = () => api.dismiss();
document.addEventListener('click', e => {
  if (e.target.closest && e.target.closest('.pcombo')) return;
  Array.prototype.forEach.call(document.querySelectorAll('.pmenu'), m => {
    if (m.hidden) return;
    m.hidden = true;
    const caret = m.parentNode.querySelector('.pcaret');
    if (caret) caret.setAttribute('aria-expanded', 'false');
  });
});

window.connectPicker = transport => new QWebChannel(transport, channel => {
  api = channel.objects.picker;
  api.ready();
});
"""
