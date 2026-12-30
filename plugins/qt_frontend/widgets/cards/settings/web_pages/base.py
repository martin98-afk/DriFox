# -*- coding: utf-8 -*-
"""设置页公共样式与脚本：变量、行/开关/动作、通用控件、全局更新函数"""

NAME = "base"

STYLE = """* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
    /* 共享宿主只接受透明文档：底色由 QWidget 父层提供 */
    background: transparent;
    color: var(--text);
    -webkit-font-smoothing: antialiased;
    touch-action: manipulation;
    -webkit-tap-highlight-color: transparent;
}
#root { padding: 4px 2.2% 16px; }

/* 层级只靠字重、字号、字距与留白，不加渐变与厚阴影 */
.section + .section { margin-top: 20px; }
/* 可折叠分组：名单这类长列表默认收起，标题带条数与箭头 */
.section-toggle {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 0 2px 10px;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    text-align: left;
    cursor: pointer;
}
.section-toggle .section-title { margin: 0; padding: 0; flex: 1; }
.section-count {
    font-size: .82em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.section-chevron, .plugin-chevron, .skill-tree-chevron {
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    opacity: .7;
    background: var(--df-icon-down) center/contain no-repeat;
    transition: transform .18s cubic-bezier(.33, 1, .68, 1);
}
.section-toggle[aria-expanded="false"] .section-chevron, .plugin-chevron, .skill-tree-chevron {
    transform: rotate(-90deg);
}
.plugin-row[aria-expanded="true"] .plugin-chevron, .skill-tree-row[aria-expanded="true"] .skill-tree-chevron {
    transform: rotate(0deg);
}
.section-toggle:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: var(--r-sm); }
.section-title {
    font-size: 1em;
    font-weight: 600;
    letter-spacing: 0;
    color: var(--text);
    margin: 0 0 9px;
    padding: 0 2px;
    text-wrap: balance;
}
.section-desc {
    margin: 0 0 12px;
    padding: 0 2px;
    font-size: .86em;
    line-height: 1.4;
    color: var(--text-muted);
}
/* 整页主区块（工具/智能体/上下文）：标题承担 Qt 卡片头的层级 */
.section-hero .section-title {
    font-size: 1em;
    font-weight: 600;
    letter-spacing: .02em;
    text-transform: none;
    color: var(--text);
    margin-bottom: 4px;
}
.section-hero .section-desc { margin: 0 0 12px; font-size: .86em; }

.row {
    display: flex;
    align-items: center;
    gap: 16px;
    min-height: 54px;
    padding: 9px 16px;
    background: var(--sunken);
    border: 1px solid transparent;
    border-radius: var(--r-md);
    transition:
        background-color var(--hover-ms) ease-out,
        border-color var(--hover-ms) ease-out;
}
.row + .row { margin-top: 8px; }
#root .search-target {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
    background: var(--selected);
}
.section-body .row.group-next { border-bottom-left-radius: 0; border-bottom-right-radius: 0; }
.section-body .row.group-prev {
    margin-top: 0;
    border-top-left-radius: 0;
    border-top-right-radius: 0;
    border-top-color: rgba(128, 138, 154, .18);
}
.row.group-prev:hover { border-top-color: var(--border); }
.row.row-compact {
    min-height: 44px;
    padding-top: 7px;
    padding-bottom: 7px;
    border-radius: var(--r-md);
}
.row:hover, .row:focus-within {
    background: var(--hover);
    border-color: var(--border);
}
.row-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.row-title { font-size: 1em; font-weight: 500; color: var(--text); }
.row-desc {
    font-size: .86em;
    line-height: 1.45;
    color: var(--text-secondary);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
}
.row-control { flex: 0 0 auto; display: flex; align-items: center; gap: 8px; }

/* 路径行：标题/按钮一行，描述与路径各占一行，避免长路径把描述挤成窄条 */
.row.stacked { flex-direction: column; align-items: stretch; gap: 8px; }
.row.stacked .row-head { display: flex; align-items: center; gap: 12px; }
.row.stacked .row-head .row-text { flex-direction: row; align-items: center; }
.row.stacked .row-desc { max-width: 100%; }
/* 内含单选组的行不再套一层边框，避免双层卡片 */
.row.plain { border: 0; padding: 0; background: transparent; }
.row.plain:hover { background: transparent; transform: none; }
.row.plain .row-head { padding: 0 2px; }
.row.plain .row-desc { padding: 0 2px; }

/* 开关：真 button，键盘可达；轨道跟 accent，滑块明度自动反向 */
.switch {
    position: relative;
    width: var(--switch-w);
    height: var(--switch-h);
    padding: 0;
    border: 0;
    border-radius: var(--r-pill);
    background: rgba(119, 127, 141, .46);
    cursor: pointer;
    flex: 0 0 auto;
    transition: background-color var(--hover-ms) ease-out;
}
.switch::after {
    content: "";
    position: absolute;
    top: 3px;
    left: 3px;
    width: calc(var(--switch-h) - 6px);
    height: calc(var(--switch-h) - 6px);
    border-radius: 50%;
    background: white;
    box-shadow: 0 1px 2px rgba(0, 0, 0, .25);
    transform-origin: left center;
    transition: transform var(--hover-ms) ease-out;
}
/* 与原生开关相同，按下时只向内侧伸展，轨道和文字保持原位。 */
.switch:not(:disabled):active::after { transform: scaleX(1.16); transition-duration: var(--press-ms); }
.switch[aria-checked="true"]:not(:disabled):active::after {
    transform: translateX(calc(var(--switch-w) - var(--switch-h))) scaleX(1.16);
}
.switch[aria-checked="true"] { background: var(--accent); }
.switch[aria-checked="true"]::after {
    background: var(--switch-knob); transform-origin: right center;
    transform: translateX(calc(var(--switch-w) - var(--switch-h)));
}
.switch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.switch:disabled { opacity: .45; cursor: default; }

.action {
    min-height: 32px;
    padding: 0 16px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .95em;
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
    transition:
        background-color var(--hover-ms) ease-out,
        border-color var(--hover-ms) ease-out,
        transform var(--hover-ms) ease-out;
}
.action:not(:disabled):hover { background: var(--hover); border-color: var(--border-strong); }
.action:not(:disabled):active {
    background: var(--selected); transform: scale(.98); transition-duration: var(--press-ms);
}
.action:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.action[disabled] { opacity: .45; cursor: default; transform: none; }
/* 危险动作（清空备份这类不可撤销的操作）单独上色 */
.action.danger { border-color: rgba(239, 68, 68, .45); color: var(--danger); }
.action.danger:hover { background: rgba(239, 68, 68, .12); border-color: rgba(239, 68, 68, .7); }
.action.small { min-height: 28px; padding: 0 12px; font-size: .9em; }

/* 下拉：不用原生 select（Servo 里弹的是系统菜单，无法样式化） */
.dropdown { position: relative; max-width: 100%; }
.row-control .action, .row-head .action, .dropdown .select { border-radius: var(--r-control); }
@media (max-width: 520px) {
    .section-body > .row:not(.stacked) { flex-wrap: wrap; gap: 6px; padding: 10px 12px; }
    .section-body > .row > .row-text { flex-basis: 145px; }
    .row-control { max-width: 100%; flex-wrap: wrap; margin-left: auto; }
    .row-head { flex-wrap: wrap; }
    .row .row-control .select { min-width: 0; max-width: min(230px, 72vw); }
    .row-head .row-text { min-width: 120px; }
    .row-desc { display: block; overflow-wrap: anywhere; }
}
.select {
    -webkit-appearance: none;
    appearance: none;
    min-height: var(--control-h);
    min-width: min(128px, 100%);
    max-width: min(48vw, 320px);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    padding: 0 30px 0 12px;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    background-color: transparent;
    color: var(--text);
    font: inherit;
    font-size: .95em;
    text-align: left;
    cursor: pointer;
    background-image: var(--df-icon-down);
    background-size: 15px 15px;
    background-repeat: no-repeat;
    background-position: right 10px center;
    transition: border-color .16s cubic-bezier(.33, 1, .68, 1), background-color .16s cubic-bezier(.33, 1, .68, 1);
}
.select:hover { border-color: var(--border-strong); background-color: var(--hover); }
.select:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.select[aria-expanded="true"] { border-color: var(--border-strong); background-color: var(--hover); }

.menu {
    position: absolute;
    right: 0;
    z-index: 30;
    min-width: 100%;
    max-width: calc(100vw - 24px);
    overflow-wrap: anywhere;
    max-height: 280px;
    overflow-y: auto;
    overscroll-behavior: contain;
    margin: 0;
    padding: 5px;
    list-style: none;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--panel);
    box-shadow: 0 6px 18px rgba(0, 0, 0, .16);
}
.menu.up { bottom: calc(100% + 6px); }
.menu.down { top: calc(100% + 6px); }
/* JS 按外层滚动区实测可见空间直接写 inline top/bottom，下面对齐偏移留给无 JS 兜底 */
.menu[hidden] { display: none; }
.menu li {
    padding: 7px 10px;
    border-radius: var(--r-sm);
    font-size: .95em;
    color: var(--text);
    cursor: pointer;
    white-space: nowrap;
}
.menu li:focus-visible { background: var(--selected); outline: none; }
.menu li:hover, .menu li.active { background: var(--hover); }
.menu li[aria-selected="true"] { color: var(--accent); font-weight: 600; }
/* 字体项用字体自己渲染，选之前就能看出字形 */
.menu li.font-item { font-size: 1.05em; padding: 7px 10px; }
/* 与 Qt 的 ChoiceList 同步，左缘短线指向键盘目标，右侧对勾标记已选项。
   Servo 存储绝对定位伪元素的 transform 时会撑大祖先 scrollHeight（可见高 51px 报成 ~837px），
   一旦菜单限高再 focus 选中项就会滚进大片空白；这里用 calc 垂直居中 + clip-path 画勾，不用 transform。 */
.menu.choices li {
    position: relative; border-radius: var(--r-control);
    padding: 7px 30px 7px 13px;
    transition: background-color var(--hover-ms, 120ms) ease-out;
}
.menu.choices li:focus { background: var(--selected); outline: none; }
.menu.choices li::before {
    content: ""; position: absolute; left: 3px; top: calc(50% - 6px); bottom: auto;
    width: 3px; height: 12px; border-radius: 2px; background: var(--accent);
    opacity: 0;
    transition: opacity var(--hover-ms, 120ms) ease-out;
}
.menu.choices li:focus::before { opacity: 1; }
.menu.choices li[aria-selected="true"]::after {
    content: ""; position: absolute; right: 10px; top: calc(50% - 7px);
    width: 14px; height: 14px; background: var(--accent);
    -webkit-clip-path: polygon(14.3% 53.6%, 28.6% 42.9%, 42.9% 71.4%, 85.7% 21.4%, 100% 35.7%, 42.9% 100%, 0% 67.9%);
    clip-path: polygon(14.3% 53.6%, 28.6% 42.9%, 42.9% 71.4%, 85.7% 21.4%, 100% 35.7%, 42.9% 100%, 0% 67.9%);
}
.menu.long-options { width: min(320px, calc(100vw - 24px)); }
.menu.long-options::before { content: ""; display: block; height: var(--options-height); }
.menu.long-options li {
    position: absolute; left: 5px; right: 5px; height: var(--option-h);
    line-height: var(--option-h); padding-block: 0; overflow: hidden; text-overflow: ellipsis;
}

/* 插件组件列表：工具 / 智能体 / 上下文。分组卡片 + 行内开关，层级靠留白与细线 */
.plugins { display: flex; flex-direction: column; gap: 12px; }
.plugins-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.plugins-search {
    position: relative;
    flex: 1;
    min-width: 220px;
    display: flex;
    align-items: center;
}
.plugins-search::before, .plugins-clear::before {
    content: "";
    position: absolute;
    top: 50%;
    left: 10px;
    width: 16px;
    height: 16px;
    margin-top: -8px;
    opacity: .7;
    background: var(--df-icon-search) center/contain no-repeat;
    pointer-events: none;
}
.plugins-clear::before { left: 1px; background-image: var(--df-icon-close); }
.plugins-clear:hover::before { opacity: 1; }
.plugins-search .input { flex: 1; width: 100%; height: 34px; padding-left: 32px; padding-right: 30px; }
.plugins-clear {
    position: absolute;
    right: 7px;
    top: 50%;
    width: 18px;
    height: 18px;
    margin-top: -9px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: .95em;
    line-height: 1;
    cursor: pointer;
}
.plugins-clear:hover { color: var(--text); background: var(--selected); }
.plugins-clear:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.plugins-clear[hidden] { display: none; }
.plugins-summary {
    flex: 0 0 auto;
    font-size: .82em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}
.plugins-list { display: flex; flex-direction: column; gap: 10px; }
.plugin-group {
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
}
.plugin-head {
    display: flex;
    flex-direction: column;
    gap: 3px;
    padding: 11px 14px 10px;
}
.plugin-head-main { display: flex; align-items: center; gap: 8px; min-width: 0; }
.plugin-name {
    flex: 0 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .96em;
    font-weight: 600;
    color: var(--text);
}
.plugin-count {
    flex: 0 0 auto;
    font-size: .78em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.plugin-desc {
    width: 100%;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    font-size: .82em;
    color: var(--text-muted);
}
.plugin-rows { border-top: 1px solid var(--border); }
.plugin-row {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 46px;
    padding: 8px 14px;
    transition: background .15s cubic-bezier(.33, 1, .68, 1);
}
.plugin-row + .plugin-row { border-top: 1px solid var(--border); }
.plugin-row.has-items { cursor: pointer; }
.plugin-row:hover { background: var(--hover); }
.plugin-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; border-radius: var(--r-sm); }
.plugin-spacer { flex: 0 0 auto; width: 14px; }
.plugin-row-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.plugin-row-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .93em;
    color: var(--text);
}
.plugin-row-meta {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .8em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.plugin-note { font-size: .8em; color: var(--text-muted); }
.plugin-items {
    border-top: 1px solid var(--border);
    background: var(--sunken, rgba(0, 0, 0, .035));
}
.plugin-items[hidden] { display: none; }
.plugin-item {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 38px;
    padding: 6px 14px 6px 40px;
}
.plugin-item + .plugin-item { border-top: 1px solid var(--border); }
.plugin-item-name {
    flex: 0 1 180px;
    min-width: 90px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .9em;
    color: var(--text);
}
/* 技能行：名称固定列宽，描述吃剩余宽度（对齐 Qt 版的表格式列表） */
.skill-name {
    flex: 0 0 200px;
    min-width: 120px;
    overflow: hidden;
    white-space: nowrap;
    font-size: .9em;
    color: var(--text);
}
.plugin-item-desc {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .82em;
    color: var(--text-muted);
}
.plugin-loading { padding: 9px 14px 9px 40px; font-size: .82em; color: var(--text-muted); }
.plugin-more {
    width: 100%;
    min-height: 34px;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .88em;
    cursor: pointer;
    transition: background .16s cubic-bezier(.33, 1, .68, 1), color .16s cubic-bezier(.33, 1, .68, 1);
}
.plugin-more:hover { background: var(--hover); color: var(--text); }
.plugin-more:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.plugin-more[hidden] { display: none; }
.plugins-empty {
    padding: 28px 16px;
    border-radius: var(--r-md);
    text-align: center;
    font-size: .92em;
    line-height: 1.5;
    color: var(--text-secondary);
    background: var(--sunken);
}
.plugins-empty[hidden] { display: none; }

/* 条目列表：白名单/黑名单这类「可增删的字符串集合」 */
.entries { display: flex; flex-direction: column; gap: 4px; }
.entry {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px 6px 10px;
    border-radius: var(--r-sm);
    background: var(--hover);
}
.entry-text {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .9em;
}
.entry-del {
    flex: 0 0 auto;
    padding: 2px 8px;
    border: 0;
    border-radius: var(--r-xs);
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: .84em;
    cursor: pointer;
    transition: color .15s, background .15s;
}
.entry-del:hover { color: var(--danger); background: var(--selected); }
.entry-empty { padding: 4px 2px; font-size: .88em; color: var(--text-muted); }

/* 数字输入 */
.number { display: flex; align-items: center; gap: 6px; }
.number input {
    width: 96px;
    height: 30px;
    padding: 0 8px;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .92em;
    text-align: right;
    font-variant-numeric: tabular-nums;
}
.number input:hover { border-color: var(--border-strong); }
.number input:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.number-unit { font-size: .88em; color: var(--text-secondary); }

/* 状态徽章：一眼看出某项是开还是关 */
.badge-row {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px 14px;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
}
.badge-label { flex: 1; min-width: 0; font-size: .95em; }
.badge {
    flex: 0 0 auto;
    padding: 3px 11px;
    border-radius: var(--r-pill);
    font-size: .82em;
    font-weight: 600;
    letter-spacing: .02em;
}
.badge-ok { background: rgba(34, 197, 94, .16); color: var(--ok); }
.badge-warn { background: rgba(245, 158, 11, .18); color: var(--warn); }
/* 关闭态必须中性灰：用主题色会在绿/蓝主题下被误读成「正常」 */
.badge-off { background: rgba(128, 128, 128, .2); color: var(--text-secondary); }

/* 只读状态行 */
.status {
    font-size: .86em;
    line-height: 1.5;
    color: var(--text-secondary);
    white-space: pre-wrap;
    word-break: break-word;
}

.optional-status .status:empty { display: none; }
.optional-status { min-height: 0; border: 0; }
.status.mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: .82em;
    padding: 8px 10px;
    border-radius: var(--r-md);
    background: var(--hover);
}

/* 紧凑列表：播放列表这类「同质多条」不该一首一张卡片 */
.list {
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    overflow: hidden;
}
.list-item {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 9px 14px;
    transition: background .16s cubic-bezier(.33, 1, .68, 1);
}
.list-item + .list-item { border-top: 1px solid var(--border); }
.list-item:hover { background: var(--hover); }
.list-index {
    flex: 0 0 auto;
    width: 22px;
    font-size: .86em;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
}
.list-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: .95em;
}
.list-item[data-playing="true"] .list-name { color: var(--accent); font-weight: 600; }
.list-item[data-playing="true"] .list-index { color: var(--accent); }
.list-mark {
    flex: 0 0 auto;
    width: 0;
    height: 0;
    border-left: 6px solid var(--accent);
    border-top: 4px solid transparent;
    border-bottom: 4px solid transparent;
    opacity: 0;
}
.list-item[data-playing="true"] .list-mark { opacity: 1; }
.list-badge {
    flex: 0 0 auto;
    padding: 2px 9px;
    border-radius: var(--r-pill);
    font-size: .78em;
    font-weight: 600;
}
.list-badge-ok { background: rgba(34, 197, 94, .16); color: var(--ok); }
.list-badge-warn { background: rgba(245, 158, 11, .18); color: var(--warn); }
.list-badge-off { background: rgba(128, 128, 128, .2); color: var(--text-secondary); }
.list-actions { flex: 0 0 auto; display: flex; gap: 6px; }

/* 刻度条：连续档位（字号）一眼看到全部可选值，点击直达 */
.ticks {
    position: relative;
    display: flex;
    align-items: flex-start;
    padding: 10px 6px 2px;
}
.ticks::before {
    content: "";
    position: absolute;
    left: 14px;
    right: 14px;
    top: 16px;
    height: 1px;
    background: var(--border-strong);
}
.tick {
    position: relative;
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 7px;
    padding: 0;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
}
.tick::before {
    content: "";
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--text-muted);
    transition: background .16s cubic-bezier(.33, 1, .68, 1), transform .16s cubic-bezier(.33, 1, .68, 1);
}
.tick:hover::before { background: var(--text-secondary); transform: scale(1.3); }
.tick:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: var(--r-sm); }
.tick[aria-checked="true"]::before {
    background: var(--accent);
    box-shadow: 0 0 0 3px var(--surface, var(--panel)), 0 0 0 5px var(--accent);
    transform: scale(1.2);
}
.tick-label {
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
    line-height: 1.1;
    transition:
        color .16s cubic-bezier(.33, 1, .68, 1),
        transform .18s cubic-bezier(.34, 1.4, .64, 1);
}
.tick:hover .tick-label { color: var(--text-secondary); transform: translateY(-1px); }
.tick[aria-checked="true"] .tick-label { color: var(--text); font-weight: 700; }
/* 负档位（更小字号）整体压灰，让「往右变大」有方向感 */
.tick[data-side="neg"] .tick-label { opacity: .85; }
.tick[data-side="neg"]:hover .tick-label { opacity: 1; }
.ticks-hint { margin-top: 8px; font-size: .86em; color: var(--text-muted); }

/* 单选组：整卡可点，选中态用 accent 描边 + 实心圆点 */
.radio-group {
    display: flex;
    flex-direction: column;
    background: var(--sunken);
    border-radius: var(--r-md);
}
.radio + .radio { border-top: 1px solid rgba(128, 138, 154, .18); }
.radio:first-child { border-radius: var(--r-md) var(--r-md) 0 0; }
.radio:last-child { border-radius: 0 0 var(--r-md) var(--r-md); }
.radio {
    display: flex;
    align-items: flex-start;
    gap: 12px;
    padding: 10px 14px;
    border: 1px solid transparent;
    cursor: pointer;
    transition:
        background .18s cubic-bezier(.33, 1, .68, 1),
        border-color .18s cubic-bezier(.33, 1, .68, 1);
}
.radio:hover { background: var(--hover); border-color: var(--border-strong); }
.radio[aria-checked="true"] { background: var(--selected); }
.radio:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.radio-dot {
    position: relative;
    width: 16px;
    height: 16px;
    margin-top: 2px;
    flex: 0 0 auto;
    border: 1.5px solid var(--border-strong);
    border-radius: 50%;
    transition: border-color .18s cubic-bezier(.33, 1, .68, 1);
}
.radio[aria-checked="true"] .radio-dot { border-color: var(--accent); }
.radio[aria-checked="true"] .radio-dot::after {
    content: "";
    position: absolute;
    inset: 3px;
    border-radius: 50%;
    background: var(--accent);
}
.radio-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.radio-title { font-size: 1em; font-weight: 500; color: var(--text); }
.radio-desc { font-size: .9em; color: var(--text-secondary); }
.radio[aria-checked="false"] .field { display: none; }

.field { display: flex; gap: 8px; margin-top: 8px; }
.input {
    flex: 1;
    min-width: 0;
    height: 32px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: .92em;
    transition: border-color .16s cubic-bezier(.33, 1, .68, 1);
}
.input::placeholder { color: var(--text-muted); }
/* Servo 在 input 聚焦时把 placeholder 当选中文本绘制（整行选中底色并盖住 caret），
   因此输入框不再使用原生 placeholder，改为同层提示。 */
.hint-wrap { position: relative; display: flex; flex: 1; min-width: 0; }
.hint-wrap > .input { flex: 1; }
.field-hint {
    position: absolute;
    left: 11px;
    right: 11px;
    top: 50%;
    transform: translateY(-50%);
    color: var(--text-muted);
    font-size: .92em;
    line-height: 1.2;
    white-space: nowrap;
    overflow: hidden;
    pointer-events: none;
}
.field-hint.mono { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: .84em; }
.plugins-search .field-hint { left: 32px; right: 30px; }
.input:hover { border-color: var(--border-strong); }
.input:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

/* 分段控件：三选一这类短选项压成一行，别占三张卡片的纵向空间 */
.segmented {
    display: inline-flex;
    gap: 2px;
    padding: 3px;
    border-radius: var(--r-md);
    background: var(--hover);
}
.segmented button {
    padding: 6px 14px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-secondary);
    font: inherit;
    font-size: .92em;
    cursor: pointer;
    white-space: nowrap;
    transition:
        background var(--hover-ms) cubic-bezier(.33, 1, .68, 1),
        color var(--hover-ms) cubic-bezier(.33, 1, .68, 1);
}
.segmented button:hover { color: var(--text); }
.segmented button[aria-checked="true"] {
    background: var(--panel);
    color: var(--text);
    box-shadow: inset 0 -2px var(--accent), 0 1px 2px rgba(0, 0, 0, .12);
}
.segmented button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* 主题色块墙：在主题渐变上显示预览图 */
.swatch-grid {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    gap: 10px;
}
@media (max-width: 800px) { .swatch-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 405px) { .swatch-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.swatch {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: 7px;
    padding: 5px 5px 9px;
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
    transition:
        border-color var(--hover-ms) cubic-bezier(.33, 1, .68, 1),
        background var(--hover-ms) cubic-bezier(.33, 1, .68, 1);
}
.swatch:hover { border-color: var(--border-strong); background: var(--hover); }
.swatch[aria-checked="true"] { border-color: var(--accent); background: var(--selected); }
.swatch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.swatch-preview {
    position: relative;
    display: flex;
    align-items: flex-end;
    gap: 4px;
    height: 69px;
    padding: 8px;
    overflow: hidden;
    border-radius: var(--r-sm);
    border: 1px solid rgba(128, 128, 128, .22);
    background-size: cover;
    background-position: center;
}
.swatch-dot {
    position: relative;
    width: 9px;
    height: 9px;
    border-radius: 50%;
    box-shadow: 0 0 0 1px var(--surface);
}
.swatch-dot + .swatch-dot { margin-left: -3px; }
.swatch-label { padding-left: 4px; font-size: .88em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 背景图是主题预览的主信息，主题色由底部色条与色点补充。 */
.swatch-image {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: cover;
    opacity: 1;
}
/* 选中标记固定在预览区内，不挤动或截断标题。 */
.swatch-preview::after {
    content: "";
    position: absolute;
    bottom: 6px;
    right: 6px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: var(--surface) var(--df-icon-check) center/14px 14px no-repeat;
    box-shadow: 0 0 0 1px var(--accent);
    opacity: 0;
    transform: scale(.75);
    transition: opacity var(--press-ms), transform var(--hover-ms) cubic-bezier(.33, 1, .68, 1);
}
.swatch[aria-checked="true"] .swatch-preview::after { opacity: 1; transform: scale(1); }
.swatch[aria-checked="true"] .swatch-label { font-weight: 600; }
/* 动态 / 音乐角标：黑底白图标，形状之外还能一眼读出含义 */
.swatch-mark {
    position: absolute;
    top: 5px;
    right: 5px;
    display: grid;
    place-items: center;
    width: 18px;
    height: 18px;
    border-radius: var(--r-xs);
    background: rgba(0, 0, 0, .55);
    color: #fff;
    box-shadow: 0 1px 2px rgba(0, 0, 0, .35);
}
.swatch-mark + .swatch-mark { right: 27px; }
.swatch-mark svg { width: 12px; height: 12px; fill: currentColor; display: block; }

/* 滑块：字号这类连续档位 */
.range-row { display: flex; align-items: center; gap: 12px; }
.range {
    -webkit-appearance: none;
    appearance: none;
    width: 176px;
    height: 4px;
    border-radius: 2px;
    background: var(--border);
    cursor: pointer;
}
.range::-webkit-slider-thumb {
    -webkit-appearance: none;
    appearance: none;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: var(--accent);
    border: 2px solid var(--surface, transparent);
    box-shadow: 0 1px 3px rgba(0, 0, 0, .3);
}
.range:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; }
.range-value {
    min-width: 46px;
    text-align: right;
    font-variant-numeric: tabular-nums;
    color: var(--text-secondary);
    font-size: .92em;
}

/* 路径：单行尾省略，全文走 title */
.path {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    padding: 6px 10px;
    border-radius: var(--r-sm);
    background: var(--hover);
    font-size: .88em;
    color: var(--text-secondary);
}

@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
        transition-duration: .01ms !important;
        animation-duration: .01ms !important;
    }
    .row:hover, .action:not(:disabled):active { transform: none; }
    .switch:not(:disabled):active::after { transform: none; }
    .switch[aria-checked="true"]:not(:disabled):active::after {
        transform: translateX(calc(var(--switch-w) - var(--switch-h)));
    }
}
"""

SCRIPT = """
const state = { sections: [], values: {} };
let bridge = null;

function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
}
// 原生 placeholder 在 Servo 聚焦时会变成整行选中态并盖住 caret，换成叠层提示。
function enhanceHint(input) {
    const text = input.getAttribute('placeholder');
    if (!text || input.dataset.hintReady === '1') return;
    input.dataset.hintReady = '1';
    const wrap = el('span', 'hint-wrap');
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    const hint = el('span', 'field-hint' + (input.classList.contains('mono') ? ' mono' : ''), text);
    input.removeAttribute('placeholder');
    wrap.appendChild(hint);
    input.__syncHint = () => { hint.style.display = input.value ? 'none' : ''; };
    for (const evt of ['input', 'change', 'blur', 'focus']) input.addEventListener(evt, input.__syncHint);
    input.__syncHint();
}
function enhanceHints(root) {
    for (const input of (root || document).querySelectorAll('input[placeholder]')) enhanceHint(input);
}

// 搜索词高亮：把命中片段包进 <mark>，其余保持纯文本
function highlightInto(node, text, query) {
    node.textContent = '';
    const q = (query || '').trim();
    if (!q) {
        node.textContent = text;
        return;
    }
    const lower = text.toLowerCase();
    const lq = q.toLowerCase();
    let pos = 0;
    let found = false;
    while (pos <= text.length) {
        const idx = lower.indexOf(lq, pos);
        if (idx < 0) {
            if (pos < text.length) node.appendChild(document.createTextNode(text.slice(pos)));
            break;
        }
        if (idx > pos) node.appendChild(document.createTextNode(text.slice(pos, idx)));
        const mark = document.createElement('mark');
        mark.className = 'hl';
        mark.textContent = text.slice(idx, idx + q.length);
        node.appendChild(mark);
        pos = idx + q.length;
        found = true;
    }
    if (!found) node.textContent = text;
}

// 对已渲染的 HTML（技能详情）做文本节点级高亮，不破坏标签结构
function highlightTextNodes(root, query) {
    const q = (query || '').trim();
    if (!q) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    const lq = q.toLowerCase();
    for (const node of nodes) {
        const text = node.nodeValue || '';
        const lower = text.toLowerCase();
        let idx = lower.indexOf(lq);
        if (idx < 0) continue;
        const frag = document.createDocumentFragment();
        let pos = 0;
        while (idx >= 0) {
            if (idx > pos) frag.appendChild(document.createTextNode(text.slice(pos, idx)));
            const mark = document.createElement('mark');
            mark.className = 'hl';
            mark.textContent = text.slice(idx, idx + q.length);
            frag.appendChild(mark);
            pos = idx + q.length;
            idx = lower.indexOf(lq, pos);
        }
        if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
        node.parentNode.replaceChild(frag, node);
    }
}

// Servo 缺少 text-overflow。每轮先统一写入候选文字，再集中量宽，
// 避免每一行的每一次二分都触发一次整页排版。
// 大批量长标题在同一个测量画布上先估出截断点。每个候选都写回真实
// 控件复核，字体替换、字号取整或画布不可用时仍由实际布局决定。
let fitContext;
function estimateFit(entries) {
    if (entries.length < 8 && !entries.some(e => e.refit)) return;
    if (fitContext === undefined) {
        try { fitContext = document.createElement('canvas').getContext('2d'); }
        catch (_) { fitContext = null; }
    }
    if (!fitContext) return;
    let font;
    for (const e of entries) {
        const width = e.node.clientWidth;
        if (!width) continue;
        const original = e.node.textContent === e.shown;
        if (original && e.node.scrollWidth <= width + 1) continue;
        const style = getComputedStyle(e.node);
        if (!style.font || style.whiteSpace !== 'nowrap' || !['normal','0px'].includes(style.letterSpacing) ||
            !['normal','0px'].includes(style.wordSpacing) || style.textTransform !== 'none') continue;
        if (font !== style.font) fitContext.font = font = style.font;
        // 宽度变化时先在画布上试排，避免先把已省略的文字全部展开、再缩回原样。
        const natural = fitContext.measureText(e.shown.slice(0, 480)).width;
        if (!original && natural <= width + 1) continue;
        e.chars = Array.from(e.shown.slice(0, 480)).slice(0, 240);
        let lo = 0, hi = e.chars.length;
        // 二分中已经测得当前前缀和更长前缀的界限。只在这个宽度区间内复用结果。
        // 末尾字形可能比省略号窄。完整标题一旦能放下，必须先尝试恢复原文。
        let minWidth = 0, nextWidth = natural - 1;
        while (lo < hi) {
            const mid = Math.ceil((lo + hi) / 2);
            const text = e.chars.slice(0, mid).join('').trimEnd() + '…';
            const measured = fitContext.measureText(text).width;
            if (measured <= width) {
                lo = mid;
                minWidth = Math.max(minWidth, measured);
            } else {
                hi = mid - 1;
                nextWidth = Math.min(nextWidth, measured);
            }
        }
        if (lo && lo < e.chars.length) e.range = {minWidth, nextWidth};
        e.estimate = e.chars.slice(0, lo).join('').trimEnd() + '…';
    }
}
// 切换深浅色时复用布局和高亮。被筛掉的行在下次显示时再检查字体。
function fitStyle(node) {
    const s = getComputedStyle(node);
    return [s.font || [s.fontFamily,s.fontSize,s.fontStyle,s.fontWeight,s.fontStretch].join('/'), s.fontVariantNumeric, s.fontFeatureSettings, s.fontVariationSettings,
        s.letterSpacing, s.wordSpacing, s.textTransform, s.whiteSpace, s.paddingLeft, s.paddingRight].join('|');
}
let fitRevision = 0;
function fitAll(root, force = false) {
    if (!root) return;
    // 主题与字号切换时，不在当前筛选结果中的行也必须在下次显示时重新测宽。
    if (force) fitRevision++;
    const entries = [];
    const highlights = [];
    for (const node of root.querySelectorAll('[data-fit]')) {
        const full = node.getAttribute('data-full') || node.textContent || '';
        const query = (node.getAttribute('data-query') || '').trim();
        const previous = node.__lastFit;
        const width = node.clientWidth;
        const sameText = !force && previous && previous.full === full && previous.text === node.textContent;
        const refit = sameText && previous.width !== width;
        const range = previous?.range;
        // 画布只给出候选。字体、内边距变化或真实排版溢出时仍重新测量。
        const reuse = sameText && (!refit || (range && width >= range.minWidth &&
            width < range.nextWidth && node.scrollWidth <= width + 1)) &&
            ((!refit && previous.revision === fitRevision) || previous.style === fitStyle(node));
        if (reuse) {
            previous.revision = fitRevision;
            previous.width = width;
        }
        if (reuse && previous.query === query) continue;
        const index = query ? full.toLowerCase().indexOf(query.toLowerCase()) : -1;
        // 搜索结果保留命中前的上下文，不能从一个代理对的中间开始。
        let start = index > 36 ? index - 12 : 0;
        if (start && full.charCodeAt(start) >= 0xDC00 && full.charCodeAt(start) <= 0xDFFF) start--;
        if (reuse && previous.start === start) {
            highlights.push({node, previous, query});
            continue;
        }
        const shown = start ? '…' + full.slice(start) : full;
        entries.push({node, full, query, shown, start, refit});
    }
    // 同一段省略文字只需更新匹配颜色。先读完所有宽度，再统一写入。
    estimateFit(entries);
    for (const {node, previous, query} of highlights) {
        highlightInto(node, previous.text, query);
        previous.query = query;
    }
    for (const {node, full, shown, estimate} of entries) {
        if (!node.hasAttribute('data-full')) node.setAttribute('data-full', full);
        const text = estimate ?? shown;
        if (node.childElementCount || node.textContent !== text) node.textContent = text;
    }
    const overflowing = entries.filter(({node}) => node.clientWidth && node.scrollWidth > node.clientWidth + 1);
    // 按 Unicode 码点切，避免省略号前留下半个 emoji。
    for (const e of overflowing) {
        e.chars ??= Array.from(e.shown.slice(0, 480)).slice(0, 240);
        e.low = 0;
        e.high = e.chars.length;
    }
    let pending = overflowing;
    while (pending.length) {
        for (const e of pending) {
            e.mid = Math.ceil((e.low + e.high) / 2);
            e.node.textContent = e.chars.slice(0, e.mid).join('').trimEnd() + '…';
        }
        pending = pending.filter(e => {
            if (e.node.scrollWidth <= e.node.clientWidth + 1) {
                e.low = e.mid;
            } else {
                e.high = Math.max(0, e.mid - 1);
            }
            return e.low < e.high;
        });
    }
    for (const e of overflowing) {
        if (e.low !== e.mid) e.node.textContent = e.chars.slice(0, e.low).join('').trimEnd() + '…';
    }
    for (const {node, query} of entries) {
        if (query) highlightInto(node, node.textContent, query);
    }
    // 高度回报、折叠和父级布局会重复触发 ResizeObserver。只重测宽度或内容变化的项。
    for (const {node, full, query, start, range, estimate} of entries) {
        const text = node.textContent;
        node.__lastFit = {full, query, start, revision:fitRevision, style:fitStyle(node),
            width:node.clientWidth, text, range: text === estimate ? range : null};
    }
}

// 外层 QScrollArea.viewport 真正可见的上下边界（getBoundingClientRect 文档坐标，CSS px）。
// SettingsWebPage 把 ServoView 撑成整页高度，window.innerHeight 是几千像素的整页高，
// 不等于屏幕一屏高；下拉朝向与限高必须按外层真正可见区间判断。
let __menuSpaceCache = null;
const __menuOpenRepositioners = new Set();
let __activeDropdownCloser = null;
window.__setMenuSpace = function (s) {
    if (s && typeof s.top === 'number' && typeof s.bottom === 'number' && s.bottom > s.top) {
        __menuSpaceCache = { top: s.top, bottom: s.bottom, ih: window.innerHeight };
    } else {
        __menuSpaceCache = null;
    }
    __menuOpenRepositioners.forEach(fn => fn());
};

function menuVisibleBounds(onUpdate, customBridge, clipEl) {
    const b = customBridge || (typeof bridge !== 'undefined' ? bridge : null);
    if (b && typeof b.menuSpace === 'function') {
        let settled = false;
        b.menuSpace(window.innerHeight, function (raw) {
            try {
                const s = typeof raw === 'string' ? JSON.parse(raw) : raw;
                if (s && typeof s.top === 'number' && s.bottom > s.top) {
                    __menuSpaceCache = { top: s.top, bottom: s.bottom, ih: window.innerHeight };
                    if (!settled && onUpdate) {
                        const bds = menuVisibleBounds(null, customBridge, clipEl);
                        onUpdate(bds);
                    }
                }
            } catch (e) { /* 回调解析失败时保留默认定位 */ }
            settled = true;
        });
    }
    let top = 0;
    let bottom = window.innerHeight;
    if (__menuSpaceCache && Math.abs(__menuSpaceCache.ih - window.innerHeight) <= 12) {
        top = __menuSpaceCache.top;
        bottom = __menuSpaceCache.bottom;
    }
    if (clipEl) {
        const c = clipEl.getBoundingClientRect();
        top = Math.max(top, c.top);
        bottom = Math.min(bottom, c.bottom);
    }
    return { top, bottom };
}

// 把菜单放到外层可视容器内空间够的一侧，并按该侧剩余高度限高。
// 返回 { reposition(), cleanup() }，关闭时清理监听。
window.placeMenuInVisibleSpace = function placeMenuInVisibleSpace(anchor, menu, opts) {
    opts = opts || {};
    const limit = opts.maxHeight || 280;
    const gap = typeof opts.gap === 'number' ? opts.gap : 6;
    const apply = (boundsArg) => {
        if (!menu || menu.hidden || !anchor.isConnected) return;
        menu.classList.remove('up', 'down');
        const rect = anchor.getBoundingClientRect();
        const bds = boundsArg || menuVisibleBounds(apply, opts.bridge || null, opts.clipEl || null);
        const bTop = bds.top;
        const bBot = bds.bottom;
        const above = rect.top - bTop - gap;
        const below = bBot - rect.bottom - gap;
        const naturalH = menu.scrollHeight || menu.offsetHeight || Math.min(limit, 220);
        const need = Math.min(limit, naturalH);
        const up = below < need && (above >= need || above > below);
        const host = menu.offsetParent || menu.parentElement;
        const hostRect = host ? host.getBoundingClientRect() : { bottom: 0, top: 0 };
        if (opts.alignToAnchor && host) {
            const right = Math.min(window.innerWidth - 8, Math.max(menu.offsetWidth + 8, rect.right));
            menu.style.right = Math.round(hostRect.right - right) + 'px';
        }
        let height = Math.max(64, Math.min(limit, up ? above : below));
        // 长列表按完整行打开，给两侧各留 5px 内边距和 1px 边框。
        if (opts.itemHeight && height >= opts.itemHeight + 12) {
            height = 12 + Math.floor((height - 12) / opts.itemHeight) * opts.itemHeight;
        }
        menu.style.maxHeight = height + 'px';
        if (up) {
            menu.style.top = 'auto';
            menu.style.bottom = Math.round((host ? hostRect.bottom : rect.top) - rect.top + gap) + 'px';
        } else {
            menu.style.bottom = 'auto';
            menu.style.top = Math.round((host ? rect.top - hostRect.top : 0) + rect.height + gap) + 'px';
        }
        menu.setAttribute('data-place', up ? 'up' : 'down');
    };
    apply();
    __menuOpenRepositioners.add(apply);
    return {
        reposition: apply,
        cleanup: () => { __menuOpenRepositioners.delete(apply); },
    };
};

function makeSwitch(row, value, labelId) {
    const box = el('button', 'switch');
    box.type = 'button';
    box.dataset.key = row.key;
    box.setAttribute('role', 'switch');
    box.disabled = !!row.disabled;
    box.setAttribute('aria-checked', value ? 'true' : 'false');
    box.setAttribute('aria-labelledby', labelId);
    box.addEventListener('click', () => {
        const next = box.getAttribute('aria-checked') !== 'true';
        box.setAttribute('aria-checked', next ? 'true' : 'false');
        state.values[row.key] = next;
        bridge && bridge.setValue(row.key, next ? 'true' : 'false');
    });
    return box;
}

function makeSelect(row, value, labelId, actionButton = null) {
    const options = row.options || [];
    const wrap = el('div', 'dropdown');
    wrap.dataset.key = row.key;

    const btn = el('button', 'select');
    btn.type = 'button';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-labelledby', labelId);
    const menu = el('ul', 'menu choices');
    menu.setAttribute('role', 'listbox');
    menu.setAttribute('aria-labelledby', labelId);
    menu.hidden = true;

    // 字体菜单的每一项会加载不同的字体。只为当前视口及相邻行创建 DOM，
    // 保留完整的滚动范围和键盘序号。短菜单仍按内容自然撑宽。
    const windowed = options.length > 48;
    if (windowed) menu.classList.add('long-options');
    const items = new Map();
    let selected = -1, step = 0;
    function setValue(next) {
        if (actionButton) actionButton.disabled = next === row.button.disabledValue;
        const previous = items.get(selected);
        selected = options.findIndex(opt => opt.value === next);
        const opt = options[selected] || options[0];
        if (opt) {
            btn.title = btn.textContent = opt.label;
            if (row.font) btn.style.fontFamily = opt.value ? JSON.stringify(opt.value) : '';
        }
        if (previous) previous.setAttribute('aria-selected', 'false');
        if (items.has(selected)) items.get(selected).setAttribute('aria-selected', 'true');
    }
    wrap.__setSelection = setValue;
    setValue(value);

    function mount(idx) {
        if (items.has(idx)) return items.get(idx);
        const opt = options[idx];
        const li = el('li', row.font ? 'font-item' : null, opt.label);
        if (row.font && opt.value) li.style.fontFamily = JSON.stringify(opt.value);
        li.title = opt.label;
        li.setAttribute('role', 'option');
        li.setAttribute('aria-setsize', options.length);
        li.setAttribute('aria-posinset', idx + 1);
        li.dataset.value = opt.value;
        li.setAttribute('aria-selected', String(idx === selected));
        li.tabIndex = -1;
        if (windowed) li.style.top = (5 + idx * step) + 'px';
        li.addEventListener('click', () => pick(opt));
        li.addEventListener('keydown', (e) => {
            if (e.isComposing) return;
            let target;
            switch (e.key) {
                case 'ArrowDown': target = (idx + 1) % options.length; break;
                case 'ArrowUp': target = (idx + options.length - 1) % options.length; break;
                case 'Home': target = 0; break;
                case 'End': target = options.length - 1; break;
                case 'PageDown':
                case 'PageUp': {
                    const page = Math.max(1, Math.floor((menu.clientHeight - 10) / li.offsetHeight));
                    target = Math.max(0, Math.min(options.length - 1, idx + (e.key === 'PageDown' ? page : -page)));
                    break;
                }
                case 'Enter':
                case ' ': e.preventDefault(); pick(opt); return;
                case 'Escape': e.preventDefault(); close(true); return;
                case 'Tab': close(true); return;
                default: return;
            }
            e.preventDefault();
            focusItem(target);
        });
        menu.appendChild(li);
        items.set(idx, li);
        return li;
    }

    function mountVisible() {
        if (menu.hidden || !windowed) return;
        const top = menu.scrollTop;
        const first = Math.max(0, Math.floor(top / step) - 3);
        const end = Math.min(options.length, Math.ceil((top + menu.clientHeight) / step) + 3);
        for (const [i, li] of items) {
            if ((i < first || i >= end) && li !== document.activeElement) {
                li.remove();
                items.delete(i);
            }
        }
        for (let i = first; i < end; i++) mount(i);
    }
    if (windowed) menu.addEventListener('scroll', mountVisible);

    function focusItem(idx, opening = false) {
        if (!options.length) return;
        const li = mount(idx);
        const y = windowed ? idx * step : li.offsetTop - 5;
        const height = menu.clientHeight - 10;
        const bottom = y + (step || li.offsetHeight);
        if (opening) {
            const centered = bottom <= height ? 0 : (y + bottom - height) / 2;
            menu.scrollTop = step ? Math.round(centered / step) * step : Math.round(centered);
        } else if (y < menu.scrollTop) menu.scrollTop = y;
        else if (bottom > menu.scrollTop + height) menu.scrollTop = bottom - height;
        li.focus({preventScroll:true});
        mountVisible();
    }

    function pick(opt) {
        state.values[row.key] = opt.value;
        setValue(opt.value);
        close(true);
        if (row.local) {
            // 本地状态（排序这类不落配置的选项）：派发事件由调用方消费
            wrap.dispatchEvent(new CustomEvent('pick', { detail: opt.value }));
        } else {
            bridge && bridge.setValue(row.key, opt.value);
        }
    }

    let placement = null;
    function open() {
        if (!menu.hidden || !options.length) return;
        // 菜单是绝对定位，超出外层 QScrollArea 可视区会被裁；按外层可见空间定向与限高。
        // Servo 刚去掉 hidden 时 offsetHeight 可能尚未更新，用兜底高度估算。
        if (__activeDropdownCloser && __activeDropdownCloser !== close) {
            const prev = __activeDropdownCloser;
            __activeDropdownCloser = null;
            prev(false);
        }
        __activeDropdownCloser = close;
        if (windowed) {
            const height = Math.max(32, Math.ceil((parseFloat(getComputedStyle(menu).fontSize) || 14) * 1.6) + 10);
            if (step !== height) {
                step = height;
                menu.style.setProperty('--option-h', step + 'px');
                menu.style.setProperty('--options-height', options.length * step + 'px');
                for (const [i, li] of items) li.style.top = (5 + i * step) + 'px';
            }
        } else if (!items.size) {
            for (let i = 0; i < options.length; i++) mount(i);
        }
        menu.hidden = false;
        placement = placeMenuInVisibleSpace(btn, menu, { maxHeight: 280, alignToAnchor: true, itemHeight: step });
        btn.setAttribute('aria-expanded', 'true');
        focusItem(Math.max(0, selected), true);
        document.addEventListener('mousedown', onDocDown, true);
        bridge && bridge.setMenuOpen(true);
    }

    function close(refocus) {
        if (placement) { placement.cleanup(); placement = null; }
        if (!menu.hidden && __activeDropdownCloser === close) __activeDropdownCloser = null;
        if (menu.hidden) return;
        menu.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        document.removeEventListener('mousedown', onDocDown, true);
        bridge && bridge.setMenuOpen(false);
        if (refocus) btn.focus();
    }

    function onDocDown(e) {
        // 原生滚动条不在 DOM 树里，e.target 会落到 document 上；只按 contains
        // 判断会把「点滚动条」当成点外面，菜单当场关掉。补一层矩形命中。
        if (wrap.contains(e.target)) return;
        const rect = menu.getBoundingClientRect();
        const inside =
            e.clientX >= rect.left && e.clientX <= rect.right &&
            e.clientY >= rect.top && e.clientY <= rect.bottom;
        if (!inside) close(false);
    }

    btn.addEventListener('click', () => {
        if (menu.hidden) open();
        else close(true);
    });
    btn.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            open();
        }
    });

    wrap.appendChild(btn);
    wrap.appendChild(menu);
    return wrap;
}

// 大量选项只占一个 Tab 停靠点。方向键先浏览，确认才写配置，避免连按时重载多个主题。
function bindChoiceKeys(group, items) {
    if (!items.length) return;
    const choices = new Map(items.map(item => [item.dataset.value, item]));
    let selected = null, stop = null;
    // 方向键只移动焦点。Tab 从当前位置离开整组，再次进入时回到已提交的选项。
    function tabStop(item) {
        if (stop === item) return;
        if (stop) stop.tabIndex = -1;
        stop = item;
        stop.tabIndex = 0;
    }
    function sync(value) {
        const next = choices.get(String(value));
        if (selected === next) return;
        if (selected) selected.setAttribute('aria-checked', 'false');
        selected = next;
        if (next) next.setAttribute('aria-checked', 'true');
        tabStop(next || items[0]);
    }
    for (const it of items) it.tabIndex = -1;
    group.__selectChoice = sync;
    sync(state.values[group.dataset.key]);
    group.addEventListener('focusout', e => {
        if (!group.contains(e.relatedTarget)) tabStop(selected || items[0]);
    });
    group.addEventListener('keydown', e => {
        if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
        const index = items.indexOf(e.target);
        if (index < 0) return;
        let target;
        switch (e.key) {
            case 'Home': target = 0; break;
            case 'End': target = items.length - 1; break;
            case 'ArrowLeft': target = index - 1; break;
            case 'ArrowRight': target = index + 1; break;
            case 'ArrowUp':
            case 'ArrowDown': {
                let step = 1;
                if (group.classList.contains('swatch-grid')) {
                    const top = items[0].offsetTop;
                    while (step < items.length && items[step].offsetTop === top) step++;
                }
                target = index + (e.key === 'ArrowUp' ? -step : step);
                break;
            }
            case ' ':
            case 'Enter':
                e.preventDefault();
                if (!e.repeat) e.target.click();
                return;
            default: return;
        }
        e.preventDefault();
        const item = items[Math.max(0, Math.min(target, items.length - 1))];
        item.focus();
        tabStop(item);
    });
}

function makeRadioGroup(row, labelId) {
    const group = el('div', 'radio-group');
    group.dataset.key = row.key;
    group.setAttribute('role', 'radiogroup');
    group.setAttribute('aria-labelledby', labelId);
    const current = state.values[row.key];

    const items = [];
    const select = (value) => {
        if (value === state.values[row.key]) return;
        state.values[row.key] = value;
        group.__selectChoice(value);
        reportHeight();
        bridge && bridge.setValue(row.key, value);
    };

    for (const opt of row.options || []) {
        const item = el('div', 'radio');
        item.dataset.value = opt.value;
        item.setAttribute('role', 'radio');
        item.setAttribute('aria-checked', opt.value === current ? 'true' : 'false');
        item.appendChild(el('span', 'radio-dot'));

        const body = el('div', 'radio-body');
        body.appendChild(el('div', 'radio-title', opt.title || ''));
        if (opt.desc) body.appendChild(el('div', 'radio-desc', opt.desc));

        if (opt.input) {
            const field = el('div', 'field');
            const input = el('input', 'input');
            input.type = 'text';
            input.spellcheck = false;
            input.placeholder = opt.input.placeholder || '';
            input.value = state.values[opt.input.key] || '';
            input.dataset.key = opt.input.key;
            const commit = () => bridge && bridge.setValue(opt.input.key, input.value.trim());
            input.addEventListener('change', commit);
            input.addEventListener('blur', commit);
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
            });
            field.appendChild(input);
            if (opt.input.button) {
                const b = el('button', 'action small', opt.input.button.label);
                b.type = 'button';
                b.dataset.action = opt.input.button.action;
                b.addEventListener('click', () => bridge && bridge.invoke(opt.input.button.action));
                field.appendChild(b);
            }
            body.appendChild(field);
        }
        item.appendChild(body);

        item.addEventListener('click', (e) => {
            if (e.target.closest('input, button')) return;
            if (opt.value !== state.values[row.key]) select(opt.value);
        });
        items.push(item);
        group.appendChild(item);
    }
    bindChoiceKeys(group, items);
    return group;
}

function makeSegmented(row, labelId) {
    const box = el('div', 'segmented');
    box.dataset.key = row.key;
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-labelledby', labelId);
    const current = state.values[row.key];
    const items = [];
    for (const opt of row.options || []) {
        const btn = el('button', null, opt.label);
        btn.type = 'button';
        btn.dataset.value = opt.value;
        btn.setAttribute('role', 'radio');
        btn.setAttribute('aria-checked', opt.value === current ? 'true' : 'false');
        btn.addEventListener('click', () => {
            if (opt.value === state.values[row.key]) return;
            state.values[row.key] = opt.value;
            box.__selectChoice(opt.value);
            bridge && bridge.setValue(row.key, opt.value);
        });
        items.push(btn);
        box.appendChild(btn);
    }
    bindChoiceKeys(box, items);
    return box;
}

const SWATCH_MARKS = {
    video: { label: '动态背景', icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>' },
    music: { label: '自带音乐', icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg>' },
};

function makeSwatchGroup(row, labelId) {
    const grid = el('div', 'swatch-grid');
    grid.dataset.key = row.key;
    grid.setAttribute('role', 'radiogroup');
    grid.setAttribute('aria-labelledby', labelId);
    const current = state.values[row.key];
    const items = [];
    const select = (value) => {
        if (value === state.values[row.key]) return;
        state.values[row.key] = value;
        grid.__selectChoice(value);
        bridge && bridge.setValue(row.key, value);
    };
    for (const opt of row.options || []) {
        const btn = el('button', 'swatch');
        btn.type = 'button';
        btn.dataset.value = opt.value;
        btn.setAttribute('role', 'radio');
        btn.setAttribute('aria-checked', opt.value === current ? 'true' : 'false');
        const preview = el('span', 'swatch-preview');
        if (opt.bg) preview.style.background = opt.bg;
        if (opt.image) {
            const image = el('img', 'swatch-image');
            image.src = opt.image;
            image.alt = '';
            image.setAttribute('aria-hidden', 'true');
            preview.appendChild(image);
        }
        for (const color of opt.dots || []) {
            const dot = el('span', 'swatch-dot');
            dot.style.background = color;
            preview.appendChild(dot);
        }
        for (const badge of opt.badges || []) {
            const meta = SWATCH_MARKS[badge] || { label: badge, icon: '' };
            const mark = el('span', 'swatch-mark swatch-mark-' + badge);
            mark.title = meta.label;
            mark.setAttribute('aria-label', meta.label);
            mark.innerHTML = meta.icon;
            preview.appendChild(mark);
        }
        btn.appendChild(preview);
        const label = el('span', 'swatch-label', opt.label || opt.value);
        label.title = opt.label || opt.value;
        btn.appendChild(label);
        btn.title = opt.label || opt.value;
        btn.addEventListener('click', () => select(opt.value));
        items.push(btn);
        grid.appendChild(btn);
    }
    bindChoiceKeys(grid, items);
    return grid;
}

function makeRange(row, value, labelId) {
    const box = el('div', 'range-row');
    const input = el('input', 'range');
    input.type = 'range';
    input.min = row.min;
    input.max = row.max;
    input.step = row.step || 1;
    input.value = value;
    input.dataset.key = row.key;
    input.setAttribute('aria-labelledby', labelId);
    const fmt = (v) => (row.base != null ? row.base + Number(v) + (row.unit || '') : String(v));
    const out = el('span', 'range-value', fmt(value));
    input.addEventListener('input', () => { out.textContent = fmt(input.value); });
    input.addEventListener('change', () => {
        state.values[row.key] = input.value;
        bridge && bridge.setValue(row.key, String(input.value));
    });
    box.appendChild(input);
    box.appendChild(out);
    return box;
}

function makeBadge(row) {
    const wrap = el('div', 'badge-row');
    wrap.dataset.row = row.key || '';
    wrap.appendChild(el('span', 'badge-label', row.label || ''));
    const badge = el('span', 'badge badge-' + (row.tone || 'off'), row.text || '');
    badge.dataset.badge = row.key || '';
    wrap.appendChild(badge);
    return wrap;
}

// 页面渲染器注册表：各页模块自注册，makeRow 按 type 分发
const PAGE_RENDERERS = {};
function registerPage(type, fn) { PAGE_RENDERERS[type] = fn; }
function makeEntries(row, labelId) {
    const box = el('div', 'entries');
    box.dataset.key = row.key;

    const commit = (list) => {
        state.values[row.key] = list;
        bridge && bridge.setValue(row.key, JSON.stringify(list));
        render();
    };

    const list = Array.isArray(state.values[row.key]) ? state.values[row.key].slice() : [];
    if (!list.length) {
        box.appendChild(el('div', 'entry-empty', row.empty || '暂无条目'));
    }
    list.forEach((value, index) => {
        const line = el('div', 'entry');
        const text = el('span', 'entry-text', value);
        text.title = value;
        line.appendChild(text);
        const del = el('button', 'entry-del', '删除');
        del.type = 'button';
        del.setAttribute('aria-label', '删除 ' + value);
        del.addEventListener('click', () => {
            const next = list.slice();
            next.splice(index, 1);
            commit(next);
        });
        line.appendChild(del);
        box.appendChild(line);
    });

    const field = el('div', 'field');
    const input = el('input', 'input');
    input.type = 'text';
    input.spellcheck = false;
    input.placeholder = row.placeholder || '输入后回车添加';
    input.setAttribute('aria-labelledby', labelId);
    const add = () => {
        const value = input.value.trim();
        if (!value || list.includes(value)) return;
        const next = list.slice();
        next.push(value);
        commit(next);
    };
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); add(); }
    });
    const btn = el('button', 'action small', '添加');
    btn.type = 'button';
    btn.addEventListener('click', add);
    field.appendChild(input);
    field.appendChild(btn);
    box.appendChild(field);
    return box;
}

function makeNumber(row, value, labelId) {
    const box = el('div', 'number');
    const input = el('input');
    input.type = 'number';
    input.dataset.key = row.key;
    input.min = row.min != null ? row.min : 0;
    input.max = row.max != null ? row.max : 999999;
    input.step = row.step || 1;
    input.value = value != null ? value : (row.min || 0);
    input.setAttribute('aria-labelledby', labelId);
    const commit = () => {
        state.values[row.key] = input.value;
        bridge && bridge.setValue(row.key, String(input.value));
    };
    input.addEventListener('change', commit);
    input.addEventListener('blur', commit);
    box.appendChild(input);
    if (row.unit) box.appendChild(el('span', 'number-unit', row.unit));
    return box;
}

function makeList(row, labelId) {
    const box = el('div', 'list');
    box.dataset.key = row.key;
    const items = [];
    for (const [index, item] of (row.items || []).entries()) {
        const line = el('div', 'list-item');
        line.dataset.value = item.key;
        line.dataset.playing = item.playing ? 'true' : 'false';
        const checked = !!state.values[item.key];
        line.appendChild(el('span', 'list-mark'));
        line.appendChild(el('span', 'list-index', String(index + 1).padStart(2, '0')));
        const name = el('span', 'list-name', item.label || '');
        name.title = item.detail || item.label || '';
        line.appendChild(name);
        if (item.badge) {
            line.appendChild(
                el('span', 'list-badge list-badge-' + (item.tone || 'off'), item.badge)
            );
        }
        if (item.actions && item.actions.length) {
            const group = el('div', 'list-actions');
            for (const act of item.actions) {
                const btn = el('button', act.danger ? 'action small danger' : 'action small', act.label);
                btn.type = 'button';
                btn.addEventListener('click', () => bridge && bridge.invoke(act.action));
                group.appendChild(btn);
            }
            line.appendChild(group);
        } else if (item.switch !== false) {
            line.appendChild(makeSwitch({ key: item.key }, checked, labelId));
        }
        items.push(line);
        box.appendChild(line);
    }
    return box;
}

function makeTicks(row, value, labelId) {
    const box = el('div', 'ticks');
    box.dataset.key = row.key;
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-labelledby', labelId);
    const items = [];
    for (let v = row.min; v <= row.max; v += (row.step || 1)) {
        const btn = el('button', 'tick');
        btn.type = 'button';
        btn.dataset.value = String(v);
        btn.setAttribute('role', 'radio');
        btn.setAttribute('aria-checked', String(v) === String(value) ? 'true' : 'false');
        btn.setAttribute('aria-label', (row.base != null ? row.base + v : v) + (row.unit || ''));
        if (v < 0) btn.dataset.side = 'neg';
        const label = el('span', 'tick-label', v > 0 ? '+' + v : String(v));
        // 标签直接画出该档位的实际字号：预览即所得，不用挨个点过去看
        if (row.base != null) {
            const px = (row.base + v) * 0.82;
            label.style.fontSize = Math.max(8, Math.min(px, 20)).toFixed(1) + 'px';
        }
        btn.appendChild(label);
        btn.addEventListener('click', () => {
            if (String(state.values[row.key]) === String(v)) return;
            state.values[row.key] = String(v);
            box.__selectChoice(String(v));
            bridge && bridge.setValue(row.key, String(v));
        });
        items.push(btn);
        box.appendChild(btn);
    }
    bindChoiceKeys(box, items);
    return box;
}

function makeAction(row) {
    const btn = el('button', row.danger ? 'action danger' : 'action', row.label || '执行');
    btn.type = 'button';
    btn.addEventListener('click', () => {
        btn.disabled = true;
        bridge && bridge.invoke(row.action);
        setTimeout(() => { btn.disabled = false; }, 600);
    });
    return btn;
}

let rowSeq = 0;

function makeRow(row) {
    if (PAGE_RENDERERS[row.type]) return PAGE_RENDERERS[row.type](row);
    const titleId = 'row-t-' + (++rowSeq);
    const title = el('div', 'row-title', row.title || '');
    title.id = titleId;

    if (row.type === 'path') {
        // 堆叠：标题与按钮一行，描述、路径各占整行
        const wrap = el('div', 'row stacked');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        const ctrl = el('div', 'row-control');
        for (const btn of row.buttons || []) {
            const b = el('button', 'action small', btn.label);
            b.type = 'button';
            b.addEventListener('click', () => bridge && bridge.invoke(btn.action));
            ctrl.appendChild(b);
        }
        head.appendChild(ctrl);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        const value = state.values[row.key] || '';
        const path = el('div', 'path', value);
        path.dataset.key = row.key;
        path.title = value;
        wrap.appendChild(path);
        return wrap;
    }

    if (row.type === 'swatch') {
        const wrap = el('div', 'row stacked plain');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeSwatchGroup(row, titleId));
        return wrap;
    }








    if (row.type === 'entries') {
        const wrap = el('div', 'row stacked');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeEntries(row, titleId));
        return wrap;
    }

    if (row.type === 'badge') {
        return makeBadge(row);
    }

    if (row.type === 'status') {
        const wrap = el('div', 'row stacked plain');
        const node = el('div', row.mono ? 'status mono' : 'status', state.values[row.key] || row.text || '');
        node.dataset.status = row.key || '';
        if (row.hideWhenEmpty) wrap.classList.add('optional-status');
        wrap.appendChild(node);
        wrap.dataset.row = row.key || '';
        return wrap;
    }

    if (row.type === 'list') {
        const wrap = el('div', 'row stacked plain');
        // 标题为空时不占位：列表紧跟上一个控件，避免多出一段空白
        if (row.title) {
            const head = el('div', 'row-head');
            const text = el('div', 'row-text');
            text.appendChild(title);
            head.appendChild(text);
            wrap.appendChild(head);
        }
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeList(row, titleId));
        return wrap;
    }

    if (row.type === 'ticks') {
        const wrap = el('div', 'row stacked plain');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeTicks(row, state.values[row.key], titleId));
        if (row.hint) wrap.appendChild(el('div', 'ticks-hint', row.hint));
        return wrap;
    }

    if (row.type === 'radio') {
        // 单选组自带标题与说明，整行垂直排布
        const wrap = el('div', 'row stacked plain');
        const head = el('div', 'row-head');
        const text = el('div', 'row-text');
        text.appendChild(title);
        head.appendChild(text);
        wrap.appendChild(head);
        if (row.desc) wrap.appendChild(el('div', 'row-desc', row.desc));
        wrap.appendChild(makeRadioGroup(row, titleId));
        return wrap;
    }

    const compact = row.type === 'switch' && !row.desc;
    const wrap = el('div', compact ? 'row row-compact' : 'row');
    if (row.key) wrap.dataset.row = row.key;
    const text = el('div', 'row-text');
    text.appendChild(title);
    if (row.desc) text.appendChild(el('div', 'row-desc', row.desc));
    wrap.appendChild(text);

    const ctrl = el('div', 'row-control');
    if (row.type === 'switch') ctrl.appendChild(makeSwitch(row, !!state.values[row.key], titleId));
    else if (row.type === 'select') {
        const button = row.button ? el('button', 'action small', row.button.label) : null;
        ctrl.appendChild(makeSelect(row, state.values[row.key], titleId, button));
        if (button) {
            button.type = 'button';
            button.dataset.action = row.button.action;
            button.addEventListener('click', () => bridge && bridge.invoke(row.button.action));
            ctrl.appendChild(button);
        }
    }
    else if (row.type === 'button') ctrl.appendChild(makeAction(row));
    else if (row.type === 'range') ctrl.appendChild(makeRange(row, state.values[row.key], titleId));
    else if (row.type === 'number') ctrl.appendChild(makeNumber(row, state.values[row.key], titleId));
    else if (row.type === 'segmented') ctrl.appendChild(makeSegmented(row, titleId));
    wrap.appendChild(ctrl);
    return wrap;
}

function render() {
    if (__activeDropdownCloser) __activeDropdownCloser(false);
    const root = document.getElementById('root');
    root.textContent = '';
    rowSeq = 0;
    insertSections(root, state.sections);
    enhanceHints(root);
    reportHeight();
}

let searchTimer, searchRow = null;
function clearSearchRow() {
    clearTimeout(searchTimer);
    searchRow?.classList.remove('search-target');
    searchRow = null;
}

function insertSections(root, sections, before = null) {
    // 整页或局部刷新后按配置键接续高亮，不延长原计时，也不再引用已移除的行。
    let restore = searchRow && !searchRow.isConnected ? searchRow.dataset.setting : null;
    for (const section of sections) {
        const sec = el('section', 'section');
        if (section.hero || (section.rows || []).some(r => r.type === 'plugins')) sec.classList.add('section-hero');
        if (section.pe) sec.classList.add('section-pe');
        const body = el('div', 'section-body');
        // 仅合并相邻设置行，路径说明、独立面板和自定义插件内容保留各自的间距。
        let previous = null;
        for (const row of section.rows) {
            const node = makeRow(row);
            if (row.key || row.action) node.dataset.setting = row.key || row.action;
            if (restore && node.dataset.setting === restore) {
                restore = null;
                searchRow = node;
                node.classList.add('search-target');
            }
            const grouped = node.classList.contains('row') && !node.classList.contains('plain');
            if (grouped && previous) {
                previous.classList.add('group-next');
                node.classList.add('group-prev');
            }
            previous = grouped ? node : null;
            body.appendChild(node);
        }

        if (section.collapsed) {
            // 长名单默认收起：标题就是开关，右侧带条数
            const toggle = el('button', 'section-toggle');
            toggle.type = 'button';
            const expanded = section.expanded === true;
            toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
            toggle.appendChild(el('h2', 'section-title', section.title || ''));
            if (section.count != null) {
                toggle.appendChild(el('span', 'section-count', String(section.count)));
            }
            toggle.appendChild(el('span', 'section-chevron'));
            body.hidden = !expanded;
            toggle.addEventListener('click', () => {
                const open = toggle.getAttribute('aria-expanded') === 'true';
                toggle.setAttribute('aria-expanded', open ? 'false' : 'true');
                body.hidden = open;
                reportHeight();
            });
            sec.appendChild(toggle);
        } else if (section.title) {
            sec.appendChild(el('h2', 'section-title', section.title));
        }
        if (section.desc) sec.appendChild(el('div', 'section-desc', section.desc));
        sec.appendChild(body);
        root.insertBefore(sec, before);
    }
    if (restore) clearSearchRow();
}

// 只替换变化的分区，保留其余控件、已解码的预览图和文档滚动位置。
window.__updateThemeSections = function (start, count, sections, values) {
    if (!state.sections.length) return;  // 首次握手会读取最新快照
    const root = document.getElementById('root');
    state.values = values;
    state.sections.splice(start, count, ...sections);
    const before = root.children[start + count] || null;
    for (let i = 0; i < count; i++) root.children[start].remove();
    insertSections(root, sections, before);
    window.__setValue('theme_mode', values.theme_mode, true);
    window.__setValue('theme_style', values.theme_style, true);
    reportHeight();
};

// 普通页面由 Qt 外层滚动，超长页面由浏览器内滚。定位不改变输入焦点。
window.__clearSettingSearch = clearSearchRow;
window.__revealSetting = function (key, inner) {
    const row = Array.from(document.querySelectorAll('[data-setting]')).find(n => n.dataset.setting === key);
    clearSearchRow();
    if (!row) return null;
    // 输入框可能被提示文字和多层折叠面板包裹。只展开导航容器，不改变业务开关。
    let expanded = false;
    for (let parent = row.parentElement; parent; parent = parent.parentElement) {
        if (parent.matches('details:not([open])')) {
            parent.open = true;
            expanded = true;
        } else if (parent.matches('.models-add-row[hidden]')) {
            parent.hidden = false;
            expanded = true;
        } else if (parent.matches('.section-body[hidden]')) {
            const toggle = parent.closest('section')?.querySelector('.section-toggle');
            if (toggle) {
                toggle.click();
                expanded = true;
            }
        }
    }
    if (expanded) reportHeight();
    row.classList.add('search-target');
    searchRow = row;
    searchTimer = setTimeout(clearSearchRow, 2400);
    const rect = row.getBoundingClientRect();
    const center = rect.top + rect.height / 2;
    if (inner) window.scrollBy(0, center - window.innerHeight / 2);
    return center / Math.max(1, document.getElementById('root').getBoundingClientRect().height);
};

// 内容高度回报：宿主据此 setFixedHeight，滚动交给外层 ScrollArea
let lastHeight = 0;
function reportHeight() {
    // 宿主暂停隐藏页时把视口缩到 1×1。此时测到的是逐字换行高度，
    // 写回 Qt 会让恢复首帧分配比正常大数倍的表面，还会改变滚动位置。
    if (!bridge || window.innerWidth <= 1) return;
    const h = Math.ceil(document.getElementById('root').getBoundingClientRect().height);
    if (h > 0 && h !== lastHeight) {
        lastHeight = h;
        bridge.reportHeight(h);
    }
}

// 宿主改变宽度后主动索取新高度：宽度变了但高度恰好与旧值相同时会被去重，
// 归零 lastHeight 保证这次上报一定能发出去。
window.__reportHeightNow = function () {
    lastHeight = 0;
    reportHeight();
};

window.connectSettings = function (transport) {
    if (bridge) return;
    new QWebChannel(transport, function (channel) {
        bridge = channel.objects.settings;
        bridge.state(function (raw) {
            try {
                const parsed = JSON.parse(raw);
                state.sections = parsed.sections || [];
                state.values = parsed.values || {};
            } catch (e) { return; }
            // 先失效旧高度，render 只需测量并上报一次。
            lastHeight = 0;
            render();
        });
    });
};
if (window.qt && qt.webChannelTransport) window.connectSettings(qt.webChannelTransport);
// 主题/字号变更：只改写变量，不重建文档（不闪、不重启管道）
window.__applyTheme = function (css, scheme) {
    const theme = document.getElementById('theme');
    const changed = theme.textContent !== css;
    const modeChanged = scheme && document.documentElement.getAttribute('data-scheme') !== scheme;
    if (changed) theme.textContent = css;
    if (modeChanged) {
        // 当前文档也要更新原生下拉框和滚动条的外观，避免沿用首次加载时的配色。
        document.documentElement.setAttribute('data-scheme', scheme);
        document.documentElement.style.colorScheme = scheme;
    }
    if (window.updatePersonal && state.values.profile) window.updatePersonal(state.values.profile);
    if (changed || modeChanged) fitRevision++;
    fitAll(document.getElementById('root'));
    reportHeight();
};
// 插件组件列表：懒加载的细项回填
window.__setStatus = function (key, text) {
    const node = document.querySelector('[data-status="' + key + '"]');
    if (node) node.textContent = text;
};
// 状态徽章：开关联动时改文案与色调
window.__setBadge = function (key, text, tone) {
    const badge = document.querySelector('[data-badge="' + key + '"]');
    if (!badge) return;
    badge.textContent = text;
    badge.className = 'badge badge-' + (tone || 'off');
};
// MCP 连接状态：按服务器名就地改徽章（3s 轮询，不重建列表）
window.__restoreScroll = function (y) {
    window.scrollTo(0, y || 0);
};
// 供应商默认项切换：只改行高亮与「默认」徽章，不重建列表
window.__setListPlaying = function (listKey, index) {
    const list = document.querySelector('[data-key="' + listKey + '"]');
    if (!list) return;
    const items = list.querySelectorAll('.list-item');
    for (let i = 0; i < items.length; i += 1) {
        items[i].dataset.playing = i === index ? 'true' : 'false';
    }
};
// 主题预览图异步解码完成后补图：同步 state 里的 option.image（后续 render 带上），
// 已渲染的色块就地补 <img>，不重建整页。
window.__setSwatchImage = function (key, value, image) {
    for (const sec of state.sections || []) {
        for (const row of sec.rows || []) {
            if (row.key !== key) continue;
            for (const opt of row.options || []) {
                if (opt.value === value) opt.image = image;
            }
        }
    }
    const grid = document.querySelector('.swatch-grid[data-key="' + key + '"]');
    if (!grid) return;
    const btn = Array.from(grid.querySelectorAll('.swatch')).find(b => b.dataset.value === value);
    if (!btn) return;
    const preview = btn.querySelector('.swatch-preview');
    if (!preview) return;
    let img = preview.querySelector('.swatch-image');
    if (!img) {
        img = el('img', 'swatch-image');
        img.alt = '';
        img.setAttribute('aria-hidden', 'true');
        preview.insertBefore(img, preview.firstChild);
    }
    img.src = image;  // 预览图绝对定位且容器等高，不触发整页测量。
};
window.__setRowDesc = function (key, desc) {
    const node = document.querySelector('[data-row="' + key + '"] .row-desc');
    if (node) {
        node.textContent = desc;
    }
};
// 动作按钮状态：长任务（连通性测试）期间禁用并改文案
window.__setActionState = function (action, busy, label) {
    const btn = document.querySelector('[data-action="' + action + '"]');
    if (!btn) return;
    btn.disabled = !!busy;
    if (label) btn.textContent = label;
};
window.__setValues = function (values) {
    for (const key of Object.keys(values || {})) window.__setValue(key, values[key], true);
    reportHeight();
};
// 权威值回推：配置写入失败/被回滚时，让界面跟着回到真实状态
window.__setValue = function (key, value, batch = false) {
    state.values[key] = value;
    const node = document.querySelector('[data-key="' + key + '"]');
    if (!node) return;
    if (node.classList.contains('switch')) {
        node.setAttribute('aria-checked', value ? 'true' : 'false');
        let parent = node.parentElement;
        while (parent && !parent.classList.contains('plugins')) parent = parent.parentElement;
        if (parent && parent.__refreshSummary) parent.__refreshSummary();
    } else if (node.classList.contains('dropdown')) {
        if (node.__setSelection) node.__setSelection(value);
    } else if (node.__selectChoice) {
        node.__selectChoice(value);
    } else if (node.tagName === 'INPUT' && node.type === 'number') {
        node.value = value;
    } else if (node.tagName === 'INPUT' && node.type === 'range') {
        node.value = value;
        node.dispatchEvent(new Event('input'));
    } else if (node.classList.contains('path')) {
        node.textContent = value || '';
        node.title = value || '';
    } else if (node.classList.contains('input')) {
        node.value = value || '';
        if (node.__syncHint) node.__syncHint();
    }
    if (!batch) reportHeight();
};
// 提示的显隐跟随 value，但有些分支直接改 value 不发事件（清空按钮等）：
// 点击落定后统一同步一次，避免提示与内容不一致。
let hintSyncPending = false;
document.addEventListener('click', () => {
    if (hintSyncPending || !document.querySelector('.hint-wrap')) return;
    hintSyncPending = true;
    setTimeout(() => {
        hintSyncPending = false;
        for (const input of document.querySelectorAll('input[data-hint-ready]')) {
            if (input.__syncHint) input.__syncHint();
        }
    }, 0);
}, true);
new MutationObserver((records) => {
    for (const record of records) {
        for (const node of record.addedNodes) {
            if (node.nodeType !== 1) continue;
            if (node.matches && node.matches('input[placeholder]')) enhanceHint(node);
            if (node.querySelectorAll) enhanceHints(node);
        }
    }
}).observe(document.getElementById('root'), { childList: true, subtree: true });
// 宽度变化后重新做文本省略（Servo 无 text-overflow，需按新宽度重算）
let refitTimer = null;
new ResizeObserver(() => {
    reportHeight();
    if (refitTimer) clearTimeout(refitTimer);
    if (window.innerWidth <= 1) return;
    refitTimer = setTimeout(() => fitAll(document.getElementById('root')), 120);
}).observe(document.getElementById('root'));
"""
