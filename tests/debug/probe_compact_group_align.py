# -*- coding: utf-8 -*-
"""简洁模式分组内「思考行 vs 工具行」的水平/垂直对齐量测（一次性诊断）。

背景（2026-11-29 用户反馈）：简洁模式分组展开后，组内各行的图标与文字
左边缘、行高、行间距互不一致，整体看着「对不齐」。

量测对象（同一分组的直系子节点）：
  · .tool-block__summary  工具完成行（金色标题，padding 4px 10px，图标 22px 框）
  · .think-compact        思考行（灰色 italic，padding 3px 8px，图标 14px）
  · .dfx-group-button     分组标题行

每行输出：行 rect、图标 rect、首个文字字符的起点 x、行高、与上一行的间距。
文字起点用 Range 量首字符，避免用 padding 推算。

运行：python tests/debug/probe_compact_group_align.py
"""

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

MEASURE_JS = r"""
(function(){
  function txtStartX(el){
    var w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, null);
    var n;
    while ((n = w.nextNode())) {
      if (!n.nodeValue || !n.nodeValue.trim()) continue;
      var r = document.createRange();
      r.selectNodeContents(n);
      return Math.round(r.getBoundingClientRect().left * 100) / 100;
    }
    return null;
  }
  function icon(el){
    var i = el.querySelector('.tool-block img, .think-compact > .ci-think, img');
    if (!i) return null;
    var r = i.getBoundingClientRect();
    return [Math.round(r.left*100)/100, Math.round(r.width*100)/100, Math.round(r.height*100)/100];
  }
  function iconBox(el){
    var i = el.querySelector('.tool-block img, .think-compact > .ci-think, img');
    if (!i) return null;
    var r = i.getBoundingClientRect();
    var holder = i.parentNode && i.parentNode.getBoundingClientRect ? i.parentNode.getBoundingClientRect() : r;
    return {img:[Math.round(r.left*100)/100, Math.round(r.top*100)/100,
                 Math.round(r.width*100)/100, Math.round(r.height*100)/100],
            holder:[Math.round(holder.left*100)/100, Math.round(holder.top*100)/100,
                    Math.round(holder.width*100)/100, Math.round(holder.height*100)/100]};
  }
  function textRect(el){
    var w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, null);
    var n;
    while ((n = w.nextNode())) {
      if (!n.nodeValue || !n.nodeValue.trim()) continue;
      var r = document.createRange();
      r.selectNodeContents(n);
      var rs = r.getClientRects();
      if (!rs.length) continue;
      var b = rs[0];
      return {left: Math.round(b.left*100)/100, top: Math.round(b.top*100)/100,
              bottom: Math.round(b.bottom*100)/100, h: Math.round(b.height*100)/100};
    }
    return null;
  }
  var root = document.querySelector('.dfx-group-body');
  if (!root) return {err:'no group'};
  var rows = [];
  var kids = root.querySelectorAll(':scope > .dfx-group-items > *');
  var prevBottom = null;
  for (var i=0;i<kids.length;i++){
    var el = kids[i];
    var inner = el.querySelector('.tool-block__summary, .think-compact, .think-block__summary, .tool-block__header') || el;
    var r = inner.getBoundingClientRect();
    var cs = getComputedStyle(inner);
    var tr = textRect(inner);
    var ib = iconBox(inner);
    rows.push({
      cls: (inner.className||'').toString().slice(0,40),
      tag: inner.tagName,
      left: Math.round(r.left*100)/100,
      top: Math.round(r.top*100)/100,
      h: Math.round(r.height*100)/100,
      pad: cs.padding,
      font: cs.fontSize,
      lineH: cs.lineHeight,
      fontStyle: cs.fontStyle,
      gap: cs.gap,
      align: cs.alignItems,
      icon: ib ? ib.img : null,
      iconHolder: ib ? ib.holder : null,
      text: tr,
      vDelta: (ib && tr) ? Math.round(((ib.img[1]+ib.img[3]/2) - (tr.top+tr.h/2))*100)/100 : null,
      gapPrev: prevBottom === null ? null : Math.round((r.top - prevBottom)*100)/100
    });
    prevBottom = r.bottom;
  }
  var probe = [];
  root.querySelectorAll('.think-compact').forEach(function(el){
    var sp = el.querySelector('.think-preview-text');
    var ic = el.querySelector('.ci-think');
    var cs = getComputedStyle(el);
    probe.push({
      row: [Math.round(el.getBoundingClientRect().left*100)/100,
            Math.round(el.getBoundingClientRect().top*100)/100,
            Math.round(el.getBoundingClientRect().width*100)/100,
            Math.round(el.getBoundingClientRect().height*100)/100],
      icon: ic ? [Math.round(ic.getBoundingClientRect().left*100)/100,
                  Math.round(ic.getBoundingClientRect().width*100)/100,
                  Math.round(ic.getBoundingClientRect().height*100)/100] : null,
      span: sp ? [Math.round(sp.getBoundingClientRect().left*100)/100,
                  Math.round(sp.getBoundingClientRect().width*100)/100] : null,
      disp: cs.display, gap: cs.columnGap, pad: cs.padding,
      iconMt: ic ? getComputedStyle(ic).marginTop : null,
      iconDisp: ic ? getComputedStyle(ic).display : null
    });
  });
  var toolProbe = [];
  root.querySelectorAll('.tool-block__summary').forEach(function(el){
    var box = el.firstElementChild;
    var inner = box ? box.firstElementChild : null;
    toolProbe.push({
      row: [Math.round(el.getBoundingClientRect().left*100)/100,
            Math.round(el.getBoundingClientRect().height*100)/100],
      pad: getComputedStyle(el).padding,
      boxGap: box ? getComputedStyle(box).gap : null,
      boxPad: box ? getComputedStyle(box).padding : null,
      innerW: inner ? Math.round(inner.getBoundingClientRect().width*100)/100 : null,
      titleSpan: (function(){
        var s = el.querySelectorAll('span');
        for (var i=0;i<s.length;i++){
          if ((s[i].textContent||'').trim() && !s[i].querySelector('img')) {
            var r = s[i].getBoundingClientRect();
            return [Math.round(r.left*100)/100, Math.round(r.height*100)/100];
          }
        }
        return null;
      })()
    });
  });
  var btn = document.querySelector('.dfx-group-button');
  var br = btn ? btn.getBoundingClientRect() : null;
  return {
    rows: rows,
    thinkProbe: probe,
    toolProbe: toolProbe,
    button: btn ? {left: Math.round(br.left*100)/100, h: Math.round(br.height*100)/100,
                   textX: txtStartX(btn), font: getComputedStyle(btn).fontSize} : null,
    panelPad: getComputedStyle(root).padding,
    itemsPad: getComputedStyle(root.firstElementChild).padding
  };
})()
"""

def main() -> None:
    init_shared_web_profile()
    reg = UIPluginRegistry()
    UIPluginRegistry.get_instance = staticmethod(lambda: reg)  # type: ignore[assignment]
    store = PluginConfigStore()
    store.set_values(PLUGIN, {"mode_id": "compact"})
    if not reg.load_plugin(PLUGIN, _ROOT / "plugins" / PLUGIN):
        print("[FAIL] 插件加载失败", flush=True)
        return

    card = MessageCard("assistant")
    card.resize(820, 900)
    card.show()
    card.ensure_rendered()
    for _ in range(80):
        QTest.qWait(200)
        if card.viewer is not None and getattr(card.viewer, "_is_js_ready", False):
            break
    viewer = card.viewer
    if viewer is None or not getattr(viewer, "_is_js_ready", False):
        print("[FAIL] viewer 未就绪", flush=True)
        return
    print("compact =", viewer._tool_compact_mode, flush=True)

    def js(expr):
        return viewer._run_js_sync(expr, timeout_ms=5000)

    card.start_streaming_anim()
    QTest.qWait(200)
    card.append_reasoning("新增 4 个 commits。")
    card.update_tool_streaming("c1", "bash", {"description": "记录旧 tag 位置与新增 commits",
                                             "command": "git tag -l"})
    QTest.qWait(400)
    card.append_tool_result(tool_call_id="c1", tool_name="bash",
                            arguments={"description": "记录旧 tag 位置与新增 commits",
                                       "command": "git tag -l"},
                            result="v0.7.7\nv0.7.8", success=True)
    QTest.qWait(200)
    card.start_new_thinking_block()
    card.append_reasoning("不要乱搞。")
    card.update_tool_streaming("c2", "bash", {"description": "占位", "command": "echo 1"})
    QTest.qWait(300)
    card.append_tool_result(tool_call_id="c2", tool_name="bash",
                            arguments={"description": "占位", "command": "echo 1"},
                            result="1", success=True)
    QTest.qWait(200)
    card.append_tool_result(tool_call_id="r1", tool_name="read",
                            arguments={"path": "CHANGELOG.md"},
                            result="...", success=True)
    QTest.qWait(400)
    card.finish_streaming()
    QTest.qWait(1500)

    # 展开分组
    js("(function(){var b=document.querySelector('.dfx-group-button');if(b&&b.getAttribute('aria-expanded')!=='true')b.click();return 1;})()")
    QTest.qWait(700)

    data = js(MEASURE_JS)
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)

    pm = card.grab()
    out = _ROOT / "tests" / "debug" / "_probe_data" / "compact_group_align.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    pm.save(str(out))
    print("快照 ->", out, flush=True)
    reg.unload_plugin(PLUGIN)

main()
