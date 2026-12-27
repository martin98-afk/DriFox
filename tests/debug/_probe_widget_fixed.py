# -*- coding: utf-8 -*-
"""探针四：修复后验证——多 widget 流式追加时上方 iframe 是否被销毁。

与探针三轮次相同，但：
  - 每个阶段连续采样（而非单点），记录 iframe 数量随时间的曲线
  - 沿用销毁钩子，统计窗口内 iframe 销毁次数
  - 判定口径：稳定后 iframe 数 == widget 数，且窗口内 remIframe == 0
"""

import json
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
  window.__kill.push({kind: kind, n: k, at: performance.now()|0, extra: extra||'',
                      stack: st.split('\n').slice(2, 8).join(' | ')});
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
        print("SKIP")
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

    def sample(tag, dur=4.0, step=0.4):
        """连续采样 iframe 数量，返回轨迹。"""
        traj = []
        t0 = time.time()
        while time.time() - t0 < dur:
            pump(step)
            n = js("document.querySelectorAll('.drifox-widget').length")
            f = js("document.querySelectorAll('.drifox-widget iframe').length")
            traj.append((round(time.time() - t0, 1), n, f))
        print(f"{tag}: {traj}")
        return traj

    card.append_text("# 标题\n\n先来第一个。\n\n" + WIDGET_FENCE.format(n=1), immediate_render=True)
    sample("#1 落定", 5.0)

    js("window.__kill.length = 0; 'cleared'")

    card.append_text("\n\n第二个。\n\n" + WIDGET_FENCE.format(n=2), immediate_render=True)
    sample("#2 追加中", 5.5)

    card.append_text("\n\n第三个。\n\n" + WIDGET_FENCE.format(n=3), immediate_render=True)
    sample("#3 追加中", 5.5)

    kills = js("JSON.stringify(window.__kill)")
    arr = json.loads(kills) if kills and kills != "<timeout>" else []
    print(f"\n=== 窗口内 iframe 销毁次数: {sum(k['n'] for k in arr)} ===")
    for k in arr:
        print(f"  {k['kind']} n={k['n']} host={k['extra']} stack={k['stack'][:200]}")

    card.finish_streaming()
    sample("finished", 3.0)

    card.cleanup()


if __name__ == "__main__":
    main()
