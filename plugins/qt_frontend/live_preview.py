"""桌面热更新工具。只接受已知目标，全部 Qt 操作交给已有事件循环。"""

from __future__ import annotations

import base64
from concurrent.futures import Future
from hashlib import sha256

from drifox_zero.loaders.live_source import reload_status, source_revision

_TARGETS = {
    "context_usage_ring": ("context_usage_ring", "widgets/context_usage_ring.py"),
    "coding_plan_ring": ("coding_plan_ring", "widgets/coding_plan_ring.py"),
    "balance_display": ("balance_display", "widgets/balance_display.py"),
    "effort_btn": ("effort_btn", "widgets/composer_buttons.py"),
    "send_btn": ("input_area.send_btn", "widgets/stop_button.py"),
    "frontend": ("", "widgets/tab_manager_window.py"),
}


def _on_main(callback, timeout=5):
    from PyQt5.QtCore import QThread
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    bridge = getattr(app, "_drifox_dispatcher", None)
    if bridge is None or app is None or app.closingDown():
        raise RuntimeError("当前进程没有可用的 Qt 桌面")
    if QThread.currentThread() is app.thread():
        return callback()
    done = Future()

    def deliver():
        if not done.set_running_or_notify_cancel():
            return
        try:
            done.set_result(callback())
        except Exception as exc:
            done.set_exception(exc)

    bridge.post(deliver)
    try:
        return done.result(timeout=timeout)
    except TimeoutError:
        if done.cancel():
            raise TimeoutError("Qt 主线程繁忙，已取消排队的请求") from None
        # 操作已经开始，不能宣称取消或放任后续重复执行。
        return done.result()


def _active(scope, session):
    from .frontend import active_view
    from .widgets.tab_manager_window import TabManagerWindow

    chat = active_view()
    tm = TabManagerWindow.get_instance()
    if tm is None or chat is None or tm.get_current_window() is not chat:
        raise RuntimeError("没有活动的对话窗口")
    backend = chat.backend
    if not scope or scope != backend.tool_resources.scope_id or session != (backend.selected_session_id or ""):
        raise PermissionError("仅允许操作调用工具的当前会话")
    return tm, chat


def _png(widget):
    from PyQt5.QtCore import QBuffer, QIODevice

    if widget.width() * widget.height() * widget.devicePixelRatioF() ** 2 > 1024 * 1024:
        raise ValueError("控件超过预览尺寸上限")
    pixels = widget.grab()
    buffer = QBuffer()
    if pixels.isNull() or not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not pixels.save(buffer, "PNG"):
        raise RuntimeError("控件绘制结果不可用")
    raw = bytes(buffer.data())
    if len(raw) > 1024 * 1024:
        raise ValueError("预览图片过大")
    return {"mime": "image/png", "data": base64.b64encode(raw).decode("ascii")}, sha256(raw).hexdigest()


def preview(tm, chat, target, image=True):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QAbstractButton, QLabel

    # 动态目标必须由布局事务实际创建，绝不把工具字符串当作属性路径。
    targets = {}
    for (cls, method, key), added in vars(chat).get("_live_insertions", {}).items():
        if sip.isdeleted(added) or not isinstance(added, (QAbstractButton, QLabel)) or not chat.isAncestorOf(added):
            continue
        if not cls.__module__.startswith("plugins.qt_frontend."):
            continue
        source = cls.__module__.removeprefix("plugins.qt_frontend.").replace(".", "/") + ".py"
        targets[f"added:{cls.__name__}.{method}.{key}"] = (added, source)
    if type(target) is not str or type(image) is not bool:
        raise ValueError("未知预览目标或参数")
    if target in targets:
        widget, source = targets[target]
        path = target
    elif target in _TARGETS:
        path, source = _TARGETS[target]
        widget = chat if path else tm
        for attr in path.split(".") if path else ():
            widget = getattr(widget, attr)
    else:
        raise ValueError("未知预览目标或参数")
    receipt = reload_status("qt_frontend")
    report = {
        "target": target,
        "type": type(widget).__name__,
        "visible": widget.isVisible(),
        "size": [widget.width(), widget.height()],
        "dpr": widget.devicePixelRatioF(),
        "revision": source_revision("qt_frontend", source),
        "frontend_generation": getattr(tm, "_frontend_generation", 0),
        "reload": {
            k: receipt[k]
            for k in ("state", "stage", "reason", "error_type", "file", "line", "pending", "applied")
            if k in receipt
        },
    }
    png = None
    if image and path and widget.isVisible():
        png, report["pixel_sha256"] = _png(widget)
    if not path:
        report["targets"] = [*_TARGETS, *targets]
        report["views"] = len(tm._windows) + int(tm._draft_window is not None)
    return report, png


def for_executor(host):
    scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")

    def invoke(*, session, target, image=True):
        return _on_main(lambda: preview(*_active(scope, session), target, image))

    return invoke


def rebuild_for_executor(host):
    scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")

    def invoke(*, session, target, generation, frontend_generation):
        from .live_frontend import rebuild

        return _on_main(lambda: rebuild(*_active(scope, session), target, generation, frontend_generation))

    return invoke


def studio_for_executor(host, ctx):
    """The stable tool port discovers the studio only after its actual UI publication."""
    scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")

    def invoke(*, session, action, **args):
        def edit():
            # This is a specific desktop-studio tool bridge, not a generic remote UI gateway.
            if ctx.plugin != "desktop-studio" or ctx.check_access is None:
                raise PermissionError("当前调用没有桌面工坊权限")
            ctx.check_access()
            _, chat = _active(scope, session)
            pool = ctx.registry.build_pool(surface="ui", host=chat, plugin=ctx.plugin)
            service = "service.desktop-studio:edit"
            if service not in pool:
                raise PermissionError("桌面工坊尚未加载或未授权")
            # The frontend's window id and backend's executor scope are distinct identifiers.
            return pool[service]("submit", chat._window_id, session, action, **args)

        return _on_main(edit)

    return invoke
