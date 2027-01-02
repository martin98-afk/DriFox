"""就地插入标题，不包裹或重建 patchBlocks 的子节点。"""
GROUP_CSS = """
.dfx-group-body, .dfx-group-items { display:flow-root; }
/* 无底色：左侧竖线承担从属层级（参考 codex）。竖线落在分组标题图标槽中心
   （标题 padding-left 0 + 22px 图标槽 / 2 = 11px），内容再缩进到标题文字左缘
   （标题文字 = 0 + 22 + 6 = 28px；组内容起点 11 + 1.5 + 5.5 = 18px，
   条目行自带 10px 左 padding → 图标 28px，与标题文字同一竖线）。 */
.dfx-group-body { background:transparent; border-left:1.5px solid var(--border);
    margin-left:11px; padding-left:5.5px; border-radius:0; }
/* 组内思考行不自带底色，避免叠出第二层底。 */
.dfx-group-body .think-compact { background:transparent; }
.dfx-group-body[data-live] { max-height:264px; overflow-y:auto; overflow-anchor:none; }
[data-fold-motion] {
    box-sizing:border-box !important; height:var(--dfx-fold-height) !important;
    overflow:hidden !important; transition:none !important;
}
#tool-section #tool-content[data-fold-motion] { max-height:none !important; opacity:1; }
.dfx-group-body[data-group-hidden] { display:none !important; }
/* 流式文本换成段落前后，标题与正文都保留普通段落的 8px 间距。
   只靠首段的外边距折叠，首次排版可能只留下标题的 2px 下边距。 */
#content-placeholder > .dfx-group-body[data-group-hidden] + [data-block-kind="text"] { margin-top:8px; }
/* 在分组标题插入前就保留同一个可折叠外边距。流式重排时，不能等相邻选择器下一拍才生效。 */
#content-placeholder > .dfx-group-button[data-prose-after][aria-expanded="false"] { margin-bottom:8px; }
/* 前文还处于流式尾态时没有下边距。标题先保留正式段落的间距，避免图表完成后整体下移。 */
#content-placeholder > .dfx-group-button[data-prose-before] { margin-top:8px; }
body.dfx-grouped #tool-section { display:none !important; }
"""

GROUP_JS = """
var _groupHeightSync = false;
// 跟随态判定的距底容差。旧值 4px 且只由 scroll 事件推断：一次布局重排引起的
// scroll（非用户滚轮）差出几像素就会把 _followTail 永久关掉，而关闭之后没有
// 任何恢复路径 —— 表现为「没动滚轮，工具栏自己就不置底了」。24px 与主程序
// AT_BOTTOM_TOLERANCE 同口径。
var _GROUP_FOLLOW_TOL = 24;
// 只记录实际写入的滚动位置。同一帧里拖动滚动条或按键上翻仍须立刻退出跟随。
function _followGroupTail(panel) {
    var bottom = panel.scrollHeight - panel.clientHeight;
    if (Math.abs(panel.scrollTop - bottom) < 1) return;
    panel.scrollTop = bottom;
    panel._followWriteTop = panel.scrollTop;
}
function _groupHasInternalScroll(panel) {
    // 全链卡片由 Qt 外层列表滚动，CSS 会把流式分组改为自然高度并隐藏
    // 自身滚动条。此时 Servo 的 scrollHeight 可能比 clientHeight 晚一拍，
    // 按旧高度写 scrollTop 会把组内内容整体推上去，折叠框下方留下空白。
    return !!panel && !document.documentElement.classList.contains('dfx-full-card');
}
// 观察内容的自然高度。外层限高后，继续追加工具或异步展开结果仍能收到通知。
var _groupResize = new ResizeObserver(function(entries) {
    entries.forEach(function(entry) {
        var panel = entry.target.parentNode;
        if (
            !_groupHasInternalScroll(panel) ||
            !panel.hasAttribute('data-live') ||
            !panel.clientHeight ||
            !panel._followTail
        ) return;
        _followGroupTail(panel);
    });
});
function _createGroupPanel() {
    var panel = document.createElement('div');
    panel.className = 'dfx-group-body';
    var items = document.createElement('div');
    items.className = 'dfx-group-items';
    panel.appendChild(items);
    panel._followTail = true;
    panel.onscroll = function() {
        if (!_groupHasInternalScroll(panel) || !panel.hasAttribute('data-live') || !panel.clientHeight) return;
        var ownWrite = panel._followWriteTop === panel.scrollTop;
        panel._followWriteTop = null;
        if (ownWrite) return;
        panel._followTail = panel.scrollHeight - panel.clientHeight - panel.scrollTop <= _GROUP_FOLLOW_TOL;
    };
    // 上滚意图同步置位（scroll 事件异步派发，抢不过同一帧的 RO 补滚）。
    // 门控：容器真能滚、且不在顶部 —— 否则滚轮是给外层聊天列表的冒泡残留。
    panel.addEventListener('wheel', function(e) {
        if (e.deltaY >= 0 || !panel.hasAttribute('data-live')) return;
        if (panel.scrollHeight <= panel.clientHeight || panel.scrollTop <= 0) return;
        panel._followTail = false;
    }, {passive: true});
    return panel;
}
document.addEventListener('keydown', function(e) { if (e.key === 'Tab') document.body.classList.add('dfx-key-focus'); }, true);
document.addEventListener('mousedown', function() { document.body.classList.remove('dfx-key-focus'); }, true);
// 同一页上的折叠框共享一拍。所有高度写完才读取页面高度并通知 Qt。
const foldFrames = new Map();
let foldFrame = 0;
let groupReportFrame = 0;
// 画布尺寸和实际合成的 DOM 可能相差一拍。仅开合期间用角点携带正文高度，
// 让 Qt 能区分「新画布上的旧排版」和已完成的帧，分段长卡仍由绘制带处理。
let foldStamp = null;
let stampTimeout = 0;
let pendingFoldHeight = 0;
function paintFoldStamp(height) {
    foldStamp.style.backgroundColor = 'rgb(213,' + (192 + (height >> 6)) + ',' + (192 + (height & 63)) + ')';
}
// Servo 扩大画布时可先合成旧视口裁剪过的正文，再局部补齐下沿。
// 等页面观察到新视口才发出有效标记；此前高度 0 代表此帧尚未画全。
window.addEventListener('resize', function() {
    // 125% 缩放下 innerHeight 可向下取整少一行。Qt 仍校验完整物理帧高度。
    if (pendingFoldHeight && window.innerHeight + 1 >= pendingFoldHeight) {
        paintFoldStamp(pendingFoldHeight);
        pendingFoldHeight = 0;
    }
});
function clearFoldStamp() {
    clearTimeout(stampTimeout);
    pendingFoldHeight = 0;
    foldStamp?.remove();
    foldStamp = null;
    window._dfxFoldOrigin = null;
}
function stampFoldHeight(height, tailBand) {
    // 原生长卡在新末带的左上角确认排版。完整高度由 Qt 校验，像素只携带低 12 位。
    // 手动嵌套开合与绘制带共用局部高度，避免长卡的绝对高度超过标记位数。
    const origin = !tailBand && window._dfxFoldOrigin;
    const top = tailBand ? Math.max(0, height - tailBand) : (origin ? origin[1] : 0);
    if (origin) height -= origin[0];
    if (window._dfxBandMarker || (!tailBand && (height <= 0 || height > 4095))) return clearFoldStamp();
    if (!foldStamp) {
        foldStamp = document.createElement('div');
        foldStamp.setAttribute('aria-hidden', 'true');
        foldStamp.style.cssText = 'position:fixed;left:0;top:0;width:1px;height:1px;pointer-events:none;z-index:2147483647';
        document.documentElement.appendChild(foldStamp);
    }
    // 分数缩放下 Qt 将平移量舍入至物理像素，Servo 独立吸附 CSS 边缘。
    // 跨过原点一行，避免左上角落在标记前一行。
    foldStamp.style.top = (origin && top ? top - 1 : top) + 'px';
    foldStamp.style.height = origin && top ? '3px' : '1px';
    pendingFoldHeight = (!top || origin) && window.innerHeight + 1 < height ? height : 0;
    paintFoldStamp(pendingFoldHeight ? 0 : (height & 4095));
    clearTimeout(stampTimeout);
    // 慢帧期间保留带坐标与当前标记。下一次排版会更新它，回收仍立即清理。
    stampTimeout = setTimeout(() => { if (!foldFrames.size) clearFoldStamp(); }, 180);
}
// 复用时旧动画的完成回调不能再修改新卡片或上报开合高度。
window._dfxCancelGroupMotion = function() {
    clearFoldStamp();
    if (foldFrame) cancelAnimationFrame(foldFrame);
    if (groupReportFrame) cancelAnimationFrame(groupReportFrame);
    for (const node of foldFrames.keys()) cancelFold(node);
    foldFrame = groupReportFrame = 0;
    _groupHeightSync = false;
};
function reportGroupHeightAfterLayout() {
    // Servo may deliver the DOM mutation and the scrollHeight cache on adjacent
    // layout ticks. Wait for two frames so a large fold cannot report its old
    // document height to the Qt host.
    if (groupReportFrame) cancelAnimationFrame(groupReportFrame);
    groupReportFrame = requestAnimationFrame(function() {
        groupReportFrame = requestAnimationFrame(function() {
            groupReportFrame = 0;
            if (foldFrames.size) return;  // 新点击已启动动画，由最后完成的折叠复测。
            reportHeight(true);
        });
    });
}
function cancelFold(node) {
    const motion = foldFrames.get(node);
    if (!motion) return;
    foldFrames.delete(node);
    if (motion.fade) node.style.opacity = motion.opacity;
    if (!foldFrames.size && foldFrame) {
        cancelAnimationFrame(foldFrame);
        foldFrame = 0;
    }
    node.removeAttribute('data-fold-motion');
    node.style.removeProperty('--dfx-fold-height');
}
function paintFold(node, motion, height) {
    node.style.setProperty('--dfx-fold-height', height + 'px');
    // 仅淡入正文。标题、按钮和原生 details 的 summary 始终清晰。
    if (motion.fade) node.style.opacity = String(0.65 + 0.35 * Math.min(1, height / motion.extent));
}
function stepFolds(now) {
    foldFrame = 0;
    const fullCard = document.documentElement.classList.contains('dfx-full-card');
    // Servo 的动画回调可能快于宿主合成。整卡最多每 16ms 改一次样式，
    // 跳帧时保留上次的 DOM 和 Qt 高度，由时间进度决定下一帧的位置。
    if (fullCard && now - lastFoldReportAt < 16) {
        foldFrame = requestAnimationFrame(stepFolds);
        return;
    }
    let finished = false;
    let changed = false;
    for (const [node, motion] of foldFrames) {
        let t = Math.min(1, Math.max(0, (now - motion.start) / motion.duration));
        // Servo 可在点击同一拍给出接近 0ms 的回调。它既不是可见首帧，
        // 也不应占用下一次测高时隙。晚到时只保留一个中间态，不追补帧。
        if (fullCard) {
            if (t < 0.06 && node.isConnected) continue;
            t = Math.min(t, (motion.phase || 0) + 0.5);
            motion.phase = t;
        }
        changed = true;
        if (!node.isConnected || t === 1) {
            cancelFold(node);
            motion.finish();
            finished = true;
        } else {
            // 两端减速，避免原来的二次 ease-out 在第一拍移走大段正文。
            const progress = t * t * (3 - 2 * t);
            paintFold(node, motion, motion.from + (motion.to - motion.from) * progress);
        }
    }
    // 整卡的滚动由 Qt 负责。正文逐帧移动时，外层若每 50ms 才跟一次，
    // 折叠框下方的内容就会先移走再弹回。独立查看页仍按原频率复测。
    if (changed && (fullCard || now - lastFoldReportAt >= 50)) {
        lastFoldReportAt = now;
        const height = fullCard ? document.body.offsetHeight : document.body.scrollHeight;
        if (height !== lastFoldHeight) {
            lastFoldHeight = height;
            reportHeight(true);
        }
    }
    if (finished && !foldFrames.size) reportGroupHeightAfterLayout();
    if (foldFrames.size) foldFrame = requestAnimationFrame(stepFolds);
}
let lastFoldHeight = -1;
let lastFoldReportAt = 0;
function reduceFoldMotion() {
    return document.documentElement.hasAttribute('data-reduce-motion') ||
        (window._dfxMotion || matchMedia('(prefers-reduced-motion: reduce)')).matches;
}
// 父级反向展开时，内层仍可能只有几像素。同步投影终态测量，不把
// 临时尺寸送去绘制，也不清除子级的计时、open 或 aria-expanded。
function foldTarget(node) {
    const saved = [];
    for (const [child, motion] of foldFrames) {
        if (child !== node && node.contains(child)) {
            saved.push([child, child.style.getPropertyValue('--dfx-fold-height')]);
            child.style.setProperty('--dfx-fold-height', motion.to + 'px');
        }
    }
    try {
        return node.getBoundingClientRect().height;
    } finally {
        for (const [child, height] of saved) child.style.setProperty('--dfx-fold-height', height);
    }
}
function startFold(node, from, to, opened, finish, extent = Math.max(from, to)) {
    if (opened && foldFrames.size) extent = to = foldTarget(node);
    // 超长卡片避免连续移动数屏内容。减少动态效果时直接应用自然高度。
    if (Math.abs(from - to) < 1 || Math.max(from, to) > 4000 ||
        reduceFoldMotion()) {
        finish();
        if (document.documentElement.classList.contains('dfx-full-card')) reportHeight(true);
        reportGroupHeightAfterLayout();
        return;
    }
    if (!foldFrames.size) {
        lastFoldHeight = -1;
        lastFoldReportAt = -Infinity;
    }
    // 短距离反向不再重播整段。只用已测的两个端点，帧循环不读取子树尺寸。
    const duration = Math.min(192, 96 + 4 * Math.sqrt(Math.abs(to - from)));
    const scope = '.cm-collapsible__body, .dfx-group-body, details, #tool-content';
    const nested = !!(node.parentElement?.closest(scope) || node.querySelector(scope));
    const motion = {from, to, opened, finish, duration, extent, nested, start:performance.now(),
        fade:node.classList.contains('cm-collapsible__body'), opacity:node.style.opacity};
    node.setAttribute('data-fold-motion', '');
    paintFold(node, motion, from);
    foldFrames.set(node, motion);
    if (!foldFrame) foldFrame = requestAnimationFrame(stepFolds);
}
function _setGroupVisibility(node, hidden, animate) {
    const previous = foldFrames.get(node);
    if (previous ? previous.opened === !hidden : node.hasAttribute('data-group-hidden') === hidden) return;
    // 历史回放和自动归组只写终态。逐个读取高度会迫使 Servo 在每组搬移后重新排版。
    if (!animate || !node.isConnected) {
        if (previous) cancelFold(node);
        node.toggleAttribute('data-group-hidden', hidden);
        return;
    }
    const from = node.getBoundingClientRect().height;
    if (previous) cancelFold(node);
    node.removeAttribute('data-group-hidden');
    const to = hidden ? 0 : node.getBoundingClientRect().height;
    startFold(node, from, to, !hidden, function() {
        node.toggleAttribute('data-group-hidden', hidden);
    });
}
window._applyMessageGroups = function(groups, streaming, layoutKey, interrupted) {
    // 完成态布局（含历史回放）已定型，让外层采用本批实测高度。
    if (streaming === false && groups.length) _groupHeightSync = true;
    var root = document.getElementById('content-placeholder');
    var nodes = window._blockNodes(root);
    var manual = root._groupOverrides || (root._groupOverrides = new Map());
    const layoutChanged = root._groupLayoutKey !== layoutKey;
    if (layoutChanged) manual.clear();
    root._groupLayoutKey = layoutKey;
    var buttons = new Map();
    root.querySelectorAll(':scope > .dfx-group-button').forEach(function(b) {
        buttons.set(b.dataset.groupStart, b);
    });
    var slots = [], assigned = new Set();
    groups.forEach(function(g) {
        var first = nodes[g[0]], key = String(g[0]);
        if (!first) return;
        var b = buttons.get(key);
        if (!b) {
            b = document.createElement('button'); b.type = 'button';
            b.className = 'dfx-group-button'; b.dataset.groupStart = key;
            b.onclick = function() {
                console.log('pywebview_action:group_toggle');
                var opened = b.getAttribute('aria-expanded') !== 'true';
                manual.set(key, opened);
                b.setAttribute('aria-expanded', String(opened));
                var panel = b._panel;
                _setGroupVisibility(panel, !opened, true);
                if (
                    opened && _groupHasInternalScroll(panel) && panel.hasAttribute('data-live') &&
                    panel._followTail && panel.clientHeight
                ) {
                    _followGroupTail(panel);
                }
            };
        }
        buttons.delete(key);
        var panel = b._panel;
        if (!panel) { panel = _createGroupPanel(); b._panel = panel; }
        var items = panel.firstElementChild;
        slots[g[0]] = [b,panel];
        if (panel.hasAttribute('data-live') !== !!streaming) {
            if (streaming) {
                // 新一轮流式从跟随态起步：上一轮用户上滚留下的 false 不能继承
                panel._followTail = true;
                panel._followWriteTop = null;
                _groupResize.observe(items);
            } else {
                _groupResize.unobserve(items);
            }
        }
        panel.toggleAttribute('data-live', !!streaming);
        var toolCount = 0;
        for (var i=g[0]; i<g[1]; i++) {
            if (nodes[i] && nodes[i].dataset.blockKind === 'tool') toolCount++;
            assigned.add(i);
            if (nodes[i] && nodes[i].parentNode !== items) items.insertBefore(nodes[i], items.children[i-g[0]] || null);
        }
        // 已结束的分组在手动展开后仍使用完成态标题。
        b.toggleAttribute('data-group-complete', !g[2]);
        if (!g[2]) {
            var toolIcon = panel.querySelector('.tool-block img');
            var src = toolIcon ? toolIcon.getAttribute('src') : '';
            var mono = !!toolIcon && toolIcon.classList.contains('dfx-ti-mono');
            b.toggleAttribute('data-group-icon-mono', mono);
            if (b._groupIconSrc !== src) {
                b._groupIconSrc = src;
                b.toggleAttribute('data-qrc-icon', src.startsWith('qrc:'));
                if (src) b.style.setProperty('--dfx-group-icon', 'url(' + JSON.stringify(src) + ')');
                else b.style.removeProperty('--dfx-group-icon');
            }
        }
        var last = b.getAttribute('aria-expanded');
        // 用户主动展开的思考摘要要留在视口中。仅在原组从展开转为自动收起时检查，
        // 不扫描首次挂载的历史组，且外层的手动开合优先。
        var opened = manual.has(key) ? manual.get(key) : g[2] ||
            (last === 'true' && !layoutChanged && !!panel.querySelector('.think-sections[data-expanded="true"]'));
        var label = g[3], failed = g[4] || '';
        // 摘要由排版插件提供；紧凑时间线可用计数标题，分类详情仍可悬停查看。
        var detail = label + failed;
        var overview = toolCount ? '执行过程 · ' + toolCount + ' 次操作' : '';
        // 标题、操作数、失败数各自更新，流式补丁保留焦点和未改变的文字节点。
        if (b._description !== detail) {
            b._description = detail;
            b.title = detail;
        }
        if (!b._summary) {
            b._summary = document.createElement('span');
            b._summary.className = 'dfx-group-label';
            b.appendChild(b._summary);
        }
        if (b._label !== label) {
            b._label = label;
            b._summary.textContent = label;
        }
        if (b._overview !== overview) {
            b._overview = overview;
            if (overview) {
                if (!b._count) {
                    b._count = document.createElement('span');
                    b._count.className = 'dfx-group-overview';
                    b._count.style.display = 'none';
                    b.insertBefore(b._count, b._summary);
                }
                b._count.textContent = overview;
            } else if (b._count) {
                b._count.remove();
                b._count = null;
            }
        }
        if (b._failed !== failed) {
            b._failed = failed;
            if (failed) {
                if (!b._badge) {
                    b._badge = document.createElement('span');
                    b._badge.className = 'dfx-group-fail';
                    b.appendChild(b._badge);
                }
                b._badge.textContent = failed.replace(/^[，,、· ]+/, '');
            } else if (b._badge) {
                b._badge.remove();
                b._badge = null;
            }
        }
        if (last !== String(opened)) b.setAttribute('aria-expanded', String(opened));
        // 流式正文接在已完成的工具组之后，先落实收起高度，避免首行随工具组上移。
        const preceding = nodes[g[0] - 1];
        const endsInProse = preceding?.dataset.blockKind === 'text' &&
            preceding.lastElementChild?.matches('p, .v2-live-text:not(.think-compact), .v2-live-part');
        b.toggleAttribute('data-prose-before', !!endsInProse);
        const hasProse = nodes[g[1]]?.dataset.blockKind === 'text';
        b.toggleAttribute('data-prose-after', hasProse);
        const proseFollows = streaming && !opened && hasProse;
        // 正文接替展开的执行过程时不播折叠动画。让本次测高也走分组确认通道，
        // 同步更新卡片和列表，后续普通文本增量仍走流式测高。
        if (proseFollows && last === 'true') _groupHeightSync = true;
        // 停止时可能已有同向的手动开合。先清掉过渡高度，保证首帧上报的是终态，
        // 避免 _setGroupVisibility 的同向复用把旧的中间高度带入新布局。
        if (interrupted && foldFrames.has(panel)) cancelFold(panel);
        _setGroupVisibility(panel, !opened, !interrupted && !proseFollows && last !== null && last !== String(opened));
    });
    // 从尾向前仅校正变动项。已稳定的正文/图表保持挂载。
    // 流式提示挂在正文末尾；将它作为锚点，避免把含 iframe 的正文移到提示后面。
    var next = root.querySelector(':scope > #dfx-stream-note');
    for (var i=nodes.length-1; i>=0; i--) {
        var row = slots[i] || (assigned.has(i) ? [] : [nodes[i]]);
        for (var j=row.length-1; j>=0; j--) {
            var el=row[j];
            if (el.parentNode !== root || el.nextElementSibling !== next) root.insertBefore(el,next);
            next=el;
        }
    }
    buttons.forEach(function(b,k) {
        _groupResize.unobserve(b._panel.firstElementChild);
        b._panel.remove(); b.remove(); manual.delete(k);
    });
    // 搬移或重排后，把仍在跟随的可见分组置底。
    if (streaming && _groupHasInternalScroll(root)) {
        root.querySelectorAll(':scope > .dfx-group-body[data-live]:not([data-group-hidden])').forEach(function(panel) {
            if (panel._followTail && panel.clientHeight) _followGroupTail(panel);
        });
    }
    // 完成态的插件分组会在这里直接隐藏过程块，不一定经过折叠动画。
    // 普通 ResizeObserver 可能先读到 Servo 缓存的旧 scrollHeight，因而在
    // DOM 已收缩后仍让 Qt 卡片保留原高度。等两帧布局后提交最终分组高度。
    if (streaming === false && groups.length && typeof reportGroupHeightAfterLayout === 'function') {
        reportGroupHeightAfterLayout();
    }
};
"""
