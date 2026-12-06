# -*- coding: utf-8 -*-
"""UI 操作执行器 —— 用真实事件链路复现用户操作。

与 probe.py 的分工：probe 只读探测，本模块执行写操作（点击/输入/选择/滚动/右键）。

为什么用 QTest 而不是直接 setText：
- ``QTest.keyClicks`` 走完整按键事件链 → 触发 validator / textChanged / 焦点 / 快捷键
- ``lineEdit.setText`` 只改属性 → 验证器不跑、信号可能不触发、UI 状态不更新

**两者测出来的结论可能完全相反**，所以必须走事件。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from app.plugins.sdk import ToolResult, post_to_main

# ── 控件定位 ───────────────────────────────────────────────


def _find_widgets(root, spec: Dict[str, Any]) -> List[Any]:
    """在 root 子树里按 spec 定位控件。

    spec 支持（可组合，逐级收窄）：
        object_name: 精确匹配 objectName
        type:        Qt 类名，如 "QPushButton"
        text:        按钮/标签的显示文本
        index:       匹配到多个时取第几个（默认 0）
    """
    from PySide6.QtWidgets import QWidget

    candidates = root.findChildren(QWidget)

    on = spec.get("object_name")
    tname = spec.get("type")
    text = spec.get("text")

    def _match(w) -> bool:
        if on and w.objectName() != on:
            return False
        if tname and type(w).__name__ != tname:
            return False
        if text is not None:
            try:
                wtext = w.text()
            except Exception:
                wtext = ""
            if wtext != text:
                return False
        return True

    hits = [w for w in candidates if _match(w)]
    return hits


def _pick(widgets: List[Any], index: int = 0):
    if not widgets:
        return None
    try:
        return widgets[index]
    except IndexError:
        return None


def _describe(w) -> str:
    """控件的可读标识，用于错误提示与录制。"""
    parts = [type(w).__name__]
    try:
        if w.objectName():
            parts.append(f"#{w.objectName()}")
    except Exception:
        pass
    try:
        t = w.text()
        if t:
            parts.append(repr(t[:24]))
    except Exception:
        pass
    return "".join(parts)


def _list_controls(root, limit: int = 40) -> List[str]:
    """列出子树里所有可操作控件（给 AI 挑目标用）。"""
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QLineEdit,
        QPushButton,
        QRadioButton,
        QSlider,
        QTextEdit,
        QWidget,
    )

    out = []
    for w in root.findChildren(QWidget):
        if isinstance(
            w, (QPushButton, QLineEdit, QTextEdit, QComboBox, QCheckBox, QRadioButton, QSlider)
        ):
            out.append(_describe(w))
            if len(out) >= limit:
                break
    return out


# ── 单个动作执行（必须在主线程） ────────────────────────


def _do_action(root, act: Dict[str, Any]) -> Dict[str, Any]:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    kind = str(act.get("action") or "").strip().lower()
    target = act.get("target") or {}
    value = act.get("value")

    if kind == "list":
        return {"listed": _list_controls(root)}

    if not kind:
        return {"error": "action 为空"}
    if kind not in ("click", "type", "key", "select", "check", "slide", "scroll", "focus", "context_menu"):
        return {"error": f"不支持的 action={kind!r}"}

    widgets = _find_widgets(root, target)
    if not widgets:
        return {
            "error": f"找不到目标控件 {target}",
            "available": _list_controls(root)[:20],
        }
    w = _pick(widgets, int(act.get("index") or 0))
    if w is None:
        return {"error": f"index 越界（共 {len(widgets)} 个匹配）", "desc": _describe(widgets[0])}

    desc = _describe(w)

    try:
        if kind == "click":
            from PySide6.QtWidgets import QPushButton

            if not w.isEnabled():
                return {"error": f"{desc} 是禁用状态", "desc": desc}
            if isinstance(w, QPushButton):
                QTest.mouseClick(w, Qt.LeftButton)   # 真实鼠标事件
            else:
                w.click() if hasattr(w, "click") else None
            return {"done": "click", "target": desc}

        if kind == "type":
            QTest.keyClicks(w, str(value or ""))
            return {"done": "type", "target": desc, "value": value}

        if kind == "key":
            keymap = {
                "enter": Qt.Key_Return,
                "return": Qt.Key_Return,
                "esc": Qt.Key_Escape,
                "escape": Qt.Key_Escape,
                "tab": Qt.Key_Tab,
                "space": Qt.Key_Space,
                "backspace": Qt.Key_Backspace,
                "delete": Qt.Key_Delete,
                "up": Qt.Key_Up,
                "down": Qt.Key_Down,
                "left": Qt.Key_Left,
                "right": Qt.Key_Right,
            }
            k = keymap.get(str(value or "").lower())
            if k is None:
                return {"error": f"不支持的 key={value!r}，可用 {sorted(keymap)}"}
            QTest.keyClick(w, k)
            return {"done": "key", "target": desc, "key": value}

        if kind == "select":
            from PySide6.QtWidgets import QComboBox

            if not isinstance(w, QComboBox):
                return {"error": f"{desc} 不是下拉框", "desc": desc}
            items = [w.itemText(i) for i in range(w.count())]
            if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
                idx = int(value)
                if idx < 0 or idx >= w.count():
                    return {"error": f"索引 {idx} 越界，共 {w.count()} 项", "items": items}
            else:
                idx = w.findText(str(value or ""))
                if idx < 0:
                    return {"error": f"下拉里没有 {value!r}", "items": items}
            w.setCurrentIndex(idx)
            return {"done": "select", "target": desc, "index": idx, "text": w.currentText()}

        if kind == "check":
            from PySide6.QtWidgets import QCheckBox

            if not isinstance(w, QCheckBox):
                return {"error": f"{desc} 不是复选框", "desc": desc}
            want = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes")
            if w.isChecked() != want:
                w.click()       # 走点击而非 setChecked，让关联逻辑跑起来
            return {"done": "check", "target": desc, "checked": w.isChecked()}

        if kind == "slide":
            from PySide6.QtWidgets import QSlider

            if not isinstance(w, QSlider):
                return {"error": f"{desc} 不是滑块", "desc": desc}
            v = int(value)
            v = max(w.minimum(), min(w.maximum(), v))
            w.setValue(v)
            return {"done": "slide", "target": desc, "value": w.value()}

        if kind == "scroll":
            from PySide6.QtWidgets import QAbstractScrollArea

            v = int(value)
            if isinstance(w, QAbstractScrollArea):
                bar = w.verticalScrollBar()
            elif hasattr(w, "verticalScrollBar"):
                bar = w.verticalScrollBar()
            else:
                return {"error": f"{desc} 不是滚动容器", "desc": desc}
            bar.setValue(max(0, min(bar.maximum(), v)))
            return {"done": "scroll", "value": bar.value(), "max": bar.maximum()}

        if kind == "focus":
            w.setFocus()
            return {"done": "focus", "target": desc, "has_focus": w.hasFocus()}

        if kind == "context_menu":
            from PySide6.QtCore import QPoint
            from PySide6.QtGui import QContextMenuEvent
            from PySide6.QtWidgets import QApplication

            # 目标控件必须用 CustomContextMenu 策略才会发 customContextMenuRequested；
            # DefaultContextMenu 下 Qt 会直接弹 QMenu（模态，会阻塞本函数）。
            # 这里只派发事件，不 exec 菜单 —— 菜单项是模态的，自动化点进去很危险。
            prev = w.contextMenuPolicy()
            if prev != Qt.CustomContextMenu:
                w.setContextMenuPolicy(Qt.CustomContextMenu)
            ev = QContextMenuEvent(
                QContextMenuEvent.Mouse, QPoint(10, 10), w.mapToGlobal(QPoint(10, 10))
            )
            QApplication.sendEvent(w, ev)
            return {
                "done": "context_menu",
                "target": desc,
                "note": "已派发右键事件；菜单内容不可读（QMenu 模态）",
                "prev_policy": int(prev),
            }

        return {"error": f"未处理 {kind}"}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}", "target": desc}


def _pump_main(ms: int) -> None:
    """处理一轮主线程事件；ms>0 时用局部事件循环等满而不冻结界面。

    不能用 time.sleep：主线程睡的时候不处理事件，动作间隔默认 300ms，
    多动作序列会把整个界面硬冻 N×300ms（工具调用方看就是主程序卡死）。
    """
    from PySide6.QtWidgets import QApplication

    if ms <= 0:
        QApplication.processEvents()
        return
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()

def _run_actions(card_id: str, actions: List[Dict[str, Any]], interval_ms: int) -> List[Dict[str, Any]]:
    """在主线程依次执行动作序列。"""
    results: List[Dict[str, Any]] = []

    def _do():
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        root = reg.get_floating_card_widget(card_id)
        if root is None:
            results.append({"error": f"卡片 {card_id} 未创建"})
            return

        for act in actions:
            results.append(_do_action(root, act))
            # 间隔期转事件循环而非 sleep：既不冻界面，也让异步逻辑跟上来
            _pump_main(interval_ms)

    post_to_main(_do)
    deadline = time.monotonic() + 10.0 + len(actions) * (interval_ms / 1000.0)
    while time.monotonic() < deadline:
        if results:
            break
        time.sleep(0.05)
    return results


# ── 工具入口 ────────────────────────────────────────────


def ui_act(
    card_id: str,
    actions: Optional[List[Dict[str, Any]]] = None,
    interval_ms: int = 300,
    **kwargs,
) -> ToolResult:
    """在卡片上复现用户操作序列（真实事件链路，会触发业务逻辑）。"""
    if not card_id:
        return ToolResult(success=False, error="必须给 card_id")
    if not actions:
        return ToolResult(success=False, error="actions 为空")

    if isinstance(actions, dict):
        actions = [actions]

    res = _run_actions(card_id, actions, int(interval_ms or 0))

    lines = []
    ok = True
    for i, r in enumerate(res, 1):
        if "error" in r:
            ok = False
            lines.append(f"{i}. ✗ {r['error']}")
            if r.get("available"):
                lines.append(f"     可选目标: {r['available']}")
            if r.get("items"):
                lines.append(f"     下拉项: {r['items']}")
        elif "listed" in r:
            lines.append(f"{i}. 可操作控件: {r['listed']}")
        else:
            lines.append(f"{i}. ✓ {r}")

    return ToolResult(success=ok, content="\n".join(lines))


def ui_controls(card_id: str, **kwargs) -> ToolResult:
    """列出卡片里所有可操作控件（挑目标用，不执行任何操作）。"""
    if not card_id:
        return ToolResult(success=False, error="必须给 card_id")
    res = _run_actions(card_id, [{"action": "list"}], 0)
    if res and "listed" in res[0]:
        return ToolResult(success=True, content="\n".join(res[0]["listed"]) or "（没有可操作控件）")
    err = res[0].get("error") if res else "主线程执行超时"
    return ToolResult(success=False, error=str(err))


def register(registry):
    registry.register(
        name="ui_act",
        description=(
            "在插件卡片上复现用户操作：点击、键盘输入、按键、下拉选择、勾选、"
            "拖滑块、滚动、聚焦、右键。全部走真实事件链路（QTest），"
            "会触发 validator、信号、焦点与插件业务逻辑——等价于真人操作。"
            "先调 ui_controls 看有哪些控件可选。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "card_id": {"type": "string", "description": "目标卡片 ID"},
                "actions": {
                    "type": "array",
                    "description": (
                        "动作数组，按序执行。每项: "
                        "{action, target:{object_name|type|text}, index, value}。"
                        "action 取值: click / type / key / select / check / slide / scroll / focus / context_menu / list"
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string"},
                            "target": {
                                "type": "object",
                                "properties": {
                                    "object_name": {"type": "string"},
                                    "type": {"type": "string"},
                                    "text": {"type": "string"},
                                },
                            },
                            "index": {"type": "integer"},
                            "value": {},
                        },
                        "required": ["action"],
                    },
                },
                "interval_ms": {
                    "type": "integer",
                    "description": "每步之间的间隔毫秒（默认 300，给异步逻辑留时间）",
                },
            },
            "required": ["card_id", "actions"],
        },
        handler=ui_act,
        danger="dangerous",       # 会真实触发业务逻辑（可能删除/发送），需用户确认
        metadata={"ui_managed": True, "no_prune": True, "no_offload": True},
    )

    registry.register(
        name="ui_controls",
        description="列出插件卡片里所有可操作控件（按钮/输入框/下拉/复选/滑块），只读，不执行操作。",
        parameters={
            "type": "object",
            "properties": {"card_id": {"type": "string", "description": "目标卡片 ID"}},
            "required": ["card_id"],
        },
        handler=ui_controls,
        danger="safe",
        metadata={"ui_managed": True, "no_prune": True, "no_offload": True},
    )
