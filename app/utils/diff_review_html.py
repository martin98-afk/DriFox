"""工作台审阅视图的行评论控件，使用 Qt 自带 WebChannel。"""

REVIEW_CONTROLS = r"""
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
.view-bar { background:transparent; border-bottom:1px solid var(--rule); min-height:46px;
    padding:7px 8px; display:flex; align-items:center; gap:0; color:var(--ink); }
.view-bar > * + * { margin-left:5px; }
.review-summary, #sidebar-toggle, .file-hdr, .file-block:not(.review-current), .view-bar .spacer {display:none;}
.file-block.review-current {border:0; margin:0; border-radius:0;}
.diff-scroll {padding:8px 0 24px;}
.pill, .view-tgl {border:1px solid var(--rule); border-radius:18px; background:var(--pill);
    box-shadow:0 1px 4px rgba(0,0,0,.035); height:30px; color:var(--ink); font:13px var(--sans);}
button {cursor:pointer;}
.pill:focus, .view-tgl button:focus {outline:none;}
.line-action:focus {outline:2px solid var(--accent); outline-offset:-2px;}
.path-picker {display:flex; flex:0 1 auto; margin-right:auto; align-items:center; min-width:0; padding:0 10px; white-space:nowrap; text-align:left;}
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
.view-tgl button:first-child {border:0;}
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
.sidebar, .sidebar.collapsed {display:none;}
body.picker-open .sidebar {display:flex; position:absolute; left:8px; top:43px; bottom:auto; z-index:50;
    width:calc(100vw - 16px); max-width:360px; min-width:0; max-height:75vh; padding:6px;
    background:var(--menu); color:var(--ink); border:1px solid var(--rule); border-radius:12px; box-shadow:0 6px 24px rgba(0,0,0,.16);}
.sidebar .sb-hdr {padding:5px 7px; border:0; font-size:12px; color:var(--muted);}
.sidebar .sb-stats, .tree-item .icon {display:none;}
.sidebar .sb-search {padding:4px; border:0;}
.sidebar .sb-search input {border-radius:6px; font:13px var(--sans); padding:6px 8px;}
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
.du-sign, .du-row .du-num:empty, .du-row.ctx .du-num:first-child:not(:empty) {display:none;}
.du-row[data-type=deleted], .ds-pair.del .ds-side:first-child, .ds-pair.mod .ds-side:first-child {background:var(--red-bg); border-left-color:var(--red);}
.du-row[data-type=added], .ds-pair.add .ds-side:last-child, .ds-pair.mod .ds-side:last-child {background:var(--green-bg); border-left-color:var(--green);}
.du-row[data-type=deleted] .du-num {color:var(--red);}
.du-row[data-type=added] .du-num {color:var(--green);}
.ds-pair.del .ds-side:last-child, .ds-pair.add .ds-side:first-child {
    background:repeating-linear-gradient(135deg,transparent 0px,transparent 4px,var(--hatch) 4px,var(--hatch) 5px);}
.w-add, .word-add, .w-del, .word-del {color:inherit; border-radius:3px;}
.word-add {background:var(--word-add-bg);} .word-del {background:var(--word-del-bg);}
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
.du-row.hh > *, .ds-pair.hh > *, [data-view] > .hh:first-child {display:none;}
.fold-btn {color:var(--muted); background:transparent; border:0; font-size:11px;}
.line-action {cursor:pointer; color:inherit; background:transparent; border:none; border-radius:4px;
    font:inherit; width:100%; position:relative; text-align:right; padding:0 2px;}
.line-action:hover, .line-action:focus {color:var(--bg); background:var(--accent);}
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
</style>
<script>{{webchannel_js}}</script>
<script>
(function() {

    const scroll = document.getElementById('diff-scroll');
    const bar = document.querySelector('.view-bar');
    const files = window._dm;
    if (!files.length) { bar.hidden = true; bar.style.display = 'none'; return; }
    const picker = document.createElement('button');
    picker.className = 'pill path-picker';
    picker.innerHTML = '<span class="path-parent"><bdi></bdi></span><span class="path-file"></span><i class="chevron"></i>';
    picker.setAttribute('aria-expanded', 'false');
    bar.prepend(picker);
    const nav = document.createElement('div');
    nav.className = 'pill change-nav';
    nav.innerHTML = '<button class="prev" aria-label="上一处改动" title="上一处改动"><i class="chevron"></i></button>' +
        '<output></output><button class="next" aria-label="下一处改动" title="下一处改动"><i class="chevron"></i></button>';
    bar.insertBefore(nav, bar.querySelector('.view-tgl'));
    const open = document.createElement('button');
    open.className = 'pill open-source';
    open.innerHTML = '<span class="open-label">打开 </span><span aria-hidden="true">↗</span>';
    open.setAttribute('aria-label', '在默认编辑器中打开文件');
    open.title = '在默认编辑器中打开文件';
    bar.appendChild(open);
    const copy = document.createElement('button');
    copy.className = 'pill copy-path';
    copy.title = '复制文件路径';
    copy.setAttribute('aria-label', copy.title);
    copy.innerHTML = '<i class="copy-icon" aria-hidden="true"></i>';
    bar.appendChild(copy);
    const tree = document.querySelector('.tree-list');
    const search = document.querySelector('.sb-search input');
    let selected = 0, currentChange = -1, changes = [];

    function setPicker(visible) {
        document.body.classList.toggle('picker-open', visible);
        picker.setAttribute('aria-expanded', String(visible));
        if (visible) { search.focus(); search.select(); }
    }
    function updateNav() {
        nav.querySelector('output').textContent = currentChange < 0 ? String(changes.length) :
            (currentChange + 1) + '/' + changes.length;
        nav.querySelector('.prev').disabled = currentChange <= 0;
        nav.querySelector('.next').disabled = currentChange >= changes.length - 1;
    }
    // 文件行加载后固定，替换文件时新的视图节点会重新建立索引。
    const changeIndexes = new WeakMap();
    function indexChanges(block) {
        const group = block.querySelector('[data-view="' + window._cv + '"]');
        changes = changeIndexes.get(group);
        if (!changes) {
            changes = [];
            let changedBefore = false;
            group.querySelectorAll('.du-row, .ds-pair').forEach(function(row) {
                const changed = ['added','deleted','modified'].includes(row.dataset.type);
                if (changed && !changedBefore) changes.push(row);
                changedBefore = changed;
            });
            changeIndexes.set(group, changes);
        }
        currentChange = Math.min(currentChange, Math.max(changes.length - 1, 0));
        updateNav();
    }
    function selectFile(index) {
        const file = files[index];
        const block = document.getElementById(file.id);
        document.querySelectorAll('.review-current, .tree-item.active').forEach(function(el) {
            el.classList.remove('review-current', 'active');
        });
        block.classList.add('review-current');
        tree.querySelector('[data-target="' + file.id + '"]').classList.add('active');
        loadFile(file.id, index);
        const parts = file.path.replace(/\\/g, '/').split('/');
        picker.querySelector('.path-file').textContent = parts.pop();
        picker.querySelector('bdi').textContent = parts.length ? parts.join(' / ') + ' /' : '';
        picker.title = file.path + ' · 选择文件';
        selected = index;
        currentChange = -1;
        scroll.scrollTop = 0;
        indexChanges(block);
        setPicker(false);
    }
    picker.onclick = function() { setPicker(!document.body.classList.contains('picker-open')); };
    tree.addEventListener('click', function(e) {
        const item = e.target.closest('.tree-item');
        if (!item) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        selectFile(Number(item.dataset.target.slice(5)));
        picker.focus();
    }, true);
    document.addEventListener('click', function(e) {
        if (!e.target.closest('.sidebar, .path-picker')) setPicker(false);
    });
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape' && document.body.classList.contains('picker-open')) {
            setPicker(false); picker.focus();
        }
    });
    nav.querySelectorAll('button').forEach(function(btn) {
        btn.onclick = function() {
            goToChange(btn.classList.contains('prev') ? -1 : 1);
        };
    });
    bar.querySelectorAll('.view-tgl button').forEach(function(btn) {
        btn.title = btn.textContent;
        btn.setAttribute('aria-label', btn.title);
        btn.setAttribute('aria-pressed', String(btn.classList.contains('active')));
        btn.innerHTML = '<i class="layout-icon" aria-hidden="true"></i>';
        btn.addEventListener('click', function() {
            bar.querySelectorAll('.view-tgl button').forEach(function(b) {
                b.setAttribute('aria-pressed', String(b.classList.contains('active')));
            });
            indexChanges(document.getElementById(files[selected].id));
        });
    });
    function goToChange(direction) {
        const index = Math.max(0, Math.min(currentChange + direction, changes.length - 1));
        const row = changes[index];
        if (!row) return;
        currentChange = index;
        row.scrollIntoView({block:'center'});
        if (row.animate) row.animate([{opacity:.55}, {opacity:1}], {duration:320});
        updateNav();
    }
    document.addEventListener('keydown', function(e) {
        if (e.target.closest('textarea,input,button') || document.body.classList.contains('picker-open')) return;
        if (['ArrowDown','ArrowUp','j','k'].includes(e.key)) {
            e.stopImmediatePropagation();
            if (e.key === 'j' || e.key === 'k') { e.preventDefault(); goToChange(e.key === 'j' ? 1 : -1); }
        }
    }, true);
    selectFile(0);

    function bindReview(channel) {
        open.onclick = function() { channel.objects.review.openFile(files[selected].path); };
        copy.onclick = function() {
            channel.objects.review.copyText(files[selected].path);
            copy.textContent = '✓';
            setTimeout(function() { copy.innerHTML = '<i class="copy-icon" aria-hidden="true"></i>'; }, 1000);
        };
        if (!channel.objects.review.appendDraft) return;
        const anchors = new Map();
        const notes = new Map();
        const editors = new Map();
        function bindLines(block) {
            block.querySelectorAll('.du-num, .ds-num').forEach(function(cell) {
                const line = Number(cell.textContent);
                if (!line || cell.firstElementChild) return;
                const splitSide = cell.closest('.ds-side');
                const sideElement = splitSide || cell;
                const side = sideElement.previousElementSibling ? '新版' : '旧版';
                const row = cell.closest('.du-row, .ds-pair');
                const view = row.parentElement.dataset.view;
                const key = [block.id, side, line].join('/');
                if (!anchors.has(key)) anchors.set(key, {});
                anchors.get(key)[view] = row;
                const button = document.createElement('button');
                button.className = 'line-action';
                button.textContent = line;
                button.title = side + '第 ' + line + ' 行 · 添加评论';
                button.setAttribute('aria-label', button.title);
                cell.textContent = '';
                cell.appendChild(button);
                button.onclick = function() {
                    const existing = editors.get(key);
                    if (existing && existing.querySelector('textarea')) {
                        existing.querySelector('textarea').focus();
                        return;
                    }
                    const form = document.createElement('form');
                    form.className = 'review-note';
                    form.dataset.side = side === '新版' ? 'new' : 'old';
                    form.innerHTML = '<strong></strong><textarea aria-label="行评论" placeholder="写下这行代码需要怎样修改…"></textarea>' +
                        '<div class="note-actions"><span class="note-status" role="status"></span>' +
                        '<button type="button">取消</button><button type="submit" disabled>加入对话草稿</button></div>';
                    const label = side + '第 ' + line + ' 行';
                    form.querySelector('strong').textContent = label;
                    const input = form.querySelector('textarea');
                    const cancel = form.querySelector('[type=button]');
                    const submit = form.querySelector('[type=submit]');
                    const status = form.querySelector('.note-status');
                    notes.set(form, anchors.get(key));
                    editors.set(key, form);
                    row.after(form);
                    input.focus();
                    cancel.onclick = function() { notes.delete(form); editors.delete(key); form.remove(); button.focus(); };
                    input.oninput = function() { submit.disabled = !input.value.trim(); };
                    input.onkeydown = function(e) {
                        if (e.isComposing) return;
                        if (e.key === 'Escape') cancel.click();
                        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) submit.click();
                    };
                    form.onsubmit = function(e) {
                        e.preventDefault();
                        const body = input.value.trim();
                        if (!body || submit.disabled) return;
                        submit.disabled = cancel.disabled = input.disabled = true;
                        const path = window._dm[Number(block.id.slice(5))].path;
                        const code = (splitSide || row).querySelector('.du-code, .ds-code').textContent;
                        const title = '审阅 ' + path + '（' + label + '）';
                        channel.objects.review.appendDraft(title, title + '\n' + '> ' + code + '\n' + body, function(error) {
                            if (error) {
                                status.textContent = error;
                                submit.disabled = cancel.disabled = input.disabled = false;
                                return;
                            }
                            editors.delete(key);
                            form.querySelector('strong').textContent = label + ' · 已加入引用';
                            const text = document.createElement('p');
                            text.className = 'note-body';
                            text.textContent = body;
                            input.replaceWith(text);
                            form.querySelector('.note-actions').remove();
                        });
                    };
                };
            });
        }
        document.querySelectorAll('.file-block').forEach(bindLines);
        document.addEventListener('diff-file-loaded', function(e) { bindLines(e.target); });
        document.querySelector('.view-tgl').addEventListener('click', function() {
            notes.forEach(function(rows, form) { rows[window._cv].after(form); });
        });
    }
    let reviewChannel;
    window.connectDiffReview = function(transport) {
        if (!reviewChannel) reviewChannel = new QWebChannel(transport, bindReview);
    };
    if (window.qt && qt.webChannelTransport) window.connectDiffReview(qt.webChannelTransport);
})();
</script>
"""


PREVIEW_CONTROLS = r"""
<script>{{webchannel_js}}</script>
<script>
window.connectDiffReview = function(transport) {
    new QWebChannel(transport, function(channel) {
        const bridge = channel.objects.review;
        document.addEventListener('click', function(event) {
            const anchor = event.target.closest('a[href^="drifox://open-file?"]');
            if (!anchor) return;
            event.preventDefault();
            const path = new URL(anchor.href).searchParams.get('path');
            if (path) bridge.openFile(path);
        });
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


def review_document(html: str, *, review: bool = True) -> str:
    from app.utils.web_channel_client import web_channel_script

    controls = (REVIEW_CONTROLS if review else PREVIEW_CONTROLS).replace("{{webchannel_js}}", web_channel_script())
    policy = '<meta http-equiv="Content-Security-Policy" content="default-src &apos;none&apos;; script-src &apos;unsafe-inline&apos;; style-src &apos;unsafe-inline&apos;; img-src data:; form-action &apos;none&apos;; base-uri &apos;none&apos;">'
    html = html.replace("<head>", "<head>" + policy, 1)
    return html.removesuffix("</body></html>") + controls + "</body></html>"
