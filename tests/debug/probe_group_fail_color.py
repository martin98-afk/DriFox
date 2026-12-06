# -*- coding: utf-8 -*-
"""简洁模式分组标题「失败计数」配色量测。

关注点：摘要文案 "…另有 3 次操作，1 次失败" 中，前导逗号应跟摘要同色（--text-muted），
只有 "1 次失败" 走 --danger。用 getComputedStyle 取实际计算色，不靠读 CSS 推断。

运行：python tests/debug/probe_group_fail_color.py
"""

import io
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

MEASURE_JS = r"""
(function(){
  var b = document.querySelector('.dfx-group-button');
  if (!b) return {err: 'no button'};
  var label = b.querySelector('.dfx-group-label');
  var fail = b.querySelector('.dfx-group-fail');
  var probe = document.createElement('span');
  probe.style.cssText = 'color:var(--text-muted)';
  b.appendChild(probe);
  var muted = getComputedStyle(probe).color;
  probe.style.cssText = 'color:var(--danger)';
  var danger = getComputedStyle(probe).color;
  probe.remove();
  var out = {
    text: b.textContent,
    labelText: label ? label.textContent : null,
    labelColor: label ? getComputedStyle(label).color : null,
    failText: fail ? fail.textContent : null,
    failColor: fail ? getComputedStyle(fail).color : null,
    muted: muted,
    danger: danger,
    failFirstChar: fail && fail.textContent ? fail.textContent.charAt(0) : null
  };
  // 逐字符取色：把失败片段按字符包进 Range 量实际渲染色
  if (fail) {
    var chars = [];
    var node = fail.firstChild;
    if (node && node.nodeType === 3) {
      for (var i = 0; i < node.nodeValue.length; i++) {
        var r = document.createRange();
        r.setStart(node, i); r.setEnd(node, i + 1);
        var sp = document.createElement('span');
        r.surroundContents(sp);
        chars.push([sp.textContent, getComputedStyle(sp).color]);
        var parent = sp.parentNode;
        parent.insertBefore(document.createTextNode(sp.textContent), sp);
        parent.removeChild(sp);
        parent.normalize();
        node = fail.firstChild;
      }
    }
    out.failChars = chars;
  }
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

    card.set_content([
        {"type": "text", "text": "先定位渲染代码。\n\n"},
        {"type": "tool_result", "name": "read", "tool_call_id": "r1",
         "arguments": {"path": "a.py"}, "result": "ok", "success": True},
        {"type": "tool_result", "name": "read", "tool_call_id": "r2",
         "arguments": {"path": "b.py"}, "result": "boom", "success": False},
        {"type": "text", "text": "再检查一下。\n\n"},
    ])
    QTest.qWait(2500)
    data = viewer._run_js_sync(MEASURE_JS, timeout_ms=5000)
    out = io.open(_ROOT / "tests" / "debug" / "_probe_data" / "group_fail_color.json",
                  "w", encoding="utf-8")
    import json
    out.write(json.dumps(data, ensure_ascii=False, indent=2))
    out.close()
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
    reg.unload_plugin(PLUGIN)

main()
