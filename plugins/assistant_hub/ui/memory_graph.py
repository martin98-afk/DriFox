"""记忆关系和使用记录。沿实体关系导航，按原文版本提交修改。"""

from collections import Counter
from functools import partial
from html import escape

from PyQt5.QtCore import QPointF, QRectF, Qt, QSize
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPainterPath
from PyQt5.QtWidgets import (
    QComboBox,
    QGridLayout,
    QLabel,
    QPushButton,
    QListWidgetItem,
    QStackedWidget,
    QStyledItemDelegate,
    QStyle,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.plugins.sdk import Colors, install_fast_wheel

from .overlays import OverlayBase
from .snapshot_dialog import _panel_qss

_SCOPES = {"project": "项目", "global": "全局", "daily": "日志"}


def _font(px, bold=False):
    f = QFont()
    f.setPixelSize(px)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return f


def _label(text="", px=13, *, muted=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont(_font(px, not muted))
    label.setStyleSheet(f"background:transparent; color:{Colors.TEXT_MUTED if muted else Colors.TEXT_PRIMARY};")
    return label


def _button(text, primary=False):
    btn = QPushButton(text)
    btn.setAutoDefault(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFixedHeight(34)
    btn.setFont(_font(13, True))
    bg = Colors.TEXT_ACCENT if primary else "transparent"
    fg = ("#fff" if QColor(bg).lightness() < 155 else "#171b26") if primary else Colors.TEXT_PRIMARY
    btn.setStyleSheet(f"""
        QPushButton {{background:{bg}; color:{fg}; border:1px solid {bg if primary else Colors.BORDER};
                      padding:0 15px; border-radius:8px;}}
        QPushButton:hover {{ border-color:{Colors.TEXT_ACCENT}; background:{bg if primary else Colors.HOVER_BG}; }}
        QPushButton:disabled {{ background:transparent; color:{Colors.TEXT_MUTED}; border-color:{Colors.BORDER}; }}
    """)
    return btn


def _ink(dark, light):
    return dark if QColor(Colors.TEXT_PRIMARY).lightness() > 150 else light


def _text(painter, rect, text, color, size, bold=False, align=Qt.AlignmentFlag.AlignLeft):
    painter.setFont(_font(size, bold))
    painter.setPen(QColor(color))
    label = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width()))
    painter.drawText(rect, align | Qt.AlignmentFlag.AlignVCenter, label)


def _tint(color, alpha):
    tint = QColor(color)
    tint.setAlpha(alpha)
    return tint


class RowPainter(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(150, 58)

    def paint(self, painter, option, index):
        if painter is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(option.rect).adjusted(0, 2, -3, -2)
        selected = option.state & QStyle.StateFlag.State_Selected
        hover = option.state & QStyle.StateFlag.State_MouseOver
        if selected or hover:
            painter.setBrush(_tint(Colors.TEXT_ACCENT, 25 if selected else 12))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(r, 9, 9)
        title, subtitle, status = index.data(Qt.ItemDataRole.UserRole)
        color = Colors.TEXT_ACCENT if selected else Colors.TEXT_PRIMARY
        spare = 142 if status else 0
        _text(painter, r.adjusted(13, 4, -12 - spare, -24), title, color, 14, True)
        _text(painter, r.adjusted(13, 26, -12 - spare, -4), subtitle, Colors.TEXT_MUTED, 12)
        if status:
            _text(painter, r.adjusted(r.width() - 154, 0, -12, 0), status, color, 13, True, Qt.AlignmentFlag.AlignRight)
        painter.restore()


def _add_item(view, title, subtitle, status=""):
    item = QListWidgetItem()
    item.setData(Qt.ItemDataRole.UserRole, (title, subtitle, status))
    item.setToolTip(escape(title))
    view.addItem(item)


class Relations(QWidget):
    """以选中条目为中心，点击相邻节点继续追踪。"""

    def __init__(self, navigate):
        super().__init__()
        self.navigate = navigate
        self.links = []
        self.name = self.subtitle = ""
        self.setMouseTracking(True)

    def set_node(self, name, links, subtitle=""):
        self.name, self.links, self.subtitle = name, links, subtitle
        self.setMinimumHeight(max(140, len(links) * 58 + 28))
        self.update()

    def _box(self, index):
        h = len(self.links) * 58
        return QRectF(self.width() * 0.525, (self.height() - h) / 2 + index * 58 + 7, self.width() * 0.475 - 26, 44)

    def _target(self, point):
        if self.links and QRectF(28, self.height() / 2 - 36, 184, 72).contains(QPointF(point)):
            return -1
        for i, (_, _, target, _) in enumerate(self.links):
            if self._box(i).contains(QPointF(point)):
                return target
        return None

    def mouseMoveEvent(self, a0):
        if (event := a0) is None:
            return
        target = self._target(event.pos())
        self.setCursor(Qt.CursorShape.PointingHandCursor if target is not None else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, a0):
        if (event := a0) is None:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            target = self._target(event.pos())
            if target is not None:
                self.navigate(target)

    def paintEvent(self, a0):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, cy = self.width(), self.height() / 2
        p.setPen(QPen(_tint(Colors.TEXT_MUTED, 44), 1.4))
        for y in range(12, self.height(), 18):
            for x in range(12, self.width(), 18):
                p.drawPoint(x, y)
        center = Qt.AlignmentFlag.AlignCenter
        if not self.name:
            _text(p, QRectF(self.rect()), "还没有长期记忆", Colors.TEXT_MUTED, 14, align=center)
            return
        colors = {
            "原因": _ink("#ffbe6c", "#b5620b"),
            "修复": Colors.TEXT_ACCENT,
            "验证": _ink("#4cdfbd", "#008269"),
            "依据": _ink("#baa5ff", "#7253bc"),
            "取代": _ink("#ff9aab", "#b84a65"),
        }
        root = QRectF(28 if self.links else (width - 184) / 2, cy - 36, 184, 72)
        for i, (label, name, _, inbound) in enumerate(self.links):
            c = colors[label]
            rect = self._box(i)
            x, y = rect.left(), rect.center().y()
            start = root.right()
            mid = (start + x) / 2
            path = QPainterPath(QPointF(start, cy))
            path.cubicTo(mid + 12, cy, mid - 12, y, x, y)
            p.setPen(QPen(_tint(c, 140), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            tip, tail, baseline = (start + 2, start + 8, cy) if inbound else (x - 2, x - 8, y)
            for dy in (-4, 4):
                p.drawLine(QPointF(tip, baseline), QPointF(tail, baseline + dy))
            p.setPen(QPen(_tint(c, 70), 1))
            p.setBrush(QColor(_ink("#282b35", "#ffffff")))
            p.drawRoundedRect(rect, 11, 11)
            chip = QRectF(x + 10, y - 12, 44, 24)
            p.setBrush(_tint(c, 23))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(chip, 6, 6)
            _text(p, chip, label, c, 12, True, center)
            _text(p, rect.adjusted(65, 0, -9, 0), name, Colors.TEXT_PRIMARY, 14, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_tint(Colors.TEXT_ACCENT, 23))
        p.drawRoundedRect(root.adjusted(-5, -5, 5, 5), 18, 18)
        p.setBrush(QColor(Colors.TEXT_ACCENT))
        p.drawRoundedRect(root, 14, 14)
        fg = "#ffffff" if QColor(Colors.TEXT_ACCENT).lightness() < 155 else "#151927"
        _text(p, root.adjusted(10, 9, -10, -34), self.name, fg, 17, True, center)
        _text(p, root.adjusted(10, 37, -10, -8), self.subtitle, fg, 12, False, center)
        if not self.links:
            _text(
                p,
                QRectF(0, cy + 48, width, 32),
                "还没有连接，可在「编辑关系」中添加",
                Colors.TEXT_MUTED,
                13,
                align=center,
            )


class MemoryGraphDialog(OverlayBase):
    def __init__(self, mgr, aid, wd, parent=None):
        Colors.refresh()
        super().__init__("", parent, width=872, height=592)
        self.mgr, self.aid, self.wd = mgr, aid, wd
        self.ontology = mgr._core_ontology()
        self.info = {}
        if (item := self._v.takeAt(0)) and (heading := item.widget()):
            heading.hide()
            heading.deleteLater()
        self._v.setContentsMargins(22, 18, 22, 18)
        self._v.setSpacing(14)
        graph, usage = self._build_tabs()
        self._build_graph(graph)
        self._build_usage(usage)
        for widget in (self.events, self.items):
            widget.setItemDelegate(RowPainter(widget))
            widget.setMouseTracking(True)
            widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            install_fast_wheel(widget)
        bottom = QHBoxLayout()
        self._v.addLayout(bottom)
        self.hint = _label("", 12, muted=True)
        self.hint.setWordWrap(True)
        bottom.addWidget(self.hint, 1)
        refresh = _button("刷新")
        refresh.setFixedHeight(28)
        refresh.clicked.connect(self._refresh)
        bottom.addWidget(refresh)
        self._tab(0)
        self._refresh()

    def _build_tabs(self):
        top = QHBoxLayout()
        self._v.addLayout(top)
        top.addWidget(_label("记忆中心", 20))
        top.addStretch()
        self.tabs = QStackedWidget()
        self.tab_buttons = []
        for i, name in enumerate(("知识图谱", "复用反馈")):
            button = _button(name)
            button.setCheckable(True)
            button.setStyleSheet(f"""
            QPushButton {{ background:transparent; color:{Colors.TEXT_MUTED}; padding:0 16px; border:none; border-radius:9px; }}
            QPushButton:checked {{ background:{Colors.HOVER_BG}; color:{Colors.TEXT_ACCENT}; }}
            QPushButton:hover {{color:{Colors.TEXT_ACCENT};}}
            """)
            button.clicked.connect(lambda _, n=i: self._switch(n))
            top.addWidget(button)
            self.tab_buttons.append(button)
        top.addStretch()
        close = _button("×")
        close.setFont(_font(22))
        close.setFixedWidth(34)
        close.setStyleSheet(
            f"QPushButton {{ color:{Colors.TEXT_MUTED}; border:none; border-radius:12px; }} QPushButton:hover {{background:{Colors.HOVER_BG};}}"
        )
        close.clicked.connect(self.accept)
        top.addWidget(close)
        self.tabs.setStyleSheet(
            _panel_qss()
            + f"""
            QScrollArea {{ background: transparent; border: none; }}
            QComboBox, QLineEdit {{ border:1px solid {Colors.BORDER}; color:{Colors.TEXT_PRIMARY};
                background:transparent; padding: 6px 9px; border-radius:8px; font-size:13px; }}
            QLineEdit:focus {{border-color:{Colors.TEXT_ACCENT};}}
            QPlainTextEdit {{ font-size:14px; background:transparent; }}
            QListWidget {{ background:transparent; border:none; padding:0; }}
            QScrollBar:vertical {{background:transparent; width:6px;}}
            QScrollBar::handle:vertical {{background:{Colors.BORDER}; border-radius:3px; min-height:24px;}}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height:0;}}
        """
        )
        self._v.addWidget(self.tabs, 1)
        graph, usage = QWidget(), QWidget()
        self.tabs.addWidget(graph)
        self.tabs.addWidget(usage)
        self.tabs.currentChanged.connect(self._tab)
        return graph, usage

    def _build_graph(self, graph):
        layout = QHBoxLayout(graph)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        sidebar = QWidget()
        sidebar.setFixedWidth(220)
        left = QVBoxLayout(sidebar)
        left.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(sidebar)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("查找实体或正文")
        self.filter.setClearButtonEnabled(True)
        self.filter.setFixedHeight(35)
        self.filter.textChanged.connect(self._filter)
        left.addWidget(self.filter)
        self.items = QListWidget()
        self.items.currentRowChanged.connect(self._select)
        left.addWidget(self.items, 1)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        view, editor, correction = QWidget(), QWidget(), QWidget()
        for page in (view, editor, correction):
            self.pages.addWidget(page)
        self._build_view(view)
        self._build_editor(editor)
        self._build_correction(correction)

    def _build_view(self, view):
        panel = QVBoxLayout(view)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.setSpacing(10)
        self.canvas = Relations(self._navigate)
        area = self._scroll(self.canvas)
        area.setStyleSheet(
            f"QScrollArea {{border:1px solid {Colors.BORDER}; border-radius:14px; background:{_ink('#1c2028', '#f8faff')};}}"
        )
        if viewport := area.viewport():
            viewport.setAutoFillBackground(False)
        self.canvas.setAutoFillBackground(False)
        panel.addWidget(area, 1)
        detail = QHBoxLayout()
        panel.addLayout(detail)
        self.title = _label("", 16)
        detail.addWidget(self.title, 1)
        self.edit_body, self.edit_node = _button("纠正正文"), _button("编辑关系", True)
        self.edit_body.clicked.connect(lambda: self.pages.setCurrentIndex(2))
        self.edit_node.clicked.connect(lambda: self.pages.setCurrentIndex(1))
        detail.addWidget(self.edit_body)
        detail.addWidget(self.edit_node)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setFixedHeight(54)
        self.body.setStyleSheet(
            f"QPlainTextEdit{{border:0; padding:0; background:transparent; color:{Colors.TEXT_PRIMARY}; font-size:14px;}}"
        )
        panel.addWidget(self.body)

    def _build_editor(self, editor):
        right = QVBoxLayout(editor)
        right.setContentsMargins(0, 0, 0, 0)
        self.editor_title = _label("", 16)
        right.addWidget(self.editor_title)
        fields = QWidget()
        form = QGridLayout(fields)
        form.setContentsMargins(0, 0, 10, 0)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(4)
        self.kind = QComboBox()
        for kind, label in self.ontology.KINDS.items():
            self.kind.addItem(label, kind)
        form.addWidget(_label("类型", 12, muted=True), 0, 0)
        form.addWidget(self.kind, 1, 0)
        self.edits = {}
        for key, title, placeholder in (
            ("name", "实体名", "本层唯一的名称"),
            ("aliases", "别名", "多个名称用逗号分隔"),
            ("cause", "原因", "本层已绑定的实体名"),
            ("fix", "修复", "本层已绑定的实体名"),
            ("verify", "验证", "本层已绑定的实体名"),
            ("evidence", "依据", "YYYY-MM-DD#1，多个用逗号分隔"),
            ("supersedes", "取代", "已失效日志的日期#序号"),
            ("subject", "属性", "同一属性名用于冲突检测"),
            ("value", "取值", "须在正文中出现"),
            ("version", "版本", "留空适用所有版本"),
            ("valid_from", "生效日", "YYYY-MM-DD"),
            ("valid_until", "截止日", "YYYY-MM-DD，含当日"),
        ):
            edit = self.edits[key] = QLineEdit()
            edit.setPlaceholderText(placeholder)
            i, j = divmod(len(self.edits), 2)
            form.addWidget(_label(title, 12, muted=True), 2 * i, j)
            form.addWidget(edit, 2 * i + 1, j)
        inputs = self._scroll(fields)
        fields.setAutoFillBackground(False)
        if viewport := inputs.viewport():
            viewport.setAutoFillBackground(False)
        right.addWidget(inputs, 1)
        actions = QHBoxLayout()
        right.addLayout(actions)
        self.unbind = _button("解除绑定")
        self.save = _button("保存关系", True)
        self.unbind.clicked.connect(partial(self._apply, "unbind"))
        self.save.clicked.connect(partial(self._apply, "bind"))
        actions.addWidget(self.unbind)
        actions.addStretch()
        actions.addWidget(self._back())
        actions.addWidget(self.save)

    def _build_correction(self, correction):
        fix = QVBoxLayout(correction)
        fix.setContentsMargins(0, 0, 0, 0)
        self.old = QPlainTextEdit()
        self.old.setReadOnly(True)
        fix.addWidget(_label("当前版本", 14))
        fix.addWidget(self.old, 1)
        self.content = QPlainTextEdit()
        self.value = QLineEdit()
        self.value.setPlaceholderText("新的属性值，必须出现在正文中")
        fix.addWidget(_label("更正后", 14))
        fix.addWidget(self.content, 1)
        fix.addWidget(self.value)
        fix.addWidget(_label("保留别名和取代关系，旧证据不会自动用于新结论。", 12, muted=True))
        submit = QHBoxLayout()
        fix.addLayout(submit)
        submit.addStretch()
        submit.addWidget(self._back())
        self.correct = _button("保存纠正", True)
        self.correct.clicked.connect(partial(self._apply, "correct"))
        submit.addWidget(self.correct)

    def _build_usage(self, usage):
        review = QVBoxLayout(usage)
        review.setContentsMargins(0, 0, 0, 0)
        review.setSpacing(12)
        metrics = QHBoxLayout()
        self.metrics = []
        for title in ("已召回", "验证成功", "误召回", "已纠正"):
            card = QWidget()
            card.setObjectName("metric")
            card.setStyleSheet(f"#metric {{background:{_ink('#242832', '#f4f7fc')}; border-radius:12px;}}")
            box = QVBoxLayout(card)
            box.setContentsMargins(16, 10, 12, 10)
            value = _label("", 22)
            box.addWidget(_label(title, 12, muted=True))
            box.addWidget(value)
            self.metrics.append(value)
            metrics.addWidget(card, 1)
        review.addLayout(metrics)
        self.summary = _label("", 12, muted=True)
        review.addWidget(self.summary)
        self.events = QListWidget()
        review.addWidget(self.events, 1)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(66)
        review.addWidget(self.preview)
        self.events.currentRowChanged.connect(self._event)
        ratings = QHBoxLayout()
        review.addLayout(ratings)
        ratings.addWidget(_label("复核本次使用", 13))
        ratings.addStretch()
        self.ratings = {}
        for outcome, label in (("irrelevant", "误召回"), ("failed", "使用失败"), ("verified", "已采用且验证成功")):
            btn = self.ratings[outcome] = _button(label, primary=outcome == "verified")
            btn.clicked.connect(partial(self._rate, outcome))
            ratings.addWidget(btn)

    def _switch(self, index):
        self.tabs.setCurrentIndex(index)
        self._tab(index)

    def _tab(self, index):
        for i, button in enumerate(self.tab_buttons):
            button.setChecked(i == index)
        self.hint.setText("仅统计最近 512 条记录。回答命中约定值，仍需复核实际效果。" if index else self._summary())

    def _summary(self):
        return self.info.get("quality", "").split("\n")[0]

    def _back(self):
        btn = _button("取消")
        btn.clicked.connect(lambda: self._select(self.items.currentRow()))
        return btn

    def _filter(self, text):
        for i, row in enumerate(self.info.get("rows", [])):
            node = self.info["nodes"].get(row.key, {})
            names = [row.text, node.get("name", ""), *node.get("aliases", [])]
            self.items.setRowHidden(i, text.strip().casefold() not in " ".join(names).casefold())

        selected = self.items.currentRow()
        if selected < 0 or self.items.isRowHidden(selected):
            index = next((i for i in range(self.items.count()) if not self.items.isRowHidden(i)), -1)
            self.items.setCurrentRow(index)
            if index < 0 and self.items.count():
                self.hint.setText("未找到匹配项，请调整搜索词。")

    @staticmethod
    def _scroll(widget):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(widget)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        install_fast_wheel(area)
        return area

    def _refresh(self):
        index = max(0, self.items.currentRow())
        self.items.clear()
        self.events.clear()
        self.hint.clear()
        self.info = {}
        self._select(-1)
        self._event(-1)
        try:
            self.info = self.mgr.memory_inspection(self.aid, self.wd)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.summary.clear()
            self.hint.setText(f"读取失败 · {exc}")
            return
        self._tab(self.tabs.currentIndex())
        self.summary.setText(self.info["quality"].split("\n")[-1])
        self.summary.setToolTip(self.info["quality"])
        counts = Counter(e["status"] for e in self.info["events"])
        numbers = (
            len(self.info["events"]) - counts["rejected"],
            counts["verified"],
            counts["irrelevant"],
            counts["rejected"],
        )
        for label, n in zip(self.metrics, numbers):
            label.setText(str(n))
        current = {}
        for row in self.info["rows"]:
            node = self.info["nodes"].get(row.key, {})
            title = node.get("name", row.text)
            current[row.binding_key.hex()] = row.text
            status = self.info["blocked"].get(row.key, self.ontology.KINDS.get(node.get("kind"), "未绑定"))
            _add_item(self.items, title, f"{_SCOPES[row.scope]}  ·  {row.ref}  ·  {status}")
        for event in self.info["events"]:
            label = self.mgr._core_feedback().LABELS[event["status"]]
            source = {"user": "用户复核", "test": "测试断言"}.get(event.get("source"), "")
            subtitle = "  ·  ".join(
                filter(None, (event["at"][:19].replace("T", " "), _SCOPES[event["scope"]], event["ref"], source))
            )
            title = current.get(event["key"], "执行日志" if event["scope"] == "daily" else "历史版本")
            if event["status"] == "rejected" and (new := current.get(event.get("replacement"))):
                title = "更正为 " + new
            _add_item(self.events, title, subtitle, label)
        self.items.setCurrentRow(min(index, self.items.count() - 1))
        self._filter(self.filter.text())
        if self.events.count():
            self.events.setCurrentRow(0)
        else:
            self.preview.setPlainText("暂无反馈。完成一次命中记忆的对话后可在此复核。")

    def _navigate(self, target):
        if target == -1:
            self._select(self.items.currentRow())
        elif isinstance(target, int):
            if self.items.isRowHidden(target):
                self.filter.clear()
            self.items.setCurrentRow(target)
        else:
            self.title.setText("执行日志")
            self.body.setPlainText(target)
            self.edit_body.setEnabled(False)
            self.edit_node.setEnabled(False)
            self.hint.setText("历史记录只读。点击图中的主节点返回当前记忆。")

    def _select(self, index):
        self.pages.setCurrentIndex(0)
        for button in (self.save, self.correct, self.unbind, self.edit_body, self.edit_node):
            button.setEnabled(index >= 0)
        if index < 0:
            self.body.clear()
            self.title.clear()
            self.content.clear()
            for edit in self.edits.values():
                edit.clear()
            self.canvas.set_node("", [])
            return
        row = self.info["rows"][index]
        node = self.info["nodes"].get(row.key, {})
        self.content.setPlainText(row.text)
        self.old.setPlainText(row.text)
        self.body.setPlainText(row.text)
        self.value.setText(node.get("value", ""))
        self.value.setVisible("value" in node)
        name = node.get("name", row.ref)
        self.title.setText(name[:19] + ("…" if len(name) > 19 else ""))
        self.editor_title.setText("编辑关系  ·  " + name[:24])
        self.unbind.setEnabled(bool(node))
        self.kind.setCurrentIndex(max(0, self.kind.findData(node.get("kind", "decision"))))
        for key, edit in self.edits.items():
            value = node.get(key, "")
            edit.setText(value if isinstance(value, str) else "，".join(value))
            edit.setEnabled(key not in self.ontology.RELATIONS or row.scope == "project")
        links = []
        group = {
            n["name"]: (i, n)
            for i, r in enumerate(self.info["rows"])
            if r.scope == row.scope and (n := self.info["nodes"].get(r.key))
        }
        for step, label in self.ontology.STEPS.items():
            if name := node.get(step):
                links.append((label, name, group.get(name, (None,))[0], False))
            for name, (i, other) in group.items():
                if node and other.get(step) == node["name"]:
                    links.append((label, name, i, True))
        for rel, label in self.ontology.RELATIONS.items():
            for ref, token in node.get(rel, {}).items():
                log = self.mgr._core_recall().log_by_ref(self.mgr._core_store(), self.wd, self.aid, ref)
                text = log.text if log and log.key.hex() == token else "原文已变，关系失效"
                links.append((label, ref, text, False))
        subtitle = _SCOPES[row.scope] + "记忆  ·  " + row.ref
        self.canvas.set_node(node.get("name", row.ref), links, subtitle)
        self._tab(self.tabs.currentIndex())

    def _apply(self, mode):
        index = self.items.currentRow()
        if index < 0:
            return
        row = self.info["rows"][index]
        args = (self.aid, self.wd, row.scope, row.ref, self.info["bases"][row.scope])
        stamp = self.info["revisions"][row.scope]
        try:
            if mode == "correct":
                msg = self.mgr.correct_memory(*args, self.content.toPlainText(), self.value.text(), expected=stamp)
            else:
                data = None
                if mode == "bind":
                    data = {"kind": self.kind.currentData()}
                    for key, edit in self.edits.items():
                        if val := edit.text().strip():
                            if key in ("aliases", "evidence", "supersedes"):
                                data[key] = [v.strip() for v in val.replace("，", ",").split(",") if v.strip()]
                            else:
                                data[key] = val
                msg = self.mgr.bind_memory_concept(*args, data, expected=stamp)
        except (ValueError, KeyError, OSError, TypeError) as exc:
            self.hint.setText(str(exc))
            return
        self._refresh()
        self.hint.setText(msg)

    def _event(self, index):
        text = ""
        event = {}
        if index >= 0:
            event = self.info["events"][index]
            row = next((r for r in self.info["rows"] if r.binding_key.hex() == event["key"]), None)
            if event["status"] == "rejected":
                new = next((r for r in self.info["rows"] if r.binding_key.hex() == event.get("replacement")), None)
                if new:
                    text = "纠正后的内容  ·  " + new.text
            if event["scope"] == "daily":
                row = self.mgr._core_recall().log_by_ref(self.mgr._core_store(), self.wd, self.aid, event["ref"])
            if row and row.binding_key.hex() == event["key"]:
                text = row.text
        self.preview.setPlainText(text or "原文已变化或不再存在，此版本不参与当前复核。")
        for button in self.ratings.values():
            button.setEnabled(bool(text) and event["status"] != "rejected")

    def _rate(self, outcome):
        index = self.events.currentRow()
        if index < 0:
            return
        try:
            self.mgr.review_memory_use(self.aid, self.wd, self.info["events"][index]["id"], outcome)
        except (OSError, ValueError) as exc:
            self.hint.setText(str(exc))
            return
        event_id = self.info["events"][index]["id"]
        self._refresh()
        for i, event in enumerate(self.info.get("events", [])):
            if event["id"] == event_id:
                self.events.setCurrentRow(i)
                break
        self.hint.setText("已保存复核结果。")
