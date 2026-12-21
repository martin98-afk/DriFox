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
    pointMode: false,
    configOpen: false,
    items: [],
    nextId: 1,
    editing: null,
    hoverItem: null,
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
  var pointButton = null;
  var slidersButton = null;
  var deleteButton = null;
  var tagLabel = null;
  var configArea = null;
  var configScroll = null;
  var cursorStyle = null;
  var styleInputs = {};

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
      width: '26px',
      height: '26px',
      padding: '0',
      margin: '0',
      border: '2px solid #ffffff',
      'border-radius': '50% 50% 50% 4px',
      'background-color': BLUE,
      color: '#ffffff',
      font: '600 12px/1 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      display: 'flex',
      'align-items': 'center',
      'justify-content': 'center',
      'box-shadow': '0 2px 10px rgba(0,0,0,.32)',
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
    badge.addEventListener('mouseenter', function () {
      state.hoverItem = item;
      refreshPositions();
    }, false);
    badge.addEventListener('mouseleave', function () {
      if (state.hoverItem === item) state.hoverItem = null;
      refreshPositions();
    }, false);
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
      if (item.kind === 'element' && rect && state.hoverItem === item) {
        var left = rect.left, top = rect.top, width = rect.width, height = rect.height;
        var visible = width > 0 && height > 0 && left < vw && top < vh && left + width > 0 && top + height > 0;
        css(item.boxEl, { display: visible ? 'block' : 'none' });
        if (visible) {
          css(item.boxEl, {
            left: left + 'px', top: top + 'px', width: width + 'px', height: height + 'px'
          });
        }
      } else if (item.kind === 'element') {
        css(item.boxEl, { display: 'none' });
      }
      var px = (item.pageX || 0) - scrollX;
      var py = (item.pageY || 0) - scrollY;
      var onScreen = px >= -20 && py >= -20 && px <= vw + 20 && py <= vh + 20;
      css(item.badgeEl, { display: onScreen ? 'flex' : 'none' });
      if (onScreen) placeBadge(item.badgeEl, px, py);
    }
    if (state.hidden) {
      css(layer, { display: 'none' });
    } else {
      css(layer, { display: 'block' });
    }
  }

  function placeBadge(badge, x, y) {
    if (!badge) return;
    var vw = window.innerWidth || document.documentElement.clientWidth || 1000;
    var left = Math.max(2, Math.min(vw - 30, x - 2));
    if (y < 34) {
      css(badge, {
        left: left + 'px',
        top: Math.max(2, y - 2) + 'px',
        'border-radius': '4px 50% 50% 50%',
        transform: 'none'
      });
    } else {
      css(badge, {
        left: left + 'px',
        top: (y - 26) + 'px',
        'border-radius': '50% 50% 50% 4px',
        transform: 'none'
      });
    }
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
    if (pointButton) {
      css(pointButton, {
        background: state.pointMode ? 'rgba(47,128,237,.45)' : 'transparent',
        color: state.pointMode ? '#ffffff' : '#dcdee3'
      });
      pointButton.title = state.pointMode
        ? '位置标注模式（点击任意位置落点；再点切回元素选择）'
        : '切换位置标注模式（任意位置落点）';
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

  function computedStyleSnapshot(node) {
    var cs = getComputedStyle(node);
    var text = '';
    try {
      text = String(node.innerText != null ? node.innerText : node.textContent || '').trim().slice(0, 400);
    } catch (e) {}
    return {
      text: text,
      color: cs.color || '',
      'background-color': cs.backgroundColor || '',
      opacity: cs.opacity || '',
      'font-family': cs.fontFamily || '',
      'font-size': cs.fontSize || ''
    };
  }

  function addAnnotationAt(clientX, clientY, forcePoint) {
    var target = pickTarget(clientX, clientY);
    var isElement = !forcePoint && !!target && target !== document.body && target !== document.documentElement &&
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
      changes: {},
      saved: false,
      origComputed: isElement ? computedStyleSnapshot(target) : null,
      origStyleAttr: isElement ? target.getAttribute('style') : null,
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
    openEditor(item);
    return item;
  }

  function restoreItemStyle(item) {
    var node = item && item.node;
    if (!node || !document.documentElement.contains(node)) return;
    try {
      if (item.origStyleAttr == null) node.removeAttribute('style');
      else node.setAttribute('style', item.origStyleAttr);
    } catch (e) {}
  }

  function applyItemStyle(item) {
    var node = item && item.node;
    if (!node || !document.documentElement.contains(node)) return;
    restoreItemStyle(item);
    var changes = item.changes || {};
    var keys = ['color', 'background-color', 'opacity', 'font-family', 'font-size'];
    for (var i = 0; i < keys.length; i++) {
      var key = keys[i];
      var val = changes[key];
      if (val != null && String(val).trim() !== '') {
        try { node.style.setProperty(key, String(val).trim(), 'important'); } catch (e) {}
      }
    }
  }

  function removeItem(item) {
    restoreItemStyle(item);
    if (state.hoverItem === item) state.hoverItem = null;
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
    state.configOpen = false;
    if (editor) css(editor, { display: 'none' });
  }

  function updateSwatch(key, value) {
    var swatch = styleInputs['__swatch_' + key];
    if (!swatch) return;
    try {
      swatch.style.setProperty('background', String(value || 'transparent'), 'important');
    } catch (e) {}
  }

  function setStyleInputs(item) {
    var value = function (key) {
      if (item.changes && item.changes[key] != null) return item.changes[key];
      return (item.origComputed && item.origComputed[key]) || '';
    };
    for (var key in styleInputs) {
      if (!Object.prototype.hasOwnProperty.call(styleInputs, key) || key.indexOf('__') === 0) continue;
      var input = styleInputs[key];
      if (!input) continue;
      var valueText = String(value(key));
      if (input.tagName === 'SELECT') {
        var found = false;
        for (var i = 0; i < input.options.length; i++) {
          if (input.options[i].value === valueText) { found = true; break; }
        }
        if (!found && valueText) {
          try {
            var opt = document.createElement('option');
            opt.value = valueText;
            opt.textContent = String(valueText).split(',')[0].replace(/["']/g, '').trim().slice(0, 24) || valueText;
            input.appendChild(opt);
          } catch (e) {}
        }
      }
      input.value = valueText;
      if (key === 'color' || key === 'background-color') updateSwatch(key, input.value);
    }
  }

  function positionEditor(item) {
    if (!editor || !item) return;
    var px = item.clientX || 100, py = item.clientY || 100;
    var vw = window.innerWidth || 1000, vh = window.innerHeight || 800;
    var w = 300, h = editor.offsetHeight || 180;
    var x = px - w - 16;
    if (x < 10) x = px + 32;
    x = Math.max(10, Math.min(vw - w - 10, x));
    var y = Math.max(10, Math.min(vh - h - 10, py - 26));
    css(editor, { left: x + 'px', top: y + 'px' });
  }

  function openEditor(item) {
    if (!editor) return;
    if (state.editing && state.editing !== item) {
      saveEditor();
    }
    state.editing = item;
    state.configOpen = false;
    editorInput.value = item.comment || '';
    var isElement = item.kind === 'element';
    if (tagLabel) tagLabel.textContent = isElement && item.node && item.node.tagName ? item.node.tagName.toLowerCase() : '';
    if (deleteButton) css(deleteButton, { display: item.saved ? 'inline-flex' : 'none' });
    if (slidersButton) {
      css(slidersButton, { display: isElement ? 'inline-flex' : 'none', background: 'transparent', color: '#6b7280' });
      slidersButton.title = '展开样式配置';
    }
    if (configArea) css(configArea, { display: 'none' });
    if (isElement) setStyleInputs(item);
    css(editor, { display: 'block' });
    positionEditor(item);
    editorInput.focus();
  }

  function toggleConfig() {
    var item = state.editing;
    if (!item || item.kind !== 'element') return;
    state.configOpen = !state.configOpen;
    if (configArea) css(configArea, { display: state.configOpen ? 'block' : 'none' });
    if (slidersButton) {
      css(slidersButton, {
        background: state.configOpen ? 'rgba(17,24,39,.08)' : 'transparent',
        color: state.configOpen ? '#111827' : '#6b7280'
      });
      slidersButton.title = state.configOpen ? '收起样式配置' : '展开样式配置';
    }
    positionEditor(item);
  }

  function readEditorIntoItem() {
    var item = state.editing;
    if (!item) return;
    item.comment = String(editorInput.value || '').trim();
    if (item.kind === 'element' && item.origComputed) {
      var next = {};
      for (var key in styleInputs) {
        if (!Object.prototype.hasOwnProperty.call(styleInputs, key) || key.indexOf('__') === 0) continue;
        var input = styleInputs[key];
        if (!input) continue;
        var val = String(input.value || '').trim();
        var orig = String(item.origComputed[key] || '').trim();
        if (val !== '' && val !== orig) next[key] = val;
      }
      item.changes = next;
    }
    if (item.badgeEl) {
      var changed = item.changes && Object.keys(item.changes).length;
      item.badgeEl.title = item.comment || (changed ? '点击编辑批注/样式' : '点击编辑批注');
    }
  }

  function hasAnnotationContent(item) {
    if (!item) return false;
    if (String(item.comment || '').trim()) return true;
    var changes = item.changes || {};
    for (var key in changes) {
      if (Object.prototype.hasOwnProperty.call(changes, key) && String(changes[key] || '').trim()) return true;
    }
    return false;
  }

  function saveEditor(close) {
    if (!state.editing) return;
    var item = state.editing;
    readEditorIntoItem();
    if (!hasAnnotationContent(item)) {
      removeItem(item);
      return;
    }
    applyItemStyle(item);
    item.saved = true;
    if (close !== false) {
      closeEditor();
      refreshPositions();
    }
  }

  function cancelEditor() {
    var item = state.editing;
    if (!item) return;
    if (!hasAnnotationContent(item)) {
      removeItem(item);
      return;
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
      changes: item.changes || {},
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
    if (state.editing) saveEditor(false);
    var targets = [];
    for (var t = 0; t < state.items.length; t++) {
      if (hasAnnotationContent(state.items[t])) targets.push(state.items[t]);
    }
    if (!targets.length) return;
    var payload = [];
    for (var i = 0; i < targets.length; i++) payload.push(serializeItem(targets[i], i));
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
    if (state.hidden || state.pointMode) {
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
      saveEditor();
      return;
    }
    addAnnotationAt(ev.clientX, ev.clientY, !!(state.pointMode || ev.altKey));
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
        cancelEditor();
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
      b.addEventListener('mouseleave', function () {
        if (b === pointButton && state.pointMode) {
          css(b, { background: 'rgba(47,128,237,.45)', color: '#ffffff' });
        } else {
          css(b, { background: 'transparent' });
        }
      }, true);
      b.addEventListener('mousedown', function (ev) { ev.stopPropagation(); }, false);
      return b;
    }
    toolbar.addEventListener('click', function (ev) { ev.stopPropagation(); }, false);
    toolbar.addEventListener('mousedown', function (ev) { ev.stopPropagation(); }, false);
    pointButton = toolButton('drifox-annot-point', '切换位置标注模式（任意位置落点）',
      svgIcon('<circle cx="12" cy="12" r="6.5"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/><circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/>'));
    pointButton.addEventListener('click', function () {
      state.pointMode = !state.pointMode;
      if (state.pointMode) hideHover();
      updateToolbar();
    }, true);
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
      for (var i = 0; i < state.items.length; i++) restoreItemStyle(state.items[i]);
      state.items = [];
      state.hoverItem = null;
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
    toolbar.appendChild(pointButton);
    toolbar.appendChild(toggleButton);
    toolbar.appendChild(clearButton);
    toolbar.appendChild(sendButton);
    toolbar.appendChild(closeButton);

    editor = el('div', 'drifox-annot-editor', {
      position: 'absolute',
      display: 'none',
      width: '300px',
      padding: '0',
      background: 'transparent',
      color: '#1f2329',
      border: '0',
      'border-radius': '0',
      'box-shadow': 'none',
      'pointer-events': 'auto',
      'box-sizing': 'border-box',
      font: '13px/1.4 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      'z-index': '2147483646'
    });
    editor.addEventListener('mousedown', function (ev) { ev.stopPropagation(); }, false);
    editor.addEventListener('click', function (ev) { ev.stopPropagation(); }, false);

    var inputRow = el('div', 'drifox-annot-editor-row', {
      display: 'flex', 'align-items': 'center', gap: '4px',
      height: '46px', padding: '0 8px', background: '#ffffff',
      border: '1px solid rgba(0,0,0,.06)', 'border-radius': '23px',
      'box-shadow': '0 12px 34px rgba(0,0,0,.18)',
      'box-sizing': 'border-box'
    });
    deleteButton = el('button', 'drifox-annot-delete', {
      width: '28px', height: '28px', padding: '0', margin: '0', border: '0',
      background: 'transparent', color: '#9ca3af', cursor: 'pointer',
      display: 'none', 'align-items': 'center', 'justify-content': 'center',
      'flex-shrink': '0', 'border-radius': '50%'
    });
    deleteButton.type = 'button';
    deleteButton.title = '删除标注';
    deleteButton.innerHTML = svgIcon('<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>');
    deleteButton.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      if (state.editing) removeItem(state.editing);
    }, true);
    slidersButton = el('button', 'drifox-annot-config-toggle', {
      width: '30px', height: '30px', padding: '0', margin: '0',
      border: '0', 'border-radius': '50%', background: 'transparent',
      color: '#6b7280', display: 'inline-flex', 'align-items': 'center',
      'justify-content': 'center', cursor: 'pointer', 'flex-shrink': '0',
      'box-sizing': 'border-box'
    });
    slidersButton.type = 'button';
    slidersButton.title = '展开样式配置';
    slidersButton.innerHTML = svgIcon('<path d="M4 8h8M16 8h4M4 16h2M10 16h10"/><circle cx="14" cy="8" r="2"/><circle cx="8" cy="16" r="2"/>');
    slidersButton.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      toggleConfig();
    }, true);
    editorInput = el('input', 'drifox-annot-input', {
      flex: '1', 'min-width': '0', height: '34px', padding: '0 4px', margin: '0',
      border: '0', background: 'transparent', color: '#1f2329',
      font: '13.5px/1.3 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
      outline: 'none', 'box-sizing': 'border-box'
    });
    editorInput.type = 'text';
    editorInput.placeholder = '添加评论…';
    var saveBtn = el('button', 'drifox-annot-save', {
      width: '32px', height: '32px', padding: '0', margin: '0', border: '0',
      'border-radius': '50%', background: '#b9bfc7', color: '#ffffff',
      cursor: 'pointer', display: 'inline-flex', 'align-items': 'center',
      'justify-content': 'center', 'flex-shrink': '0', 'box-sizing': 'border-box'
    });
    saveBtn.type = 'button';
    saveBtn.title = '保存标注';
    saveBtn.innerHTML = svgIcon('<path d="M5 12.5l4.3 4.3L19 7"/>');
    saveBtn.addEventListener('mouseenter', function () { css(saveBtn, { background: '#2f80ed' }); }, false);
    saveBtn.addEventListener('mouseleave', function () { css(saveBtn, { background: '#b9bfc7' }); }, false);
    saveBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      saveEditor();
    }, true);
    inputRow.appendChild(deleteButton);
    inputRow.appendChild(slidersButton);
    inputRow.appendChild(editorInput);
    inputRow.appendChild(saveBtn);

    function makeStyleInput(key, placeholder) {
      var input = el('input', 'drifox-annot-style-input', {
        flex: '1', 'min-width': '0', height: '28px', padding: '0 8px', margin: '0',
        border: '1px solid #e5e7eb', 'border-radius': '8px', background: '#ffffff',
        color: '#1f2329', font: '12.5px/1.2 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
        outline: 'none', 'box-sizing': 'border-box'
      });
      input.type = 'text';
      input.placeholder = placeholder || '';
      input.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          ev.stopPropagation();
          saveEditor();
        }
      }, false);
      styleInputs[key] = input;
      return input;
    }

    function makeColorInput(key) {
      var wrap = el('div', '', { flex: '1', display: 'flex', gap: '7px', 'align-items': 'center', 'min-width': '0' });
      var swatch = el('span', 'drifox-annot-swatch', {
        width: '24px', height: '24px', 'border-radius': '50%', border: '1px solid #d1d5db',
        background: '#000000', 'flex-shrink': '0', display: 'inline-block', 'box-sizing': 'border-box'
      });
      styleInputs['__swatch_' + key] = swatch;
      var input = makeStyleInput(key, key === 'color' ? 'rgb(0, 0, 0)' : 'rgba(0, 0, 0, 0)');
      input.addEventListener('input', function () { updateSwatch(key, input.value); }, false);
      wrap.appendChild(swatch);
      wrap.appendChild(input);
      return wrap;
    }

    function makeFontSelect() {
      var arrow = 'url("data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' width=\'10\' height=\'6\' viewBox=\'0 0 10 6\'%3E%3Cpath d=\'M1 1l4 4 4-4\' fill=\'none\' stroke=\'%236b7280\' stroke-width=\'1.6\' stroke-linecap=\'round\' stroke-linejoin=\'round\'/%3E%3C/svg%3E")';
      var select = el('select', 'drifox-annot-style-select', {
        flex: '1', 'min-width': '0', height: '28px', 'max-height': '28px', padding: '0 24px 0 8px', margin: '0',
        border: '1px solid #e5e7eb', 'border-radius': '8px', background: '#ffffff',
        color: '#1f2329', font: '12.5px/26px -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif',
        outline: 'none', 'box-sizing': 'border-box', overflow: 'hidden',
        'white-space': 'nowrap', 'text-overflow': 'ellipsis',
        '-webkit-appearance': 'none', appearance: 'none', cursor: 'pointer',
        'background-image': arrow, 'background-repeat': 'no-repeat',
        'background-position': 'right 8px center', 'background-size': '10px 6px'
      });
      var options = ['inherit', 'Microsoft YaHei, sans-serif', 'PingFang SC, sans-serif', 'Segoe UI, sans-serif', 'Arial, sans-serif', 'Georgia, serif', 'monospace'];
      for (var i = 0; i < options.length; i++) {
        var opt = document.createElement('option');
        opt.value = options[i];
        opt.textContent = options[i] === 'inherit' ? '继承' : options[i].split(',')[0].replace(/['"]/g, '');
        select.appendChild(opt);
      }
      select.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') { ev.preventDefault(); ev.stopPropagation(); saveEditor(); }
      }, false);
      styleInputs['font-family'] = select;
      return select;
    }

    function styleRow(label, control) {
      var row = el('div', '', {
        display: 'flex', 'align-items': 'center', gap: '10px', padding: '5px 10px'
      });
      var lab = el('span', '', {
        width: '64px', 'flex-shrink': '0', color: '#6b7280',
        font: '12.5px/1.2 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif'
      });
      lab.textContent = label;
      row.appendChild(lab);
      row.appendChild(control);
      return row;
    }

    configArea = el('div', 'drifox-annot-config', {
      display: 'none', 'margin-top': '8px', background: '#ffffff',
      border: '1px solid rgba(0,0,0,.07)', 'border-radius': '12px',
      'box-shadow': '0 12px 34px rgba(0,0,0,.16)', overflow: 'hidden',
      'box-sizing': 'border-box'
    });
    var tagRow = el('div', '', {
      display: 'flex', 'align-items': 'center', 'justify-content': 'space-between',
      height: '34px', padding: '0 12px', background: '#f5f6f8', color: '#4b5563',
      'border-radius': '0', 'box-sizing': 'border-box'
    });
    tagLabel = el('span', 'drifox-annot-tag', {
      color: '#374151', font: '500 12.5px/1.2 Menlo, Consolas, monospace'
    });
    var dots = el('span', '', { color: '#9ca3af', 'letter-spacing': '1px', 'font-size': '12px' });
    dots.textContent = '⋮⋮';
    tagRow.appendChild(tagLabel);
    tagRow.appendChild(dots);
    configScroll = el('div', 'drifox-annot-config-scroll', {
      'max-height': '196px', 'overflow-y': 'auto', padding: '3px 0',
      border: '0', 'border-radius': '0',
      'box-sizing': 'border-box', background: '#ffffff'
    });
    configScroll.appendChild(styleRow('文本', makeStyleInput('text', '文本内容')));
    configScroll.appendChild(styleRow('文本颜色', makeColorInput('color')));
    configScroll.appendChild(styleRow('背景', makeColorInput('background-color')));
    configScroll.appendChild(styleRow('Opacity', makeStyleInput('opacity', '1')));
    configScroll.appendChild(styleRow('字体', makeFontSelect()));
    configScroll.appendChild(styleRow('字号', makeStyleInput('font-size', '14px')));
    configArea.appendChild(tagRow);
    configArea.appendChild(configScroll);

    editor.appendChild(inputRow);
    editor.appendChild(configArea);

    host.appendChild(layer);
    host.appendChild(hoverBox);
    host.appendChild(toolbar);
    host.appendChild(editor);
    var root = document.documentElement || document.body;
    root.appendChild(host);

    var cursorSvg = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M12 2v7M12 15v7M2 12h7M15 12h7" stroke="#ffffff" stroke-width="4.5" stroke-linecap="round"/><path d="M12 2v7M12 15v7M2 12h7M15 12h7" stroke="#2f80ed" stroke-width="2" stroke-linecap="round"/><circle cx="12" cy="12" r="1.8" fill="#2f80ed"/></svg>';
    var cursorCss = 'url("data:image/svg+xml;charset=utf-8,' + encodeURIComponent(cursorSvg) + '") 12 12, crosshair';
    cursorStyle = document.createElement('style');
    cursorStyle.id = 'drifox-annot-cursor-style';
    cursorStyle.textContent = 'html, body, body * { cursor: ' + cursorCss + ' !important; }' +
      '#drifox-annot-host, #drifox-annot-host * { cursor: default !important; }' +
      '#drifox-annot-host button, #drifox-annot-host .drifox-annot-badge { cursor: pointer !important; }' +
      '#drifox-annot-host input { cursor: text !important; }';
    root.appendChild(cursorStyle);
  }

  function exit(removeObject) {
    state.active = false;
    state.editing = null;
    state.hoverItem = null;
    state.hidden = false;
    state.pointMode = false;
    state.configOpen = false;
    for (var i = 0; i < state.listeners.length; i++) {
      var entry = state.listeners[i];
      try { entry[0].removeEventListener(entry[1], entry[2], true); } catch (e) {}
    }
    state.listeners = [];
    for (var j = 0; j < state.items.length; j++) restoreItemStyle(state.items[j]);
    if (cursorStyle && cursorStyle.parentNode) cursorStyle.parentNode.removeChild(cursorStyle);
    cursorStyle = null;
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
    pointButton = null;
    slidersButton = null;
    deleteButton = null;
    tagLabel = null;
    configArea = null;
    configScroll = null;
    styleInputs = {};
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
    state.pointMode = false;
    state.configOpen = false;
    state.items = [];
    state.nextId = 1;
    state.queue = [];
    state.editing = null;
    state.hoverItem = null;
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
