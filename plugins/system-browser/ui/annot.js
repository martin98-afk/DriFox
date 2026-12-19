(function () {
  if (window.__drifoxAnnot && window.__drifoxAnnot.start) {
    try {
      window.__drifoxAnnot.start();
      return true;
    } catch (e) {
      /* 旧实例不可用：重建 */
    }
  }

  var STYLE_KEYS = [
    'display', 'position', 'width', 'height', 'margin', 'padding',
    'color', 'background-color', 'opacity', 'border', 'border-radius',
    'font-family', 'font-size', 'font-weight', 'line-height', 'text-align',
    'flex-direction', 'justify-content', 'align-items', 'gap', 'transform'
  ];
  var SHAPE_TAGS = { path:1, rect:1, circle:1, ellipse:1, line:1, polygon:1, polyline:1, image:1, use:1, text:1, tspan:1 };
  var BLUE = '#2f80ed';
  var state = {
    active: false,
    hidden: false,
    items: [],
    nextId: 1,
    editing: null,
    queue: [],
    hoverEl: null,
    listeners: []
  };
  var host = null;
  var hoverBox = null;
  var layer = null;
  var toolbar = null;
  var editor = null;
  var editorInput = null;
  var countLabel = null;
  var sendButton = null;
  var toggleButton = null;

  function css(el, styles) {
    for (var key in styles) {
      if (Object.prototype.hasOwnProperty.call(styles, key)) {
        try { el.style.setProperty(key, styles[key], 'important'); } catch (e) {}
      }
    }
    return el;
  }

  function el(tag, className, styles) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (styles) css(node, styles);
    return node;
  }

  function svgIcon(body) {
    return '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" ' +
      'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" ' +
      'style="width:17px;height:17px;display:block;pointer-events:none">' + body + '</svg>';
  }

  function insideHost(node) {
    return !!(host && node && (node === host || host.contains(node)));
  }

  function visibleEl(node) {
    if (!node || node.nodeType !== 1) return false;
    var tag = (node.tagName || '').toLowerCase();
    if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'head' || tag === 'meta' || tag === 'link' || tag === 'title') return false;
    if (insideHost(node)) return false;
    var cs = getComputedStyle(node);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (parseFloat(cs.opacity) === 0) return false;
    if (node.ownerSVGElement != null) {
      if (!SHAPE_TAGS[tag]) return true;
      var fill = cs.fill || 'none';
      var stroke = cs.stroke || 'none';
      var fo = parseFloat(cs.fillOpacity);
      var so = parseFloat(cs.strokeOpacity);
      return (fill !== 'none' && !(fo === 0)) || (stroke !== 'none' && !(so === 0));
    }
    return true;
  }

  function pickTarget(x, y) {
    var list = document.elementsFromPoint
      ? document.elementsFromPoint(x, y)
      : [document.elementFromPoint(x, y)];
    for (var i = 0; i < list.length; i++) {
      if (visibleEl(list[i])) return list[i];
    }
    var node = list[0];
    while (node && node !== document.body && node !== document.documentElement && !visibleEl(node)) {
      node = node.parentElement;
    }
    return node && node.nodeType === 1 ? node : null;
  }

  function selectorOf(node) {
    if (!node) return '';
    var parts = [];
    var cur = node;
    while (cur && cur.nodeType === 1 && cur !== document.body) {
      var seg = cur.tagName.toLowerCase();
      if (cur.id) {
        var esc = window.CSS && CSS.escape ? CSS.escape(cur.id) : cur.id;
        seg += '#' + esc;
        parts.unshift(seg);
        break;
      }
      if (typeof cur.className === 'string' && cur.className.trim()) {
        seg += '.' + cur.className.trim().split(/\s+/).slice(0, 2).map(function (c) {
          return window.CSS && CSS.escape ? CSS.escape(c) : c;
        }).join('.');
      }
      var parent = cur.parentElement;
      if (parent) {
        var same = [];
        for (var i = 0; i < parent.children.length; i++) {
          if (parent.children[i].tagName === cur.tagName) same.push(parent.children[i]);
        }
        if (same.length > 1) seg += ':nth-of-type(' + (same.indexOf(cur) + 1) + ')';
      }
      parts.unshift(seg);
      cur = cur.parentElement;
    }
    return parts.join(' > ') || node.tagName.toLowerCase();
  }

  function stylesOf(node) {
    var out = {};
    try {
      var cs = getComputedStyle(node);
      for (var i = 0; i < STYLE_KEYS.length; i++) {
        var key = STYLE_KEYS[i];
        var val = cs.getPropertyValue(key);
        if (val) out[key] = String(val).slice(0, 120);
      }
    } catch (e) {}
    return out;
  }

  function makeBadge(item, index) {
    var badge = el('button', 'drifox-annot-badge', {
      position: 'absolute',
      width: '24px',
      height: '24px',
      padding: '0',
      margin: '0',
      border: '2px solid #ffffff',
      'border-radius': '50%',
      'background-color': BLUE,
      color: '#ffffff',
      font: '600 12px/1 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      display: 'flex',
      'align-items': 'center',
      'justify-content': 'center',
      'box-shadow': '0 2px 8px rgba(0,0,0,.28)',
      cursor: 'pointer',
      'pointer-events': 'auto',
      'box-sizing': 'border-box',
      'user-select': 'none',
      'z-index': '2147483645'
    });
    badge.type = 'button';
    badge.textContent = String(index);
    badge.title = item.comment ? item.comment : '点击编辑批注';
    badge.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      ev.stopImmediatePropagation();
      openEditor(item);
    }, true);
    badge.addEventListener('mousedown', function (ev) {
      ev.stopPropagation();
      ev.stopImmediatePropagation();
    }, true);
    return badge;
  }

  function refreshPositions() {
    if (!state.active || !layer) return;
    var scrollX = window.scrollX || document.documentElement.scrollLeft || 0;
    var scrollY = window.scrollY || document.documentElement.scrollTop || 0;
    var vw = window.innerWidth || document.documentElement.clientWidth || 0;
    var vh = window.innerHeight || document.documentElement.clientHeight || 0;
    for (var i = 0; i < state.items.length; i++) {
      var item = state.items[i];
      var rect = null;
      if (item.kind === 'element') {
        if (item.node && document.documentElement.contains(item.node)) {
          rect = item.node.getBoundingClientRect();
          item.rect = { x: rect.left, y: rect.top, w: rect.width, h: rect.height };
        } else if (item.rect) {
          rect = { left: item.rect.x, top: item.rect.y - 0, width: item.rect.w, height: item.rect.h };
        }
      }
      if (item.kind === 'element' && rect) {
        var left = rect.left, top = rect.top, width = rect.width, height = rect.height;
        var visible = width > 0 && height > 0 && left < vw && top < vh && left + width > 0 && top + height > 0;
        css(item.boxEl, { display: visible ? 'block' : 'none' });
        if (visible) {
          css(item.boxEl, {
            left: left + 'px', top: top + 'px', width: width + 'px', height: height + 'px'
          });
          placeBadge(item.badgeEl, left + width, top + 12);
          css(item.badgeEl, { display: 'flex' });
        } else {
          css(item.badgeEl, { display: 'none' });
        }
      } else {
        if (item.kind === 'point') {
          var px = item.clientX;
          var py = item.pageY - scrollY;
          var onScreen = px >= -20 && py >= -20 && px <= vw + 20 && py <= vh + 20;
          css(item.badgeEl, { display: onScreen ? 'flex' : 'none' });
          if (onScreen) placeBadge(item.badgeEl, px, py);
        }
      }
    }
    if (state.hidden) {
      css(layer, { display: 'none' });
    } else {
      css(layer, { display: 'block' });
    }
  }

  function placeBadge(badge, x, y) {
    if (!badge) return;
    css(badge, {
      left: (x - 12) + 'px',
      top: (y - 12) + 'px',
      transform: 'none'
    });
  }

  function renumber() {
    for (var i = 0; i < state.items.length; i++) {
      var item = state.items[i];
      item.index = i + 1;
      if (item.badgeEl) item.badgeEl.textContent = String(i + 1);
    }
    updateToolbar();
  }

  function renderAnnotations() {
    if (!layer) return;
    layer.replaceChildren();
    for (var i = 0; i < state.items.length; i++) {
      var item = state.items[i];
      item.boxEl = null;
      item.badgeEl = null;
      if (item.kind === 'element') {
        item.boxEl = el('div', 'drifox-annot-box', {
          position: 'absolute',
          border: '2px solid ' + BLUE,
          background: 'rgba(47,128,237,.07)',
          'border-radius': '3px',
          'box-sizing': 'border-box',
          'pointer-events': 'none',
          'z-index': '2147483644'
        });
        layer.appendChild(item.boxEl);
      }
      item.badgeEl = makeBadge(item, i + 1);
      layer.appendChild(item.badgeEl);
    }
    refreshPositions();
    updateToolbar();
  }

  function updateToolbar() {
    if (!toolbar) return;
    var count = state.items.length;
    if (countLabel) countLabel.textContent = '正在批注 · ' + count;
    if (sendButton) {
      sendButton.disabled = count === 0;
      css(sendButton, { opacity: count === 0 ? '.45' : '1' });
    }
    if (toggleButton) {
      toggleButton.innerHTML = svgIcon(state.hidden
        ? '<path d="M3 3l18 18"/><path d="M10.6 10.6a2 2 0 0 0 2.8 2.8"/><path d="M9.9 5.2A10.4 10.4 0 0 1 12 5c5 0 8.5 4.5 9.5 7-.4 1-1.3 2.4-2.6 3.7"/><path d="M6.3 6.3C4.6 7.5 3.4 9.2 2.5 12c1 2.5 4.5 7 9.5 7 1.5 0 2.9-.4 4.1-1"/>'
        : '<path d="M2.5 12C3.5 9.5 7 5 12 5s8.5 4.5 9.5 7c-1 2.5-4.5 7-9.5 7s-8.5-4.5-9.5-7Z"/><circle cx="12" cy="12" r="2.6"/>');
      toggleButton.title = state.hidden ? '显示标注' : '隐藏标注';
    }
  }

  function hideHover() {
    if (hoverBox) css(hoverBox, { display: 'none' });
    state.hoverEl = null;
  }

  function showHover(node) {
    if (!hoverBox) return;
    if (!node || node === document.body || node === document.documentElement) {
      hideHover();
      return;
    }
    var r = node.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) {
      hideHover();
      return;
    }
    state.hoverEl = node;
    css(hoverBox, {
      display: 'block',
      left: r.left + 'px',
      top: r.top + 'px',
      width: r.width + 'px',
      height: r.height + 'px'
    });
  }

  function addAnnotationAt(clientX, clientY) {
    var target = pickTarget(clientX, clientY);
    var isElement = !!target && target !== document.body && target !== document.documentElement &&
      target.tagName !== 'HTML' && target.getBoundingClientRect().width > 2 &&
      target.getBoundingClientRect().height > 2;
    var scrollX = window.scrollX || 0;
    var scrollY = window.scrollY || 0;
    var item = {
      id: state.nextId++,
      index: state.items.length + 1,
      kind: isElement ? 'element' : 'point',
      node: isElement ? target : null,
      selector: isElement ? selectorOf(target) : '',
      html: isElement ? String(target.outerHTML || '').slice(0, 2500) : '',
      text: isElement ? String(target.innerText || target.textContent || '').trim().slice(0, 300) : '',
      styles: isElement ? stylesOf(target) : {},
      comment: '',
      clientX: clientX,
      clientY: clientY,
      pageX: clientX + scrollX,
      pageY: clientY + scrollY,
      rect: null
    };
    if (isElement) {
      var r = target.getBoundingClientRect();
      item.rect = { x: r.left, y: r.top, w: r.width, h: r.height };
    }
    state.items.push(item);
    renderAnnotations();
    return item;
  }

  function removeItem(item) {
    var idx = state.items.indexOf(item);
    if (idx >= 0) {
      if (state.items[idx].node) state.items[idx].node = null;
      state.items.splice(idx, 1);
    }
    closeEditor();
    renderAnnotations();
  }

  function closeEditor() {
    state.editing = null;
    if (editor) css(editor, { display: 'none' });
  }

  function openEditor(item) {
    if (!editor) return;
    state.editing = item;
    editorInput.value = item.comment || '';
    var x = item.clientX || 100, y = item.clientY || 100;
    if (item.kind === 'element' && item.rect) {
      x = item.rect.x + Math.min(item.rect.w, 120);
      y = item.rect.y + 26;
    }
    var vw = window.innerWidth || 1000, vh = window.innerHeight || 800;
    x = Math.max(10, Math.min(vw - 320, x));
    y = Math.max(10, Math.min(vh - 130, y));
    css(editor, { display: 'block', left: x + 'px', top: y + 'px' });
    editorInput.focus();
  }

  function saveEditor() {
    if (!state.editing) return;
    state.editing.comment = String(editorInput.value || '').trim();
    if (state.editing.badgeEl) {
      state.editing.badgeEl.title = state.editing.comment || '点击编辑批注';
    }
    closeEditor();
    refreshPositions();
  }

  function serializeItem(item, i) {
    return {
      index: i + 1,
      kind: item.kind,
      selector: item.selector || '',
      html: item.html || '',
      text: item.text || '',
      styles: item.styles || {},
      comment: item.comment || '',
      clientX: Math.round(item.clientX || 0),
      clientY: Math.round(item.clientY || 0),
      pageX: Math.round(item.pageX || 0),
      pageY: Math.round(item.pageY || 0),
      rect: item.rect ? {
        x: Math.round(item.rect.x || 0),
        y: Math.round(item.rect.y || 0),
        w: Math.round(item.rect.w || 0),
        h: Math.round(item.rect.h || 0)
      } : null
    };
  }

  function sendAll() {
    if (!state.items.length) return;
    var payload = [];
    for (var i = 0; i < state.items.length; i++) payload.push(serializeItem(state.items[i], i));
    state.queue.push({
      type: 'send',
      url: location.href,
      title: document.title,
      items: payload
    });
    exit(false);
  }

  function requestClose() {
    state.queue.push({ type: 'close' });
    exit(false);
  }

  function onMove(ev) {
    if (!state.active || state.editing) return;
    if (insideHost(ev.target)) {
      hideHover();
      return;
    }
    if (state.hidden) {
      hideHover();
      return;
    }
    showHover(pickTarget(ev.clientX, ev.clientY));
  }

  function onClick(ev) {
    if (!state.active) return;
    if (insideHost(ev.target)) return;
    ev.preventDefault();
    ev.stopPropagation();
    ev.stopImmediatePropagation();
    if (state.editing) {
      closeEditor();
      return;
    }
    addAnnotationAt(ev.clientX, ev.clientY);
  }

  function onMouseDown(ev) {
    if (!state.active) return;
    if (insideHost(ev.target)) return;
    ev.preventDefault();
    ev.stopPropagation();
    ev.stopImmediatePropagation();
  }

  function onKeyDown(ev) {
    if (!state.active) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      ev.stopImmediatePropagation();
      if (state.editing) {
        closeEditor();
      } else {
        requestClose();
      }
    } else if (ev.key === 'Enter' && state.editing && ev.target === editorInput) {
      ev.preventDefault();
      saveEditor();
    } else if (insideHost(ev.target)) {
      ev.stopPropagation();
      ev.stopImmediatePropagation();
    }
  }

  function onScroll() {
    if (!state.active) return;
    refreshPositions();
  }

  function bind(target, event, handler) {
    target.addEventListener(event, handler, true);
    state.listeners.push([target, event, handler]);
  }

  function buildUi() {
    host = el('div', 'drifox-annot-host', {
      position: 'fixed',
      left: '0',
      top: '0',
      width: '100vw',
      height: '100vh',
      margin: '0',
      padding: '0',
      border: '0',
      background: 'transparent',
      'pointer-events': 'none',
      'z-index': '2147483640',
      overflow: 'hidden'
    });
    host.id = 'drifox-annot-host';
    hoverBox = el('div', 'drifox-annot-hover', {
      position: 'absolute',
      border: '2px solid rgba(47,128,237,.8)',
      background: 'rgba(47,128,237,.08)',
      'border-radius': '3px',
      'box-sizing': 'border-box',
      'pointer-events': 'none',
      display: 'none',
      'z-index': '2147483643'
    });
    layer = el('div', 'drifox-annot-layer', {
      position: 'absolute', left: '0', top: '0', width: '100%', height: '100%',
      display: 'block', 'pointer-events': 'none'
    });
    toolbar = el('div', 'drifox-annot-toolbar', {
      position: 'absolute',
      left: '50%',
      bottom: '18px',
      transform: 'translateX(-50%)',
      display: 'flex',
      'align-items': 'center',
      gap: '4px',
      padding: '6px 8px',
      background: '#1d1f23',
      color: '#f5f6f7',
      'border-radius': '18px',
      'box-shadow': '0 8px 30px rgba(0,0,0,.38)',
      'pointer-events': 'auto',
      font: '13px/1 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      'user-select': 'none',
      'box-sizing': 'border-box',
      'z-index': '2147483645'
    });
    var grip = el('span', 'drifox-annot-grip', {
      color: '#8b8f98', 'font-size': '13px', 'letter-spacing': '-2px', padding: '0 2px 0 4px',
      'line-height': '30px', 'white-space': 'nowrap'
    });
    grip.textContent = '⋮⋮';
    countLabel = el('span', 'drifox-annot-count', {
      color: '#e6e7e9', 'font-size': '12.5px', padding: '0 6px', 'white-space': 'nowrap'
    });
    countLabel.textContent = '正在批注 · 0';
    function toolButton(cls, title, html) {
      var b = el('button', 'drifox-annot-tool ' + cls, {
        width: '30px', height: '30px', padding: '0', margin: '0',
        border: '0', 'border-radius': '9px', background: 'transparent',
        color: '#dcdee3', display: 'inline-flex', 'align-items': 'center',
        'justify-content': 'center', cursor: 'pointer', 'box-sizing': 'border-box',
        'font-size': '13px', 'line-height': '1'
      });
      b.type = 'button';
      b.title = title;
      b.innerHTML = html;
      b.addEventListener('mouseenter', function () { css(b, { background: 'rgba(255,255,255,.12)' }); }, true);
      b.addEventListener('mouseleave', function () { css(b, { background: 'transparent' }); }, true);
      b.addEventListener('mousedown', function (ev) { ev.stopPropagation(); }, false);
      return b;
    }
    toolbar.addEventListener('click', function (ev) { ev.stopPropagation(); }, false);
    toolbar.addEventListener('mousedown', function (ev) { ev.stopPropagation(); }, false);
    var locate = toolButton('drifox-annot-locate', '定位最近标注',
      svgIcon('<circle cx="12" cy="12" r="7"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/>'));
    locate.addEventListener('click', function () {
      if (!state.items.length) return;
      var item = state.items[state.items.length - 1];
      if (item.kind === 'element' && item.node && item.node.scrollIntoView) {
        item.node.scrollIntoView({ block: 'center', inline: 'nearest' });
      } else if (typeof item.pageY === 'number') {
        window.scrollTo(window.scrollX || 0, Math.max(0, item.pageY - (window.innerHeight || 600) / 2));
      }
      refreshPositions();
    }, false);
    toggleButton = toolButton('drifox-annot-toggle', '隐藏标注', '');
    toggleButton.addEventListener('click', function () {
      state.hidden = !state.hidden;
      if (state.hidden) hideHover();
      updateToolbar();
      refreshPositions();
    }, true);
    var clearButton = toolButton('drifox-annot-clear', '清空标注',
      svgIcon('<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/><path d="M10 11v6M14 11v6"/>'));
    clearButton.addEventListener('click', function () {
      state.items = [];
      closeEditor();
      renderAnnotations();
    }, true);
    sendButton = toolButton('drifox-annot-send', '发送标注到对话', '');
    css(sendButton, {
      width: 'auto', 'min-width': '54px', padding: '0 14px', height: '32px',
      background: BLUE, color: '#ffffff', 'border-radius': '10px', 'font-size': '13px',
      'font-weight': '600'
    });
    sendButton.textContent = '发送';
    sendButton.addEventListener('click', function () { sendAll(); }, true);
    var closeButton = toolButton('drifox-annot-close', '退出标注',
      svgIcon('<path d="M6 6l12 12M18 6L6 18"/>'));
    closeButton.addEventListener('click', function () { requestClose(); }, true);

    toolbar.appendChild(grip);
    toolbar.appendChild(countLabel);
    toolbar.appendChild(locate);
    toolbar.appendChild(toggleButton);
    toolbar.appendChild(clearButton);
    toolbar.appendChild(sendButton);
    toolbar.appendChild(closeButton);

    editor = el('div', 'drifox-annot-editor', {
      position: 'absolute',
      display: 'none',
      width: '300px',
      padding: '12px',
      background: '#ffffff',
      color: '#1f2329',
      border: '1px solid rgba(0,0,0,.08)',
      'border-radius': '14px',
      'box-shadow': '0 14px 44px rgba(0,0,0,.26)',
      'pointer-events': 'auto',
      'box-sizing': 'border-box',
      font: '13px/1.4 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      'z-index': '2147483646'
    });
    editor.addEventListener('mousedown', function (ev) { ev.stopPropagation(); }, false);
    editor.addEventListener('click', function (ev) { ev.stopPropagation(); }, false);

    var inputRow = el('div', '', { display: 'flex', 'align-items': 'center', gap: '8px' });
    var sliders = el('span', '', { color: '#6b7280', display: 'inline-flex', 'flex-shrink': '0' });
    sliders.innerHTML = svgIcon('<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>');
    editorInput = el('input', 'drifox-annot-input', {
      flex: '1', 'min-width': '0', height: '34px', padding: '0 10px', margin: '0',
      border: '1px solid #e5e7eb', 'border-radius': '10px', background: '#ffffff',
      color: '#1f2329', font: '13px/1.3 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      outline: 'none', 'box-sizing': 'border-box'
    });
    editorInput.type = 'text';
    editorInput.placeholder = '描述这些更改…';
    inputRow.appendChild(sliders);
    inputRow.appendChild(editorInput);

    var actionsRow = el('div', '', {
      display: 'flex', 'align-items': 'center', gap: '8px', 'margin-top': '10px'
    });
    var deleteBtn = el('button', 'drifox-annot-delete', {
      width: '30px', height: '30px', padding: '0', margin: '0', border: '0',
      background: 'transparent', color: '#6b7280', cursor: 'pointer',
      display: 'inline-flex', 'align-items': 'center', 'justify-content': 'center'
    });
    deleteBtn.type = 'button';
    deleteBtn.title = '删除标注';
    deleteBtn.innerHTML = svgIcon('<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>');
    deleteBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      if (state.editing) removeItem(state.editing);
    }, true);
    var spacer = el('span', '', { flex: '1' });
    var cancelBtn = el('button', 'drifox-annot-cancel', {
      height: '30px', padding: '0 12px', margin: '0', border: '1px solid #e5e7eb',
      'border-radius': '9px', background: '#ffffff', color: '#1f2329',
      cursor: 'pointer', font: '13px/1 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif'
    });
    cancelBtn.type = 'button';
    cancelBtn.textContent = '取消';
    cancelBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      closeEditor();
    }, true);
    var saveBtn = el('button', 'drifox-annot-save', {
      height: '30px', padding: '0 12px', margin: '0', border: '0',
      'border-radius': '9px', background: '#111827', color: '#ffffff',
      cursor: 'pointer', font: '600 13px/1 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif'
    });
    saveBtn.type = 'button';
    saveBtn.textContent = '保存';
    saveBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      saveEditor();
    }, true);
    actionsRow.appendChild(deleteBtn);
    actionsRow.appendChild(spacer);
    actionsRow.appendChild(cancelBtn);
    actionsRow.appendChild(saveBtn);
    editor.appendChild(inputRow);
    editor.appendChild(actionsRow);

    host.appendChild(layer);
    host.appendChild(hoverBox);
    host.appendChild(toolbar);
    host.appendChild(editor);
    var root = document.documentElement || document.body;
    root.appendChild(host);
  }

  function exit(removeObject) {
    state.active = false;
    state.editing = null;
    state.hidden = false;
    for (var i = 0; i < state.listeners.length; i++) {
      var entry = state.listeners[i];
      try { entry[0].removeEventListener(entry[1], entry[2], true); } catch (e) {}
    }
    state.listeners = [];
    if (host && host.parentNode) host.parentNode.removeChild(host);
    host = null;
    hoverBox = null;
    layer = null;
    toolbar = null;
    editor = null;
    editorInput = null;
    countLabel = null;
    sendButton = null;
    toggleButton = null;
    state.items = [];
    state.nextId = 1;
    if (!removeObject) {
      state.queue = state.queue || [];
    }
  }

  function start() {
    if (state.active && host) return true;
    state.active = true;
    state.hidden = false;
    state.items = [];
    state.nextId = 1;
    state.queue = [];
    state.editing = null;
    buildUi();
    bind(window, 'mousemove', onMove);
    bind(window, 'mousedown', onMouseDown);
    bind(window, 'click', onClick);
    bind(window, 'keydown', onKeyDown);
    bind(window, 'scroll', onScroll);
    bind(window, 'resize', onScroll);
    updateToolbar();
    return true;
  }

  function stop() {
    exit(true);
    try { delete window.__drifoxAnnot; } catch (e) { window.__drifoxAnnot = undefined; }
  }

  function poll() {
    if (!state.queue || !state.queue.length) return null;
    return state.queue.splice(0);
  }

  window.__drifoxAnnot = {
    start: start,
    stop: stop,
    poll: poll
  };
  return start();
})()
