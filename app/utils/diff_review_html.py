"""工作台审阅视图的行评论控件，使用 Qt 自带 WebChannel。"""

REVIEW_STYLE = r"""
<style>
/* 底色来自工作台。弹层单独提供对比度，正文只给改动上色。 */
:root {
    --ink:#212226; --muted:#62666d; --rule:rgba(70,74,82,.15); --pill:rgba(255,255,255,.82);
    --menu:#fff; --hover:rgba(100,105,115,.08); --hatch:rgba(93,96,104,.15);
    --green:#128447; --red:#be3435; --green-bg:rgba(73,164,92,.14); --red-bg:rgba(215,80,76,.14);
    --word-add-bg:rgba(63,160,86,.22); --word-del-bg:rgba(208,78,68,.22);
    --key:#a52637; --name:#6a35a6; --str:#28723b; --num:#89571d;
    --lh:25px; --fs:14px; --mono:'Cascadia Mono',Consolas,'Microsoft YaHei UI',monospace;
}
:root[data-theme=dark] {
    --ink:#e2e4e8; --muted:#adb1b9; --rule:rgba(195,201,214,.18); --pill:rgba(48,50,55,.78);
    --menu:#27292d; --hover:rgba(191,195,204,.09); --hatch:rgba(181,188,202,.15);
    --green:#6ed196; --red:#f18e8a; --green-bg:rgba(66,169,100,.17); --red-bg:rgba(207,86,82,.17);
    --word-add-bg:rgba(74,182,107,.30); --word-del-bg:rgba(216,88,82,.30);
    --key:#f39c9d; --name:#c6a6f9; --str:#95cf9b; --num:#e0b880;
}
html, body, .app, .content, .diff-scroll { background:transparent; }
.content { min-width:0; }
.view-bar { background:transparent; border-bottom:1px solid var(--rule); min-height:46px; flex-shrink:0;
    padding:7px 8px; display:flex; align-items:center; gap:0; color:var(--ink); }
.view-bar > * + * { margin-left:5px; }
.diff-scroll {padding:8px 0 24px;}
.pill, .view-tgl {border:1px solid var(--rule); border-radius:18px; background:var(--pill);
    box-shadow:0 1px 4px rgba(0,0,0,.035); height:30px; color:var(--ink); font:13px var(--sans);}
button {cursor:pointer;}
.pill:focus, .view-tgl button:focus {outline:none;}
.line-action:focus {outline:2px solid var(--accent); outline-offset:-2px;}
.path-picker {display:flex; flex:0 1 auto; align-items:center; min-width:0; padding:0 10px; white-space:nowrap; text-align:left;}
.path-parent {min-width:0; overflow:hidden; text-overflow:ellipsis; direction:rtl; text-align:left; color:var(--muted);}
.path-parent bdi {direction:ltr;}
.path-file {font-weight:600; margin-left:4px; overflow:hidden; text-overflow:ellipsis; flex-shrink:0; max-width:86%;}
.chevron {display:inline-block; width:7px; height:7px; border:solid currentColor; border-width:0 1.4px 1.4px 0;
    transform:rotate(45deg); flex-shrink:0; margin:0 0 3px 8px;}
.change-nav {display:flex; align-items:center; flex-shrink:0; padding:0 3px;}
.change-nav button, .view-tgl button {height:26px; min-width:25px; padding:0 5px; color:var(--muted);
    border:0; background:transparent; display:inline-flex; align-items:center; justify-content:center;}
.change-nav button {border-radius:12px;}
.change-nav .chevron {margin:0 0 3px;}
.change-nav .prev .chevron {transform:rotate(225deg); margin:3px 0 0;}
.change-nav output {font:11px var(--mono); color:var(--muted); min-width:23px; text-align:center;}
.change-nav button:disabled {opacity:.32; cursor:default;}
.view-tgl {display:flex; flex-shrink:0; align-items:center; padding:0 2px;}
.view-tgl button.active {border-radius:14px; background:var(--hover); color:var(--ink);}
.layout-icon {display:inline-flex; width:14px; height:11px; padding:1px; border:1px solid currentColor; border-radius:3px;}
.layout-icon::before, .layout-icon::after {content:""; flex:1; background:var(--red); opacity:.8;}
.layout-icon::after {background:var(--green);}
#btn-unified .layout-icon {flex-direction:column;}
.open-source {padding:0 10px; white-space:nowrap;}
.pill:hover, .change-nav button:enabled:hover, .view-tgl button:hover {background:var(--hover);}
@media(max-width:400px) {
    .view-bar {padding:7px 4px;}
    .view-tgl button.active, .open-label, .path-parent {display:none;}
    .open-source {width:29px; padding:0;}
    .path-picker {padding:0 7px;}
}
.file-menu {display:none; flex-direction:column; overflow:hidden;}
body.picker-open .file-menu {display:flex; position:absolute; left:8px; top:43px; bottom:auto; z-index:50;
    width:calc(100vw - 16px); max-width:360px; min-width:0; max-height:75vh; padding:6px;
    background:var(--menu); color:var(--ink); border:1px solid var(--rule); border-radius:12px; box-shadow:0 6px 24px rgba(0,0,0,.16);}
.file-menu .sb-hdr {padding:5px 7px; border:0; font-size:12px; color:var(--muted);}

.tree-item {padding:6px 8px; border:0; border-radius:6px;}
.tree-item.active {background:var(--hover);}
.tree-item .name {font:600 12px var(--sans);}
.tree-item .dir {font:11px var(--sans); color:var(--muted);}
.du-row, .ds-side {border-left:3px solid transparent;}
.ds-side:first-child {border-right:1px solid var(--rule);}
.du-row .du-code, .ds-pair .ds-side .ds-code {min-width:0; padding:0 7px; color:var(--ink);
    white-space:pre-wrap; overflow-wrap:anywhere; overflow:visible; tab-size:4;}
.du-row .du-num, .ds-side .ds-num {font:12px/var(--lh) var(--mono); min-width:38px; width:38px; padding:0 4px;}
.du-row[data-type] .du-num, .ds-pair.ctx .ds-side .ds-num {color:var(--muted);}
.du-row .du-num:empty, .du-row[data-type=context] .du-num:first-child:not(:empty) {display:none;}
.du-row[data-type=deleted], .ds-pair.del .ds-side:first-child, .ds-pair.mod .ds-side:first-child {background:var(--red-bg); border-left-color:var(--red);}
.du-row[data-type=added], .ds-pair.add .ds-side:last-child, .ds-pair.mod .ds-side:last-child {background:var(--green-bg); border-left-color:var(--green);}
.du-row[data-type=deleted] .du-num {color:var(--red);}
.du-row[data-type=added] .du-num {color:var(--green);}
.ds-pair.del .ds-side:last-child, .ds-pair.add .ds-side:first-child {
    background:repeating-linear-gradient(135deg,transparent 0px,transparent 4px,var(--hatch) 4px,var(--hatch) 5px);}
.w-add, .word-add, .w-del, .word-del {color:inherit; border-radius:3px;}
.w-add, .word-add {background:var(--word-add-bg);} .w-del, .word-del {background:var(--word-del-bg);}
.copy-path {width:30px; flex-shrink:0; display:grid; place-items:center;}
.copy-icon {position:relative; width:12px; height:10px; border:1px solid currentColor; border-radius:3px;}
.copy-icon::before {content:""; position:absolute; left:-4px; top:-4px; width:9px; height:7px;
    border-top:1px solid currentColor; border-left:1px solid currentColor; border-radius:2px;}
@media(min-width:560px) {
    .diff-split .review-note {width:calc(50% - 24px); margin-left:12px;}
    .diff-split .review-note[data-side=new] {margin-left:calc(50% + 12px);}
}
.du-code .k, .ds-code .k, .kn, .kc, .kd, .ow {color:var(--key);}
.nb, .nc, .nf, .bp {color:var(--name);}
.s, .s1, .s2, .sd, .sa, .c, .c1, .cm {color:var(--str);}
.mi, .mf, .mh {color:var(--num);}
.du-row.hh, .ds-pair.hh {background:transparent; border:0; min-height:10px; border-top:1px dashed var(--rule);}
[data-view] > .hh:first-child {display:none;}
.fold-btn {color:var(--muted); background:transparent; border:0; font-size:11px;}
.line-action {cursor:pointer; color:inherit; background:transparent; border:none; border-radius:4px;
    position:relative; text-align:right;}
.line-action:hover, .line-action:focus {color:var(--bg) !important; background:var(--accent);}
.line-action:hover::before, .line-action:focus::before {content:"+"; position:absolute; left:2px;}
.review-note {margin:6px 12px 10px 40px; padding:10px 12px; color:var(--ink); background:var(--pill);
    border:1px solid var(--rule); border-radius:10px; box-shadow:0 2px 7px rgba(0,0,0,.04);}
.review-note strong {display:block; font:600 12px var(--sans); margin-bottom:6px;}
.review-note textarea {width:100%; min-height:60px; padding:7px; resize:vertical; border:1px solid var(--rule);
    border-radius:6px; color:var(--ink); background:transparent; font:13px var(--sans); user-select:text;}
.review-note textarea:focus {outline:1px solid var(--accent);}
.note-actions {display:flex; align-items:center; justify-content:flex-end; margin-top:6px;}
.note-actions button {border:1px solid var(--rule); border-radius:14px; margin-left:6px;
    padding:4px 9px; color:var(--ink); background:var(--pill);}
.note-actions button[type=submit] {background:var(--ink); color:var(--menu);}
.note-actions button:disabled {opacity:.5; cursor:default;}
.note-status {color:var(--muted); margin-right:auto;}
.note-body {white-space:pre-wrap; overflow-wrap:anywhere; user-select:text;}
[hidden] {display:none !important;}
button:focus-visible, .pill:focus-visible {outline:2px solid var(--accent); outline-offset:-2px;}
.review-body {display:flex; min-height:0; flex:1; position:relative;}
.counts, .file-tools select, .find-bar select, .find-bar button, .options button, .range-tools button, .fold-btn button {
    background:transparent; color:var(--ink); font:12px var(--sans); border:0; border-radius:6px; padding:5px 7px;}
.counts {white-space:nowrap; margin-right:auto; font:12px var(--mono);}
.counts span:first-child {color:var(--green);}
.counts span:last-child {color:var(--red);}
.counts[aria-pressed=true]::before, .tree-item.done::before {content:"✓ "; color:var(--green); margin-right:4px;}
.counts:hover, .options button:hover, .find-bar button:hover, .fold-btn button:hover, .range-tools button:hover {background:var(--hover);}
.more {min-width:30px; flex:none; font-size:11px;}
.options {position:absolute; right:6px; top:42px; z-index:52; width:214px; max-height:80vh; overflow:auto;
    padding:6px; background:var(--menu); border:1px solid var(--rule); border-radius:12px; box-shadow:0 6px 20px #0002;}
.options > button {display:flex; justify-content:space-between; width:100%; padding:8px; font-size:13px;}
.options button span {color:var(--muted); font-size:11px;}
.options button:disabled, .find-bar button:disabled {opacity:.4; cursor:default;}
.options hr {border:none; border-top:1px solid var(--rule); margin:4px;}
.zoom, .file-tools, .progress, .find-bar, .range-tools {display:flex; align-items:center; justify-content:space-between;}
.zoom button {flex:1; font-size:14px;}
.file-tools, .progress {padding:4px 6px;}
.progress {color:var(--muted); font:12px var(--sans);}
.progress input {vertical-align:middle;}
.file-tools input, .find-bar input {flex:1; min-width:0; padding:5px 8px; border:1px solid var(--rule);
    border-radius:7px; color:var(--ink); background:var(--pill); font:13px var(--sans); user-select:text;}
.file-tools select, .find-bar select {appearance:auto; background:var(--menu);}
.find-bar {padding:4px 8px; border-bottom:1px solid var(--rule); flex:none;}
.find-bar button, .find-bar output {white-space:nowrap; flex:none;}
.find-bar output {color:var(--muted); padding:0 4px; font:11px var(--mono);}
.find-bar .case[aria-pressed=true] {background:var(--accent-bg); color:var(--accent);}
.rail {width:8px; position:relative; flex:none; cursor:pointer;}
.rail-marks, .rail i {position:absolute; top:0; width:100%; height:100%;}
.rail i {border:1px solid var(--muted); background:var(--hover); pointer-events:none; opacity:.65;}
.rail button {position:absolute; width:6px; left:1px; min-height:3px; border:0; border-radius:2px; background:var(--green);}
.rail .del {background:var(--red);}
.rail .mod {background:linear-gradient(to right,var(--red) 50%,var(--green) 50%);}
.rail .current {box-shadow:0 0 0 1px var(--ink);}
.diff-scroll {overflow-anchor:none;}
.diff-scroll .hit {outline:2px solid var(--accent); outline-offset:-2px;}
.diff-scroll .selected-line, .diff-scroll .current-line {box-shadow:inset 0 0 0 1px var(--accent);}
.diff-scroll .selected-line {background:var(--accent-bg);}
.range-tools {justify-content:flex-start; flex-wrap:wrap; padding:5px 0;}
.range-tools button {border:1px solid var(--rule); margin:2px;}
.range-tools .revert {color:var(--red);}
.notice {position:absolute; bottom:14px; align-self:center; padding:7px 12px; z-index:60; max-width:90%;
    background:var(--menu); border:1px solid var(--rule); color:var(--ink); border-radius:9px; box-shadow:0 2px 8px #0002;}
.fold-btn button {color:var(--muted); font:11px var(--sans);}
.line-action {user-select:none;}
.no-wrap .du-row .du-code, .no-wrap .ds-pair .ds-side .ds-code {white-space:pre; overflow-x:auto;}
@media(max-width:600px) {
    .counts {display:none;} .path-picker {margin-right:auto;}
    .open-label {display:none;} .open-source {width:30px; padding:0; flex:none;}
}
@media(max-width:420px) {
    .view-bar > * + * {margin-left:3px;}
    .copy-path {display:none;} .find-bar {flex-wrap:wrap;} .find-bar input {min-width:85px;}
}
</style>
"""


def review_toolbar(file: dict, default_view: str, changes: int) -> str:
    from html import escape

    path = file["path"]
    directory, _, name = path.replace("\\", "/").rpartition("/")
    parent = escape(directory.replace("/", " / ") + " /") if directory else ""

    def toggle(layout, title):
        active = layout == default_view
        return (
            f'<button id="btn-{layout}" class="{"active" if active else ""}" title="{title}" '
            f'aria-label="{title}" aria-pressed="{str(active).lower()}"><i class="layout-icon" aria-hidden="true"></i></button>'
        )

    return f"""<div class="view-bar">
    <button class="pill path-picker" aria-expanded="false" title="{escape(path)} · 选择文件">
        <span class="path-parent"><bdi>{parent}</bdi></span><span class="path-file">{escape(name)}</span><i class="chevron"></i>
    </button>
    <button class="counts" title="标记已审阅" aria-pressed="false"><span>+{file["additions"]}</span> <span>−{file["deletions"]}</span></button>
    <div class="pill change-nav">
        <button class="prev" disabled aria-label="上一处改动" title="上一处改动"><i class="chevron"></i></button>
        <output>{changes}</output>
        <button class="next" {"" if changes else "disabled"} aria-label="下一处改动" title="下一处改动"><i class="chevron"></i></button>
    </div>
    <div class="view-tgl">{toggle("split", "并排")}{toggle("unified", "单栏")}</div>
    <button class="pill open-source" title="在默认编辑器中打开文件" aria-label="在默认编辑器中打开文件">
        <span class="open-label">打开 </span><span aria-hidden="true">↗</span>
    </button>
    <button class="pill copy-path" title="复制文件路径" aria-label="复制文件路径"><i class="copy-icon" aria-hidden="true"></i></button>
    <button class="pill more" aria-label="更多审阅操作" aria-expanded="false" title="更多审阅操作">•••</button>
</div>"""


REVIEW_PANELS = r"""
<div class="find-bar" hidden>
    <input aria-label="搜索差异" placeholder="搜索差异或 :行号">
    <select aria-label="搜索范围"><option>当前文件</option><option>全部文件</option><option>新增行</option><option>删除行</option></select>
    <button class="case" aria-label="区分大小写" title="区分大小写" aria-pressed="false">Aa</button>
    <output aria-live="polite"></output>
    <button class="back" aria-label="上一个结果">↑</button><button class="forward" aria-label="下一个结果">↓</button>
    <button class="close-find" aria-label="关闭搜索">×</button>
</div>
<div class="options" hidden>
    <button class="find">查找代码<span>⌘ / Ctrl F</span></button>
    <button class="jump">跳转到行<span>⌘ / Ctrl G</span></button>
    <button class="reviewed">标记已审阅</button>
    <button class="earlier">上一个文件<span>Alt ↑</span></button>
    <button class="later">下一个文件<span>Alt ↓</span></button>
    <hr>
    <button class="copy-menu">复制文件路径</button>
    <button class="wrap">关闭自动换行</button>
    <button class="expand">展开全部上下文</button>
    <button class="complete">显示完整文件差异</button>
    <div class="zoom"><button aria-label="缩小字号">−</button><button title="恢复默认字号">14 px</button><button aria-label="放大字号">+</button></div>
</div>
<div role="status" class="notice" hidden></div>
"""
 
PAYLOAD_CONTROLS = r"""
<script>
window.connectDiffReview = function(transport) {
    new QWebChannel(transport, function(channel) {
        const bridge = channel.objects.review;
        const payload = document.getElementById('payload');
        const copy = document.querySelector('button.cbtn');
        if (payload && copy) {
            copy.onclick = function() {
                bridge.copyText(payload.textContent, function() {
                    const tip = document.getElementById('copied');
                    tip.style.display = 'inline';
                    setTimeout(function() { tip.style.display = 'none'; }, 1400);
                });
            };
        }
    });
};
</script>
"""


def review_document(html: str) -> str:
    """页面布局由生成器一次完成，这里只接入宿主通信和内容安全策略。"""
    from app.utils.web_channel_client import web_channel_script

    policy = '<meta http-equiv="Content-Security-Policy" content="default-src &apos;none&apos;; script-src &apos;unsafe-inline&apos;; style-src &apos;unsafe-inline&apos;; img-src data:; form-action &apos;none&apos;; base-uri &apos;none&apos;">'
    return html.replace("<head>", f"<head>{policy}<script>{web_channel_script()}</script>", 1)
