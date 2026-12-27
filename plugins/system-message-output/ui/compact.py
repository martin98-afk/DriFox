def grouped_runs(kinds, *, streaming):
    start = None
    for index, kind in enumerate(kinds):
        if kind in ('reasoning', 'tool', 'context_activity'):
            if start is None:
                start = index
        elif kind != 'blank' and start is not None:
            yield start, index, False
            start = None
    if start is not None:
        yield start, len(kinds), streaming


CSS = '''
.dfx-context-activity { color:var(--text-secondary); font-size:.88em; margin:0; padding:0 10px; }
.dfx-context-activity > summary { cursor:pointer; display:flex; align-items:center; gap:10px; min-height:32px; }
.dfx-context-activity > summary > span { width:16px; flex:none; text-align:center; color:var(--accent); }
.dfx-context-activity > summary::after { content:''; width:6px; height:6px; border:solid currentColor;
 border-width:0 1.5px 1.5px 0; transform:rotate(45deg); opacity:.72; }
.dfx-context-activity[open] > summary::after { transform:rotate(225deg); }
.dfx-context-activity > div { margin:2px 0 8px 26px; line-height:1.6; }
.dfx-context-activity > div.dfx-activity-doc { white-space:pre-wrap; overflow-wrap:anywhere; }
.dfx-context-activity[data-state=running] > summary { color:var(--accent); }
.dfx-context-activity[data-state=running] > summary > span {
 font-size:0; height:12px; background:repeating-linear-gradient(90deg,currentColor 0 2px,transparent 2px 4px);
 animation:dfx-context-pulse .9s ease-in-out infinite alternate; }
@keyframes dfx-context-pulse { from { opacity:.6; transform:scaleY(.4); } to { opacity:1; transform:scaleY(1); } }
@media(prefers-reduced-motion:reduce){.dfx-context-activity[data-state=running] > summary > span {animation:none;}}
.dfx-context-activity[data-state=fallback] > summary > span,
.dfx-context-activity[data-state=interrupted] > summary > span { color:#a46110; font-weight:bold; }
html.chart-dark .dfx-context-activity[data-state=fallback] > summary > span,
html.chart-dark .dfx-context-activity[data-state=interrupted] > summary > span { color:#f2b569; }
#content-placeholder > .dfx-group-button { appearance:none; display:flex; align-items:center; width:100%;
 background:transparent; border:0; outline:none; text-align:left; font:inherit; font-size:.82em;
 /* 行高与组内内容行同一度量：padding 4px×2 + 22px 图标槽 = 30px 行高，
   标题行与工具/思考行等高，展开时行距才不会一紧一松。 */
 line-height:22px; color:var(--text-muted); cursor:pointer;
 /* 首槽 22px、槽到文字 6px，左侧不留 padding：整个折叠框贴正文左缘，
    标题图标槽中心（11px）由组内容竖线承接（见 group_dom GROUP_CSS）。
    间距一律用 margin：Qt WebEngine 5.15(Chromium 83) 布局层不支持 flex gap。 */
 padding:4px 10px 4px 0; margin:2px 0; border-radius:var(--r-sm); }
#content-placeholder > .dfx-group-button:hover { background-color:var(--accent-soft); }
#content-placeholder > .dfx-group-button:active { background-color:var(--accent-soft-strong); }
body.dfx-key-focus #content-placeholder > .dfx-group-button:focus {
 outline:2px solid var(--accent); outline-offset:-2px; }
@media(prefers-reduced-motion:no-preference) {
 html:not([data-reduce-motion]) #content-placeholder > .dfx-group-button {
   transition:background-color 120ms ease-out; }
}
html[data-reduce-motion] .dfx-group-button::before,
html[data-reduce-motion] .dfx-group-button::after { transition:none !important; }
/* 首槽固定 22px：箭头/图标无论多大都占同一格，后面文字左缘才稳定。
   箭头/图标自身宽 .38em / 1em，两侧 margin 各补一半余量 → 总占位恒为 22px。 */
.dfx-group-button:not([data-group-complete])::before, .dfx-group-button[data-group-complete]::after {
 content:''; flex:0 0 auto; width:.38em; height:.38em; margin:0 calc((22px - .38em) / 2);
 border-right:1.3px solid currentColor; border-bottom:1.3px solid currentColor; opacity:.76;
 transform:rotate(-45deg); transition:transform 120ms ease; }
.dfx-group-button:not([data-group-complete])[aria-expanded=true]::before,
.dfx-group-button[data-group-complete][aria-expanded=true]::after { transform:rotate(45deg); }
.dfx-group-button[data-group-complete]::before {
 content:''; flex:0 0 auto; width:1em; height:1em; margin:0 calc((22px - 1em) / 2);
 background:var(--dfx-group-icon, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23333333' stroke-width='1.8' stroke-linejoin='round'%3E%3Cpath d='M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5z'/%3E%3C/svg%3E")) center / contain no-repeat;
}
/* 摘要按内容宽，失败计数紧跟其后；不设 flex:1 —— 撑满会把「N 次失败」推到行尾。 */
.dfx-group-button .dfx-group-overview, .dfx-group-button .dfx-group-label {
 min-width:0; margin:0 6px; overflow:hidden; white-space:nowrap;
 text-overflow:ellipsis;
}
.dfx-group-button:hover .dfx-group-overview,
.dfx-group-button[data-group-complete]:hover .dfx-group-label,
body.dfx-key-focus .dfx-group-button[data-group-complete]:focus .dfx-group-label { color:var(--text); }
.dfx-group-button[data-group-complete]::before { opacity:.8; }
html.chart-dark .dfx-group-button[data-group-complete]::before { filter:brightness(0) invert(.82); }
/* 单色工具图标只嵌深色主题的纯白 SVG（正文 img.dfx-ti-mono 由骨架 CSS invert(.8)
   转 #333）；组标题背景图不经过那个 img，浅色模式须同样反色，否则白图标贴在浅底上
   几乎看不见。 */
html:not(.chart-dark) .dfx-group-button[data-group-complete][data-group-icon-mono]::before { filter:invert(.8); }
body.dfx-key-focus .dfx-group-button:focus .dfx-group-overview,
body.dfx-key-focus .dfx-group-button:focus .dfx-group-label { text-decoration:underline; }
/* 仅时间线模式显示短标题。明细挂在按钮 title 上。 */
html:not(.chart-dark) .dfx-group-button .dfx-group-fail {
 color:color-mix(in srgb, var(--danger) 68%, var(--text));
}
.dfx-group-button .dfx-group-overview { display:block !important; color:var(--text-secondary); }
.dfx-group-button .dfx-group-overview + .dfx-group-label { display:none; }
.dfx-group-button .dfx-group-fail {
 flex:none; color:var(--danger); font-size:.94em; line-height:1.55;
 margin-left:3px; padding:0 6px; border-radius:5px; background:rgba(225,68,68,.09);
}
.dfx-group-items .tool-block {
 position:relative; border-left:none !important; margin:2px 0 !important;
 --dfx-tool-title:var(--text); --dfx-tool-title-mcp:var(--text); --dfx-tool-title-subagent:var(--text);
}
.dfx-group-items .tool-result-title, .dfx-group-items .tool-progress-title {
 font-size:.94em !important; font-weight:400 !important; color:var(--text) !important;
}
.dfx-group-items .tool-block__summary, .dfx-group-items .tool-block__header {
 position:relative; color:var(--text-secondary) !important;
}
.dfx-group-items .tool-result-icon img { opacity:.76; }
.dfx-group-items .tool-block__summary .cm-collapsible__chevron { opacity:.72; }
.dfx-group-items .tool-streaming-block[data-streaming=true] .tool-progress-title { color:var(--accent) !important; }
@media(prefers-reduced-motion:reduce){.dfx-group-button::before,.dfx-group-button::after {transition:none;}}
'''
