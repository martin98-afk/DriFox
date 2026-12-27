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
    background: transparent;
    box-sizing: border-box;
    pointer-events: none;
}
"""

SCRIPT = (
    r"""
(function () {
  'use strict';

  var GRIP_HTML = """
    + repr(GRIP_HTML)
    + r""";

  function reorderWithFlip(list, itemSelector, mutate) {
    var nodes = [];
    var kids = list.children;
    for (var i = 0; i < kids.length; i++) {
      if (kids[i].matches && kids[i].matches(itemSelector)) nodes.push(kids[i]);
    }
    // 先落定上一轮动画（清 transform）再测布局位置，避免叠加错位
    for (var j = 0; j < nodes.length; j++) {
      nodes[j].style.transition = 'none';
      nodes[j].style.transform = '';
    }
    var tops = [];
    for (var k = 0; k < nodes.length; k++) tops.push(nodes[k].getBoundingClientRect().top);
    mutate();
    for (var m = 0; m < nodes.length; m++) {
      var n = nodes[m];
      var after = n.getBoundingClientRect().top;
      var d = tops[m] - after;
      if (Math.abs(d) > 0.5) {
        n.style.transform = 'translateY(' + d + 'px)';
        void n.offsetHeight; // 强制回流：让过渡从偏移值起跳
        n.style.transition = 'transform .18s cubic-bezier(.25,.46,.45,.94)';
        n.style.transform = '';
      } else {
        n.style.transition = '';
      }
    }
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
        if (kids[i].matches && kids[i].matches(itemSelector)) rows.push(kids[i]);
      }
      return rows;
    }

    function beginDrag(ev, row) {
      var rect = row.getBoundingClientRect();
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
        list: list,
        startY: ev.clientY,
        top: rect.top,
        from: fromIndex,
        pointerId: ev.pointerId,
      };
      document.addEventListener('pointermove', onPointerMove);
      document.addEventListener('pointerup', onPointerUp);
      document.addEventListener('pointercancel', onPointerCancel);
      if (typeof options.onDragStart === 'function') {
        try { options.onDragStart(row); } catch (e) {}
      }
    }

    function placePlaceholder(clientY) {
      if (!drag) return;
      var rows = directRows(); // 被拖行已移到 body，不在其中
      var before = null;
      for (var i = 0; i < rows.length; i++) {
        var b = rows[i].getBoundingClientRect();
        if (clientY < b.top + b.height / 2) {
          before = rows[i];
          break;
        }
      }
      var curNext = drag.ph.nextElementSibling;
      while (curNext && !(curNext.matches && curNext.matches(itemSelector))) curNext = curNext.nextElementSibling;
      if ((before || null) === (curNext || null)) return;
      reorderWithFlip(list, itemSelector, function () {
        if (before) list.insertBefore(drag.ph, before);
        else list.appendChild(drag.ph);
      });
    }

    function finishDrag(cancelled) {
      if (!drag) return;
      var current = drag;
      drag = null;
      document.removeEventListener('pointermove', onPointerMove);
      document.removeEventListener('pointerup', onPointerUp);
      document.removeEventListener('pointercancel', onPointerCancel);
      var row = current.row;
      var ph = current.ph;
      if (ph.parentNode === list) {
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
      try { row.setPointerCapture(ev.pointerId); } catch (e) {}
      beginDrag(ev, row);
    });

    function onPointerMove(ev) {
      if (!drag) return;
      drag.row.style.top = (drag.top + ev.clientY - drag.startY) + 'px';
      placePlaceholder(ev.clientY);
    }
    function onPointerUp() { finishDrag(false); }
    function onPointerCancel() { finishDrag(true); }

    return {
      isDragging: function () { return !!drag; },
      finish: function () { finishDrag(false); },
      cancel: function () { finishDrag(true); },
    };
  }

  window.WebDragSort = {
    gripHtml: GRIP_HTML,
    attach: attach,
  };
})();
"""
)
