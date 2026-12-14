# -*- coding: utf-8 -*-
"""组件库样式。

设计语言：**层级只靠字重、字号、字距与留白，不加渐变与厚阴影**。阴影只给
浮层（菜单/抽屉/Toast），内嵌卡片一律靠边框分层。

纪律：

- 颜色、圆角、间距、时长、缓动**全部走 `tokens.py` 的变量**，不写死字面量。
  唯一例外是状态色的半透明底，它们没有主题键。
- 过渡只动 ``transform`` / ``opacity`` / ``background`` / ``border-color`` /
  ``color``，不动 ``width`` / ``height`` / ``top`` / ``left`` —— 布局属性动画每帧重排。
- 时长统一写 ``var(--dur-*)``：系统开启「减少动态效果」时宿主把变量归零，
  组件不需要各自判断。
- 文本省略靠 JS（Servo 不实现 ``text-overflow`` / ``line-clamp``），
  标 ``data-fit`` 的节点由 `fitAll()` 按实测宽度二分截断。
"""

NAME = "kit"

STYLE = """
* { box-sizing: border-box; }
/* 高度链必须从 html 一路到 #root 都是 100%：
   #root 写 height:100% 但 html/body 没定高时，百分比高度会退化成 auto，
   整页就随内容长高 —— 虚拟列表随之失去「一屏」概念，全部行都会被渲染。 */
html, body { margin: 0; padding: 0; height: 100%; }
body {
    /* WebView 创建的 Servo 视图不透明（未传 transparent），页面不自铺底就是白底。
       深色主题下白底配浅字完全读不出来，所以这里必须铺主题底。 */
    background: var(--page);
    color: var(--text);
    /* font-size / font-family 由 <style id="theme"> 的 font_css() 统一给：
       这里写死会盖过用户字号设置（同选择器、后加载者胜）。 */
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
    touch-action: manipulation;
    -webkit-tap-highlight-color: transparent;
}
#root { height: 100%; min-height: 0; }

button, input, select, textarea { font: inherit; color: inherit; min-width: 0; }
button { cursor: pointer; }
button:disabled { opacity: .5; cursor: default; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
mark.hl { background: var(--highlight); color: #fff; border-radius: 3px; padding: 0 2px; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.num { font-variant-numeric: tabular-nums; }
.grow { flex: 1; min-width: 0; }
[hidden] { display: none !important; }

/* ── 外壳 ─────────────────────────────────────────── */
/* 三段式：头部（标题/搜索/动作/关闭）、标签导航、内容区。全插件同构。 */
.app { display: flex; flex-direction: column; height: 100%; min-height: 0; color: var(--text); }
.app-head {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex: none;
    padding: var(--sp-3) var(--sp-3) var(--sp-2);
}
.app-title { flex: 0 0 auto; margin: 0; font-size: 1.3em; font-weight: var(--fw-semibold); letter-spacing: .02em; }
.app-title::before {
    content: "";
    display: inline-block;
    width: 9px;
    height: 9px;
    margin: 0 10px 2px 2px;
    border-radius: 3px;
    transform: rotate(45deg);
    background: var(--accent);
    box-shadow: 0 0 12px color-mix(in srgb, var(--accent) 55%, transparent);
}
.app-head .app-slot { flex: 1; min-width: 0; display: flex; align-items: center; gap: var(--sp-2); }
.app-head .app-slot.end { justify-content: flex-end; flex: 0 0 auto; }
.app-nav {
    display: flex;
    flex: none;
    gap: 2px;
    padding: 0 var(--sp-3);
    border-bottom: 1px solid var(--border);
    overflow-x: auto;
    scrollbar-width: none;
}
.app-body { flex: 1; min-height: 0; overflow: auto; padding: var(--sp-3); overscroll-behavior: contain; }
.app-body.flush { padding: 0; }
.app-body.panes { display: flex; flex-direction: column; overflow: hidden; }

/* ── 按钮 ─────────────────────────────────────────── */
.btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    flex: none;
    min-height: 32px;
    padding: 0 14px;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text);
    font-size: .95em;
    font-weight: var(--fw-medium);
    white-space: nowrap;
    transition: background var(--dur-hover) var(--ease-hover),
                border-color var(--dur-hover) var(--ease-hover),
                transform var(--dur-press) var(--ease-hover);
}
.btn:hover:not(:disabled) { background: var(--hover); border-color: var(--border-strong); }
.btn:active:not(:disabled) { transform: scale(.97); }
.btn.primary { background: var(--accent); border-color: var(--accent); color: var(--switch-knob); }
.btn.primary:hover:not(:disabled) { background: color-mix(in srgb, var(--accent) 86%, #fff); border-color: transparent; }
.btn.ghost { border-color: transparent; color: var(--text-secondary); }
.btn.ghost:hover:not(:disabled) { color: var(--text); background: var(--hover); }
.btn.danger { border-color: color-mix(in srgb, var(--danger) 45%, transparent); color: var(--danger); }
.btn.danger:hover:not(:disabled) { background: color-mix(in srgb, var(--danger) 12%, transparent); border-color: var(--danger); }
.btn.sm { min-height: 26px; padding: 0 10px; font-size: .88em; }
.btn.icon { width: 32px; padding: 0; }
.btn.icon.sm { width: 26px; }
.btn svg { display: block; flex: none; pointer-events: none; }
.btn.on { color: var(--accent); border-color: var(--accent); background: var(--selected); }

/* ── 开关 ─────────────────────────────────────────── */
/* 真 button + role=switch，键盘可达；轨道跟 accent，滑块明度自动反向 */
.switch {
    position: relative;
    flex: none;
    width: 44px;
    height: 26px;
    padding: 0;
    border: 0;
    border-radius: var(--r-pill);
    background: rgba(128, 128, 128, .35);
    transition: background var(--dur-enter) var(--ease-enter);
}
.switch::after {
    content: "";
    position: absolute;
    top: 3px;
    left: 3px;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    background: var(--switch-knob);
    box-shadow: 0 1px 2px rgba(0, 0, 0, .25);
    transition: transform var(--dur-enter) var(--ease-enter);
}
.switch[aria-checked="true"] { background: var(--accent); }
.switch[aria-checked="true"]::after { transform: translateX(18px); }

/* ── 搜索框 / 输入 ────────────────────────────────── */
/* 原生 placeholder 在 Servo 聚焦时会变成整行选中态并盖住 caret，换成叠层提示 */
.search { position: relative; flex: 1; min-width: 0; max-width: 390px; display: flex; align-items: center; }
.search input {
    width: 100%;
    height: 34px;
    padding: 0 30px 0 32px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
    color: var(--text);
    font-size: .95em;
    transition: border-color var(--dur-hover) var(--ease-hover);
}
.search input::-webkit-search-cancel-button { display: none; }
.search svg {
    position: absolute;
    left: 11px;
    top: 50%;
    width: 14px;
    height: 14px;
    margin-top: -7px;
    color: var(--text-muted);
    pointer-events: none;
}
.search .hint {
    position: absolute;
    left: 32px;
    right: 30px;
    top: 50%;
    transform: translateY(-50%);
    overflow: hidden;
    white-space: nowrap;
    color: var(--text-muted);
    font-size: .92em;
    pointer-events: none;
}
.search .clear {
    position: absolute;
    right: 7px;
    top: 50%;
    width: 20px;
    height: 20px;
    margin-top: -10px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: transparent;
    color: var(--text-muted);
    line-height: 1;
}
.search .clear:hover { color: var(--text); background: var(--selected); }
.search:focus-within { border-radius: var(--r-md); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 14%, transparent); }
.search:focus-within input { outline: none; border-color: var(--accent); }

.field { position: relative; display: flex; flex: 1; min-width: 0; }
.field > input, .field > textarea {
    width: 100%;
    padding: 7px 11px;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    background: var(--sunken);
    color: var(--text);
    transition: border-color var(--dur-hover) var(--ease-hover);
}
.field > input:focus, .field > textarea:focus { outline: none; border-color: var(--accent); }
.field > .hint {
    position: absolute;
    left: 12px;
    right: 12px;
    top: 50%;
    transform: translateY(-50%);
    overflow: hidden;
    white-space: nowrap;
    color: var(--text-muted);
    pointer-events: none;
}
.field > textarea ~ .hint { top: 14px; transform: none; }
.field:focus-within > .hint { display: none; }

/* ── 标签页 / 筛选胶囊 ────────────────────────────── */
.tab {
    flex: none;
    padding: 8px 12px;
    border: 0;
    border-bottom: 3px solid transparent;
    border-radius: var(--r-sm) var(--r-sm) 0 0;
    background: none;
    color: var(--text-secondary);
    white-space: nowrap;
    transition: color var(--dur-hover) var(--ease-hover), background var(--dur-hover) var(--ease-hover);
}
.tab:hover { color: var(--text); background: var(--hover); }
.tab[aria-pressed="true"] { color: var(--accent); border-bottom-color: var(--accent); font-weight: var(--fw-semibold); }
.tab .count { margin-left: 6px; font-size: .82em; color: var(--text-muted); font-variant-numeric: tabular-nums; }

.chips { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; min-height: 32px; }
.chip {
    padding: 4px 11px;
    border: 0;
    border-radius: var(--r-pill);
    background: var(--hover);
    color: var(--text-secondary);
    font-size: .86em;
    white-space: nowrap;
    transition: color var(--dur-hover) var(--ease-hover), background var(--dur-hover) var(--ease-hover);
}
.chip:hover { color: var(--text); background: var(--selected); }
.chip[aria-pressed="true"] { color: var(--accent); background: var(--selected); font-weight: var(--fw-semibold); }

/* ── 徽章 / 计量 ──────────────────────────────────── */
.badge {
    flex: none;
    padding: 2px 9px;
    border-radius: var(--r-pill);
    background: rgba(128, 128, 128, .2);
    color: var(--text-secondary);
    font-size: .8em;
    font-weight: var(--fw-semibold);
    letter-spacing: .02em;
    white-space: nowrap;
}
.badge[data-tone="ok"] { background: color-mix(in srgb, var(--ok) 16%, transparent); color: var(--ok); }
.badge[data-tone="warn"] { background: color-mix(in srgb, var(--warn) 18%, transparent); color: var(--warn); }
.badge[data-tone="danger"] { background: color-mix(in srgb, var(--danger) 18%, transparent); color: var(--danger); }
.badge[data-tone="archive"] { background: color-mix(in srgb, var(--archive) 18%, transparent); color: var(--archive); }
.badge[data-tone="accent"] { background: var(--selected); color: var(--accent); }
.meter {
    margin-left: auto;
    padding: 3px 9px;
    border-radius: var(--r-sm);
    background: var(--sunken);
    color: var(--text-secondary);
    font-size: .84em;
    line-height: 20px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}

/* ── 卡片 / 排版基元 ──────────────────────────────── */
.card {
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--sunken);
    transition: border-color var(--dur-hover) var(--ease-hover), background var(--dur-hover) var(--ease-hover);
}
.card.pad { padding: var(--sp-3); }
.card.clickable { cursor: pointer; }
.card.clickable:hover { border-color: var(--accent); background: var(--hover); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr)); gap: var(--sp-3); }
.row { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; }
.row.wrap { flex-wrap: wrap; }
.row.top { align-items: flex-start; }
.stack { display: flex; flex-direction: column; gap: var(--sp-2); min-width: 0; }
.stack.tight { gap: 4px; }
.line { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; }
.line + .line { margin-top: 6px; }
.title { font-size: 1em; font-weight: var(--fw-medium); color: var(--text); }
.desc { font-size: .88em; line-height: 1.4; color: var(--text-secondary); overflow-wrap: anywhere; }
.muted { font-size: .84em; color: var(--text-muted); overflow-wrap: anywhere; }
.section-label {
    margin: 0 0 var(--sp-2);
    font-size: .78em;
    font-weight: var(--fw-bold);
    letter-spacing: .1em;
    text-transform: uppercase;
    color: var(--text-muted);
}
.divider { height: 1px; margin: var(--sp-2) 0; background: var(--divider); }

/* ── 列表 ─────────────────────────────────────────── */
/* 超过阈值自动转虚拟滚动，DOM 节点数恒定，与数据量无关 */
.list { display: flex; flex-direction: column; min-width: 0; }
.list-item {
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    min-height: 46px;
    padding: 9px 12px;
    border-radius: var(--r-sm);
    transition: background var(--dur-hover) var(--ease-hover);
}
.list-item + .list-item { border-top: 1px solid var(--divider); }
.list-item:hover { background: var(--hover); }
.list-item.selected { background: var(--selected); color: var(--accent); }
.list-item.active::before {
    content: "";
    flex: none;
    width: 3px;
    align-self: stretch;
    margin: -9px 0 -9px -12px;
    border-radius: 0 3px 3px 0;
    background: var(--accent);
}
.list-item .actions { flex: none; display: flex; gap: 4px; margin-left: auto; }

/* 虚拟滚动的硬约束：行的纵向位置**只**由 JS 的 translateY 决定，所以必须
   绝对定位 —— 流式排位（已下移 N 行）叠加 transform 会位移两次，间距被放大成
   两倍。行高固定 + 溢出裁切：内容换行变高就会压到下一行。
   分隔线用 inset 阴影而非 border-top：相邻兄弟选择器在绝对定位的行里会画错位置。 */
.list-virtual { position: relative; overflow: auto; overscroll-behavior: contain; min-height: 120px; }
.list-virtual > .spacer { width: 100%; pointer-events: none; }
.list-virtual > .viewport { position: absolute; left: 0; right: 0; top: 0; }
.list-item.virtual {
    position: absolute;
    left: 0;
    right: 0;
    top: 0;
    overflow: hidden;
    box-shadow: inset 0 -1px 0 var(--divider);
}
.list-item.virtual .title,
.list-item.virtual .desc,
.list-item.virtual .muted { white-space: nowrap; overflow: hidden; }

/* ── 空态 / 加载 / 错误 ───────────────────────────── */
.empty { display: flex; flex-direction: column; align-items: center; gap: var(--sp-2); padding: 44px 16px; text-align: center; }
.empty svg { color: var(--text-muted); opacity: .7; }
.empty .empty-title { font-size: .98em; font-weight: var(--fw-medium); color: var(--text-secondary); }
.empty .empty-desc { max-width: 34ch; font-size: .88em; color: var(--text-muted); }
.error-box {
    padding: 10px 12px;
    border-left: 3px solid var(--danger);
    border-radius: 0 var(--r-sm) var(--r-sm) 0;
    background: color-mix(in srgb, var(--danger) 8%, transparent);
    color: var(--text);
    font-size: .9em;
}
.note {
    padding: 8px 12px;
    border-left: 3px solid var(--accent);
    border-radius: 0 var(--r-sm) var(--r-sm) 0;
    background: var(--sunken);
    font-size: .9em;
    color: var(--text-secondary);
}
.loading { padding: 18px 0; text-align: center; font-size: .9em; color: var(--text-muted); }
/* 骨架屏只动 transform：合成器处理，不触发重绘。
   （background-position 动画每帧重绘，在 Servo 跨进程出帧模型下会明显卡） */
.skeleton {
    position: relative;
    overflow: hidden;
    border-radius: var(--r-sm);
    background: var(--hover);
}
.skeleton::after {
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(90deg, transparent, var(--hover-strong), transparent);
    transform: translateX(-100%);
    animation: kit-shimmer 1.4s ease-in-out infinite;
    will-change: transform;
}
@keyframes kit-shimmer { to { transform: translateX(100%); } }
.skeleton + .skeleton { margin-top: 8px; }

/* ── 浮层：菜单 / 抽屉 / Toast ─────────────────────── */
/* 阴影只给浮层；入场只动 transform + opacity */
.menu {
    position: fixed;
    z-index: 60;
    min-width: 168px;
    max-width: 320px;
    max-height: 70vh;
    margin: 0;
    padding: 5px;
    overflow-y: auto;
    overscroll-behavior: contain;
    list-style: none;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--surface);
    box-shadow: var(--shadow-md);
    animation: kit-pop var(--dur-exit) var(--ease-enter);
}
.menu li {
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 7px 10px;
    border-radius: var(--r-sm);
    font-size: .93em;
    color: var(--text);
    cursor: pointer;
    white-space: nowrap;
}
.menu li:hover, .menu li.active { background: var(--hover); }
.menu li[aria-disabled="true"] { opacity: .45; cursor: default; }
.menu li.danger { color: var(--danger); }
.menu li[aria-selected="true"] { color: var(--accent); font-weight: var(--fw-semibold); }
.menu li .kbd { margin-left: auto; padding-left: 16px; font-size: .82em; color: var(--text-muted); }
.menu hr { margin: 4px 2px; border: 0; border-top: 1px solid var(--divider); }
@keyframes kit-pop { from { opacity: 0; transform: translateY(-4px) scale(.98); } }

.drawer-backdrop {
    position: fixed;
    inset: 0;
    z-index: 70;
    background: rgba(0, 0, 0, .32);
    animation: kit-fade var(--dur-exit) var(--ease-exit);
}
.drawer {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 71;
    display: flex;
    flex-direction: column;
    width: min(520px, 92vw);
    border-left: 1px solid var(--border);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    animation: kit-slide var(--dur-enter) var(--ease-enter);
}
.drawer-head {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex: none;
    padding: var(--sp-3);
    border-bottom: 1px solid var(--border);
}
.drawer-head .drawer-title { flex: 1; min-width: 0; font-size: 1.05em; font-weight: var(--fw-semibold); }
.drawer-body { flex: 1; min-height: 0; overflow: auto; padding: var(--sp-3); }
.drawer-foot {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
    flex: none;
    padding: var(--sp-3);
    border-top: 1px solid var(--border);
}
@keyframes kit-fade { from { opacity: 0; } }
@keyframes kit-slide { from { transform: translateX(18px); opacity: 0; } }

.toasts {
    position: fixed;
    right: var(--sp-3);
    bottom: var(--sp-3);
    z-index: 80;
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    pointer-events: none;
}
.toast {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    max-width: 380px;
    padding: 9px 14px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--surface);
    box-shadow: var(--shadow-md);
    font-size: .92em;
    pointer-events: auto;
    animation: kit-rise var(--dur-enter) var(--ease-enter);
}
.toast[data-tone="ok"] { border-color: color-mix(in srgb, var(--ok) 45%, transparent); }
.toast[data-tone="danger"] { border-color: color-mix(in srgb, var(--danger) 45%, transparent); }
.toast.leaving { animation: kit-sink var(--dur-exit) var(--ease-exit) forwards; }
@keyframes kit-rise { from { opacity: 0; transform: translateY(10px); } }
@keyframes kit-sink { to { opacity: 0; transform: translateY(8px); } }

/* ── 分页 / 分栏 / 进度 ───────────────────────────── */
.pager { display: flex; align-items: center; justify-content: center; gap: 6px; padding: var(--sp-3) 0 2px; }
.pager .pager-info { margin: 0 8px; font-size: .86em; color: var(--text-muted); font-variant-numeric: tabular-nums; }

.split { display: grid; grid-template-columns: minmax(200px, 34%) minmax(0, 1fr); min-height: 0; overflow: hidden; }
.split > * { min-width: 0; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.split > .pane-side { padding: 0 10px 12px; border-right: 1px solid var(--border); background: var(--sunken); }
.split > .pane-main { padding: var(--sp-3); }
.grip { position: relative; flex: none; height: 9px; cursor: row-resize; touch-action: none; }
.grip::before {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 34px;
    height: 3px;
    margin: -1.5px 0 0 -17px;
    border-radius: 2px;
    background: var(--border);
    transition: background var(--dur-hover) var(--ease-hover);
}
.grip:hover::before, .grip:focus-visible::before { background: var(--accent); }

.progress { height: 4px; overflow: hidden; border-radius: var(--r-pill); background: var(--border); }
.progress > i { display: block; height: 100%; border-radius: inherit; background: var(--accent); transition: transform var(--dur-slow) var(--ease-enter); transform-origin: left; }

/* ── 头像 / 代码 / 文档 ───────────────────────────── */
.avatar {
    flex: none;
    display: grid;
    place-items: center;
    width: 32px;
    height: 32px;
    overflow: hidden;
    border-radius: var(--r-sm);
    background: var(--hover-strong);
    color: var(--text-secondary);
    font-size: .82em;
    font-weight: var(--fw-semibold);
}
.avatar.round { border-radius: 50%; }
.avatar img { width: 100%; height: 100%; object-fit: cover; }

.code {
    margin: 0;
    padding: 12px;
    overflow: auto;
    border-radius: var(--r-sm);
    background: var(--sunken);
    font: .86em/1.7 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    user-select: text;
}
.doc { line-height: 1.85; overflow-wrap: anywhere; user-select: text; }
.doc > :first-child { margin-top: 0; }
.doc h1 { font-size: 1.45em; }
.doc h2 { font-size: 1.25em; }
.doc h3 { font-size: 1.1em; }
.doc h1, .doc h2, .doc h3 { margin: 14px 0 8px; font-weight: var(--fw-semibold); }
.doc p { margin: 9px 0; }
.doc a { color: var(--accent); }
.doc img { max-width: 100%; }
.doc code { padding: 2px 6px; border-radius: var(--r-xs); background: var(--sunken); font: .88em ui-monospace, Menlo, Consolas, monospace; }
.doc pre { margin: 10px 0; padding: 12px; overflow: auto; border-radius: var(--r-sm); background: var(--sunken); }
.doc pre code { padding: 0; background: none; }
.doc table { display: block; overflow: auto; border-collapse: collapse; }
.doc td, .doc th { padding: 6px 8px; border: 1px solid var(--border); }
.doc ol, .doc ul { padding-left: 22px; }

@media (max-width: 610px) {
    .split { grid-template-columns: minmax(0, 1fr); }
    .split > .pane-side { border-right: 0; border-bottom: 1px solid var(--border); }
    .app-head { flex-wrap: wrap; }
}
"""
