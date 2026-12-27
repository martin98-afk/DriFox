"""只作为临时用户插件在离屏桌面中运行。不导入宿主私有实现。"""

import json
import runpy
import sys
import time
import traceback
from pathlib import Path
from typing import Callable, cast

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
from PyQt5.QtGui import QMouseEvent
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


def _click(host, button, path=()):
    name = button.objectName() or getattr(button, "text", str)() or type(button).__name__

    def point_at(x, y):
        return QPoint(round(x * (button.width() - 1)), round(y * (button.height() - 1)))

    _check(button.isEnabled(), f"{name} 未启用")
    start = point_at(*path[:2]) if path else button.rect().center()
    point = button.mapTo(host, start)
    under = host.childAt(point)
    if under is None or not (under is button or button.isAncestorOf(under)):
        parent = button.parentWidget()
        while parent is not None and parent is not host:
            local = button.mapTo(parent, start)
            if not parent.rect().contains(local):
                raise ValueError(
                    f"{name} 的点击点被父控件裁切。控件自身 {button.width()}×{button.height()}，"
                    f"父级 {type(parent).__name__} {parent.objectName()} 只有 {parent.width()}×{parent.height()}，"
                    f"点击点相对父级 ({local.x()}, {local.y()})。检查子控件最小尺寸和父级固定尺寸是否冲突。"
                )
            parent = parent.parentWidget()
        hit = f"{type(under).__name__} {under.objectName()}" if under is not None else "窗口外"
        raise ValueError(
            f"{name} 点击位置被遮住。位置 ({point.x()}, {point.y()})，按钮 {button.width()}×{button.height()}，"
            f"实际命中 {hit}。检查布局、叠放顺序和装饰层鼠标穿透"
        )
    left = Qt.MouseButton.LeftButton
    mods = Qt.KeyboardModifier.NoModifier
    if len(path) != 4:
        cast(Callable, QTest.mouseClick)(button, left, mods, start)
        return
    end = point_at(*path[2:])
    cast(Callable, QTest.mousePress)(button, left, mods, start)
    try:
        for i in range(1, 9):
            pt = start + (end - start) * i / 8
            event = QMouseEvent(
                QEvent.Type.MouseMove, QPointF(pt), QPointF(button.mapToGlobal(pt)), Qt.MouseButton.NoButton, left, mods
            )
            QApplication.sendEvent(button, event)
    finally:
        cast(Callable, QTest.mouseRelease)(button, left, mods, end)


def _visible(view, kind):
    return [w for w in view.findChildren(kind) if w.isVisible()]


def _button(view, name, words):
    buttons = _visible(view, QAbstractButton)
    exact = [w for w in _visible(view, QWidget) if w.objectName() == name]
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

    return next((w for w in _visible(view, QWidget) if plain(phrase) in plain(_content(w, bubble=True))), None)


def _content(w, *, bubble=False):
    if isinstance(w, QLabel) or (not bubble and isinstance(w, QAbstractButton)):
        return w.text()
    if isinstance(w, (QTextEdit, QPlainTextEdit)) and (not bubble or w.isReadOnly()):
        return w.toPlainText()
    if not bubble or w.accessibleName() == "frontBubble":
        return w.accessibleDescription()
    return ""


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
        raise ValueError(f"缺少可读气泡，使用纯文本 QLabel 或有无障碍正文的 frontBubble，找不到 {phrase[:32]}")
    rect = w.visibleRegion().boundingRect()
    _check(
        rect.width() >= w.contentsRect().width() - 2
        and rect.width() > 0
        and rect.height() >= max(w.fontMetrics().height(), w.contentsRect().height() - 2),
        f"气泡裁切或滚出可视区，实际可见 {rect.width()}×{rect.height()}，"
        f"内容区域 {w.contentsRect().width()}×{w.contentsRect().height()}。{_position(w)}",
    )
    if isinstance(w, (QTextEdit, QPlainTextEdit)):
        _check(
            not any(bar.maximum() for bar in (w.verticalScrollBar(), w.horizontalScrollBar()) if bar),
            "正文区内部还有不可见文字",
        )
    elif not isinstance(w, QLabel):
        _check(w.width() > w.fontMetrics().height(), "自绘气泡过窄")
    elif w.wordWrap():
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
        if action in ("click", "drag"):
            _click(host, target, step.get("points", []))
        elif action == "type":
            _check(isinstance(target, (QPlainTextEdit, QTextEdit)) and not target.isReadOnly(), "需要多行输入框")
            target.insertPlainText(value)
        elif action == "enter":
            _check(isinstance(target, (QPlainTextEdit, QTextEdit)), "需要多行输入框")
            cast(Callable, QTest.keyClick)(target, Qt.Key.Key_Return)
        elif action == "contains":
            content = _content(target)
            _check(value in content, f"{key} 未显示预期内容 {value[:60]}")
        yield 240
        result["steps"].append(f"{action}({key})")
    if steps:
        _check(view.grab().save(str(base / "scenario.png")), "场景抓帧失败")


def _interrupt(host, view, box, base, marker, result):
    """仅多方案的本机回环服务发送长流。以服务端实际观察到断流为准。"""
    box.insertPlainText(marker)
    yield 150
    _click(host, _button(view, "frontSend", ("发送", "发射")))
    for _ in range(50):
        if (base / "streaming").is_file():
            break
        yield 80
    else:
        raise ValueError("第二次发送未到达后端，请在首轮结束后恢复发送按钮并支持连续聊天")
    yield 350
    _check(not (base / "disconnected").exists(), "长回答提前中断")
    start = time.monotonic()
    _click(host, _button(view, "frontStop", ("停止", "中止", "终止")))
    for _ in range(45):
        if (base / "disconnected").is_file():
            result["steps"].append("stop_stream")
            result["stop_ms"] = round((time.monotonic() - start) * 1000)
            yield 320
            # 取消请求会在原桌面短暂显示通知。只等待视图外的遮挡，不绕过草稿内重叠。
            for _ in range(32):
                external = False
                for name, words in (
                    ("frontNew", ("新建", "创建", "建立新", "新会话")),
                    ("frontExit", ("退出", "返回原", "关闭前端")),
                ):
                    button = _button(view, name, words)
                    hit = host.childAt(button.mapTo(host, button.rect().center()))
                    if hit is not None and hit is not view and not view.isAncestorOf(hit):
                        external = True
                        break
                if not external:
                    break
                yield 100
            return
        yield 80
    raise ValueError(
        "点击停止后后端仍在持续生成，请用当前快照 request_id 调用 api.command('stop',session_id=sid,request_id=rid)"
    )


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
    inputs = [
        w for kind in (QPlainTextEdit, QTextEdit) for w in _visible(host, kind) if w not in old and not w.isReadOnly()
    ]
    web = [w for w in _visible(host, QWidget) if w not in old and w.objectName() == "drifoxWebFrontend"]
    if web:
        _check(len(web) == 1 and not inputs, "Web 试运行只接受一个独立 WebView")
        screen = web[0]
        view = screen
        while view.parentWidget() is not host:
            view = view.parentWidget()
        _check(not old.intersection(view.findChildren(QWidget)) and view not in old, "界面混入原版控件")
        result["_view"] = view
        driver = runpy.run_path(str(Path(__file__).with_name("web_driver.py")))
        yield from driver["drive"](host, view, screen, case, base, result, active, sid)
        return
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
    _click(host, box)
    yield 60
    cast(Callable, QTest.keyClick)(box, Qt.Key.Key_A)
    _check(box.toPlainText().lower() == "a", "输入框无法正常接收键盘字符")
    cast(Callable, QTest.keyClick)(box, Qt.Key.Key_Backspace)
    _check(not box.toPlainText(), "退格删除失败")
    result["steps"].append("keyboard")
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
    inspect_layout = runpy.run_path(str(Path(__file__).with_name("metrics.py")))["observe"]
    for shot, width, height in (("wide", 1320, 870), ("narrow", 1080, 755)):
        host.resize(width, height)
        yield 300
        _check(view.size() == host.size() and host.width() <= width, "整窗尺寸不匹配，避免写死最小宽度")
        screenshot = view.grab().toImage()
        _check(screenshot.save(str(base / (shot + ".png"))), "抓帧失败")
        result[shot] = []
        for role, text in (("提问", msg), ("回答", reply)):
            try:
                result[shot].append(_bubble(view, text))
            except ValueError as exc:
                raise ValueError(f"{width}×{height} 的{role}显示异常。{exc}") from None
        result.setdefault("layout", {})[shot] = inspect_layout(
            view, screenshot, box, _button(view, "frontSend", ("发送", "发射")), [_label(view, t) for t in (msg, reply)]
        )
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
    if marker := case.get("interrupt"):
        yield from _interrupt(host, view, box, base, marker, result)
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
