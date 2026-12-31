"""页脚外观与可见项。配置存取和变更通知都由宿主能力池提供。"""

from PyQt5.QtCore import QPointF, QRectF, QSize, Qt, QSignalBlocker, pyqtSlot
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QAbstractButton, QButtonGroup, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from . import elapsed_info, model_info
from .visuals import Charts, _alpha, _line, _palette, _pen, _text, paint_metrics

_STYLES = {"curve": "流速曲线", "dial": "夜间仪表", "ring": "上下文环"}
_FIELDS = {
    "model": "模型名称", "elapsed": "本轮耗时", "speed": "生成速度", "cost": "本轮费用",
    "tokens": "本轮输出 Token", "context": "上下文占比", "ttft": "首字延迟",
}
_EXAMPLE = dict(
    role="assistant", model_name="DeepSeek V3.2", elapsed=12.8, streaming=False,
    token_usage=dict(input=23552, limit=131072, output=940, generation_ms=10880, ttft_ms=420,
                     turn_cost=dict(usd=0.024)),
)
_SERIES = (14, 33, 31, 48, 41, 58, 65, 53, 78, 71, 77, 69, 84, 82, 91, 83, 87, 72, 81, 69, 76, 80, 90, 92, 83, 86)


def _dark():
    from drifox_zero.sdk import is_light_theme

    return not is_light_theme()


class StyleChoice(QAbstractButton):
    def __init__(self, key, charts, parent):
        super().__init__(parent)
        self.key = key
        self.charts = charts
        self.setText(_STYLES[key])
        self.setAccessibleName(self.text())
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(84)

    def sizeHint(self):
        return QSize(164, 120)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dark = _dark()
        _, ink, muted, border, accent = _palette(dark)
        checked = self.isChecked()
        edge = accent if checked else muted if self.underMouse() or self.hasFocus() else border
        outline = _pen(edge, 1.8 if checked else 1)
        if self.hasFocus() and not checked:
            outline.setStyle(Qt.PenStyle.DotLine)
        p.setPen(outline)
        p.setBrush(_alpha(accent, 22 if checked else 10 if self.underMouse() else 0))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 11, 11)
        colors = _palette(dark, self.key)
        frame = QRectF(7, 7, self.width() - 14, 78)
        p.setBrush(QColor(colors[0]))
        p.setPen(_pen(_alpha(colors[4], 42)))
        p.drawRoundedRect(frame, 7, 7)
        p.save()
        p.setClipRect(frame.adjusted(1, 1, -1, -1))
        p.translate(frame.center())
        scale = min(frame.width() / 204, frame.height() / 96)
        p.scale(scale, scale)
        p.translate(-108, -78)
        p.setClipRect(QRectF(0, 29, 216, 97), Qt.ClipOperation.IntersectClip)
        self.charts.paint(p, self.key, colors, 420, 12.8)
        p.restore()
        y = 101
        _text(p, 10, y, self.text(), accent if checked else ink, 12, checked, width=self.width() - 34)
        if checked:
            x = self.width() - 17
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(accent))
            p.drawEllipse(QPointF(x, y), 7, 7)
            _line(p, "#ffffff", (x - 3, y), (x - 1, y + 2), (x + 3, y - 2))
        p.end()


class FooterExample(QWidget):
    def __init__(self, insights, parent):
        super().__init__(parent)
        self.insights = insights
        self.setFixedHeight(42)
        self.setAccessibleName("页脚预览，示例数据")

    def paintEvent(self, a0):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dark = _dark()
        bg, ink, muted, border, _ = _palette(dark)
        p.setPen(_pen(border))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        ctx = dict(_EXAMPLE, card=self)
        left = []
        if self.insights.enabled("model") and (model := model_info(ctx)):
            left.append(model["text"] + " ▾")
        if self.insights.enabled("elapsed") and (elapsed := elapsed_info(ctx)):
            left.append(elapsed["text"])
        metrics = self.insights.footer(ctx)
        if not left and not metrics:
            _text(p, self.width() / 2, 21, "已隐藏全部页脚信息", muted, 12, center=True)
        else:
            title = "  ·  ".join(left) + ("  ·  " if left and metrics else "")
            font = p.font()
            font.setPixelSize(12)
            p.setFont(font)
            width = p.fontMetrics().horizontalAdvance(title + (metrics["text"] if metrics else "")) + 26
            scale = min(1.0, (self.width() - 16) / width)
            p.translate(8, 21 * (1 - scale))
            p.scale(scale, scale)
            advance = _text(p, 3, 21, title, ink)
            if metrics:
                p.translate(advance, 0)
                paint_metrics(p, self, metrics["decoration"], dark)
        p.end()


def register_settings(slots, insights):
    class SettingsCard(QWidget):
        def __init__(self, parent=None):
            from drifox_zero.sdk import BodyLabel, CaptionLabel, StrongBodyLabel, SwitchButton

            super().__init__(parent)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(6, 6, 6, 6)
            layout.setSpacing(10)
            layout.addWidget(StrongBodyLabel("统计样式", self))
            choices = QHBoxLayout()
            choices.setSpacing(8)
            layout.addLayout(choices)
            group = QButtonGroup(self)
            self.choices = {}
            stats = insights.sample(dict(_EXAMPLE, card=self))
            stats["series"] = tuple(enumerate(_SERIES))
            charts = Charts(stats)
            for key in _STYLES:
                button = self.choices[key] = StyleChoice(key, charts, self)
                group.addButton(button)
                choices.addWidget(button, 1)
                button.clicked.connect(lambda _, k=key: self.save("style", k))
            self.preview = FooterExample(insights, self)
            layout.addWidget(self.preview)
            self.hint = CaptionLabel("预览使用示例数据，修改后自动保存。", self)
            self.hint.setWordWrap(True)
            layout.addWidget(self.hint)
            layout.addSpacing(6)
            layout.addWidget(StrongBodyLabel("页脚显示项目", self))
            grid = QGridLayout()
            grid.setHorizontalSpacing(18)
            grid.setVerticalSpacing(12)
            layout.addLayout(grid)
            self.switches = {}
            for i, (name, title) in enumerate(_FIELDS.items()):
                switch = self.switches[name] = SwitchButton(self)
                switch.setAccessibleName(title)
                switch.setOnText("")
                switch.setOffText("")
                row, col = divmod(i, 2)
                grid.addWidget(BodyLabel(title, self), row, col * 2)
                grid.addWidget(switch, row, col * 2 + 1, Qt.AlignmentFlag.AlignRight)
                switch.checkedChanged.connect(lambda on, k=name: self.save("show_" + k, on))
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(2, 1)
            insights.preferences_changed.connect(self.sync)
            self.sync()

        def save(self, key, value):
            saved = insights.pool["plugin.config.write"](key, value)
            self.hint.setText("预览使用示例数据，修改后自动保存。" if saved else "保存失败，已恢复原设置。")
            self.sync()

        @pyqtSlot()
        def sync(self):
            self.choices[insights.style].setChecked(True)
            for name, switch in self.switches.items():
                with QSignalBlocker(switch):
                    switch.setChecked(insights.enabled(name))
            self.preview.update()

        def reveal_setting(self, key):
            if key == "style":
                return self.choices[insights.style]
            return self.choices.get(key) or self.switches.get(key.removeprefix("show_"))

    slots(
        "register", slot="settings:plugins", entry_id="runtime-insights-config", title="运行时轮次统计",
        widget_class=SettingsCard, priority=20,
        metadata={"description": "选择统计样式和页脚显示项目", "search_items": lambda: [
            *({"key": key, "path": ["统计样式", title]} for key, title in _STYLES.items()),
            *({"key": "show_" + key, "path": ["页脚显示项目", title]} for key, title in _FIELDS.items()),
        ]},
    )
