# -*- coding: utf-8 -*-
"""检查 Qt WebEngine 的 flex gap 支持与内核版本。"""
import io
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication([*sys.argv, "-platform", "offscreen"])

from PySide6.QtWebEngineWidgets import QWebEngineView

out = io.open(__file__.replace(".py", ".txt"), "w", encoding="utf-8")
v = QWebEngineView()
v.resize(400, 300)
v.show()

JS = """
(function(){
  var d = document.createElement('div');
  d.style.cssText = 'display:flex;position:absolute;left:-9999px';
  var a = document.createElement('span'), b = document.createElement('span');
  a.style.cssText = b.style.cssText = 'width:10px;height:10px;flex:0 0 10px';
  d.appendChild(a); d.appendChild(b); document.body.appendChild(d);
  var ng = d.getBoundingClientRect().width;
  d.style.gap = '10px';
  var wg = d.getBoundingClientRect().width;
  d.style.gap = 'normal';
  d.style.columnGap = '10px';
  var cg = d.getBoundingClientRect().width;
  var supports = (window.CSS && CSS.supports) ? CSS.supports('gap', '10px') : 'n/a';
  return [ng, wg, cg, supports, navigator.userAgent];
})()
"""

def done(r):
    out.write(f"no-gap={r[0]} with-gap={r[1]} with-columnGap={r[2]} CSS.supports(gap)={r[3]}\n{r[4]}\n")
    out.close()
    app.quit()

v.loadFinished.connect(lambda ok: v.page().runJavaScript(JS, done))
v.setHtml("<html><body></body></html>")
app.exec()
