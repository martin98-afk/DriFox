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
