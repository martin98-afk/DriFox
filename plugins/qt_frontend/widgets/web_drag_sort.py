# -*- coding: utf-8 -*-
"""网页拖拽排序的统一视觉与交互（系统级 Web 组件）。

从工作台起始页「管理列表」抽出的拖拽效果：被拖行 fixed 跟随指针、原位置留下
占位空槽、相邻行用 FLIP 补位动画滑动，落定时把行插回占位处。所有 Serve 网页
（起始页、设置里的模型排序等）共用同一套样式与脚本，保持一致的视觉语言。

用法：
    <style> 注入 STYLE
    <script> 注入 SCRIPT
    const sorter = window.WebDragSort.attach(listEl, {
        itemSelector: '.my-row',          // 可拖行
        handleSelector: '.my-grip',       // 可选；不传时整行可拖
        uniformRows: true,                // 可选；仅限等高、无间隔元素的稳定列表
        ignoreSelector: '[data-eye]',     // 可选；这些区域内按下不启动拖拽
        onReorder: ({ row, order, from, to }) => {},
    });
"""

# 拖拽柄用纯 CSS 点阵：内联 SVG 在 Servo 重绘时会丢绘制，拖拽期间其他行的柄会消失
GRIP_HTML = '<span class="wds-grip" aria-hidden="true"></span>'

STYLE = """/* 系统级 Web 拖拽排序：被拖行浮起 + 占位槽 + 相邻行 FLIP 补位 */
.wds-grip {
    position: relative;
    display: inline-block;
    flex: 0 0 auto;
    width: 15px;
    height: 15px;
}
.wds-grip::before {
    content: "";
    position: absolute;
    left: 4px;
    top: 1px;
    width: 3px;
    height: 3px;
    border-radius: 50%;
    background: currentColor;
    box-shadow: 5px 0 0 currentColor, 0 5px 0 currentColor, 5px 5px 0 currentColor,
                0 10px 0 currentColor, 5px 10px 0 currentColor;
}
.wds-dragging {
    /* 拖拽浮起必须有不透明底色：透明底会把下方行文字透出来造成重叠 */
    background: var(--drag-bg, var(--surface, var(--panel, #ffffff))) !important;
    opacity: 1 !important;
    border-color: var(--accent, var(--border-strong, #f59e0b)) !important;
    box-shadow: 0 10px 26px rgba(0, 0, 0, .22) !important;
    cursor: grabbing !important;
    transition: none !important;
    pointer-events: none !important;
    user-select: none !important;
    -webkit-user-select: none !important;
}
.wds-placeholder {
    flex: 0 0 auto;
    list-style: none;
    border: 1px dashed var(--border, var(--divider, rgba(128, 128, 128, .45)));
    border-radius: var(--wds-placeholder-radius, 9px);
    background: var(--hover, transparent);
    box-sizing: border-box;
    pointer-events: none;
}
/* 等高列表的补位只过渡 transform。top 抵消占位槽移动，快速反向时沿用当前帧。 */
.wds-shift {
    position: relative;
    top: var(--wds-step);
    transform: translateY(calc(0px - var(--wds-step)));
}
"""

SCRIPT = (
    r"""
(function () {
  'use strict';

  var GRIP_HTML = """
    + repr(GRIP_HTML)
    + r""";

  // 只对跨过的行做 FLIP。按阶段批量读写，快速反向时从当前屏幕位置续接。
  function reorderWithFlip(list, nodes, mutate) {
    var tops = nodes.map(function (row) { return row.getBoundingClientRect().top; });
    nodes.forEach(function (row) {
      row.style.transition = 'none';
      row.style.transform = '';
    });
    mutate();
    var shifts = nodes.map(function (row, i) { return tops[i] - row.getBoundingClientRect().top; });
    nodes.forEach(function (row, i) {
      if (Math.abs(shifts[i]) > 0.5) row.style.transform = 'translateY(' + shifts[i] + 'px)';
    });
    void list.offsetHeight; // 一次提交全部起点，避免逐行强制布局
    nodes.forEach(function (row) {
      row.style.transition = 'transform var(--reorder-ms,180ms) cubic-bezier(.33,1,.68,1)';
      row.style.transform = '';
    });
  }

  function attach(list, options) {
    if (!list || !window) return null;
    options = options || {};
    var itemSelector = options.itemSelector || 'li';
    var handleSelector = options.handleSelector || '';
    var ignoreSelector = options.ignoreSelector || '';
    var drag = null;

    function directRows() {
      var rows = [];
      var kids = list.children;
      for (var i = 0; i < kids.length; i++) {
        if ((!drag || kids[i] !== drag.ph) && kids[i].matches(itemSelector)) rows.push(kids[i]);
      }
      return rows;
    }

    function beginDrag(ev, row) {
      var rect = row.getBoundingClientRect();
      var next = row.nextSibling;
      // 等高且只有直接行的列表可由槽位推算所有行的中心，不逐行强制排版。
      var step = options.uniformRows ? rect.height + parseFloat(getComputedStyle(list).rowGap) : 0;
      var motion = getComputedStyle(list).getPropertyValue('--reorder-ms').trim() !== '0ms' &&
        !(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
      var ph = document.createElement(row.tagName);
      ph.className = 'wds-placeholder';
      ph.style.height = rect.height + 'px';
      var radius = '';
      try { radius = window.getComputedStyle(row).borderRadius; } catch (e) {}
      if (radius) ph.style.setProperty('--wds-placeholder-radius', radius);
      list.insertBefore(ph, row);
      list.removeChild(row);
      // 被拖行挂到列表的父容器，而不是 document.body：留在原祖先链下，
      // CSS 变量、继承字号和带祖先前缀的规则（如 .cpw-work .cpw-step）才继续生效；
      // 挪到 body 会整体回落成无作用域基础样式，行内字号突变、列宽/换行错乱。
      (list.parentNode || document.body).appendChild(row);
      row.style.position = 'fixed';
      row.style.left = rect.left + 'px';
      row.style.top = rect.top + 'px';
      row.style.width = rect.width + 'px';
      row.style.height = rect.height + 'px';
      row.style.margin = '0';
      row.style.zIndex = '40';
      row.style.boxSizing = 'border-box';
      row.style.pointerEvents = 'none';
      row.classList.add('wds-dragging');
      var idx = Array.prototype.indexOf.call(list.children, ph);
      var fromIndex = 0;
      for (var i = 0; i < idx; i++) {
        var ch = list.children[i];
        if (ch.matches && ch.matches(itemSelector)) fromIndex += 1;
      }
      drag = {
        row: row,
        ph: ph,
        next: next,
        slot: fromIndex,
        motion: motion,
        shifted: new Set(),
        scrollFrame: null,
        startScroll: list.scrollTop,
        startY: ev.clientY,
        top: rect.top,
        from: fromIndex,
        pointerId: ev.pointerId,
      };
      if (step > 0) {
        drag.step = step;
        drag.rows = directRows();
        drag.height = rect.height;
      }
      // 移动到浮层之后再捕获指针，避免重挂节点时丢失捕获。
      try { row.setPointerCapture(ev.pointerId); } catch (e) {}
      window.addEventListener('blur', cancelDrag);
      document.addEventListener('pointermove', onPointerMove);
      document.addEventListener('pointerup', onPointerUp);
      document.addEventListener('pointercancel', onPointerCancel);
      if (typeof options.onDragStart === 'function') {
        try { options.onDragStart(row); } catch (e) {}
      }
    }

    function placePlaceholder(clientY) {
      if (!drag) return;
      var rows = drag.rows || directRows();
      // 用布局坐标命中，补位动画的 transform 不改变插槽边界。
      var ph = drag.ph, phTop = ph.getBoundingClientRect().top;
      var parent = drag.step ? null : ph.offsetParent;
      var origin = drag.step ? phTop - drag.slot * drag.step : phTop - ph.offsetTop;
      var lo = 0, hi = rows.length;
      while (lo < hi) {
        var mid = (lo + hi) >> 1, row = rows[mid];
        var top = drag.step ? origin + (mid < drag.slot ? mid : mid + 1) * drag.step :
          (row.offsetParent === parent ? origin + row.offsetTop : row.getBoundingClientRect().top);
        if (clientY < top + (drag.height || row.offsetHeight) / 2) hi = mid;
        else lo = mid + 1;
      }
      if (lo === drag.slot) return;
      var first = Math.min(lo, drag.slot);
      var affected = rows.slice(first, Math.max(lo, drag.slot));
      drag.slot = lo;
      function move() { list.insertBefore(ph, rows[lo] || null); }
      if (!drag.motion) { move(); return; }
      if (drag.step) {
        move();
        affected.forEach(function (node, i) {
          // 跨过占位槽的行只会偏移一格。反向跨回原侧时撤掉偏移。
          var wasBelow = first + i >= drag.from;
          var isBelow = first + i >= lo;
          if (!drag.shifted.has(node)) {
            drag.shifted.add(node);
            node.style.transition = 'transform var(--reorder-ms,180ms) cubic-bezier(.33,1,.68,1)';
            node.style.setProperty('--wds-step', (wasBelow ? drag.step : -drag.step) + 'px');
          }
          node.classList.toggle('wds-shift', wasBelow !== isBelow);
        });
        return;
      }
      affected.forEach(function (node) { drag.shifted.add(node); });
      reorderWithFlip(list, affected, move);
    }

    // 仅由自带滚动区域的列表启用，设置页外层 Qt 滚动不在这里接管。
    function edgeScroll(now) {
      if (!drag) return;
      drag.scrollFrame = null;
      if (!list.isConnected || !list.clientHeight) { cancelDrag(); return; }
      var rect = list.getBoundingClientRect(), edge = Math.min(36, rect.height / 4);
      var y = drag.clientY;
      var distance = y < rect.top + edge ? y - rect.top - edge : Math.max(0, y - rect.bottom + edge);
      if (!distance) return;
      var elapsed = Math.min(32, Math.max(1, now - drag.lastScroll));
      drag.lastScroll = now;
      var before = list.scrollTop;
      var step = Math.max(1, Math.round(Math.min(1, Math.abs(distance) / edge) * elapsed * 0.75));
      list.scrollTop = before + Math.sign(distance) * step;
      if (list.scrollTop === before) return;
      placePlaceholder(y);
      drag.scrollFrame = requestAnimationFrame(edgeScroll);
    }

    function cancelDrag() { finishDrag(true); }

    function finishDrag(cancelled) {
      if (!drag) return;
      var current = drag;
      drag = null;
      if (current.scrollFrame !== null) cancelAnimationFrame(current.scrollFrame);
      window.removeEventListener('blur', cancelDrag);
      document.removeEventListener('pointermove', onPointerMove);
      document.removeEventListener('pointerup', onPointerUp);
      document.removeEventListener('pointercancel', onPointerCancel);
      var row = current.row;
      var ph = current.ph;
      current.shifted.forEach(function (node) {
        node.style.transition = '';
        if (current.step) {
          node.classList.remove('wds-shift');
          node.style.removeProperty('--wds-step');
        }
      });
      if (cancelled && (!current.next || current.next.parentNode === list)) {
        list.insertBefore(row, current.next);
        ph.remove();
      } else if (ph.parentNode === list) {
        list.insertBefore(row, ph);
        list.removeChild(ph);
      } else {
        list.appendChild(row);
      }
      row.style.position = '';
      row.style.left = '';
      row.style.top = '';
      row.style.width = '';
      row.style.height = '';
      row.style.margin = '';
      row.style.zIndex = '';
      row.style.boxSizing = '';
      row.style.pointerEvents = '';
      row.classList.remove('wds-dragging');
      if (cancelled && options.edgeScroll) list.scrollTop = current.startScroll;
      if (!cancelled) {
        var order = directRows();
        var to = order.indexOf(row);
        if (to >= 0 && to !== current.from && typeof options.onReorder === 'function') {
          try {
            options.onReorder({
              row: row,
              order: order,
              from: current.from,
              to: to,
              list: list,
              itemSelector: itemSelector,
            });
          } catch (e) {
            // 回调异常不影响页面拖拽机制
          }
        }
      }
      if (typeof options.onDragEnd === 'function') {
        try { options.onDragEnd(cancelled); } catch (e) {}
      }
    }

    list.addEventListener('pointerdown', function (ev) {
      if (drag) return;
      var target = ev.target;
      var row = target && target.closest ? target.closest(itemSelector) : null;
      if (!row || row.parentNode !== list) return;
      if (ignoreSelector && target.closest && target.closest(ignoreSelector)) return;
      if (handleSelector && !(target.closest && target.closest(handleSelector))) return;
      if (typeof ev.button === 'number' && ev.button !== 0) return;
      ev.preventDefault();
      beginDrag(ev, row);
    });

    function onPointerMove(ev) {
      if (!drag || drag.pointerId !== ev.pointerId) return;
      placePlaceholder(ev.clientY);
      drag.row.style.top = (drag.top + ev.clientY - drag.startY) + 'px';
      if (options.edgeScroll) {
        drag.clientY = ev.clientY;
        if (drag.scrollFrame === null) {
          drag.lastScroll = performance.now();
          drag.scrollFrame = requestAnimationFrame(edgeScroll);
        }
      }
    }
    function onPointerUp(ev) { if (drag && drag.pointerId === ev.pointerId) finishDrag(false); }
    function onPointerCancel(ev) { if (drag && drag.pointerId === ev.pointerId) finishDrag(true); }

    return {
      isDragging: function () { return !!drag; },
      finish: function () { finishDrag(false); },
      cancel: cancelDrag,
    };
  }

  window.WebDragSort = {
    gripHtml: GRIP_HTML,
    attach: attach,
  };
})();
"""
)
