# -*- coding: utf-8 -*-
"""简洁模式流式思考预览：DOM 结构与左右边距逐层量测。

目标：确认流式期间「思考图标 + 预览文字 + 代码块」这几个节点是谁、各在哪一层、
左右 padding 与首字符横向位置是多少，为统一内边距提供依据。

运行：python tests/debug/probe_think_stream_dom.py
"""

import io
import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
os.environ.setdefault("DRIFOX_DATA_DIR", str(_ROOT / ".drifox-test"))
os.environ["DRIFOX_NO_CODEBUDDY_REFRESH"] = "1"
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication.instance() or QApplication([*sys.argv, "-platform", "offscreen"])

from app.core.infra.webengine_profile import init_shared_web_profile  # noqa: E402
from app.plugins.managers.plugin_config_store import PluginConfigStore  # noqa: E402
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry  # noqa: E402
from app.widgets.message_card import MessageCard  # noqa: E402

PLUGIN = "system-message-output"

JS = r"""
(function(){
  function txtLeft(el){
    var w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, null), n;
    while ((n = w.nextNode())) {
      if (!n.nodeValue || !n.nodeValue.trim()) continue;
      var r = document.createRange(); r.selectNodeContents(n);
      var rs = r.getClientRects(); if (!rs.length) continue;
      return Math.round(rs[0].left * 100) / 100;
    }
    return null;
  }
  function info(el){
    if (!el) return null;
    var r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return {
      cls: (el.className || '').toString().slice(0, 48),
      tag: el.tagName,
      left: Math.round(r.left*100)/100, right: Math.round(r.right*100)/100,
      w: Math.round(r.width*100)/100, h: Math.round(r.height*100)/100,
      pad: cs.padding, mar: cs.margin, disp: cs.display,
      textLeft: txtLeft(el)
    };
  }
  var root = document.querySelector('.dfx-group-body') || document.getElementById('content-placeholder');
  var out = {chain: [], html: ''};
  var node = document.querySelector('.v2-live-text.think-compact');
  if (node) {
    var p = node;
    while (p && p !== document.body) {
      out.chain.push(info(p));
      p = p.parentElement;
    }
    out.nodeInner = node.innerHTML.slice(0, 600);
    // 逐个子节点的横向位置，找出图标与文字的来源
    out.children = Array.prototype.map.call(node.children, info);
    out.childTextLefts = Array.prototype.map.call(node.children, function(c){
      return [c.tagName, txtLeft(c)];
    });
  }
  if (root) {
    out.rootKids = Array.prototype.map.call(root.children, info);
  }
  out.groupItems = root && root.firstElementChild
    ? Array.prototype.map.call(root.firstElementChild.children, info) : null;
  return out;
})()
"""

def main() -> None:
    init_shared_web_profile()
    reg = UIPluginRegistry()
    UIPluginRegistry.get_instance = staticmethod(lambda: reg)  # type: ignore[assignment]
    PluginConfigStore().set_values(PLUGIN, {"mode_id": "compact"})
    assert reg.load_plugin(PLUGIN, _ROOT / "plugins" / PLUGIN)

    card = MessageCard("assistant")
    card.resize(900, 700)
    card.show()
    card.ensure_rendered()
    for _ in range(80):
        QTest.qWait(200)
        if card.viewer is not None and getattr(card.viewer, "_is_js_ready", False):
            break
    viewer = card.viewer
    assert viewer is not None and viewer._is_js_ready
    js = lambda expr: viewer._run_js_sync(expr, timeout_ms=5000)

    card.start_streaming_anim()
    QTest.qWait(200)
    card.append_reasoning("改为拆前导标点。\n```python\nreturn label, f\"，{failed} {unit} 失败\"\n```\n返回 。")
    QTest.qWait(1200)
    data = js(JS)
    out = _ROOT / "tests" / "debug" / "_probe_data" / "think_stream_dom.json"
    io.open(out, "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False, indent=2))
    print("->", out, flush=True)
    reg.unload_plugin(PLUGIN)

main()
