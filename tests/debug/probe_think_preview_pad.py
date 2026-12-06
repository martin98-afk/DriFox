# -*- coding: utf-8 -*-
"""简洁模式思考预览：流式中 / 完成后 的左右内边距与内容左缘量测。

关注点：流式态 .think-streaming-live / .v2-live-text.think-compact 的 padding 是 0，
完成态 .think-compact 是 4px 10px，两者内容左缘错开 10px。量实际盒与首字符位置。

运行：python tests/debug/probe_think_preview_pad.py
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
  function snap(sel){
    var el = document.querySelector(sel);
    if (!el) return null;
    var r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return {sel: sel, left: Math.round(r.left*100)/100, right: Math.round((r.right)*100)/100,
            w: Math.round(r.width*100)/100, h: Math.round(r.height*100)/100,
            pad: cs.padding, textLeft: txtLeft(el), textIndent: cs.textIndent,
            marginLeft: cs.marginLeft};
  }
  return {
    streamingLive: snap('.think-streaming-live'),
    liveText: snap('.v2-live-text.think-compact'),
    streamingBlock: snap('.think-streaming'),
    compact: snap('.think-compact[data-block-key]'),
    toolSummary: snap('.tool-block__summary'),
    groupBody: snap('.dfx-group-body'),
    groupItems: snap('.dfx-group-items'),
    contentPlaceholder: snap('#content-placeholder')
  };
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
    card.append_reasoning("改为拆前导标点。")
    QTest.qWait(900)
    during = js(JS)
    print("=== 流式中 ===", flush=True)
    print(json.dumps(during, ensure_ascii=False, indent=2), flush=True)

    card.append_tool_result(tool_call_id="r1", tool_name="read",
                           arguments={"path": "app/widgets/render/group_dom.py"},
                           result="ok", success=True)
    QTest.qWait(400)
    card.finish_streaming()
    QTest.qWait(1600)
    js("(function(){var b=document.querySelector('.dfx-group-button');"
       "if(b&&b.getAttribute('aria-expanded')!=='true')b.click();return 1;})()")
    QTest.qWait(700)
    after = js(JS)
    print("=== 完成后 ===", flush=True)
    print(json.dumps(after, ensure_ascii=False, indent=2), flush=True)

    out = _ROOT / "tests" / "debug" / "_probe_data" / "think_preview_pad.json"
    io.open(out, "w", encoding="utf-8").write(
        json.dumps({"streaming": during, "finished": after}, ensure_ascii=False, indent=2))
    print("->", out, flush=True)
    reg.unload_plugin(PLUGIN)

main()
