# -*- coding: utf-8 -*-
"""探针三：抓 iframe 被销毁时的调用栈，确定凶手是哪条 JS 路径。

探针二已确认：流式追加第 2/3 个 widget 时出现 remIframe:2，旧 iframe 被真实
销毁（不是"看不见"，是节点没了）。moveBefore 能力本身可用（探针一 moved=true）。

本探针在页面里劫持三条移除入口，命中时记录 JS 调用栈：
  - Element.prototype.remove
  - Node.prototype.removeChild
  - Element.prototype.replaceChild
  - innerHTML setter（清空时同样会销毁子树）

只读运行，不改产品代码。
"""

import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
os.environ.setdefault("DRIFOX_DATA_DIR", str(_ROOT / ".drifox-test"))

from PyQt5.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([*sys.argv, "-platform", "offscreen"])

from plugins.qt_frontend.widgets.message_card import MessageCard  # noqa: E402
from plugins.qt_frontend.widgets.servo_view import servo_host_path  # noqa: E402


WIDGET_FENCE = """```widget
<section style="padding:8px;border:1px solid #888;border-radius:8px">
  <h4 style="margin:0 0 6px">图表 {n}</h4>
  <canvas id="cv{n}" style="width:100%;height:80px;display:block"></canvas>
</section>
<script>
(function(){{
  var c=document.getElementById('cv{n}');
  var x=c.getContext('2d');
  function draw(){{
    if(c.width<2){{ c.width=c.clientWidth||200; c.height=c.clientHeight||80; }}
    var g=x.createLinearGradient(0,0,c.width,c.height);
    g.addColorStop(0,'#534AB7'); g.addColorStop(1,'#D85A30');
    x.fillStyle=g; x.fillRect(0,0,c.width,c.height);
    requestAnimationFrame(draw);
  }}
  draw();
}})();
</script>
```
"""

TRACE_HOOK = r"""
window.__kill = [];
function _hasIframe(n){
  if (!n || n.nodeType !== 1) return false;
  if (n.tagName === 'IFRAME') return true;
  try { return !!n.querySelector('iframe'); } catch(e){ return false; }
}
function _iframesIn(n){
  var c = 0;
  if (!n || n.nodeType !== 1) return 0;
  if (n.tagName === 'IFRAME') c = 1;
  try { c += n.querySelectorAll('iframe').length; } catch(e){}
  return c;
}
function _rec(kind, n, extra){
  var k = _iframesIn(n);
  if (!k) return;
  var st = '';
  try { st = (new Error()).stack || ''; } catch(e){}
  if (window.__kill.length < 60) {
    window.__kill.push({ kind: kind, n: k, at: performance.now()|0, extra: extra||'', stack: st.split('\n').slice(2, 9).join('\n') });
  }
}
var _remove = Element.prototype.remove;
Element.prototype.remove = function(){
  _rec('remove', this, this.className || this.tagName);
  return _remove.apply(this, arguments);
};
var _rc = Node.prototype.removeChild;
Node.prototype.removeChild = function(c){
  _rec('removeChild', c, (this.id||this.className||this.tagName));
  return _rc.apply(this, arguments);
};
var _rpc = Node.prototype.replaceChild;
Node.prototype.replaceChild = function(nw, old){
  _rec('replaceChild', old, (this.id||this.className||this.tagName));
  return _rpc.apply(this, arguments);
};
var _ihtml = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
if (_ihtml && _ihtml.set) {
  Object.defineProperty(Element.prototype, 'innerHTML', {
    configurable: true,
    get: _ihtml.get,
    set: function(v){
      var had = 0;
      try { had = this.querySelectorAll('iframe').length; } catch(e){}
      if (had) _rec('innerHTML', this, v === '' ? '(清空)' : '(覆盖)');
      return _ihtml.set.call(this, v);
    }
  });
}
'killed-hooked'
"""


def pump(seconds):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        time.sleep(0.01)


def main():
    if servo_host_path() is None:
        print("SKIP: 没有 drifox-servo-host")
        return

    card = MessageCard("assistant", animate_entry=False)
    card.resize(720, 520)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    view = card.viewer

    t0 = time.time()
    while time.time() - t0 < 25:
        pump(0.05)
        if getattr(view, "_is_js_ready", False):
            break
    if not getattr(view, "_is_js_ready", False):
        print("FAIL: JS 未就绪")
        card.cleanup()
        return

    def js(script, timeout=10.0):
        box = {}
        view.runJavaScript(script, lambda v: box.setdefault("v", v))
        t0 = time.time()
        while time.time() - t0 < timeout:
            pump(0.01)
            if "v" in box:
                return box["v"]
        return "<timeout>"

    print("hook:", js(TRACE_HOOK))

    # 直接走非流式路径：一次性渲染 1 个 widget，等它完成，再追加第二个。
    # 这是用户真实场景（回答已落地后继续追加图表）的等价形态。
    card.append_text("# 标题\n\n先来第一个。\n\n" + WIDGET_FENCE.format(n=1), immediate_render=True)
    pump(3.0)
    print("after#1 widgets:", js("document.querySelectorAll('.drifox-widget').length"))
    print("after#1 iframes:", js("document.querySelectorAll('.drifox-widget iframe').length"))

    js("window.__kill.length = 0; 'cleared'")

    card.append_text("\n\n第二个。\n\n" + WIDGET_FENCE.format(n=2), immediate_render=True)
    pump(3.5)
    print("after#2 iframes:", js("document.querySelectorAll('.drifox-widget iframe').length"))

    kills = js("JSON.stringify(window.__kill)")
    print("\n=== 命中 iframe 销毁的调用栈 ===")
    try:
        import json as _json
        for i, k in enumerate(_json.loads(kills)):
            print(f"\n[{i}] {k['kind']} 影响 {k['n']} 个 iframe  host={k['extra']}")
            for line in str(k.get("stack", "")).split("\n"):
                if line.strip():
                    print("    " + line.strip()[:160])
    except Exception as e:
        print("parse fail:", e, kills[:2000])

    card.cleanup()


if __name__ == "__main__":
    main()
