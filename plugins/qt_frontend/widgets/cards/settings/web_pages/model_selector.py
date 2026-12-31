"""选模卡片的本地文档。只接收展示数据，选择操作以当前快照中的行号回传。"""

from .....utils.web_channel_client import web_channel_script
from ..web_settings_page import _CSP, _font_css, _is_dark, _theme_css


def _card_font_px() -> int:
    """卡片基准字号：跟随用户字号但封顶 18px、保底 13px。

    完全跟随（13 + delta）在 +7 时单行会膨胀到 52px；压到 12px 又太小。
    在两者之间取一档：接近正文可读性，行高仍按 2.05 倍固定，不再跟着膨胀。
    """
    from .....utils.design_tokens import scale_font_size

    try:
        return max(13, min(18, scale_font_size(12)))
    except Exception:  # noqa: BLE001 - 配置未就绪按 13 兜底
        return 13


def theme() -> str:
    from .....utils.design_tokens import Animations, Colors

    # 选模可先于其他设置卡创建。让实底和文字从同一份当前主题取色。
    Colors.refresh()
    motion = "1" if Animations.motion_enabled() else "0"
    transitions = "body *,body *::before,body *::after { transition:none !important; animation:none !important }"
    if motion == "1":
        # CSS 与参数页的收尾计时器遵守同一设置，避免关闭动画后界面仍等 180ms。
        transitions = "@media (prefers-reduced-motion:reduce){body{--picker-motion:0!important}" + transitions + "}"
    # 与设置页面和工作台共用当前主题，亮色主题也跟随用户配置的强调色。
    palette = (
        "--paper:var(--surface);--band:var(--sunken);--line:var(--border);--ink:var(--text);"
        "--muted:var(--text-secondary);--blue:var(--accent);--picked:var(--selected);--over:var(--hover);"
        "--field:var(--sunken);--stroke:var(--border);"
        + ("color-scheme:dark" if _is_dark() else "color-scheme:light")
    )
    # 追加在 _font_css 之后：同选择器后写生效，只影响本卡片
    return (
        _theme_css() + _font_css() + f"body{{font-size:{_card_font_px()}px;--picker-motion:{motion}}}"
        + ":root{" + palette + "}" + transitions
    )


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
button { cursor:pointer; border-radius:var(--r-control) }
.action, .gedit, .textbtn, #close, #clear, #pclose, footer > label {
  transition:background-color var(--hover-ms) ease-out, border-color var(--hover-ms) ease-out, color var(--hover-ms) ease-out }
.action:active, .gedit:active, .textbtn:active { background:var(--picked); color:var(--blue) }
button:focus-visible { outline:2px solid var(--blue); outline-offset:-2px }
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
#count { font-size:.73em; padding:1px 7px; background:var(--band); border-radius:8px;
  font-variant-numeric:tabular-nums; transition:background-color var(--hover-ms) ease-out,color var(--hover-ms) ease-out }
#count.filtered { color:var(--blue); background:var(--picked) }
/* 仅在标题栏有足够空间时显示。按钮不改变选中值，价格列保持原位。 */
#locate { display:inline-flex; align-items:center; gap:4px; padding:0 6px; height:2em;
  font-size:.8em; font-weight:500; color:var(--muted); flex:none;
  transition:background-color var(--hover-ms) ease-out,color var(--hover-ms) ease-out }
#locate:is(:hover,:focus-visible) { color:var(--blue); background:var(--picked) }
#locate svg { transition:transform var(--hover-ms) ease-out }
#locate:active svg { transform:scale(.82) }
#locate svg path { stroke:var(--blue) }
#locate.icon-only span, .short-title #locate { display:none }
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
/* 悬停色也可能是半透明的，吸顶时继续保留实底。 */
.group:hover,#pinned:hover { color:var(--blue); background-color:var(--paper);
  background-image:linear-gradient(var(--picked),var(--picked)) }
.group img,#pinned img { width:24px; height:24px; object-fit:contain; border-radius:5px; padding:3px; background:var(--picked) }
.group .picon,#pinned .picon { width:24px; height:24px; flex:none; border-radius:5px; display:flex;
  align-items:center; justify-content:center; font-size:.72em; font-weight:650;
  background:var(--picked); color:var(--blue) }
.group b,#pinned b { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font-weight:600 }
.arrow { font-size:.83em; color:var(--muted); transition:transform var(--hover-ms) ease-out }
[aria-expanded=false] .arrow { transform:rotate(-90deg) }
#pinned { padding-left:6px; color:var(--blue) }
.count { margin-left:0; flex:none; font-variant-numeric:tabular-nums; font-size:.8em;
  padding:1px 6px; border-radius:var(--r-control); background:var(--over);
  transition:color var(--hover-ms) ease-out, background-color var(--hover-ms) ease-out }
.group[aria-expanded=false] .count { color:var(--blue); background:var(--picked) }
.rows { padding:2px 0 4px }
.windowed .rows { position:relative; padding:0 }
.windowed .model { position:absolute; left:0; height:2.1em }
.windowed .price { line-height:1.12; max-height:2.24em; overflow:hidden }
.model { width:100%; min-height:2.1em; padding:0 var(--pad); text-align:left;
  display:grid; align-items:center; transition:background-color var(--hover-ms) ease-out;
  grid-template-columns:minmax(0,1fr) repeat(3,var(--cost)) var(--features) var(--tail) }
/* 搜索框保留输入焦点。短线表示键盘目标，勾选始终表示已生效的模型。 */
.model.pointed {
  background:linear-gradient(var(--blue),var(--blue)) 4px center / 3px 1.15em no-repeat var(--over);
  background-color:color-mix(in srgb,var(--blue) 11%,transparent);
  animation:point-row var(--hover-ms) ease-out }
@keyframes point-row { from { background-size:3px .55em } to { background-size:3px 1.15em } }
.model:active { background-color:var(--picked) }
.model[aria-selected=true] { background-color:var(--picked); color:var(--blue) }
.model[aria-selected=true] .name { font-weight:650 }
.model .price.missing { opacity:.58; }
.model[aria-selected=true] .price,.model[aria-selected=true] .badge { color:var(--blue) }
.name { padding-right:6px; font-size:1em; overflow:hidden; white-space:nowrap }
.name .text { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.short-title .model[aria-selected=true] .name { font-weight:normal }
.tick,.info,#clear,#close { justify-content:center; flex:none; color:var(--muted) }
.tick { width:var(--indent); color:var(--blue) }
.tick svg path { stroke:var(--blue) }
.model.pointed[aria-selected=true] .tick { animation:locate-check var(--hover-ms) ease-out }
@keyframes locate-check { from { opacity:.4; transform:scale(.7) } to { opacity:1; transform:none } }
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
/* 键盘提示只使用空白的说明列。图标直接绘制，避免小字号下回车符缺字。 */
.model.pointed .info:empty {
  justify-self:center; width:1.55em; height:1.28em; color:var(--blue); background:var(--over);
  border:1px solid var(--stroke); border-radius:4px; position:relative;
  animation:show-return var(--hover-ms) ease-out }
.model.pointed .info:empty::before, .model.pointed .info:empty::after {
  content:""; position:absolute; border:solid currentColor; border-width:0 1.5px 1.5px 0 }
.model.pointed .info:empty::before { width:.68em; height:.34em; right:.32em; bottom:.46em }
.model.pointed .info:empty::after { width:.32em; height:.32em; left:.35em; bottom:.30em; transform:rotate(135deg) }
@keyframes show-return { from { opacity:.4; transform:translateY(2px) } to { opacity:1; transform:none } }
.info .help:hover { color:var(--blue) }
#close,#clear { height:22px }
#close svg { width:11px; height:11px }
#clear { width:22px }
#empty { text-align:center; padding:16px 4px; color:var(--muted) }
#empty button { display:block; margin:6px auto 0; padding:4px 10px; color:var(--blue) }
/* 尚未接入模型时，不展示空价格表与不可用的搜索。保留参数页和更换供应商入口。 */
.setup > header { grid-template-columns:minmax(0,1fr) var(--tail) }
.setup > header .price, .setup > header .caps, .setup #unit, .setup #count,
.setup > footer label, .setup > footer #keys, .setup.create-provider #add { display:none }
.setup > footer { justify-content:center; background:transparent; padding:0 var(--pad) 10px; border:0 }
.setup #empty { padding:16px var(--pad) 12px; line-height:1.55; overflow-wrap:anywhere }
.setup #empty button { margin-top:12px; background:var(--blue); color:var(--switch-knob);
  font-weight:600; padding:6px 16px; border-radius:var(--r-control) }
.setup #empty button:hover { opacity:.9 }
.setup #empty button:focus-visible { outline:2px solid var(--blue); outline-offset:2px }
/* margin-top:auto：列表为空或内容比卡片矮时，footer 贴到卡片底部，
   而不是紧跟 header 悬在中间 */
footer { border-top:1px solid var(--line); background:var(--band); padding:8px var(--pad);
  gap:6px; margin-top:auto }
/* 与底板圆角一致，Qt 据此区分已贴底的页脚和旧视口的截断帧。 */
body > footer { border-radius:0 0 10px 10px }
.action, footer > label { height:2.1em; border:1px solid var(--stroke); border-radius:var(--r-control); padding:0 7px;
  gap:5px; background:var(--field); font-size:.92em }
.action { flex:none; width:2.1em; padding:0; justify-content:center; font-weight:500 }
.action span { display:none }
body:not(.tight) .action, .setup .action { width:auto; padding:0 8px }
body:not(.tight) .action span, .setup .action span { display:inline }
.action em { font-style:normal }
.setup .action { border:0; color:var(--muted); background:transparent }
.action:hover { background:var(--picked); color:var(--blue) }
footer > label { flex:1; min-width:0; padding-right:6px; color:var(--muted) }
footer > label { transition:border-color var(--hover-ms) ease-out,box-shadow var(--hover-ms) ease-out }
/* 组合输入沿用焦点色，仅在输入框下缘提示仍在组词，不移动列表和按钮。 */
footer > label { position:relative }
footer > label::after { content:""; position:absolute; pointer-events:none; bottom:0; left:8px;
  right:8px; height:2px; border-radius:1px; background:var(--blue);
  transform:scaleX(0); transform-origin:left; transition:transform var(--hover-ms) ease-out }
footer > label.composing::after { transform:scaleX(1) }
footer > label:focus-within { border-color:var(--blue); box-shadow:0 0 0 3px var(--picked); color:var(--blue) }
input { flex:1; outline:none; width:100%; height:100%; color:var(--ink) }
input::placeholder { color:var(--muted) }
#keys { display:none; font-size:.86em; color:var(--muted); white-space:nowrap; margin-left:4px; gap:5px }
kbd { font:inherit; background:var(--field); padding:1px 5px; border:1px solid var(--stroke); border-radius:4px }
@media (min-width:50em) { #keys { display:flex } }
#tip { position:absolute; z-index:2; border-radius:8px; background:var(--paper); border:1px solid var(--stroke);
  pointer-events:none; max-width:90%; white-space:pre-wrap; overflow-wrap:anywhere; padding:8px 12px }
.tight { --cost:50px; --features:76px; --pad:11px; --tail:28px }
.tight #keys,.tight #unit { display:none }
.tight #count { flex:none; margin-left:0; padding:1px 5px }
.tight #title { font-size:1em }
.tight .action { padding:0 6px }
/* 保留三列价格与能力图标，给型号末尾的版本号留出空间。 */
.compact { --cost:clamp(36px,11.2vw,42px); --features:58px; --pad:6px; --indent:15px; --tail:20px }
.compact .caps { gap:2px; padding:0 2px }
.compact .badge svg { width:16px; height:16px }
.compact .price { font-size:11px }
.compact #title { font-size:min(1em, 15px); gap:4px }
.small { --features:52px }
.small .action em { display:none }
.narrow { --cost:30px; --features:0px }
.narrow .caps,.narrow header > .caps { display:none }
/* 浮层最低 160px。暂停时 Servo 短暂缩至 1px，表头和页脚必须保持原高度。 */
/* ── 二级页：模型参数 ─────────────────────────────────────────────
   与列表页同一套变量与密度：字段行 2.3em、分组标题 .78em，
   不另起一套视觉，切页时字号和间距不跳。 */
/* 参数页在完整列表上方过渡。Servo 的首次动画帧可能延后，底页先淡出会闪白。
   注意容器 id 必须是 #ppage——叫 #params 会和 footer 那个 id="params"
   的按钮撞车，把它 flex:1 拉成整条。 */
body { position:relative }
body.in-params > header,
body.in-params > footer,
body.in-params > #list { pointer-events:none }
#ppage { position:absolute; inset:0; z-index:2; display:flex; flex-direction:column;
  background:var(--paper); border-radius:10px; overflow:hidden;
  transition:opacity .18s ease-out, transform .18s ease-out }
#ppage[hidden] { display:none }
#ppage.enter { opacity:0; transform:translateX(12px); pointer-events:none }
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
  border-radius:var(--r-control); background:var(--field); color:var(--ink); font:inherit; font-size:.94em;
  outline:none; transition:border-color var(--hover-ms), box-shadow var(--hover-ms) }
.pfield input:focus, .pfield select:focus {
  border-color:var(--blue); box-shadow:0 0 0 3px var(--picked) }
.pfield input[type=number] { -moz-appearance:textfield }
.pfield input[type=number]::-webkit-outer-spin-button,
.pfield input[type=number]::-webkit-inner-spin-button { -webkit-appearance:none; margin:0 }
.pfield select { appearance:none; padding-right:22px; width:100% }
.pselect { flex:1; min-width:0; position:relative; display:flex }
.pselect::after { content:''; position:absolute; right:9px; top:50%; width:5px; height:5px;
  border-right:1.6px solid var(--muted); border-bottom:1.6px solid var(--muted);
  transform:translateY(-70%) rotate(45deg); pointer-events:none }
.pchoose { flex:1; width:100%; height:2em; padding:0 24px 0 8px; border:1px solid var(--stroke);
  border-radius:var(--r-control); background:var(--field); color:var(--ink); font:inherit; font-size:.94em;
  text-align:left; cursor:pointer; position:relative; overflow:hidden; white-space:nowrap;
  text-overflow:ellipsis; transition:border-color var(--hover-ms), box-shadow var(--hover-ms) }
.pchoose:focus, .pchoose[aria-expanded="true"] { border-color:var(--blue);
  box-shadow:0 0 0 3px var(--picked) }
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
.pcaret svg { width:12px; height:12px; transition:transform var(--hover-ms) }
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
.pswitch { flex:none; width:var(--switch-w); height:var(--switch-h); border-radius:var(--switch-h);
  position:relative; cursor:pointer; transition:background-color var(--hover-ms) ease-out; border:0; padding:0;
  background:rgba(119,127,141,.46) }
.pswitch::after { content:''; position:absolute; top:3px; left:3px; width:calc(var(--switch-h) - 6px);
  height:calc(var(--switch-h) - 6px); border-radius:50%; background:#fff;
  transition:transform var(--hover-ms) ease-out, background-color var(--hover-ms) ease-out }
.pswitch[aria-checked=true] { background:var(--accent) }
.pswitch[aria-checked=true]::after {
  transform:translateX(calc(var(--switch-w) - var(--switch-h))); background:var(--switch-knob) }
.pswitch:focus-visible { outline:2px solid var(--blue); outline-offset:2px }
.prange { flex:1; min-width:0; display:flex; align-items:center; gap:9px }
/* 保留原生范围输入的键盘与指针事件。Servo 的原生拇指不支持 WebKit 伪元素。 */
.pslider { flex:1; min-width:0; position:relative; height:26px; display:flex; align-items:center }
.pslider input { position:absolute; inset:0; width:100%; height:100%; margin:0; opacity:0; cursor:pointer }
.ptrack { position:relative; height:4px; margin:0 8px; flex:1; border-radius:2px; pointer-events:none;
  background:linear-gradient(to right, var(--accent) var(--value), var(--stroke) var(--value)) }
.ptrack::after { content:''; position:absolute; left:var(--value); top:50%; width:14px; height:14px;
  transform:translate(-50%,-50%); border-radius:50%; background:var(--accent); border:2px solid var(--paper);
  box-shadow:0 1px 3px rgba(0,0,0,.24); transition:box-shadow var(--hover-ms) ease-out }
.pslider:hover .ptrack::after, .pslider:focus-within .ptrack::after {
  box-shadow:0 0 0 2px var(--accent) }
.prange b { flex:none; width:2.7em; text-align:right; font-size:.9em; font-weight:500; color:var(--muted) }
#pfoot { flex:none; display:flex; align-items:center; gap:8px; padding:8px var(--pad);
  border-top:1px solid var(--line); background:var(--band) }
#phint { flex:1; min-width:0; font-size:.82em; color:var(--muted); text-align:right;
  overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.textbtn { flex:none; display:inline-flex; align-items:center; justify-content:center;
  height:2.1em; padding:0 9px; border:1px solid var(--stroke);
  border-radius:var(--r-control); background:var(--field); color:var(--ink); font:inherit;
  font-size:.9em; font-weight:500 }
.textbtn:hover { background:var(--picked); color:var(--blue) }
"""

_BODY = """<body>
<header>
  <div id="title">选择模型<span id="count"></span>
    <button id="locate" hidden><span>当前</span></button><span id="unit">$/M</span></div>
  <button id="pinned" hidden></button>
  <span class="price" title="输入 $/M">输入</span><span class="price" title="输出 $/M">输出</span>
  <span class="price" title="缓存读 $/M">缓存读</span>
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
  locate:'M12 2v4m0 12v4M2 12h4m12 0h4M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0M14 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0',
  back:'M15 5l-7 7 7 7',
  image:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M3 17l5-5 4 4 4-6 5 6M9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0'
};
const icons = new Map();
function icon(node, key) {
  const shapeNode = icons.get(key);
  if (shapeNode) {
    node.prepend(shapeNode.cloneNode(true));
    return;
  }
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
  icons.set(key, node.firstElementChild.cloneNode(true));
}
icon(byId('add'),'plus'); icon(byId('params'),'sliders'); icon(input.parentNode,'search');
icon(byId('clear'),'close'); icon(byId('close'),'close');
const locate = byId('locate');
icon(locate,'locate');
icon(byId('pback'),'back'); icon(byId('pclose'),'close');
function add(parent, tag, cls, text) {
  const node = document.createElement(tag);
  node.className = cls;
  if (text != null) node.textContent = text;
  parent.appendChild(node);
  return node;
}
// 量 header + list + footer 的实际高度上报 Qt，卡片按此收缩（列表自带 max-height）。
let reportedH = 0, showEpoch = 0;
// 滚动条出现/消失会让行内容区变窄，表头按同一宽度补偿，列头才与数字对齐。
function syncColumns() {
  const pad = parseFloat(getComputedStyle(document.body).getPropertyValue('--pad')) || 12;
  const scrollbar = list.offsetWidth - list.clientWidth;
  const style = document.querySelector('header').style;
  const right = (pad + scrollbar) + 'px';
  if (style.paddingRight !== right) style.paddingRight = right;
}
function reportHeight() {
  // 暂停帧时 Servo 将视口缩到 1×1，此时紧凑样式量出的高度不能留给下次展开。
  if (version == null || window.innerWidth <= 1 || window.innerHeight <= 1) return;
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
  // 标题右侧补偿只影响列宽。等高度读完再写，避免同一帧重复排版。
  syncColumns();
  h = Math.ceil(h);
  if (h === reportedH) return;
  reportedH = h;
  if (api) api.height(showEpoch, h);
}
function layout(measure = true) {
  rowLayout = null;
  const width = document.body.clientWidth;
  // 宽度不足时先收起文字，再收起按钮，给模型计数和价格单位留足空间。
  const font = parseFloat(getComputedStyle(document.body).fontSize);
  document.body.classList.toggle('short-title', width < 318 + 15 * font);
  locate.classList.toggle('icon-only', width < 318 + 17 * font);
  // 按像素判定：em 会随字号漂移，16px 时曾把 482 宽误判成窄档，价格列被压掉。
  document.body.classList.toggle('tight', width < 478);
  document.body.classList.toggle('compact', width < 406);
  document.body.classList.toggle('small', width < 300);
  document.body.classList.toggle('narrow', width < 240);
  syncHeader();
  if (measure) { mountRows(); reportHeight(); }
}
// 分组头用 position:sticky 自己吸顶，标题栏固定显示「选择模型」。
// 原「克隆分组头去替换标题」隐藏了原分组头，Servo 下折叠箭头会整块消失。
function syncHeader() {
  if (!tip.hidden) tip.hidden = true;
}
// 大清单只挂载可视行和两端的缓冲。分组头仍在正常文档流内，
// 折叠、高度回报与吸顶继续由浏览器处理。键盘始终遍历完整匹配集。
let windowed = false;
// 搜索退格、反向滚动常回到刚离开的几屏。只复用同一目录、同一模型的节点，
// 避免图标和价格重复解析。池内节点不参与布局，也不持有键盘焦点。
const recentRows = new Map();
function unmountRow(item) {
  const row = item.node;
  row.remove();
  item.group.mounted.delete(item);
  item.node = null;
  recentRows.set(item, row);
  if (recentRows.size > 96) recentRows.delete(recentRows.keys().next().value);
}
// 虚拟行绝对定位，挂载变化不影响占位高度。按列表内容坐标记录各组，
// 仅在目录/筛选/折叠变化或视口/主题重排后重新测量。
let rowLayout = null;
function measureRows(scrollTop) {
  const area = list.getBoundingClientRect();
  const sections = [];
  for (const g of groups) {
    if (g.section.hidden || g.body.hidden || !g.matches.length) continue;
    const box = g.body.getBoundingClientRect();
    const step = box.height / g.matches.length;
    if (!step) continue;
    const pad = Math.max(5, Math.ceil(area.height / (2 * step)));
    sections.push({g, top:box.top - area.top + scrollTop, step, pad});
  }
  return {height:area.height, sections, slack:sections.length ? 3.5 * sections[0].step : 0};
}
function rowRanges(fromTop) {
  const ranges = [];
  if (fromTop) {
    if (rowLayout) rowLayout.mountedAt = null;
    // 搜索总从顶部开始。按列表最大高度和最小字号预留一屏半，
    // 忽略分组头只会多挂几行，避免先写占位高度再逐组强制测量。
    let remaining = Math.ceil(1.5 * 368 / (2.1 * 13));
    for (const g of groups) {
      if (g.section.hidden || g.body.hidden || !g.matches.length) continue;
      const end = Math.min(remaining, g.matches.length);
      remaining -= end;
      if (end || g.mounted.size) ranges.push({g, start:0, end});
    }
    return ranges;
  }
  const scrollTop = list.scrollTop;
  if (!rowLayout) rowLayout = measureRows(scrollTop);
  // 虚拟行等高，最少缓冲五行。累计移动不到四行就复用，留出至少一行防止露白。
  // 组边界附近也可整批复用，不逐组拆装刚进出缓冲区的行。
  if (rowLayout.mountedAt != null && Math.abs(scrollTop - rowLayout.mountedAt) <= rowLayout.slack) return ranges;
  rowLayout.mountedAt = scrollTop;
  for (const {g, top, step, pad} of rowLayout.sections) {
    const first = Math.floor((scrollTop - top) / step);
    const last = Math.ceil((scrollTop + rowLayout.height - top) / step);
    const count = g.matches.length;
    if (!g.mounted.size && (last + pad <= 0 || first - pad >= count)) continue;
    const start = Math.min(count, Math.max(0, first - pad));
    const end = Math.max(0, Math.min(count, last + pad));
    ranges.push({g, start, end});
  }
  return ranges;
}
function mountRows(fromTop = false) {
  if (!windowed || window.innerWidth <= 1) return;
  for (const {g, start, end} of rowRanges(fromTop)) {
    for (const item of g.mounted) {
      // 保留键盘焦点行，手动滚动后 aria-activedescendant 仍有目标。
      if (item === active || (item.index >= start && item.index < end)) continue;
      unmountRow(item);
    }
    for (let i = start; i < end; i++) {
      const item = g.matches[i];
      if (item.node) continue;
      const row = buildRow(item);
      row.style.top = (i * 2.1) + 'em';
      row.classList.toggle('pointed', item === active);
      g.mounted.add(item);
    }
  }
}
// 虚拟行的高度和起点已由滚动窗口测过。方向键每帧只读一次滚动位置，
// 分组切换或字体变化沿用 rowLayout 的失效时机。短列表仍逐行测量实际行高。
function keySection(group) {
  if (!windowed) return null;
  if (!rowLayout) rowLayout = measureRows(list.scrollTop);
  const section = rowLayout.sections.find(s => s.g === group);
  if (section) section.inset ??= group.head.offsetHeight;
  return section;
}
function reveal(item, center) {
  const g = item.group;
  if (g.body.hidden || g.section.hidden || item.index < 0) return;
  const section = !center && keySection(g);
  if (section) {
    const top = section.top + item.index * section.step;
    const layout = rowLayout;
    // 同帧连键时，读取 scrollTop 也会强制上一行的样式落地。移动滚动条时立即失效。
    if (layout.keyScroll == null) {
      layout.keyScroll = list.scrollTop;
      requestAnimationFrame(() => { layout.keyScroll = null; });
    }
    const offset = top - layout.keyScroll;
    if (offset >= section.inset && offset + section.step <= layout.height) return false;
    layout.keyScroll = null;
    list.scrollTop = offset < section.inset ? Math.floor(top - section.inset)
      : Math.ceil(top + section.step - layout.height);
    return true;
  }
  const area = list.getBoundingClientRect(), box = g.body.getBoundingClientRect();
  const row = windowed ? null : item.node.getBoundingClientRect();
  const height = row ? row.height : box.height / g.matches.length;
  const top = row ? row.top : box.top + item.index * height;
  const inset = area.top + g.head.offsetHeight;
  if (center) list.scrollTop += Math.round(top - inset - (area.bottom - inset - height) / 2);
  else if (top < inset) list.scrollTop -= Math.ceil(inset - top);
  else if (top + height > area.bottom) list.scrollTop += Math.ceil(top + height - area.bottom);
  else return false;
  return true;
}
function point(item, ensureVisible = true, fromTop = false) {
  // 方向键移动到同一屏内已挂载的行时，只改新旧两处焦点。筛选和跨屏仍同步挂载。
  const moved = item && ensureVisible && reveal(item, false);
  const previous = active;
  active = item;
  if (!ensureVisible || !item?.node || moved) mountRows(fromTop);
  if (previous && previous.node && previous !== item) previous.node.classList.remove('pointed');
  if (item) {
    if (item.node && item !== previous) item.node.classList.add('pointed');
    const id = 'row-' + item.model.id;
    if (input.getAttribute('aria-activedescendant') !== id) input.setAttribute('aria-activedescendant', id);
  } else if (previous) input.removeAttribute('aria-activedescendant');
}
// 分组折叠、切回原有目录时保留同一批匹配。新目录对象没有旧查询，不会沿用旧价格或行号。
function matchGroup(g, query, terms) {
  if (g.query === query) return g.matches;
  const modelTerms = terms.filter(term => !g.name.includes(term));
  // 在原查询后继续输入只会缩小范围，未命中行的 index 已为 -1。
  const candidates = g.query && query.startsWith(g.query) ? g.matches : g.rows;
  const matches = [];
  let changed = !g.matches;
  for (const item of candidates) {
    const show = modelTerms.length === 0 || (modelTerms.length === 1
      ? item.key.includes(modelTerms[0]) : modelTerms.every(term => item.key.includes(term)));
    const index = show ? matches.length : -1;
    if (show) matches.push(item);
    if (item.index === index) continue;
    changed = true;
    item.index = index;
    if (windowed && item.node && index >= 0) item.node.style.top = (index * 2.1) + 'em';
    if (!windowed && item.node.hidden === show) item.node.hidden = !show;
  }
  g.query = query;
  return changed ? matches : g.matches;
}
let foldedPosition = null;
let filteredInput = '';
function filter(reset, center = false) {
  if (rowLayout) rowLayout.keyScroll = null;
  if (reset) foldedPosition = null;
  let changed = !reset || center || !reportedH || !groups.length;
  // 组词期间目录也可能刷新，只使用已提交的搜索词。
  if (!composing) filteredInput = input.value;
  const query = filteredInput.trim().toLowerCase();
  const terms = query.split(/\s+/);
  const clear = byId('clear'), count = byId('count'), empty = byId('empty');
  if (clear.hidden !== !filteredInput) clear.hidden = !filteredInput;
  let total = 0;
  for (const g of groups) {
    const matches = matchGroup(g, query, terms);
    total += matches.length;
    if (reset && matches === g.matches && !g.body.hidden) continue;
    changed = true;
    if (reset && g.body.hidden) g.body.hidden = false;
    const expanded = String(!g.body.hidden);
    if (g.head.getAttribute('aria-expanded') !== expanded) g.head.setAttribute('aria-expanded', expanded);
    if (windowed) {
      for (const item of g.mounted) {
        if (item.index < 0 || g.body.hidden) {
          unmountRow(item);
        }
      }
      if (!g.matches || g.matches.length !== matches.length) g.body.style.height = (matches.length * 2.1) + 'em';
    }
    g.matches = matches;
    if (g.section.hidden !== !matches.length) g.section.hidden = !matches.length;
    if (g.count.textContent !== String(matches.length)) g.count.textContent = matches.length;
  }
  if (changed) {
    rowLayout = null;
    visible = [];
    for (const g of groups) {
      if (!g.body.hidden) for (const item of g.matches) visible.push(item);
    }
  }
  // 相同结果不重建计数节点。输入框保留焦点，只有筛选状态切换才改变底色。
  if (count.textContent !== String(total)) count.textContent = total;
  count.classList.toggle('filtered', !!query);
  if (empty.hidden !== (total > 0)) empty.hidden = total > 0;
  const fromTop = reset && !(center && selected);
  if (center && selected) {
    if (reset) list.scrollTop = 0;
    reveal(selected, true);
  }
  // 连续输入同一批模型的公共前缀时复用当前视口；滚离首屏后继续输入仍回到首个结果。
  const target = query && reset ? visible[0] || null : null;
  if (changed || active !== target || (visible.length && list.scrollTop !== 0)) {
    point(target, false, fromTop);
    if (fromTop) list.scrollTop = 0;
  }
  syncHeader();
  if (changed) reportHeight();
}
function fold(group) {
  if (!group) return;
  const previous = foldedPosition;
  foldedPosition = null;
  if (group.body.hidden) {
    const resume = previous?.group === group && list.scrollTop === previous.at;
    group.body.hidden = false;
    if (resume) list.scrollTop = previous.scrollTop;
  } else {
    // 收起吸顶分组时先把滚动位置退到其自然起点，避免原偏移直接落在下一组中段。
    const box = group.section.getBoundingClientRect(), top = list.getBoundingClientRect().top;
    const pinned = box.top < top && box.bottom > top;
    const scrollTop = list.scrollTop;
    if (pinned) list.scrollTop = Math.round(scrollTop + box.top - top);
    group.body.hidden = true;
    if (pinned) foldedPosition = {group, scrollTop, at:list.scrollTop};
  }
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
  const g = {section,head,count,body,name:provider.name.toLowerCase(),rows:[],mounted:new Set()};
  head.onclick = () => fold(g);
  for (const model of provider.models) {
    const item = {model, group:g, key:model.name.toLowerCase(), node:null, revision:version};
    g.rows.push(item);
    if (model.selected) selected = item;
    if (!windowed) buildRow(item);
  }
  return g;
}
function buildRow(item) {
  const cached = recentRows.get(item);
  if (cached) {
    recentRows.delete(item);
    item.node = cached;
    item.group.body.appendChild(cached);
    return cached;
  }
  const m = item.model;
  const row = item.node = document.createElement('button');
  row.className = 'model';
  row.id = 'row-' + m.id;
  row.tabIndex = -1;
  row.setAttribute('aria-selected', String(m.selected));
  row.onclick = () => api.choose(item.revision, m.id);
  const name = add(row, 'span', 'name');
  const tick = add(name, 'span', 'tick');
  if (m.selected) icon(tick,'check');
  add(name, 'span', 'text', m.name);
  m.prices.forEach((price,i) => {
    const cell = add(row, 'span', price === '—' ? 'price missing' : 'price', price);
    cell.dataset.label = ['入','出','读'][i];
    cell.title = price;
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
  item.group.body.appendChild(row);
  return row;
}
// 沿用当前目录和控件。旧目录中已摘下的行保留旧版本号，不能误选新列表里的同一序号。
function updateSelection(revision, ids) {
  const checked = new Set(ids);
  version = revision;
  selected = null;
  for (const group of groups) {
    for (const item of group.rows) {
      item.revision = revision;
      const on = checked.has(item.model.id);
      if (on) selected = item;
      if (on === item.model.selected) continue;
      item.model.selected = on;
      const row = item.node || recentRows.get(item);
      if (!row) continue;
      row.setAttribute('aria-selected', String(on));
      const tick = row.querySelector('.tick');
      tick.replaceChildren();
      if (on) icon(tick, 'check');
    }
  }
}
function syncLocate() {
  locate.hidden = !selected || (groups.length === 1 && groups[0].rows.length <= 12);
  const target = selected ? '定位当前模型 · ' + selected.group.head.querySelector('b').textContent
    + ' / ' + selected.model.name : '';
  locate.title = target;
  locate.setAttribute('aria-label', target);
}
locate.onclick = () => {
  if (!selected) return;
  setComposing(false);
  if (input.value || filteredInput) {
    input.value = '';
    filter(true, true);
  } else {
    if (selected.group.body.hidden) fold(selected.group);
    reveal(selected, true);
  }
  point(selected, false);
  input.focus();
};
window.renderPicker = function(revision, providers, reset, emptyProvider, epoch, selection, loading) {
  showEpoch = epoch;
  if (selection) {
    updateSelection(revision, selection);
    syncLocate();
    if (!reset) return;
  }
  if (reset) { setComposing(false); input.value = ''; }
  const wasEmpty = !groups.length;
  if (providers) {
    selected = null;
    version = revision;
    windowed = providers.reduce((n, p) => n + p.models.length, 0) > 48;
    list.classList.toggle('windowed', windowed);
    recentRows.clear();
    active = null;
    input.removeAttribute('aria-activedescendant');
    list.replaceChildren();
    groups = providers.map(build);
    syncLocate();
    document.body.classList.toggle('setup', !groups.length);
    document.body.classList.toggle('create-provider', !groups.length && !emptyProvider && !loading);
    if (!groups.length) { setComposing(false); input.value = ''; }
    const empty = add(list, 'div', '');
    empty.id = 'empty';
    if (groups.length) {
      empty.textContent = '未找到匹配的模型';
      add(empty, 'button', '', '清空搜索').onclick = () => byId('clear').click();
    } else if (loading) {
      empty.textContent = '正在加载模型…';
    } else if (emptyProvider) {
      empty.textContent = '「' + emptyProvider + '」还没有可用的聊天模型';
      add(empty, 'button', '', '去启用模型').onclick = () => api.edit(emptyProvider);
    } else {
      empty.textContent = '先添加供应商，再选择聊天模型。';
      add(empty, 'button', '', '添加供应商').onclick = () => api.create();
    }
  }
  // 先恢复搜索和折叠状态，再让 filter 一次性上报本次展开的最终高度。
  if (reset) reportedH = 0;
  layout(false);
  filter(reset || !!providers, reset);
  if ((reset || (providers && (wasEmpty || !groups.length))) && byId('ppage').hidden) focusPicker();
};
function focusPicker() {
  const target = groups.length ? input : list.querySelector('#empty button');
  if (target) target.focus();
}
// 拼音中间态可能没有匹配项。保持当前列表、键盘目标和滚动位置，提交时一次筛选。
let composing = false;
function setComposing(value) {
  if (composing === value) return;
  composing = value;
  input.parentNode.classList.toggle('composing', value);
}
input.addEventListener('compositionstart', () => setComposing(true));
input.addEventListener('compositionend', () => {
  if (!composing) return;
  setComposing(false);
  if (input.value !== filteredInput) filter(true);
});
// 部分输入法在 compositionend 后再派发同值 input，取消组词时也不能重置高亮。
input.oninput = e => {
  if (composing || e?.isComposing) return;
  // 显式重筛（例如折叠后重新查找）仍恢复全部分组。
  if (!e || input.value !== filteredInput) filter(true);
};
byId('clear').onclick = () => {setComposing(false); input.value = ''; filter(true); input.focus()};
byId('close').onclick = () => api.dismiss();
byId('add').onclick = () => api.create();
byId('params').onclick = () => api.params();
pinned.onclick = () => fold(stuck);
list.onscroll = () => {
  if (rowLayout) rowLayout.keyScroll = null;
  syncHeader();
  mountRows();
};
window.onresize = layout;
list.onmouseover = e => {
  const help = e.target.closest('.help, .name .text');
  if (!help || (!help.dataset.tip && help.scrollWidth <= help.clientWidth)) {
    tip.hidden = true;
    return;
  }
  const box = help.getBoundingClientRect();
  tip.textContent = help.dataset.tip || help.textContent;
  tip.hidden = false;
  tip.style.left = Math.max(4, box.right - tip.offsetWidth) + 'px';
  tip.style.top = (box.bottom + tip.offsetHeight < list.getBoundingClientRect().bottom ? box.bottom : Math.max(0, box.top - tip.offsetHeight)) + 'px';
};
list.onmouseout = () => { tip.hidden = true };
document.onkeydown = e => {
  if (e.isComposing || (composing && e.target === input) || !api) return;
  // 参数页的方向键、回车和斜杠归当前控件。Esc 先收起菜单，再返回原搜索。
  if (document.body.classList.contains('in-params')) {
    if (e.key === 'Escape') {
      e.preventDefault();
      const menu = pbody.querySelector('.pmenu:not([hidden])');
      if (menu) {
        pcloseMenus();
        menu.parentNode.querySelector('.pcaret, .pchoose').focus();
      } else byId('pback').click();
    }
    return;
  }
  if (e.key === 'Escape') {
    e.preventDefault();
    if (input.value) byId('clear').click(); else api.dismiss();
  } else if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp'].includes(e.key)) {
    e.preventDefault();
    if (!visible.length) return;
    if (document.activeElement !== input) input.focus();
    const current = active || selected, i = visible.indexOf(current);
    const step = e.key.endsWith('Down') ? 1 : -1;
    if (i < 0) point(visible[step > 0 ? 0 : visible.length - 1]);
    else if (e.key.startsWith('Page')) {
      // 翻页留出吸顶标题和一行上下文，首尾停止。方向键仍可循环，Home/End 留给输入框。
      const group = current.group;
      const section = keySection(group);
      const height = section ? section.step : group.body.getBoundingClientRect().height / group.matches.length;
      const room = section ? rowLayout.height - section.inset : list.clientHeight - group.head.offsetHeight;
      const size = Math.max(1, Math.floor(room / (height || 1)) - 1);
      point(visible[Math.max(0, Math.min(visible.length - 1, i + step * size))]);
    } else point(visible[(i + step + visible.length) % visible.length]);
  } else if (e.key === 'Enter' && e.target === input && active) {
    e.preventDefault(); api.choose(active.revision, active.model.id);
  } else if (e.key === '/' && groups.length && e.target !== input) {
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
function flushParams() {
  if (!ppushTimer) return;
  clearTimeout(ppushTimer);
  ppushTimer = 0;
  if (api) api.paramsChanged(JSON.stringify(pvalues));
}
function ppush() {
  if (ppushTimer) clearTimeout(ppushTimer);
  ppushTimer = setTimeout(flushParams, 220);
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
    const slider = add(box, 'span', 'pslider');
    const track = add(slider, 'span', 'ptrack');
    slider.appendChild(r);
    const sync = () => {
      const ratio = (Number(r.value) - f.min) / (f.max - f.min || 1);
      track.style.setProperty('--value', (100 * ratio) + '%');
      out.textContent = show(r.value);
    };
    sync();
    r.oninput = () => {
      sync();
      pset(f.key, f['float'] ? Number(r.value) : Math.round(Number(r.value)));
    };
    box.appendChild(out);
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
    const label = v => f.labels && f.labels[v] || v;
    cur.textContent = label(f.value) || '';
    cur.setAttribute('aria-expanded', 'false');
    const menu = document.createElement('div');
    menu.className = 'pmenu';
    menu.hidden = true;
    (f.options || []).forEach(o => {
      const item = document.createElement('button');
      item.type = 'button';
      item.textContent = label(o);
      item.setAttribute('data-v', o);
      if (o === f.value) item.className = 'on';
      item.onclick = () => {
        cur.textContent = label(o);
        // 选中后要把 .on 挪过去，否则下次展开高亮的还是旧值
        Array.prototype.forEach.call(menu.querySelectorAll('button'), b => { b.className = ''; });
        item.className = 'on';
        if (f.sessionId) {
          if (api) api.runtimeChosen(f.sessionId, o);
        } else {
          pset(f.key, o);
        }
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

// 复用高度测量时的同步布局建立过渡起点，不在首帧合成之前额外等一帧。
function toggleParams(open, immediate = false) {
  const animate = !immediate && getComputedStyle(document.body).getPropertyValue('--picker-motion').trim() === '1';
  if (pcloseTimer) { clearTimeout(pcloseTimer); pcloseTimer = 0; }
  for (const child of document.querySelectorAll('body > header, #list, body > footer')) child.inert = open;
  ppage.inert = !open;
  document.body.classList.toggle('in-params', open);
  if (open) {
    const entering = animate && ppage.hidden;
    ppage.hidden = false;
    ppage.classList.toggle('enter', entering);
    tip.hidden = true;
    pbody.scrollTop = 0;
    byId('pback').focus();
    reportHeight();
    if (entering) ppage.classList.remove('enter');
    return;
  }
  pcloseMenus();
  focusPicker();
  flushParams();
  const finish = () => {
    pcloseTimer = 0;
    ppage.hidden = true;
    ppage.classList.remove('enter');
    reportHeight();
  };
  if (animate && !ppage.hidden) {
    ppage.classList.add('enter');
    pcloseTimer = setTimeout(finish, 180);
  } else finish();
}
window.renderParams = payload => {
  flushParams();
  pvalues = {};
  pbody.innerHTML = '';
  psub.textContent = payload.subtitle || '';
  (payload.groups || []).forEach(g => {
    const head = document.createElement('div');
    head.className = 'pgroup';
    head.textContent = g.name;
    pbody.appendChild(head);
    (g.fields || []).forEach(f => {
      if (!f.sessionId) pvalues[f.key] = f.value;
      pbody.appendChild(pfield(f));
    });
  });
  toggleParams(true);
};
window.showList = immediate => toggleParams(false, immediate);
byId('pback').onclick = () => { toggleParams(false); if (api) api.paramsBack(); };
byId('pclose').onclick = () => { flushParams(); api.dismiss(); };
document.addEventListener('click', e => {
  if (e.target.closest && e.target.closest('.pcombo')) return;
  pcloseMenus();
});

window.connectPicker = transport => new QWebChannel(transport, channel => {
  api = channel.objects.picker;
  api.ready();
});
"""
