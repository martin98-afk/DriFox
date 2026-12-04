# -*- coding: utf-8 -*-
"""临时探针：欢迎页会话标题行改版后真实渲染与交互检查（用完即删）。"""
import os
import sys

os.environ.setdefault("QT_OPENGL", "angle")
_OFFSCREEN = os.environ.get("QT_QPA_PLATFORM") == "offscreen"
if _OFFSCREEN:
    os.environ.pop("QT_OPENGL", None)

from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWebEngineWidgets import QWebEngineView  # noqa: F401,E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from app.core.infra.webengine_profile import init_shared_web_profile  # noqa: E402

app = QApplication(sys.argv)
print("STAGE app", flush=True)
if not _OFFSCREEN:
    init_shared_web_profile(app)
    print("STAGE profile", flush=True)

from app.widgets.message_card import create_welcome_card  # noqa: E402

SESSIONS = [
    {"title": "测试桌面控制工具", "session_id": "a1", "last_time": "2026-12-04 22:50:00", "message_count": 5},
    {"title": "测试电脑控制工具", "session_id": "b2", "last_time": "2026-12-04 22:30:00", "message_count": 1},
    {"title": "移除创建助手工具并合并入", "session_id": "c3", "last_time": "2026-12-04 21:40:00", "message_count": 1},
    {"title": "分析标注截图", "session_id": "d4", "last_time": "2026-12-04 21:20:00", "message_count": 8},
]

card = create_welcome_card(parent=None, agent_name="DriFox", recent_sessions=SESSIONS, top_by_count=SESSIONS)
print("STAGE card", flush=True)
card.resize(1060, 900)
card.show()
print("STAGE shown", flush=True)

READ_JS = r"""
(function(){
  const head = document.querySelector('.welcome-sessions-heading');
  const btn = document.querySelector('.welcome-sessions-more');
  const exp = document.querySelector('.welcome-more-expand');
  const col = document.querySelector('.welcome-more-collapse');
  if (!btn || !head) return 'PENDING';
  function box(el){ const r = el.getBoundingClientRect(); return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)}; }
  const ev = new MouseEvent('mousedown', {bubbles: true, cancelable: true});
  btn.dispatchEvent(ev);
  return JSON.stringify({
    headingText: head.innerText.replace(/\s+/g, ' ').trim(),
    titleAttr: btn.getAttribute('title'),
    expandDisplay: exp ? getComputedStyle(exp).display : null,
    collapseDisplay: col ? getComputedStyle(col).display : null,
    btnText: btn.innerText.replace(/\s+/g, ' ').trim(),
    headBox: box(head),
    btnBox: box(btn),
    mousedownPrevented: ev.defaultPrevented
  });
})()
"""

OPEN_JS = r"""
(function(){
  document.body.classList.add('welcome-history-open');
  const exp = document.querySelector('.welcome-more-expand');
  const col = document.querySelector('.welcome-more-collapse');
  const btn = document.querySelector('.welcome-sessions-more');
  return JSON.stringify({
    btnText: btn.innerText.replace(/\s+/g, ' ').trim(),
    expandDisplay: exp ? getComputedStyle(exp).display : null,
    collapseDisplay: col ? getComputedStyle(col).display : null
  });
})()
"""

state = {"tries": 0}


def poll():
    state["tries"] += 1

    def got(value):
        if value == "PENDING":
            if state["tries"] < 80:
                QTimer.singleShot(150, poll)
            else:
                print("TIMEOUT waiting welcome DOM")
                app.quit()
            return
        print("CLOSED:", value)
        card.page().runJavaScript(OPEN_JS, 0, open_state)

    card.page().runJavaScript(READ_JS, 0, got)


def open_state(value):
    print("OPENED:", value)
    card.grab().save(os.path.join("tmp", "probe_welcome_head.png"))
    QTimer.singleShot(300, app.quit)


QTimer.singleShot(800, poll)
app.exec_()
