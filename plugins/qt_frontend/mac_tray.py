"""macOS 托盘右键直接调用 Qt 的菜单动作，跳过原生按钮的鼠标跟踪。"""

from loguru import logger


def _dispatch_right_click(event, icon, button_type):
    window = event.window()
    if window is None:
        return event
    view = window.contentView()
    if view is None:
        return event
    # 状态栏的可点击区域包括图标两侧留白。按窗口中心命中按钮，避免依赖
    # AppKit 私有窗口类名或固定的子视图层级。普通 Qt 窗口的事件原样放行。
    frame = view.frame()
    button = view.hitTest_((frame.origin.x + frame.size.width / 2, frame.origin.y + frame.size.height / 2))
    if not isinstance(button, button_type) or button.toolTip() != icon.toolTip():
        return event
    target, action = button.target(), button.action()
    if target is None or not action:
        return event
    # Qt 5 已将原生菜单绑定到按下动作。直接派发一次并吞掉原事件，
    # 避免菜单关闭后 NSStatusBarButton 再进入 trackMouse:untilMouseUp:。
    if button.sendAction_to_(action, target):
        return None
    return event


def monitor_tray_right_click(icon):
    """仅接收本进程右键按下事件，随托盘一起注销。"""
    try:
        from AppKit import NSEvent, NSEventMaskRightMouseDown, NSStatusBarButton

        def handle(event):
            try:
                return _dispatch_right_click(event, icon, NSStatusBarButton)
            except Exception:
                logger.exception("托盘右键转发失败，交还系统处理")
                return event

        token = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(NSEventMaskRightMouseDown, handle)
    except Exception as exc:
        logger.warning("无法安装 macOS 托盘右键监听，保留系统处理 {}", exc)
        return None

    def remove():
        NSEvent.removeMonitor_(token)

    return remove
