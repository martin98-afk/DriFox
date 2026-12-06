# -*- coding: utf-8 -*-
"""简洁模式分组：流式中 / 完成后两态截图 + 关键几何打印。

用于直观核对组内思考行、流式预览、工具行的左右对齐与行距。

运行：python tests/debug/snap_compact_group_align.py
"""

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
OUT = _ROOT / "tests" / "debug" / "_probe_data"

GEO = r"""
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
  var rows = [];
  var items = document.querySelector('.dfx-group-items');
  if (items) Array.prototype.forEach.call(items.children, function(el){
    var r = el.getBoundingClientRect();
    rows.push({cls: (el.className||'').toString().slice(0,34), top: Math.round(r.top),
               h: Math.round(r.height), textLeft: txtLeft(el)});
  });
  var btn = document.querySelector('.dfx-group-button');
  return {rows: rows, button: btn ? {h: Math.round(btn.getBoundingClientRect().height),
          textLeft: txtLeft(btn)} : null};
})()
"""

def main() -> None:
    init_shared_web_profile()
    reg = UIPluginRegistry()
    UIPluginRegistry.get_instance = staticmethod(lambda: reg)  # type: ignore[assignment]
    PluginConfigStore().set_values(PLUGIN, {"mode_id": "compact"})
    assert reg.load_plugin(PLUGIN, _ROOT / "plugins" / PLUGIN)

    card = MessageCard("assistant")
    card.resize(760, 620)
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
    QTest.qWait(600)
    card.update_tool_streaming("c1", "bash", {"description": "记录旧 tag 位置与新增 commits",
                                             "command": "git tag -l"})
    QTest.qWait(500)
    card.append_tool_result(tool_call_id="c1", tool_name="bash",
                            arguments={"description": "记录旧 tag 位置与新增 commits",
                                       "command": "git tag -l"},
                            result="v0.7.7\nv0.7.8", success=True)
    QTest.qWait(300)
    card.start_new_thinking_block()
    card.append_reasoning("不要乱搞。")
    QTest.qWait(500)
    card.append_tool_result(tool_call_id="r1", tool_name="read",
                            arguments={"path": "CHANGELOG.md"},
                            result="...", success=False)
    QTest.qWait(600)
    js("(function(){var b=document.querySelector('.dfx-group-button');"
       "if(b&&b.getAttribute('aria-expanded')!=='true')b.click();return 1;})()")
    QTest.qWait(800)
    geo1 = js(GEO)
    card.grab().save(str(OUT / "group_streaming.png"))
    print("=== 流式中 ===", flush=True)
    print(geo1, flush=True)

    card.finish_streaming()
    QTest.qWait(2000)
    geo2 = js(GEO)
    card.grab().save(str(OUT / "group_finished.png"))
    print("=== 完成后 ===", flush=True)
    print(geo2, flush=True)
    reg.unload_plugin(PLUGIN)

main()
