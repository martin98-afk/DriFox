"""桌面窗口现场。只存本机布局与当前会话 ID，正文仍由历史服务管理。"""

from loguru import logger
from PyQt5.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PyQt5.QtWidgets import QApplication

from ..dependencies import base_settings, base_state
from ..dispatch import unwatch_setting, watch_setting

_KEY = "desktop_window"


def visible_rect(saved, areas: list[QRect], minimum) -> QRect:
    """按客户区逻辑坐标往返。跨屏时选重合面积最大的屏幕，原屏移除则居中。"""
    if not areas:
        return QRect(0, 0, 1100, 800)
    area = areas[0]
    rect = QRect()
    if (
        isinstance(saved, list)
        and len(saved) == 4
        and all(type(n) is int and abs(n) <= 1_000_000 for n in saved)
        and saved[2] > 0
        and saved[3] > 0
    ):
        rect = QRect(*saved)
    if not rect.isValid():
        rect = QRect(0, 0, 1100, 800)
        center = True
    else:

        def overlap(screen):
            part = rect.intersected(screen)
            return part.width() * part.height()

        area = max(areas, key=overlap)
        center = not rect.intersects(area)
    rect.setSize(rect.size().expandedTo(minimum).boundedTo(area.size()))
    if center:
        rect.moveCenter(area.center())
    else:
        rect.moveLeft(max(area.left(), min(rect.left(), area.right() - rect.width() + 1)))
        rect.moveTop(max(area.top(), min(rect.top(), area.bottom() - rect.height() + 1)))
    return rect


class DesktopState(QObject):
    enabled = True
    _stopped = False
    _write_unconfirmed = False

    def __init__(self, window):
        super().__init__(window)
        try:
            saved = base_state.get(_KEY)
        except Exception:
            logger.exception("[Desktop] 无法读取窗口状态")
            saved = None
        self.saved = saved if isinstance(saved, dict) else {}
        self.ready = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.save)
        window.activeTabChanged.connect(self.schedule)
        window.tabCountChanged.connect(self.schedule)
        window.installEventFilter(self)
        self.bind_settings()

    def bind_settings(self):
        # 热更新时旧窗口和配置服务可能分批更新，同一项仅订阅一次。
        if self._stopped:
            return
        item = getattr(base_settings(), "remember_desktop_state", None)
        if item is getattr(self, "_setting", None):
            return
        self._unbind_setting()
        if item is not None:
            self._setting = item
            watch_setting(item, self._setting_changed)
            self._setting_changed(item)

    def _unbind_setting(self):
        if (item := getattr(self, "_setting", None)) is not None:
            self._setting = None
            unwatch_setting(self, item)

    def _setting_changed(self, item):
        if item is not self._setting or self.enabled == bool(item.value):
            return
        self.enabled = bool(item.value)
        if self.enabled:
            # 重新开启时记录当前页面，不在运行中跳回旧会话。
            self.save()
        else:
            self.timer.stop()
            self.saved = {}
            self._write({})

    def _write(self, data: dict):
        # 状态服务会保留失败的提交。即使随后切回上次已保存的会话，也要用最新选择覆盖待写值。
        try:
            base_state.set(_KEY, data)
        except Exception:
            self._write_unconfirmed = True
            logger.exception("[Desktop] 保存窗口状态失败" if data else "[Desktop] 清除窗口状态失败")
        else:
            self._write_unconfirmed = False
            self.saved = data

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.WindowStateChange):
            self.schedule()
        elif event.type() in (QEvent.WindowDeactivate, QEvent.Hide) and self.timer.isActive():
            self.save()
        return False

    def schedule(self):
        if self.enabled:
            self.timer.start()

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self.enabled = False
        self._unbind_setting()
        self.timer.stop()
        window = self.parent()
        if window is not None:
            window.removeEventFilter(self)
            for signal in (window.activeTabChanged, window.tabCountChanged):
                try:
                    signal.disconnect(self.schedule)
                except TypeError, RuntimeError:
                    # 热更新或退出时，某一条连接可能已先于状态对象被移除。
                    pass
        self.deleteLater()

    def restore_geometry(self):
        window = self.parent()
        areas = [screen.availableGeometry() for screen in QApplication.screens()]
        window.setGeometry(visible_rect(self.saved.get("rect"), areas, window.minimumSize()))
        if self.saved.get("fullscreen") is True:
            window.setWindowState(Qt.WindowFullScreen)
        elif self.saved.get("maximized") is True:
            window.setWindowState(Qt.WindowMaximized)

    def sidebar_collapsed(self, default):
        if not self.enabled:
            return False
        value = self.saved.get("sidebar_collapsed")
        return value if isinstance(value, bool) else default

    def seed_layout(self, scope):
        if not scope or not self.enabled:
            return
        window = self.parent()
        for key, memory in (
            ("sidebar_collapsed", window._sidebar_collapsed_by_scope),
            ("workbench_visible", window._wb_visible_by_scope),
        ):
            value = self.saved.get(key)
            if isinstance(value, bool):
                memory.setdefault(scope, value)

    def open_initial_session(self, view, settled=None):
        """Restore the first conversation after the new-draft receipt, never before it."""
        window = self.parent()

        def complete(result=None, error=None):
            try:
                if error is not None:
                    logger.warning(f"[Desktop] 首个会话创建失败: {error}")
                    return
                if not self.enabled:
                    return
                if view is not window._draft_window or getattr(view, "_pending_history_load", None):
                    return
                sid = self.saved.get("session_id")
                if not isinstance(sid, str) or not sid or view._is_temp_scope:
                    return
                history = view.history_manager
                if not history:
                    return
                revision = getattr(history, "navigation_revision", None)
                if settled is not None and callable(revision):
                    # A team member may be hidden inside a merged history row.
                    # The async activation performs the authoritative existence check.
                    self.seed_layout(sid)
                    window.defer_session_activation(sid, member=True)
                    return
                if history.is_archiving(sid) or not history.get_session_header(sid, allow_full_read=False):
                    return
                self.seed_layout(sid)
                if not window.defer_session_activation(sid):
                    window.activate_session_window(sid)
            except Exception:
                logger.exception("[Desktop] 无法恢复上次会话")
            finally:
                self.ready = True
                self.schedule()
                if settled is not None:
                    settled(result, error)

        try:
            if view is not window._draft_window or getattr(view, "_pending_history_load", None):
                self.ready = True
                self.schedule()
                if settled is not None:
                    settled(None, None)
                return
            if settled is None:
                view._create_new_session(defer_session_start_hook=True)
                complete()
            else:
                view._create_new_session(defer_session_start_hook=True, interactive=True, settled=complete)
        except Exception as exc:
            complete(None, exc)

    def save(self):
        if self._stopped:
            return
        self.timer.stop()
        if not self.enabled:
            if self._write_unconfirmed:
                self._write({})
            return
        window = self.parent()
        if not window._geometry_applied:
            return
        try:
            data = self.saved.copy()
            # normalGeometry 与 setGeometry 均使用客户区，避免重启后按标题栏高度漂移。
            special = window.isMinimized() or window.isMaximized() or window.isFullScreen()
            rect = window.normalGeometry() if special else window.geometry()
            if rect.isValid():
                data["rect"] = list(rect.getRect())
                data["maximized"] = window.isMaximized()
                data["fullscreen"] = window.isFullScreen()
            view = window.get_current_window()
            if self.ready and view is not None:
                pending = getattr(view, "_pending_history_load", None)
                # 首次历史读取期间退出，不能让临时过渡的空白页覆盖原会话。
                if pending is None or pending.session_id != data.get("session_id"):
                    sid = view._current_session_id or ""
                    scope = sid or view._window_id
                    # 历史卡片可在启动草稿中直接绑定记录，未必经过 promote_draft。
                    # 此时以已显示的会话为准，不能仅凭外壳的草稿标志丢掉会话。
                    blank = view._is_new_chat_draft and getattr(view, "_displayed_session_id", None) != sid
                    data["session_id"] = "" if view._is_temp_scope or blank else sid
                    data["sidebar_collapsed"] = window._sidebar_collapsed_by_scope.get(scope, False)
                    data["workbench_visible"] = window._wb_visible_by_scope.get(scope, False)
            if self._write_unconfirmed or data != self.saved:
                self._write(data)
        except Exception:
            logger.exception("[Desktop] 保存窗口状态失败")
