# -*- coding: utf-8 -*-
"""探针：流式输出 widget 围栏，看流式中/流式结束时是否装配 iframe。

复现用户描述：流式输出时看不到 widget 渲染，切走会话再回来才看到。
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

FILLER = "\n".join(
    f'  <p style="margin:2px 0;color:#aaa">filler line {i} padding padding padding padding</p>'
    for i in range(14)
)

WIDGET_FENCE = (
    "```widget\n"
    "<style>.nebula-root{color:#b9c7ff}</style>\n"
    "<section style=\"padding:8px;border:1px solid #888;border-radius:8px\">\n"
    "  <h4 style=\"margin:0 0 6px\">图表 One</h4>\n"
    "  <canvas id=\"cv\" style=\"width:100%;height:80px;display:block\"></canvas>\n"
    + FILLER
    + """
</section>
<script>
(function(){
  var c=document.getElementById('cv');
  var x=c.getContext('2d');
  function draw(){
    if(c.width<2){ c.width=c.clientWidth||200; c.height=c.clientHeight||80; }
    var g=x.createLinearGradient(0,0,c.width,c.height);
    g.addColorStop(0,'#534AB7'); g.addColorStop(1,'#D85A30');
    x.fillStyle=g; x.fillRect(0,0,c.width,c.height);
    requestAnimationFrame(draw);
  }
  draw();
})();
</script>
```
"""
)

PROBE_JS = r"""
(function(){
  var ws = document.querySelectorAll('.drifox-widget');
  var f = document.querySelectorAll('.drifox-widget iframe');
  var out = {w: ws.length, f: f.length, info: []};
  for (var i=0;i<f.length;i++){
    out.info.push({
      h: f[i].offsetHeight,
      dfx: f[i].getAttribute('data-dfx-h') || '',
      srcdoc: (f[i].srcdoc || '').length,
      ready: f[i].parentElement && f[i].parentElement.getAttribute('data-widget-ready'),
      connected: f[i].isConnected
    });
  }
  out.note = (window._v2tw && window._v2tw.key) || '';
  return JSON.stringify(out);
})()
"""


def pump(seconds):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        time.sleep(0.01)


def main():
    if servo_host_path() is None:
        print("SKIP: no servo host")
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
        print("FAIL: JS not ready")
        card.cleanup()
        return
    print("js ready, render_v2=", getattr(view, "_render_v2", None))

    def js(script, timeout=10.0):
        box = {}
        view.runJavaScript(script, lambda v: box.setdefault("v", v))
        t0 = time.time()
        while time.time() - t0 < timeout:
            pump(0.01)
            if "v" in box:
                return box["v"]
        return "<timeout>"

    def snap(tag):
        r = js(PROBE_JS)
        print(f"[{tag}] {r}")
        return r

    full = "开头一段正文。\n\n" + WIDGET_FENCE + "\n\n收尾一句。"
    print("total len:", len(full))

    # 按 48 字符/批 模拟流式
    pos = 0
    step = 48
    k = 0
    first_shown_at = None
    while pos < len(full):
        pos = min(len(full), pos + step)
        card.append_text(full[(pos - step):pos], immediate_render=True)
        pump(0.07)
        k += 1
        if k % 10 == 0 or pos >= len(full):
            snap(f"chunk {k} pos={pos}")

    print("--- streaming done, waiting settle ---")
    for i in range(6):
        pump(0.4)
        snap(f"settle {i}")

    print("--- finish_streaming ---")
    card.finish_streaming()
    for i in range(10):
        pump(0.4)
        snap(f"finished {i}")

    # 终态浏览器原始 DOM 片段
    print("html snippet:", js(
        "(function(){var w=document.querySelector('.drifox-widget');"
        "return w ? (w.outerHTML||'').slice(0,300) : 'NONE';})()"
    ))

    card.cleanup()


if __name__ == "__main__":
    main()
