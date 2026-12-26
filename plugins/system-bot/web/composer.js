// Servo 的 textarea 不会把鼠标位置映射到字符，Range 的文字矩形也可能为空。
// 只在拖选期间排版一份不可见文本，按实际字形和换行位置查找 UTF-16 偏移。
// 选区交给 textarea 本身，输入法、撤销、剪贴板和键盘仍使用原生行为。
function installComposerSelection(field) {
  if (typeof document.caretPositionFromPoint === "function" || !Intl.Segmenter) return;
  const chars = new Intl.Segmenter(undefined, {granularity:"grapheme"});
  let drag, composing = false;
  function measure() {
    const value = field.value, style = getComputedStyle(field);
    const box = document.createElement("div"), probe = document.createElement("span");
    box.setAttribute("aria-hidden", "true");
    box.style.cssText = "position:fixed;top:0;left:0;visibility:hidden;pointer-events:none;" +
      "white-space:pre-wrap;overflow-wrap:break-word;box-sizing:border-box;margin:0;border:none;";
    for (const key of ["font", "letterSpacing", "lineHeight", "padding", "tabSize", "wordBreak"]) {
      box.style[key] = style[key];
    }
    box.style.width = field.clientWidth + "px";
    const before = document.createTextNode(""), after = document.createTextNode("");
    box.append(before,probe,after);
    field.getRootNode().append(box);
    const segments = chars.segment(value), memo = new Map();
    function hit(x,y) {
      const area = field.getBoundingClientRect();
      x += field.scrollLeft - area.left;
      y += field.scrollTop - area.top;
      let lo = 0, hi = value.length;
      while (lo < hi) {
        const part = segments.containing((lo + hi) >> 1);
        const first = part.index, last = first + part.segment.length;
        let rect = memo.get(first);
        if (!rect) {
          before.data = value.slice(0, first);
          probe.textContent = part.segment === "\n" ? "\u200b" : part.segment;
          after.data = value.slice(part.segment === "\n" ? first : last);
          rect = probe.getBoundingClientRect();
          memo.set(first, rect);
        }
        const mid = (rect.top + rect.bottom) / 2;
        const dy = y - mid, half = parseFloat(style.lineHeight) / 2;
        if (dy < -half || (dy < half && (part.segment === "\n" || x < (rect.left + rect.right) / 2))) hi = first;
        else lo = last;
      }
      return lo;
    }
    return {box,hit};
  }
  function finish() {
    drag?.box.remove();
    drag = null;
  }
  function extend(end) {
    const start = drag.anchor;
    field.setSelectionRange(Math.min(start,end), Math.max(start,end), start > end ? "backward" : "forward");
  }
  field.addEventListener("compositionstart", () => { composing = true; finish(); });
  field.addEventListener("compositionend", () => composing = false);
  field.addEventListener("input", finish);
  field.addEventListener("blur", finish);
  window.addEventListener("blur", finish);
  field.addEventListener("mousedown", event => {
    finish();
    if (event.button !== 0 || composing || field.disabled || !field.value) return;
    if (event.clientX - field.getBoundingClientRect().left >= field.clientWidth) return;
    event.preventDefault();
    field.focus({preventScroll:true});
    drag = measure();
    const at = drag.hit(event.clientX,event.clientY);
    drag.anchor = event.shiftKey ? (field.selectionDirection === "backward" ? field.selectionEnd : field.selectionStart) : at;
    extend(at);
  });
  window.addEventListener("mousemove", event => {
    if (!drag) return;
    if (!(event.buttons & 1)) return finish();
    const area = field.getBoundingClientRect();
    if (event.clientY < area.top) field.scrollTop -= 24;
    if (event.clientY > area.bottom) field.scrollTop += 24;
    extend(drag.hit(event.clientX,event.clientY));
  }, true);
  window.addEventListener("mouseup", event => {
    if (drag && event.button === 0) extend(drag.hit(event.clientX,event.clientY));
    finish();
  }, true);
}
