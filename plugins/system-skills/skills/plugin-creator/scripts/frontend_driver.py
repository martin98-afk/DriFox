"""只作为临时用户插件在离屏桌面中运行。不导入宿主私有实现。"""

import json
import sys
import time
import traceback
from pathlib import Path
from typing import Callable, cast

from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import (
    QApplication,
    QAbstractButton,
    QAbstractScrollArea,
    QLabel,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from drifox_zero.sdk import pool_for


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _click(host, button):
    name = button.objectName() or button.text() or type(button).__name__
    _check(button.isEnabled(), f"{name} 未启用")
    point = button.mapTo(host, button.rect().center())
    under = host.childAt(point)
    if under is None or not (under is button or button.isAncestorOf(under)):
        hit = f"{type(under).__name__} {under.objectName()}" if under is not None else "窗口外"
        raise ValueError(
            f"{name} 中心被遮住。位置 ({point.x()}, {point.y()})，按钮 {button.width()}×{button.height()}，"
            f"实际命中 {hit}。检查布局、叠放顺序和装饰层鼠标穿透"
        )
    cast(Callable, QTest.mouseClick)(button, Qt.MouseButton.LeftButton)


def _visible(view, kind):
    return [w for w in view.findChildren(kind) if w.isVisible()]


def _button(view, name, words):
    buttons = _visible(view, QAbstractButton)
    exact = [w for w in buttons if w.objectName() == name]
    matches = exact or next(
        ([w for w in buttons if word in w.text()] for word in words if any(word in w.text() for w in buttons)), []
    )
    _check(
        len(matches) == 1, f"缺少唯一可见按钮 {name}，请设置 objectName。现有 {[b.text()[:22] for b in buttons][:10]}"
    )
    return matches[0]


def _label(view, phrase):
    def plain(text):
        return "".join(text.split())

    return next((w for w in _visible(view, QLabel) if plain(phrase) in plain(w.text())), None)


def _position(label):
    ancestor = label.parentWidget()
    while ancestor is not None:
        if isinstance(ancestor, QAbstractScrollArea):
            bar = ancestor.verticalScrollBar()
            viewport = ancestor.viewport()
            if viewport is None or bar is None:
                break
            y = label.mapTo(viewport, label.rect().topLeft()).y()
            return (
                f"正文顶部 y={y}，滚动区高 {viewport.height()}，"
                f"滚动位置 {bar.value()}/{bar.maximum()}。检查布局完成后的滚动位置、换行和消息区空间"
            )
        ancestor = ancestor.parentWidget()
    return "检查气泡父控件布局是否裁切正文"


def _bubble(view, phrase):
    w = _label(view, phrase)
    if w is None:
        raise ValueError(f"缺少可见的纯文本 QLabel 气泡，找不到 {phrase[:32]}")
    rect = w.visibleRegion().boundingRect()
    _check(
        rect.width() >= w.contentsRect().width() - 2
        and rect.width() > 0
        and rect.height() >= max(w.fontMetrics().height(), w.contentsRect().height() - 2),
        f"气泡裁切或滚出可视区，实际可见 {rect.width()}×{rect.height()}，"
        f"内容区域 {w.contentsRect().width()}×{w.contentsRect().height()}。{_position(w)}",
    )
    if w.wordWrap():
        # 自绘子类可以覆盖 heightForWidth，额外核对 Qt 自身的实际换行高度。
        needed = max(w.heightForWidth(w.width()), QLabel.heightForWidth(w, w.width()))
        _check(needed <= w.height() + 2, f"气泡仅高 {w.height()}，换行需要 {needed}")
    else:
        _check(
            all(w.fontMetrics().horizontalAdvance(line) <= w.width() + 4 for line in w.text().splitlines()),
            "气泡过窄，文本被裁切，请换行或放宽",
        )
    return [rect.width(), rect.height()]


def _scenario(host, view, steps, result, base):
    """动作仅寻址草稿内可见、唯一的 objectName。禁止触碰原窗口。"""
    for step in steps:
        key = step["target"]
        found = [w for w in _visible(view, QWidget) if w.objectName() == key]
        _check(len(found) == 1, f"目标 {key} 对应 {len(found)} 个可见控件")
        target = found[0]
        action = step["action"]
        value = step.get("text", "")
        if action == "click":
            _check(isinstance(target, QAbstractButton), "请点击按钮")
            _click(host, target)
        elif action == "type":
            _check(isinstance(target, (QPlainTextEdit, QTextEdit)) and not target.isReadOnly(), "需要多行输入框")
            target.insertPlainText(value)
        elif action == "enter":
            _check(isinstance(target, (QPlainTextEdit, QTextEdit)), "需要多行输入框")
            cast(Callable, QTest.keyClick)(target, Qt.Key.Key_Return)
        elif action == "contains":
            content = target.toPlainText() if isinstance(target, (QPlainTextEdit, QTextEdit)) else target.text()
            _check(value in content, f"{key} 未显示预期内容 {value[:60]}")
        yield 240
        result["steps"].append(f"{action}({key})")
    if steps:
        _check(view.grab().save(str(base / "scenario.png")), "场景抓帧失败")


def _drive(registry, pool, base, result):
    case = json.loads((base / "case.json").read_bytes())
    name = case["name"]
    for _ in range(90):
        host = pool["window.host"]()
        commands = {k: v for k, v in registry.get_ui_commands().items() if v[2] == name}
        if host is not None and host.isVisible() and commands:
            break
        yield 100
    else:
        raise ValueError("没有找到桌面或属于草稿的命令，检查 register_ui、owner 和导入错误")
    _check(len(commands) == 1, "请注册唯一的前端开关命令")
    command, (_, handler, *_rest) = next(iter(commands.items()))
    result["command"] = command
    host.resize(1320, 870)
    yield 650
    sid = ""
    active = pool["session.active"] if case.get("attached") else None
    if active:
        snap = active("open")
        sid = snap["session_id"]
        active("draft", session_id=sid, text="接续草稿", expected=snap["draft"])
    old = set(host.findChildren(QWidget))
    prior = [w for kind in (QPlainTextEdit, QTextEdit) for w in _visible(host, kind)]
    if any(w.objectName() == "frontSend" for w in _visible(host, QAbstractButton)):
        raise ValueError("插件注册时已经接管整窗，应在命令触发时才挂载。请用 register_chat_frontend 注册开关。")
    handler("")
    yield 680
    inputs = [w for kind in (QPlainTextEdit, QTextEdit) for w in _visible(host, kind) if w not in old]
    if not inputs and any(sip.isdeleted(w) or not w.isVisible() for w in prior):
        raise ValueError(
            "命令执行前就已有界面，执行后却消失。不要在 register_ui 中自动 mount，使用 register_chat_frontend 注册开关。"
        )
    _check(
        len(inputs) == 1,
        f"应有一个新的多行输入框，发现 {len(inputs)} 个。请查 guide 的 register_chat_frontend 推荐入口。不要在插件加载时直接挂载，不要嵌套注册。",
    )
    box = inputs[0]
    view = box
    while view.parentWidget() is not host:
        view = view.parentWidget()
    _check(not old.intersection(view.findChildren(QWidget)) and view not in old, "界面混入原版控件")
    result["_view"] = view
    result["widgets"] = len(view.findChildren(QWidget))
    result["buttons"] = [w.text()[:26] for w in _visible(view, QAbstractButton)][:14]
    result["steps"].append("mount")
    _button(view, "frontStop", ("停止", "中止", "终止"))
    msg, reply = case["text"], case["expect"]
    frame = view.grab().toImage()
    yield 360
    later = view.grab().toImage()
    changed = sum(
        frame.pixel(x, y) != later.pixel(x, y)
        for y in range(0, min(frame.height(), later.height()), 12)
        for x in range(0, min(frame.width(), later.width()), 12)
    )
    result["animation_samples_changed"] = changed
    _check(box.isEnabled() and not box.isReadOnly(), "输入框不能编辑")
    if active:
        _check(box.toPlainText() == "接续草稿", "请从 session.active('open') 的 draft 初始化输入框")
        box.clear()
        result["steps"].append("attach")
    box.insertPlainText(msg)
    yield 160
    _click(host, _button(view, "frontSend", ("发送", "发射")))
    result["steps"].append("click")
    end = time.monotonic() + case["wait"]
    while time.monotonic() < end and _label(view, reply) is None:
        yield 100
    yield 300
    _check(not box.toPlainText().strip(), "发送后输入没有清空，检查 command('send',session_id=sid,text=text)")
    question = _label(view, msg)
    if question is not None:
        _check(question is not _label(view, reply), "提问与回复需要独立的气泡")
    for shot, width, height in (("wide", 1320, 870), ("narrow", 1080, 755)):
        host.resize(width, height)
        yield 300
        _check(view.size() == host.size() and host.width() <= width, "整窗尺寸不匹配，避免写死最小宽度")
        _check(view.grab().save(str(base / (shot + ".png"))), "抓帧失败")
        result[shot] = []
        for role, text in (("提问", msg), ("回答", reply)):
            try:
                result[shot].append(_bubble(view, text))
            except ValueError as exc:
                raise ValueError(f"{width}×{height} 的{role}显示异常。{exc}") from None
        result["steps"].append(shot)
        if len(reply) > 45:
            if result[shot][1][0] < 240:
                result["warning"] = "长回复气泡实际宽度不足 240px，正文建议随窗口宽度伸缩"
    if active:
        snap = active("state", session_id=sid)
        _check(
            any(m.get("role") == "assistant" and reply in str(m.get("content")) for m in snap["messages"]),
            "请通过 session.active 发送到桌面会话，不可新建同名聊天替代",
        )
        result["steps"].append("same_session")
    _click(host, _button(view, "frontNew", ("新建", "创建", "建立新", "新会话")))
    yield 430
    _check(_label(view, msg) is None, "新建会话没有切走旧消息")
    result["steps"].append("new")
    yield from _scenario(host, view, case.get("steps", []), result, base)
    _click(host, _button(view, "frontExit", ("退出", "返回原", "关闭前端")))
    yield 320
    _check(sip.isdeleted(view) or not view.isVisible(), "退出后仍覆盖原窗口")
    result["steps"].append("exit")


def register_ui(registry):
    app = QApplication.instance()
    if not isinstance(app, QApplication) or app.platformName() != "offscreen":
        raise RuntimeError("只允许离屏运行")
    base = Path(__file__).resolve().parents[3]
    result = {"steps": [], "ok": False}
    steps = _drive(registry, pool_for(surface="ui"), base, result)
    previous = sys.excepthook

    def failure(exc, value, tb):
        if "error" in result:
            return
        detail = "".join(traceback.format_exception(exc, value, tb))[-1350:]
        if isinstance(value, AttributeError) and value.name and value.obj is not None:
            from difflib import get_close_matches

            names = [
                name
                for name in dir(type(value.obj) if not isinstance(value.obj, type) else value.obj)
                if not name.startswith("_")
            ]
            if hints := get_close_matches(value.name, names, n=3, cutoff=0.77):
                detail += "本机运行时相近的公开成员 " + "、".join(hints)
        result["error"] = detail

    def advance():
        sys.excepthook = failure
        try:
            if "error" not in result:
                QTimer.singleShot(next(steps), advance)
                return
        except StopIteration:
            result["ok"] = "error" not in result
        except BaseException:
            failure(*sys.exc_info())
        # 等信号和绘制回调返回后再抓取失败时的草稿。
        view = result.pop("_view", None)
        if "error" in result and isinstance(view, QWidget) and not sip.isdeleted(view) and view.isVisible():
            view.grab().save(str(base / "failure.png"))
        sys.excepthook = previous
        (base / "observation.json").write_bytes(json.dumps(result, ensure_ascii=False).encode())
        app.quit()

    QTimer.singleShot(500, advance)
