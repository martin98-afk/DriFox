"""结构化页面快照与仅作用于当前网页的自动化输入。"""

import json
import time
from pathlib import Path

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QEventLoop, QPointF, Qt, QTimer
from PyQt5.QtGui import QKeyEvent, QMouseEvent

from app.widgets.servo_view import ServoView

_SCRIPT = Path(__file__).with_name("automation.js").read_text(encoding="utf-8")
_KEYS = {
    "Enter": Qt.Key_Return,
    "Tab": Qt.Key_Tab,
    "Escape": Qt.Key_Escape,
    "Backspace": Qt.Key_Backspace,
    "Delete": Qt.Key_Delete,
    "ArrowUp": Qt.Key_Up,
    "ArrowDown": Qt.Key_Down,
    "ArrowLeft": Qt.Key_Left,
    "ArrowRight": Qt.Key_Right,
    "Space": Qt.Key_Space,
}


def _press(target, args):
    key = args.get("key")
    if key not in _KEYS:
        return {"ok": False, "error": "不支持的按键"}
    modifier = Qt.ShiftModifier if args.get("shift") else Qt.NoModifier
    for kind, method in ((QEvent.KeyPress, target.keyPressEvent), (QEvent.KeyRelease, target.keyReleaseEvent)):
        method(QKeyEvent(kind, _KEYS[key], modifier, " " if key == "Space" else ""))
    return {"ok": True, "result": key}


def _pointer(view, point, action, end=None):
    target = view.focusProxy()
    if not isinstance(target, ServoView):
        return {"ok": False, "error": "仅 Servo 网页支持指针操作"}
    start = QPointF(*point) * view.zoomFactor()
    finish = QPointF(*end) * view.zoomFactor() if end else start
    if any(not target.rect().contains(p.toPoint()) for p in (start, finish)):
        return {"ok": False, "error": "坐标不在当前视口内"}
    if action not in {"hover", "click", "double_click", "drag"} or (action == "drag" and end is None):
        return {"ok": False, "error": "无效的指针动作或缺少拖动终点"}
    target.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, start, Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    if action != "hover":
        for _ in range(2 if action == "double_click" else 1):
            target.mousePressEvent(
                QMouseEvent(QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            )
            if action == "drag":
                for step in range(1, 13):
                    p = start + (finish - start) * (step / 12)
                    target.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, p, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
            target.mouseReleaseEvent(
                QMouseEvent(QEvent.MouseButtonRelease, finish, Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
            )
    return {"ok": True, "result": action}


def interact(card, op, args, evaluate):
    view = card._current_view()
    if card.home:
        return {"ok": False, "error": "请先导航到网页"}
    target = view.focusProxy()
    if op == "press":
        if not isinstance(target, ServoView):
            return {"ok": False, "error": "当前网页不支持按键"}
        return _press(target, args)
    if op == "pointer":
        action = args.get("action", "click")
        end = (args["end_x"], args["end_y"]) if action == "drag" else None
        return _pointer(view, (args["x"], args["y"]), action, end)

    script = f"({_SCRIPT})({json.dumps(op)}, {json.dumps(args, allow_nan=False)})"
    epoch = card.control_epoch
    deadline = time.monotonic() + min(10, max(0, float(args.get("timeout", 5))))
    while True:
        value = evaluate(view, script)
        if (
            sip.isdeleted(card)
            or sip.isdeleted(view)
            or card.control_epoch != epoch
            or card._current_view() is not view
            or view.focusProxy() is not target
        ):
            return {"ok": False, "error": "标签或控制权已改变"}
        if not isinstance(value, dict):
            return {"ok": False, "error": "无法获取网页响应"}
        if op == "hover" and value.get("ok"):
            return _pointer(view, value["result"], "hover")
        if op != "wait" or not value.get("pending") or time.monotonic() >= deadline:
            return value
        loop = QEventLoop()
        QTimer.singleShot(120, loop.quit)
        loop.exec_()
        if sip.isdeleted(card) or card.control_epoch != epoch or card._current_view() is not view:
            return {"ok": False, "error": "等待已取消"}
