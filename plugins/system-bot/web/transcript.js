// Keep the Servo scroll surface and existing message nodes alive between snapshots.
window.driTranscript = function (transcript) {
  let previous = new Map(), selection;
  return function start(context, appearance) {
    if (context !== selection) previous.clear();
    selection = context;
    const signature = line => JSON.stringify([line,appearance(line)]);
    let cursor = transcript.firstChild;
    const next = new Map();
    function append(node) {
      if (node !== cursor) transcript.insertBefore(node, cursor);
      cursor = node.nextSibling;
    }
    function reuse(line) {
      const row = previous.get(line.id);
      if (!row || row.signature !== signature(line)) return false;
      next.set(line.id, row);
      append(row.node);
      return true;
    }
    function add(line, node) {
      const old = previous.get(line.id)?.node;
      if (old) {
        // A delivery badge, tool state or completed response changed. Keep the
        // outer row in place, including the avatar and the streamed Markdown.
        const oldBubble = old.querySelector(".bt-bubble,.bt-ububble");
        const newBubble = node.querySelector(".bt-bubble,.bt-ububble");
        if (oldBubble && newBubble && oldBubble.isEqualNode(newBubble)) newBubble.replaceWith(oldBubble);
        old.replaceChildren(...node.childNodes);
        node = old;
      }
      next.set(line.id, {node, signature: signature(line)});
      append(node);
    }
    return {
      append, add, reuse,
      time(node) {
        if (cursor?.classList.contains("bt-time-sep") && cursor.textContent === node.textContent) append(cursor);
        else append(node);
      },
      finish() {
        while (cursor) {
          const stale = cursor;
          cursor = stale.nextSibling;
          if (!stale.classList.contains("pi-working-status")) stale.remove();
        }
        previous = next;
      }
    };
  };
};

// Update only changed Markdown blocks. Preserve stable text nodes, selection,
// code-block scroll positions, and the renderer’s original copy and link actions.
window.driMarkdown = function patch(target, fresh) {
  if (target.parentElement?.classList.contains("bt-bubble") && fresh.textContent) {
    target.closest(".bt-msg-line")?.removeAttribute("hidden");
  }
  let node = target.firstChild;
  for (const child of [...fresh.childNodes]) {
    if (!node) {
      target.append(child);
      continue;
    }
    const next = node.nextSibling;
    if (!node.isEqualNode(child)) {
      if (node.nodeType === 3 && child.nodeType === 3) {
        if (child.data.startsWith(node.data)) node.appendData(child.data.slice(node.data.length));
        else node.data = child.data;
      } else if (node.nodeName === child.nodeName && node.className === child.className &&
                 /^(DIV|P|UL|OL|LI|PRE|CODE|SPAN|STRONG|EM|BLOCKQUOTE|H[1-6])$/.test(node.nodeName)) {
        if (node.classList.contains("markdown-code")) {
          node.querySelector("button").onclick = child.querySelector("button").onclick;
        }
        patch(node, child);
      } else node.replaceWith(child);
    }
    node = next;
  }
  while (node) {
    const next = node.nextSibling;
    node.remove();
    node = next;
  }
};

// 主对话只挂载一屏及前后的消息。搜索、未读计数、活动和附件仍使用完整记录。
window.driTranscriptWindow = function (scroller, transcript, render) {
  const size = 40, step = 16;
  let key, source = [], start = 0, end = 0, shifting = false;
  function rows() { return [...transcript.querySelectorAll("[data-line-id]")]; }
  function show(index) {
    start = Math.max(0, Math.min(index, source.length - size));
    end = Math.min(start + size, source.length);
  }
  function project(selection, lines, enabled, pinned) {
    const next = enabled && lines.length > size ? lines : [];
    const tail = end === source.length && pinned;
    const first = !tail && key === selection ? source[start]?.id : null;
    key = selection;
    source = next;
    const at = first ? source.findIndex(item => item.id === first) : -1;
    show(at < 0 ? source.length : at);
    return source.length ? source.slice(start, end) : lines;
  }
  function shift(direction) {
    if (shifting || !(direction < 0 ? start > 0 : end < source.length)) return false;
    const entries = rows();
    const anchor = direction < 0 ? entries[0] : entries.at(-1);
    if (!anchor) return false;
    // 以现有气泡为锚，不估算图片、表格或折叠块的高度。
    const y = anchor.getBoundingClientRect().top, previousTop = scroller.scrollTop;
    show(start + direction * step);
    shifting = true;
    try {
      render();
      const kept = anchor.isConnected ? anchor : rows().find(n => n.dataset.lineId === anchor.dataset.lineId);
      if (kept) {
        scroller.scrollTop += kept.getBoundingClientRect().top - y;
        scroller.dispatchEvent(new CustomEvent("drifox-scroll-anchor", { detail: previousTop }));
      }
    } finally {
      shifting = false;
    }
    return true;
  }
  function button(id, label, direction) {
    const item = document.createElement("button");
    item.type = "button";
    item.id = id;
    item.className = "dri-history-page";
    item.textContent = label;
    item.onclick = () => shift(direction);
    return item;
  }
  const earlier = button("dri-earlier", "查看更早的消息", -1);
  const later = button("dri-later", "查看后续消息", 1);
  return {
    project,
    get all() { return source; },
    get hasLater() { return end < source.length; },
    before(cache) { if (start) cache.append(earlier); },
    after(cache) { if (end < source.length) cache.append(later); },
    edge(up) {
      if (!source.length || !scroller.clientHeight) return false;
      const gap = up ? scroller.scrollTop : scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
      return gap < 64 && shift(up ? -1 : 1);
    },
    locate(id) {
      if (source.length) {
        const pos = source.findIndex(item => item.id === id);
        if (pos >= 0 && (pos < start || pos >= end)) {
          show(pos - size / 2);
          render();
        }
      }
      return rows().find(n => n.dataset.lineId === id);
    },
    latest() {
      if (end === source.length) return;
      show(source.length);
      render();
    }
  };
};
