"""模型选择卡片：Qt 管理配置与生命周期，Servo 负责列表交互。"""

import json

from PyQt5.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QVariantAnimation, pyqtSignal, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget

from app.core.modelmeta.model_capabilities import resolve_capabilities_for_model
from app.utils.motion import Animations, retarget
from app.widgets.capability_badges import build_capability_tooltip, effort_values_of
from app.widgets.cards.settings.provider_edit_web_card import _provider_icon_uri
from app.widgets.cards.settings.web_pages import model_selector
from app.widgets.servo_channel import LocalDocumentTransport
from app.widgets.servo_view import ServoView, chat_servo_owner


def _format_cost_number(value) -> str:
    """输入栏和选择卡共用，最多三位小数。"""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return f"{value:.3f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _model_row(model, provider, selected, index):
    caps = resolve_capabilities_for_model(model, provider)
    cost = caps.get("cost") or {}
    prices = [_format_cost_number(cost.get(k)) or "—" for k in ("input", "output", "cache_read")]
    note = (caps.get("note") or "").strip()
    details = [model, build_capability_tooltip(caps)]
    if cost:
        details.append("输入 / 输出 / 缓存读：" + " / ".join(prices) + " 美元 / 百万 Token")
        if cost.get("cache_write") is not None:
            details.append(f"缓存写：{_format_cost_number(cost['cache_write'])} 美元 / 百万 Token")
    return {
        "id": index,
        "name": model,
        "selected": selected,
        "prices": prices,
        "flags": [bool(caps.get("supports_thinking")), bool(effort_values_of(caps)), bool(caps.get("supports_vision"))],
        "note": bool(note),
        "tip": "\n".join(filter(None, [*details, note])),
    }


class _PickerBridge(QObject):
    def __init__(self, card, channel):
        super().__init__(channel)
        self.card = card

    @pyqtSlot()
    def ready(self):
        if self is self.card._bridge:
            self.card._ready = True
            self.card._push(reset=True)

    @pyqtSlot(int, int)
    def choose(self, revision, index):
        card = self.card
        if self is card._bridge and revision == card._revision and 0 <= index < len(card._choices):
            card.modelSelected.emit(*card._choices[index])

    @pyqtSlot()
    def edit(self):
        self.card.editRequested.emit()

    @pyqtSlot()
    def create(self):
        self.card.addRequested.emit()

    @pyqtSlot()
    def dismiss(self):
        self.card.closeRequested.emit()

    @pyqtSlot(int)
    def height(self, value):
        """网页量出的 header+list+footer 高度，用来把卡片收回内容高度。"""
        if self is self.card._bridge:
            self.card._on_web_height(int(value))


class ModelSelectorCardContent(QWidget):
    modelSelected = pyqtSignal(str, str)
    editRequested = pyqtSignal()
    addRequested = pyqtSignal()
    closeRequested = pyqtSignal()
    heightChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._view = self._bridge = None
        self._ready = False
        self._revision = 0
        self._sent = -1
        self._web_height = 0
        self._groups = []
        self._choices = []
        self._icons = []
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._release)

    def set_providers_data(self, provider_models, current_provider, current_model, display_to_provider_name=None):
        names = display_to_provider_name or {}
        groups, choices, icons = [], [], []
        for display, models, _ in provider_models:
            provider = names.get(display, display)
            rows, seen = [], set()
            for model in models:
                key = model.strip().casefold()
                if not key or key in seen:
                    continue
                seen.add(key)
                selected = display == current_provider and key == current_model.strip().casefold()
                rows.append(_model_row(model, provider, selected, len(choices)))
                choices.append((display, model))
            if rows:
                groups.append({"name": display, "icon": _provider_icon_uri(provider), "models": rows})
                icons.append(provider)
        self._icons = icons
        if groups != self._groups:
            self._groups, self._choices = groups, choices
            self._revision += 1
            self._push(reset=False)

    def _push(self, *, reset):
        if not self._ready or not self.isVisible():
            return
        changed = self._sent != self._revision
        if not changed and not reset:
            return
        payload = json.dumps(self._groups, ensure_ascii=False) if changed else "null"
        self._view.runJavaScript(f"window.renderPicker({self._revision},{payload},{json.dumps(reset)})")
        self._sent = self._revision

    def showEvent(self, event):
        super().showEvent(event)
        self._idle.stop()
        if self._view is None:
            view = self._view = ServoView(self, transparent=True, chat_owner=chat_servo_owner(self))
            self._layout.addWidget(view)
            channel = QWebChannel(view)
            self._bridge = _PickerBridge(self, channel)
            channel.registerObject("picker", self._bridge)
            self._transport = LocalDocumentTransport(view, channel, "connectPicker")
            view.setHtml(model_selector.document())
            self._transport.bind_document(view.url())
        self._view.setFocus()
        self._push(reset=True)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._idle.start(30000)

    def reflow(self):
        """让网页按当前视口重算一次布局（浮层显示后补报高度用）。"""
        if self._ready and self._view is not None:
            self._view.runJavaScript("layout()")

    def _release(self):
        if self._view is not None and not self.isVisible():
            self._ready = False
            self._sent = -1
            self._layout.removeWidget(self._view)
            self._view.deleteLater()
            self._view = self._bridge = self._transport = None

    def refresh_style(self):
        if not self._view:
            return
        if self._ready:
            css = json.dumps(model_selector.theme())
            self._view.runJavaScript(f"document.getElementById('theme').textContent={css};layout()")
        for group, provider in zip(self._groups, self._icons):
            icon = _provider_icon_uri(provider)
            if group["icon"] != icon:
                group["icon"] = icon
                self._revision += 1
        self._push(reset=False)

    def _on_web_height(self, value: int):
        """网页内容高度 → 浮层收缩。

        列表自带 max-height，这里拿到的是最终可视高度；只做安全钳制，
        避免布局中途量到 0 或整页高度把浮层顶出屏幕。
        """
        value = max(120, min(int(value), 720))
        if value == self._web_height:
            return
        self._web_height = value
        self.heightChanged.emit(value)


class ModelSelectorPopup(QWidget):
    """选模浮层：锚定模型按钮上方，点外部或切走即收。

    与项目菜单同构（Qt.Tool + 自绘圆角面）：不再占对话区槽位，
    高度跟网页内容走，打开时盖在消息之上。
    """

    WIDTH = 562
    MIN_HEIGHT = 160
    MAX_HEIGHT = 760

    def __init__(self, anchor=None, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setObjectName("modelPickerPopup")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._anchor = anchor
        self._content_height = 0
        # 向上展开：窗口高度 1 → 全高，surface 固定全高并底对齐，多出来的上半
        # 部分由窗口裁掉。surface 尺寸全程不变 —— Servo 视口不抖动，也就不会
        # 每帧重排（逐帧改高度做展开，代价正在这里）。
        self.surface = QFrame(self)
        self.surface.setObjectName("modelPickerSurface")
        self._surface_layout = QVBoxLayout(self.surface)
        self._surface_layout.setContentsMargins(1, 1, 1, 1)
        self.content = None
        self._pending_height = 0
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._apply_height)
        self._reveal_progress = 0.0
        self._full_height = 0
        self._geo_x = 0
        self._geo_bottom = 0
        self._dismissing = False
        self._reveal = QVariantAnimation(self)
        self._reveal.setStartValue(0.0)
        self._reveal.setEndValue(0.0)
        self._reveal.valueChanged.connect(self._on_reveal)
        self.refresh_style()

    def attach_content(self, content):
        self.content = content
        content.heightChanged.connect(self.set_content_height)
        self._surface_layout.addWidget(content)

    def refresh_style(self):
        from app.utils.design_tokens import Colors

        self.setStyleSheet(
            "QWidget#modelPickerPopup { background: transparent; border: none; }"
            f"QFrame#modelPickerSurface {{ background: {Colors.CARD_BG.format(alpha=255)};"
            f" border: 1px solid {Colors.BORDER}; border-radius: 12px; }}"
        )
        if self.content is not None:
            self.content.refresh_style()

    def set_content_height(self, height):
        """网页上报高度 → 去抖 60ms 后再应用。

        首帧测量会经历 120 → 387 → 369 这类过渡值，逐个应用会让浮层
        抽动两次；只取稳定后的那次。
        """
        height = max(self.MIN_HEIGHT, min(int(height), self.MAX_HEIGHT))
        self._pending_height = height
        self._height_timer.start(60)

    def _apply_height(self):
        height = self._pending_height
        if height == self._content_height:
            return
        self._content_height = height
        if self.isVisible():
            self._sync_geometry()

    def show_at(self, anchor=None):
        """锚定到按钮并展开。关闭动画中途再来一次会从当前进度续回全开。"""
        if anchor is not None:
            self._anchor = anchor
        self._dismissing = False
        was_visible = self.isVisible()
        self._sync_geometry()
        if not was_visible:
            self._reveal.stop()
            self._reveal_progress = 0.0
            self._apply_reveal()
            self.show()
        self.raise_()
        self.activateWindow()
        self._animate_reveal(1.0)

    def _sync_geometry(self):
        point = QPoint(0, 0)
        screen = None
        if self._anchor is not None:
            point = self._anchor.mapToGlobal(QPoint(0, 0))
            screen = QApplication.screenAt(point)
        screen = screen or self.screen() or QApplication.primaryScreen()
        bounds = screen.availableGeometry()
        width = min(self.WIDTH, max(320, bounds.width() - 24))
        height = min(self._content_height or 380, max(self.MIN_HEIGHT, bounds.height() - 80)) + 2
        x = min(max(point.x(), bounds.left() + 8), bounds.right() - width + 1)
        y = point.y() - height - 8
        if y < bounds.top() + 8:
            # 上方放不下（按钮贴顶）→ 改到按钮下方
            base = point.y() + (self._anchor.height() if self._anchor is not None else 0)
            y = base + 8
        y = min(max(y, bounds.top() + 8), bounds.bottom() - height + 1)
        self.setFixedWidth(width)
        self._geo_x = x
        self._geo_bottom = y + height
        self._full_height = height
        self._apply_reveal()

    def _on_reveal(self, value):
        self._reveal_progress = max(0.0, min(1.0, float(value)))
        self._apply_reveal()

    def _apply_reveal(self):
        """按进度摆窗口与 surface：底边钉死，窗口高度从 1px 长到全高。

        surface 恒为全高、底对齐窗口，于是它只是被窗口「揭盖」，自身尺寸
        不变 —— 这是展开过程不触发 Servo 重排的关键。
        """
        if self._full_height <= 0:
            return
        height = max(1, int(round(1 + (self._full_height - 1) * self._reveal_progress)))
        self.setFixedHeight(height)
        self.move(self._geo_x, self._geo_bottom - height)
        self.surface.setGeometry(0, height - self._full_height, self.width(), self._full_height)

    def _animate_reveal(self, target):
        rising = target > self._reveal_progress
        started = retarget(
            self._reveal,
            self._reveal_progress,
            target,
            duration=Animations.ENTER_MS if rising else Animations.EXIT_MS,
            curve=Animations.EASE_ENTER if rising else Animations.EASE_EXIT,
            epsilon=0.001,
            on_finished=self._on_reveal_finished if target <= 0.0 else None,
        )
        if started:
            return
        # 减少动态效果或已到位：直接定格，保留状态变化、去掉运动过程
        self._reveal_progress = target
        self._apply_reveal()
        if target <= 0.0:
            self._on_reveal_finished()

    def _on_reveal_finished(self):
        if self._dismissing:
            self._dismissing = False
            self.close()

    @property
    def is_closing(self) -> bool:
        """收起动画进行中：窗口仍可见，但已在离场。"""
        return self._dismissing

    def dismiss(self):
        """反向展开再关闭：点外部、Esc、切走 app 都走这里。"""
        if self._dismissing or not self.isVisible():
            return
        self._dismissing = True
        self._animate_reveal(0.0)

    def showEvent(self, event):
        super().showEvent(event)
        # 视口尺寸在显示后才确定：补一次网页重排，高度才能按内容校准
        if self.content is not None:
            QTimer.singleShot(0, self.content.reflow)
        # Tool 窗口没有 popup grab：点外部关闭、切到别的 app 关闭都在 app 级过滤器里补。
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event):
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.MouseButtonPress:
            if not self.frameGeometry().contains(event.globalPos()):
                self.dismiss()
                # 吞掉这次按下：等价 popup 的 WA_NoMouseReplay，禁止下层控件
                # 在浮层关闭后「接力」响应（否则点模型按钮会关掉又立刻重开）。
                return True
        elif kind == QEvent.ApplicationDeactivate:
            self.dismiss()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)
