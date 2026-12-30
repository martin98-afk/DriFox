"""生成同步或异步服务的原生 Qt 消费端。只通过公开 SDK 和卡片上下文取能力。"""


def service_card_template(name, cid, *, data=False):
    from drifox_zero.capabilities.catalog import service_owner
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE

    owner = service_owner(cid) if isinstance(cid, str) else ""
    if not PLUGIN_NAME_RE.fullmatch(name) or ".." in name:
        raise ValueError("卡片目录名无效")
    if not owner or ".." in owner or owner == name:
        raise ValueError("卡片需要其他插件的无参服务 --service service.<插件名>:<操作>")
    manifest = {
        "name": name,
        "type": "user",
        "api_version": 2,
        "version": "0.1.0",
        "components": {"ui": True},
        "capabilities": ["ui.slots", "task.background", cid],
        "dependencies": {"plugins": {owner: "*"}},
    }
    source = _CARD.replace("{plugin}", repr(name)).replace("{service}", repr(cid))
    source = source.replace("{data}", repr(data))
    return manifest, {"ui/__init__.py": source}, name


_CARD = r"""import asyncio
import inspect
import json

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from drifox_zero.sdk import theme_manager

NAME = {plugin}
SERVICE = {service}
DATA = {data}


def fetch(action, raw):
    # 接口调用与格式化均在后台执行。只把有限长度的纯文本交给 Qt。
    if raw is None:
        value = action()
    else:
        import math

        if len(raw) > 8192:
            return None
        try:
            values = json.loads(raw)
            if not isinstance(values, list) or not all(type(v) in (float, int) and math.isfinite(v) for v in values):
                return None
        except (ValueError, OverflowError, RecursionError):
            return None
        value = action(values)
    if inspect.isawaitable(value):
        value = asyncio.run(value)
    parts, remaining = [], 8192
    for part in json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(value):
        parts.append(part[:remaining])
        remaining -= len(part)
        if remaining < 0:
            parts.append("\n… 仅显示前 8192 个字符")
            break
    return "".join(parts)


class ServiceCard(QWidget):
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._context = dict
        self._scope = None
        self._stop_watch = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("数据汇总" if DATA else "服务结果", self)
        title.setStyleSheet("font-size: 17px; font-weight: 600;")
        header.addWidget(title, 1)
        self.button = QPushButton("计算" if DATA else "获取结果", self)
        self.button.clicked.connect(self.refresh)
        header.addWidget(self.button)
        layout.addLayout(header)
        service = QLabel(SERVICE, self)
        service.setWordWrap(True)
        service.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(service)
        self.values = None
        if DATA:
            label = QLabel("输入数字数组", self)
            layout.addWidget(label)
            self.values = QLineEdit("[1, 2, 3]", self)
            self.values.setMaxLength(8193)  # 多留一位检测超长粘贴，拒绝截断后的输入
            self.values.setAccessibleName(label.text())
            self.values.setPlaceholderText("例如 [1, 2, 3]")
            self.values.returnPressed.connect(self.refresh)
            layout.addWidget(self.values)
        self.output = QPlainTextEdit(self)
        self.output.setReadOnly(True)
        self.output.setAccessibleName("服务返回内容")
        self.output.setPlaceholderText("这里会显示数量、总和、最小值和最大值" if DATA else "点击右上角按钮调用服务")
        layout.addWidget(self.output, 1)
        self.status = QLabel("按回车或点击计算" if DATA else "尚未调用", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh_style()

    def set_context_provider(self, provider):
        self._context = provider
        self.refresh_style()

    def refresh_style(self):
        colors = (self._context() or {}).get("colors") or theme_manager.get_current_colors() or {}
        text = colors.get("text_primary") or ("#232830" if theme_manager.is_light_theme() else "#eef1f7")
        border = colors.get("border") or "rgba(128,128,128,0.3)"
        self.setStyleSheet(
            f"QLabel, QLineEdit, QPlainTextEdit {{color:{text};}}"
            "QPushButton {background:#146b62; color:white; padding:7px 14px; border-radius:7px;}"
            "QPushButton:hover {background:#0b8075;}"
            "QPushButton:disabled {background:#536b69;}"
            f"QPlainTextEdit, QLineEdit {{border:1px solid {border}; border-radius:10px; padding:10px;"
            "background:rgba(128,128,128,0.07);}"
        )

    refresh_theme = refresh_style

    def show_card(self):
        self.refresh_style()
        self.show()

    def refresh(self):
        if not self.button.isEnabled():
            return
        raw = self.values.text() if self.values is not None else None
        if self.values is not None:
            self.values.setReadOnly(True)
        self.button.setDisabled(True)
        self.button.setText("请求中…")
        self.status.setText("正在等待服务返回")
        self.output.clear()
        try:
            if self._scope is not None:
                self._scope.close()
            pool = (self._context() or {}).get("capabilities")
            if pool is None or SERVICE not in pool:
                self.finish("请检查服务插件是否启用，并确认卡片已获授权")
                return
            # 绑定控件和插件代，任一销毁都会取消等待并丢弃迟到的回调。
            scope = self._scope = pool.branch("task.background", SERVICE, owner=self)
            action = scope[SERVICE]

            def display(text):
                if SERVICE not in scope or scope[SERVICE] is not action:
                    self.finish("服务已更新，请再次获取")
                elif text is None:
                    self.finish("请输入不超过 8192 字符的数字数组，例如 [1, 2, 3]")
                else:
                    self.finish("已更新", text)

            job = scope["task.background"](
                lambda handle: fetch(action, raw),
                name="读取服务结果",
                on_done=display,
                on_error=lambda exc: self.finish("调用失败，请检查服务状态"),
            )
            # 宿主取消任务时不会触发完成或失败回调。
            self._stop_watch = scope.timer(250, lambda: self.finish("请求已取消") if job.cancelled() else None)
        except Exception:
            self.finish("暂时无法调用，请检查授权或稍后重试")

    def finish(self, status, text=None):
        if self._stop_watch:
            self._stop_watch()
            self._stop_watch = None
        if text is not None:
            self.output.setPlainText(text)
        self.status.setText(status)
        if self.values is not None:
            self.values.setReadOnly(False)
        self.button.setText("计算" if DATA else "刷新" if text is not None else "重试")
        self.button.setEnabled(True)


def register_ui(registry):
    registry["ui.slots"](
        "register", slot="card:floating", entry_id=NAME,
        widget_class=ServiceCard,
        title=NAME,
        container="right",
        metadata={"primary_entry": "sidebar"},
    )
"""
